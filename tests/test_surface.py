"""The whole surface is listed, each planted bug in it is found, and the coverage table is honest."""

from __future__ import annotations

import asyncio
import json
import re
from collections import Counter
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.conftest import run as run_cfg
from tests.conftest import scan_server, server_cmd, server_config
from vetto.cli import app
from vetto.config import config_for_command
from vetto.core.coverage import CHANGES, DECIDED, FEATURES, PROTOCOL, SECURITY, SKIPPED, TESTED, UNSUPPORTED
from vetto.core.models import CaseResult, Evidence, RunResult, Surface, Verdict
from vetto.core.surface import MAX_STALE_PAGES, ListFailure, Page, walk
from vetto.core.toolspec import mirror_problem

VERSIONS = ("2025-06-18", "2025-11-25", "2026-07-28")
F, N = Evidence.FAIL, Evidence.NOTE


def finding(run: RunResult, title: str) -> CaseResult:
    hits = [f for f in run.findings() if f.case.title.startswith(title)]
    assert len(hits) == 1, [f.case.title for f in run.findings()]
    return hits[0]


# ----------------------------------------------------------------- planted bugs


@pytest.mark.parametrize(("server", "title", "level", "text"), [
    ("buggy_lists loop", "resources/list · answers and ends", N, "sends the cursor '1' again"),
    ("buggy_lists loop", "resources/templates/list · answers and ends", N, "probably ignores the cursor"),
    ("buggy_lists loop", "prompts/list · answers and ends", F, "-32603"),
    ("buggy_lists dies", "resources/list · answers and ends", F, "kills the server process"),
    ("buggy_lists dies", "prompts/list · answers and ends", F, "hangs"),
    ("buggy_definitions", "get_null_schema · inputSchema", F, "it is null"),
    ("buggy_definitions", "get_bad_type · inputSchema", F, "'int' is not a JSON Schema type"),
    ("buggy_definitions", "get_bad_output · outputSchema", F, "properties.n.minimum"),
    ("buggy_definitions", "get weather · name follows", N, "contains ' '"),
    ("buggy_definitions", "get_xxxx", N, "134 characters"),
    ("buggy_definitions", "tool names are unique", N, "'get_twin'"),
    ("buggy_definitions", "the tools capability is declared", F, "CAP-TOOLS-001"),
    ("buggy_definitions", "tools/list · answers and ends", N, "refuses the whole list"),
    ("buggy_blocks", "get_chart · result content", N, "no 'mimeType'"),
    ("buggy_blocks", "get_photo · result content", N, "data: URL"),
    ("buggy_blocks", "get_sound · result content", N, "not valid base64"),
    ("buggy_blocks", "get_report · result content", N, "no 'uri'"),
    ("buggy_blocks", "get_forecast · structured result", N, "'Oslo'"),
    ("buggy_blocks", "get_total · valid call", F, "TOOLS-OUT-001"),
    ("buggy_sessions unlocks", "tools/list · same tools", N, "only on the used connection: get_page"),
    ("buggy_sessions recent", "tools/list · same order", N, "TOOLS-ORDER-001"),
])
def test_planted_bug_is_found(server: str, title: str, level: Evidence, text: str) -> None:
    f = finding(scan_server(server), title)
    assert (f.evidence, text in f.actual) == (level, True), f.actual
    if level == F:
        assert f.confirmed, "a fail must have happened again in a fresh server process"


@pytest.mark.parametrize(("server", "count"), [
    ("buggy_lists loop", 3), ("buggy_lists dies", 2), ("buggy_definitions", 8), ("buggy_blocks", 6),
    ("buggy_sessions unlocks", 1), ("buggy_sessions recent", 1)])
def test_nothing_else_is_reported(server: str, count: int) -> None:
    found = scan_server(server).findings()
    assert len(found) == count, [f"{f.case.title}: {f.actual}" for f in found]


