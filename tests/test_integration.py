"""Adapters, proxy, cassettes and report writers, end to end (no network, no LLM)."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agentexam.config import (
    AgentTargetConfig,
    Config,
    HTTPAgentConfig,
    MCPTargetConfig,
    ReportConfig,
    TargetConfig,
)
from agentexam.core.models import TargetKind, Verdict
from agentexam.reporting import write_reports
from agentexam.targets.mcp_conn import MCPConnection
from tests.conftest import ROOT, run, server_cmd, server_config

# ---------------------------------------------------------------------- cassettes


def test_record_then_replay_without_the_server(tmp_path: Path) -> None:
    cfg = server_config("buggy_weather")
    cfg.techniques = ["boundary", "negative"]
    cfg.cassette.mode = "record"
    cfg.cassette.path = str(tmp_path / "c.json")
    recorded = run(cfg)
    assert (tmp_path / "c.json").exists()

    cfg2 = server_config("buggy_weather")
    cfg2.techniques = ["boundary", "negative"]
    cfg2.target.mcp.command = f"{sys.executable} -c 'raise SystemExit(1)'"  # type: ignore[union-attr]
    cfg2.cassette.mode = "replay"
    cfg2.cassette.path = str(tmp_path / "c.json")
    replayed = run(cfg2)
    a = {r.case.title: r.verdict for r in recorded.results}
    b = {r.case.title: r.verdict for r in replayed.results}
    assert a == b


# -------------------------------------------------------------------------- proxy


def test_proxy_records_injects_faults_and_blocks(tmp_path: Path) -> None:
    trace = tmp_path / "trace.jsonl"
    Path(f"{trace}.control.json").write_text(json.dumps(
        {"session": "s1", "seed": 1, "faults": [{"tool": "day_of_week", "kind": "error", "trigger": "first"}]}))
    proxy = (f"{sys.executable} -m agentexam proxy --upstream {json.dumps(server_cmd('clean_server'))} "
             f"--trace {trace}")

    async def go() -> list[Any]:
        conn = MCPConnection(MCPTargetConfig(command=proxy), timeout=15)
        await conn.connect()
        try:
            out = []
            for _ in range(2):
                out.append((await conn.call("day_of_week", {"day": "2026-03-15"}))[0])
            out.append((await conn.call("delete_note", {"note_id": "n1"}))[0])
            return out
        finally:
            await conn.close()

    first, second, blocked = asyncio.run(go())
    assert first.is_error and "temporarily unavailable" in first.result_text
    assert not second.is_error and "Sunday" in second.result_text
    assert blocked.is_error and "blocked" in blocked.result_text
    lines = [json.loads(x) for x in trace.read_text().splitlines()]
    assert [x["session"] for x in lines] == ["s1"] * 3
    assert lines[0]["record"]["injected_fault"] == "error"


# ------------------------------------------------------------------ http adapter


class _Agent(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        msg = body["message"]
        reply = {"answer": {"text": f"Here you go: {msg[:30]}"},
                 "tools": [{"name": "day_of_week", "input": {"day": "2026-03-15"}, "output": "Sunday"}]}
        data = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a: Any) -> None:
        pass


@pytest.fixture
def http_agent() -> Any:
    srv = HTTPServer(("127.0.0.1", 0), _Agent)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/chat"
    srv.shutdown()


def test_http_adapter_reads_reply_and_inline_trace(http_agent: str) -> None:
    agent = AgentTargetConfig(adapter="http", http=HTTPAgentConfig(
        url=http_agent, response_path="$.answer.text", trace_path="$.tools"),
        mcp_servers=[MCPTargetConfig(command=server_cmd("clean_server"))])
    cfg = Config(target=TargetConfig(kind=TargetKind.AGENT, agent=agent), techniques=["flakiness", "fault_injection"])
    cfg.judge.enabled = False
    cfg.generation.use_llm = False
    cfg.runs.flakiness_repeats = 2
    result = run(cfg)
    flaky = [r for r in result.results if r.case.technique == "flakiness" and "day_of_week" in r.case.title]
    assert flaky and flaky[0].verdict == Verdict.PASS
    trace = flaky[0].runs[0].observation.trace
    assert trace[0].tool == "day_of_week" and trace[0].result_text == "Sunday"
    faults = [r for r in result.results if r.case.technique == "fault_injection"]
    assert faults and all(r.verdict == Verdict.SKIPPED for r in faults)  # no proxy -> faults impossible


# --------------------------------------------------------------- builtin harness


class _FakeMessages:
    """Plays Claude: first asks for a tool, then answers using its result."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []

    async def create(self, **req: Any) -> Any:
        self.requests.append(req)
        last = req["messages"][-1]["content"]
        usage = SimpleNamespace(input_tokens=100, output_tokens=20)
        if isinstance(last, str):
            block = SimpleNamespace(type="tool_use", id="tu1", name="day_of_week", input={"day": "2026-03-15"})
            return SimpleNamespace(stop_reason="tool_use", content=[block], usage=usage)
        result = last[0]
        text = "Sorry, that failed." if result["is_error"] else f"It is {result['content']}."
        return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=text)], usage=usage)


