"""``vetto try``: a page on this computer with a form for every tool.

The page can call every tool of a real server, so it is closed to everything but the browser tab vetto opened: it listens on
127.0.0.1 only, each request needs a random key that is made for this run, and a request for another host name (a web site that
points its own name to this computer) is refused. A tool that may change something is called only with a yes, and it is this side
that asks for it, not only the page.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import shlex
import threading
from collections.abc import Callable
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from typing import Any

from vetto import workbench
from vetto.config import MCPTargetConfig, Redactor, secrets_in
from vetto.core.models import Risk, ToolCallRecord, ToolSpec
from vetto.schema.analysis import tool_probes
from vetto.targets.mcp_server import MCPServerTarget

MOST = 5_000_000  # bytes in one request


class Refused(Exception):
    def __init__(self, status: int, why: str) -> None:
        super().__init__(why)
        self.status = status


class Bench:
    """The server on one side, the page on the other. One call at a time, so that the log lines belong to it."""

    def __init__(self, mcp: MCPTargetConfig, target: MCPServerTarget, examples: dict[str, dict[str, Any]]) -> None:
        self.mcp, self.target, self.examples = mcp, target, examples
        self.hide, self.turn = Redactor(secrets_in(mcp)), asyncio.Lock()
        self.last: ToolCallRecord | None = None

    def _shown(self, what: dict[str, Any]) -> dict[str, Any]:
        return dict(json.loads(self.hide.known(json.dumps(what))))

    def _tool(self, asked: dict[str, Any]) -> tuple[ToolSpec, dict[str, Any]]:
        spec = next((t for t in self.target._tools if t.name == asked.get("tool")), None)
        if spec is None or not isinstance(asked.get("arguments"), dict):
            raise Refused(400, "name a tool of this server, and give its arguments as a JSON object")
        return spec, asked["arguments"]

    async def tools(self, asked: dict[str, Any]) -> dict[str, Any]:
        seen = self.target._surface
        return self._shown({"server": (seen and seen.server_name) or self.mcp.cli(), "tools": [
            {"name": t.name, "description": t.description, "schema": t.input_schema, "reads": t.risk == Risk.SAFE, "deletes": t.risk == Risk.DESTRUCTIVE,
             "start": self.examples.get(t.name) or tool_probes(t.input_schema, t.name).base_args} for t in self.target._tools]})

    async def call(self, asked: dict[str, Any]) -> dict[str, Any]:
        spec, args = self._tool(asked)
        if spec.risk != Risk.SAFE and asked.get("yes") is not True:
            raise Refused(409, f"{spec.name} may change something, so it needs a yes")
        async with self.turn:
            conn = self.target.conn
            start = os.path.getsize(conn.stderr_path)
            rec, answer = await conn.call(spec.name, args)
            self.target._check_output_schema(spec.name, rec, answer)
            alive = await conn.alive()
            log = workbench.log_lines(conn.log_since(start), self.hide)
            if not alive:
                await conn.reconnect()
            self.last = rec if alive and not (rec.is_error or rec.protocol_error or rec.timed_out or rec.output_schema_error) else None
        command = f"vetto call {self.mcp.cli()} {shlex.quote(spec.name)} {shlex.quote(json.dumps(args, ensure_ascii=False))}"
        return self._shown({**rec.model_dump(mode="json"), "alive": alive, "log": log, "command": command, "keep": self.last is not None})

    async def keep(self, asked: dict[str, Any]) -> dict[str, Any]:
        """The last call as a block for expect:. A tool that only reads is called again, to see whether the answer stays the same."""
        async with self.turn:
            if (rec := self.last) is None:
                raise Refused(409, "there is no good answer to keep")
            reads = any(t.name == rec.tool and t.risk == Risk.SAFE for t in self.target._tools)
            again = (await self.target.conn.call(rec.tool, rec.arguments))[0] if reads else None
            return {"block": workbench.expect_block(rec, again, self.hide)}


def door(bench: Bench, loop: asyncio.AbstractEventLoop, port: int = 0) -> tuple[ThreadingHTTPServer, str]:
    """The web server, started, and the address with the key in it. The part after # never leaves the browser."""
    key, html = secrets.token_urlsafe(24), files("vetto").joinpath("page.html").read_text("utf-8")
    does: dict[str, Callable[[dict[str, Any]], Any]] = {"/tools": bench.tools, "/call": bench.call, "/keep": bench.keep}

    class Handler(BaseHTTPRequestHandler):
        timeout = 30  # for a connection that sends nothing

        def _send(self, status: int, body: str, kind: str, policy: str = "default-src 'none'") -> None:
            data = body.encode("utf-8", "replace")
            self.send_response(status)
            for name, value in (("Content-Type", f"{kind}; charset=utf-8"), ("Content-Length", str(len(data))), ("Cache-Control", "no-store"),
                                ("Content-Security-Policy", f"{policy}; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
                                ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer"), ("Cross-Origin-Resource-Policy", "same-origin")):
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        def _is_ours(self) -> bool:
            return self.headers.get("Host") in (f"127.0.0.1:{web.server_port}", f"localhost:{web.server_port}")

        def do_GET(self) -> None:
            if not self._is_ours() or self.path != "/":
                return self._send(404, "nothing here", "text/plain")
            nonce = secrets.token_urlsafe(16)
            self._send(200, html.replace("NONCE", nonce), "text/html", f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; connect-src 'self'")

        def do_POST(self) -> None:
            try:
                self._send(200, json.dumps(self._answer()), "application/json")
            except Refused as e:
                self.close_connection = True  # what is left of the request was not read
                self._send(e.status, json.dumps({"refused": str(e)}), "application/json")

        def _answer(self) -> Any:
            if not self._is_ours() or not compare_digest(self.headers.get("X-Vetto-Key", "").encode(), key.encode()):
                raise Refused(403, "this page belongs to another run of vetto try. Open the address that vetto printed")
            size = self.headers.get("Content-Length", "")
            if self.path not in does or not size.isdecimal() or int(size) > MOST:
                raise Refused(400, "vetto cannot use this request")
            try:
                asked = json.loads(self.rfile.read(int(size)))
            except (ValueError, RecursionError):
                asked = None
            if not isinstance(asked, dict):
                raise Refused(400, "vetto cannot use this request")
            try:
                return asyncio.run_coroutine_threadsafe(does[self.path](asked), loop).result()
            except Refused:
                raise
            except Exception as e:  # noqa: BLE001 - such as a server that does not start again: the page has to say so
                raise Refused(502, bench.hide.text(str(e)) or type(e).__name__) from e

        def log_message(self, *args: Any) -> None:
            pass

    web = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    web.daemon_threads = True
    threading.Thread(target=web.serve_forever, daemon=True).start()
    return web, f"http://127.0.0.1:{web.server_port}/#{key}"


async def serve(mcp: MCPTargetConfig, examples: dict[str, dict[str, Any]], timeout: float, port: int, ready: Callable[[str, int], None]) -> None:
    """Until somebody stops it."""
    target = MCPServerTarget(mcp, timeout=timeout)
    web = None
    try:
        await target.start()
        web, url = door(Bench(mcp, target, examples), asyncio.get_running_loop(), port)
        ready(url, len(target._tools))
        while True:  # not one long wait: nothing ends that when Ctrl+C comes in the moment before it starts
            await asyncio.sleep(0.5)
    finally:
        if web:
            web.shutdown()
            web.server_close()
        await target.stop()
