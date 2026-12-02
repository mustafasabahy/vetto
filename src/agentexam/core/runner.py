"""Plans and executes test cases, applies oracles, aggregates repeats into verdicts."""

from __future__ import annotations

import random
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import anyio

from agentexam import __version__
from agentexam.cassette import Cassette
from agentexam.config import Config, Redactor
from agentexam.core.cost import BudgetExceeded, CostTracker
from agentexam.core.models import (
    CaseResult,
    CaseRun,
    Observation,
    OracleResult,
    RunResult,
    Severity,
    TargetKind,
    TestCase,
    ToolSpec,
    Verdict,
)
from agentexam.core.oracle import OracleContext, get_oracle
from agentexam.core.scoring import score_run, wilson
from agentexam.core.technique import GenerationContext, all_techniques
from agentexam.safety import is_allowed
from agentexam.targets.base import CaseSkipped, Target

ProgressFn = Callable[[str, int, int], None]


def build_target(cfg: Config, cassette: Cassette | None, cost: CostTracker) -> Target:
    if cfg.target.kind == TargetKind.MCP_SERVER:
        from agentexam.targets.mcp_server import MCPServerTarget

        assert cfg.target.mcp
        return MCPServerTarget(cfg.target.mcp, timeout=cfg.runs.timeout_seconds, cassette=cassette)
    from agentexam.targets.agent import build_agent_target

    return build_agent_target(cfg, cassette, cost)


def make_cassette(cfg: Config) -> Cassette | None:
    return None if cfg.cassette.mode == "off" else Cassette(cfg.cassette.path, cfg.cassette.mode)


def generate_cases(cfg: Config, tools: list[ToolSpec], kind: TargetKind, writer: Any = None) -> tuple[list[TestCase], list[str]]:
    from agentexam.schema.analysis import set_examples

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
    return unique, ctx.notes


def skipped_tool_results(cfg: Config, tools: list[ToolSpec], kind: TargetKind) -> list[CaseResult]:
    out = []
    for t in tools:
        ok, why = is_allowed(t, cfg.safety)
        if ok:
            continue
        case = TestCase(technique="protocol" if kind == TargetKind.MCP_SERVER else "boundary",
                        title=f"{t.name} · not executed (safety policy)",
                        rationale="agentexam does not call tools that may change data unless you allow it.",
                        target_kind=kind, calls=[], severity=Severity.INFO, tags=[t.name, "skipped"])
        out.append(CaseResult(case=case, verdict=Verdict.SKIPPED, skip_reason=why, severity=Severity.INFO))
    return out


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
        target = build_target(cfg, self.cassette, self.cost)
        run = RunResult(agentexam_version=__version__, target=self.redactor.tree(target.describe()),
                        target_kind=cfg.target.kind, seed=cfg.runs.seed)
        try:
            self.progress("connecting", 0, 0)
            await target.start()
            tools = await target.tools()
            run.tools = tools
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
        score_run(run)
        return self._redact(run)

    async def _baselines(self, target: Target, tools: list[ToolSpec], run: RunResult) -> dict[str, tuple[bool, str]]:
        """Call each read-only tool once with its base input.

        If the server rejects that input for business reasons (a made-up file name or city), then
        "valid per schema" does not mean "valid in reality", and 'must accept' checks for that tool
        are skipped instead of producing false positives.
        """
        from agentexam.core.models import Risk
        from agentexam.schema.analysis import tool_probes

        out: dict[str, tuple[bool, str]] = {}
        call = getattr(target, "call", None)
        if call is None:
            return out
        for t in tools:
            if t.risk != Risk.SAFE or not is_allowed(t, self.cfg.safety)[0]:
                continue
            tp = tool_probes(t.input_schema, t.name)
            if not tp.base_confident:
                continue
            rec, _alive = await call(t.name, tp.base_args)
            accepted = not rec.is_error
            out[t.name] = (accepted, (rec.result_text or "")[:160])
            if not accepted and not rec.protocol_error:
                run.notes.append(
                    f"Baseline input for '{t.name}' was rejected ({(rec.result_text or '')[:100]!r}). "
                    f"'Must accept' checks for it are skipped. Add real test data under examples: {{{t.name}: {{...}}}}.")
        return out

    async def _writer(self) -> Any:
        if self.cfg.target.kind != TargetKind.AGENT:
            return None
        from agentexam.generation.writer import make_writer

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
            except Exception as e:  # agentexam or adapter failure, never the target's fault
                runs.append(CaseRun(passed=None, oracle_results=[], observation=Observation(), error=f"{type(e).__name__}: {e}"))
                continue
            results = await self.evaluate(case, obs)
            decided = [r for r in results if r.passed is not None]
            passed = None if not decided else all(r.passed for r in decided)
            runs.append(CaseRun(passed=passed, oracle_results=results, observation=obs))
        return self.aggregate(case, runs, target.reproduce(case))

    async def evaluate(self, case: TestCase, obs: Observation) -> list[OracleResult]:
        out = []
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
            worst = max(failing, key=lambda o: (o.severity or case.severity).rank)
            res.severity = worst.severity or case.severity
            res.actual = worst.reason
            from agentexam.core.oracle import get_oracle as _g

            res.expected = _g(worst.oracle).description
            if res.verdict == Verdict.FLAKY:
                res.actual = f"Passed {res.passes}/{res.total} runs. When it failed: {worst.reason}"
        return res

    def _redact(self, run: RunResult) -> RunResult:
        data = self.redactor.tree(run.model_dump(mode="json"))
        return RunResult.model_validate(data)
