"""The protocol itself: every raw message is read, and the raw client sends what the SDK cannot send.

Each rule has a planted bug in fixtures/buggy_servers/buggy_protocol.py. Without a bug that server is the clean control.
"""

from __future__ import annotations

import asyncio
import json
import shlex
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from tests.conftest import RAW_MESSAGES, run, run_all, server_cmd, server_config
from vetto.cli import app
from vetto.config import config_for_command
from vetto.core import coverage
from vetto.core.frames import Watch
from vetto.core.models import Evidence, RunResult, Surface, ToolSpec, Verdict
from vetto.core.probes import MESSAGES, PROBES, message_result, wire_cases
from vetto.core.runner import Runner
from vetto.reporting.first_screen import first_screen
from vetto.rules import RULES, applies
from vetto.targets.mcp_conn import TargetUnreachable
from vetto.targets.wire import play

F, N = Evidence.FAIL, Evidence.NOTE
OLD, MID, NEW = VERSIONS = ("2025-06-18", "2025-11-25", "2026-07-28")

# the bug, the version, and everything vetto may say about it: a rule, or part of the text when no rule says so
PLANTED: list[tuple[str, str, dict[str, Evidence]]] = [
    ("no_jsonrpc", MID, {"RPC-MSG-001": F}),
    ("latin1", NEW, {"TR-UTF8-001": F}),
    ("id_text", OLD, {"RPC-RESP-001": F}),
    ("result_id_text", MID, {"RPC-RESP-001": F}),  # first broken by the handshake, which has to be repeated as it was
    ("neither", MID, {"RPC-RESP-002": F}),
    ("result_and_error", NEW, {"RPC-RESP-002": F}),
    ("no_message", NEW, {"RPC-ERR-001": F, "VER-002": N}),
    ("code_text", NEW, {"RPC-ERR-002": F}),
    ("own_code", NEW, {"RPC-CODE-001": F, "with the code -32050 instead of -32602": N}),
    ("own_code", MID, {"with the code -32050 instead of -32602": N}),  # the codes are reserved from 2026-07-28 on
    ("null_id", MID, {"RPC-ID-001": F}),
    ("no_result_type", NEW, {"RPC-RT-001": F, "does not match the MCP schema": N}),
    ("anonymous", NEW, {"META-003": N}),
    ("anonymous_discover", NEW, {"DISC-002": N}),
    ("asks_anyway", NEW, {"META-002": N}),
    ("no_ttl", NEW, {"CACHE-001": F, "does not match the MCP schema": N}),
    ("negative_ttl", NEW, {"CACHE-002": F}),
    ("too_early", MID, {"LC-INIT-002": N, "LC-CAP-001": N}),
    ("asks", OLD, {"LC-CAP-001": N}),
    ("asks", NEW, {"STDIO-003": F}),
    ("pong", MID, {"PING-001": F}),
    ("progress_back", OLD, {"PROG-001": F}),
    ("progress_token", NEW, {"PROG-002": F}),
    ("progress_late", MID, {"PROG-003": F}),
    ("undeclared_log", MID, {"CAP-LOG-001": N}),
    ("loud", NEW, {"LOG-001": F}),
    ("loud", MID, {"emergency messages only": N}),
    ("cancels", NEW, {"CANCEL-004": F}),
    ("unnamed_change", NEW, {"SUB-002": F}),
    ("early_change", NEW, {"SUB-001": F}),
    ("no_ack", NEW, {"no acknowledgment": N}),
    ("no_subscribe", MID, {"resources/subscribe": N}),
    ("answers_all", OLD, {"RPC-NOTIF-001": F}),
    ("answers_all", NEW, {"RPC-NOTIF-001": F}),
    ("echoes_version", MID, {"LC-VER-002": F}),
    ("refuses_version", OLD, {"LC-VER-002": F}),
    ("other_version", OLD, {"LC-VER-001": F}),
    ("old_offer", MID, {"LC-VER-003": N}),
    ("needs_discover", NEW, {"STATE-001": F, "VER-002": N}),
    ("any_version", NEW, {"VER-001": F}),
    ("version_code", NEW, {"VER-001": F}),
    ("version_list", NEW, {"VER-001": F}),
    ("no_meta_check", NEW, {"META-001": F, "VER-001": F, "LOG-003": N}),
    ("terse", NEW, {"VER-002": N}),
    ("answers_cancel", MID, {"CANCEL-001": N}),
    ("ignores_cancel", OLD, {"CANCEL-002": N}),
    ("ignores_cancel", NEW, {"CANCEL-003": N}),
    ("any_level", MID, {"LOG-002": N, "emergency messages only": N}),
    ("any_level", NEW, {"LOG-003": N}),
    ("pretty", MID, {"STDIO-002": F}),
    ("stays", NEW, {"STDIO-004": N}),
    ("dies_on_unknown", MID, {"ends after a request with an unknown method (exit code 3)": F}),
    ("short_buffer", NEW, {"ends after a message of 3 MB": F}),
    ("dies_on_garbage", MID, {"The official Go SDK does this for every server.": N}),  # the client broke the protocol first
    ("stuck_on_garbage", NEW, {"stops answering after a line that is not JSON": N}),
    ("older_shape", NEW, {"LOG-003": N}),  # how it speaks after a wrong request is no finding
    ("tired", NEW, {"RPC-RT-001": N, "does not match the MCP schema": N}),  # not in a fresh process, so no fail
]


