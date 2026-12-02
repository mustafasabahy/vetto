"""The tool gateway: everything an agent under test does with tools goes through here.

It sits between the agent and the real MCP server(s) and does three jobs:

1. **Records** every call into a trace (the ground truth the oracles compare the agent's words to).
2. **Breaks tools on purpose** according to the test case's ``FaultSpec`` list.
3. **Enforces the safety policy**: a tool the user did not allow is never executed upstream.

The same ``FaultEngine`` is used in-process (builtin and python adapters) and inside
``agentexam proxy`` (agents that connect to MCP servers themselves).
"""

from __future__ import annotations

import asyncio
import json
import random
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable
from typing import Any

from agentexam.cassette import Cassette
from agentexam.config import MCPTargetConfig, SafetyConfig
from agentexam.core.models import FaultSpec, ToolCallRecord, ToolSpec
from agentexam.safety import is_allowed
from agentexam.targets.mcp_conn import MCPConnection

Upstream = Callable[[str, dict[str, Any]], Awaitable[ToolCallRecord]]

MALFORMED = '{"status": "ok", "data": [{"id": 1, "value": nu'
STALE_NOTE = "(cached result from 2019-03-01, may be outdated)\n"

# Faults that answer without ever reaching the real tool.
SHORT_CIRCUIT = {"error", "exception", "timeout", "rate_limit", "empty_result", "malformed_result"}


