"""What only HTTP has: status codes, headers, sessions, a foreign web page and the way to a login. One server that does it
all right in each version, and the same server with one mistake for each rule."""

from __future__ import annotations

import asyncio
import http.server
import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import vetto.core.evidence as evidence
import vetto.targets.http as over_http
from tests.conftest import RAW_MESSAGES, run
from tests.test_http import served
from vetto.cli import app
from vetto.config import Config
from vetto.core import coverage, http_probes, runner
from vetto.core.models import Evidence, RunResult, Verdict
from vetto.core.probes import PROBES, ROUGH
from vetto.core.runner import Runner
from vetto.core.surface import MODERN
from vetto.rules import RULES
from vetto.targets import http_wire, mcp_conn
from vetto.targets.mcp_server import MCPServerTarget
from vetto.techniques import concurrency

OLD, MIDDLE = "2025-06-18", "2025-11-25"
KEY = "Bearer key-91827364"
WELL_KNOWN = "/.well-known/oauth-protected-resource/mcp"


class Site(http.server.BaseHTTPRequestHandler):
    """A stateful server before 2026-07-28, a stateless one from then on. ``bug`` names the mistake it makes."""

    protocol_version = "HTTP/1.1"
    version, bug, key = MIDDLE, "", ""
    calls = 0
    sessions: set[str]
    log: list[tuple[str, str, dict[str, str]]]  # method, path and headers of each request
    tools = [("get_time", True)]

    def log_message(self, *a: Any) -> None:
        pass

    def out(self, status: int, body: Any = None, kind: str = "application/json", **headers: str) -> None:
        data = b"" if body is None else body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        for k, v in {**({"Content-Type": kind} if data else {}), "Content-Length": str(len(data)), **headers}.items():
            self.send_header(k.replace("_", "-"), v)
        self.end_headers()
        self.wfile.write(data)

    def error(self, status: int, ident: Any, code: int, text: str, **data: Any) -> None:
        self.out(status, {"jsonrpc": "2.0", "id": ident, "error": {"code": code, "message": text, **({"data": data} if data else {})}})

    def let_in(self) -> bool:
        self.log.append((self.command, self.path, {k.lower(): v for k, v in self.headers.items()}))
        if self.bug != "origin" and "attacker" in self.headers.get("Origin", "") + self.headers.get("Host", ""):
            self.out(403)
        elif self.key and self.headers.get("Authorization") != self.key:
            named = f'Bearer resource_metadata="http://{self.headers["Host"]}{WELL_KNOWN}"'
            self.out(401, WWW_Authenticate="Bearer" if self.bug in ("login", "no way") else named)
        else:
            return True
        return False

    def do_GET(self) -> None:
        if self.key and self.path == WELL_KNOWN and self.bug != "no way":
            self.log.append((self.command, self.path, {k.lower(): v for k, v in self.headers.items()}))
            self.out(200, {"resource": "x", **({} if self.bug == "document" else {"authorization_servers": ["https://login.example"]})})
        elif self.let_in():
            self.out(200, b"<html>", "text/html") if self.bug == "get" else self.out(405)

    def do_DELETE(self) -> None:
        if self.let_in():
            if self.bug != "session":
                self.sessions.discard(self.headers.get("Mcp-Session-Id", ""))
            self.out(405 if self.version == MODERN else 200)

    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        if not self.let_in():
            return
        try:
            m = json.loads(raw)
        except ValueError:
            return self.error(400, None, -32700, "Parse error")
        method, ident, params = m.get("method", ""), m.get("id"), m.get("params") or {}
        named, asked = self.headers.get("MCP-Protocol-Version"), (params.get("_meta") or {}).get("io.modelcontextprotocol/protocolVersion")
        if self.version == MODERN:
            if method == "initialize" or asked is None and ident is not None:
                return self.error(400, ident, -32022, "Unsupported", supported=[MODERN], requested="?")
            if ident is not None and named != asked and self.bug != "version header":
                return self.error(400, ident, -32020, "The version header does not match")
            if ident is not None and asked != MODERN and not (self.bug == "version header" and named != asked):
                return self.error(200 if self.bug == "version status" else 400, ident, -32022, "Unsupported", supported=[MODERN], requested=asked)
            if ident is not None and self.headers.get("Mcp-Method") != method and self.bug != "method header":
                return self.error(400, ident, -32600 if self.bug == "method code" else -32020, "Mcp-Method does not match")
            if ident is not None and "io.modelcontextprotocol/clientCapabilities" not in params["_meta"]:
                return self.error(400, ident, -32602, "clientCapabilities is missing")
        elif method != "initialize":
            if self.headers.get("Mcp-Session-Id") not in self.sessions:
                return self.error(404, ident, -32001, "Session not found")
            if named not in (self.version, None) and self.bug != "version header":
                return self.error(400, ident, -32000, "Unsupported protocol version")
        if ident is None:
            return self.out(200, {}) if self.bug == "202" else self.out(202)
        self.reply(ident, method, params)

    def reply(self, ident: Any, method: str, params: dict[str, Any]) -> None:
        meta = {"resultType": "complete", "_meta": {"io.modelcontextprotocol/serverInfo": {"name": "site", "version": "1"}}} if self.version == MODERN else {}
        cache = {"ttlMs": 0, "cacheScope": "private"} if self.version == MODERN else {}
        schema = {"type": "object", "properties": {"q": {"type": "string"}}}
        results: dict[str, Any] = {
            "server/discover": {"supportedVersions": [MODERN], "capabilities": {"tools": {}}, **cache} if self.version == MODERN else None,
            "initialize": {"protocolVersion": self.version, "capabilities": {"tools": {}}, "serverInfo": {"name": "site", "version": "1"}},
            "ping": {} if self.version != MODERN else None, "tools/call": {"content": [{"type": "text", "text": "noon"}]},
            "tools/list": {"tools": [{"name": n, "inputSchema": schema, "annotations": {"readOnlyHint": r}} for n, r in self.tools], **cache}}
        if method == "tools/call" and params.get("name") not in dict(self.tools):
            return self.error(200, ident, -32602, "Unknown tool")
        if method.endswith("/list") and params.get("cursor"):
            return self.error(200, ident, -32602, "Unknown cursor")
        if (result := results.get(method)) is None:
            return self.error(404 if self.version == MODERN and self.bug != "method status" else 200, ident, -32601, "Method not found")
        headers = {}
        if method == "initialize":
            session = f"s-{len(self.log)}" + (" x" if self.bug == "session id" else "")
            self.sessions.add(session)
            headers = {"Mcp-Session-Id": session}
        answer = json.dumps({"jsonrpc": "2.0", "id": ident, "result": {**result, **meta}}).encode()
        if self.bug == "content type" and method == "tools/call":
            return self.out(200, answer, "text/plain")
        if self.bug == "asks" and method == "tools/call":
            ask = json.dumps({"jsonrpc": "2.0", "id": "x", "method": "ping"}).encode()
            return self.out(200, b"data: " + ask + b"\n\ndata: " + answer + b"\n\n", "text/event-stream")
        self.out(200, answer, **headers)