@pytest.fixture(autouse=True)
def raw_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Runner, "_raw_messages", RAW_MESSAGES)


def scan_all(jobs: list[tuple[str, dict[str, Any]]], server: str = "buggy_protocol ", seconds: float = 2.5) -> list[RunResult]:
    configs = [server_config(f"{server}{args}".strip(), **runs) for args, runs in jobs]
    for cfg in configs:
        cfg.runs.timeout_seconds, cfg.techniques = seconds, ["protocol"]
    return run_all(configs)


def said(run_: RunResult) -> dict[str, tuple[Evidence | None, str]]:
    """Each finding by its rule, or by its whole text."""
    out = {}
    for f in run_.findings():
        rule = next((o.evidence.get("rule") for r in f.runs for o in r.oracle_results if o.passed is False and o.evidence.get("rule")), None)
        out[rule or f.actual] = (f.evidence, f.actual)
    return out


@pytest.mark.parametrize("part", range(4))  # so that the workers of pytest -n share the work
def test_every_planted_bug_is_found_and_nothing_else(part: int) -> None:
    wrong, planted = [], PLANTED[part::4]
    for (bug, version, expected), result in zip(planted, scan_all([(f"{b} {v}", {}) for b, v, _ in planted]), strict=True):
        found = said(result)
        left = dict(found)
        for what, level in expected.items():
            hits = [k for k in left if k == what or (what not in RULES and what in k)]
            if not hits or any(left.pop(k)[0] != level for k in hits):
                wrong.append(f"{bug} {version}: {what} is not a {level.value}: {found}")
            elif what in RULES:
                assert f"MCP {version} says: “" in found[what][1] and RULES[what].sdk in found[what][1], found[what][1]
        wrong += [f"{bug} {version}: also {k}: {v}" for k, v in left.items()]
        wrong += [f"{bug} {version}: {r.case.title}: {r.actual}" for r in result.results if r.verdict == Verdict.ERROR]
    assert not wrong, "\n".join(wrong)


def test_every_new_rule_has_a_planted_bug() -> None:
    elsewhere = {"LC-INIT-001", "DISC-001", "STDIO-001"}  # the first two stop the scan; buggy_weather has the third
    checked = set(MESSAGES) | {r for p in PROBES.values() for r in p.rules} | {"LC-VER-003", "STDIO-002", "STDIO-004", "SUB-001"}
    checked = {r for r in checked if not r.startswith(("HTTP-", "AUTH-"))}  # those are in tests/test_http_rules.py
    assert checked - {rule for _, _, expected in PLANTED for rule in expected} <= elsewhere


def test_the_clean_control_has_no_finding_and_is_really_checked() -> None:
    for version, result in zip(VERSIONS, scan_all([(v, {}) for v in VERSIONS]), strict=True):
        assert not result.findings(), said(result)
        verdicts = {r.case.title: r.verdict for r in result.results}
        for rule in MESSAGES:
            if applies(rule, version) and not rule.startswith("HTTP-") and rule not in ("RPC-ID-001", "STDIO-003", "LC-INIT-002", "LC-CAP-001", "CANCEL-004",
                                                       "META-002", "CAP-LOG-001", "LOG-001"):  # nothing there to break them
                assert verdicts.get(RULES[rule].title) == Verdict.PASS, (version, rule)
        for name, probe in PROBES.items():
            if name != "again" and (not probe.rules or any(applies(r, version) for r in probe.rules)) and probe.title in verdicts:
                assert verdicts[probe.title] == Verdict.PASS, (version, name)
        rows = {r.name: r.status for r in result.coverage}
        assert [rows[x] for x in ("raw messages", "progress", "logging", "cancellation")] == [coverage.TESTED] * 4
        assert rows["subscriptions"] == coverage.TESTED
        for silent in (PROBES["no_id"].title, RULES["PROG-003"].title):  # it says how long vetto listened
            quiet = next(r for r in result.results if r.case.title == silent)
            assert quiet.runs[0].oracle_results[0].reason == "vetto waited 1 s, and the server still answered."


