"""MCP over Streamable HTTP: what vetto reads there, and what it says about it. Every server runs on 127.0.0.1."""

from __future__ import annotations

import asyncio
import contextlib
import http.server
import json
import threading
from collections import Counter
from collections.abc import Iterator
from typing import Any

import pytest

from tests.conftest import OUT, run
from tests.easy import HttpServer
from vetto.config import Config, config_for_command
from vetto.core.frames import Watch
from vetto.core.models import Evidence, Verdict
from vetto.targets.http import Events, is_local
from vetto.targets.mcp_conn import MCPConnection
from vetto.targets.mcp_server import MCPServerTarget
from vetto.targets.startup import StartFailure

STREAM = (b'event: message\r\ndata: {"a": 1}\r\n\r\n: ping\n\nid: 1\ndata:\n\nevent: endpoint\ndata: /x\n\n'
          b'data: {\ndata:  "b": 2}\n\n')
JSON, SSE = {"content-type": "application/json; charset=utf-8"}, {"content-type": "text/event-stream"}
CALL: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
READY: dict[str, Any] = {"jsonrpc": "2.0", "method": "notifications/initialized"}


@pytest.mark.parametrize("size", [1, 2, 3, 7, len(STREAM)])
def test_a_stream_is_cut_into_its_messages(size: int) -> None:
    events = Events()
    found = [data for i in range(0, len(STREAM), size) for data in events.feed(STREAM[i:i + size])]
    assert found == [b'{"a": 1}', b'{\n "b": 2}'], "no comment, no empty event and no event of another kind is a message"


def test_vetto_reads_the_messages_of_a_correct_server() -> None:
    async def scan(url: str) -> Watch:
        cfg = config_for_command(url).target.mcp
        assert cfg is not None
        async with MCPConnection(cfg) as conn:
            await conn.page("tools/list")
            await conn.call("get_time", {})
        return conn.watch

    with HttpServer() as server:
        watch = asyncio.run(scan(server.url))
    assert watch.seen["RPC-MSG-001"] >= 3 and watch.seen["RPC-RESP-001"] >= 3 and watch.broken == {} and watch.noise == []
    assert watch.seen["HTTP-CT-001"] >= 3


@pytest.mark.parametrize(("rule", "method", "message", "status", "headers"), [
    ("HTTP-202-001", "POST", READY, 200, {}),
    ("HTTP-202-001", "POST", READY, 202, {"content-length": "2"}),
    ("HTTP-CT-001", "POST", CALL, 200, {"content-type": "text/html"}),
    ("HTTP-CT-002", "POST", CALL, 200, {}),
    ("HTTP-GET-001", "GET", None, 200, {"content-type": "text/html"}),
    ("HTTP-SESS-001", "POST", CALL, 200, {**JSON, "mcp-session-id": "a b"}),
])
def test_what_breaks_a_rule_of_the_transport(rule: str, method: str, message: Any, status: int, headers: dict[str, str]) -> None:
    watch = Watch(http=True)
    watch.answer(method, message, status, headers)
    assert rule in watch.broken


@pytest.mark.parametrize(("method", "message", "status", "headers"), [
    ("POST", READY, 202, {"content-length": "0"}), ("POST", READY, 202, {}), ("POST", READY, 400, JSON),
    ("POST", CALL, 200, JSON), ("POST", CALL, 200, {**SSE, "mcp-session-id": "3f-A~!"}), ("POST", CALL, 502, {"content-type": "text/html"}),
    ("POST", CALL, 307, {}), ("POST", CALL, 429, {}), ("GET", None, 200, SSE), ("GET", None, 405, {}), ("GET", None, 404, JSON),
    ("DELETE", None, 200, {}), ("DELETE", None, 405, {}),
])
def test_what_breaks_none(method: str, message: Any, status: int, headers: dict[str, str]) -> None:
    watch = Watch(http=True)
    watch.answer(method, message, status, headers)
    assert watch.broken == {}


def test_messages_of_http_are_judged_whole() -> None:
    """A JSON body may stand on many lines, and an error without an id refuses a message. Neither is right on stdio."""
    watch = Watch(http=True)
    watch.whole(json.dumps(READY).encode(), True)
    watch.whole(json.dumps(CALL).encode(), True)
    watch.whole(json.dumps({"jsonrpc": "2.0", "id": 1, "result": {}}, indent=2).encode(), False)
    watch.whole(b'{"jsonrpc": "2.0", "id": null, "error": {"code": -32000, "message": "no"}}', False)
    watch.whole(b"<html>", False)
    assert watch.broken == {} and watch.noise == [] and watch.seen["RPC-RESP-001"] == 1
    watch.whole(b'{"jsonrpc": "2.0", "id": 9, "method": "ping"}', False)
    assert "HTTP-NOREQ-001" in watch.broken and "STDIO-003" not in watch.broken


