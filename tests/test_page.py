"""``vetto try``: the page can call every tool of a real server, so most tests here are about who can use it."""

from __future__ import annotations

import http.client
import json
import re
import signal
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import ROOT, server_cmd

PAGE = ROOT / "src" / "vetto" / "page.html"
SECRET = "Zx81-Quite-Secret-Value"


@dataclass
class Page:
    process: subprocess.Popen[str]
    port: int
    key: str

    def send(self, path: str, body: Any = None, method: str = "POST", **headers: str) -> tuple[int, Any, http.client.HTTPMessage]:
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        data = body if isinstance(body, str) else json.dumps({} if body is None else body)
        c.request(method, path, data if method == "POST" else None, {"X-Vetto-Key": self.key, **{k.replace("_", "-"): v for k, v in headers.items()}})
        r = c.getresponse()
        text = r.read().decode()
        c.close()
        return r.status, json.loads(text) if r.headers["Content-Type"].startswith("application/json") else text, r.headers

    def call(self, tool: str, arguments: dict[str, Any], **more: Any) -> tuple[int, Any]:
        return self.send("/call", {"tool": tool, "arguments": arguments, **more})[:2]


def start(*args: str) -> Page:
    p = subprocess.Popen([sys.executable, "-m", "vetto", "try", *args, "--no-browser"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    assert p.stdout
    line = p.stdout.readline()
    m = re.fullmatch(r"http://127\.0\.0\.1:(\d+)/#([\w-]{32})\n", line)
    if not m:
        p.kill()
        raise AssertionError(line + p.communicate()[1])
    return Page(p, int(m[1]), m[2])


def stop(page: Page) -> int:
    page.process.send_signal(signal.SIGINT)
    page.process.communicate(timeout=30)
    return page.process.returncode


@pytest.fixture(scope="module")
def hotel() -> Iterator[Page]:
    page = start("vetto:demo")
    yield page
    stop(page)


@pytest.fixture(scope="module")
def notes() -> Iterator[Page]:
    page = start(server_cmd("clean_server"), "--env", f"API_TOKEN={SECRET}")
    yield page
    stop(page)


def test_the_page_has_everything_in_it_and_nothing_from_elsewhere(hotel: Page) -> None:
    status, html, headers = hotel.send("/", method="GET")
    assert status == 200 and hotel.key not in html
    nonce = re.search(r"script-src 'nonce-([\w-]+)'", headers["Content-Security-Policy"])
    assert nonce and html.count(f'nonce="{nonce[1]}"') == 2 and "NONCE" not in html
    assert "default-src 'none'" in headers["Content-Security-Policy"] and "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert headers["Cache-Control"] == "no-store" and headers["Referrer-Policy"] == "no-referrer"
    assert not re.search(r"https?://|innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(|Function\(|\bon\w+=\"", PAGE.read_text("utf-8"))
    assert hotel.send("/", method="GET")[1] != html, "each load gets a nonce of its own"


@pytest.mark.parametrize("headers", [{"X_Vetto_Key": ""}, {"X_Vetto_Key": "x" * 32}, {"X_Vetto_Key": "é"}, {"Host": "evil.example"}, {"Host": "127.0.0.1"},
                                     {"Host": "evil.example:{port}"}], ids=str)
def test_another_program_or_web_site_can_call_nothing(hotel: Page, headers: dict[str, str]) -> None:
    given = {k: v.replace("{port}", str(hotel.port)).encode("utf-8").decode("latin-1") for k, v in headers.items()}
    for path in ("/tools", "/call", "/keep"):
        status, answer, _ = hotel.send(path, {"tool": "opening_hours", "arguments": {}}, **given)
        assert status == 403 and list(answer) == ["refused"]
    if "Host" in given:
        assert hotel.send("/", method="GET", **given)[0] == 404


def test_only_the_page_itself_can_be_read_without_the_key(hotel: Page) -> None:
    for path in ("/tools", "/call", "/page.html", "/..", "//evil.example", "/?x"):
        assert hotel.send(path, method="GET")[0] == 404


@pytest.mark.parametrize("body", ["", "{", "[]", "null", '{"tool": "opening_hours"}', '{"tool": "nope", "arguments": {}}', '{"tool": "opening_hours", "arguments": []}', "[" * 50_000])
def test_a_request_that_makes_no_sense_is_refused(hotel: Page, body: str) -> None:
    assert hotel.send("/call", body)[0] == 400
    assert hotel.call("opening_hours", {})[0] == 200


def test_a_huge_request_is_not_read(hotel: Page) -> None:
    c = http.client.HTTPConnection("127.0.0.1", hotel.port, timeout=10)
    c.putrequest("POST", "/call")
    for name, value in (("X-Vetto-Key", hotel.key), ("Content-Length", "99999999999")):
        c.putheader(name, value)
    c.endheaders()
    assert c.getresponse().status == 400
    c.close()


def test_a_tool_that_may_write_needs_a_yes_from_this_side_too(notes: Page) -> None:
    kinds = {t["name"]: (t["reads"], t["deletes"]) for t in notes.send("/tools")[1]["tools"]}
    assert kinds["get_note"] == (True, False) and kinds["create_note"] == (False, False) and kinds["delete_note"] == (False, True)
    for yes in ({}, {"yes": False}, {"yes": 1}, {"yes": "true"}):
        status, answer = notes.call("create_note", {"title": "a"}, **yes)
        assert status == 409 and "needs a yes" in answer["refused"]
    made = notes.call("create_note", {"title": "a"}, yes=True)[1]
    assert not made["is_error"] and "1" in json.dumps(made["structured"] or made["result_text"]), "the four calls without a yes made no note"


def test_a_crash_is_said_and_the_server_is_started_again(hotel: Page) -> None:
    status, dead = hotel.call("check_room", {"nights": 0})
    assert status == 200 and dead["alive"] is False and dead["keep"] is False
    assert dead["command"] == """vetto call vetto:demo check_room '{"nights": 0}'"""
    assert hotel.send("/keep")[0] == 409
    status, good = hotel.call("opening_hours", {})
    assert status == 200 and good["alive"] and good["keep"]
    assert hotel.send("/keep")[1]["block"].startswith("expect:\n- tool: opening_hours\n")
    broken = hotel.call("list_rooms", {"guests": 4})[1]
    assert "is not of type 'number'" in broken["output_schema_error"] and not broken["keep"]


def test_a_secret_never_reaches_the_page(notes: Page) -> None:
    answer = notes.call("get_note", {"note_id": SECRET})[1]
    assert SECRET not in json.dumps(answer) and "***" in json.dumps(answer)
    assert SECRET not in json.dumps(notes.send("/tools")[1])


def test_ctrl_c_ends_the_page_and_the_server() -> None:
    page = start("vetto:demo")
    assert page.call("opening_hours", {})[0] == 200
    assert stop(page) == 0
    with pytest.raises(OSError):
        page.send("/tools")


def test_ctrl_c_is_seen_when_nothing_else_wakes_the_page() -> None:
    """It hung once, on a busy computer: the signal came just before the loop began to wait. One that another thread gets does the same each time."""
    late = ("import signal, sys, threading, time\ndef press():\n    sys.stdin.readline()\n    time.sleep(1)\n    signal.pthread_kill(threading.get_ident(), signal.SIGINT)\n"
            "threading.Thread(target=press, daemon=True).start()\nfrom vetto.cli import app\napp()")
    p = subprocess.Popen([sys.executable, "-c", late, "try", "vetto:demo", "--no-browser"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    assert p.stdout
    url = p.stdout.readline()  # the page is there
    try:
        _, said = p.communicate("now\n", timeout=30)
    finally:
        p.kill()
    assert url.startswith("http://127.0.0.1") and p.returncode == 0 and "Stopped." in said


def test_a_container_that_the_settings_ask_for_is_not_left_out(tmp_path: Path) -> None:
    path = tmp_path / "vetto.yaml"
    path.write_text(json.dumps({"target": {"mcp": {"command": server_cmd("clean_server")}}, "safety": {"sandbox": "auto"}}))
    done = subprocess.run([sys.executable, "-c", "import vetto.box as b; b.offered = lambda m: False; from vetto.cli import app; app()", "try", "-c", str(path), "--no-browser"],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 3 and "outside of one" in done.stderr and "http://127" not in done.stdout
