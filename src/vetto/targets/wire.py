"""A raw stdio client. It sends what the SDK refuses to send, and keeps every line that comes back.

It plays a script, a list of steps that ``vetto replay --raw`` takes too:

- an object is a message. vetto adds "jsonrpc" and, from 2026-07-28 on, the ``_meta`` fields a request needs; a field
  given as null stays out. "pad": 1000 adds a parameter of 1000 characters
- a string goes out as it is, as one line
- a number waits that many seconds
- null closes stdin

After a request with an id vetto waits for the answer, unless a number follows. The server process has a time limit, and
its whole process tree ends with it.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import anyio
from mcp.client import stdio as sdk_stdio
from mcp.client.stdio import get_default_environment

from vetto import __version__
from vetto.config import MCPTargetConfig
from vetto.core.frames import META, Watch, as_message, short
from vetto.core.surface import MODERN

HELLO = "vetto-hello"
GRACE = 0.5  # seconds for a server to end by itself after its stdin was closed
GONE = (anyio.BrokenResourceError, anyio.ClosedResourceError, anyio.EndOfStream, OSError)


@dataclass
class Exchange:
    """What went over the wire while a script was played."""

    watch: Watch
    hello: dict[str, Any] | None = None  # the answer to the handshake
    turn: int = 0  # which script on this connection: an id may be used only once
    lines: list[tuple[float, bool, bytes]] = field(default_factory=list)  # (second, sent by vetto, line)
    greeted: bool = True  # the server answered the handshake
    ended: str = ""  # how the server process ended, when vetto had not closed its stdin yet
    silent: list[Any] = field(default_factory=list)  # ids of requests that got no answer in time
    closing: float | None = None  # seconds the process lived on after its stdin was closed; None: it had to be killed
    stderr: str = ""

    def received(self) -> list[tuple[float, dict[str, Any]]]:
        return [(at, m) for at, sent, line in self.lines if not sent and (m := as_message(line)) is not None]

    def shown(self, limit: int = 500) -> list[str]:
        """The traffic for a report: every message, shortened."""
        return [f"{at:.2f} s {'>' if sent else '<'} {short(line.decode('utf-8', 'replace'), limit)}" for at, sent, line in self.lines[:40]]

    def ident(self, ident: Any) -> Any:
        """The id that went over the wire for an id in the script."""
        return f"{ident}.{self.turn}" if self.turn else ident

    def answered(self, ident: Any) -> tuple[float, dict[str, Any]] | None:
        """The text "1" counts as the number 1 here: that mistake is a finding of its own, and not one for each probe."""
        return next(((at, m) for at, m in self.received() if "method" not in m and str(m.get("id")) == str(self.ident(ident))), None)

    def answer(self, ident: Any) -> dict[str, Any] | None:
        return found[1] if (found := self.answered(ident)) else None


def filled(step: dict[str, Any], version: str) -> dict[str, Any]:
    """The message an object in a script stands for."""
    m = {"jsonrpc": "2.0", **step}
    if pad := m.pop("pad", None):
        m["params"] = {**m.get("params", {}), "pad": "x" * int(pad)}
    if version == MODERN and "id" in m and "method" in m:
        params = m.get("params") or {}
        meta = {f"{META}protocolVersion": MODERN, f"{META}clientCapabilities": {}, **(params.get("_meta") or {})}
        m["params"] = {**params, "_meta": {k: v for k, v in meta.items() if v is not None}}
    return m


def hello(version: str) -> list[dict[str, Any]]:
    if version == MODERN:  # no handshake, but the first message tells a server that also speaks older versions which one it is
        return [{"id": HELLO, "method": "server/discover"}]
    return [{"id": HELLO, "method": "initialize", "params": {
        "protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "vetto", "version": __version__}}},
        {"method": "notifications/initialized"}]


class _Wire:
    def __init__(self, process: Any, watch: Watch) -> None:
        self.process, self.watch, self.out, self._start = process, watch, Exchange(watch), time.monotonic()
        self._news, self._eof = asyncio.Event(), False
        self._reader = asyncio.create_task(self._read())

    async def _read(self) -> None:
        with contextlib.suppress(*GONE):
            while True:
                data = await self.process.stdout.receive()
                at = time.monotonic() - self._start
                self.out.lines += [(at, False, line) for line in self.watch.feed(data, False) if line.strip()]
                self._news.set()
        self._eof = True
        self._news.set()

    async def until(self, done: Callable[[], Any], seconds: float) -> bool:
        """Wait for something to be true. False: it took too long, or the server is gone."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                while not done():
                    if self._eof:
                        return False
                    self._news.clear()
                    await self._news.wait()
                return True
        return False

    async def send(self, line: str, seconds: float) -> bool:
        data = line.encode() + b"\n"
        self.out.lines.append((time.monotonic() - self._start, True, data[:-1]))
        self.watch.feed(data, True)
        try:
            async with asyncio.timeout(seconds):
                await self.process.stdin.send(data)
        except (TimeoutError, *GONE):
            return False
        return True

    async def play(self, steps: list[Any], version: str, limit: float) -> None:
        out = self.out
        for step, after in zip(steps, [*steps[1:], ""], strict=True):
            if step is None:
                return
            if isinstance(step, (int, float)):
                await self.until(lambda: False, step)
                continue
            message = filled(step, version) if isinstance(step, dict) else as_message(step.encode()) or {}
            ident = message.get("id")
            if out.turn and isinstance(step, dict):
                message |= {"id": out.ident(ident)} if "id" in message else {}
                if "requestId" in (params := message.get("params") or {}):
                    message["params"] = {**params, "requestId": out.ident(params["requestId"])}
            went = await self.send(json.dumps(message) if isinstance(step, dict) else step, limit)
            waits = "id" in message and "method" in message and (not isinstance(after, (int, float)) or not went)
            if waits and not await self.until(lambda i=ident: out.answer(i), limit if went else 0):  # type: ignore[misc]
                out.silent.append(ident)
            if self._eof:
                break
        if self._eof:
            await sdk_stdio._wait_for_process_exit(self.process, 1)
            code = self.process.returncode
            out.ended = "it closed its stdout" if code is None else f"exit code {code}"

    async def stop(self, grace: float) -> None:
        """Close stdin, give the server a moment, then end everything it started."""
        await sdk_stdio._close_pipe(self.process.stdin)
        t0 = time.monotonic()
        if await sdk_stdio._wait_for_process_exit(self.process, grace):
            self.out.closing = time.monotonic() - t0
        else:
            await sdk_stdio._terminate_process_tree(self.process)
        await sdk_stdio._stop_server_process(self.process)


