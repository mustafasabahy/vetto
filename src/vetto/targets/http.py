"""Shows a Watch every message that goes over Streamable HTTP, before the SDK reads it.

One JSON body is one message, and so is the data of one event in a stream. The bytes are taken after decompression.
"""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator
from typing import Any

from vetto.core.frames import MAX_LINE, Watch, as_message

_EVENT_END = re.compile(rb"\r\n\r\n|\n\n|\r\r")
_LINE_END = re.compile(rb"\r\n|\n|\r")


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
        if request.method == "POST":
            watch.whole(request.content, True)

    async def received(response: Any) -> None:
        request = response.request
        message = as_message(request.content) if request.method == "POST" else None
        watch.answer(request.method, message, response.status_code, response.headers)
        kind = response.headers.get("content-type", "").partition(";")[0].strip().lower()
        if kind not in ("application/json", "text/event-stream") or (message is not None and "id" not in message):
            return  # what comes back for a notification is judged above, by its status alone
        events, body, read = Events() if kind == "text/event-stream" else None, bytearray(), response.aiter_bytes

        async def shown(chunk_size: int | None = None) -> AsyncGenerator[bytes, None]:
            async for chunk in read(chunk_size):
                if events is not None:
                    for data in events.feed(chunk):
                        watch.whole(data, False)
                elif len(body) <= MAX_LINE:
                    body.extend(chunk)
                yield chunk
            if events is None and len(body) <= MAX_LINE:
                watch.whole(bytes(body), False)

        response.aiter_bytes = shown

    client.event_hooks["request"].append(sent)
    client.event_hooks["response"].append(received)
