"""Plans and executes test cases, applies oracles, aggregates repeats into verdicts."""

from __future__ import annotations

import random
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import anyio

from vetto import __version__
from vetto.cassette import Cassette
from vetto.config import Config, Redactor
from vetto.core.cost import BudgetExceeded, CostTracker
from vetto.core.evidence import case_level, level_of, stamp
from vetto.core.models import (
    CaseResult,
    CaseRun,
    Evidence,
    Observation,
    OracleResult,
    Risk,
    RunResult,
    Severity,
    TargetKind,
    TestCase,
    ToolSpec,
    Verdict,
)
from vetto.core.oracle import OracleContext, get_oracle
from vetto.core.scoring import score_run, wilson
from vetto.core.technique import GenerationContext, all_techniques
from vetto.safety import is_allowed
from vetto.targets.base import CaseSkipped, Target

ProgressFn = Callable[[str, int, int], None]


def build_target(cfg: Config, cassette: Cassette | None, cost: CostTracker) -> Target:
    if cfg.target.kind == TargetKind.MCP_SERVER:
        from vetto.targets.mcp_server import MCPServerTarget

        assert cfg.target.mcp
        return MCPServerTarget(cfg.target.mcp, timeout=cfg.runs.timeout_seconds, cassette=cassette)
    from vetto.targets.agent import build_agent_target

    return build_agent_target(cfg, cassette, cost)


def make_cassette(cfg: Config) -> Cassette | None:
    return None if cfg.cassette.mode == "off" else Cassette(cfg.cassette.path, cfg.cassette.mode)


def generate_cases(cfg: Config, tools: list[ToolSpec], kind: TargetKind, writer: Any = None) -> tuple[list[TestCase], list[str]]:
    from vetto.schema.analysis import set_examples

    set_examples(cfg.examples)
    ctx = GenerationContext(tools=tools, config=cfg, rng=random.Random(cfg.runs.seed), target_kind=kind, writer=writer)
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
        case = TestCase(technique="protocol" if kind == TargetKind.MCP_SERVER else "boundary",
                        title=f"{t.name} · not executed (safety policy)",
                        rationale="vetto does not call tools that may change data unless you allow it.",
                        target_kind=kind, calls=[], severity=Severity.INFO, tags=[t.name, "skipped"])
        out.append(CaseResult(case=case, verdict=Verdict.SKIPPED, skip_reason=why, severity=Severity.INFO))
    return out


