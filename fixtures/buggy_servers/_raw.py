"""A stdio MCP server written straight on JSON-RPC, for answers the SDK would refuse to send.

``serve`` speaks one protocol version: 2025-06-18 and 2025-11-25 through initialize, any other through
server/discover. An argument that looks like a version picks it.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable
from typing import Any

LEGACY = ("2025-06-18", "2025-11-25")
MODERN = "2026-07-28"
Method = Callable[[dict[str, Any]], dict[str, Any]]


class RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def version_arg(default: str = MODERN) -> str:
    return next((a for a in sys.argv[1:] if re.fullmatch(r"\d{4}-\d\d-\d\d", a)), default)


def tool(name: Any, schema: Any = None, **extra: Any) -> dict[str, Any]:
    """A read-only tool. Without a schema it takes no arguments."""
    empty = {"type": "object", "properties": {}, "additionalProperties": False}
    return {"name": name, "description": "A test tool.", "inputSchema": empty if schema is None else schema,
            "annotations": {"readOnlyHint": True}, **extra}


def text(t: str, **extra: Any) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": t}], **extra}


def refuse(t: str) -> dict[str, Any]:
    return text(t, isError=True)


def calls(handlers: dict[str, Method]) -> Method:
    """A tools/call method that refuses unknown tools and unknown arguments."""
    def call(params: dict[str, Any]) -> dict[str, Any]:
        handler = handlers.get(params.get("name", ""))
        if handler is None:
            raise RpcError(-32602, f"Unknown tool: {params.get('name')}")
        return handler(params.get("arguments") or {})
    return call


def no_args(result: Callable[[], dict[str, Any]]) -> Method:
    return lambda a: refuse(f"unexpected arguments: {sorted(a)}") if a else result()


def paged(key: str, items: list[Any], size: int = 2) -> Method:
    """A correct paginated list."""
    def page(params: dict[str, Any]) -> dict[str, Any]:
        cursor = params.get("cursor")
        if cursor is not None and not (isinstance(cursor, str) and cursor.isdecimal() and int(cursor) < len(items)):
            raise RpcError(-32602, "Invalid cursor")
        start = int(cursor or 0)
        more = {"nextCursor": str(start + size)} if start + size < len(items) else {}
        return {key: items[start:start + size], **more}
    return page


def serve(name: str, capabilities: dict[str, Any], methods: dict[str, Method], version: str | None = None) -> None:
    version = version or version_arg()
    info = {"name": name, "version": "1.0.0"}
    modern = {"resultType": "complete", "ttlMs": 0, "cacheScope": "private"}
    known: dict[str, Method] = dict(methods)
    if version not in LEGACY:
        known["server/discover"] = lambda p: {"supportedVersions": [version], "capabilities": capabilities,
                                              "_meta": {"io.modelcontextprotocol/serverInfo": info}}
    else:
        known["initialize"] = lambda p: {"protocolVersion": version, "capabilities": capabilities, "serverInfo": info}
        known["ping"] = lambda p: {}
    for line in sys.stdin:
        msg = json.loads(line)
        if "id" not in msg or "method" not in msg:
            continue
        reply: dict[str, Any] = {"jsonrpc": "2.0", "id": msg["id"]}
        try:
            if msg["method"] not in known:
                raise RpcError(-32601, "Method not found")
            result = known[msg["method"]](msg.get("params") or {})
            reply["result"] = {**modern, **result} if version not in LEGACY else result
        except RpcError as e:
            reply["error"] = {"code": e.code, "message": str(e)}
        sys.stdout.write(json.dumps(reply) + "\n")
        sys.stdout.flush()
