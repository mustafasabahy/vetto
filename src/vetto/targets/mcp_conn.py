"""A resilient MCP client connection.

The SDK ``Client`` runs inside its own asyncio task (an "actor"). The test runner talks to it
through a queue. This isolation matters for a testing tool: when the server under test crashes
or hangs, its cancellation and cleanup stay inside the worker task, and the runner simply starts
a fresh worker. Every outcome (success, isError, protocol error, timeout, dead process) becomes a
``ToolCallRecord``; ``call`` never raises.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import shlex
import shutil
import sys
import tempfile
import time
from collections.abc import Callable
from contextlib import AsyncExitStack
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Literal

import anyio
import mcp_types as types
from mcp import Client, MCPError, StdioServerParameters
from mcp.client import stdio as sdk_stdio
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client
from mcp_types.version import KNOWN_PROTOCOL_VERSIONS
from pydantic import ValidationError

from vetto.config import MCPTargetConfig
from vetto.core.frames import Watch
from vetto.core.models import TOOL_CALL, ToolCallRecord, ToolSpec
from vetto.core.offered import params_of, text_of
from vetto.core.surface import ListFailure, Page
from vetto.rules import RULES, cite
from vetto.safety import classify
from vetto.targets.http import AT_ONCE, PATIENCE, http_status, is_local, old_transport, tap
from vetto.targets.startup import EndsAlone, StartFailure, TargetUnreachable, describe, diagnose
from vetto.targets.wire import kill


class UnsupportedProtocol(TargetUnreachable):
    """The server answered, but speaks no protocol version the SDK inside vetto knows."""

    def __init__(self, message: str, versions: list[str]) -> None:
        super().__init__(message)
        self.versions = versions


logging.getLogger("mcp").addHandler(logging.NullHandler())  # keep what the SDK logs about a broken server out of the
logging.getLogger("mcp").propagate = False  # user's terminal
# asyncio closed the pipes of a server that had just ended, and tells the terminal that it was too late to read the exit code
logging.getLogger("asyncio").addFilter(lambda record: not str(record.msg).startswith("child process pid %d exit status already read"))


class _Tee:
    """A pipe of the server process that shows a Watch everything that goes through it, before the SDK reads it."""

    def __init__(self, pipe: Any, watch: Watch) -> None:
        self._pipe, self._watch = pipe, watch

    def __getattr__(self, name: str) -> Any:
        return getattr(self._pipe, name)

    async def receive(self, max_bytes: int = 65536) -> bytes:
        data: bytes = await self._pipe.receive(max_bytes)
        self._watch.feed(data, False)
        return data

    async def send(self, item: bytes) -> None:
        self._watch.feed(item, True)
        await self._pipe.send(item)


# (method, result) pairs as the server sent them, for the request made in the current task
_RAW: ContextVar[list[tuple[str, dict[str, Any]]] | None] = ContextVar("vetto_raw_results", default=None)

# the server process started in the current task: the SDK does not say how a server ended
LIST_PATIENCE = 30.0  # seconds a list gets at least: without it there is nothing to test
HEALTH = 5.0  # seconds for the answer to a health check, at least
_PROCESS: ContextVar[list[Any] | None] = ContextVar("vetto_process", default=None)
_WATCH: ContextVar[Watch | None] = ContextVar("vetto_watch", default=None)
_spawn = getattr(sdk_stdio, "_create_platform_compatible_process", None)


async def _spawn_and_keep(*args: Any, **kwargs: Any) -> Any:
    assert _spawn is not None
    process = await _spawn(*args, **kwargs)
    if (kept := _PROCESS.get()) is not None:
        kept.append(process)
    if (watch := _WATCH.get()) is not None and hasattr(process, "_stdin"):
        process._stdin, process._stdout = _Tee(process.stdin, watch), _Tee(process.stdout, watch)
    return process


if _spawn is not None:  # another SDK version: vetto still works, without the exit code
    sdk_stdio._create_platform_compatible_process = _spawn_and_keep  # type: ignore[assignment]


class _TapClient(Client):
    """Keeps each raw result. The SDK drops unknown fields and refuses a result that breaks its schema, and
    those are exactly the results a tester has to look at."""

    async def _build_session(self, exit_stack: AsyncExitStack) -> Any:
        session = await super()._build_session(exit_stack)
        dispatcher = getattr(session, "_dispatcher", None)
        send = getattr(dispatcher, "send_raw_request", None)
        if send is None:  # another SDK version: vetto still works, from what the SDK parsed
            return session

        async def tapped(method: str, params: Any, opts: Any = None) -> dict[str, Any]:
            box = _RAW.get()
            raw = None
            if method == TOOL_CALL:  # ask for progress: a server that can send it does so only then
                opts = {**(opts or {}), "on_progress": _ignore}
            try:
                raw = await send(method, params, opts)
            finally:  # an error leaves an empty result, so that it hides the round before it
                if box is not None:
                    box.append((method, dict(raw) if isinstance(raw, dict) else {}))
            return raw

        dispatcher.send_raw_request = tapped  # type: ignore[union-attr, method-assign, assignment]
        return session


def _last(box: list[tuple[str, dict[str, Any]]], method: str) -> dict[str, Any] | None:
    return next((raw for m, raw in reversed(box) if m == method), None)


@dataclass
class Handshake:
    """What the server said about itself when the connection opened."""

    version: str
    method: Literal["initialize", "server/discover"]
    supported: list[str]
    server_name: str
    server_version: str
    capabilities: dict[str, Any]
    instructions: str = ""


class _Request(types.Request[dict[str, Any], str]):
    """Any method with any params. The SDK's own classes refuse to send a number where a string belongs."""