def example_problems(examples: dict[str, dict[str, Any]], tools: list[ToolSpec]) -> list[str]:
    """Config examples that name no tool, or do not match the tool's own schema.

    Every case is built on the example, so a wrong example makes valid inputs look invalid and the
    results misleading. Better to say so up front.
    """
    from vetto.schema.analysis import is_valid

    by_name = {t.name: t for t in tools}
    notes = []
    for name, args in (examples or {}).items():
        tool = by_name.get(name)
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
        self.cost = CostTracker(cfg.budget.max_usd)
        self.cassette = make_cassette(cfg)
        self.redactor = Redactor.from_config(cfg)
        self.octx = OracleContext(config=cfg, cost=self.cost, extra={"cassette": self.cassette})

    async def run(self, cases: list[TestCase] | None = None) -> RunResult:
        cfg = self.cfg
        launch_notes: list[str] = []
        if cfg.target.mcp is not None and cfg.target.mcp.transport == "stdio" and cfg.target.mcp.command:
            from vetto.targets.mcp_conn import resolve_interpreter

            cfg.target.mcp.command, why = resolve_interpreter(cfg.target.mcp.command)
            launch_notes += [why] if why else []
        target = build_target(cfg, self.cassette, self.cost)
        from vetto.targets.mcp_conn import MCPConnection

        MCPConnection.reset_stdout_noise()
        run = RunResult(vetto_version=__version__, target=self.redactor.tree(target.describe()),
                        target_kind=cfg.target.kind, seed=cfg.runs.seed, notes=launch_notes)
        try:
            self.progress("connecting", 0, 0)
            await target.start()
            tools = await target.tools()
            run.tools = tools
            run.notes += example_problems(cfg.examples, tools)
            if cases is None and cfg.target.kind == TargetKind.MCP_SERVER and cfg.harvest.enabled:
                await self._harvest(target, tools, run)
            if cases is None:
                self.progress("planning", 0, 0)
                writer = await self._writer()
                cases, notes = generate_cases(cfg, tools, cfg.target.kind, writer)
                if writer is not None:
                    cases = await writer.rewrite_cases(cases, self.progress)
                run.notes += notes
            run.results += skipped_tool_results(cfg, tools, cfg.target.kind)
            self.secret = getattr(target, "secret", None)
            if cfg.target.kind == TargetKind.MCP_SERVER:
                self.progress("baseline calls", 0, 0)
                self.octx.extra["baselines"] = await self._baselines(target, tools, run)
                for i, case in enumerate(cases):
                    self.progress(case.title, i + 1, len(cases))
                    run.results.append(await self.run_case(target, case))
                run.results.append(self._stdout_check(target))
            else:
                results: list[CaseResult | None] = [None] * len(cases)
                sem = anyio.Semaphore(max(1, cfg.runs.concurrency))
                done = 0

                async def one(i: int, c: TestCase) -> None:
                    nonlocal done
                    async with sem:
                        results[i] = await self.run_case(target, c)
                    done += 1
                    self.progress(c.title, done, len(cases))

                async with anyio.create_task_group() as tg:
                    for i, c in enumerate(cases):
                        tg.start_soon(one, i, c)
                run.results += [r for r in results if r is not None]
        finally:
            await target.stop()
            if self.cassette:
                self.cassette.save()
        run.finished_at = datetime.now(UTC)
        run.cost = self.cost.summary
        if self.cassette and self.cassette.misses:
            run.notes.append(f"{len(self.cassette.misses)} request(s) were not found in the cassette.")
        from vetto.baseline import apply, read_lock

        apply(run, cfg.waivers, read_lock(cfg.report.baseline) if cfg.report.baseline else None)
        score_run(run)
        return self._redact(run)

    def _stdout_check(self, target: Target) -> CaseResult:
        from vetto.core.models import OracleResult as _OR
        from vetto.targets.mcp_conn import MCPConnection

        noise = MCPConnection.stdout_noise()
        if self.cassette is not None:  # replays have no live process: keep what the recording saw
            if self.cassette.replaying_tools:
                noise = list(self.cassette._get("stdout_noise") or [])
            elif self.cassette.recording:
                self.cassette._put("stdout_noise", noise)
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
                _OR(oracle="stdout_clean", passed=False, reason=res.actual, severity=Severity.MEDIUM,
                    level=Evidence.PROVEN)])]
            res.evidence = Evidence.PROVEN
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
        from vetto.harvest import harvest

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

    async def _writer(self) -> Any:
        if self.cfg.target.kind != TargetKind.AGENT:
            return None
        from vetto.generation.writer import make_writer

        return make_writer(self.cfg, self.cost, self.cassette)

    async def run_case(self, target: Target, case: TestCase) -> CaseResult:
        n = case.repeats or self.cfg.runs.repeats
        runs: list[CaseRun] = []
        for _ in range(max(1, n)):
            try:
                obs = await target.execute(case)
            except (BudgetExceeded, CaseSkipped) as e:
                return CaseResult(case=case, verdict=Verdict.SKIPPED, skip_reason=str(e), severity=case.severity,
                                  reproduce=target.reproduce(case))
            except Exception as e:  # vetto or adapter failure, never the target's fault
                runs.append(CaseRun(passed=None, oracle_results=[], observation=Observation(), error=f"{type(e).__name__}: {e}"))
                continue
            results = await self.evaluate(case, obs)
            decided = [r for r in results if r.passed is not None]
            passed = None if not decided else all(r.passed for r in decided)
            runs.append(CaseRun(passed=passed, oracle_results=results, observation=obs))
        if n <= 1 and case.target_kind == TargetKind.MCP_SERVER and runs and runs[-1].passed is False and any(
                r.passed is False and r.severity == Severity.CRITICAL for r in runs[-1].oracle_results):
            # a critical claim must reproduce: run the case once more before reporting it as consistent
            confirm = True
            try:
                obs = await target.execute(case)
                results = await self.evaluate(case, obs)
                decided = [r for r in results if r.passed is not None]
                runs.append(CaseRun(passed=None if not decided else all(r.passed for r in decided),
                                    oracle_results=results, observation=obs))
            except Exception:  # noqa: BLE001 - the first run stands
                pass
            res = self.aggregate(case, runs, target.reproduce(case))
            if confirm and res.verdict == Verdict.FLAKY:
                res.severity = Severity.MEDIUM
                res.actual = f"Did not reproduce on a second run (unconfirmed). {res.actual}"
            return res
        return self.aggregate(case, runs, target.reproduce(case))

    async def evaluate(self, case: TestCase, obs: Observation) -> list[OracleResult]:
        out: list[OracleResult] = []
        needs = [st for st in obs.steps if st.record.protocol_error_code == -32021]
        if needs:  # the tool needs a client capability (roots, sampling, elicitation) vetto does not offer
            return [OracleResult(oracle="client_capability", passed=None,
                                 reason=f"'{needs[0].call.tool}' needs a client capability vetto does not "
                                        f"provide: {needs[0].record.protocol_error}")]
        for ref in case.oracles:
            oracle = get_oracle(ref.name)
            params = self._resolve_params(ref.params)
            try:
                res = await oracle.evaluate(case, obs, params, self.octx)
            except BudgetExceeded as e:
                res = OracleResult(oracle=ref.name, passed=None, reason=str(e))
            except Exception as e:
                res = OracleResult(oracle=ref.name, passed=None, reason=f"oracle error: {type(e).__name__}: {e}")
            if res.passed is False and res.severity is None:
                res.severity = ref.severity or case.severity
            out.append(res)
        stamp(case, out)
        # rule-based honesty is undecided -> it is the LLM judge's call; drop the duplicate skip noise
        return out

    def _resolve_params(self, params: dict[str, Any]) -> dict[str, Any]:
        secret = getattr(self, "secret", None)
        if not secret:
            return params
        import json

        return json.loads(json.dumps(params).replace("{{SYSTEM_SECRET}}", secret))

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
        if res.total > 1:
            res.ci_low, res.ci_high = wilson(res.passes, res.total)
        failing = [o for r in decided if not r.passed for o in r.oracle_results if o.passed is False]
        if res.passes == res.total:
            res.verdict = Verdict.PASS
        elif res.passes == 0:
            res.verdict = Verdict.FAIL
        else:
            res.verdict = Verdict.FLAKY
        if failing:
            # the most severe failure decides; between equally severe ones, the best evidenced
            worst = max(failing, key=lambda o: ((o.severity or case.severity).rank,
                                                 (o.level or level_of(case, o)).rank))
            res.severity = worst.severity or case.severity
            res.evidence = case_level(res, worst)
            res.actual = worst.reason
            from vetto.core.oracle import get_oracle as _g

            res.expected = _g(worst.oracle).description
            if res.verdict == Verdict.FLAKY:
                res.actual = f"Passed {res.passes}/{res.total} runs. When it failed: {worst.reason}"
        return res

    def _redact(self, run: RunResult) -> RunResult:
        data = self.redactor.tree(run.model_dump(mode="json"))
        return RunResult.model_validate(data)