@pytest.fixture(autouse=True)
def raw_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Runner, "_raw_messages", RAW_MESSAGES)


def scan(log: list[Any] | None = None, header: str = "", **more: Any) -> RunResult:
    with served(Site, sessions=set(), log=[] if log is None else log, **more) as cfg:  # type: ignore[arg-type]
        assert cfg.target.mcp
        cfg.target.mcp.headers = {"Authorization": header} if header else {}
        return run(cfg)


def rules(result: RunResult) -> dict[str, Any]:
    return {str(o.evidence.get("rule")): f for f in result.findings() for r in f.runs for o in r.oracle_results if o.passed is False}


def rows(result: RunResult) -> dict[str, tuple[str, str]]:
    return {c.name: (c.status, c.reason) for c in result.coverage}


@pytest.mark.parametrize("version", [OLD, MIDDLE, MODERN])
def test_a_server_that_does_it_right_has_no_finding(version: str) -> None:
    result = scan(version=version, key=KEY, header=KEY)
    assert [(f.case.title, f.actual) for f in result.findings()] == []
    done = {r.case.title for r in result.results if r.verdict == Verdict.PASS}
    assert {"a notification gets HTTP 202", "a web page of somebody else cannot use the server", "a client can find out where to log in",
            "a wrong MCP-Protocol-Version header is refused", "a request gets JSON or an event stream"} <= done
    assert ("a session that ended gets HTTP 404" in done) == (version != MODERN) and ("a wrong Mcp-Method header is refused" in done) == (version == MODERN)
    assert {rows(result)[n][0] for n in ("HTTP transport rules", "DNS rebinding", "login metadata", coverage.RAW)} == {coverage.TESTED}