def test_correct_servers_get_no_fail_from_raw_messages() -> None:
    """Three of them are ordinary servers on the official SDK. tutorial_server and shop have notes of their own."""
    clean = ["clean_server", "sneaky_correct", *(f"{s} {v}" for v in VERSIONS for s in ("clean_surface", "empty_server bare", "empty_server declared"))]
    names = ["tutorial_server", "shop", *clean]
    # they answer everything, so a long limit costs nothing. A busy computer may take 3 seconds to start one
    for name, result in zip(names, scan_all([(n, {}) for n in names], server="", seconds=15), strict=True):
        assert not [f for f in result.findings() if f.evidence == F], (name, said(result))
        assert name not in clean or not result.findings(), (name, said(result))
        assert next(r for r in result.coverage if r.name == coverage.RAW).status == coverage.TESTED, name


@pytest.mark.parametrize(("bug", "version", "rule"), [("no_server_info", MID, "LC-INIT-001"), ("no_versions", NEW, "DISC-001")])
def test_an_incomplete_first_answer_says_what_is_missing(bug: str, version: str, rule: str) -> None:
    with pytest.raises(TargetUnreachable, match=rf"has no .*MCP {version} says: “.*\({rule}\)"):
        run(server_config(f"buggy_protocol {bug} {version}"))


# ------------------------------------------------------------------------ what one message means

def watch(*lines: tuple[bool, dict[str, Any] | str], capabilities: dict[str, Any] | None = None) -> set[str]:
    w = Watch("", capabilities)
    for sent, m in lines:
        w.feed((m if isinstance(m, str) else json.dumps({"jsonrpc": "2.0", **m})).encode() + b"\n", sent)
    return set(w.broken)


PING = (True, {"id": 1, "method": "ping"})


@pytest.mark.parametrize(("lines", "broken"), [
    ([PING, (False, {"id": 1, "result": {}})], set()),
    ([PING, (False, {"id": 2, "result": {}})], {"RPC-RESP-001"}),
    ([PING, (False, {"id": "1", "result": {}})], {"RPC-RESP-001"}),
    ([(True, {"id": 7.5, "method": "ping"}), (False, {"id": 7.5, "result": {}})], set()),
    # after a broken line nobody knows which request an answer is for
    ([(True, '{"id": 5, "method"'), (False, {"id": None, "error": {"code": -32700, "message": "Parse error"}})], set()),
    ([(True, '{"id": 5, "method"'), (False, {"id": 5, "error": {"code": -32700, "message": "Parse error"}})], set()),
    # an answer to a cancellation has a rule of its own, which is no MUST
    ([(True, {"method": "notifications/cancelled", "params": {"requestId": 9}}), (False, {"id": 9, "result": {}})], set()),
    ([(True, {"method": "notifications/x"}), (False, {"id": None, "error": {"code": -32600, "message": "no"}})], {"RPC-NOTIF-001"}),
    ([(False, '{"level": "info", "id": 3, "msg": "a log line in JSON"}')], set()),
    ([(False, '{"method": "GET", "path": "/"}')], set()),
    ([PING, (False, {"id": 1, "error": {"code": -32000.0, "message": "a whole number"}})], set()),
    ([PING, (False, {"id": 1, "error": {"code": True, "message": "x"}})], {"RPC-ERR-002"}),
])
def test_a_watch_judges_only_what_is_sure(lines: list[tuple[bool, Any]], broken: set[str]) -> None:
    assert watch(*lines) == broken


def test_a_wrong_byte_does_not_look_like_a_hang() -> None:
    assert set(said(run(server_config("buggy_protocol latin1")))) == {"TR-UTF8-001"}


