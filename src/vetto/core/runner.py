"""Plans and executes test cases, applies oracles, aggregates repeats into verdicts."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import random
import shlex
import signal
import tempfile
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp.client.stdio import get_default_environment

from vetto import __version__
from vetto.analysis import definitions, environment, poisoning, usability
from vetto.config import Config, ConfigError, Redactor, Scenario, sandbox_problem
from vetto.core import canary, coverage, inside, scenario
from vetto.core.conformance import (
    declined_cases,
    definition_cases,
    list_cases,
    output_cases,
    paging_check,
    request_cases,
    result_checks,
    silent_check,
    stability_checks,
)
from vetto.core.crashlog import HIDDEN_CRASH_FAILS, MISTAKES
from vetto.core.evidence import case_level, level_of, stamp
from vetto.core.frames import as_message
from vetto.core.http_probes import http_cases
from vetto.core.ledger import Ledger
from vetto.core.models import (
    OWN_WORDS,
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
    ToolCall,
    ToolSpec,
    Verdict,
)
from vetto.core.oracle import OracleContext, get_oracle
from vetto.core.plan import Plan, Rehearsal
from vetto.core.probes import MESSAGES, message_result, wire_cases
from vetto.core.scoring import score_run
from vetto.core.technique import GenerationContext, all_techniques
from vetto.core.toolspec import says_failed
from vetto.rules import RULES, applies, cite
from vetto.safety import DESCRIBED, is_allowed
from vetto.targets.base import CaseSkipped, Target
from vetto.targets.http import AT_ONCE, is_local
from vetto.targets.startup import EndsAlone
from vetto.techniques._common import new_case, refs

ProgressFn = Callable[[str, int, int], None]
MAX_SHOWN = 2000  # characters of a resource or a prompt kept in run.json
RESET_SECONDS, CLEAN_SECONDS = 60.0, 60.0
MAX_SILENT = 3  # resources, prompts and completion: give up on a method after so many cases without an answer


# within one tool, what to try first when time is short: what most often breaks a server comes early
_FIRST = {t: i for i, t in enumerate(["expect", "protocol", "resources", "prompts", "boundary", "negative", "security", "hostile_files",
                                      "equivalence", "completion", "concurrency"])}


def by_value(cases: list[TestCase]) -> list[TestCase]:
    """The order for a limited time. Checks that send nothing, then rounds: the first case of every technique for every
    field of every tool, then the second one, and so on. So each tool is touched before any tool is finished. A range is
    tested from its ends: just outside it, then on its limits."""
    groups: dict[tuple[Any, ...], list[int]] = {}
    for i, c in enumerate(cases):
        groups.setdefault((c.technique, c.calls[0].tool if c.calls else "", c.meta.get("field")), []).append(i)
    turn = {i: min(at, len(group) - 1 - at) if key[0] == "boundary" else at
            for key, group in groups.items() for at, i in enumerate(group)}
    return [cases[i] for i in sorted(turn, key=lambda i: (bool(cases[i].calls), turn[i], _FIRST.get(cases[i].technique, 99), i))]


def _cut(case: TestCase, cfg: Config, why: str = "it was not reached") -> CaseResult:
    return CaseResult(case=case, verdict=Verdict.SKIPPED, severity=case.severity,
                      skip_reason=f"{coverage.TIME_LIMIT}{why} after {cfg.runs.max_seconds:g} s. --full runs everything")


def one_message(noise: list[str]) -> int:
    """How many of the lines on stdout make up one JSON-RPC message, when a server prints it with line breaks. 0: none do."""
    for i, line in enumerate(noise):
        if line.startswith("{"):
            for n in range(2, len(noise) - i + 1):
                if as_message(" ".join(noise[i:i + n]).encode()):
                    return n
    return 0


def build_target(cfg: Config) -> Target:
    from vetto.targets.mcp_server import MCPServerTarget

    assert cfg.target.mcp
    target = MCPServerTarget(cfg.target.mcp, timeout=cfg.runs.timeout_seconds)
    target.believe = cfg.safety.allow_described
    return target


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
    """Say which tools are called only because their name or their description reads like a read, before anything runs.

    Annotations are the server's own declaration; this is vetto's guess. A wrong guess here is the one
    way a default scan can change data, so it must be visible, with the line that turns it off.
    """
    guessed = [t.name for t in tools if t.risk == Risk.SAFE and t.risk_reason.startswith(("name ", "its description "))
               and t.name not in cfg.safety.tool_allowlist and t.name not in cfg.safety.tool_denylist]
    if not guessed:
        return []
    shown = ", ".join(guessed[:12]) + (f" and {len(guessed) - 12} more" if len(guessed) > 12 else "")
    return [f"Called as read-only because of the name or the description alone (no readOnlyHint): {shown}. "
            "If one of them changes data, add it to safety.tool_denylist."]


def skipped_tool_results(cfg: Config, tools: list[ToolSpec], kind: TargetKind, book: Ledger | None = None) -> list[CaseResult]:
    out = []
    for t in tools:
        ok, why = is_allowed(t, cfg.safety)
        if ok:
            continue
        if book is not None and book.account and t.name not in cfg.safety.tool_denylist:
            why = book.why_not(t)
        case = TestCase(technique="protocol",
                        title=f"{t.name} · not executed (safety policy)",
                        rationale="vetto does not call tools that may change data unless you allow it.",
                        target_kind=kind, calls=[], severity=Severity.INFO, tags=[t.name, "skipped"])
        out.append(CaseResult(case=case, verdict=Verdict.SKIPPED, skip_reason=why, severity=Severity.INFO))
    return out


def expect_cases(cfg: Config) -> list[TestCase]:
    """The calls under expect:, whose answers the user knows."""
    return [new_case("expect", f"{e.tool} · expected answer for {json.dumps(e.arguments, ensure_ascii=False, sort_keys=True)[:80]}",
                     "vetto.yaml says what this call has to return.", [ToolCall(tool=e.tool, arguments=e.arguments, label="expected answer")],
                     refs("no_crash", "no_unhandled_exception", "expected", "schema_conformance", expected=e.model_dump(
                         include={"exact", "contains", "regex", "json_schema"}, exclude_none=True, by_alias=True)),
                     severity=Severity.HIGH, tags=[e.tool], meta={"tool": e.tool}) for e in cfg.expect]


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


def fill_values(cfg: Config, tools: list[ToolSpec], surface: Surface | None = None) -> list[str]:
    """Put each of cfg.values into the examples of everything that has a parameter of that name. Says where it went.
    A tool that may write is left out, also when it may be called: it could write over the file somebody named for reading."""
    from vetto.schema.analysis import resolve, types_of

    takes: dict[str, dict[str, Any]] = {t.name: resolve(t.input_schema or {}, t.input_schema or {}).get("properties") or {} for t in tools}
    for i in [*surface.prompts, *surface.templates] if surface else []:
        takes.setdefault(i.id, {a["name"]: {"type": "string"} for a in i.arguments})
    said = []
    writes = {t.name for t in tools if t.risk != Risk.SAFE and t.name not in cfg.safety.tool_allowlist}
    for name, value in cfg.values.items():
        where = [n for n, fields in takes.items() if name in fields and n not in writes]
        if not where and any(name in takes[n] for n in writes):
            said.append(f"Only tools that may write have a parameter called '{name}', so that example is not used. Use examples: in vetto.yaml.")
            continue
        for n in where:
            field = resolve(takes[n][name], next((t.input_schema or {} for t in tools if t.name == n), {}))
            typed = value
            if isinstance(value, str) and types_of(field) and "string" not in types_of(field):
                with contextlib.suppress(ValueError):
                    typed = json.loads(value)
            cfg.examples.setdefault(n, {}).setdefault(name, typed)
        said.append(f"The example for '{name}' is used by {', '.join(where[:4])}{f' and {len(where) - 4} more' if len(where) > 4 else ''}."
                    if where else f"Nothing in this server has a parameter called '{name}', so that example is not used.")
    return said


class Runner:
    def __init__(self, cfg: Config, progress: ProgressFn | None = None) -> None:
        self.cfg = cfg
        self.progress = progress or (lambda msg, i, n: None)
        self.redactor = Redactor.from_config(cfg)
        self.octx = OracleContext(config=cfg)
        self._confirmations = 0
        self.say: Callable[[str], None] = lambda text: None  # one line for the user before the checks start
        self._deadline: float | None = None
        self._took: list[float] = []  # seconds each baseline call took
        self.book = Ledger(cfg)  # what vetto makes on the server, and the gate that every tool call passes
        self._no_writes = ""  # why no tool that writes may be called any more
        self.locks = False  # the run is for `vetto lock`: it keeps what the server lists
        self._slow: tuple[str, dict[str, Any], float] | None = None  # the read-only tool that took longest, for a cancellation

    def _left(self, share: float = 1.0) -> float | None:
        """Seconds left of runs.max_seconds, or of a share of it. None: no limit."""
        limit = self.cfg.runs.max_seconds
        return None if self._deadline is None or limit is None else max(0.0, self._deadline - limit * (1 - share) - time.monotonic())

    async def _within(self, share: float, target: Target, work: Awaitable[None]) -> None:
        """Preparation gets a share of the time. What it does not reach is left out."""
        try:
            async with asyncio.timeout(self._left(share)):
                await work
        except TimeoutError:  # the server may still be busy with the last call
            await target.fresh()

    def _announce(self, cases: list[TestCase]) -> None:
        """How long the checks will take, from how fast the tools just answered."""
        calls = sum(len(c.calls or []) for c in cases)
        guess = 2 + calls * (sum(self._took) / len(self._took) if self._took else 0.01) * 1.2
        left = self._left()
        limited, seconds = left is not None and guess > left, guess if left is None else min(guess, left)
        self.say(f"{len(cases)} checks, about " + (f"{seconds / 60:.0f} min" if seconds > 90 else f"{max(5, round(seconds, -1)):.0f} s")
                 + (" (the time limit; --full runs everything)" if limited else ", longer if a tool hangs"))

    def _prepared(self, plant: bool = True) -> tuple[Target, RunResult]:
        cfg, launch_notes = self.cfg, list[str]()
        if problem := sandbox_problem(cfg):
            raise ConfigError(problem)
        if plant and cfg.target.mcp is not None and "security" in cfg.techniques and canary.why_not(cfg) == ("", ""):
            cfg.target.mcp._canary = canary.plant()
            for value in cfg.target.mcp._canary.values():
                self.redactor.add_literal(value, "<vetto:canary>")
        if cfg.target.mcp is not None and cfg.target.mcp.transport == "stdio" and cfg.target.mcp.command:
            from vetto.targets.mcp_conn import resolve_interpreter

            cfg.target.mcp.command, why = resolve_interpreter(cfg.target.mcp.command)
            launch_notes += [why] if why else []
        target = build_target(cfg)
        target.offer_client(cfg.runs.offer_client_features)
        target.refuse, self.book.call = self.book.refuse, getattr(target, "call", self.book.call)
        return target, RunResult(vetto_version=__version__, target=self.redactor.tree(target.describe()),
                                 target_kind=cfg.target.kind, seed=cfg.runs.seed, notes=launch_notes)

    async def run(self, cases: list[TestCase] | None = None) -> RunResult:
        cfg = self.cfg
        from vetto.schema.analysis import set_examples
        from vetto.targets.mcp_conn import UnsupportedProtocol

        set_examples({})  # an earlier scan in this process may have left its own
        target, run = self._prepared(cases is None)
        try:
            self.progress("connecting", 0, 0)
            await target.start()
            if cfg.runs.max_seconds:  # a first download does not count
                self._deadline = time.monotonic() + cfg.runs.max_seconds
            tools = await target.tools()
            run.tools = tools
            self.book.know(tools)
            self.progress("listing what the server declares", 0, 0)
            surface = await target.surface()
            run.surface = self.octx.extra["surface"] = surface
            for line in fill_values(cfg, tools, surface):
                self.say(line)
                run.notes.append(line)
            run.notes += example_problems(cfg.examples, tools, surface)
            planned, hints = cases is None, dict[str, CaseResult]()
            await self._hints(0.1, target, tools, hints, planned)  # the very first calls: what they change is still there
            if cases is None:
                await self._within(0.2, target, self._harvest(target, tools, run))
            if cases is None:
                self.progress("planning", 0, 0)
                cases = self._cases(run)
            await self._hints(0.3, target, tools, hints, planned)  # now with ids that exist, and nothing has written yet
            self.progress("baseline calls", 0, 0)
            await self._within(0.5, target, self._baselines(target, tools, run))
            called = await self._writes(target, run) if planned else set()
            await self._hints(0.7, target, tools, hints, planned, twice=True)
            run.results += hints.values()
            run.results += skipped_tool_results(cfg, [t for t in tools if t.name not in called], cfg.target.kind, self.book)
            self._announce(cases)
            silent: Counter[str] = Counter()  # requests in a row that got no answer, by method
            todo, total = by_value(cases) if self._deadline else list(cases), len(cases)
            raw = planned and "protocol" in cfg.techniques and cfg.target.mcp is not None
            untouched = {c.calls[0].tool for c in todo if c.calls}
            if planned and "concurrency" in cfg.techniques and (mcp := cfg.target.mcp) and mcp.transport == "http" and not is_local(mcp.url):
                run.notes.append(f"Parallel calls were not tested: vetto sends a server that is not on this computer {AT_ONCE} requests at a time.")
            while todo:
                case = todo.pop(0)
                if self._left(0.8 if raw and not untouched else 1.0) == 0:  # every tool was tried: the raw messages get their share
                    run.results += [_cut(c, cfg) for c in (case, *todo)]
                    break
                self.progress(case.title, total - len(todo), total)
                method = case.calls[0].method if case.calls else TOOL_CALL
                untouched -= {c.tool for c in case.calls or []}
                if self._no_writes and any(c.method == TOOL_CALL and (t := self.book.tools.get(c.tool)) and t.risk != Risk.SAFE for c in case.calls or []):
                    res = CaseResult(case=case, verdict=Verdict.SKIPPED, severity=case.severity, skip_reason=self._no_writes)
                elif method == TOOL_CALL or silent[method] < MAX_SILENT:
                    res = await self._in_time(target, case)
                    late = any(st.record.timed_out for x in res.runs for st in x.observation.steps)
                    silent[method] = silent[method] + 1 if late else 0
                    if late and self._deadline:  # each case of a tool that hangs costs a minute: the others go first
                        todo.sort(key=lambda c, name=case.calls[0].tool: bool(c.calls) and c.calls[0].tool == name)  # type: ignore[index, misc]
                else:
                    res = CaseResult(case=case, verdict=Verdict.SKIPPED, severity=case.severity, skip_reason=(
                        f"{MAX_SILENT} {method} cases in a row got no answer in time, so vetto stopped sending them"))
                run.results.append(res)
            if planned and surface is not None and "protocol" in cfg.techniques:
                run.results += result_checks(target.answers(), surface, cfg.target.mcp.cli() if cfg.target.mcp else "")
                try:
                    async with asyncio.timeout(self._left()):
                        run.results += await self._stability(target, surface)
                        await self._declined(target, run)
                except TimeoutError:
                    run.results.append(_cut(TestCase(technique="protocol", title="lists on a second connection", rationale="",
                                                     target_kind=cfg.target.kind), cfg))
                await self._silent(target, run)
                if raw:
                    await self._raw_messages(target, surface, run)
            if planned and surface is not None:
                run.usability, run.list_size = usability.tips(surface), usability.size(surface)
                if "security" in cfg.techniques:
                    run.results += poisoning.scan(surface, cfg.target.mcp.cli() if cfg.target.mcp else "")
                    await self._environment(target, surface, run)
                await self._definitions(target, surface, run)
            run.results.append(self._stdout_check(target, run))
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

    async def _hints(self, share: float, target: Target, tools: list[ToolSpec], found: dict[str, CaseResult], planned: bool, twice: bool = False) -> None:
        if inside.tops and planned and "protocol" in self.cfg.techniques:
            allowed, cli = [t for t in tools if is_allowed(t, self.cfg.safety)[0]], self.cfg.target.mcp.cli() if self.cfg.target.mcp else ""
            self.progress("what tools with readOnlyHint change", 0, 0)
            await self._within(share, target, inside.honest(self.book.call, allowed, found, cli, twice))

    def _cases(self, run: RunResult) -> list[TestCase]:
        cfg, surface = self.cfg, run.surface
        cases, notes = generate_cases(cfg, run.tools, surface=surface)
        run.notes += notes
        if surface is not None:
            if "protocol" in cfg.techniques:
                allowed = [t for t in run.tools if is_allowed(t, cfg.safety)[0]]
                cases = [*definition_cases(surface), *request_cases(surface, cfg), *cases, *output_cases(allowed, cases)]
            cases = [*list_cases(surface), *cases]
        return cases + expect_cases(cfg)

    async def _lists(self, compare: bool = False) -> RunResult:
        """Start the server and read its lists. No tool is called."""
        from vetto.targets.mcp_conn import UnsupportedProtocol

        target, run = self._prepared()
        try:
            self.progress("connecting", 0, 0)
            await target.start()
            run.tools, run.surface = await target.tools(), await target.surface()
            if compare and run.surface is not None:
                await self._definitions(target, run.surface, run)
        except UnsupportedProtocol as e:
            run.surface = Surface(supported_versions=e.versions, unsupported=str(e))
        finally:
            await target.stop()
        return run

    async def listed(self) -> RunResult:
        """What the server says about itself, without the secrets vetto was given. No tool is called."""
        return self._redact(await self._lists())

    async def plan(self) -> Plan:
        """What run() would call, without calling it."""
        cfg, book, run = self.cfg, self.book, await self._lists()
        if run.surface and run.surface.unsupported:
            raise ConfigError(run.surface.unsupported)
        plan = Plan(run.tools)
        stand_in: Any = Rehearsal(plan, cfg, book)
        book.call, book.dry = stand_in.call, True
        book.know(run.tools)
        fill_values(cfg, run.tools, run.surface)
        with tempfile.TemporaryDirectory() as folder:  # the hostile files are written while the cases are made
            real, cfg.report.output_dir = cfg.report.output_dir, folder
            for harvested in (False, True):  # what goes out when no list shows an id, and then the rest
                if harvested:
                    plan.instead, plan.calls = plan.calls, []
                    await self._harvest(stand_in, run.tools, run)
                cases = self._cases(run)
                await self._baselines(stand_in, run.tools, run)
                for call in (c for case in cases for _ in range(case.repeats or cfg.runs.repeats) for c in case.calls or []):
                    await stand_in.call(call.tool, call.arguments, call.method)
            cfg.report.output_dir = real
        plan.instead = [c for c in plan.instead if c not in plan.calls]
        made, there = (json.dumps(str(Path(p).resolve()))[1:-1] for p in (folder, real))
        plan.calls = json.loads(json.dumps(plan.calls).replace(made, there))
        for sc in self._scenarios(run.tools):
            if why := book.cannot(sc):
                plan.why_not[sc.create] = why
            else:
                plan.why_not |= (await self._play(sc)).left_out
        for t in run.tools:
            plan.why_not.setdefault(t.name, book.why_not(t) if book.account else DESCRIBED if t.risk_reason == DESCRIBED else "vetto cannot tell whether it only reads" if t.risk == Risk.UNKNOWN
                                    else is_allowed(t, cfg.safety)[1].partition(";")[0])
        return plan

    def _scenarios(self, tools: list[ToolSpec]) -> list[Scenario]:
        """The accepted ones, and on a test account the drafts of the others. Those show whether the tools work, no more."""
        accepted, taken = self.cfg.scenarios, {s.create for s in self.cfg.scenarios}
        drafts = scenario.draft(tools) if self.book.account or inside.tops else []
        self.book.scenarios = [*accepted, *(s.model_copy(update={"holds": ()}) for s in drafts if s.create not in taken)]
        return self.book.scenarios

    async def _writes(self, target: Target, run: RunResult) -> set[str]:
        """The scenarios, and on a test account every other tool that writes one item. Returns the tools this tells about."""
        book, told = self.book, set[str]()
        for sc in self._scenarios(run.tools):
            self.progress(f"{sc.item}: create, read, update, delete", 0, 0)
            why = self._no_writes or book.cannot(sc) or ("the time limit ended first" if self._left(0.7) == 0 else "")
            plays = [await self._play(sc, why)]

            async def again(about: str, sc: Scenario = sc, plays: list[scenario.Play] = plays) -> Observation:
                if len(plays) == 1:  # one more item is enough for every fail of this scenario
                    await target.fresh()
                    plays.append(await self._play(sc))
                return plays[1].observed(about)

            for case, about in plays[0].cases():
                told |= {about} & set(book.tools)
                obs = plays[0].observed(about)
                if why or not obs.steps:
                    run.results.append(CaseResult(case=case, verdict=Verdict.SKIPPED, severity=case.severity, skip_reason=why or obs.meta["saw"]))
                else:
                    run.results.append(await self._judge(target, case, [await self._observed(case, obs)], lambda about=about: again(about)))  # type: ignore[misc]
            if self.cfg.safety.reset and not why:
                self._no_writes = await self._reset(target)
        for value in {v for _, v in book.foreign} if not self.cfg.harvest.show_values else ():
            self.redactor.add_literal(value, "<harvested:id>")
        run.notes += book.summary()
        return told

    async def _play(self, sc: Scenario, why: str = "") -> scenario.Play:
        """One go through a scenario. What it made is deleted at once, also after Ctrl+C, a time limit or a crash."""
        play = scenario.Play(sc, self.book)
        play.stopped = why
        try:
            async with asyncio.timeout(self._left(0.7)):
                await (play.run() if not why else asyncio.sleep(0))
        except TimeoutError:
            play.stopped = "the time limit ended first"
        except EndsAlone:
            raise
        except Exception as e:  # noqa: BLE001 - the server is gone, or the gate refused a call
            play.stopped = str(e) or type(e).__name__
        finally:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(CLEAN_SECONDS):
                    await self.book.clean()
        return play

    async def _reset(self, target: Target) -> str:
        """Run the user's own command that brings the test data back. Returns why no tool that writes may be called any more."""
        command, mcp, p = self.cfg.safety.reset or "", self.cfg.target.mcp, None
        self.progress("safety.reset", 0, 0)
        with tempfile.TemporaryFile() as out:  # not a pipe: a program that stays in the background would keep it open
            try:
                p = await asyncio.create_subprocess_exec(*shlex.split(command), stdin=asyncio.subprocess.DEVNULL, stdout=out, stderr=out,
                                                         env=get_default_environment() | (mcp.env if mcp else {}), cwd=mcp.cwd if mcp else None,
                                                         start_new_session=True)
                code = await asyncio.wait_for(p.wait(), RESET_SECONDS)
                why = f"it ended with the code {code}" if code else ""
            except (TimeoutError, OSError, ValueError) as e:
                why = str(e) or f"it did not end within {RESET_SECONDS:g} s"
            finally:
                if p and p.returncode is None:
                    os.killpg(p.pid, signal.SIGKILL)
            out.seek(0)
            said = out.read()[-300:].decode(errors="replace").strip()
        for item in self.book.items:  # an id may name something else from now on
            item.sure = False
        await target.fresh()
        return f"the command under safety.reset failed: {why}" + (f". It printed: {said}" if said else "") if why else ""

    async def _in_time(self, target: Target, case: TestCase) -> CaseResult:
        try:
            async with asyncio.timeout(self._left()):
                return await self.run_case(target, case)
        except TimeoutError:  # not judged: an answer that was cut off proves nothing
            return _cut(case, self.cfg, "it was still running")

    async def _raw_messages(self, target: Target, surface: Surface, run: RunResult) -> None:
        """Messages the SDK cannot send, each in a server process of its own, and then the rules that every message of the
        scan had to follow."""
        watch, cli = target.watch, self.cfg.target.mcp.cli() if self.cfg.target.mcp else ""
        assert watch is not None
        safe = {t.name for t in run.tools if t.risk == Risk.SAFE}
        logs = (watch.logged or {}).get("params", {})
        done: dict[str, CaseResult] = {}
        log_call = {k: logs.get(k) or {} for k in ("name", "arguments")} if logs.get("name") in safe else None
        mcp = self.cfg.target.mcp
        if mcp and mcp.transport == "http":
            cases = wire_cases(surface, self._slow, log_call, http=True, rough=self.cfg.safety.broken_messages or is_local(mcp.url))
            cases += http_cases(surface, mcp)
        else:
            cases = wire_cases(surface, self._slow, log_call)
        for breaks in (False, True):  # messages that follow the protocol, then the others: most servers take each lot well
            lot = [c for c in cases if c.meta["wire"] and c.meta.get("greet", True) and c.meta["breaks"] == breaks]
            self.progress("raw messages", 0, len(cases))
            with contextlib.suppress(Exception):
                async with asyncio.timeout(self._left(0.95)):
                    for case in await target.rehearse(lot):
                        if (res := await self.run_case(target, case)).verdict == Verdict.PASS:
                            done[case.id] = res
        for i, case in enumerate(cases):  # what did not go well there gets a server process of its own
            self.progress(case.title, i + 1, len(cases))
            run.results.append(done.get(case.id) or (
                _cut(case, self.cfg) if self._left(0.95) == 0 else await self._in_time(target, case)))
        for rule in MESSAGES:
            entry, broken = message_result(rule, watch, surface, run.tools, cli), rule in watch.broken
            if isinstance(entry, TestCase):
                entry, doubt = await self._again(target, entry)
                if broken and doubt:
                    entry = message_result(rule, watch, surface, run.tools, cli, doubt)
            if isinstance(entry, CaseResult):
                run.results.append(entry)

    async def _again(self, target: Target, case: TestCase) -> tuple[CaseResult, str]:
        """A case that should show again what was seen once. The text says why it did not: what was seen must not get lost."""
        self.progress(case.title, 0, 0)
        res = await self._in_time(target, case)
        return res, "" if res.verdict == Verdict.FAIL else "the time limit ended before vetto could repeat it" \
            if res.verdict == Verdict.SKIPPED else f"it did not happen again {self.anew}"

    async def _definitions(self, target: Target, surface: Surface, run: RunResult) -> None:
        """What the server lists, for the lock file or compared with it. What is not as it was is listed again by a fresh
        server process: a field that differs there too changes by itself."""
        from vetto.baseline import read_definitions

        old, version = read_definitions(self.cfg.report.baseline) if self.cfg.report.baseline else (None, "")
        if old is None and not self.locks:
            if self.cfg.report.baseline:
                case = TestCase(technique="security", title=definitions.TITLE, rationale=definitions.WHY, target_kind=self.cfg.target.kind,
                                meta={"feature": coverage.CHANGES, "unlock": "vetto lock writes it again"})
                run.results.append(CaseResult(case=case, verdict=Verdict.SKIPPED, skip_reason="the lock file is from a version of vetto "
                                              "that kept no definitions", severity=case.severity))
            return
        new = definitions.hashes(surface, self.cfg)
        if old is None or definitions.compare(old, new):
            self.progress("listing again in a fresh process", 0, 0)
            with contextlib.suppress(Exception):  # it does not start again: the first list stands
                await target.fresh()
                if (again := await target.surface()) is not None:
                    new = definitions.both(new, definitions.hashes(again, self.cfg))
        surface.definitions = new
        if old is not None:
            changes = definitions.compare(old, new)
            run.notes += [f"The list of {kind}s did not come to its end, so vetto did not compare it." for kind in old if kind not in new]
            run.results += definitions.results(changes, new, surface, self.cfg)
            if changes and version != surface.protocol_version:
                run.notes.append(f"The lock file was written with MCP {version}, and this run used {surface.protocol_version}. "
                                 "A server may describe the same tool in another way in each version.")

    async def diff(self) -> RunResult:
        """Only what the server says about itself, compared with the lock file. No tool is called."""
        from vetto.baseline import apply

        run = await self._lists(compare=True)
        ids = {r.fingerprint for r in run.results}  # the others are for findings of a scan
        apply(run, [w for w in self.cfg.waivers if w.id in ids], None)
        score_run(run)
        return self._redact(run)

    async def _environment(self, target: Target, surface: Surface, run: RunResult) -> None:
        """Did a value from the server's environment come back in anything the server sent during this scan?"""
        reason, unlock = canary.why_not(self.cfg)
        if reason or target.watch is None:
            case = TestCase(technique="security", title=environment.TITLE, rationale=environment.WHY, target_kind=self.cfg.target.kind,
                            meta={"feature": canary.FEATURE, "unlock": unlock})
            run.results.append(CaseResult(case=case, verdict=Verdict.SKIPPED, skip_reason=reason, severity=case.severity))
            return
        for entry in environment.checks(target.watch, surface, self.cfg, {}):
            if isinstance(entry, TestCase):
                case = entry
                entry, doubt = await self._again(target, case)
                if doubt:
                    entry = next(r for r in environment.checks(target.watch, surface, self.cfg, {case.title: doubt})
                                 if isinstance(r, CaseResult) and r.case.title == case.title)
            run.results.append(entry)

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

    async def _silent(self, target: Target, run: RunResult) -> None:
        """Errors that tell the model nothing. One is a fail when the server's log shows a crash that nobody raised, and a new
        process that has just answered this tool's ordinary input crashes in the same way."""
        from vetto.schema.analysis import tool_probes

        works = {t.name: t for t in run.tools if self.octx.extra.get("baselines", {}).get(t.name, (False,))[0]
                 and (t.risk == Risk.SAFE or not self._no_writes)}
        for tool, seen in [(t, s) for t, s in target.answers().items() if s.silent is not None]:
            proven: tuple[str, str] | None = None
            for found, args in [(f, a) for f, a in seen.crashes.items() if f[0] in MISTAKES][:3] if HIDDEN_CRASH_FAILS and tool in works else ():
                self.progress(f"{tool}: the same call in a new process", 0, 0)
                with contextlib.suppress(Exception):  # no time left, or no new process: it stays a note
                    async with asyncio.timeout(self._left()):
                        target.offer_client(self.cfg.runs.offer_client_features)
                        await target.fresh()
                        call: Any = target.call  # type: ignore[attr-defined]
                        rec, _ = await call(tool, tool_probes(works[tool].input_schema, tool).base_args)
                        if not (rec.is_error or rec.protocol_error or rec.timed_out):
                            await call(tool, args)
                            proven = found if target.crashed and target.crashed[0] == found[0] else None
                if proven:
                    break
            shown = proven or next(iter(seen.crashes), None)
            run.results.append(silent_check(tool, seen.crashes[shown] if shown else seen.silent or {}, proven, self.cfg.target.mcp.cli() if self.cfg.target.mcp else "", shown))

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

    def _stdout_check(self, target: Target, run: RunResult) -> CaseResult:
        noise = target.watch.noise if target.watch else []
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
            broken, version = one_message(noise), run.surface.protocol_version if run.surface else ""
            rule = "STDIO-002" if broken else "STDIO-001"
            res.actual = f"The server spreads a message over {broken} lines. {cite(rule, version)}" if broken else \
                f"The server printed {min(len(noise), 5)}+ non-protocol line(s) on stdout, e.g. {noise[0][:120]!r}."
            res.runs = [CaseRun(passed=False, observation=Observation(), oracle_results=[
                OracleResult(oracle="stdout_clean", passed=False, reason=res.actual, severity=Severity.MEDIUM, level=Evidence.FAIL,
                             evidence={"rule": rule, "spec": RULES[rule].url(version)} if applies(rule, version) else {})])]
            res.evidence = Evidence.FAIL
        return res

    async def _baselines(self, target: Target, tools: list[ToolSpec], run: RunResult) -> None:
        """Call each read-only tool once with its base input.

        If the server rejects that input for business reasons (a made-up file name or city), then
        "valid per schema" does not mean "valid in reality", and 'must accept' checks for that tool
        are skipped instead of producing false positives.
        """
        from vetto.schema.analysis import tool_probes

        call = getattr(target, "call", None)
        if call is None:
            return
        probes = [(t, tp) for t in tools if is_allowed(t, self.cfg.safety)[0]
                  and (tp := tool_probes(t.input_schema, t.name)).base_confident]
        # until a call was accepted, nothing is claimed about what a tool must accept
        out: dict[str, tuple[bool, str]] = {t.name: (False, "") for t, _ in probes}
        self.octx.extra["baselines"] = out
        for t, tp in probes:
            rec, _alive = await call(t.name, tp.base_args)
            self._took += [] if rec.timed_out else [rec.latency_ms / 1000]
            accepted = not (rec.is_error or rec.protocol_error or rec.timed_out or says_failed(rec.result_text or ""))
            out[t.name] = (accepted, (rec.result_text or "")[:160])
            if accepted and t.risk == Risk.SAFE and rec.latency_ms / 1000 > (self._slow[2] if self._slow else 0):
                self._slow = (t.name, tp.base_args, rec.latency_ms / 1000)
            if not accepted and not rec.protocol_error:
                run.notes.append(
                    f"Baseline input for '{t.name}' was rejected ({(rec.result_text or '')[:100]!r}). "
                    f"'Must accept' checks for it are skipped. Add real test data under examples: {{{t.name}: {{...}}}}.")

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
            except EndsAlone:  # then no case can say anything
                raise
            except Exception as e:  # vetto or adapter failure, never the target's fault
                runs.append(CaseRun(passed=None, oracle_results=[], observation=Observation(), error=f"{type(e).__name__}: {e}"))
                continue
            runs.append(await self._observed(case, obs))
        return await self._judge(target, case, runs)

    async def _observed(self, case: TestCase, obs: Observation) -> CaseRun:
        results = await self.evaluate(case, obs)
        decided = [r for r in results if r.passed is not None]
        return CaseRun(passed=None if not decided else all(r.passed for r in decided), oracle_results=results, observation=obs)

    async def _judge(self, target: Target, case: TestCase, runs: list[CaseRun], again: Callable[[], Awaitable[Observation]] | None = None) -> CaseResult:
        """The result of a case. ``again`` repeats one that cannot simply be sent again, because it makes something."""
        for st in (st for r in runs for st in r.observation.steps if st.call.method != TOOL_CALL):
            st.record.result_text = st.record.result_text[:MAX_SHOWN]  # judged in full; a report needs no whole files
        res = self.aggregate(case, runs, target.reproduce(case))
        if res.verdict == Verdict.FAIL and res.evidence == Evidence.FAIL:
            await self._confirm(target, case, res, again)
        if res.verdict == Verdict.PASS:
            slow = [st.call.tool for r in runs for st in r.observation.steps if st.record.timed_out]
            if slow:  # no answer is not a pass: say the case was not decided
                res.verdict = Verdict.SKIPPED
                res.skip_reason = (f"'{slow[0]}' did not answer within {self.cfg.runs.timeout_seconds:g}s, though "
                                   "the server kept answering health checks. Not a finding; raise --timeout to test it.")
        return res

    @property
    def anew(self) -> str:
        """Where the second look at a fail happens: vetto cannot restart a server at an address."""
        mcp = self.cfg.target.mcp
        return "on a new connection to the same server" if mcp and mcp.transport == "http" else "in a fresh server process"

    async def _confirm(self, target: Target, case: TestCase, res: CaseResult, again_with: Callable[[], Awaitable[Observation]] | None = None) -> None:
        """Run a fail again in a fresh server process. One that does not come back is reported as a note.

        A crash left behind by an earlier case, or state that earlier cases built up, can make a call fail
        that is fine on its own. Only what a clean server does again counts as a fail."""
        raw = "wire" in case.meta or again_with is not None  # those are few, and start a process of their own
        if not raw and self._confirmations >= self.cfg.runs.max_confirmations:
            return
        self._confirmations += not raw
        try:
            if not raw:
                await target.fresh()
            before = self.octx.extra.get("surface")
            if case.meta.get("inspect"):  # judged from the surface: list everything again
                self.octx.extra["surface"] = await target.surface()
            try:
                obs = await (again_with() if again_with else target.execute(case))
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
        slow = any(st.record.timed_out for r in res.runs[:-1] for st in r.observation.steps)
        if first is not None and first.oracle == "no_crash" and not slow:
            # a dead process is a fact even when it needs the calls before it: it stays a fail. An answer that did not
            # come in time is none: a busy computer looks the same
            res.actual = (f"{res.actual} It did not happen again with this call alone {self.anew}, "
                          "so it may depend on earlier calls.")
            return
        res.verdict = Verdict.FLAKY
        res.evidence = Evidence.NOTE
        silent = sum(st.record.timed_out for st in obs.steps)
        if slow and silent:  # the same calls, and again no answer: only the health check went another way
            res.actual = (f"{silent} of {len(obs.steps)} calls got no answer {self.anew} either, but there the server still answered a "
                          f"health check. First run: {res.actual}")
            return
        res.actual = f"Did not happen again {self.anew}. First run: {res.actual}"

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
        # an error that vetto's own container caused says nothing about the server. What a payload proved stays true
        why = next((st.record.refused for st in obs.steps if st.record.refused), None)
        return [OracleResult(oracle="container", passed=None, reason=why[0])] if why and not any(
            r.passed is False and r.oracle == "security_not_executed" for r in out) else out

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
        dump = run.model_dump(mode="json")
        # A server can offer today's date or the word "medium" as a value. Hidden in the report's own dates and words as well,
        # it leaves a report that cannot be read back. And a value inside the name of a tool is no secret: the name shows it.
        self.redactor.keep |= OWN_WORDS | {dump["started_at"], dump["finished_at"] or ""} | {r.case.technique for r in run.results}
        names = [t.name for t in run.tools] + [p.id for p in (run.surface.prompts if run.surface else [])]
        self.redactor.masks = {v: m for v, m in self.redactor.masks.items() if not any(v in n for n in names)}
        out = RunResult.model_validate(self.redactor.tree(dump))
        if out.surface and run.surface:  # hashes, which the name of a field such as "token" must not hide
            out.surface.definitions = run.surface.definitions
        return out
