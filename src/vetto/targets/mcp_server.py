"""MCP server as a test target: tool calls are sent directly, no LLM involved."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import time
from typing import Any

from mcp_types import MISSING_REQUIRED_CLIENT_CAPABILITY

from vetto.config import MCPTargetConfig
from vetto.core import inside
from vetto.core.crashlog import crash
from vetto.core.frames import Watch
from vetto.core.ledger import answer_of, as_asked, dicts, fields_of, plain, purpose
from vetto.core.models import (
    TOOL_CALL,
    Observation,
    Risk,
    StepOutcome,
    Surface,
    TargetKind,
    TestCase,
    ToolCall,
    ToolCallRecord,
    ToolSpec,
)
from vetto.core.probes import raw_command
from vetto.core.surface import LISTS, Page, items_of, raw_items, walk
from vetto.core.toolspec import Seen, usable_schema
from vetto.safety import DESCRIBED
from vetto.targets.base import CaseSkipped, Target
from vetto.targets.http import http_status
from vetto.targets.http_wire import play_http
from vetto.targets.mcp_conn import (
    Answer,
    MCPConnection,
    TargetUnreachable,
    raw_tool_to_spec,
    tool_to_spec,
)
from vetto.targets.wire import GRACE, Exchange, play

_ID_RE = re.compile(r'(?i)"?\b(?:[a-z_]*id)\b"?\s*[:=]\s*"?([A-Za-z0-9_\-]+)"?')


def extract_capture(rec: ToolCallRecord) -> Any:
    """The id in the answer of a create call: note_id for create_note, else "id", else the first other one, else one in a text."""
    own = plain(purpose(ToolSpec(name=rec.tool))[1]) + "id"
    found = [(plain(k), v) for d in dicts(answer_of(rec)) for k, v in d.items() if plain(k).endswith("id") and type(v) in (str, int)]
    if found:
        return min(found, key=lambda f: (f[0] != own, f[0] != "id"))[1]
    m = _ID_RE.search(rec.result_text or "")
    return m.group(1) if m else None


class MCPServerTarget(Target):
    kind = TargetKind.MCP_SERVER

    def __init__(self, cfg: MCPTargetConfig, timeout: float = 20.0) -> None:
        self.cfg = cfg
        self.conn = MCPConnection(cfg, timeout=timeout)
        self.conn.reads = lambda tool: {t.risk for t in self._tools if t.name == tool} == {Risk.SAFE}
        self.timeout = timeout
        self._restart = asyncio.Lock()  # concurrent calls that all see a dead server restart it once
        self._tools: list[ToolSpec] = []
        self._surface: Surface | None = None
        self._seen: dict[str, Seen] = {}
        self.needs_client: set[str] = set()
        self._limit = min(timeout, 10.0)  # for each answer to the raw client
        self._rehearsed: dict[str, Exchange] = {}
        self.believe = False  # safety.allow_described
        self._stays = False  # it was seen to go on when nobody asked it for anything
        self._parallel = False  # calls are running side by side, so a line in the log may belong to any of them

    @property
    def watch(self) -> Watch:
        return self.conn.watch

    async def start(self) -> None:
        await self.conn.connect()
        await self._list("tools/list")

    async def stop(self) -> None:
        await self.conn.dispose()

    async def _revive(self) -> None:
        """A new process after the server ended. Once in a scan vetto looks whether it also ends when nobody asks it for anything."""
        if self._stays or self.cfg.transport != "stdio":
            return await self.conn.reconnect()
        if alone := await self.conn.ends_alone():
            raise alone
        self._stays = True

    async def fresh(self) -> None:
        await self.conn.reconnect()
        self._surface = None

    def offer_client(self, on: bool) -> None:
        self.conn.offer_client = on

    def asked_client(self) -> list[str]:
        return sorted(self.conn.asked_client)

    async def tools(self) -> list[ToolSpec]:
        return self._tools

    async def surface(self) -> Surface:
        """Everything the server declares, listed once per connection."""
        for method in LISTS:
            await self._list(method)
        assert self._surface is not None
        return self._surface

    async def _list(self, method: str) -> None:
        if self._surface is None:
            hs = self.conn.handshake
            assert hs is not None
            self._surface = Surface(protocol_version=hs.version, handshake=hs.method, supported_versions=hs.supported,
                                    server_name=hs.server_name, server_version=hs.server_version,
                                    capabilities=hs.capabilities, instructions=hs.instructions)
        s = self._surface
        declared = s.declares(LISTS[method][1])
        if method in s.lists or (not declared and method != "tools/list"):
            return  # done, or nothing is promised and so there is nothing to ask for
        found, pages = await walk(self.conn.page, method, declared, s.protocol_version)
        s.lists[method] = found
        s.raw[method] = [i for p in pages for i in raw_items(p, method)]
        if found.died:
            await self._revive()
        if method == "resources/list":
            s.resources = items_of(pages, method)
        elif method == "resources/templates/list":
            s.templates = items_of(pages, method)
        elif method == "prompts/list":
            s.prompts = items_of(pages, method)
        else:
            self._take_tools(s, pages)
            if declared and found.error is not None and not s.tools and not found.died and found.error_code != -32603:
                # nothing to test, and nothing proven against the server: say so, do not report a clean run
                raise TargetUnreachable(f"MCP server '{self.cfg.label()}' declares tools but does not list them: "
                                        f"{found.error}")

    def _take_tools(self, s: Surface, pages: list[Page]) -> None:
        for p in pages:
            raw = raw_items(p, "tools/list")
            s.raw_tools += raw
            s.tools += [tool_to_spec(t) for t in p.parsed.tools] if p.parsed is not None else map(raw_tool_to_spec, raw)
        for t in s.tools:
            t.input_schema = usable_schema(t.input_schema, t.name)
            if self.believe and t.risk_reason == DESCRIBED:
                t.risk, t.risk_reason = Risk.SAFE, "its description says that it only reads, and --allow-described believes it"
        used = {t.name for t in s.tools}
        s.ignored_tools = {n: "its x-mcp-header annotation is invalid, so an MCP client must leave the tool out"
                           for n in s.tool_names if n not in used}
        self._tools = s.tools

    def answers(self) -> dict[str, Seen]:
        return self._seen

    async def list_ids(self, method: str) -> list[str] | None:
        version = self.conn.handshake.version if self.conn.handshake else ""
        found, pages = await walk(self.conn.page, method, True, version)
        if not found.complete:
            return None
        return [str(t.get(LISTS[method][2], "")) for p in pages for t in raw_items(p, method)]

    def describe(self) -> dict[str, Any]:
        return {"kind": "mcp_server", "transport": self.cfg.transport, "target": self.cfg.label()}

    async def call(self, tool: str, args: dict[str, Any], method: str = TOOL_CALL,
                   timeout: float | None = None) -> tuple[ToolCallRecord, bool]:
        """Returns (record, server_alive_after)."""
        if method == TOOL_CALL:
            self._allow(tool, args)
        start, before = os.path.getsize(self.conn.stderr_path), inside.counters() if inside.tops else []
        rec, answer = await self.conn.call(tool, args, timeout, method)
        self.crashed = None
        if before and (rec.is_error or rec.protocol_error or rec.timed_out):
            rec.refused = inside.cause(before, f"{rec.result_text}\n{rec.protocol_error}\n{self.conn.log_since(start)}", args)
        if status := http_status(rec.protocol_error_code):
            rec.refused = (f"HTTP {status} came back instead of an MCP answer, from the server or from a proxy in front of it", "")
        if method == TOOL_CALL:
            self._check_output_schema(tool, rec, answer)
            (seen := self._seen.setdefault(tool, Seen())).add(args, rec, answer)
            if rec.is_error and rec.result_text == f"Error executing tool {tool}" and not rec.refused:  # all that the Python SDK says of an exception
                seen.silent = seen.silent or args
                if not self._parallel and (found := crash(self.conn.log_since(start), tool)):
                    self.crashed = found
                    seen.crashes.setdefault(found, args)
            if rec.protocol_error_code == MISSING_REQUIRED_CLIENT_CAPABILITY:
                self.needs_client.add(tool)
            if status == 500 and not self._parallel and self.conn.reads(tool):
                await self._breaks_on(tool, args, seen, timeout)
        alive = True
        if rec.protocol_error or rec.timed_out:
            # after a timeout the server may still be busy with calls queued behind this one (a handler that
            # blocks its event loop for a while): give the health check as long as a call gets
            alive = await self.conn.alive(self.timeout if rec.timed_out else 0)
            if not alive:
                tail = self.conn.stderr_tail(15)
                if tail:
                    rec.result_text = (rec.result_text + "\n[server stderr]\n" + tail).strip()
                async with self._restart:
                    if not await self.conn.alive():
                        await self._revive()
        return rec, alive

    async def _breaks_on(self, tool: str, args: dict[str, Any], seen: Seen, timeout: float | None) -> None:
        """HTTP 500 for this input again, while the tool works in between: then it is the input, not a proxy that had a bad moment."""
        if seen.breaks_on is not None or seen.good in (None, args) or seen.tries == 3:
            return
        seen.tries += 1
        between, _ = await self.conn.call(tool, seen.good or {}, timeout)
        if not (between.is_error or between.protocol_error or between.timed_out):
            again, _ = await self.conn.call(tool, args, timeout)
            seen.breaks_on = args if http_status(again.protocol_error_code) == 500 else None

    def _allow(self, tool: str, args: dict[str, Any]) -> None:
        if self.refuse is not None and (why := self.refuse(tool, args)):
            raise CaseSkipped(f"vetto did not call {tool}: {why}")

    def _check_output_schema(self, tool: str, rec: ToolCallRecord, answer: Answer | None) -> None:
        spec = next((t for t in self._tools if t.name == tool), None)
        if spec is None or not spec.output_schema or rec.is_error or rec.protocol_error or rec.timed_out:
            return
        if rec.structured is None and "structuredContent" not in (answer.raw if answer else {}):
            rec.output_schema_error = "tool declares an outputSchema but returned no structuredContent"
            return
        from vetto.schema.formats import output_problem

        rec.output_schema_error, rec.output_level = output_problem(rec.structured, spec.output_schema)

    async def execute(self, case: TestCase) -> Observation:
        obs = Observation()
        t0 = time.perf_counter()
        captures: dict[str, Any] = {}
        shown: dict[str, Any] = {}  # the fields of the answers so far, for "item.version"
        if "wire" in case.meta:
            await self._raw(case, obs)
            return obs
        self._parallel = bool(case.meta.get("concurrent"))
        if self._parallel:
            await self._execute_concurrent(case, obs)
            self._parallel = False
            obs.duration_ms = (time.perf_counter() - t0) * 1000
            return obs
        for call in case.calls or []:
            args = dict(call.arguments)
            for arg_name, cap in call.use_captures.items():
                name, _, field = cap.strip("[]").partition(".")
                if (value := shown.get(field) if field else captures.get(name)) is None:
                    raise CaseSkipped(f"'{call.tool}' needs '{arg_name}', and no answer before it gave one")
                if spec := next((t for t in self._tools if t.name == call.tool), None):
                    value = as_asked(value, fields_of(spec)[0].get(arg_name, {}), spec.input_schema or {})
                args[arg_name] = [value] if cap.startswith("[") else value
            rec, alive = await self.call(call.tool, args, call.method, case.meta.get("timeout"))
            schema_err = rec.output_schema_error
            if call.capture_as:
                captures[call.capture_as] = extract_capture(rec)
            shown |= {plain(k): v for d in dicts(answer_of(rec)) for k, v in d.items() if v is not None}
            obs.steps.append(StepOutcome(call=call.model_copy(update={"arguments": args}), record=rec,
                                         server_alive_after=alive, output_schema_error=schema_err))
        obs.duration_ms = (time.perf_counter() - t0) * 1000
        obs.meta["captures"] = captures
        return obs

    async def _raw(self, case: TestCase, obs: Observation) -> None:
        """A script for the raw client. On stdio the connection of the scan is closed first: a server may not run twice at once."""
        if why := case.meta.get("why_not"):
            raise CaseSkipped(why)
        ex = self._rehearsed.pop(case.id, None)
        if ex is None:
            script, greet = case.meta["wire"], case.meta.get("greet", True)
            [ex] = await self._play([script], greet, case.meta.get("grace", GRACE))
            if ex.ended and self.cfg.transport == "stdio" and not self._stays:
                await self._revive()
            # what a server answers to a broken message is no sample of how it speaks, but a secret in it is a secret
            self.watch.add(ex.watch, script, greet, only_leaks=bool(case.meta.get("breaks")))
        obs.exchange, obs.meta = ex, {"limit": self._limit, "messages": ex.shown()}

    async def _play(self, scripts: list[list[Any]], greet: bool, grace: float) -> list[Exchange]:
        for m in (m for script in scripts for m in script if isinstance(m, dict) and m.get("method") == TOOL_CALL):
            params = m.get("params")
            self._allow(str(params.get("name")), params.get("arguments") or {}) if isinstance(params, dict) else None
        hs = self.conn.handshake
        assert hs is not None
        if self.cfg.transport == "http":
            return await play_http(self.cfg, hs.version, scripts, greet=greet, limit=self._limit, capabilities=hs.capabilities)
        await self.conn.close()
        return await play(self.cfg, hs.version, scripts, greet=greet, limit=self._limit, capabilities=hs.capabilities, grace=grace)

    async def rehearse(self, cases: list[TestCase]) -> list[TestCase]:
        """One server process for all of them, which is much faster. ``execute`` takes the exchange of those that went well
        from here, once, and gives every other case a process of its own."""
        played = await self._play([c.meta["wire"] for c in cases], True, max(c.meta.get("grace", GRACE) for c in cases))
        if not cases[0].meta["breaks"]:
            self.watch.add(played[0].watch)
        elif played[0].watch.leaks:  # which message was it? Each case alone tells
            return []
        self._rehearsed = {c.id: ex for c, ex in zip(cases, played, strict=False) if ex.hello and not (ex.ended or ex.silent)}
        return [c for c in cases if c.id in self._rehearsed]

    async def _execute_concurrent(self, case: TestCase, obs: Observation) -> None:
        import anyio

        calls = case.calls or []
        results: list[tuple[ToolCallRecord, bool] | None] = [None] * len(calls)
        for c in calls:  # before the first of them goes out
            self._allow(c.tool, c.arguments)

        async def one(i: int) -> None:
            results[i] = await self.call(calls[i].tool, dict(calls[i].arguments))

        async with anyio.create_task_group() as tg:
            for i in range(len(calls)):
                tg.start_soon(one, i)
        for call, res in zip(calls, results, strict=True):
            assert res is not None
            obs.steps.append(StepOutcome(call=call, record=res[0], server_alive_after=res[1],
                                         output_schema_error=res[0].output_schema_error))

    def reproduce(self, case: TestCase) -> str:
        """One command that repeats the case. Sequences and concurrent calls need one session, so they use
        ``vetto replay``: separate ``vetto call`` lines would each start a fresh server and lose its state."""
        target = self.cfg.cli()
        if show := case.meta.get("show"):
            return str(show)
        if "wire" in case.meta:
            return raw_command(target, case.meta["wire"], case.meta.get("greet", True))
        if case.meta.get("inspect"):  # no call to repeat: list everything again
            return f"vetto scan {target} -t protocol"
        calls = case.calls or []
        concurrent = bool(case.meta.get("concurrent"))
        offers = " --offer-client-features" if self.conn.offer_client else ""
        if len(calls) == 1 and calls[0].method == TOOL_CALL and not concurrent and not offers:
            args = json.dumps(calls[0].arguments, ensure_ascii=False)
            return f"vetto call {target} {shlex.quote(calls[0].tool)} {shlex.quote(args)}"
        steps = json.dumps([replay_step(c) for c in calls], ensure_ascii=False, separators=(",", ":"))
        return f"vetto replay {target} {shlex.quote(steps)}" + (" --concurrent" if concurrent else "") + offers


def replay_step(call: ToolCall) -> dict[str, Any]:
    """The JSON form of one step for ``vetto replay``: only the fields that change what is sent."""
    step: dict[str, Any] = {"tool": call.tool, "arguments": call.arguments}
    if call.method != TOOL_CALL:
        step["method"] = call.method
    if call.capture_as:
        step["capture_as"] = call.capture_as
    if call.use_captures:
        step["use_captures"] = call.use_captures
    return step