def test_a_strange_number_does_not_break_the_scan() -> None:
    """Python reads NaN and Infinity from JSON. Whoever reads along must never raise: it sits in the connection of the scan."""
    for value in ("NaN", "Infinity", "1" + "0" * 400):
        w = Watch(NEW, {})
        for text in ('{"id": 1, "method": "tools/call", "params": {"_meta": {"progressToken": 1}}}', '{"id": 2, "method": "ping"}'):
            w.feed(b'{"jsonrpc": "2.0", ' + text[1:].encode() + b"\n", True)
        for text in ('"id": 1, "error": {"code": %s, "message": "x"}}', '"id": 2, "result": {"ttlMs": -%s}}',
                     '"method": "notifications/progress", "params": {"progressToken": 1, "progress": %s}}',
                     '"method": "notifications/progress", "params": {"progressToken": 1, "progress": -%s}}'):
            w.feed(b'{"jsonrpc": "2.0", ' + (text % value).encode() + b"\n", False)
        assert w.seen["RPC-ERR-002"] and ("RPC-ERR-002" in w.broken) == (value[0] != "1")


def test_the_first_request_fails_only_because_it_was_first() -> None:
    no, yes = {"error": {"code": -32603, "message": "no"}}, {"result": {}}
    for later, found in ((yes, True), (no, False)):
        ex = SimpleNamespace(answer={1: no, 2: later}.get)
        assert bool(PROBES["first"].judge(ex, {"method": "tools/list"})) == found


def test_a_message_can_arrive_in_pieces() -> None:
    w = Watch()
    text = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"text": "é"}}, ensure_ascii=False).encode() + b"\n"
    w.feed(b'{"jsonrpc": "2.0", "id": 1, "method": "ping"}\n', True)
    assert sum(len(w.feed(text[i:i + 1], False)) for i in range(len(text))) == 1
    assert set(w.broken) == {"PING-001"} and not w.noise


def test_the_rest_of_a_huge_answer_is_no_noise(monkeypatch: pytest.MonkeyPatch) -> None:
    """A line that is too long to keep is left out as a whole, and the line after it is read again."""
    monkeypatch.setattr("vetto.core.frames.MAX_LINE", 300)
    for size, step in ((1000, 64), (1000, 5000), (200, 7)):
        w = Watch()
        huge = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"text": "x" * size}}).encode() + b"\n"
        after = b'{"jsonrpc": "2.0", "id": 2, "result": {"pong": true}}\nDEBUG done\n'
        w.feed(b'{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}\n{"jsonrpc": "2.0", "id": 2, "method": "ping"}\n', True)
        lines = [line for i in range(0, len(huge + after), step) for line in w.feed((huge + after)[i:i + step], False)]
        assert len(lines) == (2 if size > 300 else 3) and w.noise == ["DEBUG done"], (size, step)
        assert set(w.broken) == {"PING-001"}


def test_a_tool_that_may_change_data_is_not_called_again() -> None:
    w = Watch(NEW, {})
    meta = {"io.modelcontextprotocol/protocolVersion": NEW, "progressToken": 1}
    w.feed(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "send_mail", "_meta": meta}}).encode() + b"\n", True)
    for value in (2, 1):
        w.feed(json.dumps({"jsonrpc": "2.0", "method": "notifications/progress",
                           "params": {"progressToken": 1, "progress": value}}).encode() + b"\n", False)
    tool = ToolSpec(name="send_mail", risk="side_effect")
    result = message_result("PROG-001", w, Surface(protocol_version=NEW), [tool], "x")
    assert result.evidence == N and "vetto did not call it again" in result.actual  # type: ignore[union-attr]


# ------------------------------------------------------------------------------ what is sent, and when

def test_a_rule_never_runs_on_a_version_it_does_not_belong_to() -> None:
    def rules(version: str) -> set[str]:
        surface = Surface(protocol_version=version, capabilities={"logging": {}, "tools": {}})
        cases = wire_cases(surface, ("get_slow", {}, 1.0), None)
        return {r for c in cases for r in PROBES[c.oracles[0].params["probe"]].rules}
    assert rules("2024-11-05") == set()
    assert all(any(applies(r, v) for r in PROBES[n].rules) for v in VERSIONS for n in PROBES
               if set(PROBES[n].rules) & rules(v))
    assert "META-001" in rules(NEW) and "META-001" not in rules(MID) and "LC-VER-002" not in rules(NEW)