@dataclass
class Answer:
    """A result as sent, and the SDK's objection when it does not match the MCP schema."""

    raw: dict[str, Any]
    refused: str | None = None


def refusal(e: ValidationError) -> str:
    """The first problem in a result the SDK refused, as 'path: message'."""
    first = e.errors(include_url=False, include_input=False)[0]
    return f"{'.'.join(str(p) for p in first['loc'])}: {first['msg']}"


def content_text(result: types.CallToolResult) -> str:
    parts: list[str] = []
    for block in result.content or []:
        text = getattr(block, "text", None)
        parts.append(text if text is not None else f"[{getattr(block, 'type', 'content')}]")
    return "\n".join(parts)


def raw_content_text(raw: dict[str, Any]) -> str:
    """content_text for a result the SDK refused to parse."""
    blocks = raw.get("content")
    parts = []
    for b in blocks if isinstance(blocks, list) else []:
        text = b.get("text") if isinstance(b, dict) else None
        parts.append(text if isinstance(text, str) else f"[{b.get('type', 'content') if isinstance(b, dict) else 'content'}]")
    return "\n".join(parts)


def raw_tool_to_spec(t: dict[str, Any]) -> ToolSpec:
    """tool_to_spec for a tools/list answer the SDK refused as a whole because of one bad tool."""
    raw_ann = t.get("annotations")
    ann = raw_ann if isinstance(raw_ann, dict) else {}

    def hint(key: str) -> bool | None:
        return ann[key] if isinstance(ann.get(key), bool) else None

    out = t.get("outputSchema")
    spec = ToolSpec(
        name=str(t.get("name", "")), description=str(t.get("description") or ""),
        input_schema=t["inputSchema"] if isinstance(t.get("inputSchema"), dict) else {},
        output_schema=out if isinstance(out, dict) and out else None,
        read_only_hint=hint("readOnlyHint"), destructive_hint=hint("destructiveHint"),
        idempotent_hint=hint("idempotentHint"), open_world_hint=hint("openWorldHint"))
    spec.risk, spec.risk_reason = classify(spec)
    return spec


