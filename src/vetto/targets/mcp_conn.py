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
from dataclasses import dataclass, field
from typing import Any

import anyio
import mcp_types as types
from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client

from vetto.config import MCPTargetConfig
from vetto.core.models import ToolCallRecord, ToolSpec
from vetto.safety import classify


class TargetUnreachable(Exception):
    pass


class _StdoutNoise(logging.Handler):
    """Collects non-JSON-RPC lines the server printed on stdout (the SDK logs and skips them).

    On stdio, stdout belongs to the protocol. A server that prints logs there can corrupt messages
    for clients that are less forgiving, so this is reported as a protocol finding.
    """

    def __init__(self) -> None:
        super().__init__(logging.ERROR)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        if "Failed to parse JSONRPC message" not in record.getMessage() or len(self.lines) >= 5:
            return
        exc = record.exc_info[1] if record.exc_info else None
        m = re.search(r"input_value='((?:[^'\\]|\\.)*)'", str(exc or ""))
        self.lines.append((m.group(1) if m else str(exc or "?"))[:120])


_NOISE = _StdoutNoise()
_stdio_logger = logging.getLogger("mcp.client.stdio")
_stdio_logger.addHandler(_NOISE)
_stdio_logger.propagate = False  # keep tracebacks for skipped lines out of the user's terminal


def content_text(result: types.CallToolResult) -> str:
    parts: list[str] = []
    for block in result.content or []:
        text = getattr(block, "text", None)
        parts.append(text if text is not None else f"[{getattr(block, 'type', 'content')}]")
    return "\n".join(parts)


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
    op: str  # "call" | "list"
    args: tuple[Any, ...] = ()
    fut: asyncio.Future[Any] = field(default_factory=lambda: asyncio.get_running_loop().create_future())