def test_only_a_read_only_tool_is_called(monkeypatch: pytest.MonkeyPatch) -> None:
    from vetto.targets import mcp_server

    scripts: list[Any] = []

    async def spy(cfg: Any, version: str, steps: list[Any], **kw: Any) -> Any:
        scripts.extend(steps)
        return await play(cfg, version, steps, **kw)
    monkeypatch.setattr(mcp_server, "play", spy)
    cfg = server_config("buggy_protocol unsafe", side_effects=True)
    cfg.techniques = ["protocol"]
    result = run(cfg)
    assert scripts and "send_slow" not in json.dumps(scripts)
    skipped = next(r for r in result.results if r.case.title == PROBES["cancel"].title)
    assert skipped.verdict == Verdict.SKIPPED and "no read-only tool took" in (skipped.skip_reason or "")
    assert not result.findings()


def test_the_time_limit_cuts_raw_messages_after_every_tool_had_its_turn() -> None:
    [result] = scan_all([("", {"max_seconds": 4})])
    cut = [r for r in result.results if "wire" in r.case.meta and (r.skip_reason or "").startswith(coverage.TIME_LIMIT)]
    assert cut and all("--full" in (r.skip_reason or "") for r in cut)
    assert all(r.status == coverage.TESTED for r in result.coverage if r.kind == "tool")
    assert not result.findings()


def test_every_tool_has_its_turn_before_the_raw_messages_get_their_share(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Runner, "_left", lambda self, share=1.0: None if share == 1.0 else 0.0)  # every share is used up at once
    cfg = server_config("buggy_protocol", max_seconds=60)
    result = run(cfg)
    cut = [r.case for r in result.results if (r.skip_reason or "").startswith(coverage.TIME_LIMIT)]
    assert all(r.status == coverage.TESTED for r in result.coverage if r.kind == "tool")
    assert [c for c in cut if c.calls] and len([c for c in cut if "wire" in c.meta]) > 8
    assert next(r for r in result.coverage if r.name == coverage.RAW).unlock == "--full"


def test_an_official_server_over_http_gets_no_fail_from_raw_messages() -> None:
    from tests.easy import HttpServer

    with HttpServer() as server:
        cfg = config_for_command(server.url)
        cfg.techniques = ["protocol"]
        result = run(cfg)
    rows = {r.name: r.status for r in result.coverage}
    assert [rows[x] for x in ("raw messages", "HTTP transport rules", "DNS rebinding")] == [coverage.TESTED] * 3
    assert said(result) == {}


# -------------------------------------------------------------------------------- nothing stays behind

def left(mark: str) -> list[str]:
    ps = subprocess.run(["ps", "-axo", "pid,command"], capture_output=True, text=True, check=True).stdout
    return [line for line in ps.splitlines() if mark in line and "vetto replay" not in line]


async def gone(mark: str) -> bool:
    for _ in range(40):  # a killed process stays in the list until its parent has looked at it
        if not left(mark):
            return True
        await asyncio.sleep(0.05)
    return False


def marked(args: str = "") -> tuple[str, Any]:
    mark = f"mark={uuid.uuid4().hex}"
    cfg = server_config(f"buggy_protocol stubborn {args} {mark}").target.mcp
    assert cfg is not None
    return mark, cfg


@pytest.mark.parametrize("version", [MID, NEW])
async def test_no_process_is_left_after_any_case(version: str) -> None:
    """The server has a child, and both ignore SIGTERM and a closed stdin."""
    surface = Surface(protocol_version=version, capabilities={"logging": {}, "tools": {"listChanged": True}})
    cases = [c for c in wire_cases(surface, ("get_slow", {}, 0.8), None) if c.meta["wire"]]
    assert len(cases) > 8

    async def one(case: Any) -> None:
        mark, cfg = marked(version)
        [ex] = await play(cfg, version, [case.meta["wire"]], greet=case.meta.get("greet", True), limit=3, grace=0.1)
        assert ex.received() and ex.closing is None, case.title
        assert await gone(mark), (case.title, left(mark))
    await asyncio.gather(*(one(c) for c in cases))


@pytest.mark.parametrize("after", [0.0, 0.02, 0.15, 0.6])
async def test_no_process_is_left_when_a_case_is_interrupted(after: float) -> None:
    mark, cfg = marked()
    task = asyncio.create_task(play(cfg, NEW, [[{"id": 1, "method": "server/discover"}, 30]]))
    await asyncio.sleep(after)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await gone(mark), left(mark)


async def test_no_id_is_used_twice_on_a_connection() -> None:
    cfg = server_config("buggy_protocol").target.mcp
    assert cfg is not None
    played = await play(cfg, NEW, [[{"id": 1, "method": "tools/list"}]] * 3)
    sent = [json.loads(line)["id"] for ex in played for _, out, line in ex.lines if out]
    assert len(sent) == len(set(sent)) == 4 and all("result" in (ex.answer(1) or {}) for ex in played)