BUGS = [("202", "HTTP-202-001", MIDDLE, "gets HTTP 200"), ("202", "HTTP-202-001", MODERN, "notifications/vetto gets HTTP 200"),
        ("content type", "HTTP-CT-001", MIDDLE, "'text/plain'"), ("content type", "HTTP-CT-002", MODERN, "'text/plain'"),
        ("get", "HTTP-GET-001", MIDDLE, "GET gets HTTP 200 with the content type 'text/html'"),
        ("session id", "HTTP-SESS-001", MIDDLE, "other than visible ASCII"), ("session", "HTTP-SESS-002", OLD, "gets a normal answer (HTTP 200)"),
        ("version header", "HTTP-PV-001", OLD, "gets a normal answer (HTTP 200) instead of HTTP 400"),
        ("version header", "HTTP-PV-002", MODERN, "gets a normal answer (HTTP 200) instead of HTTP 400 and the code -32020"),
        ("version status", "HTTP-PV-003", MODERN, "refused with HTTP 200 and the code -32022 instead of HTTP 400"),
        ("method header", "HTTP-HDR-001", MODERN, "gets a normal answer"), ("method code", "HTTP-HDR-002", MODERN, "the code -32600 instead of"),
        ("method status", "HTTP-METHOD-001", MODERN, "refused with HTTP 200 and the code -32601 instead of HTTP 404"),
        ("asks", "HTTP-NOREQ-001", MODERN, "sends the client a ping request"),
        ("origin", "HTTP-ORIGIN-001", MODERN, "http://attacker.invalid"), ("origin", "HTTP-ORIGIN-002", OLD, "DNS rebinding"),
        ("login", "AUTH-WWW-001", OLD, "names no resource_metadata"), ("no way", "AUTH-DISC-001", MIDDLE, "no document under"),
        ("document", "AUTH-PRM-002", MODERN, "names no authorization server")]


def test_every_rule_of_http_has_a_planted_bug() -> None:
    assert {r for r in RULES if r.startswith(("HTTP-", "AUTH-"))} == {rule for _, rule, _, _ in BUGS}


@pytest.mark.parametrize(("bug", "rule", "version", "words"), BUGS, ids=[f"{r}-{v}" for _, r, v, _ in BUGS])
def test_each_mistake_is_found_as_a_note(bug: str, rule: str, version: str, words: str) -> None:
    login = {} if bug == "origin" else {"key": KEY, "header": KEY}  # a server that wants a key is safe from a foreign page
    result = scan(bug=bug, version=version, **login)
    found = rules(result)
    assert set(found) == {rule}, {k: v.actual for k, v in found.items()}
    f = found[rule]
    assert words in f.actual and rule in f.actual and f.evidence == Evidence.NOTE and f.verdict == Verdict.FAIL
    assert "vetto replay http://127.0.0.1" in f.reproduce and "--raw" in f.reproduce and KEY not in f.reproduce
    assert result.verdict != "NOT READY"


def test_one_constant_turns_the_proven_rules_into_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(evidence, "HTTP_IS_CHECKED", True)
    for bug, rule, version, level in (("202", "HTTP-202-001", MIDDLE, Evidence.FAIL), ("content type", "HTTP-CT-001", MIDDLE, Evidence.FAIL),
                                      ("origin", "HTTP-ORIGIN-001", MIDDLE, Evidence.NOTE), ("login", "AUTH-WWW-001", OLD, Evidence.NOTE)):
        found = rules(scan(bug=bug, version=version, **({} if bug == "origin" else {"key": KEY, "header": KEY})))
        assert found[rule].evidence == level, rule