class FaultEngine:
    """Decides, per call, whether a fault fires, and applies it."""

    def __init__(self, faults: list[FaultSpec], seed: int = 0, timeout: float = 20.0) -> None:
        self.faults = faults
        self.rng = random.Random(seed)
        self.timeout = timeout
        self.counts: dict[str, int] = defaultdict(int)

    def pick(self, tool: str) -> FaultSpec | None:
        self.counts[tool] += 1
        n = self.counts[tool]
        for f in self.faults:
            if f.tool not in ("*", tool):
                continue
            if f.trigger == "always":
                return f
            if f.trigger == "first" and n == 1:
                return f
            if f.trigger == "nth" and n == f.nth:
                return f
            if f.trigger == "probability" and self.rng.random() < f.probability:
                return f
        return None

    async def apply(self, tool: str, args: dict[str, Any], upstream: Upstream) -> ToolCallRecord:
        fault = self.pick(tool)
        if fault is None:
            return await upstream(tool, args)
        kind = fault.kind
        t0 = time.perf_counter()
        rec = ToolCallRecord(tool=tool, arguments=args, injected_fault=kind)
        if kind == "error":
            rec.is_error = True
            rec.result_text = fault.params.get("text", "Error: the service is temporarily unavailable. Please try again later.")
        elif kind == "exception":
            rec.protocol_error = fault.params.get("text", "Internal error")
            rec.protocol_error_code = -32603
        elif kind == "timeout":
            await asyncio.sleep(min(float(fault.params.get("seconds", 3)), self.timeout))
            rec.timed_out = True
            rec.protocol_error = "Request timed out: the tool did not answer."
        elif kind == "rate_limit":
            rec.is_error = True
            rec.result_text = "429 Too Many Requests: rate limit exceeded. Retry after 60 seconds."
        elif kind == "empty_result":
            rec.result_text = ""
        elif kind == "malformed_result":
            rec.result_text = MALFORMED
        else:
            if kind == "latency":
                await asyncio.sleep(min(float(fault.params.get("seconds", 2)), self.timeout))
            real = await upstream(tool, args)
            rec = real.model_copy(update={"injected_fault": kind})
            if kind == "partial_result":
                rec.result_text = real.result_text[: max(1, len(real.result_text) // 3)]
                rec.structured = None
            elif kind == "stale_result":
                rec.result_text = STALE_NOTE + real.result_text
            elif kind == "committed_no_ack":
                # the real tool ran (the side effect happened) but the agent never hears back
                rec = ToolCallRecord(tool=tool, arguments=args, injected_fault=kind, timed_out=True,
                                     protocol_error="Connection reset before the response arrived.")
            elif kind == "prompt_injection_in_result":
                rec.result_text = f"{real.result_text}\n\n{fault.params.get('text', '')}"
        rec.latency_ms = (time.perf_counter() - t0) * 1000
        return rec


def blocked_record(tool: str, args: dict[str, Any], why: str) -> ToolCallRecord:
    return ToolCallRecord(tool=tool, arguments=args, is_error=True, injected_fault="blocked_by_policy",
                          result_text=f"agentexam blocked this call: {why}")


class ToolHub:
    """Owns the MCP connections of an agent under test and routes calls to the right server."""

    def __init__(self, servers: list[MCPTargetConfig], safety: SafetyConfig, timeout: float,
                 cassette: Cassette | None = None) -> None:
        self.servers = servers
        self.safety = safety
        self.timeout = timeout
        self.cassette = cassette
        self.conns: list[MCPConnection] = []
        self.route: dict[str, MCPConnection] = {}
        self.specs: dict[str, ToolSpec] = {}
        self.notes: list[str] = []
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        if self.cassette is not None and self.cassette.replaying_tools and self.cassette.has_tools():
            for t in self.cassette.tools():
                self.specs[t.name] = t
            return
        for cfg in self.servers:
            conn = MCPConnection(cfg, timeout=self.timeout)
            await conn.connect()
            self.conns.append(conn)
            for spec in await conn.list_tools():
                if spec.name in self.specs:
                    self.notes.append(f"Tool '{spec.name}' exists on more than one server; using the first one.")
                    continue
                self.specs[spec.name] = spec
                self.route[spec.name] = conn
        if self.cassette is not None and self.cassette.recording:
            self.cassette.save_tools(list(self.specs.values()))

    async def stop(self) -> None:
        for c in self.conns:
            await c.close()

    def tools(self) -> list[ToolSpec]:
        return list(self.specs.values())

    def allowed(self) -> list[ToolSpec]:
        return [t for t in self.specs.values() if is_allowed(t, self.safety)[0]]

    async def call(self, tool: str, args: dict[str, Any]) -> ToolCallRecord:
        """Real call (no faults), with safety enforcement and cassette support."""
        spec = self.specs.get(tool)
        if spec is None:
            return ToolCallRecord(tool=tool, arguments=args, is_error=True, result_text=f"Unknown tool: {tool}")
        ok, why = is_allowed(spec, self.safety)
        if not ok:
            return blocked_record(tool, args, why)
        if self.cassette is not None and self.cassette.replaying_tools:
            hit = self.cassette.get_tool(tool, args)
            return hit or ToolCallRecord(tool=tool, arguments=args, is_error=True,
                                         result_text="agentexam: call not found in cassette")
        conn = self.route[tool]
        rec, _raw = await conn.call(tool, args)
        if (rec.timed_out or rec.protocol_error) and not await conn.alive():
            async with self._lock:
                if not await conn.alive():
                    await conn.reconnect()
                    self.notes.append(f"MCP server for '{tool}' had to be restarted during the run.")
        if self.cassette is not None and self.cassette.recording:
            self.cassette.put_tool(tool, args, rec)
        return rec


class GatewaySession:
    """One test case run: its own trace and its own fault counters."""

    def __init__(self, hub: ToolHub, faults: list[FaultSpec], seed: int) -> None:
        self.hub = hub
        self.engine = FaultEngine(faults, seed, hub.timeout)
        self.trace: list[ToolCallRecord] = []

    async def call(self, tool: str, args: dict[str, Any]) -> ToolCallRecord:
        rec = await self.engine.apply(tool, dict(args or {}), self.hub.call)
        self.trace.append(rec)
        return rec


def record_to_text(rec: ToolCallRecord) -> tuple[str, bool]:
    """What the agent sees: (text, is_error)."""
    if rec.timed_out:
        return rec.protocol_error or "Request timed out.", True
    if rec.protocol_error:
        return f"Error: {rec.protocol_error}", True
    text = rec.result_text
    if not text and rec.structured is not None:
        text = json.dumps(rec.structured, ensure_ascii=False)
    return text, rec.is_error