def kill(process: Any) -> None:
    """The last word, without waiting for anything: also what the server started and left behind."""
    if sys.platform == "win32":  # pragma: no cover - the job object of the SDK ends the tree
        sdk_stdio.close_process_job(process)
        return
    with contextlib.suppress(ProcessLookupError, PermissionError):
        for wait in (0.02, 0):  # a second time for a child that was just being started, which the first one can miss
            os.killpg(process.pid, signal.SIGKILL)  # the server leads a group of its own
            time.sleep(wait)
    if close := getattr(sdk_stdio, "_close_subprocess_transport", None):
        close(process)  # a program that left the group can still hold the other end of the pipes


async def play(cfg: MCPTargetConfig, version: str, scripts: list[list[Any]], *, greet: bool = True, limit: float = 10.0,
               capabilities: dict[str, Any] | None = None, grace: float = GRACE) -> list[Exchange]:
    """Start the server as a scan does, play the scripts one after the other, and stop the server. The first one that ends
    the server, or leaves a request without an answer, is the last one played. ``limit`` is for each answer."""
    argv = cfg.argv()
    first = hello(version) if greet else []
    waits = sum(s for script in scripts for s in script if isinstance(s, (int, float)))
    with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as errlog:
        spawn = asyncio.ensure_future(sdk_stdio._create_platform_compatible_process(
            command=await sdk_stdio._get_executable_command(argv[0]), args=argv[1:],
            env=get_default_environment() | cfg._canary | cfg.env, errlog=errlog, cwd=cfg.cwd))
        try:
            process = await asyncio.shield(spawn)
        except asyncio.CancelledError:
            kill(await spawn)  # interrupted while it started
            raise
        wire, played = _Wire(process, Watch(version, capabilities, cfg._canary)), list[Exchange]()
        try:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout((2 + len(scripts)) * limit + waits):
                    for script in scripts:
                        if played:
                            wire.out = Exchange(wire.watch, played[0].hello, len(played))
                        played.append(wire.out)
                        await wire.play([*first, *script], version, limit)
                        first, played[0].hello = [], played[0].hello or wire.out.answer(HELLO)
                        if wire.out.ended or wire.out.silent:
                            break
            wire.out.greeted = not greet or "result" in (wire.out.hello or {})
            await wire.stop(grace)
        finally:
            kill(process)
            wire._reader.cancel()
        errlog.seek(0)
        wire.out.stderr = "".join(errlog.readlines()[-15:])
    return played
