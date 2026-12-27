"""Shows a Watch every message that goes over Streamable HTTP, before the SDK reads it.

One JSON body is one message, and so is the data of one event in a stream. The bytes are taken after decompression.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import time
from collections.abc import AsyncGenerator
from typing import Any
from urllib.parse import urlsplit

from mcp.shared._httpx_utils import create_mcp_http_client

from vetto.core.frames import MAX_LINE, Watch, as_message

_EVENT_END = re.compile(rb"\r\n\r\n|\n\n|\r\r")
_LINE_END = re.compile(rb"\r\n|\n|\r")
HTTP_ERROR = -1_000_000  # no code of JSON-RPC: this one minus the status is an HTTP error that holds no MCP message
PER_SECOND, AT_ONCE = 10, 2  # requests to a server that is not on this computer
PATIENCE = 10.0  # seconds: the longest wait a server can ask for with Retry-After


def http_status(code: int | None) -> int | None:
    return HTTP_ERROR - code if code is not None and HTTP_ERROR - 600 < code < HTTP_ERROR else None


def pause(headers: Any) -> float:
    """How long to wait after HTTP 429. A date, or nothing, counts as one second."""
    asked = headers.get("retry-after", "").strip()
    return min(float(asked), PATIENCE) if asked.isdecimal() else 1.0


def is_local(url: str | None) -> bool:
    return (urlsplit(url or "").hostname or "") in ("localhost", "127.0.0.1", "::1")


_turn: dict[str, float] = {}  # when the next request may go to a host


async def polite(url: str) -> None:
    """Wait until a server that is not on this computer may get one more request."""
    if is_local(url):
        return
    host, now = urlsplit(url).netloc, time.monotonic()
    _turn[host] = at = max(now, _turn.get(host, now))
    _turn[host] += 1 / PER_SECOND
    await asyncio.sleep(at - now)


async def old_transport(url: str, headers: dict[str, str]) -> bool:
    """Is this the HTTP+SSE of MCP 2024-11-05? Its stream begins with an event that is called endpoint. No redirect is
    followed: the headers can hold a token."""
    with contextlib.suppress(Exception):
        await polite(url)
        async with asyncio.timeout(5), create_mcp_http_client(headers=headers or None) as client, \
                client.stream("GET", url, headers={"Accept": "text/event-stream"}) as response:
            seen = b""
            if "text/event-stream" in response.headers.get("content-type", ""):
                async for chunk in response.aiter_bytes():
                    seen += chunk
                    if re.search(rb"^event: ?endpoint\b", seen):
                        return True
                    if len(seen) > 1000:
                        break
    return False


class Events:
    """Cuts an event stream into the data of its messages."""

    def __init__(self) -> None:
        self._rest = bytearray()
        self._from = 0  # what was searched already: a long event in small pieces must not be read again for each of them

    def feed(self, chunk: bytes) -> list[bytes]:
        self._rest += chunk
        found = []
        while end := _EVENT_END.search(self._rest, self._from):
            found.append(bytes(self._rest[:end.start()]))
            del self._rest[:end.end()]
            self._from = 0
        self._from = max(0, len(self._rest) - 3)
        if len(self._rest) > MAX_LINE:
            self._rest.clear()
            self._from = 0
        return [data for event in found if (data := self._data(event))]

    @staticmethod
    def _data(event: bytes) -> bytes:
        kind, data = b"message", []
        for line in _LINE_END.split(event):
            name, _, value = line.partition(b":")
            value = value.removeprefix(b" ")
            if name == b"event":
                kind = value
            elif name == b"data":
                data.append(value)
        return b"\n".join(data) if kind == b"message" else b""


def tap(client: Any, watch: Watch) -> None:
    """``client``: the HTTP client the SDK uses."""

    async def sent(request: Any) -> None:
        await polite(str(request.url))
        if request.method == "POST":
            watch.whole(request.content, True)

    async def received(response: Any) -> None:
        request = response.request
        message = as_message(request.content) if request.method == "POST" else None
        watch.answer(request.method, message, response.status_code, response.headers)
        kind = response.headers.get("content-type", "").partition(";")[0].strip().lower()
        spoken = kind in ("application/json", "text/event-stream")
        if message and "id" in message and message.get("method") not in ("initialize", "server/discover") and (
                not spoken if response.status_code < 300 else
                response.status_code >= 400 and "error" not in (as_message(await response.aread()) or {})):
            # The SDK would call it -32603 or -32600, as if the server had said so: a proxy that is busy for a moment is no finding
            response.headers["content-type"] = "application/json"
            response._content = json.dumps({"jsonrpc": "2.0", "id": message["id"], "error": {
                "code": HTTP_ERROR - response.status_code, "message": f"HTTP {response.status_code} instead of an MCP answer",
                "data": pause(response.headers)}}).encode()
            return
        if not spoken or (message is not None and "id" not in message):
            return  # what comes back for a notification is judged above, by its status alone
        events, body, read = Events() if kind == "text/event-stream" else None, bytearray(), response.aiter_bytes

        async def shown(chunk_size: int | None = None) -> AsyncGenerator[bytes, None]:
            async for chunk in read(chunk_size):
                if events is not None:
                    for data in events.feed(chunk):
                        watch.whole(data, False, response.status_code)
                elif len(body) <= MAX_LINE:
                    body.extend(chunk)
                yield chunk
            if events is None and len(body) <= MAX_LINE:
                watch.whole(bytes(body), False, response.status_code)

        response.aiter_bytes = shown

    client.event_hooks["request"].append(sent)
    client.event_hooks["response"].append(received)
