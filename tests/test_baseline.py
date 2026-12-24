"""Waivers and baselines: CI fails on new findings and on none a person accepted, and nothing hides silently."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.conftest import server_cmd
from vetto.baseline import LockError, apply, fingerprint, read_lock, write_lock
from vetto.cli import app
from vetto.config import Config, Waiver
from vetto.core.models import CaseResult, Evidence, RunResult, Severity, TargetKind, TestCase, Verdict
from vetto.core.scoring import exit_code, score_run


def result(title: str, verdict: Verdict = Verdict.FAIL) -> CaseResult:
    case = TestCase(technique="boundary", title=title, rationale="", target_kind=TargetKind.MCP_SERVER)
    return CaseResult(case=case, verdict=verdict, severity=Severity.HIGH, actual="boom",
                      evidence=Evidence.PROVEN if verdict != Verdict.PASS else None)


def make_run(*titles: str) -> RunResult:
    return RunResult(vetto_version="t", target={}, target_kind=TargetKind.MCP_SERVER, seed=1,
                     results=[result(t) for t in titles] + [result("ok", Verdict.PASS)])


def test_fingerprint_ignores_argument_values() -> None:
    a = TestCase(technique="boundary", title="get_note · max", rationale="", target_kind=TargetKind.MCP_SERVER)
    b = a.model_copy(update={"rationale": "other", "calls": []})
    assert fingerprint(a) == fingerprint(b) and fingerprint(a).startswith("vf-")


def test_waiver_with_reason_suppresses_and_keeps_the_finding_visible() -> None:
    run = make_run("a", "b")
    fp = fingerprint(run.results[0].case)
    apply(run, [Waiver(id=fp, reason="known, fixed in 2.0")], None)
    score_run(run)
    assert [r.case.title for r in run.findings()] == ["b"]
    assert run.suppressed_findings()[0].suppressed == "waived: known, fixed in 2.0"


def test_expired_waiver_counts_again() -> None:
    run = make_run("a")
    fp = fingerprint(run.results[0].case)
    apply(run, [Waiver(id=fp, reason="later", expires=date(2026, 1, 1))], None, today=date(2026, 6, 1))
    assert len(run.findings()) == 1 and any("expired on 2026-01-01" in n for n in run.notes)


def test_waiver_that_matches_nothing_is_reported() -> None:
    run = make_run("a")
    apply(run, [Waiver(id="vf-000000000000", reason="old")], None)
    assert any("matched no finding" in n for n in run.notes)


def test_waiver_needs_a_reason_and_a_real_id() -> None:
    with pytest.raises(ValueError):
        Waiver(id="vf-000000000000", reason="")
    with pytest.raises(ValueError):
        Waiver(id="boundary", reason="because")


def test_baseline_fails_only_on_new_findings(tmp_path: Path) -> None:
    old = make_run("a", "b")
    apply(old, [], None)
    lock = tmp_path / "vetto.lock.json"
    assert write_lock(old, lock) == 2
    known = read_lock(lock)
    same = make_run("a", "b")
    apply(same, [], known)
    score_run(same)
    assert same.findings() == [] and exit_code(same, "high") == 0
    worse = make_run("a", "c")
    apply(worse, [], known)
    score_run(worse)
    assert [r.case.title for r in worse.findings()] == ["c"] and exit_code(worse, "high") == 1
    assert any("1 new finding(s), 1 already known, 1 fixed" in n for n in worse.notes)


def test_bad_lock_files(tmp_path: Path) -> None:
    with pytest.raises(LockError, match="does not exist"):
        read_lock(tmp_path / "missing.json")
    (tmp_path / "x.json").write_text('{"findings": []}')
    with pytest.raises(LockError, match="not a vetto.lock.json"):
        read_lock(tmp_path / "x.json")


def test_lock_then_scan_with_baseline_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    cli = CliRunner()
    target = server_cmd("buggy_weather")
    first = cli.invoke(app, ["lock", target, "--no-llm", "--out", "vetto.lock.json"])
    assert first.exit_code == 0, first.output
    data = json.loads((tmp_path / "vetto.lock.json").read_text())
    assert data["vetto_lock"] == 1 and data["findings"]
    again = cli.invoke(app, ["scan", target, "--no-llm", "--formats", "json", "--fail-on", "low",
                             "--fail-evidence", "advice", "--baseline", "vetto.lock.json"])
    assert again.exit_code == 0, again.output
    missing = cli.invoke(app, ["scan", target, "--no-llm", "--baseline", "nope.json"])
    assert missing.exit_code == 3 and "does not exist" in missing.output


def test_waivers_load_from_yaml() -> None:
    cfg = Config.model_validate({"target": {"kind": "mcp_server", "mcp": {"command": "x"}},
                                 "waivers": [{"id": "vf-0123456789ab", "reason": "accepted", "expires": "2027-03-01"}]})
    assert cfg.waivers[0].expires == date(2027, 3, 1)


def test_sarif_points_at_a_file_that_exists(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from vetto.config import config_for_command
    from vetto.reporting.ci import sarif, sarif_location

    monkeypatch.chdir(tmp_path)
    (tmp_path / "server.py").write_text("")
    assert sarif_location(config_for_command("python server.py --port 1")) == "server.py"
    monkeypatch.delenv("GITHUB_WORKFLOW_REF", raising=False)
    assert sarif_location(config_for_command("npx -y some-server")) is None
    monkeypatch.setenv("GITHUB_WORKFLOW_REF", "o/r/.github/workflows/ci.yml@refs/heads/main")
    assert sarif_location(config_for_command("npx -y some-server")) == ".github/workflows/ci.yml"
    run = make_run("a")
    apply(run, [], None)
    score_run(run)
    doc = json.loads(sarif(run, None))
    res = doc["runs"][0]["results"][0]
    assert "locations" not in res and res["partialFingerprints"]["vettoFinding/v1"].startswith("vf-")


def test_export_labels_in_errorbar_format(tmp_path: Path) -> None:
    from vetto.labels import export

    run = make_run("a", "b")
    run.results += [result(f"ok{i}", Verdict.PASS) for i in range(30)]
    apply(run, [], None)
    n_find, n_pass = export(run, tmp_path, passes=5, server="srv")
    preds = [json.loads(line) for line in (tmp_path / "predictions.jsonl").read_text().splitlines()]
    queue = [json.loads(line) for line in (tmp_path / "queue.jsonl").read_text().splitlines()]
    assert (n_find, n_pass) == (2, 5) and len(preds) == len(queue) == 7
    assert {p["pass"] for p in preds} == {False, True} and preds[0]["id"].startswith("srv:vf-")
    assert {"id", "input", "output"} <= set(queue[0])
