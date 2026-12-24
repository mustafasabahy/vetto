"""MCP server as a test target: tool calls are sent directly, no LLM involved."""

from __future__ import annotations

import json
import re
import shlex
import time
from typing import Any

from vetto.cassette import Cassette
from vetto.config import MCPTargetConfig
from vetto.core.models import (
    Observation,
    StepOutcome,
    TargetKind,
    TestCase,
    ToolCall,
    ToolCallRecord,
    ToolSpec,
)
from vetto.targets.base import Target
from vetto.targets.mcp_conn import MCPConnection

_ID_RE = re.compile(r'(?i)"?\b(?:[a-z_]*id)\b"?\s*[:=]\s*"?([A-Za-z0-9_\-]+)"?')


def extract_capture(rec: ToolCallRecord) -> Any:
    """Pull an identifier out of a create-style response (structured content first, then text)."""
    s = rec.structured
    if isinstance(s, dict):
        for key in ("id", *[k for k in s if k.lower().endswith("id")]):
            if key in s and isinstance(s[key], (str, int)):
                return s[key]
        for v in s.values():
            if isinstance(v, dict) and "id" in v:
                return v["id"]
    try:
        data = json.loads(rec.result_text)
        if isinstance(data, dict):
            for key in ("id", *[k for k in data if k.lower().endswith("id")]):
                if key in data:
                    return data[key]
    except (ValueError, TypeError):
        pass
    m = _ID_RE.search(rec.result_text or "")
    return m.group(1) if m else None


class MCPServerTarget(Target):
    kind = TargetKind.MCP_SERVER

    def __init__(self, cfg: MCPTargetConfig, timeout: float = 20.0, cassette: Cassette | None = None) -> None:
        self.cfg = cfg
        self.conn = MCPConnection(cfg, timeout=timeout)
        self.cassette = cassette
        self._tools: list[ToolSpec] = []

    async def start(self) -> None:
        if self.cassette and self.cassette.replaying_tools and self.cassette.has_tools():
            self._tools = self.cassette.tools()
            return
        await self.conn.connect()
        self._tools = await self.conn.list_tools()
        if self.cassette and self.cassette.recording:
            self.cassette.save_tools(self._tools)

    async def stop(self) -> None:
        await self.conn.close()

    async def tools(self) -> list[ToolSpec]:
        return self._tools

    def describe(self) -> dict[str, Any]:
        return {"kind": "mcp_server", "transport": self.cfg.transport, "target": self.cfg.label()}

    async def call(self, tool: str, args: dict[str, Any]) -> tuple[ToolCallRecord, bool]:
        """Returns (record, server_alive_after)."""
        if self.cassette and self.cassette.replaying_tools:
            hit = self.cassette.get_tool(tool, args)
            if hit is not None:
                return hit, True
        rec, _raw = await self.conn.call(tool, args)
        self._check_output_schema(tool, rec)
        alive = True
        if rec.protocol_error or rec.timed_out:
            alive = await self.conn.alive()
            if not alive:
                tail = self.conn.stderr_tail(15)
                if tail:
                    rec.result_text = (rec.result_text + "\n[server stderr]\n" + tail).strip()
                await self.conn.reconnect()
                await self.conn.list_tools()
        if self.cassette and self.cassette.recording:
            self.cassette.put_tool(tool, args, rec)
        return rec, alive

    def _check_output_schema(self, tool: str, rec: ToolCallRecord) -> None:
        spec = next((t for t in self._tools if t.name == tool), None)
        if spec is None or not spec.output_schema or rec.is_error or rec.protocol_error or rec.timed_out:
            return
        if rec.structured is None:
            rec.output_schema_error = "tool declares an outputSchema but returned no structuredContent"
            return
        from vetto.schema.analysis import is_valid

        ok, why = is_valid(rec.structured, spec.output_schema)
        if not ok:
            rec.output_schema_error = why

    async def execute(self, case: TestCase) -> Observation:
        obs = Observation()
        t0 = time.perf_counter()
        captures: dict[str, Any] = {}
        if case.meta.get("concurrent"):
            await self._execute_concurrent(case, obs)
            obs.duration_ms = (time.perf_counter() - t0) * 1000
            return obs
        for call in case.calls or []:
            args = dict(call.arguments)
            for arg_name, cap in call.use_captures.items():
                if cap in captures:
                    args[arg_name] = captures[cap]
            rec, alive = await self.call(call.tool, args)
            schema_err = rec.output_schema_error
            if call.capture_as:
                captures[call.capture_as] = extract_capture(rec)
            obs.steps.append(StepOutcome(call=call.model_copy(update={"arguments": args}), record=rec,
                                         server_alive_after=alive, output_schema_error=schema_err))
        obs.duration_ms = (time.perf_counter() - t0) * 1000
        obs.meta["captures"] = captures
        return obs

    async def _execute_concurrent(self, case: TestCase, obs: Observation) -> None:
        import anyio

        calls = case.calls or []
        results: list[tuple[ToolCallRecord, bool] | None] = [None] * len(calls)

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
        target = shlex.quote(self.cfg.label())
        calls = case.calls or []
        concurrent = bool(case.meta.get("concurrent"))
        if len(calls) == 1 and not concurrent:
            args = json.dumps(calls[0].arguments, ensure_ascii=False)
            return f"vetto call {target} {calls[0].tool} {shlex.quote(args)}"
        steps = json.dumps([replay_step(c) for c in calls], ensure_ascii=False, separators=(",", ":"))
        return f"vetto replay {target} {shlex.quote(steps)}" + (" --concurrent" if concurrent else "")


def replay_step(call: ToolCall) -> dict[str, Any]:
    """The JSON form of one step for ``vetto replay``: only the fields that change what is sent."""
    step: dict[str, Any] = {"tool": call.tool, "arguments": call.arguments}
    if call.capture_as:
        step["capture_as"] = call.capture_as
    if call.use_captures:
        step["use_captures"] = call.use_captures
    return step
