"""Logging in with OAuth. The server, its login page and the person in the browser are small stand-ins on this computer."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import http.server
import json
import shlex
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from tests.easy import Computer
from tests.test_http import Raw
from vetto.config import MCPTargetConfig
from vetto.login import LoginFailed, has_page, log_in

TOKEN = "tok-7Hq2mZ91xW4Lb8Rk"


class Company(Raw):
    """An MCP server that wants a login, and the login server beside it."""

    signs_up = True  # new programs may register
    page = ""  # another address for the login page
    says: dict[str, str] = {}  # what the login page sends back in place of a code
    seen: dict[str, Any]

    @property
    def me(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"  # type: ignore[index]

    def give(self, data: Any, status: int = 200) -> None:
        self.out(status, json.dumps(data).encode())

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        if url.path.startswith("/.well-known/oauth-protected-resource"):
            return self.give({"resource": self.me + "/mcp", "authorization_servers": [self.me]})
        if url.path == "/.well-known/oauth-authorization-server":
            return self.give({"issuer": self.me, "authorization_endpoint": self.page or self.me + "/authorize", "token_endpoint": self.me + "/token",
                              "registration_endpoint": self.me + "/register", "response_types_supported": ["code"], "code_challenge_methods_supported": ["S256"]})
        if url.path == "/authorize":
            self.seen["asked"] = q = {k: v[0] for k, v in parse_qs(url.query).items()}
            return self.out(302, Location=q["redirect_uri"] + "?" + urlencode({"state": q["state"], **(self.says or {"code": "c0de"})}))
        self.out(405 if url.path == "/mcp" else 404)

    def do_POST(self) -> None:
        if self.path == "/mcp":
            if self.headers.get("Authorization") == f"Bearer {TOKEN}":
                return super().do_POST()
            self.rfile.read(int(self.headers["Content-Length"]))
            return self.out(401, WWW_Authenticate=f'Bearer resource_metadata="{self.me}/.well-known/oauth-protected-resource"')
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        if self.path == "/register":
            self.seen["program"] = json.loads(body)
            return self.give({**json.loads(body), "client_id": "vetto-1"}, 201) if self.signs_up else self.give({"error": "access_denied"}, 403)
        self.seen["token"] = {k: v[0] for k, v in parse_qs(body).items()}
        self.give({"access_token": TOKEN, "token_type": "Bearer", "expires_in": 3600, "refresh_token": "refresh-91xW4Lb8Rk"})


@contextlib.contextmanager
def company(**more: Any) -> Iterator[tuple[str, Any]]:
    kind = type("Fresh", (Company,), {"calls": 0, "seen": {}, **more})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), kind)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/mcp", kind
    finally:
        server.shutdown()
        server.server_close()


def person(url: str) -> None:
    """Opens the login page in another program, and follows where it sends them."""
    threading.Thread(target=lambda: urllib.request.urlopen(url, timeout=10).read(), daemon=True).start()


def token(url: str, show: Any = person, wait: float = 10) -> str:
    return asyncio.run(log_in(MCPTargetConfig(transport="http", url=url), show, wait))


def test_a_login_gives_a_token_and_proves_that_the_code_was_meant_for_vetto() -> None:
    with company() as (url, kind):
        assert token(url) == TOKEN
        asked, got = kind.seen["asked"], kind.seen["token"]
        assert asked["code_challenge_method"] == "S256" and asked["resource"] == url and got["code"] == "c0de"
        assert base64.urlsafe_b64encode(hashlib.sha256(got["code_verifier"].encode()).digest()).decode().rstrip("=") == asked["code_challenge"]
        assert kind.seen["program"]["client_name"] == "vetto" and urlsplit(asked["redirect_uri"]).hostname == "127.0.0.1"
        assert kind.calls == 0


def test_only_the_answer_to_our_own_question_counts() -> None:
    def crowd(url: str) -> None:
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        for wrong in (f"?code=evil&state={'x' * 43}", "?code=evil", "?state=", "", f"/more?code=evil&state={q['state']}"):
            with pytest.raises(urllib.error.HTTPError, match="404"):
                urllib.request.urlopen(q["redirect_uri"] + wrong, timeout=5)
        person(url)

    with company() as (url, kind):
        assert token(url, lambda page: threading.Thread(target=crowd, args=(page,), daemon=True).start()) == TOKEN
        assert kind.seen["token"]["code"] == "c0de"


@pytest.mark.parametrize(("more", "why"), [
    ({"says": {"error": "access_denied", "error_description": "You said no"}}, "the login page said: You said no"),
    ({"signs_up": False}, "does not let new programs sign up"),
    ({"page": "http://login.example/authorize"}, "a login page that vetto does not open: http://login.example/authorize"),
], ids=lambda x: "" if isinstance(x, dict) else x[:20])
def test_why_a_login_did_not_work(more: dict[str, Any], why: str) -> None:
    opened: list[str] = []
    with company(**more) as (url, kind), pytest.raises(LoginFailed, match=why):
        token(url, lambda page: (opened.append(page), person(page))[1])
    assert "token" not in kind.seen and (not opened or "says" in more)


def test_nobody_logs_in() -> None:
    with company() as (url, _), pytest.raises(LoginFailed, match=r"nobody logged in within 0\.3 seconds"):
        token(url, lambda page: None, 0.3)


@pytest.mark.parametrize(("more", "there"), [
    ({}, True), ({"do_GET": lambda self: self.out(404)}, False), ({"do_GET": lambda self: self.out(200, b"<html>Welcome</html>", "text/html")}, False),
    ({"do_GET": lambda self: self.give(["x"])}, False), ({"do_GET": lambda self: self.out(500)}, False)])
def test_the_login_page_is_offered_only_when_there_is_one(more: dict[str, Any], there: bool) -> None:
    with company(**more) as (url, _):
        assert asyncio.run(has_page(MCPTargetConfig(transport="http", url=url, headers={"X-Key": "mine"}))) is there


def test_a_server_without_a_login_page_says_so() -> None:
    with company(do_GET=lambda self: self.out(404), signs_up=False) as (url, _), pytest.raises(LoginFailed):
        token(url)


BROWSER = "import sys, urllib.request; print(urllib.request.urlopen(sys.argv[1], timeout=10).read().decode())"
ASK = ("Log in on its login page", "y")


@pytest.fixture
def pc(tmp_path: Path) -> Computer:
    pc = Computer(tmp_path)
    pc.write("browser.py", BROWSER, home=True)
    pc.env["BROWSER"] = f"{shlex.quote(sys.executable)} {pc.home / 'browser.py'} %s"
    return pc


def test_a_scan_logs_in_and_keeps_the_token_to_itself(pc: Computer) -> None:
    with company() as (url, _):
        done = pc.on_terminal("scan", url, "--techniques", "equivalence", "--quick", "--formats", "terminal,json,markdown", answers=[ASK])
    assert done.code == 0 and "Logged in" in done.out and "found no problems" in done.out, done.out
    for secret in (TOKEN, "refresh-91xW4Lb8Rk", "c0de"):
        assert secret not in done.out and secret not in pc.files()


def test_a_command_to_repeat_something_asks_for_no_token_that_nobody_has() -> None:
    mcp = MCPTargetConfig(transport="http", url="https://a.example/mcp", headers={"X-Team": "blue", "Authorization": f"Bearer {TOKEN}"})
    assert mcp.cli() == "https://a.example/mcp --header 'X-Team: ...' --header 'Authorization: ...'"
    mcp._logged_in = True
    assert mcp.cli() == "https://a.example/mcp --header 'X-Team: ...'"


def test_a_call_goes_out_once_after_the_login(pc: Computer) -> None:
    with company() as (url, kind):
        done = pc.on_terminal("call", url, "get_time", answers=[ASK])
        assert done.code == 0 and "noon" in done.out, done.out
        assert kind.calls == 2, "the call, and once more for the expect: block, as for every tool that only reads"


def test_a_login_that_fails_leaves_the_way_with_a_token(pc: Computer) -> None:
    with company(signs_up=False) as (url, _):
        done = pc.on_terminal("call", url, "get_time", answers=[ASK, ("Your token (hidden", TOKEN)])
    assert done.code == 0 and "does not let new programs sign up" in done.out and "noon" in done.out and TOKEN not in done.out, done.out


def test_nobody_is_asked_without_a_terminal(pc: Computer) -> None:
    with company() as (url, kind):
        done = pc.vetto("scan", url)
    assert done.code == 4 and "wants you to log in (HTTP 401)" in done.out and "Log in on" not in done.out and not kind.seen