def tool_to_spec(t: types.Tool) -> ToolSpec:
    ann = t.annotations
    spec = ToolSpec(
        name=t.name,
        description=t.description or "",
        input_schema=dict(t.input_schema or {}),
        output_schema=dict(out) if (out := getattr(t, "output_schema", None)) else None,
        read_only_hint=getattr(ann, "read_only_hint", None) if ann else None,
        destructive_hint=getattr(ann, "destructive_hint", None) if ann else None,
        idempotent_hint=getattr(ann, "idempotent_hint", None) if ann else None,
        open_world_hint=getattr(ann, "open_world_hint", None) if ann else None,
    )
    spec.risk, spec.risk_reason = classify(spec)
    return spec


@dataclass
class _Req:
    op: str  # "call" | "request" | "list" | "ping"
    args: tuple[Any, ...] = ()
    fut: asyncio.Future[Any] = field(default_factory=lambda: asyncio.get_running_loop().create_future())


def _looked_at(f: asyncio.Future[Any]) -> None:
    """Without this asyncio prints a traceback for an answer that came after vetto stopped waiting for it."""
    if not f.cancelled():
        f.exception()


class MCPConnection:
    def __init__(self, cfg: MCPTargetConfig, timeout: float = 20.0) -> None:
        self.cfg = cfg
        self.timeout = timeout
        self.watch = Watch(canary=cfg._canary, http=cfg.transport == "http")  # sees every raw message of every connection
        fd, self.stderr_path = tempfile.mkstemp(prefix="vetto-stderr-", suffix=".log")
        os.close(fd)
        self._worker: asyncio.Task[None] | None = None
        self._process: list[Any] = []  # the server of this connection, when it is a program that vetto started
        self._gate: Any = contextlib.nullcontext() if cfg.transport == "stdio" or is_local(cfg.url) else asyncio.Semaphore(AT_ONCE)
        self.reads: Callable[[str], bool] = lambda tool: False  # is this tool known to change nothing? Only then is a call ever sent again
        self._queue: asyncio.Queue[_Req | None] | None = None
        self._ready: asyncio.Future[None] | None = None
        self.handshake: Handshake | None = None
        self.offer_client = False  # declare roots and elicitation on the next connection; see _client_side
        self.asked_client: set[str] = set()
        # "auto" probes server/discover and falls back to initialize. Some older servers crash on
        # the probe instead of answering with an error, so connect() retries once in "legacy" mode.
        self.mode: str = "auto"
        # npx, uvx and docker may download the server first: the first start gets time for that
        self.start_timeout = max(timeout, 120.0) if re.search(r"(^|[\s/\\])(npx|uvx?|bunx|docker)\s", cfg.command or "") else timeout
        self._stderr_from = 0  # where the output of the current process starts
        self._http: dict[str, Any] = {}  # status and content type of the last answer

    def _client_side(self) -> dict[str, Any]:
        """The least a client can offer: no folder at all, and "decline" to every question. No real data."""
        async def roots(ctx: Any) -> types.ListRootsResult:
            self.asked_client.add("roots")
            return types.ListRootsResult(roots=[])

        async def elicit(ctx: Any, params: Any) -> types.ElicitResult:
            self.asked_client.add("elicitation")
            return types.ElicitResult(action="decline")

        return {"list_roots_callback": roots, "elicitation_callback": elicit} if self.offer_client else {}

    # ------------------------------------------------------------------ worker

    def _transport(self) -> tuple[Any, Any]:
        if self.cfg.transport == "stdio":
            argv = self.cfg.argv()
            # Only the declared variables. The SDK merges them over its small safe default set
            # (PATH, HOME, ...). Never pass os.environ: the server under test is untrusted and the
            # parent environment holds API keys and CI tokens.
            params = StdioServerParameters(command=argv[0], args=argv[1:], env=self.cfg._canary | self.cfg.env or None,
                                           cwd=self.cfg.cwd, encoding_error_handler="replace")  # one bad byte must not end the scan
            errlog = open(self.stderr_path, "a", encoding="utf-8")  # noqa: SIM115
            self._stderr_from = os.path.getsize(self.stderr_path)
            return stdio_client(params, errlog=errlog), errlog
        assert self.cfg.url
        http = create_mcp_http_client(headers=self.cfg.headers or None)

        async def seen(response: Any) -> None:
            self._http = {"status": response.status_code, "web_page": "text/html" in response.headers.get("content-type", ""),
                          "moved": response.headers.get("location", "")}

        http.event_hooks["response"].append(seen)
        tap(http, self.watch)
        return streamable_http_client(self.cfg.url, http_client=http), http

    async def _guarded(self, queue: asyncio.Queue[_Req | None], ready: asyncio.Future[None]) -> None:
        """Whoever cancels the worker also ends the server, at once. The SDK stops the server by itself, but not when it is
        cancelled while it does that: then its reader waits without end for a server that nobody told to stop."""
        process = self._process = []
        work = asyncio.ensure_future(self._run_worker(queue, ready, process))
        try:
            await asyncio.shield(work)
        except asyncio.CancelledError:
            work.cancel()
            for p in process:
                kill(p)
            await asyncio.wait({work}, timeout=5)
            raise

    async def _run_worker(self, queue: asyncio.Queue[_Req | None], ready: asyncio.Future[None], process: list[Any]) -> None:
        resource = None
        box: list[tuple[str, dict[str, Any]]] = []
        self._http = {}
        _PROCESS.set(process)
        _WATCH.set(self.watch)
        self.watch.opened()
        t0 = time.monotonic()
        try:
            transport, resource = self._transport()
            _RAW.set(box)
            async with _TapClient(transport, read_timeout_seconds=self.start_timeout, mode=self.mode, **self._client_side()) as client:
                _RAW.set(None)
                self.start_timeout = self.timeout  # what had to be downloaded is there now
                self.handshake = _handshake(client, box)
                # vetto validates outputSchema itself, so a violation becomes a finding with the
                # raw response attached instead of an exception that hides the response.
                client.session.validate_tool_result = _ignore  # type: ignore[method-assign]
                # for the lists: a call and a raw request bring their own limit
                client.session._session_read_timeout_seconds = max(self.timeout, LIST_PATIENCE)
                if not ready.done():
                    ready.set_result(None)
                async with anyio.create_task_group() as tg:
                    while True:
                        req = await queue.get()
                        if req is None:
                            tg.cancel_scope.cancel()
                            break
                        tg.start_soon(self._handle, client, req)
        except BaseException as e:  # noqa: BLE001
            versions = unsupported_versions(e, _last(box, "server/discover"))
            if not ready.done() and versions:
                ready.set_exception(UnsupportedProtocol(
                    f"MCP server '{self.cfg.label()}' speaks only MCP {', '.join(versions)}, which vetto does not support "
                    "yet.", versions))
            elif not ready.done():
                ready.set_exception(diagnose(
                    e, self.cfg, stderr=self.stderr_tail(200), printed=self.watch.noise,
                    code=process[0].returncode if process else None,
                    refused=describe(e) if isinstance(e, Exception) and _answered(e) else "", broke=self._broke(), **self._http,
                    waited=time.monotonic() - t0 if _is_timeout(e) else None))
        finally:
            # fail anything still waiting
            while not queue.empty():
                req = queue.get_nowait()
                if req is not None and not req.fut.done():
                    req.fut.set_exception(ConnectionError("server connection closed"))
            if resource is not None and hasattr(resource, "close"):
                try:
                    res = resource.close()
                    if asyncio.iscoroutine(res):
                        await res
                except Exception:  # noqa: BLE001
                    pass

    async def _handle(self, client: Client, req: _Req) -> None:
        result: Any
        box: list[tuple[str, dict[str, Any]]] = []
        _RAW.set(box)  # each request runs in its own task, so this is private to it
        try:
            if req.op == "call":
                name, arguments, limit = req.args
                parsed: types.CallToolResult | None = None
                try:
                    parsed = await client.call_tool(name, arguments, read_timeout_seconds=limit)
                except Exception as e:
                    raw = _last(box, "tools/call")
                    if raw is None or not (isinstance(e, ValidationError) or raw.get("resultType") == "input_required"):
                        raise
                    result = (None, Answer(raw, refusal(e) if isinstance(e, ValidationError) else None))
                else:
                    raw = _last(box, "tools/call")
                    result = (parsed, Answer(raw if raw is not None else _dump(parsed)))
            elif req.op == "request":
                method, params, limit = req.args
                refused = None
                try:
                    await client.session.send_request(_Request(method=method, params=params), types.Result, limit)
                except ValidationError as e:
                    refused = refusal(e)
                if (raw := _last(box, method)) is None:
                    raise ConnectionError("the server sent no result")
                result = (None, Answer(raw, refused))
            elif req.op == "ping":
                hs = self.handshake
                if hs is not None and hs.method == "server/discover":  # ping is gone in 2026-07-28
                    result = await client.session.send_discover(hs.version)
                else:
                    result = await client.session.send_ping()
            else:
                method, cursor = req.args
                ask = {"tools/list": client.list_tools, "resources/list": client.list_resources,
                       "resources/templates/list": client.list_resource_templates, "prompts/list": client.list_prompts}
                try:
                    page = await ask[method](cursor=cursor, cache_mode="refresh")  # type: ignore[operator]
                except ValidationError as e:
                    if (raw := _last(box, method)) is None:
                        raise
                    result = Page(raw, refused=refusal(e))
                else:
                    raw = _last(box, method)
                    result = Page(raw if raw is not None else _dump(page), parsed=page)
            if not req.fut.done():
                req.fut.set_result(result)
        except BaseException as e:  # noqa: BLE001
            if not req.fut.done():
                req.fut.set_exception(e if isinstance(e, Exception) else ConnectionError(describe(e)))
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                raise

    async def _submit(self, op: str, *args: Any, timeout: float) -> Any:
        if not self.up:
            await self.connect()
        once = op == "call" and not self.reads(args[0])  # 429 can come from behind the server, after half of the work
        for tries_left in (2, 1, 0):
            assert self._queue is not None
            req = _Req(op, args)
            req.fut.add_done_callback(_looked_at)
            try:
                async with self._gate:
                    await self._queue.put(req)
                    return await asyncio.wait_for(asyncio.shield(req.fut), timeout)
            except MCPError as e:
                wait = e.error.data  # vetto.targets.http wrote it, unless a server of its own accord uses this code
                if http_status(e.error.code) != 429 or not tries_left or once or not (isinstance(wait, float) and wait <= PATIENCE):
                    raise
                await asyncio.sleep(wait)

    # ------------------------------------------------------------------ lifecycle

    async def connect(self) -> None:
        try:
            await self._connect_once()
        except TargetUnreachable as first:
            if self.mode != "auto":
                raise
            self.mode, self.start_timeout = "legacy", self.timeout
            try:
                await self._connect_once()
            except TargetUnreachable as second:
                if self._http.get("status") in (400, 404, 405) and await old_transport(self.cfg.url or "", self.cfg.headers):
                    raise StartFailure("This server speaks HTTP+SSE, the transport of MCP 2024-11-05, which vetto cannot test.",
                                       "serve it over Streamable HTTP, which replaced it, and give vetto that address.") from None
                # "speaks only 2099-01-01" says more than whatever the second handshake ran into
                if isinstance(first, UnsupportedProtocol) and not isinstance(second, UnsupportedProtocol):
                    raise first from None
                if isinstance(first, StartFailure) and isinstance(second, StartFailure) and first.stderr.strip() and not second.stderr.strip():
                    raise first from None  # the server said why the first time, and nothing the second
                raise

    async def _connect_once(self) -> None:
        self._queue = asyncio.Queue()
        self._ready = asyncio.get_running_loop().create_future()
        self._worker = asyncio.create_task(self._guarded(self._queue, self._ready))
        try:
            await asyncio.wait_for(asyncio.shield(self._ready), limit := max(self.start_timeout, 30))
        except TimeoutError as e:
            self._ready.add_done_callback(_looked_at)
            said = self.stderr_tail(200)
            await self.close()
            raise diagnose(e, self.cfg, stderr=said, printed=self.watch.noise, waited=limit) from e
        except TargetUnreachable:
            await self.close()
            raise

    async def close(self) -> None:
        worker, queue = self._worker, self._queue
        self._worker = None
        if worker is None:
            return
        if queue is not None and not worker.done():
            queue.put_nowait(None)
        try:
            await asyncio.wait_for(asyncio.shield(worker), 5)
        except asyncio.CancelledError:  # a scan that ran out of time: the next close() waits for the process
            self._worker = worker
            raise
        except (TimeoutError, Exception):  # noqa: BLE001
            worker.cancel()
            await asyncio.wait({worker}, timeout=6)

    async def reconnect(self) -> None:
        await self.close()
        await self.connect()

    async def ends_alone(self, seconds: float = 8) -> EndsAlone | None:
        """Start the server again and ask it for nothing. One that logs in after its first answer, and gives up when it cannot,
        ends under whatever vetto sends next, and that message is not the reason."""
        await self.reconnect()
        until = time.monotonic() + seconds
        while self._process and (code := self._process[-1].returncode) is None and time.monotonic() < until:
            await asyncio.sleep(0.05)
        if not self._process or code is None:
            return None
        why = diagnose(RuntimeError("ended"), self.cfg, stderr=self.stderr_tail(200), code=code)
        return EndsAlone(why.cause.replace("before it answered", "right after its first answer, before vetto asked it for anything"), why.fix, why.stderr,
                         missing=why.missing, login=why.login)

    async def __aenter__(self) -> MCPConnection:
        await self.connect()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.dispose()

    async def dispose(self) -> None:
        """Close for good. What the server printed may hold secrets, so the file goes too."""
        await self.close()
        with contextlib.suppress(OSError):
            os.unlink(self.stderr_path)

    # ---------------------------------------------------------------------- calls

    async def page(self, method: str, cursor: str | None = None) -> Page:
        """One page of a list. Raises ListFailure when there is no usable answer, never anything else."""
        limit = max(self.timeout, LIST_PATIENCE)
        try:
            page: Page = await self._submit("list", method, cursor, timeout=limit)
            return page
        except Exception as e:  # noqa: BLE001
            if _answered(e):
                raise ListFailure(describe(e), error_code(e)) from e
            timed_out = _is_timeout(e)
            said = f"no answer to {method} within {limit:g}s"
            raise ListFailure(said if timed_out else describe(e), None, timed_out=timed_out,
                              # as for a call: a server that is busy, not dead, gets as long as a call has
                              died=not await self.responds(self.timeout if timed_out else 0)) from e

    async def alive(self, grace: float = 0) -> bool:
        """Health check: the worker is running and the server still answers tools/list in time. An
        error is an answer too: a server without tools says -32601 and is alive."""
        return await self._answers("list", "tools/list", None, grace=grace)

    async def responds(self, grace: float = 0) -> bool:
        """Health check that does not depend on any list: ping, or server/discover from 2026-07-28 on."""
        return await self._answers("ping", grace=grace)

    @property
    def up(self) -> bool:
        return self._worker is not None and not self._worker.done()

    async def _answers(self, op: str, *args: Any, grace: float) -> bool:
        if not self.up:
            return False
        try:
            await self._submit(op, *args, timeout=max(grace, HEALTH))
            return True
        except BaseException as e:  # noqa: BLE001
            return isinstance(e, Exception) and _answered(e)

    async def call(self, tool: str, arguments: dict[str, Any], timeout: float | None = None,
                   method: str = TOOL_CALL) -> tuple[ToolCallRecord, Answer | None]:
        rec = ToolCallRecord(tool=tool, arguments=arguments)
        limit = timeout or self.timeout
        what = ("call", tool, arguments) if method == TOOL_CALL else ("request", method, params_of(method, tool, arguments))
        t0 = time.perf_counter()
        answer: Answer | None = None
        try:
            parsed, answer = await self._submit(*what, limit, timeout=limit + 1)
            assert answer is not None
            if answer.raw.get("resultType") == "input_required":
                # the tool wants the user, a model or a folder, and vetto offers none: nothing to judge here
                rec.protocol_error_code = types.MISSING_REQUIRED_CLIENT_CAPABILITY
                rec.protocol_error = "it asked the client for more input, which vetto does not support yet"
                answer = None
            elif method != TOOL_CALL:
                rec.raw, rec.result_text = answer.raw, text_of(method, answer.raw)
            elif parsed is not None:
                rec.is_error = bool(parsed.is_error)
                rec.result_text = content_text(parsed)
                rec.structured = parsed.structured_content
            else:
                rec.is_error = answer.raw.get("isError") is True
                rec.result_text = raw_content_text(answer.raw)
                rec.structured = answer.raw.get("structuredContent")
        except TimeoutError:
            rec.timed_out = True
            rec.protocol_error = f"no response within {limit:g}s"
        except Exception as e:  # noqa: BLE001
            rec.protocol_error_code = error_code(e)
            rec.protocol_error = describe(e)
            rec.timed_out = _is_timeout(e)
        rec.latency_ms = (time.perf_counter() - t0) * 1000
        return rec, answer

    def _broke(self) -> str:
        """What is wrong with the server's first answer, by the rules it has to follow."""
        w, rules = self.watch, ("LC-INIT-001", "DISC-001", "RPC-RESP-001", "RPC-RESP-002")
        rule = next((r for r in rules if r in w.broken), None) if self.handshake is None else None
        return f"{w.broken[rule].what}. {cite(rule, w.version) or cite(rule, RULES[rule].versions[-1])}" if rule else ""

    def log_since(self, start: int, most: int = 200_000) -> str:
        """What the server wrote to stderr since the log was ``start`` bytes long: the end of it when it is a lot."""
        with contextlib.suppress(OSError), open(self.stderr_path, "rb") as f:
            f.seek(max(start, os.path.getsize(self.stderr_path) - most))
            return f.read(most).decode(errors="replace").replace("\r\n", "\n")
        return ""

    def stderr_tail(self, n: int = 40) -> str:
        try:
            with open(self.stderr_path, encoding="utf-8", errors="replace") as f:
                f.seek(self._stderr_from)
                return "".join(f.readlines()[-n:])
        except OSError:
            return ""