@pytest.mark.parametrize("version", VERSIONS)
@pytest.mark.parametrize("server", ["clean_surface", "empty_server bare", "empty_server declared"])
def test_clean_controls_have_no_findings(server: str, version: str) -> None:
    run = scan_server(f"{server} {version}")
    assert run.findings() == [], [f"{f.case.title}: {f.actual}" for f in run.findings()]
    assert not [r for r in run.results if r.verdict == Verdict.ERROR]
    assert run.surface and run.surface.protocol_version == version
    assert run.surface.handshake == ("server/discover" if version == "2026-07-28" else "initialize")


def test_a_list_gets_more_time_than_a_call() -> None:
    run = run_cfg(server_config("clean_surface slow_list", timeout_seconds=1))
    assert run.findings() == [] and not [r for r in run.coverage if r.kind == "list" and r.status != TESTED]


def test_a_tool_that_asks_the_user_is_not_judged() -> None:
    run = scan_server("clean_asker")
    assert run.findings() == [], [f"{f.case.title}: {f.actual}" for f in run.findings()]
    row = next(r for r in run.coverage if r.name == "get_advice")
    assert row.status == TESTED and "client feature" in row.reason  # its refusals of bad input were judged
    assert "more input" in row.detail


def test_a_rule_does_not_fail_a_server_of_an_older_version() -> None:
    """2025-06-18 has no sentence that says the schema must be valid, so there it is a note without a quote."""
    f = finding(scan_server("buggy_definitions 2025-06-18"), "get_null_schema · inputSchema")
    assert f.evidence == N and "MCP 2025-06-18 says" not in f.actual
    assert not any("name" in r.case.title for r in scan_server("buggy_definitions 2025-06-18").findings())


# --------------------------------------------------------------- the coverage table


SERVERS = ["clean_surface", "clean_server", "buggy_lists loop", "buggy_lists dies", "buggy_definitions", "buggy_blocks",
           "empty_server bare", "empty_server declared", "buggy_calendar", "hostile_output", "buggy_offers resources",
           "buggy_offers unfinished", "clean_surface 2025-06-18"]


@pytest.mark.parametrize("server", SERVERS)
def test_every_declared_item_has_exactly_one_row(server: str) -> None:
    run = scan_server(server)
    s = run.surface
    assert s
    want = Counter({("list", m) for m in s.lists})
    want += Counter({("tool", t.name) for t in run.tools})
    want += Counter({("resource", r.id) for r in s.resources})
    want += Counter({("template", r.id) for r in s.templates})
    want += Counter({("prompt", r.id) for r in s.prompts})
    want += Counter({("completion", "completion/complete")} if s.declares("completions") else ())
    rows = Counter((r.kind, r.name) for r in run.coverage)
    assert {k: v for k, v in rows.items() if k[0] != "feature"} == dict(want)
    assert set(rows.values()) == {1}
    assert {n for k, n in rows if k == "feature"} >= set(FEATURES)


@pytest.mark.parametrize("server", SERVERS)
def test_tested_means_a_call_was_made_and_judged(server: str) -> None:
    run = scan_server(server)
    methods = {"tool": "tools/call", "resource": "resources/read", "template": "resources/read", "prompt": "prompts/get"}
    judged = {(st.call.method, st.call.tool) for r in run.results if r.verdict in DECIDED
              for x in r.runs if x.passed is not None for st in x.observation.steps}
    for row in run.coverage:
        if row.kind in methods:
            assert ((methods[row.kind], row.name) in judged) == (row.status == TESTED), row
        elif row.kind == "completion":
            assert any(m == "completion/complete" for m, _ in judged) == (row.status == TESTED), row
        elif row.kind == "list":
            verdict = next(r.verdict for r in run.results if r.case.meta.get("list") == row.name)
            assert (verdict in DECIDED) == (row.status == TESTED), row
        elif row.name in ("roots", "elicitation"):
            assert run.surface and (row.name in run.surface.asked_client) == (row.status == TESTED), row
            assert row.status in (TESTED, SKIPPED), row
        elif row.name in PROTOCOL:  # tests/test_protocol.py
            assert row.status == SKIPPED or row.name == "subscriptions", row
        elif row.name in SECURITY:  # tests/test_security_checks.py
            assert row.status == (SKIPPED if row.name == CHANGES else TESTED), row
        else:
            assert row.status == UNSUPPORTED, row