async def test_a_case_has_a_hard_limit() -> None:
    mark = f"mark={uuid.uuid4().hex}"
    cfg = config_for_command(shlex.join([sys.executable, "-c", "import time; time.sleep(60)", mark])).target.mcp
    assert cfg is not None
    t0 = time.monotonic()
    [ex] = await play(cfg, NEW, [[{"id": 1, "method": "server/discover"}]], limit=0.3)
    assert time.monotonic() - t0 < 5 and not ex.greeted and await gone(mark)


def test_ctrl_c_leaves_no_process(tmp_path: Path) -> None:
    mark = f"mark={uuid.uuid4().hex}"
    start = "import signal; signal.signal(signal.SIGINT, signal.default_int_handler); from vetto.cli import app; app()"
    # a test run in the background of a shell hands down that Ctrl+C is ignored
    p = subprocess.Popen([sys.executable, "-c", start, "replay", server_cmd(f"buggy_protocol stubborn {mark}"),
                          '[{"id": 1, "method": "server/discover"}, 30]', "--raw"], cwd=tmp_path, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        servers: set[str] = set()
        for _ in range(600):  # first the server of the normal connection, then the one of the raw client
            servers |= {x.split()[0] for x in left(mark) if "buggy_protocol" in x and " replay " not in x}
            if len(servers) == 2:
                break
            time.sleep(0.05)
        assert len(servers) == 2
        p.send_signal(signal.SIGINT)
        p.wait(30)
    finally:
        p.kill()
    assert asyncio.run(gone(mark)), left(mark)


# --------------------------------------------------------------------------------- what the user sees

def printed(command: str) -> str:
    done = CliRunner().invoke(app, [*shlex.split(command)[1:], "--timeout", "3"])
    assert done.exit_code == 0, done.output
    return done.output


def test_the_printed_command_shows_the_same_thing() -> None:
    wanted = {"dies_on_unknown": "The server process ended by itself (exit code 3)", "needs_discover": "Call server/discover first",
              "progress_back": '"progress": 1}', "answers_all": '"id": null, "result": {}'}
    for (bug, text), result in zip(wanted.items(), scan_all([(b, {}) for b in wanted]), strict=True):
        finding = next(f for f in result.findings() if not said(result).get("VER-002") or "first request" in f.case.title)
        assert finding.reproduce.startswith("vetto replay ") and " --raw" in finding.reproduce
        assert text in printed(finding.reproduce), bug


def test_the_first_screen_explains_a_raw_message() -> None:
    [crash, rule] = scan_all([("dies_on_unknown", {}), ("answers_all", {})])
    text = " ".join(" ".join(line for line, _ in first_screen(crash)).split())
    assert "The server process ends after a request with an unknown method" in text
    assert "handle it, and go on with the next message" in text
    assert "Try: vetto replay " in text or "Try: the command is long" in text  # the path of the checkout is part of it
    lines = [line for line, _ in first_screen(rule)]
    text = " ".join(" ".join(lines).split())
    assert len(lines) <= 25 and 'The MCP rules say: "The receiver MUST NOT send a response."' in text
    assert RULES["RPC-NOTIF-001"].fix and RULES["RPC-NOTIF-001"].fix in text


def test_a_secret_in_a_raw_message_reaches_no_report(tmp_path: Path) -> None:
    secret = "sk-live-Zx81hTq0vPw7"
    server = server_cmd("buggy_protocol tells")
    CliRunner().invoke(app, ["scan", server, "--env", f"API_KEY={secret}", "-o", str(tmp_path), "--formats", "json,markdown,sarif,junit",
                             "--timeout", "3"])
    files = {p.name: p.read_text() for p in tmp_path.iterdir() if p.is_file()}
    assert "(key ***)" in files["run.json"] and not [n for n, text in files.items() if secret in text]
    out = CliRunner().invoke(app, ["replay", server, '[{"id": 1, "method": "nope"}]', "--raw", "--env", f"API_KEY={secret}"]).output
    assert "(key ***)" in out and secret not in out


@pytest.mark.parametrize(("steps", "problem"), [("[[1]]", "a raw step is"), ("[]", "non-empty"), ("{", "Invalid steps")])
def test_a_wrong_raw_step_is_refused(steps: str, problem: str) -> None:
    done = CliRunner().invoke(app, ["replay", server_cmd("clean_server"), steps, "--raw"])
    assert done.exit_code == 3 and problem in done.output


