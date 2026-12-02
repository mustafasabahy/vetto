"""``agentexam proxy``: a recording, fault-injecting MCP proxy over stdio.

Point your agent's MCP configuration at this command instead of the real server:

    agentexam proxy --upstream "python my_server.py" --trace .agentexam/trace.jsonl

Every ``tools/call`` is forwarded upstream, recorded as one JSON line in the trace file, and
possibly broken on purpose. Which faults to apply comes from (a) ``--faults`` (a static list,
handy for manual chaos testing) and (b) the control file ``<trace>.control.json`` that
``agentexam scan`` writes before each test conversation.

Tools the safety policy does not allow are never forwarded; the agent gets an error instead.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import anyio
import mcp_types as types
import yaml

from agentexam.config import MCPTargetConfig, SafetyConfig
from agentexam.core.models import FaultSpec, ToolCallRecord
from agentexam.safety import is_allowed
from agentexam.targets.agent.gateway import FaultEngine, blocked_record
from agentexam.targets.mcp_conn import MCPConnection


def load_faults(path: Path | None) -> list[FaultSpec]:
    if path is None:
        return []
    raw = yaml.safe_load(Path(path).read_text()) or []
    if isinstance(raw, dict):
        raw = raw.get("faults", [])
    return [FaultSpec.model_validate(f) for f in raw]


class ProxyState:
    def __init__(self, trace: Path, static_faults: list[FaultSpec], timeout: float) -> None:
        self.trace = trace
        self.control = Path(f"{trace}.control.json")
        self.static = static_faults
        self.timeout = timeout
        self._mtime = -1.0
        self.session: str | None = None
        self.engine = FaultEngine(static_faults, 0, timeout)

    def refresh(self) -> None:
        try:
            mtime = self.control.stat().st_mtime
        except OSError:
            return
        if mtime == self._mtime:
            return
        self._mtime = mtime
        try:
            data = json.loads(self.control.read_text())
        except (OSError, json.JSONDecodeError):
            return
        if data.get("session") != self.session or data.get("session") is None:
            self.session = data.get("session")
            faults = [FaultSpec.model_validate(f) for f in data.get("faults", [])] + self.static
            self.engine = FaultEngine(faults, int(data.get("seed", 0)), self.timeout)

    def record(self, rec: ToolCallRecord) -> None:
        self.trace.parent.mkdir(parents=True, exist_ok=True)
        with self.trace.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"session": self.session, "record": rec.model_dump(mode="json")}, ensure_ascii=False) + "\n")


def _result(rec: ToolCallRecord) -> types.CallToolResult:
    if rec.timed_out or rec.protocol_error:
        text, err = rec.protocol_error or "Request timed out.", True
    else:
        text, err = rec.result_text, rec.is_error
    kw: dict[str, Any] = {}
    if rec.structured is not None and not err and not rec.injected_fault:
        kw["structured_content"] = rec.structured
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=err, **kw)


async def serve_proxy(upstream: str, trace: Path, faults: Path | None, allow_side_effects: bool,
                      allow_destructive: bool, timeout: float = 30.0) -> None:
    from mcp.server.lowlevel.server import Server
    from mcp.server.stdio import stdio_server

    safety = SafetyConfig(allow_side_effects=allow_side_effects, allow_destructive=allow_destructive)
    conn = MCPConnection(MCPTargetConfig(transport="stdio", command=upstream), timeout=timeout)
    await conn.connect()
    specs = {t.name: t for t in await conn.list_tools()}
    state = ProxyState(trace, load_faults(faults), timeout)

    async def list_tools(ctx: Any, params: Any) -> types.ListToolsResult:
        return types.ListToolsResult(tools=conn.raw_tools)

    async def upstream_call(tool: str, args: dict[str, Any]) -> ToolCallRecord:
        spec = specs.get(tool)
        if spec is None:
            return ToolCallRecord(tool=tool, arguments=args, is_error=True, result_text=f"Unknown tool: {tool}")
        ok, why = is_allowed(spec, safety)
        if not ok:
            return blocked_record(tool, args, why)
        rec, _ = await conn.call(tool, args)
        if (rec.timed_out or rec.protocol_error) and not await conn.alive():
            await conn.reconnect()
        return rec

    async def call_tool(ctx: Any, params: Any) -> types.CallToolResult:
        state.refresh()
        rec = await state.engine.apply(params.name, dict(params.arguments or {}), upstream_call)
        state.record(rec)
        return _result(rec)

    server = Server("agentexam-proxy", on_list_tools=list_tools, on_call_tool=call_tool)
    try:
        async with stdio_server() as (r, w):
            await server.run(r, w, server.create_initialization_options())
    finally:
        await conn.close()


def run_stdio_proxy(upstream: str, trace: Path, faults: Path | None, allow_side_effects: bool,
                    allow_destructive: bool) -> None:
    anyio.run(serve_proxy, upstream, trace, faults, allow_side_effects, allow_destructive)