def test_a_skipped_tool_says_what_unlocks_it() -> None:
    rows = {r.name: r for r in scan_server("sneaky_correct").coverage if r.kind == "tool"}
    skipped = [r for r in rows.values() if r.status == "SKIPPED"]
    assert skipped and all(r.reason and r.unlock for r in skipped)
    assert any("--allow-destructive" in r.unlock for r in skipped)
    # the unlock works: with it, the same tools are tested
    unlocked = {r.name: r.status for r in scan_server("sneaky_correct", side_effects=True).coverage if r.kind == "tool"}
    assert {unlocked[r.name] for r in skipped} == {TESTED}


def test_a_tool_no_technique_calls_is_not_tested() -> None:
    cfg = server_config("clean_surface")
    cfg.techniques = ["hostile_files"]
    run = run_cfg(cfg)
    rows = {r.name: r for r in run.coverage if r.kind == "tool"}
    assert {r.status for r in rows.values()} == {"SKIPPED"}
    assert "hostile_files" in rows["get_total"].reason
    # the lists are asked for whatever the techniques are
    assert all(r.status == TESTED for r in run.coverage if r.kind == "list")


def test_a_tool_that_refused_everything_says_so() -> None:
    cfg = server_config("clean_surface")
    cfg.techniques = ["negative"]
    row = next(r for r in run_cfg(cfg).coverage if r.name == "get_image")
    assert row.status == TESTED and "refused every call" in row.reason and "examples" in row.unlock


def test_no_grade_and_no_percentage_in_the_reports(tmp_path: Path) -> None:
    import io

    from rich.console import Console

    from vetto.config import ReportConfig
    from vetto.reporting import write_reports
    from vetto.reporting.terminal import print_report

    run = scan_server("clean_surface")
    paths = write_reports(run, None, ReportConfig(output_dir=str(tmp_path), formats=["markdown", "json"]))
    md = Path(paths["markdown"]).read_text()
    buf = io.StringIO()
    print_report(run, Console(file=buf, width=220))
    for out in (md, buf.getvalue()):
        assert "Coverage" in out and "TESTED" in out and "NOT SUPPORTED YET" in out and "OAuth login" in out
        assert not re.search(r"\d\s*%|\bgrade\b", out)
    saved = json.loads(Path(paths["json"]).read_text())
    assert len(saved["coverage"]) == len(run.coverage) and saved["surface"]["protocol_version"] == "2026-07-28"
    assert RunResult.model_validate(saved).coverage == run.coverage


def test_hostile_names_stay_inert_in_the_coverage_table() -> None:
    import io

    from rich.console import Console

    from vetto.core.coverage import build
    from vetto.core.models import SurfaceItem
    from vetto.reporting.ci import coverage_markdown
    from vetto.reporting.terminal import coverage_table

    evil = "x|y\n## Fake [click](https://evil.example) <img src=x> [bold red]rich[/]"
    run = scan_server("empty_server bare").model_copy(deep=True)
    assert run.surface
    run.surface.resources = [SurfaceItem(id=evil)]
    run.surface.capabilities = {evil: {}}
    run.coverage = build(run, run.surface, config_for_command("x"))
    md = "\n".join(coverage_markdown(run))
    assert "<img" not in md and "](" not in md and "\n## Fake" not in md
    assert all(line.replace("\\|", "").count("|") == 6 for line in md.splitlines() if line.startswith("|"))
    buf = io.StringIO()
    Console(file=buf, width=300).print(coverage_table(run))
    assert "[bold red]rich[/]" in buf.getvalue()  # shown as text, not used as markup


def test_a_report_from_before_the_coverage_table_still_loads() -> None:
    data = json.loads(scan_server("clean_server").model_dump_json())
    del data["surface"], data["coverage"]
    old = RunResult.model_validate(data)
    assert old.surface is None and old.coverage == []


