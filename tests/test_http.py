"""MCP over Streamable HTTP: what vetto reads there, and what it says about it. Every server runs on 127.0.0.1."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from tests.easy import HttpServer
from vetto.config import config_for_command
from vetto.core.frames import Watch
from vetto.targets.http import Events
from vetto.targets.mcp_conn import MCPConnection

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