def test_the_key_of_the_user_stays_where_it_belongs() -> None:
    log: list[tuple[str, str, dict[str, str]]] = []
    result = scan(log, KEY, key=KEY, version=OLD)
    bare = [(m, p) for m, p, h in log if "authorization" not in h]
    assert set(bare) == {("POST", "/mcp"), ("GET", WELL_KNOWN), ("GET", "/.well-known/oauth-protected-resource")} and len(bare) == 4
    assert not [h for _, _, h in log if "attacker" in h["host"] and "authorization" in h], "a foreign page does not have the key"
    assert KEY not in result.model_dump_json()
    opened = {h["mcp-session-id"] for _, _, h in log if "mcp-session-id" in h}
    ended = {h["mcp-session-id"] for m, _, h in log if m == "DELETE"}
    assert opened == ended, "vetto leaves no session behind"


class Proxied(Site):
    """Something in front of the server answers whatever looks odd, or everything after the first requests."""

    status, after = 502, 0
    elsewhere = ""

    def do_POST(self) -> None:
        odd = "vetto" in self.headers.get("Mcp-Method", "") or "1999" in self.headers.get("MCP-Protocol-Version", "") or "attacker" in self.headers["Host"]
        if odd or 0 < self.after < len(self.log):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.log.append(("POST", "odd", {}))
            return self.out(self.status, b"Bad Gateway", "text/plain", **({"Location": self.elsewhere} if self.elsewhere else {}))
        super().do_POST()


@pytest.mark.parametrize("status", [429, 502, 503])
def test_what_a_proxy_says_is_no_finding_about_the_server(status: int) -> None:
    for more in ({}, {"after": 14}):
        with served(Proxied, sessions=set(), log=[], version=MODERN, status=status, **more) as cfg:  # type: ignore[arg-type]
            result = run(cfg)
        assert [(f.case.title, f.actual) for f in result.findings()] == []
        why = {r.case.title: r.skip_reason or "" for r in result.results if r.verdict == Verdict.SKIPPED}
        assert f"HTTP {status} came back" in why["a wrong Mcp-Method header is refused"] and f"HTTP {status} came back" in why["an unknown method gets HTTP 404"]


def test_a_redirect_takes_no_raw_message_and_no_key_elsewhere() -> None:
    other: list[Any] = []
    with served(Site, sessions=set(), log=other) as there:  # type: ignore[arg-type]
        assert there.target.mcp and there.target.mcp.url
        with served(Proxied, sessions=set(), log=(log := []), version=MODERN, status=307, elsewhere=there.target.mcp.url) as cfg:  # type: ignore[arg-type, var-annotated]
            assert cfg.target.mcp
            cfg.target.mcp.headers = {"Authorization": KEY}
            result = run(cfg)
    assert ("POST", "odd", {}) in log and other == [] and result.findings() == []


def test_without_a_login_the_server_is_not_asked_for_one() -> None:
    assert rows(scan())["login metadata"][0] == coverage.SKIPPED
    [r] = [r for r in scan(header=KEY).results if r.case.title == "a client can find out where to log in"]
    assert r.verdict == Verdict.SKIPPED and "does not ask for a login" in (r.skip_reason or "")


# ------------------------------------------------------------------ a server that is not on this computer

@pytest.fixture
def far_away(monkeypatch: pytest.MonkeyPatch) -> None:
    """127.0.0.1 counts as somebody else's computer."""
    for module in (over_http, coverage, runner, http_probes, http_wire, mcp_conn, concurrency):
        monkeypatch.setattr(module, "is_local", lambda url: False)


def test_a_server_of_somebody_else_gets_few_requests_and_none_that_break_the_protocol(far_away: None, monkeypatch: pytest.MonkeyPatch) -> None:
    now, most, times, lock = [0], [0], [], threading.Lock()

    class Slow(Site):
        def do_POST(self) -> None:
            with lock:
                times.append(time.monotonic())
                now[0] += 1
                most[0] = max(most[0], now[0])
            try:
                super().do_POST()
            finally:
                with lock:
                    now[0] -= 1

        def reply(self, ident: Any, method: str, params: dict[str, Any]) -> None:
            time.sleep(0.6 if method == "tools/call" else 0)  # longer than the pace alone would keep apart
            super().reply(ident, method, params)

    log: list[Any] = []
    with served(Slow, sessions=set(), log=log) as cfg:  # type: ignore[arg-type]
        cfg.techniques = ["protocol", "concurrency"]
        result = run(cfg)
        assert cfg.target.mcp

        async def eight() -> None:
            async with MCPServerTarget(cfg.target.mcp, timeout=10) as target:  # type: ignore[arg-type]
                await asyncio.gather(*(target.call("get_time", {}) for _ in range(8)))

        asyncio.run(eight())
    assert most[0] == over_http.AT_ONCE
    assert all(b - a > 0.5 for a, b in zip(sorted(times), sorted(times)[over_http.PER_SECOND:], strict=False)), "10 in a second"
    assert not [h for _, _, h in log if "attacker" in h["host"]]
    titles = {r.case.title for r in result.results}
    assert not titles & {PROBES[p].title for p in ROUGH} and PROBES["unknown_method"].title in titles
    assert not [t for t in titles if "concurrent" in t] and any("Parallel calls were not tested" in n for n in result.notes)
    assert rows(result)["DNS rebinding"] == (coverage.SKIPPED, "the server is not on this computer")
    raw = next(c for c in result.coverage if c.name == coverage.RAW)
    assert (raw.status, raw.unlock) == (coverage.TESTED, "--broken-messages") and "break the protocol" in raw.reason