@pytest.mark.parametrize(("answer", "status", "broken"), [
    # what the Python SDK 1.x writes when it refuses a request, for example one without a session
    ({"id": "server-error", "error": {"code": -32600, "message": "Bad Request: Missing session ID"}}, 400, set()),
    ({"id": "server-error", "error": {"code": "x", "message": "no"}}, 404, {"RPC-ERR-002"}),
    ({"id": "server-error", "error": {"code": -32600, "message": "no"}}, 200, {"RPC-RESP-001"}),
    ({"id": "somebody", "result": {}}, 400, {"RPC-RESP-001"}),
])
def test_a_refused_request_may_get_an_error_with_an_id_of_its_own(answer: dict[str, Any], status: int, broken: set[str]) -> None:
    watch = Watch(http=True)
    watch.whole(json.dumps(CALL).encode(), True)
    watch.whole(json.dumps({"jsonrpc": "2.0", **answer}).encode(), False, status)
    assert set(watch.broken) == broken


class Raw(http.server.BaseHTTPRequestHandler):
    """A correct stateless server of MCP 2025-11-25, and what its subclasses do to one tool call."""

    protocol_version = "HTTP/1.1"
    calls = 0

    def log_message(self, *a: object) -> None:
        pass

    def out(self, status: int, body: bytes = b"", kind: str = "application/json", **headers: str) -> None:
        self.send_response(status)
        for name, value in {"Content-Type": kind, "Content-Length": str(len(body)), **{k.replace("_", "-"): v for k, v in headers.items()}}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self.out(405)

    tools = [("get_time", True)]
    given: dict[str, Any] = {}  # the parameters of the call that is being answered

    def tool(self, ident: Any) -> None:
        self.answer(ident, {"content": [{"type": "text", "text": "noon"}]})

    def answer(self, ident: Any, result: Any = None, error: Any = None) -> None:
        self.out(200, json.dumps({"jsonrpc": "2.0", "id": ident, **({"error": error} if error else {"result": result})}).encode())

    def do_POST(self) -> None:
        m = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if "id" not in m:
            return self.out(202)
        if m["method"] == "tools/call":
            type(self).calls += 1
            self.given = m["params"]
            return self.tool(m["id"])
        schema = {"type": "object", "properties": {"q": {"type": "string"}}}
        known = {"initialize": {"protocolVersion": "2025-11-25", "capabilities": {"tools": {}}, "serverInfo": {"name": "raw", "version": "1"}},
                 "tools/list": {"tools": [{"name": n, "inputSchema": schema, "annotations": {"readOnlyHint": reads}} for n, reads in self.tools]}, "ping": {}}
        if m["method"] in known:
            return self.answer(m["id"], known[m["method"]])
        self.answer(m["id"], error={"code": -32601, "message": "Method not found"})