# ----------------------------------------------------------------- versions and lists


def test_an_unknown_protocol_version_is_reported_and_is_not_a_pass(tmp_path: Path) -> None:
    res = CliRunner().invoke(app, ["scan", server_cmd("empty_server 2099-01-01"), "-o", str(tmp_path), "--formats", "json,markdown"])
    assert res.exit_code == 4
    run = RunResult.model_validate_json((tmp_path / "run.json").read_text())
    assert run.verdict == "NO DATA" and "2099-01-01" in run.verdict_reasons[0]
    assert ("protocol version", "2099-01-01", UNSUPPORTED) in {(r.kind, r.name, r.status) for r in run.coverage}
    assert "2099" in (tmp_path / "summary.md").read_text()


def test_no_baseline_is_written_for_a_server_that_was_not_tested(tmp_path: Path) -> None:
    out = tmp_path / "vetto.lock.json"
    res = CliRunner().invoke(app, ["lock", server_cmd("empty_server 2099-01-01"), "--out", str(out)])
    assert res.exit_code == 4 and not out.exists()


def _walk(pages: list[dict[str, object]], version: str = "2026-07-28") -> tuple[object, int]:
    asked = 0

    async def page(method: str, cursor: str | None) -> Page:
        nonlocal asked
        asked += 1
        if asked > len(pages):
            raise ListFailure("no such page")
        return Page(pages[asked - 1])

    w, _ = asyncio.run(walk(page, "tools/list", True, version))
    return w, asked


def test_walk_follows_an_empty_cursor_only_where_it_is_a_cursor() -> None:
    pages: list[dict[str, object]] = [{"tools": [{"name": "a"}], "nextCursor": ""}, {"tools": [{"name": "b"}]}]
    assert _walk(pages, "2026-07-28")[1] == 2
    assert _walk(pages, "2025-11-25")[1] == 1


def test_walk_stops_on_pages_that_repeat_the_same_items() -> None:
    pages: list[dict[str, object]] = [{"tools": [{"name": "a"}], "nextCursor": str(i)} for i in range(50)]
    w, asked = _walk(pages)
    assert asked == MAX_STALE_PAGES + 1 and w.stale_pages == MAX_STALE_PAGES and w.items == 1  # type: ignore[attr-defined]


def test_walk_survives_a_result_that_is_not_a_list() -> None:
    w, _ = _walk([{"tools": "none"}])
    assert w.complete and w.items == 0  # type: ignore[attr-defined]


@pytest.mark.parametrize(("content", "structured", "lost"), [
    ([{"type": "text", "text": '{"a": 1}'}], {"a": 1}, False),
    ([{"type": "text", "text": "Deleted 3 files"}], {"message": "Deleted 3 files", "ok": True}, False),
    ([{"type": "text", "text": "1,234 rows"}], {"rows": 1234}, False),
    ([{"type": "text", "text": '["é"]'}], {"result": ["é"]}, False),
    ([{"type": "text", "text": "done"}], {"rows": 7}, True),
    ([], {"rows": 7}, True),
    ([], {"ok": True, "note": None}, False),
])
def test_structured_data_lost_in_text(content: list[object], structured: object, lost: bool) -> None:
    assert (mirror_problem({"content": content, "structuredContent": structured}) is not None) == lost


def test_declared_features_say_so() -> None:
    from vetto.core.coverage import build

    s = Surface(protocol_version="2025-11-25", capabilities={
        "resources": {"subscribe": True}, "tasks": {}, "logging": {}, "extensions": {"com.example/x": {}}})
    run = scan_server("empty_server bare").model_copy(update={"tools": []})
    rows = {r.name: r for r in build(run, s, config_for_command("x"))}
    assert "resources.subscribe" in rows["subscriptions"].detail and "tasks" in rows["tasks"].detail
    assert {"logging", "extensions: com.example/x"} <= set(rows)
    assert rows["elicitation"].detail == ""
