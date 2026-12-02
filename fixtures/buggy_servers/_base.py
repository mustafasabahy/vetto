"""Tiny helper to build stdio MCP servers with exact, hand-written behavior (bugs included)."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

import anyio
import mcp_types as types
from mcp.server.lowlevel.server import Server
from mcp.server.stdio import stdio_server

Handler = Callable[[dict[str, Any]], Awaitable[types.CallToolResult] | types.CallToolResult]


def text(t: str, is_error: bool = False, structured: Any = None) -> types.CallToolResult:
    kw: dict[str, Any] = {}
    if structured is not None:
        kw["structured_content"] = structured
    return types.CallToolResult(content=[types.TextContent(type="text", text=t)], is_error=is_error, **kw)


def as_json(obj: Any) -> types.CallToolResult:
    return text(json.dumps(obj), structured=obj if isinstance(obj, dict) else None)


def tool(name: str, description: str, schema: dict[str, Any], *, read_only: bool | None = None,
         destructive: bool | None = None, idempotent: bool | None = None,
         output_schema: dict[str, Any] | None = None) -> types.Tool:
    ann = None
    if read_only is not None or destructive is not None or idempotent is not None:
        ann = types.ToolAnnotations(read_only_hint=read_only, destructive_hint=destructive, idempotent_hint=idempotent)
    kw: dict[str, Any] = {}
    if output_schema:
        kw["output_schema"] = output_schema
    return types.Tool(name=name, description=description, input_schema=schema, annotations=ann, **kw)


def serve(name: str, tools: list[types.Tool], handlers: dict[str, Handler]) -> None:
    async def list_tools(ctx: Any, params: Any) -> types.ListToolsResult:
        return types.ListToolsResult(tools=tools)

    async def call_tool(ctx: Any, params: Any) -> types.CallToolResult:
        h = handlers.get(params.name)
        if h is None:
            return text(f"Unknown tool: {params.name}", is_error=True)
        res = h(dict(params.arguments or {}))
        if hasattr(res, "__await__"):
            res = await res  # type: ignore[misc]
        return res  # type: ignore[return-value]

    server = Server(name, on_list_tools=list_tools, on_call_tool=call_tool)

    async def main() -> None:
        async with stdio_server() as (r, w):
            await server.run(r, w, server.create_initialization_options())

    anyio.run(main)
