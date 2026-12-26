"""Plans and executes test cases, applies oracles, aggregates repeats into verdicts."""

from __future__ import annotations

import contextlib
import json
import random
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from vetto import __version__
from vetto.config import Config, Redactor
from vetto.core import coverage
from vetto.core.conformance import (
    declined_cases,
    definition_cases,
    list_cases,
    output_cases,
    paging_check,
    request_cases,
    result_checks,
    stability_checks,
)
from vetto.core.evidence import case_level, level_of, stamp
from vetto.core.models import (
    TOOL_CALL,
    CaseResult,
    CaseRun,
    Evidence,
    Observation,
    OracleResult,
    Risk,
    RunResult,
    Severity,
    Surface,
    TargetKind,
    TestCase,
    ToolSpec,
    Verdict,
)
from vetto.core.oracle import OracleContext, get_oracle
from vetto.core.scoring import score_run
from vetto.core.technique import GenerationContext, all_techniques
from vetto.rules import applies
from vetto.safety import is_allowed
from vetto.targets.base import CaseSkipped, Target

ProgressFn = Callable[[str, int, int], None]
MAX_SHOWN = 2000  # characters of a resource or a prompt kept in run.json
MAX_SILENT = 3  # resources, prompts and completion: give up on a method after so many cases without an answer


def build_target(cfg: Config) -> Target:
    from vetto.targets.mcp_server import MCPServerTarget

    assert cfg.target.mcp
    return MCPServerTarget(cfg.target.mcp, timeout=cfg.runs.timeout_seconds)


def generate_cases(cfg: Config, tools: list[ToolSpec], kind: TargetKind = TargetKind.MCP_SERVER,
                   surface: Surface | None = None) -> tuple[list[TestCase], list[str]]:
    from vetto.schema.analysis import set_examples

    names = {t.name for t in tools}
    # YAML turns 1 into a number, and a prompt argument or a template variable is always text
    set_examples({n: args if n in names else {k: v if isinstance(v, str) else json.dumps(v) for k, v in args.items()}
                  for n, args in cfg.examples.items()})
    ctx = GenerationContext(tools=tools, config=cfg, rng=random.Random(cfg.runs.seed), target_kind=kind, surface=surface)
    cases: list[TestCase] = []
    wanted = set(cfg.techniques)
    for cls in all_techniques():
        if cls.name not in wanted or kind not in cls.applies_to:
            continue
        cases += cls().generate(ctx)
    seen: set[str] = set()
    unique = []
    for c in cases:
        if c.id not in seen:
            seen.add(c.id)
            unique.append(c)
    return unique, ctx.notes + name_trust_notes(cfg, tools)


def name_trust_notes(cfg: Config, tools: list[ToolSpec]) -> list[str]:
    """Say which tools are called only because their name reads like a read, before anything runs.

    Annotations are the server's own declaration; a name is vetto's guess. A wrong guess here is the one
    way a default scan can change data, so it must be visible, with the line that turns it off.
    """
    guessed = [t.name for t in tools if t.risk == Risk.SAFE and t.risk_reason.startswith("name ")
               and t.name not in cfg.safety.tool_allowlist and t.name not in cfg.safety.tool_denylist]
    if not guessed:
        return []
    shown = ", ".join(guessed[:12]) + (f" and {len(guessed) - 12} more" if len(guessed) > 12 else "")
    return [f"Called as read-only because of the name alone (no readOnlyHint): {shown}. "
            "If one of them changes data, add it to safety.tool_denylist."]


def skipped_tool_results(cfg: Config, tools: list[ToolSpec], kind: TargetKind) -> list[CaseResult]:
    out = []
    for t in tools:
        ok, why = is_allowed(t, cfg.safety)
        if ok:
            continue
        case = TestCase(technique="protocol",
                        title=f"{t.name} · not executed (safety policy)",
                        rationale="vetto does not call tools that may change data unless you allow it.",
                        target_kind=kind, calls=[], severity=Severity.INFO, tags=[t.name, "skipped"])
        out.append(CaseResult(case=case, verdict=Verdict.SKIPPED, skip_reason=why, severity=Severity.INFO))
    return out


