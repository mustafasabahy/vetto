"""What only HTTP has: status codes, headers, sessions, a foreign web page and the way to a login. One server that does it
all right in each version, and the same server with one mistake for each rule."""

from __future__ import annotations

import http.server
import json
from typing import Any

import pytest

import vetto.core.evidence as evidence
from tests.conftest import RAW_MESSAGES, run
from tests.test_http import served
from vetto.core import coverage
from vetto.core.models import Evidence, RunResult, Verdict
from vetto.core.runner import Runner
from vetto.core.surface import MODERN
from vetto.rules import RULES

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


def test_without_a_login_the_server_is_not_asked_for_one() -> None:
    assert rows(scan())["login metadata"][0] == coverage.SKIPPED
    [r] = [r for r in scan(header=KEY).results if r.case.title == "a client can find out where to log in"]
    assert r.verdict == Verdict.SKIPPED and "does not ask for a login" in (r.skip_reason or "")
