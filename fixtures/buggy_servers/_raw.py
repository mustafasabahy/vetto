"""A stdio MCP server written straight on JSON-RPC, for answers the SDK would refuse to send.

``serve`` speaks one protocol version: 2025-06-18 and 2025-11-25 through initialize, any other through
server/discover. An argument that looks like a version picks it. It follows every rule vetto checks on raw messages;
buggy_protocol overrides one method of ``Server`` per bug.
"""

from __future__ import annotations

import json
import re
import sys
import threading
from collections.abc import Callable
from typing import Any

LEGACY = ("2025-06-18", "2025-11-25")
MODERN = "2026-07-28"
META = "io.modelcontextprotocol/"
LEVELS = ("debug", "info", "notice", "warning", "error", "critical", "alert", "emergency")
Method = Callable[[dict[str, Any]], dict[str, Any]]


class RpcError(Exception):
    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code, self.data = code, data


class Later(Exception):
    """The answer does not come from the method itself."""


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


class Server:
    def __init__(self, name: str, capabilities: dict[str, Any], methods: dict[str, Method], version: str | None = None,
                 slow: Callable[[Server, Any, dict[str, Any]], None] | None = None) -> None:
        """slow: takes over a tools/call for a tool whose name ends in _slow in a thread of its own, and answers with ``result``."""
        self.info, self.capabilities, self.version = {"name": name, "version": "1.0.0"}, capabilities, version or version_arg()
        self.modern = self.version not in LEGACY
        self.slow, self.cancelled, self.level, self._lock = slow, set[Any](), "debug", threading.Lock()
        self.known: dict[str, Method] = dict(methods)
        if self.modern:
            self.known["server/discover"] = lambda p: {"supportedVersions": [self.version], "capabilities": capabilities}
            self.known["subscriptions/listen"] = self.listen
        else:
            self.known["initialize"] = self.initialize
            self.known["ping"] = lambda p: {}
            if "logging" in capabilities:
                self.known["logging/setLevel"] = self.set_level

    # --------------------------------------------------------------- methods of the protocol

    def initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        return {"protocolVersion": self.version, "capabilities": self.capabilities, "serverInfo": self.info}

    def set_level(self, params: dict[str, Any]) -> dict[str, Any]:
        if params.get("level") not in LEVELS:
            raise RpcError(-32602, "Unknown log level")
        self.level = params["level"]
        return {}

    def listen(self, params: dict[str, Any]) -> dict[str, Any]:
        """A subscription stays open: there is no answer until the client cancels it."""
        self.notify("notifications/subscriptions/acknowledged", {"notifications": params.get("notifications", {})}, stream=self.current)
        raise Later

    def check(self, params: dict[str, Any]) -> None:
        """What every request has to carry from 2026-07-28 on."""
        meta = params.get("_meta") or {}
        if missing := [f for f in ("protocolVersion", "clientCapabilities") if META + f not in meta]:
            raise RpcError(-32602, f"_meta has no {' and no '.join(missing)}")
        if meta[META + "protocolVersion"] != self.version:
            raise RpcError(-32022, "Unsupported protocol version",
                           {"supported": [self.version], "requested": meta[META + "protocolVersion"]})
        if meta.get(META + "logLevel", "info") not in LEVELS:
            raise RpcError(-32602, "Unknown log level")

    # ----------------------------------------------------------------------------- messages

    def send(self, message: dict[str, Any]) -> None:
        self.write(json.dumps({"jsonrpc": "2.0", **message}))

    def write(self, line: str) -> None:
        with self._lock:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()

    def notify(self, method: str, params: dict[str, Any], stream: Any = None) -> None:
        extra = {} if stream is None else {"_meta": {META + "subscriptionId": stream}}
        self.send({"method": method, "params": {**params, **extra}})

    def log(self, params: dict[str, Any], level: str, data: Any) -> None:
        """A log message the client asked for: with logging/setLevel, or from 2026-07-28 on with this request."""
        least = (params.get("_meta") or {}).get(META + "logLevel") if self.modern else self.level
        if least is not None and LEVELS.index(level) >= LEVELS.index(least):
            self.notify("notifications/message", {"level": level, "data": data})

    def progress(self, params: dict[str, Any], *values: float) -> None:
        token = (params.get("_meta") or {}).get("progressToken")
        for value in values if token is not None else ():
            self.notify("notifications/progress", {"progressToken": token, "progress": value})

    def result(self, ident: Any, result: dict[str, Any]) -> None:
        extra = {"resultType": "complete", "ttlMs": 0, "cacheScope": "private"} if self.modern else {}
        named = {"_meta": {**result.get("_meta", {}), META + "serverInfo": self.info}} if self.modern else {}
        self.send({"id": ident, "result": {**extra, **result, **named}})

    def error(self, ident: Any, e: RpcError) -> None:
        self.send({"id": ident, "error": {"code": e.code, "message": str(e), **({} if e.data is None else {"data": e.data})}})

    def line(self, line: str) -> None:
        try:
            msg = json.loads(line)
        except ValueError:
            return self.error(None, RpcError(-32700, "Parse error"))
        if isinstance(msg, dict) and ("result" in msg or "error" in msg):
            return None  # an answer of the client
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or "method" not in msg:
            return self.error(msg.get("id") if isinstance(msg, dict) else None, RpcError(-32600, "Invalid request"))
        params = msg.get("params") or {}
        if "id" not in msg:
            return self.notified(msg["method"], params)
        self.request(msg["id"], msg["method"], params)

    def notified(self, method: str, params: dict[str, Any]) -> None:
        """A message without an id: there is never an answer."""
        if method == "notifications/cancelled":
            self.cancelled.add(params.get("requestId"))

    def request(self, ident: Any, method: str, params: dict[str, Any]) -> None:
        self.current = ident
        try:
            if self.modern and method == "initialize":
                raise RpcError(-32601, f"This server speaks only MCP {self.version}")
            if self.modern:
                self.check(params)
            if method not in self.known:
                raise RpcError(-32601, "Method not found")
            if self.slow and method == "tools/call" and str(params.get("name")).endswith("_slow"):
                threading.Thread(target=self.slow, args=(self, ident, params), daemon=True).start()
                return
            result = self.known[method](params)
        except Later:
            return
        except RpcError as e:
            return self.error(ident, e)
        self.result(ident, result)

    def run(self) -> None:
        for line in sys.stdin:
            self.line(line)


def serve(name: str, capabilities: dict[str, Any], methods: dict[str, Method], version: str | None = None) -> None:
    Server(name, capabilities, methods, version).run()