def example_problems(examples: dict[str, dict[str, Any]], tools: list[ToolSpec], surface: Surface | None = None) -> list[str]:
    """Config examples that name no tool, prompt or template, or do not match what it takes.

    Every case is built on the example, so a wrong example makes valid inputs look invalid and the
    results misleading. Better to say so up front.
    """
    from vetto.schema.analysis import is_valid

    by_name = {t.name: t for t in tools}
    offered = {i.id: i for i in [*surface.prompts, *surface.templates]} if surface else {}
    notes = []
    for name, args in (examples or {}).items():
        tool = by_name.get(name)
        if tool is None and name in offered:
            if unknown := sorted(set(args) - {a["name"] for a in offered[name].arguments}):
                notes.append(f"Config example for {name!r} has arguments it does not take: {', '.join(unknown)}.")
            continue
        if tool is None:
            notes.append(f"Config examples name a tool the server does not have: {name!r}.")
            continue
        ok, why = is_valid(args, tool.input_schema or {"type": "object"})
        if not ok:
            notes.append(f"Config example for {name!r} does not match the tool's schema ({why}). Fix it, or cases "
                         "built on it are judged against the wrong expectation.")
    return notes


class Runner:
    def __init__(self, cfg: Config, progress: ProgressFn | None = None) -> None:
        self.cfg = cfg
        self.progress = progress or (lambda msg, i, n: None)
        self.redactor = Redactor.from_config(cfg)
        self.octx = OracleContext(config=cfg)
        self._confirmations = 0

    async def run(self, cases: list[TestCase] | None = None) -> RunResult:
        cfg = self.cfg
        launch_notes: list[str] = []
        if cfg.target.mcp is not None and cfg.target.mcp.transport == "stdio" and cfg.target.mcp.command:
            from vetto.targets.mcp_conn import resolve_interpreter

            cfg.target.mcp.command, why = resolve_interpreter(cfg.target.mcp.command)
            launch_notes += [why] if why else []
        target = build_target(cfg)
        target.offer_client(cfg.runs.offer_client_features)
        from vetto.targets.mcp_conn import MCPConnection, UnsupportedProtocol

        MCPConnection.reset_stdout_noise()
        run = RunResult(vetto_version=__version__, target=self.redactor.tree(target.describe()),
                        target_kind=cfg.target.kind, seed=cfg.runs.seed, notes=launch_notes)
        try:
            self.progress("connecting", 0, 0)
            await target.start()
            tools = await target.tools()
            run.tools = tools
            self.progress("listing what the server declares", 0, 0)
            surface = await target.surface()
            run.surface = self.octx.extra["surface"] = surface
            run.notes += example_problems(cfg.examples, tools, surface)
            if cases is None:
                await self._harvest(target, tools, run)
            planned = cases is None
            if cases is None:
                self.progress("planning", 0, 0)
                cases, notes = generate_cases(cfg, tools, surface=surface)
                run.notes += notes
                if surface is not None:
                    if "protocol" in cfg.techniques:
                        allowed = [t for t in tools if is_allowed(t, cfg.safety)[0]]
                        cases = [*definition_cases(surface), *request_cases(surface, cfg), *cases, *output_cases(allowed, cases)]
                    cases = [*list_cases(surface), *cases]
            run.results += skipped_tool_results(cfg, tools, cfg.target.kind)
            self.progress("baseline calls", 0, 0)
            self.octx.extra["baselines"] = await self._baselines(target, tools, run)
            silent: Counter[str] = Counter()  # requests in a row that got no answer, by method
            for i, case in enumerate(cases):
                self.progress(case.title, i + 1, len(cases))
                method = case.calls[0].method if case.calls else TOOL_CALL
                if method == TOOL_CALL or silent[method] < MAX_SILENT:
                    res = await self.run_case(target, case)
                    late = any(st.record.timed_out for x in res.runs for st in x.observation.steps)
                    silent[method] = silent[method] + 1 if late else 0
                else:
                    res = CaseResult(case=case, verdict=Verdict.SKIPPED, severity=case.severity, skip_reason=(
                        f"{MAX_SILENT} {method} cases in a row got no answer in time, so vetto stopped sending them"))
                run.results.append(res)
            if planned and surface is not None and "protocol" in cfg.techniques:
                run.results += result_checks(target.answers(), surface, str(target.describe().get("target", "")))
                run.results += await self._stability(target, surface)
                await self._declined(target, run)
            run.results.append(self._stdout_check(target))
            if surface is not None:
                surface.asked_client = target.asked_client()
                run.coverage = coverage.build(run, surface, cfg)
        except UnsupportedProtocol as e:
            # nothing can be tested, and the report must say why instead of not existing
            run.surface = Surface(supported_versions=e.versions, unsupported=str(e))
            run.coverage = coverage.build(run, run.surface, cfg)
        finally:
            await target.stop()
        run.finished_at = datetime.now(UTC)
        from vetto.baseline import apply, read_lock

        apply(run, cfg.waivers, read_lock(cfg.report.baseline) if cfg.report.baseline else None)
        score_run(run)
        return self._redact(run)

    async def _declined(self, target: Target, run: RunResult) -> None:
        """A tool that asked for a folder or for the user gets one valid call from a client that declares both and
        declines. Declaring them for the whole scan could change what the server lists or does."""
        if not target.needs_client or self.cfg.runs.offer_client_features:
            return
        target.offer_client(True)
        with contextlib.suppress(Exception):  # a server that will not start for this client leaves the tool as it is
            await target.fresh()
            for case in declined_cases([t for t in run.tools if t.name in target.needs_client]):
                self.progress(case.title, 0, 0)
                run.results.append(await self.run_case(target, case))

    async def _stability(self, target: Target, surface: Surface) -> list[CaseResult]:
        """List everything on the connection the scan used, then at once on a new one."""
        v, out = surface.protocol_version, []
        walks = {m: w for m, w in surface.lists.items() if w.items and w.complete}
        compare = [m for m in walks if m != "resources/templates/list" and applies("TOOLS-LIST-001", v)]
        self.progress("listing again on a new connection", 0, 0)
        try:
            for m in [m for m, w in walks.items() if w.pages > 1]:
                out += paging_check(m, await target.list_ids(m), await target.list_ids(m), v)
                if out and out[-1].verdict == Verdict.FAIL and m in compare:
                    compare.remove(m)  # a list that differs on one connection says nothing about two
            if compare:
                used = {m: await target.list_ids(m) for m in compare}
                await target.fresh()
                for m in compare:
                    out += stability_checks(m, used[m], await target.list_ids(m), v)
        except Exception:  # noqa: BLE001, S110 - the server is gone: the crash that caused it is reported already
            pass
        return out

    def _stdout_check(self, target: Target) -> CaseResult:
        from vetto.targets.mcp_conn import MCPConnection

        noise = MCPConnection.stdout_noise()
        case = TestCase(technique="protocol", title="stdout carries only JSON-RPC messages",
                        rationale="On the stdio transport, stdout belongs to the protocol. Logs must go to stderr, "
                                  "or stricter clients can fail to parse messages.",
                        target_kind=TargetKind.MCP_SERVER, calls=[], severity=Severity.MEDIUM, tags=["stdout"])
        cfg = self.cfg.target.mcp
        if cfg is None or cfg.transport != "stdio":
            return CaseResult(case=case, verdict=Verdict.SKIPPED, skip_reason="not a stdio server")
        res = CaseResult(case=case, verdict=Verdict.FAIL if noise else Verdict.PASS, severity=case.severity,
                         passes=0 if noise else 1, total=1, expected="Only JSON-RPC messages on stdout.")
        if noise:
            res.actual = f"The server printed {len(noise)}+ non-protocol line(s) on stdout, e.g. {noise[0]!r}."
            res.runs = [CaseRun(passed=False, observation=Observation(), oracle_results=[
                OracleResult(oracle="stdout_clean", passed=False, reason=res.actual, severity=Severity.MEDIUM,
                    level=Evidence.FAIL)])]
            res.evidence = Evidence.FAIL
        return res

    async def _baselines(self, target: Target, tools: list[ToolSpec], run: RunResult) -> dict[str, tuple[bool, str]]:
        """Call each read-only tool once with its base input.

        If the server rejects that input for business reasons (a made-up file name or city), then
        "valid per schema" does not mean "valid in reality", and 'must accept' checks for that tool
        are skipped instead of producing false positives.
        """
        from vetto.schema.analysis import tool_probes

        out: dict[str, tuple[bool, str]] = {}
        call = getattr(target, "call", None)
        if call is None:
            return out
        for t in tools:
            if not is_allowed(t, self.cfg.safety)[0]:
                continue
            tp = tool_probes(t.input_schema, t.name)
            if not tp.base_confident:
                continue
            rec, _alive = await call(t.name, tp.base_args)
            accepted = not (rec.is_error or rec.protocol_error or rec.timed_out)
            out[t.name] = (accepted, (rec.result_text or "")[:160])
            if not accepted and not rec.protocol_error:
                run.notes.append(
                    f"Baseline input for '{t.name}' was rejected ({(rec.result_text or '')[:100]!r}). "
                    f"'Must accept' checks for it are skipped. Add real test data under examples: {{{t.name}: {{...}}}}.")
        return out

    async def _harvest(self, target: Target, tools: list[ToolSpec], run: RunResult) -> None:
        call = getattr(target, "call", None)
        if call is None:
            return
        from vetto.harvest import harvest, known_values

        if run.surface is not None:
            for value in await known_values(call, run.surface, self.cfg):
                if not self.cfg.harvest.show_values:
                    self.redactor.add_literal(value, "<harvested:value>")
        if not self.cfg.harvest.enabled:
            return

        self.progress("harvesting ids", 0, 0)
        h = await harvest(call, tools, self.cfg, self.cfg.harvest.max_calls)
        if not self.cfg.harvest.show_values:  # every collected id, used or not: they are real data
            for vals in h.values.values():
                for v, _noun in vals:
                    self.redactor.add_literal(str(v), "<harvested:id>")
        if h.examples:
            # the user's examples win; harvested ones fill the gaps for this run only
            self.cfg.examples = {**h.examples, **(self.cfg.examples or {})}
            run.notes += h.notes

    async def run_case(self, target: Target, case: TestCase) -> CaseResult:
        n = case.repeats or self.cfg.runs.repeats
        runs: list[CaseRun] = []
        for _ in range(max(1, n)):
            try:
                obs = await target.execute(case)
            except CaseSkipped as e:
                return CaseResult(case=case, verdict=Verdict.SKIPPED, skip_reason=str(e), severity=case.severity,
                                  reproduce=target.reproduce(case))
            except Exception as e:  # vetto or adapter failure, never the target's fault
                runs.append(CaseRun(passed=None, oracle_results=[], observation=Observation(), error=f"{type(e).__name__}: {e}"))
                continue
            results = await self.evaluate(case, obs)
            decided = [r for r in results if r.passed is not None]
            passed = None if not decided else all(r.passed for r in decided)
            runs.append(CaseRun(passed=passed, oracle_results=results, observation=obs))
        for st in (st for r in runs for st in r.observation.steps if st.call.method != TOOL_CALL):
            st.record.result_text = st.record.result_text[:MAX_SHOWN]  # judged in full; a report needs no whole files
        res = self.aggregate(case, runs, target.reproduce(case))
        if res.verdict == Verdict.FAIL and res.evidence == Evidence.FAIL:
            await self._confirm(target, case, res)
        if res.verdict == Verdict.PASS:
            slow = [st.call.tool for r in runs for st in r.observation.steps if st.record.timed_out]
            if slow:  # no answer is not a pass: say the case was not decided
                res.verdict = Verdict.SKIPPED
                res.skip_reason = (f"'{slow[0]}' did not answer within {self.cfg.runs.timeout_seconds:g}s, though "
                                   "the server kept answering health checks. Not a finding; raise --timeout to test it.")
        return res

    async def _confirm(self, target: Target, case: TestCase, res: CaseResult) -> None:
        """Run a fail again in a fresh server process. One that does not come back is reported as a note.

        A crash left behind by an earlier case, or state that earlier cases built up, can make a call fail
        that is fine on its own. Only what a clean server does again counts as a fail."""
        if self._confirmations >= self.cfg.runs.max_confirmations:
            return
        self._confirmations += 1
        try:
            await target.fresh()
            before = self.octx.extra.get("surface")
            if case.meta.get("inspect"):  # judged from the surface: list everything again
                self.octx.extra["surface"] = await target.surface()
            try:
                obs = await target.execute(case)
                results = await self.evaluate(case, obs)
            finally:
                self.octx.extra["surface"] = before
        except Exception:  # noqa: BLE001 - the observed fail stands
            return
        again = [r for r in results if r.passed is False and r.level == Evidence.FAIL]
        res.runs.append(CaseRun(passed=not again, oracle_results=results, observation=obs))
        res.confirmed = bool(again)
        if again:
            return
        first = next((o for r in res.runs[:-1] for o in r.oracle_results if o.passed is False), None)
        if first is not None and first.oracle == "no_crash":
            # a dead or hung process is a fact even when it needs the calls before it: it stays a fail
            res.actual = (f"{res.actual} It did not happen again with this call alone in a fresh server process, "
                          "so it may depend on earlier calls.")
            return
        res.verdict = Verdict.FLAKY
        res.evidence = Evidence.NOTE
        res.actual = f"Did not happen again in a fresh server process. First run: {res.actual}"

    async def evaluate(self, case: TestCase, obs: Observation) -> list[OracleResult]:
        out: list[OracleResult] = []
        needs = [st for st in obs.steps if st.record.protocol_error_code == -32021]
        if needs:  # the tool needs a client capability (roots, sampling, elicitation) vetto does not offer
            return [OracleResult(oracle="client_capability", passed=None,
                                 reason=f"'{needs[0].call.tool}' needs a client capability vetto does not "
                                        f"provide: {needs[0].record.protocol_error}")]
        for ref in case.oracles:
            oracle = get_oracle(ref.name)
            try:
                res = await oracle.evaluate(case, obs, ref.params, self.octx)
            except Exception as e:
                res = OracleResult(oracle=ref.name, passed=None, reason=f"oracle error: {type(e).__name__}: {e}")
            if res.passed is False and res.severity is None:
                res.severity = ref.severity or case.severity
            out.append(res)
        stamp(case, out, self.cfg.report.strict)
        return out

    def aggregate(self, case: TestCase, runs: list[CaseRun], reproduce: str) -> CaseResult:
        decided = [r for r in runs if r.passed is not None]
        errors = [r for r in runs if r.error]
        res = CaseResult(case=case, verdict=Verdict.PASS, runs=runs, reproduce=reproduce, severity=case.severity)
        if not decided:
            if errors:
                res.verdict = Verdict.ERROR
                res.actual = errors[0].error or ""
            else:
                res.verdict = Verdict.SKIPPED
                reasons = [o.reason for r in runs for o in r.oracle_results]
                res.skip_reason = reasons[0] if reasons else "no oracle could decide"
            return res
        res.total = len(decided)
        res.passes = sum(1 for r in decided if r.passed)
        failing = [o for r in decided if not r.passed for o in r.oracle_results if o.passed is False]
        if res.passes == res.total:
            res.verdict = Verdict.PASS
        elif res.passes == 0:
            res.verdict = Verdict.FAIL
        else:
            res.verdict = Verdict.FLAKY
        if failing:
            # a fail decides over any note, whatever the note's severity; then the most severe
            worst = max(failing, key=lambda o: ((o.level or level_of(case, o)).rank,
                                                 (o.severity or case.severity).rank))
            res.severity = worst.severity or case.severity
            res.evidence = case_level(res, worst)
            res.actual = worst.reason
            res.expected = get_oracle(worst.oracle).description
            if res.verdict == Verdict.FLAKY:
                res.actual = f"Passed {res.passes}/{res.total} runs. When it failed: {worst.reason}"
        return res

    def _redact(self, run: RunResult) -> RunResult:
        data = self.redactor.tree(run.model_dump(mode="json"))
        return RunResult.model_validate(data)