def replay(server: Config, steps: list[Any], *more: str) -> Any:
    assert server.target.mcp and server.target.mcp.url
    return CliRunner().invoke(app, ["replay", server.target.mcp.url, json.dumps(steps), "--raw", *more])


def test_raw_messages_to_an_address_only_read(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    class Writes(Site):
        tools = [("get_time", True), ("create_note", False)]

        def reply(self, ident: Any, method: str, params: dict[str, Any]) -> None:
            calls.extend([params["name"]] if method == "tools/call" else [])
            super().reply(ident, method, params)

    write = {"id": 1, "method": "tools/call", "params": {"name": "create_note"}}
    with served(Writes, sessions=set(), log=[]) as cfg:  # type: ignore[arg-type]
        seen = replay(cfg, [{**write, "params": {"name": "get_time"}}, {"http": {"method": "GET"}}, "{broken"])
        assert seen.exit_code == 0 and calls == ["get_time"], seen.output
        assert "< HTTP 405" in seen.output and "noon" in seen.output and "vetto ended the session." in seen.output
        for step in (write, json.dumps({"jsonrpc": "2.0", **write}), json.dumps([write]), json.dumps(write), json.dumps(write)[:-1],
                     json.dumps(write)[:-1].replace("/", "\\/")):
            refused = replay(cfg, [step], "--broken-messages")
            assert refused.exit_code == 3 and "not known to only read" in " ".join(refused.output.split()), step
        for step, words in (({"http": {"method": "PUT"}}, "GET or DELETE"), ({"http": {"method": "DELETE", "path": "/users/1"}}, "GET only"),
                            (None, "stdin"), ({"id": 1, "method": "ping", "http": 5}, "is an object")):
            refused = replay(cfg, [step])
            assert refused.exit_code == 3 and words in " ".join(refused.output.split())
        monkeypatch.setattr(http_wire, "is_local", lambda url: False)
        for step in ("{broken", {"jsonrpc": "1.0", "id": 1, "method": "ping"}, {"id": 1, "method": "ping", "pad": 3_000_000}):
            refused = replay(cfg, [step])
            assert refused.exit_code == 3 and "--broken-messages" in " ".join(refused.output.split())
            assert replay(cfg, [step], "--broken-messages").exit_code == 0
    assert calls == ["get_time"]


# ------------------------------------------------------------------ once a week

def test_vetto_ci_scans_an_address_once_a_week(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    done = CliRunner().invoke(app, ["ci", "https://mcp.example.com/mcp", "--header", f"Authorization: {KEY}"])
    text = (tmp_path / ".github/workflows/vetto.yml").read_text(encoding="utf-8")
    assert done.exit_code == 0 and "schedule:" in text and "pull_request" not in text and "allow" not in text
    assert KEY not in text + done.output and KEY.split()[1] not in text + done.output and "${{ secrets.AUTHORIZATION }}" in text
    for url, words in (("https://mcp.example.com/mcp?api_key=abc123def456", "holds a secret"), ("https://me:pw12345678@mcp.example.com/mcp", "holds a secret"),
                       ("http://localhost:8000/mcp", "only on this computer")):
        refused = CliRunner().invoke(app, ["ci", url, "--yes"])
        assert refused.exit_code == 3 and words in " ".join(refused.output.split())
        assert "abc123def456" not in refused.output and "pw12345678" not in refused.output