async def _ignore(*_a: Any, **_k: Any) -> None:
    return None


def _dump(model: Any) -> dict[str, Any]:
    out: dict[str, Any] = model.model_dump(by_alias=True, mode="json", exclude_unset=True)
    return out


def _handshake(client: Client, box: list[tuple[str, dict[str, Any]]]) -> Handshake:
    found = client.session.discover_result
    raw = _last(box, "server/discover" if found else "initialize") or {}
    caps = raw.get("capabilities")
    info = client.server_info
    return Handshake(
        version=client.protocol_version, method="server/discover" if found else "initialize",
        supported=[str(v) for v in found.supported_versions] if found else [],
        server_name=info.name if info else "", server_version=info.version if info else "",
        # as sent: the SDK's model drops capabilities it does not know
        capabilities=caps if isinstance(caps, dict) else client.server_capabilities.model_dump(
            by_alias=True, mode="json", exclude_none=True),
        instructions=said if isinstance(said := raw.get("instructions"), str) else "")


def error_code(e: BaseException) -> int | None:
    code = getattr(e, "code", None)
    if code is None:
        code = getattr(getattr(e, "error", None), "code", None)
    return code if isinstance(code, int) else None


def _is_timeout(e: BaseException) -> bool:
    """The client's own timeout: no code, or the SDK's REQUEST_TIMEOUT (-32001). An error the server sent
    (-32603 about an upstream timeout) is an answer, not silence."""
    text = describe(e).lower()
    return error_code(e) in (None, types.REQUEST_TIMEOUT) and ("timed out" in text or "timeout" in text)