class MCPConnection:
    def __init__(self, cfg: MCPTargetConfig, timeout: float = 20.0) -> None:
        self.cfg = cfg
        self.timeout = timeout
        fd, self.stderr_path = tempfile.mkstemp(prefix="vetto-stderr-", suffix=".log")
        os.close(fd)
        self.restarts = 0
        self._worker: asyncio.Task[None] | None = None
        self._queue: asyncio.Queue[_Req | None] | None = None
        self._ready: asyncio.Future[None] | None = None
        self._tools: list[ToolSpec] | None = None
        self._raw_tools: list[types.Tool] = []
        # "auto" probes server/discover and falls back to initialize. Some older servers crash on
        # the probe instead of answering with an error, so connect() retries once in "legacy" mode.
        self.mode: str = "auto"

    # ------------------------------------------------------------------ worker

    def _transport(self) -> tuple[Any, Any]:
        if self.cfg.transport == "stdio":
            argv = self.cfg.argv()
            # Only the declared variables. The SDK merges them over its small safe default set
            # (PATH, HOME, ...). Never pass os.environ: the server under test is untrusted and the
            # parent environment holds API keys and CI tokens.
            params = StdioServerParameters(command=argv[0], args=argv[1:], env=dict(self.cfg.env) or None,
                                           cwd=self.cfg.cwd)
            errlog = open(self.stderr_path, "a", encoding="utf-8")  # noqa: SIM115
            return stdio_client(params, errlog=errlog), errlog
        assert self.cfg.url
        if self.cfg.headers:
            import httpx2  # type: ignore[import-not-found]
            from mcp.client.streamable_http import streamable_http_client

            http = httpx2.AsyncClient(headers=self.cfg.headers)
            return streamable_http_client(self.cfg.url, http_client=http), http
        return self.cfg.url, None

    async def _run_worker(self, queue: asyncio.Queue[_Req | None], ready: asyncio.Future[None]) -> None:
        resource = None
        try:
            transport, resource = self._transport()
            async with Client(transport, read_timeout_seconds=self.timeout, mode=self.mode) as client:
                # vetto validates outputSchema itself, so a violation becomes a finding with the
                # raw response attached instead of an exception that hides the response.
                client.session.validate_tool_result = _skip_validation  # type: ignore[method-assign]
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
            if not ready.done():
                tail = self.stderr_tail(12) if self.stderr_tail(1) else ""
                hint = import_failure_hint(tail, self.cfg.argv()[0]) if self.cfg.transport == "stdio" else None
                ready.set_exception(TargetUnreachable(
                    f"Could not connect to MCP server '{self.cfg.label()}': {_describe(e)}"
                    + (f"\n{tail}" if tail else "") + (f"\n{hint}" if hint else "")))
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
        result: types.CallToolResult | types.ListToolsResult
        try:
            if req.op == "call":
                name, arguments, limit = req.args
                result = await client.call_tool(name, arguments, read_timeout_seconds=limit)
            else:
                cursor = req.args[0] if req.args else None
                result = await client.list_tools(cursor=cursor, cache_mode="refresh")
            if not req.fut.done():
                req.fut.set_result(result)
        except BaseException as e:  # noqa: BLE001
            if not req.fut.done():
                req.fut.set_exception(e if isinstance(e, Exception) else ConnectionError(_describe(e)))
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                raise

    async def _submit(self, op: str, *args: Any, timeout: float) -> Any:
        if self._worker is None or self._worker.done():
            await self.connect()
        assert self._queue is not None
        req = _Req(op, args)
        await self._queue.put(req)
        return await asyncio.wait_for(asyncio.shield(req.fut), timeout)

    # ------------------------------------------------------------------ lifecycle

    async def connect(self) -> None:
        try:
            await self._connect_once()
        except TargetUnreachable:
            if self.mode != "auto":
                raise
            self.mode = "legacy"
            await self._connect_once()

    async def _connect_once(self) -> None:
        self._queue = asyncio.Queue()
        self._ready = asyncio.get_running_loop().create_future()
        self._worker = asyncio.create_task(self._run_worker(self._queue, self._ready))
        try:
            await asyncio.wait_for(asyncio.shield(self._ready), max(self.timeout, 30))
        except TimeoutError as e:
            await self.close()
            raise TargetUnreachable(f"MCP server '{self.cfg.label()}' did not complete the handshake in time.") from e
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
        except (TimeoutError, Exception):  # noqa: BLE001
            worker.cancel()
            with contextlib.suppress(BaseException):
                await asyncio.wait_for(worker, 5)

    async def reconnect(self) -> None:
        await self.close()
        self.restarts += 1
        await self.connect()

    async def __aenter__(self) -> MCPConnection:
        await self.connect()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    # ---------------------------------------------------------------------- calls

    async def list_tools(self) -> list[ToolSpec]:
        if self._tools is not None:
            return self._tools
        tools: list[types.Tool] = []
        cursor: str | None = None
        for _ in range(50):
            page = await self._submit("list", cursor, timeout=max(self.timeout, 30))
            tools.extend(page.tools)
            cursor = page.next_cursor
            if not cursor:
                break
        self._raw_tools = tools
        self._tools = [tool_to_spec(t) for t in tools]
        return self._tools

    @property
    def raw_tools(self) -> list[types.Tool]:
        return self._raw_tools

    async def alive(self, grace: float = 5) -> bool:
        """Health check: the worker is running and the server still answers tools/list within ``grace``."""
        if self._worker is None or self._worker.done():
            return False
        try:
            await self._submit("list", None, timeout=grace)
            return True
        except BaseException:  # noqa: BLE001
            return False

    async def call(self, tool: str, arguments: dict[str, Any], timeout: float | None = None) -> tuple[ToolCallRecord, Any]:
        rec = ToolCallRecord(tool=tool, arguments=arguments)
        limit = timeout or self.timeout
        t0 = time.perf_counter()
        raw = None
        try:
            raw = await self._submit("call", tool, arguments, limit, timeout=limit + 1)
            rec.is_error = bool(raw.is_error)
            rec.result_text = content_text(raw)
            rec.structured = raw.structured_content
        except TimeoutError:
            rec.timed_out = True
            rec.protocol_error = f"no response within {limit:g}s"
        except Exception as e:  # noqa: BLE001
            code = getattr(e, "code", None)
            err = getattr(e, "error", None)
            if code is None and err is not None:
                code = getattr(err, "code", None)
            rec.protocol_error_code = code if isinstance(code, int) else None
            rec.protocol_error = _describe(e)
            # the client's own timeout has no code or the SDK's REQUEST_TIMEOUT (-32001); an error the server
            # sent (-32603 about an upstream timeout) is an answer, not silence
            if rec.protocol_error_code in (None, -32001) and ("timed out" in rec.protocol_error.lower()
                                                              or "timeout" in rec.protocol_error.lower()):
                rec.timed_out = True
        rec.latency_ms = (time.perf_counter() - t0) * 1000
        return rec, raw

    @staticmethod
    def stdout_noise() -> list[str]:
        return list(_NOISE.lines)

    @staticmethod
    def reset_stdout_noise() -> None:
        _NOISE.lines.clear()

    def stderr_tail(self, n: int = 40) -> str:
        try:
            with open(self.stderr_path, encoding="utf-8", errors="replace") as f:
                return "".join(f.readlines()[-n:])
        except OSError:
            return ""


async def _skip_validation(*_a: Any, **_k: Any) -> None:
    return None


_IMPORT_ERROR = re.compile(r"(ModuleNotFoundError|ImportError): (?:No module named |cannot import name )?'?([\w.]+)'?")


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


def import_failure_hint(stderr: str, command: str) -> str | None:
    """Explain a server that died on an import, the usual sign of running in the wrong environment."""
    m = _IMPORT_ERROR.search(stderr or "")
    if not m:
        return None
    exe = shutil.which(command) or command
    # a venv's python is a symlink to the base interpreter, so compare paths before resolving links
    own = os.path.abspath(exe).startswith(os.path.abspath(sys.prefix) + os.sep)
    where = (f"'{command}' is {exe}, which belongs to vetto's own environment ({sys.prefix}), not to your server's."
             if own else f"'{command}' is {exe}.")
    return (f"Hint: the server could not import '{m.group(2)}'. {where} Start the server with the interpreter "
            "that has its dependencies, for example \"path/to/server/.venv/bin/python server.py\" or "
            "\"uv run --directory path/to/server server.py\".")


def _describe(e: BaseException) -> str:
    if isinstance(e, BaseExceptionGroup):
        return "; ".join(_describe(x) for x in e.exceptions)
    msg = str(e) or type(e).__name__
    return msg if type(e).__name__ in msg else f"{type(e).__name__}: {msg}"
