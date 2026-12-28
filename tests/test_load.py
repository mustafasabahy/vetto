"""Many calls at the same time. The servers are small ones on this computer, each with one habit."""

from __future__ import annotations

import http.server
import json
import re
import shlex
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from tests.easy import Computer
from tests.test_http import Raw
from vetto.load import Pace

SERVER = """import json, sys, threading, time, os
habit, busy, lock, calls = sys.argv[1], [], threading.Lock(), [0]
def say(i, **r):
    with lock:
        print(json.dumps({"jsonrpc": "2.0", "id": i, **r}), flush=True)
def tool(name, **more):
    return {"name": name, "inputSchema": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}, **more}
def call(i, name):
    calls[0] += 1
    n = calls[0]
    busy.append(i)
    time.sleep(0.02)
    crowd, text = len(busy), "sunny"
    busy.remove(i)
    if name == "clock":
        text = str(n)
    if crowd > 1 and habit == "mixes":
        text = "the answer of somebody else"
    if crowd > 1 and habit == "refuses":
        return say(i, result={"content": [{"type": "text", "text": "database is locked"}], "isError": True})
    if habit == "offline" and name == "get_weather":
        return say(i, result={"content": [{"type": "text", "text": json.dumps({"success": False, "error": "no network"})}]})
    if crowd > 1 and habit == "dies":
        os._exit(3)
    say(i, result={"content": [{"type": "text", "text": text}]})
open(sys.argv[2], "a").write("started\\n")
for line in sys.stdin:
    m = json.loads(line)
    if m["method"] == "initialize":
        say(m["id"], result={"protocolVersion": "2025-11-25", "capabilities": {"tools": {}}, "serverInfo": {"name": "s", "version": "1"}})
    elif m["method"] == "tools/list":
        reads = {"annotations": {"readOnlyHint": True}}
        say(m["id"], result={"tools": [tool("get_weather", **reads), tool("clock", **reads), tool("delete_city", annotations={"destructiveHint": True})]})
    elif m["method"] == "tools/call":
        if m["params"]["name"] == "delete_city":
            open(sys.argv[2], "a").write("DELETED\\n")
        threading.Thread(target=call, args=(m["id"], m["params"]["name"])).start()
    elif "id" in m:
        say(m["id"], **({"result": {}} if m["method"] == "ping" else {"error": {"code": -32601, "message": "no"}}))
"""


@pytest.fixture
def pc(tmp_path: Path) -> Computer:
    pc = Computer(tmp_path)
    pc.write("server.py", SERVER, home=True)
    return pc


def loaded(pc: Computer, habit: str, *more: str) -> tuple[int, str, list[str]]:
    log = pc.home / "log"
    done = pc.vetto("load", shlex.join([sys.executable, str(pc.home / "server.py"), habit, str(log)]), "--seconds", "1", "--at-once", "5", *more)
    return done.code, done.out, log.read_text().split()


def test_a_healthy_server_and_only_the_tools_that_read(pc: Computer) -> None:
    code, out, log = loaded(pc, "well")
    assert code == 0 and "Called: get_weather, clock" in out and "Left out: delete_city. it may change something" in out, out
    assert log == ["started"] and " times  " not in out
    one, five = (int(n) for n in re.findall(r"at a time: (\d+) good answers", out))
    assert five > 2 * one, "five users get more answers than one, from a server that waits and does not work"
    code, out, _ = loaded(pc, "well", "--tool", "get_weather", "--max-ms", "1")
    assert code == 1 and "Called: get_weather\n" in out and "Slower than your limit of 1 ms" in out


@pytest.mark.parametrize(("habit", "says"), [("mixes", "get_weather: another answer than the one it gives alone"), ("refuses", "get_weather: database is locked")])
def test_what_goes_wrong_only_in_a_crowd(pc: Computer, habit: str, says: str) -> None:
    code, out, log = loaded(pc, habit)
    assert code == 1 and says in out.partition("5 at a time:")[2] and " times  " not in out.partition("5 at a time:")[0], out
    assert log == ["started"] and "clock: another" not in out, "a clock gives another answer each time, alone too"


def test_a_server_that_dies_is_not_started_again(pc: Computer) -> None:
    code, out, log = loaded(pc, "dies")
    assert code == 1 and "The server died." in out and log == ["started"], out


def test_a_tool_that_fails_alone_is_left_out_also_when_only_the_data_says_so(pc: Computer) -> None:
    _, out, _ = loaded(pc, "offline")
    assert "Called: clock\n" in out and "Left out: get_weather. alone it answers with an error already" in out and "no network" in out, out


@pytest.mark.parametrize(("tool", "says"), [("delete_city", "it may change something"), ("nothing", "this server has no tool nothing")])
def test_a_tool_that_is_not_called(pc: Computer, tool: str, says: str) -> None:
    code, out, log = loaded(pc, "well", "--tool", tool)
    assert code == 3 and says in out and log == ["started"], out


def test_no_load_on_a_server_somewhere_else(pc: Computer) -> None:
    done = pc.vetto("load", "https://mcp.example.com/mcp")
    assert done.code == 3 and "only on a server on this computer" in done.out


def test_over_http_each_user_has_a_session(pc: Computer) -> None:
    class Shop(Raw):
        seen: dict[str, Any] = {"now": 0, "most": 0, "hellos": 0}

        def answer(self, ident: Any, result: Any = None, error: Any = None) -> None:
            self.seen["hellos"] += "serverInfo" in json.dumps(result)
            super().answer(ident, result, error)

        def tool(self, ident: Any) -> None:
            self.seen["now"] += 1
            self.seen["most"] = max(self.seen["most"], self.seen["now"])
            time.sleep(0.02)
            self.seen["now"] -= 1
            super().tool(ident)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Shop)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        done = pc.vetto("load", f"http://127.0.0.1:{server.server_port}/mcp", "--seconds", "1", "--at-once", "4")
    finally:
        server.shutdown()
        server.server_close()
    assert done.code == 0 and Shop.seen["hellos"] == 4 and Shop.seen["most"] == 4, done.out


def test_how_many_came_in_time() -> None:
    pace = Pace(1, ms=[float(n) for n in range(100, 0, -1)])
    assert (pace.under(0.5), pace.under(0.95), pace.under(1)) == (50, 95, 100)
    assert Pace(1, ms=[7]).under(0.5) == 7 and Pace(1).under(0.95) == 0