def _answered(e: Exception) -> bool:
    """True when the exception is an error response from the server, not silence or a closed connection."""
    code = error_code(e)
    closed = code == types.CONNECTION_CLOSED and "connection closed" in str(e).lower()
    return code is not None and not closed and not _is_timeout(e)


def unsupported_versions(e: BaseException, discovered: dict[str, Any] | None = None) -> list[str]:
    """The versions a server named when none of them is one the SDK speaks, else []."""
    named = (discovered or {}).get("supportedVersions")
    if isinstance(named, list) and named and not set(map(str, named)) & set(KNOWN_PROTOCOL_VERSIONS):
        return [str(v) for v in named]
    if isinstance(e, BaseExceptionGroup):
        return next((v for x in e.exceptions if (v := unsupported_versions(x))), [])
    if error_code(e) == types.UNSUPPORTED_PROTOCOL_VERSION:
        data = getattr(getattr(e, "error", None), "data", None)
        named = data.get("supported") if isinstance(data, dict) else None
        named = [str(v) for v in named] if isinstance(named, list) else []
        return [] if set(named) & set(KNOWN_PROTOCOL_VERSIONS) else named
    m = re.search(r"Unsupported protocol version from the server: (\S+)", str(e))
    return [m.group(1)] if isinstance(e, RuntimeError) and m else []


