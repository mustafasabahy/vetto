"""The raw client of vetto.targets.wire, for a server at an address.

Each message of a script is one POST, with the headers its version asks for. A step may say how it is sent, under "http":

- "headers": more headers, or others. null leaves one out
- "method": GET or DELETE, for a step that is no message, and "path": another path on the same server
- "bare": true leaves out the headers of the user, where a token can be

The user's headers go to the address of the user and nowhere else: vetto follows no redirect here.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from mcp.shared._httpx_utils import create_mcp_http_client
from mcp.shared.inbound import encode_header_value

from vetto.config import MCPTargetConfig
from vetto.core.frames import MAX_LINE, META, Watch, as_message
from vetto.core.models import TOOL_CALL
from vetto.core.surface import MODERN
from vetto.targets.http import Events, is_local, polite
from vetto.targets.wire import Exchange, Player, run_scripts

ACCEPT = {"Accept": "application/json, text/event-stream"}


@dataclass
class Reply:
    """How HTTP itself answered one step."""

    status: int
    headers: dict[str, str]
    body: bytes = b""  # not for a stream

    @property
    def message(self) -> dict[str, Any]:
        """The body, when it is a JSON object: an error can come without the id of its request."""
        with contextlib.suppress(ValueError, RecursionError):
            return m if isinstance(m := json.loads(self.body), dict) else {}
        return {}


def unfit(steps: list[Any], url: str | None, broken: bool) -> str:
    """Why vetto does not send these steps of a user to this address. Whether a tool in them reads is asked later."""
    for step in steps:
        if step is None:
            return "null closes stdin, and a server at an address has none."
        how = (step.get("http") or {}) if isinstance(step, dict) else {}
        if not (isinstance(how, dict) and isinstance(how.get("headers") or {}, dict) and isinstance(how.get("path", "/"), str)):
            return '"http" is an object, "headers" in it is one too, and "path" is a text.'
        method = str(how.get("method", "POST")).upper()
        if method not in ("POST", "GET", "DELETE") or "path" in how and method != "GET":
            return 'under "http", "method" is GET or DELETE, and "path" goes with GET only: anything else could change data.'
        m = step if isinstance(step, dict) else as_message(step.encode()) or {} if isinstance(step, str) else {"jsonrpc": "2.0"}
        proper = m.get("jsonrpc", "2.0" if isinstance(step, dict) else "") == "2.0" and int(m.get("pad") or 0) <= 100_000
        if not (proper or broken or is_local(url)):
            return "one of the steps breaks the protocol, and this server is not on your computer. To send it all the same, add --broken-messages."
    return ""


def called(step: Any) -> list[str]:
    """The tools that a step of a user calls, also in a batch, or in what another server may still take for a message."""
    if isinstance(step, str):
        try:
            step = json.loads(step)
        except (ValueError, RecursionError):
            return ["a broken call"] if TOOL_CALL in step.replace("\\", "") else []
    found = [m for m in (step if isinstance(step, list) else [step]) if isinstance(m, dict) and m.get("method") == TOOL_CALL]
    return [str(p.get("name")) if isinstance(p := m.get("params"), dict) else "a broken call" for m in found]


class HttpWire(Player):
    def __init__(self, cfg: MCPTargetConfig, version: str, watch: Watch) -> None:
        super().__init__(watch)
        self.cfg, self.version = cfg, version
        self.client = create_mcp_http_client()
        self._running: set[asyncio.Task[None]] = set()

    def _headers(self, message: dict[str, Any], how: dict[str, Any]) -> dict[str, str]:
        params = p if isinstance(p := message.get("params"), dict) else {}
        meta = p if isinstance(p := params.get("_meta"), dict) else {}
        method = str(message.get("method", ""))
        out: dict[str, Any] = {**ACCEPT, "Content-Type": "application/json", **({} if how.get("bare") else self.cfg.headers)}
        if method != "initialize":
            out["MCP-Protocol-Version"] = str(meta.get(f"{META}protocolVersion", self.version))
            if self.version == MODERN and method:
                name = params.get("name") or params.get("uri")
                out |= {"Mcp-Method": method, **({"Mcp-Name": encode_header_value(str(name))} if name else {})}
            if self.out.session:
                out["Mcp-Session-Id"] = self.out.session
        given = {str(k).lower(): v for k, v in (how.get("headers") or {}).items()}
        return {k: str(v) for k, v in {**{k: v for k, v in out.items() if k.lower() not in given}, **given}.items() if v is not None}

    async def send(self, line: str, seconds: float, how: dict[str, Any] | None = None, ident: Any = None) -> bool:
        """A request runs on its own, so that the next step can go out before its answer is there. Anything else is awaited."""
        how, message = how or {}, as_message(line.encode()) or {}
        method = str(how.get("method", "POST")).upper()
        self.note(json.dumps(how) + (" " + line if method == "POST" else "") if how else line, True)
        if method == "POST":
            self.watch.whole(line.encode(), True)
        label = ident if ident is not None else how.get("path") or (method if method != "POST" else None)
        task = asyncio.create_task(self._post(method, line, message, how, label, seconds))
        self._running.add(task)
        task.add_done_callback(self._running.discard)
        if ident is None:
            await asyncio.wait([task])
        return True

    async def _post(self, method: str, line: str, message: dict[str, Any], how: dict[str, Any], label: Any, seconds: float) -> None:
        here = urlsplit(self.cfg.url or "")
        url = urlunsplit(here._replace(path=how["path"], query="")) if "path" in how else self.cfg.url or ""
        try:
            await polite(url)
            async with asyncio.timeout(seconds), self.client.stream(
                    method, url, headers=self._headers(message, how), content=line.encode() if method == "POST" else None,
                    follow_redirects=False) as response:
                out = self.out
                self.note(f"HTTP {response.status_code}", False)
                if method == "POST" or method == "GET" and "path" not in how:
                    self.watch.answer(method, message or None, response.status_code, response.headers)
                if response.status_code < 300 and (session := response.headers.get("mcp-session-id")):
                    out.session = session
                reply = Reply(response.status_code, {k.lower(): v for k, v in response.headers.items()})
                out.http[label] = reply
                if "text/event-stream" not in reply.headers.get("content-type", ""):
                    async for chunk in response.aiter_bytes():
                        reply.body += chunk if len(reply.body) <= MAX_LINE else b""
                    self._take(reply.body, method == "POST" and "id" in message, reply.status)
                elif method == "POST":  # the stream that GET opens stays open for as long as the server likes
                    events = Events()
                    async for chunk in response.aiter_bytes():
                        for data in events.feed(chunk):
                            self._take(data, True, reply.status)
        except TimeoutError:
            return
        except Exception as e:  # noqa: BLE001 - whatever broke the connection, there is no answer
            if type(e).__name__ == "ConnectError":
                self.ended = "it accepts no connection any more"
        self.over.add(label)
        self.news.set()

    def _take(self, data: bytes, judged: bool, status: int) -> None:
        if data.strip() and judged:
            self.watch.whole(data, False, status)
        if data.strip():
            self.note(data.decode("utf-8", "replace"), False)
        self.news.set()

    async def stop(self, grace: float) -> None:
        """End the session this script opened: the server need not keep it."""
        for task in list(self._running):
            task.cancel()
        if self.out.session and not self.ended and "DELETE" not in self.out.http:
            await self._post("DELETE", "", {}, {}, "DELETE", 2.0)

    def kill(self) -> None:
        for task in list(self._running):
            task.cancel()


async def play_http(cfg: MCPTargetConfig, version: str, scripts: list[list[Any]], *, greet: bool = True, limit: float = 10.0,
                    capabilities: dict[str, Any] | None = None) -> list[Exchange]:
    """As ``vetto.targets.wire.play``, on a connection of its own."""
    wire = HttpWire(cfg, version, Watch(version, capabilities, http=True))
    async with wire.client:
        try:
            return await run_scripts(wire, version, scripts, greet, limit, 0)
        finally:
            wire.kill()