@contextlib.contextmanager
def served(kind: type[Raw], **more: Any) -> Iterator[Config]:
    """This handler on a free port of 127.0.0.1, and the config of a short scan of it."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), type("Fresh", (kind,), {"calls": 0, **more}))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    cfg = config_for_command(f"http://127.0.0.1:{server.server_port}/mcp")
    cfg.runs.timeout_seconds, cfg.report.output_dir = 3, str(OUT)
    cfg.techniques = ["equivalence", "protocol"]
    try:
        yield cfg
    finally:
        server.shutdown()


def scanned(kind: type[Raw], **more: Any) -> Any:
    with served(kind, **more) as cfg:
        return run(cfg)


class Gateway(Raw):
    """A proxy in front of a healthy server answers in its place."""

    def tool(self, ident: Any) -> None:
        self.out(502, b"<html>Bad Gateway</html>", "text/html") if self.calls % 2 else super().tool(ident)


class Busy(Raw):
    """Every other call has to come back later."""

    def tool(self, ident: Any) -> None:
        self.out(429, b"slow down", "text/plain", Retry_After="0") if self.calls % 2 else super().tool(ident)


class Broken(Raw):
    def tool(self, ident: Any) -> None:
        self.answer(ident, error={"code": -32603, "message": "Internal error"})


def test_an_http_error_is_no_answer_of_the_server_and_no_finding() -> None:
    clean, gateway, busy = scanned(Raw), scanned(Gateway), scanned(Busy)
    for result in (clean, gateway, busy):
        assert [f.case.title for f in result.findings() if f.verdict in (Verdict.FAIL, Verdict.FLAKY)] == []
    assert any("HTTP 502 came back" in (r.skip_reason or "") for r in gateway.results), "what vetto could not test is said"
    decided = [sum(r.verdict == Verdict.PASS and r.case.title.startswith("get_time") for r in x.results) for x in (clean, busy)]
    assert decided[0] == decided[1] > 0, "after 429 vetto asks a tool that reads again, so nothing about it is lost"


def test_an_internal_error_of_the_server_is_still_found() -> None:
    assert any(f.verdict == Verdict.FAIL and "-32603" in f.actual for f in scanned(Broken).findings())


class OddCode(Raw):
    """Answers with the code that vetto uses inside for HTTP 429, and with data that is no time to wait."""

    data: Any = None

    def tool(self, ident: Any) -> None:
        self.answer(ident, error={"code": -1_000_429, "message": "odd", "data": self.data})


@pytest.mark.parametrize("data", [None, {"wait": 1}, 1e9])
def test_only_vetto_itself_says_how_long_to_wait(data: Any) -> None:
    async def called(cfg: Config) -> Any:
        assert cfg.target.mcp
        async with MCPServerTarget(cfg.target.mcp, timeout=3) as target:
            return (await target.call("get_time", {}))[0]

    with served(OddCode, data=data) as cfg:
        assert asyncio.run(asyncio.wait_for(called(cfg), 20)).protocol_error == "MCPError: odd"


class Limited(Raw):
    """Counts how often each call arrives, and never lets one through."""

    tools = [("get_time", True), ("create_note", False), ("sync_all", None)]
    seen: list[str] = []

    def tool(self, ident: Any) -> None:
        self.seen.append(self.given["name"])
        self.out(429, b"", "text/plain", Retry_After="0")


def test_after_429_only_a_call_that_reads_is_sent_again() -> None:
    async def call_each(cfg: Config) -> list[Any]:
        assert cfg.target.mcp
        async with MCPServerTarget(cfg.target.mcp, timeout=3) as target:
            return [(await target.call(name, {}))[0] for name, _ in Limited.tools]

    seen: list[str] = []
    with served(Limited, seen=seen) as cfg:
        records = asyncio.run(call_each(cfg))
    assert Counter(seen) == {"get_time": 3, "create_note": 1, "sync_all": 1}, "a tool that may write is never sent twice"
    assert all("HTTP 429 came back" in rec.refused[0] for rec in records)
    seen.clear()
    with served(Limited, seen=seen) as cfg:
        cfg.safety.allow_side_effects = cfg.safety.allow_destructive = True
        result = run(cfg)
    tried = [r for r in result.results for x in r.runs for st in x.observation.steps if st.call.tool == "create_note"]
    assert tried and all(r.verdict == Verdict.SKIPPED and "HTTP 429" in (r.skip_reason or "") for r in tried)
    assert not [f for f in result.findings() if f.verdict in (Verdict.FAIL, Verdict.FLAKY)]


class BreaksOnEmoji(Raw):
    """HTTP 500 for one kind of input."""

    def bad(self) -> bool:
        return "🎉" in str(self.given.get("arguments", {}).get("q", ""))

    def tool(self, ident: Any) -> None:
        self.out(500, b"Internal Server Error", "text/plain") if self.bad() else super().tool(ident)


class BreaksOnce(BreaksOnEmoji):
    """500 for the same input only the first time."""

    met: set[str] = set()

    def bad(self) -> bool:
        new = (this := json.dumps(self.given.get("arguments"))) not in self.met
        self.met.add(this)
        return super().bad() and new


class BreaksAlways(Raw):
    def tool(self, ident: Any) -> None:
        self.out(500, b"Internal Server Error", "text/plain")


class BreaksLater(Raw):
    """The tool works at first. From then on it is the server that is broken, not the input."""

    def tool(self, ident: Any) -> None:
        super().tool(ident) if self.calls < 4 else self.out(500, b"Internal Server Error", "text/plain")


class Overloaded(BreaksOnEmoji):
    refused: list[Any] = []

    def tool(self, ident: Any) -> None:
        if not self.bad():
            return Raw.tool(self, ident)
        self.refused.append(ident)
        self.out(503, b"", "text/plain")


def test_a_server_that_is_overloaded_is_not_asked_again() -> None:
    refused: list[Any] = []
    scanned(Overloaded, refused=refused)
    assert len(refused) == 1


def test_http_500_for_one_input_every_time_is_a_note() -> None:
    [note] = [f for f in scanned(BreaksOnEmoji).findings() if "HTTP 500" in f.actual]
    assert note.case.title == "get_time · no input gets HTTP 500" and note.evidence == Evidence.NOTE and "'get_time' answers HTTP 500 to {\"q\":" in note.actual
    assert "vetto call http://127.0.0.1" in note.reproduce and "get_time" in note.reproduce
    for kind, more in ((BreaksOnce, {"met": set()}), (BreaksAlways, {}), (BreaksLater, {}), (Overloaded, {}), (BreaksOnEmoji, {"tools": [("sync_all", False)]})):
        result = scanned(kind, **more)
        assert [f.actual for f in result.findings() if "HTTP 5" in f.actual] == [], kind
        assert more.get("tools") or any("HTTP 50" in (r.skip_reason or "") for r in result.results)


# ------------------------------------------------------------------ addresses that cannot be tested


class Refuses(Raw):
    """Every POST gets the status that stands in the path."""

    asked: list[str] = []
    to = ""

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        self.asked.append(self.headers.get("Authorization", ""))
        self.out(int(self.path.strip("/")), b"no", "text/plain", **({"Location": self.to} if self.to else {}))


class OldTransport(Refuses):
    def do_GET(self) -> None:
        self.out(200, b"event: endpoint\r\ndata: /messages?session=1\r\n\r\n", "text/event-stream")


class NewStream(Refuses):
    def do_GET(self) -> None:
        self.out(200, b": hello\n\nevent: message\ndata: {}\n\n", "text/event-stream")


def why_not(kind: type[Raw], path: str, **more: Any) -> StartFailure:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), type("Fresh", (kind,), more))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    cfg = config_for_command(f"http://127.0.0.1:{server.server_port}{path}").target.mcp
    assert cfg is not None
    cfg.headers = {"Authorization": "Bearer not-a-real-one"}
    try:
        with pytest.raises(StartFailure) as e:
            asyncio.run(MCPConnection(cfg, timeout=3).connect())
        return e.value
    finally:
        server.shutdown()


@pytest.mark.parametrize(("kind", "path", "cause", "fix"), [
    (OldTransport, "/405", "speaks HTTP+SSE, the transport of MCP 2024-11-05", "Streamable HTTP"),
    (OldTransport, "/404", "speaks HTTP+SSE", "Streamable HTTP"),
    (NewStream, "/405", "no MCP server at this address (HTTP 405)", "check the path"),
    (OldTransport, "/401", "log in (HTTP 401)", "--header"),
    (Refuses, "/429", "too many requests", "wait a minute"),
    (Refuses, "/502", "A proxy answered", "server is running"),
    (Refuses, "/500", "answered with an error (HTTP 500)", "own log"),
])
def test_an_address_that_cannot_be_tested_gets_one_cause_and_one_fix(kind: type[Raw], path: str, cause: str, fix: str) -> None:
    failure = why_not(kind, path)
    assert cause in failure.cause and fix in failure.fix


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_a_token_never_follows_a_redirect_to_another_host(status: int) -> None:
    asked: list[str] = []
    other = http.server.ThreadingHTTPServer(("127.0.0.1", 0), type("Other", (Refuses,), {"asked": asked, "do_GET": lambda self: (
        asked.append(self.headers.get("Authorization", "")), self.out(405))[1]}))
    threading.Thread(target=other.serve_forever, daemon=True).start()
    try:
        failure = why_not(Refuses, f"/{status}", to=f"http://127.0.0.1:{other.server_port}/404?key=SECRET-in-the-address")
    finally:
        other.shutdown()
    assert asked == [], "the other host got nothing, not even a request without the token"
    assert f"(HTTP {status})" in failure.cause and f"http://127.0.0.1:{other.server_port}/404 " in failure.cause and "SECRET" not in f"{failure.cause}{failure.fix}"


@pytest.mark.parametrize(("url", "local"), [("http://localhost:8000/mcp", True), ("http://127.0.0.1:1", True), ("http://[::1]:8000/mcp", True),
                                            ("https://mcp.example.com/mcp", False), ("http://localhost.example.com/mcp", False)])
def test_which_server_is_on_this_computer(url: str, local: bool) -> None:
    assert is_local(url) == local