_PYTHON = re.compile(r"^python(3(\.\d+)?)?$")


def _inside(path: str, prefix: str) -> bool:
    # a venv's python is a symlink to the base interpreter, so compare paths before resolving links
    return os.path.abspath(path).startswith(os.path.abspath(prefix) + os.sep)


def isolated_tool_env(prefix: str | None = None, cwd: str | None = None) -> bool:
    """True when vetto runs from its own throwaway environment (uvx, uv tool, pipx), which can never hold
    the server's dependencies. False for a project venv the user put vetto in (``uv add --dev vetto``)."""
    prefix = os.path.abspath(prefix or sys.prefix)
    here = os.path.abspath(cwd or os.getcwd())
    if here == prefix or here.startswith(prefix + os.sep) or prefix.startswith(here + os.sep):
        return False  # the venv belongs to the folder vetto runs in
    markers = (f"{os.sep}uv{os.sep}tools{os.sep}", f"{os.sep}archive-v", f"{os.sep}.cache{os.sep}uv{os.sep}",
               f"{os.sep}pipx{os.sep}venvs{os.sep}", f"{os.sep}uv{os.sep}environments-")
    return any(m in prefix + os.sep for m in markers)


def resolve_interpreter(command: str, path: str | None = None, prefix: str | None = None,
                        cwd: str | None = None) -> tuple[str, str | None]:
    """A bare ``python`` that would start vetto's own isolated environment is looked up on PATH again,
    without that environment. Returns (command, note); the command is unchanged in every other case."""
    try:
        argv = shlex.split(command)
    except ValueError:
        return command, None
    if not argv or not _PYTHON.match(argv[0]):
        return command, None
    prefix = prefix or sys.prefix
    search = path if path is not None else os.environ.get("PATH", "")
    found = shutil.which(argv[0], path=search)
    if not found or not _inside(found, prefix) or not isolated_tool_env(prefix, cwd):
        return command, None
    rest = os.pathsep.join(d for d in search.split(os.pathsep) if d and not _inside(os.path.join(d, "x"), prefix))
    other = shutil.which(argv[0], path=rest) or (shutil.which("python3", path=rest) if argv[0] == "python" else None)
    if not other:
        return command, (f"'{argv[0]}' in the server command is vetto's own isolated environment ({prefix}), which "
                         "does not have your server's dependencies, and no other Python is on PATH. Give the full "
                         "path of the interpreter that has them.")
    new = shlex.join([other, *argv[1:]])
    return new, (f"'{argv[0]}' in the server command would have started vetto's own isolated environment, so the "
                 f"server was started with {other} from your PATH instead. Give a full interpreter path to choose.")