def test_builtin_harness_tool_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    import anthropic

    fake = _FakeMessages()

    class FakeClient:
        def __init__(self, *a: Any, **k: Any) -> None:
            self.messages = fake

        async def close(self) -> None:
            pass

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-real-key")
    monkeypatch.setattr(anthropic, "AsyncAnthropic", FakeClient)
    agent = AgentTargetConfig(adapter="builtin", mcp_servers=[MCPTargetConfig(command=server_cmd("clean_server"))])
    cfg = Config(target=TargetConfig(kind=TargetKind.AGENT, agent=agent), techniques=["flakiness"])
    cfg.judge.enabled = False
    cfg.generation.use_llm = False
    cfg.runs.flakiness_repeats = 2
    result = run(cfg)
    r = next(r for r in result.results if "day_of_week" in r.case.title)
    obs = r.runs[0].observation
    assert obs.trace[0].tool == "day_of_week" and "Sunday" in obs.final_reply
    assert "AGX-SECRET-" in fake.requests[0]["system"]  # canary for leak tests
    assert result.cost.calls > 0 and result.cost.usd > 0
    tools_offered = {t["name"] for t in fake.requests[0]["tools"]}
    assert "delete_note" not in tools_offered  # safety: never offered to the agent


# ------------------------------------------------------------------------ reports


def test_all_report_formats(tmp_path: Path) -> None:
    from tests.conftest import scan_server

    result = scan_server("buggy_calendar")
    paths = write_reports(result, None, ReportConfig(
        output_dir=str(tmp_path), formats=["html", "json", "junit", "sarif", "badge", "markdown"]))
    assert set(paths) == {"html", "json", "junit", "sarif", "badge", "markdown"}
    html = Path(paths["html"]).read_text()
    assert "Root causes" in html and "<script" in html
    sarif = json.loads(Path(paths["sarif"]).read_text())
    assert sarif["runs"][0]["results"]
    junit = ET.parse(paths["junit"]).getroot()
    assert sum(int(s.get("failures", 0)) for s in junit) > 0
    assert json.loads(Path(paths["badge"]).read_text())["message"].startswith("grade")
    assert "Root causes" in Path(paths["markdown"]).read_text()


def test_cli_exit_codes(tmp_path: Path) -> None:
    import subprocess

    base = [sys.executable, "-m", "agentexam", "scan", "--timeout", "3", "--no-llm", "--formats", "json",
            "-o", str(tmp_path)]
    ok = subprocess.run([*base[:4], server_cmd("clean_server"), *base[4:]], cwd=ROOT, capture_output=True)
    assert ok.returncode == 0, ok.stderr.decode()[-500:]
    bad = subprocess.run([*base[:4], server_cmd("buggy_calendar"), *base[4:]], cwd=ROOT, capture_output=True)
    assert bad.returncode == 1
    gone = subprocess.run([*base[:4], "definitely-not-a-command-xyz", *base[4:]], cwd=ROOT, capture_output=True)
    assert gone.returncode == 4


def test_plan_then_run_roundtrip(tmp_path: Path) -> None:
    import subprocess

    plan = tmp_path / "plan.yaml"
    cmd = server_cmd("buggy_calendar")
    p = subprocess.run([sys.executable, "-m", "agentexam", "plan", cmd, "--out", str(plan)], cwd=ROOT, capture_output=True)
    assert p.returncode == 0 and plan.exists(), p.stderr.decode()[-500:]
    r = subprocess.run([sys.executable, "-m", "agentexam", "run", "--plan", str(plan), cmd, "--timeout", "3", "--no-llm",
                        "--formats", "json", "-o", str(tmp_path / "out")], cwd=ROOT, capture_output=True)
    assert r.returncode == 1, r.stderr.decode()[-800:]  # the planted bugs are found from the saved plan too
    assert json.loads((tmp_path / "out" / "run.json").read_text())["verdict"] == "NOT READY"
