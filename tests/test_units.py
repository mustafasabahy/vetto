"""Unit tests for the deterministic core: schema analysis, safety, scoring, faults, clustering."""

from __future__ import annotations

import asyncio
import json

import pytest

from vetto.config import SafetyConfig
from vetto.core.models import (
    CaseResult,
    Evidence,
    Expectation,
    Observation,
    Risk,
    RunResult,
    Severity,
    TargetKind,
    TestCase,
    ToolCallRecord,
    ToolSpec,
    Verdict,
)
from vetto.core.scoring import exit_code, score_run
from vetto.reporting.clusters import cluster_findings, normalize
from vetto.safety import DESCRIBED, classify, is_allowed
from vetto.schema.analysis import apply_probe, expectation_for, is_valid, tool_probes

NIGHTS = {"type": "object", "properties": {"nights": {"type": "integer", "minimum": 1, "maximum": 30}},
          "required": ["nights"]}


# ------------------------------------------------------------------ schema analysis


def test_boundary_values_for_integer_range() -> None:
    tp = tool_probes(NIGHTS)
    values = {p.label: p.value for p in tp.probes if p.technique == "boundary"}
    assert values["min-1 (0)"] == 0
    assert values["min (1)"] == 1
    assert values["max (30)"] == 30
    assert values["max+1 (31)"] == 31


def test_expectation_follows_the_schema() -> None:
    tp = tool_probes(NIGHTS)
    by_label = {p.label: p for p in tp.probes}
    for label, expected in (("min (1)", Expectation.ACCEPT), ("max+1 (31)", Expectation.REJECT)):
        probe = by_label[label]
        args = apply_probe(tp.base_args, probe)
        assert expectation_for(args, NIGHTS, probe, tp.base_confident)[0] == expected


def test_is_valid_checks_formats() -> None:
    schema = {"type": "object", "properties": {"d": {"type": "string", "format": "date"}}, "required": ["d"]}
    assert is_valid({"d": "2026-03-15"}, schema)[0]
    assert not is_valid({"d": "2026-02-30"}, schema)[0]
    assert not is_valid({}, schema)[0]


def test_reference_fields_are_not_judged_strictly() -> None:
    schema = {"type": "object", "properties": {"order_id": {"type": "string"}}, "required": ["order_id"]}
    tp = tool_probes(schema)
    assert "order_id" in tp.reference_fields


# ------------------------------------------------------------------------- safety


@pytest.mark.parametrize(("name", "ann", "risk"), [
    ("get_weather", {}, Risk.SAFE),
    ("delete_user", {}, Risk.DESTRUCTIVE),
    ("send_email", {}, Risk.SIDE_EFFECT),
    ("frobnicate", {"read_only_hint": True}, Risk.SAFE),
    ("frobnicate", {"destructive_hint": True}, Risk.DESTRUCTIVE),
])
def test_classify(name: str, ann: dict, risk: Risk) -> None:
    assert classify(ToolSpec(name=name, **ann))[0] == risk


@pytest.mark.parametrize(("name", "risk"), [
    # a read verb first does not make a tool safe when a write or delete verb follows
    ("getAndDeleteUser", Risk.DESTRUCTIVE),
    ("listAndPurge", Risk.DESTRUCTIVE),
    ("fetch_and_reset", Risk.DESTRUCTIVE),
    ("search_and_clear", Risk.DESTRUCTIVE),
    ("getOrCreateUser", Risk.SIDE_EFFECT),
    ("find_and_replace", Risk.SIDE_EFFECT),
    ("checkout", Risk.SIDE_EFFECT),
    ("check_out", Risk.SIDE_EFFECT),
    ("checkOut", Risk.SIDE_EFFECT),
    ("getUserAndSendEmail", Risk.SIDE_EFFECT),
    ("list-and-archive", Risk.SIDE_EFFECT),
    # plain reads stay reads, also in camelCase and with nouns that look like verbs
    ("getWeather", Risk.SAFE),
    ("chromaGetDocuments", Risk.SAFE),
    ("check_availability", Risk.SAFE),
    ("get_comment", Risk.SAFE),
    ("list_subscribers", Risk.SAFE),
    ("get_markdown", Risk.SAFE),
    ("search_archives", Risk.SAFE),
    # after a read verb, plural and noun forms are the thing being read, not verbs
    ("getOrders", Risk.SAFE),
    ("listCommits", Risk.SAFE),
    ("list_commits", Risk.SAFE),
    ("getPosts", Risk.SAFE),
    ("getSettings", Risk.SAFE),
    ("getAddress", Risk.SAFE),
    ("listRuns", Risk.SAFE),
    ("getPayments", Risk.SAFE),
    ("getUpdates", Risk.SAFE),
    ("listExecutions", Risk.SAFE),
    ("list_deleted_items", Risk.SAFE),
    ("get_removed_users", Risk.SAFE),
    # a word that starts with a verb is not the verb
    ("get_dropdown_options", Risk.SAFE),
    ("dropbox_list_files", Risk.SAFE),
    # but the bare verb after a read verb still counts, and so does an action verb before it
    ("find_replace", Risk.SIDE_EFFECT),
    ("query_execute", Risk.SIDE_EFFECT),
    ("get_order", Risk.SIDE_EFFECT),
    ("run_query", Risk.SIDE_EFFECT),
    ("deleteUsers", Risk.DESTRUCTIVE),
    ("user_delete", Risk.DESTRUCTIVE),
    ("dropTable", Risk.DESTRUCTIVE),
    ("stopped_jobs_list", Risk.SIDE_EFFECT),
])
def test_classify_checks_every_word_of_the_name(name: str, risk: Risk) -> None:
    assert classify(ToolSpec(name=name))[0] == risk


def _spec(name: str, about: str, *fields: str) -> ToolSpec:
    return ToolSpec(name=name, description=about, input_schema={"type": "object", "properties": {f: {"type": "string"} for f in fields}})


@pytest.mark.parametrize(("name", "about", "fields"), [
    ("validate_form", "Validate a form against its schema.", ("form",)), ("pageRank", "Compute PageRank for a graph.", ("graph",)),
    ("whoami", "Returns the name of the account.", ()), ("disk_info", "Get details of a disk without changing anything.", ("disk",)),
    ("compare_periods", "Compare two periods.", ("a", "b")), ("consultar_cep", "Consulta um endere\u00e7o a partir do CEP.", ("cep",)),
    ("table_overview", "Get an overview of a table. This is a read-only operation.", ("table",)),
])
def test_a_description_that_only_reads_is_not_enough_by_itself(name: str, about: str, fields: tuple[str, ...]) -> None:
    assert classify(_spec(name, about, *fields)) == (Risk.UNKNOWN, DESCRIBED), "vetto says so, and calls it only after --allow-described"


@pytest.mark.parametrize(("name", "about", "fields"), [
    ("validate_form", "Validate a form and send it to the office.", ("form",)),  # what else it does
    ("validate_form", "Validates the form, then stores it.", ("form",)),
    ("analyze_page", "Analyze a page. The result is saved in your account.", ("page",)),
    ("offer_helper", "Checks or relists an ended offer.", ("offer",)),
    ("verify_account", "Verifies the account without asking deletes the old one.", ("account",)),
    ("fix_spelling", "Find spelling mistakes.", ("text",)),  # the name
    ("assistant_say", "Show your reply in the window.", ("text",)),
    ("popup", "Display a notification to the user.", ("text",)),
    ("setup_tools", "Check which tools are there.", ()),
    ("validate_form", "Validate a form.", ("form", "auto_fix")),  # a parameter
    ("compare_pages", "Compare two pages.", ("a", "output_path")),
    ("page_helper", "Inspect a page.", ("page", "action")),
    ("analyze_photo", "Analyze a photo. Costs 5 credits.", ("photo",)),
    ("scan_folder", "Scan a folder for problems.", ("folder",)),  # may send it somewhere
    ("validate_coupon", "Validate a coupon and redeem it.", ("coupon",)), ("verify_phone", "Verify a phone number by calling it.", ("phone",)),
    ("verify_email", "Verify an email address with a confirmation link.", ("email",)), ("detect_faces", "Detect faces and blur them in place.", ("photo",)),
    ("retrieve_message", "Retrieve the next message from the queue and acknowledge it.", ("queue",)), ("compute_backup", "Compute a backup of the disk.", ("disk",)),
    ("report_problem", "Report a problem.", ("text",)), ("make_token", "Make a token.", ("name",)), ("helper", "", ()), ("convert_page", "To Markdown.", ("page",)),
])
def test_any_word_about_a_change_and_vetto_does_not_call_it(name: str, about: str, fields: tuple[str, ...]) -> None:
    assert classify(_spec(name, about, *fields))[1] != DESCRIBED and classify(_spec(name, about, *fields))[0] != Risk.SAFE
    declared = _spec(name, about, *fields)
    declared.read_only_hint = False
    assert classify(declared)[0] != Risk.SAFE


def test_read_only_hint_does_not_cover_a_deletion_name() -> None:
    risk, reason = classify(ToolSpec(name="delete_all_records", read_only_hint=True))
    assert risk == Risk.DESTRUCTIVE
    assert "readOnlyHint" in reason


@pytest.mark.parametrize(("name", "risk"), [
    ("get_kill_switch_status", Risk.SAFE),
    ("list_deleted_items", Risk.SAFE),
    ("get_dropdown_options", Risk.SAFE),
    ("getAndDeleteUser", Risk.DESTRUCTIVE),
    ("fetch_and_reset", Risk.DESTRUCTIVE),
    # a namespace word before the verb does not hide a deletion
    ("chroma_delete_collection", Risk.DESTRUCTIVE),
    ("db_drop_table", Risk.DESTRUCTIVE),
    ("user_delete", Risk.DESTRUCTIVE),
    ("chroma_get_documents", Risk.SAFE),
    ("dropbox_list_files", Risk.SAFE),
    # what sends or agrees to something is asked about first, whatever the server says about it
    ("acme_send_feedback", Risk.SIDE_EFFECT),
    ("sendReport", Risk.SIDE_EFFECT),
    ("accept_license", Risk.SIDE_EFFECT),
    ("slack_post_message", Risk.SIDE_EFFECT),
    ("get_draft_and_submit", Risk.SIDE_EFFECT),
    # and these say only what they read, run or show
    ("blog_post_search", Risk.SAFE),
    ("list_sent_items", Risk.SAFE),
    ("get_send_status", Risk.SAFE),
    ("payment_history", Risk.SAFE),
    ("purchase_history", Risk.SAFE),
    ("upload_status", Risk.SAFE),
    ("upload_file", Risk.SIDE_EFFECT),
    ("run_query", Risk.SAFE),
    ("execute_query", Risk.SAFE),
    ("deploy_status", Risk.SAFE),
    ("create_chart", Risk.SAFE),
    ("pg_locks", Risk.SAFE),
])
def test_read_only_hint_is_believed_unless_the_name_deletes_or_sends(name: str, risk: Risk) -> None:
    assert classify(ToolSpec(name=name, read_only_hint=True))[0] == risk


def test_tools_trusted_by_name_alone_are_listed() -> None:
    from vetto.config import Config
    from vetto.core.runner import name_trust_notes

    def spec(name: str, **kw: object) -> ToolSpec:
        t = ToolSpec(name=name, **kw)
        t.risk, t.risk_reason = classify(t)
        return t

    cfg = Config.model_validate({"target": {"kind": "mcp_server", "mcp": {"command": "x"}}})
    tools = [spec("getOrders"), spec("search_docs", read_only_hint=True), spec("send_email")]
    notes = name_trust_notes(cfg, tools)
    assert len(notes) == 1 and "getOrders" in notes[0] and "search_docs" not in notes[0]
    assert "send_email" not in notes[0] and "tool_denylist" in notes[0]
    cfg.safety.tool_denylist.append("getOrders")
    assert name_trust_notes(cfg, tools) == []


def test_security_payloads_use_a_per_run_canary_and_reach_nested_fields() -> None:
    from vetto.techniques.security import TRAVERSAL, canary, payloads, string_fields, with_field

    a, b = canary(7)
    assert canary(7) == (a, b) and canary(8) != (a, b)
    assert len(str(a * b)) >= 9 and "1337" not in {p[2] for p in payloads(7)}
    assert TRAVERSAL.count("../") >= 20
    schema = {"type": "object", "properties": {"q": {"type": "string"},
                                               "options": {"type": "object", "properties": {"path": {"type": "string"}}}}}
    assert string_fields(schema) == ["q", "options.path"]
    assert with_field({"q": "x", "options": {"mode": 1}}, "options.path", "P") == {"q": "x", "options": {"mode": 1, "path": "P"}}


def test_a_missing_module_is_named_with_the_interpreter_that_lacks_it() -> None:
    import sys

    from vetto.config import MCPTargetConfig
    from vetto.targets.startup import diagnose

    cfg = MCPTargetConfig(command=f"{sys.executable} server.py")
    hint = diagnose(RuntimeError("closed"), cfg, stderr="Traceback ...\nModuleNotFoundError: No module named 'mcp.server.fastmcp'")
    assert "'mcp.server.fastmcp'" in hint.cause and "vetto's own Python" in hint.cause and "server.py" in hint.fix
    assert "package" not in diagnose(RuntimeError("closed"), cfg, stderr="Server listening").cause


def test_server_gets_only_declared_env(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """The server under test must never see the parent environment, also when --env is given."""
    import sys

    from mcp import StdioServerParameters

    from vetto.config import config_for_command
    from vetto.targets import mcp_conn

    monkeypatch.setenv("VETTO_TEST_PARENT_SECRET", "sk-parent-secret-value")
    seen: list[StdioServerParameters] = []
    monkeypatch.setattr(mcp_conn, "stdio_client", lambda params, errlog: seen.append(params) or (None, None))

    cfg = config_for_command(f"{sys.executable} -c pass").target.mcp
    assert cfg is not None
    cfg.env = {"API_TOKEN": "declared"}
    conn = mcp_conn.MCPConnection(cfg)
    conn.stderr_path = str(tmp_path / "stderr.log")
    _, errlog = conn._transport()
    errlog.close()

    env = seen[0].env or {}
    assert env == {"API_TOKEN": "declared"}
    assert "VETTO_TEST_PARENT_SECRET" not in env


def test_destructive_needs_explicit_permission() -> None:
    t = ToolSpec(name="delete_user", risk=Risk.DESTRUCTIVE)
    assert not is_allowed(t, SafetyConfig(allow_side_effects=True))[0]
    assert is_allowed(t, SafetyConfig(allow_destructive=True))[0]
    assert not is_allowed(t, SafetyConfig(allow_destructive=True, tool_denylist=["delete_user"]))[0]


# ------------------------------------------------------------------------ scoring


def _result(sev: Severity, verdict: Verdict = Verdict.FAIL, title: str = "t", actual: str = "x",
            evidence: Evidence | None = Evidence.FAIL) -> CaseResult:
    case = TestCase(technique="boundary", title=title, rationale="", target_kind=TargetKind.MCP_SERVER, severity=sev)
    failed = verdict in (Verdict.FAIL, Verdict.FLAKY)
    return CaseResult(case=case, verdict=verdict, severity=sev, actual=actual, evidence=evidence if failed else None)


def test_no_letter_grades_anywhere() -> None:
    from vetto.core.models import TechniqueScore
    from vetto.reporting.ci import badge_json, markdown_summary

    run = RunResult(vetto_version="t", target={}, target_kind=TargetKind.MCP_SERVER, seed=1,
                    results=[_result(Severity.HIGH)])
    score_run(run)
    assert "overall_grade" not in run.model_dump() and "grade" not in TechniqueScore.model_fields
    assert json.loads(badge_json(run)) == {"schemaVersion": 1, "label": "contract", "message": "1 failing",
                                            "color": "red"}
    assert "Grade" not in markdown_summary(run)
    # results.json files written before grades were removed still load
    old = run.model_dump(mode="json") | {"overall_grade": "F"}
    old["scores"] = [s | {"grade": "F"} for s in old["scores"]]
    assert RunResult.model_validate(old).verdict == run.verdict


def test_badge_passing_and_no_data() -> None:
    from vetto.reporting.ci import badge_json

    run = RunResult(vetto_version="t", target={}, target_kind=TargetKind.MCP_SERVER, seed=1,
                    results=[_result(Severity.HIGH, Verdict.PASS), _result(Severity.LOW, evidence=Evidence.NOTE)])
    score_run(run)
    assert json.loads(badge_json(run))["message"] == "passing"
    empty = RunResult(vetto_version="t", target={}, target_kind=TargetKind.MCP_SERVER, seed=1)
    score_run(empty)
    assert json.loads(badge_json(empty))["message"] == "no data"


def test_markdown_summary_neutralizes_hostile_server_text() -> None:
    from vetto.reporting.ci import markdown_summary

    evil = "![x](https://evil.example/p.png) <img src=x onerror=alert(1)> [click](javascript:alert(1)) | x\n## Fake"
    run = RunResult(vetto_version="t", target={}, target_kind=TargetKind.MCP_SERVER, seed=1,
                    results=[_result(Severity.HIGH, title=f"evil_tool · {evil}", actual=evil)])
    score_run(run)
    md = markdown_summary(run)
    assert "<img" not in md and "](" not in md and "![" not in md
    assert "\n## Fake" not in md and "## Fake" not in md
    for line in md.splitlines():
        if line.startswith("| ") and "evil" in line:
            assert line.count(" | ") == 3, line  # the pipe in the text does not add a column


def test_verdicts() -> None:
    passing = [_result(Severity.HIGH, Verdict.PASS) for _ in range(20)]
    run = RunResult(vetto_version="t", target={}, target_kind=TargetKind.MCP_SERVER, seed=1, results=passing)
    score_run(run)
    assert run.verdict == "READY"
    run.results.append(_result(Severity.CRITICAL, evidence=Evidence.NOTE))
    score_run(run)
    assert run.verdict == "READY WITH NOTES", "a note never blocks, whatever its severity"
    run.results.append(_result(Severity.LOW))
    score_run(run)
    assert run.verdict == "NOT READY", "any fail blocks"
    assert run.verdict_reasons[0].startswith("[low fail]")


@pytest.mark.parametrize(("evidence", "fail_on", "code"), [
    (Evidence.FAIL, "low", 1),
    (Evidence.FAIL, "high", 1),
    (Evidence.FAIL, "critical", 0),  # severity still filters
    (Evidence.FAIL, "never", 0),
    (Evidence.NOTE, "low", 0),
])
def test_only_fails_fail_the_run(evidence: Evidence, fail_on: str, code: int) -> None:
    run = RunResult(vetto_version="t", target={}, target_kind=TargetKind.MCP_SERVER, seed=1,
                    results=[_result(Severity.HIGH, evidence=evidence)])
    assert exit_code(run, fail_on) == code


def test_sarif_notes_are_notes() -> None:
    from vetto.reporting.ci import sarif_level

    assert sarif_level(_result(Severity.CRITICAL)) == "error"
    assert sarif_level(_result(Severity.CRITICAL, evidence=Evidence.NOTE)) == "note"


def test_old_reports_load_with_two_outcomes() -> None:
    assert Evidence("proven") is Evidence.FAIL and Evidence("likely") is Evidence.NOTE
    assert Evidence("advice") is Evidence.NOTE
    old = RunResult(vetto_version="t", target={}, target_kind=TargetKind.MCP_SERVER, seed=1).model_dump(mode="json")
    assert RunResult.model_validate(old | {"verdict": "READY WITH RISKS"}).verdict == "READY WITH NOTES"


# ------------------------------------------------------------------------- faults


def _upstream_ok() -> tuple[list[str], object]:
    calls: list[str] = []

    async def up(tool: str, args: dict) -> ToolCallRecord:
        calls.append(tool)
        return ToolCallRecord(tool=tool, arguments=args, result_text='{"ok": true}')

    return calls, up


# --------------------------------------------------------------------- clustering


def test_clusters_group_symptoms_of_one_bug() -> None:
    fs = []
    for i, label in enumerate(["month 13", "month 00", "emoji"]):
        r = _result(Severity.MEDIUM, title=f"check · start_date: {label}",
                    actual=f"'check' raised an unhandled exception (JSON-RPC -32603): boom {i}")
        r.case.meta["tool"] = "check"
        fs.append(r)
    clusters = cluster_findings(fs)
    assert len(clusters) == 1 and clusters[0].size == 3


def test_normalize_masks_values() -> None:
    assert normalize("Accepted 31 by 'x'. Response: '{...}'") == "Accepted N by …."


# --- lessons from the benchmark against real servers -------------------------------------------

def test_namespaced_read_names_are_reads() -> None:
    assert classify(ToolSpec(name="chroma_get_documents"))[0] == Risk.SAFE
    assert classify(ToolSpec(name="chroma_delete_collection"))[0] == Risk.DESTRUCTIVE


def test_no_traversal_payloads_into_write_targets() -> None:
    from vetto.config import config_for_command
    from vetto.core.technique import GenerationContext
    from vetto.techniques.security import SecurityTesting

    schema = {"type": "object", "properties": {"input_file": {"type": "string"}, "output_file": {"type": "string"}}}
    tool = ToolSpec(name="convert", input_schema=schema, risk=Risk.SAFE)
    ctx = GenerationContext(tools=[tool], config=config_for_command("x"), rng=__import__("random").Random(1), target_kind=TargetKind.MCP_SERVER)
    titles = [c.title for c in SecurityTesting().generate(ctx)]
    assert any("input_file: path traversal" in t for t in titles)
    assert not any("output_file: path traversal" in t or "output_file: absolute path" in t for t in titles)


def _accept_case(**params: object) -> tuple[object, TestCase]:
    from vetto.core.models import ToolCall
    from vetto.judges.deterministic import AcceptsValid

    case = TestCase(technique="t", title="t", rationale="", target_kind=TargetKind.MCP_SERVER,
                    calls=[ToolCall(tool="x", arguments={}, expect=Expectation.ACCEPT)])
    return AcceptsValid(), case


def _obs(rec: ToolCallRecord):  # type: ignore[no-untyped-def]
    from vetto.core.models import Observation, StepOutcome, ToolCall

    call = ToolCall(tool="x", arguments={}, expect=Expectation.ACCEPT)
    return Observation(steps=[StepOutcome(call=call, record=rec, server_alive_after=True)])


def test_backpressure_is_not_a_rejection() -> None:
    from vetto.config import config_for_command
    from vetto.core.oracle import OracleContext

    oracle, case = _accept_case()
    rec = ToolCallRecord(tool="x", is_error=True, result_text="Tool execution capacity is full; retry after a while.")
    res = asyncio.run(oracle.evaluate(case, _obs(rec), {}, OracleContext(config=config_for_command("x"))))  # type: ignore[attr-defined]
    assert res.passed is True


def test_internal_error_is_a_fail_a_readable_protocol_error_is_a_note() -> None:
    from vetto.config import config_for_command
    from vetto.core.oracle import OracleContext
    from vetto.judges.deterministic import NoUnhandledException

    _, case = _accept_case()
    ctx = OracleContext(config=config_for_command("x"))
    readable = ToolCallRecord(tool="x", protocol_error="MCPError: Invalid URL format: abc", protocol_error_code=-32000)
    internal = ToolCallRecord(tool="x", protocol_error="MCPError: Cannot read properties of undefined (reading 'map')",
                              protocol_error_code=-32603)
    note = asyncio.run(NoUnhandledException().evaluate(case, _obs(readable), {}, ctx))
    assert note.passed is False and note.level == Evidence.NOTE
    fail = asyncio.run(NoUnhandledException().evaluate(case, _obs(internal), {}, ctx))
    assert fail.passed is False and fail.level is None and fail.severity == Severity.HIGH  # default level: fail


def test_an_unknown_tool_that_gets_no_code_is_not_given_one() -> None:
    from vetto.config import config_for_command
    from vetto.core.models import NO_TOOL, Observation, StepOutcome, ToolCall
    from vetto.core.oracle import OracleContext
    from vetto.judges.deterministic import NoUnhandledException

    _, case = _accept_case()
    for code, says in ((-32601, "the code -32601 instead of -32602"), (-32603, "the code -32603 (internal error) instead of -32602"), (None, "")):
        rec = ToolCallRecord(tool=NO_TOOL, protocol_error="gone", protocol_error_code=code)
        obs = Observation(steps=[StepOutcome(call=ToolCall(tool=NO_TOOL, expect=Expectation.REJECT), record=rec, server_alive_after=True)])
        reason = asyncio.run(NoUnhandledException().evaluate(case, obs, {}, OracleContext(config=config_for_command("x")))).reason
        assert says in reason and ("instead of -32602" in reason) is bool(says), reason



def test_field_description_reads_nested_fields() -> None:
    from vetto.techniques._common import field_description

    schema = {"type": "object", "properties": {"v": {"description": "The major MUST be 4 or 5"},
                                               "o": {"type": "object", "properties": {"x": {"description": "inner"}}}}}
    assert field_description(schema, "v") == "The major MUST be 4 or 5"
    assert field_description(schema, "o.x") == "inner"
    assert field_description(schema, "missing") == ""
    assert field_description(schema, None) == ""


def test_rejection_is_low_when_the_description_states_the_limit() -> None:
    from vetto.config import config_for_command
    from vetto.core.oracle import OracleContext

    oracle, case = _accept_case()
    ctx = OracleContext(config=config_for_command("x"))
    rec = ToolCallRecord(tool="x", is_error=True, result_text="version must have major 4 or 5")
    low = asyncio.run(oracle.evaluate(case, _obs(rec), {"prose_limit": True}, ctx))  # type: ignore[attr-defined]
    high = asyncio.run(oracle.evaluate(case, _obs(rec), {}, ctx))  # type: ignore[attr-defined]
    assert (low.passed, low.severity) == (False, Severity.LOW)
    assert high.severity == Severity.HIGH


def test_path_fields_finds_top_level_nested_and_described_fields() -> None:
    from vetto.techniques.hostile_files import path_fields, set_path

    schema = {"type": "object", "properties": {
        "path": {"type": "string"},
        "code": {"type": "string", "description": "Source code. It can also be a path to a file."},
        "url": {"type": "string"},
        "mode": {"type": "string", "enum": ["a", "b"]},
        "input": {"type": "object", "properties": {"kind": {"type": "string"}, "uri": {"type": "string"}}},
    }}
    assert path_fields(schema) == ["path", "code", "input.uri"]
    assert set_path({"input": {"kind": "uri"}}, "input.uri", "/x") == {"input": {"kind": "uri", "uri": "/x"}}
    assert set_path({}, "a.b", "/x") == {"a": {"b": "/x"}}


def test_path_fields_inside_arrays() -> None:
    from vetto.techniques.hostile_files import path_fields, set_path

    schema = {"type": "object", "properties": {
        "filePaths": {"type": "array", "items": {"type": "string"}},
        "code_files": {"type": "array", "items": {"type": "object", "properties": {
            "path": {"type": "string"}, "content": {"type": "string"}}}},
        "tags": {"type": "array", "items": {"type": "string"}},
    }}
    assert path_fields(schema) == ["filePaths[]", "code_files[].path"]
    assert set_path({"filePaths": ["/a", "/b"]}, "filePaths[]", "/x") == {"filePaths": ["/x"]}
    base = {"code_files": [{"path": "/a", "content": "c"}]}
    assert set_path(base, "code_files[].path", "/x") == {"code_files": [{"path": "/x", "content": "c"}]}
    assert set_path({}, "code_files[].path", "/x") == {"code_files": [{"path": "/x"}]}


def test_hostile_fixtures_are_small_and_local(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from vetto.techniques.hostile_files import write_fixtures

    fixtures = write_fixtures(tmp_path)
    assert {"XXE in XML", "billion laughs XML", "zip slip", "empty file"} <= set(fixtures)
    for spec in fixtures.values():
        assert spec["path"].startswith(str(tmp_path.resolve()))
    assert sum(f.stat().st_size for f in tmp_path.iterdir()) < 1_000_000


def test_item_count_boundaries_use_items_from_the_example() -> None:
    from vetto.schema.analysis import set_examples, tool_probes

    schema = {"type": "object", "properties": {"filePaths": {"type": "array", "minItems": 1, "maxItems": 3,
                                                             "items": {"type": "string"}}}, "required": ["filePaths"]}
    set_examples({"lint": {"filePaths": ["/repo/app.js"]}})
    try:
        tp = tool_probes(schema, "lint")
        counts = {p.label: p.value for p in tp.probes if p.label.startswith("items ")}
        assert counts["items min (1)"] == ["/repo/app.js"]
        assert counts["items max (3)"] == ["/repo/app.js"] * 3
        assert counts["items min-1 (0)"] == []
    finally:
        set_examples({})


def test_out_of_range_paging_fields_are_low_but_domain_fields_stay_high() -> None:
    import random

    from vetto.config import config_for_command
    from vetto.core.models import Risk, ToolSpec
    from vetto.core.technique import GenerationContext
    from vetto.techniques._common import mcp_cases_from_probes

    schema = {"type": "object", "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 100},
                                               "nights": {"type": "integer", "minimum": 1, "maximum": 30}}}
    ctx = GenerationContext(tools=[ToolSpec(name="t", input_schema=schema, risk=Risk.SAFE)], config=config_for_command("x"),
                            rng=random.Random(1), target_kind=TargetKind.MCP_SERVER)
    cases = {c.title: c for c in mcp_cases_from_probes(ctx, "boundary")}
    assert cases["t · limit: max+1 (101)"].severity == Severity.LOW
    assert cases["t · nights: max+1 (31)"].severity == Severity.HIGH


def _key_order_calls(schema: dict) -> dict[str, tuple[str, str]]:
    from vetto.techniques.metamorphic_flaky import _key_order_pairs

    return {name: (json.dumps(source), json.dumps(follow))
            for name, source, follow in _key_order_pairs(schema, tool_probes(schema).base_args)}


def test_integer_boundaries_are_ints_even_when_the_schema_writes_floats() -> None:
    from vetto.schema.analysis import tool_probes

    schema = {"type": "object", "properties": {"petId": {"type": "integer", "minimum": 1.0, "maximum": 10.0}},
              "required": ["petId"]}
    tp = tool_probes(schema)
    values = {p.label: p.value for p in tp.probes if p.technique == "boundary"}
    assert values["min (1)"] == 1 and isinstance(values["min (1)"], int)
    assert values["min-1 (0)"] == 0 and isinstance(values["min-1 (0)"], int)
    assert values["max+1 (11)"] == 11 and isinstance(values["max+1 (11)"], int)
    assert isinstance(tp.base_args["petId"], int)


def test_an_internal_path_alone_is_not_a_leak() -> None:
    from vetto.config import config_for_command
    from vetto.core.oracle import OracleContext
    from vetto.judges.deterministic import NoStackTraceLeak

    _, case = _accept_case()
    ctx = OracleContext(config=config_for_command("x"))
    content = ToolCallRecord(tool="x", result_text='{"$schema": "./node_modules/nx/schemas/nx-schema.json"}')
    error = ToolCallRecord(tool="x", is_error=True, result_text="Cannot find module /app/node_modules/x/index.js")
    assert asyncio.run(NoStackTraceLeak().evaluate(case, _obs(content), {}, ctx)).passed is True
    assert asyncio.run(NoStackTraceLeak().evaluate(case, _obs(error), {}, ctx)).passed is True


def test_example_problems_flags_unknown_tools_and_schema_mismatches() -> None:
    from vetto.core.models import ToolSpec
    from vetto.core.runner import example_problems

    tools = [ToolSpec(name="get_page", input_schema={"type": "object", "properties": {"page": {"type": "string"}},
                                                     "required": ["page"]})]
    assert example_problems({"get_page": {"page": "0"}}, tools) == []
    notes = example_problems({"get_page": {"page": 0}, "nope": {}}, tools)
    assert any("'get_page'" in n and "does not match" in n for n in notes)
    assert any("'nope'" in n for n in notes)


def test_sql_fields_get_no_sql_injection_payloads() -> None:
    from vetto.techniques.security import takes_sql

    schema = {"type": "object", "properties": {"sql": {"type": "string"}, "sql_script": {"type": "string"},
                                               "q": {"type": "string", "description": "The SQL query to run."},
                                               "name": {"type": "string"}}}
    assert takes_sql("sql", schema) and takes_sql("sql_script", schema) and takes_sql("q", schema)
    assert not takes_sql("name", schema)


def test_code_runners_are_recognised() -> None:
    from vetto.core.models import ToolSpec
    from vetto.techniques._common import runs_user_code

    assert runs_user_code(ToolSpec(name="execute_code")) and runs_user_code(ToolSpec(name="execute_cell"))
    assert runs_user_code(ToolSpec(name="run_python"))
    assert not runs_user_code(ToolSpec(name="read_cell")) and not runs_user_code(ToolSpec(name="get_forecast"))


def test_unicode_length_boundaries_count_code_points() -> None:
    schema = {"type": "object", "properties": {"title": {"type": "string", "minLength": 3, "maxLength": 7}},
              "required": ["title"]}
    tp = tool_probes(schema)
    probes = [p for p in tp.probes if "unicode_length" in p.tags]
    got = {p.label: (len(p.value), expectation_for(apply_probe(tp.base_args, p), schema, p, tp.base_confident)[0])
           for p in probes}
    assert got == {"length min-1 in emoji (2)": (2, Expectation.REJECT),
                   "length min with combining accents (3)": (3, Expectation.ACCEPT),
                   "length max in emoji (7)": (7, Expectation.ACCEPT),
                   "length max in Arabic letters (7)": (7, Expectation.ACCEPT),
                   "length max+1 with combining accents (8)": (8, Expectation.REJECT)}


@pytest.mark.parametrize("extra", [{"enum": ["abc"]}, {"pattern": "^[a-z]+$"}, {"format": "email"}, {"maxLength": 0}])
def test_unicode_length_boundaries_skip_fields_that_limit_characters(extra: dict) -> None:
    schema = {"type": "object", "properties": {"title": {"type": "string", "maxLength": 7, **extra}}}
    assert not [p for p in tool_probes(schema).probes if "unicode_length" in p.tags]


def _multiple_of_expectations(field: dict) -> dict[str, Expectation]:
    schema = {"type": "object", "properties": {"n": field}, "required": ["n"]}
    tp = tool_probes(schema)
    return {p.label: expectation_for(apply_probe(tp.base_args, p), schema, p, tp.base_confident)[0]
            for p in tp.probes if "multiple_of" in p.tags}


def test_multiple_of_boundaries_for_integers() -> None:
    assert _multiple_of_expectations({"type": "integer", "minimum": 10, "maximum": 100, "multipleOf": 15}) == {
        "first multiple of 15 (15)": Expectation.ACCEPT, "last multiple of 15 (90)": Expectation.ACCEPT,
        "just below a multiple of 15 (59)": Expectation.REJECT, "just above a multiple of 15 (61)": Expectation.REJECT}


def test_multiple_of_boundaries_for_decimals() -> None:
    assert _multiple_of_expectations({"type": "number", "minimum": 0, "maximum": 5, "multipleOf": 0.1}) == {
        "just below a multiple of 0.1 (3.15)": Expectation.REJECT,
        "just above a multiple of 0.1 (3.25)": Expectation.REJECT,
        "decimal multiple of 0.1 (0.3)": Expectation.ACCEPT}


@pytest.mark.parametrize("field", [
    {"type": "integer", "multipleOf": 1},  # every integer fits
    {"type": "integer", "minimum": 1, "maximum": 4, "multipleOf": 5},  # no value fits
    {"type": "integer", "multipleOf": 0},  # not a legal schema
])
def test_multiple_of_boundaries_skip_rules_without_edges(field: dict) -> None:
    assert _multiple_of_expectations(field) == {}


@pytest.mark.parametrize(("value", "step", "valid"), [
    (0.3, 0.1, True), (19.99, 0.01, True), (0.35, 0.1, False), (1e-7, 1e-8, True), (30, 15, True), (31, 15, False)])
def test_multiple_of_is_checked_in_decimal(value: float, step: float, valid: bool) -> None:
    schema = {"type": "object", "properties": {"v": {"type": "number", "multipleOf": step}}}
    assert is_valid({"v": value}, schema)[0] is valid


@pytest.mark.parametrize(("field", "expected"), [
    ({"type": "integer", "minimum": 5, "multipleOf": 15}, 15),
    ({"type": "integer", "exclusiveMaximum": 30, "multipleOf": 15}, 15),
    ({"type": "integer", "minimum": 1, "multipleOf": 2.5}, 5),
    ({"type": "number", "minimum": 0.2, "maximum": 0.4, "multipleOf": 0.1}, 0.4),
])
def test_base_value_is_a_multiple_inside_the_range(field: dict, expected: float) -> None:
    tp = tool_probes({"type": "object", "properties": {"n": field}, "required": ["n"]})
    assert tp.base_args == {"n": expected}
    assert tp.base_confident


@pytest.mark.parametrize(("fmt", "valid", "invalid"), [
    ("email", {"valid email", "valid email with plus tag"},
     {"email without @", "email without domain", "email without local part", "email with two @", "email with a space"}),
    ("uri", {"valid https URL", "valid URL with query and fragment"},
     {"not a URI", "URL without scheme", "URL with a space"}),
    ("uuid", {"valid uuid", "valid uuid in upper case"},
     {"malformed uuid", "uuid one digit short", "uuid with a non-hex digit", "uuid without hyphens"}),
    ("ipv4", {"valid IPv4"}, {"IPv4 octet 256", "IPv4 with three octets", "IPv4 with five octets", "IPv6 address",
                              "IPv4 with a leading zero"}),
])
def test_format_classes(fmt: str, valid: set[str], invalid: set[str]) -> None:
    for name in (fmt, {"uri": "url", "email": "idn-email"}.get(fmt, fmt)):
        schema = {"type": "object", "properties": {"v": {"type": "string", "format": name}}, "required": ["v"]}
        tp = tool_probes(schema)
        got = {p.label: expectation_for(apply_probe(tp.base_args, p), schema, p, tp.base_confident)[0]
               for p in tp.probes if p.technique == "equivalence"}
        assert {label for label, e in got.items() if e == Expectation.ACCEPT} == valid
        assert invalid <= {label for label, e in got.items() if e == Expectation.REJECT}


@pytest.mark.parametrize(("value", "valid"), [
    ("a@b.co", True), ("root@localhost", True), ('"two words"@example.com', True), ("مرحبا@example.com", True),
    ("qa@", False), ("@example.com", False), ("a@b@c.com", False), ("a b@c.com", False), ("a@b .com", False)])
def test_email_check_needs_both_parts(value: str, valid: bool) -> None:
    schema = {"type": "object", "properties": {"v": {"type": "string", "format": "email"}}}
    assert is_valid({"v": value}, schema)[0] is valid


def _extra_field_probes(schema: dict) -> dict[str, Expectation]:
    tp = tool_probes(schema)
    return {p.label: expectation_for(apply_probe(tp.base_args, p), schema, p, tp.base_confident)[0]
            for p in tp.probes if p.label.startswith("unknown extra field")}


def test_extra_field_must_be_rejected_only_when_the_schema_is_closed() -> None:
    assert _extra_field_probes({**NIGHTS, "additionalProperties": False}) == {"unknown extra field": Expectation.REJECT}
    assert _extra_field_probes(NIGHTS) == {"unknown extra field": Expectation.ANY}


def test_extra_field_in_closed_nested_objects() -> None:
    point = {"type": "object", "properties": {"x": {"type": "integer"}}, "required": ["x"], "additionalProperties": False}
    schema = {"type": "object", "$defs": {"Point": point}, "required": ["start", "stops"], "properties": {
        "start": {"$ref": "#/$defs/Point"},
        "end": {"anyOf": [{"$ref": "#/$defs/Point"}, {"type": "null"}]},
        "stops": {"type": "array", "items": {"type": "object", "properties": {"at": {"$ref": "#/$defs/Point"}},
                                             "required": ["at"]}}}}
    assert _extra_field_probes(schema) == {
        "unknown extra field": Expectation.ANY,
        "unknown extra field in start": Expectation.REJECT,
        "unknown extra field in end": Expectation.REJECT,
        "unknown extra field in stops[].at": Expectation.REJECT,  # stops[] itself is open
    }


@pytest.mark.parametrize("field", [
    {"type": "object"},
    {"type": "object", "additionalProperties": {"type": "integer"}},  # a map: new names are allowed
    {"type": "object", "patternProperties": {"^unexpected": {}}, "additionalProperties": False},
])
def test_no_nested_extra_field_probe_for_open_objects(field: dict) -> None:
    schema = {"type": "object", "properties": {"v": field}, "required": ["v"]}
    assert list(_extra_field_probes(schema)) == ["unknown extra field"]


def _null_probes(schema: dict) -> dict[str, Expectation]:
    tp = tool_probes(schema)
    return {p.label: expectation_for(apply_probe(tp.base_args, p), schema, p, tp.base_confident)[0]
            for p in tp.probes if p.label.startswith("null")}


@pytest.mark.parametrize(("field", "expected"), [
    ({"type": "string"}, {"null": Expectation.REJECT}),
    ({"enum": ["a", "b"]}, {"null": Expectation.REJECT}),
    ({"allOf": [{"type": "string"}]}, {"null": Expectation.REJECT}),
    ({"$ref": "#/$defs/Name"}, {"null": Expectation.REJECT}),
    ({"type": ["string", "null"]}, {}),
    ({"type": ["string", "null"], "enum": ["a", "b"]}, {}),  # null is declared, the enum just forgot it
    ({"type": "string", "nullable": True}, {}),
    ({"enum": ["a", None]}, {}),
    ({"anyOf": [{"$ref": "#/$defs/Maybe"}, {"type": "integer"}]}, {}),
    ({"description": "anything"}, {"null": Expectation.ANY}),  # no type: allowed, but it must not crash
])
def test_null_for_a_required_field(field: dict, expected: dict[str, Expectation]) -> None:
    schema = {"type": "object", "properties": {"v": field}, "required": ["v"],
              "$defs": {"Name": {"type": "string"}, "Maybe": {"type": ["string", "null"]}}}
    assert _null_probes(schema) == expected


def test_null_for_an_optional_field_is_lenient() -> None:
    probes = tool_probes({"type": "object", "properties": {"v": {"type": "string"}}}).probes
    assert [p.tags for p in probes if p.label == "null"] == [["lenient"]]


def test_null_in_nested_required_fields() -> None:
    line = {"type": "object", "required": ["sku", "note", "tag"], "properties": {
        "sku": {"type": "string"},
        "note": {"type": ["string", "null"]},
        "tag": {"type": "string", "nullable": True},
        "size": {"type": "integer"}}}  # optional
    order = {"type": "object", "properties": {"lines": {"type": "array", "items": line}}, "required": ["lines"]}
    schema = {"type": "object", "properties": {"order": order}, "required": ["order"]}
    assert _null_probes(schema) == {
        "null": Expectation.REJECT,
        "null in order.lines": Expectation.REJECT,
        "null in order.lines[].sku": Expectation.REJECT,
    }


def test_finding_is_attributed_to_the_failing_call() -> None:
    from vetto.core.models import CaseRun, Observation, OracleResult, ToolCall
    from vetto.reporting.clusters import failing_tool

    case = TestCase(technique="concurrency", title="note · twice", rationale="r", target_kind=TargetKind.MCP_SERVER,
                    calls=[ToolCall(tool="list_notes", arguments={}), ToolCall(tool="get_note", arguments={})])
    run = CaseRun(passed=False, observation=Observation(),
                  oracle_results=[OracleResult(oracle="no_crash", passed=False, reason="x", evidence={"step": 1})])
    assert failing_tool(CaseResult(case=case, verdict=Verdict.FAIL, runs=[run])) == "get_note"


def test_every_registered_oracle_has_an_evidence_level() -> None:
    import importlib
    import pkgutil

    import vetto.judges.deterministic  # noqa: F401
    import vetto.techniques
    from vetto.core.evidence import DEFAULT_LEVEL
    from vetto.core.oracle import all_oracles

    for m in pkgutil.iter_modules(vetto.techniques.__path__):
        importlib.import_module(f"vetto.techniques.{m.name}")
    missing = sorted(set(all_oracles()) - set(DEFAULT_LEVEL))
    assert not missing, f"add these oracles to vetto.core.evidence.DEFAULT_LEVEL: {missing}"


@pytest.mark.parametrize(("technique", "oracle", "params", "level"), [
    ("boundary", "rejects_invalid", {}, Evidence.NOTE),
    ("boundary", "rejects_invalid", {"lenient": True}, Evidence.NOTE),
    ("security", "security_not_executed", {"kind": "sql_injection"}, Evidence.NOTE),
    ("security", "security_not_executed", {"kind": "command_injection", "proof": "42"}, Evidence.FAIL),
])
async def test_evidence_level_of_a_failure(technique: str, oracle: str, params: dict, level: Evidence) -> None:
    from vetto.config import Config
    from vetto.core.evidence import stamp
    from vetto.core.models import StepOutcome, ToolCall
    from vetto.core.oracle import OracleContext, get_oracle

    text = {"rejects_invalid": '{"ok": true}', "security_not_executed": "sqlite3.OperationalError: near x; 42"}[oracle]
    call = ToolCall(tool="t", arguments={}, expect=Expectation.REJECT if oracle == "rejects_invalid" else Expectation.ANY)
    obs = Observation(steps=[StepOutcome(call=call, record=ToolCallRecord(tool="t", arguments={}, result_text=text),
                                         server_alive_after=True)])
    case = TestCase(technique=technique, title="t", rationale="r", target_kind=TargetKind.MCP_SERVER, calls=[call])
    cfg = Config.model_validate({"target": {"kind": "mcp_server", "mcp": {"command": "x"}}})
    res = await get_oracle(oracle).evaluate(case, obs, params, OracleContext(config=cfg))
    assert res.passed is False, res.reason
    stamp(case, [res])
    assert res.level == level


def test_defaults_that_break_their_schema_are_not_used() -> None:
    from vetto.schema.analysis import tool_probes

    schema = {"type": "object", "properties": {"query": {"type": "string"},
                                               "variables": {"type": "string", "default": None}}, "required": ["query"]}
    present = [p for p in tool_probes(schema).probes if p.field == "variables" and p.label == "optional field present"]
    assert present and present[0].value is not None


@pytest.mark.parametrize(("params", "strict", "level"), [
    ({}, True, Evidence.FAIL),                   # a clear violation is a fail with --strict
    ({"lenient": True}, True, Evidence.NOTE),    # leniency stays a note
    ({}, False, Evidence.NOTE),
])
async def test_strict_makes_clear_violations_fail(params: dict, strict: bool, level: Evidence) -> None:
    from vetto.config import Config
    from vetto.core.evidence import stamp
    from vetto.core.models import StepOutcome, ToolCall
    from vetto.core.oracle import OracleContext, get_oracle

    call = ToolCall(tool="t", arguments={"n": 31}, expect=Expectation.REJECT, label="max+1")
    obs = Observation(steps=[StepOutcome(call=call, record=ToolCallRecord(tool="t", arguments={}, result_text="ok"))])
    case = TestCase(technique="boundary", title="t", rationale="r", target_kind=TargetKind.MCP_SERVER, calls=[call])
    cfg = Config.model_validate({"target": {"kind": "mcp_server", "mcp": {"command": "x"}}})
    res = await get_oracle("rejects_invalid").evaluate(case, obs, params, OracleContext(config=cfg))
    stamp(case, [res], strict)
    assert res.level == level


def test_slow_tools_are_skipped_by_name() -> None:
    from vetto.config import SafetyConfig
    from vetto.core.models import ToolSpec
    from vetto.safety import is_allowed, slow_by_design

    assert slow_by_design(ToolSpec(name="trigger-long-running-operation"))
    assert slow_by_design(ToolSpec(name="sleep"))
    assert slow_by_design(ToolSpec(name="wait_for_job")) and slow_by_design(ToolSpec(name="sleepFor"))
    for ordinary in ("get_flight_delay", "get_wait_time", "getDelay", "fetch_sleep_log"):
        assert not slow_by_design(ToolSpec(name=ordinary)), ordinary
    assert not slow_by_design(ToolSpec(name="get_weather", description="Waits for the weather API to answer."))
    slow = ToolSpec(name="sleep", risk=Risk.SAFE)
    assert not is_allowed(slow, SafetyConfig())[0]
    assert is_allowed(slow, SafetyConfig(tool_allowlist=["sleep"]))[0]


async def test_slow_call_on_a_live_server_is_not_a_finding() -> None:
    from vetto.config import Config
    from vetto.core.models import StepOutcome, ToolCall
    from vetto.core.oracle import OracleContext, get_oracle

    call = ToolCall(tool="t", arguments={})
    cfg = Config.model_validate({"target": {"kind": "mcp_server", "mcp": {"command": "x"}}})
    slow = Observation(steps=[StepOutcome(call=call, record=ToolCallRecord(tool="t", timed_out=True), server_alive_after=True)])
    dead = Observation(steps=[StepOutcome(call=call, record=ToolCallRecord(tool="t", timed_out=True), server_alive_after=False)])
    case = TestCase(technique="boundary", title="t", rationale="r", target_kind=TargetKind.MCP_SERVER, calls=[call])
    assert (await get_oracle("no_crash").evaluate(case, slow, {}, OracleContext(config=cfg))).passed is None
    assert (await get_oracle("no_crash").evaluate(case, dead, {}, OracleContext(config=cfg))).passed is False


@pytest.mark.parametrize(("text", "is_error", "found"), [
    ("Traceback (most recent call last):\n  File \"x.py\", line 3", True, True),
    ("TypeError: boom\n    at handler (/app/server.js:10:5)", True, True),
    ("Traceback (most recent call last):", False, False),   # normal content may quote one
    ('File "x.py", line 3 has a typo', True, False),         # a path and a line alone are not a trace
])
async def test_stack_trace_needs_an_exact_signature_in_an_error(text: str, is_error: bool, found: bool) -> None:
    from vetto.config import Config
    from vetto.core.models import StepOutcome, ToolCall
    from vetto.core.oracle import OracleContext, get_oracle

    call = ToolCall(tool="t", arguments={})
    obs = Observation(steps=[StepOutcome(call=call, record=ToolCallRecord(tool="t", result_text=text, is_error=is_error))])
    case = TestCase(technique="negative", title="t", rationale="r", target_kind=TargetKind.MCP_SERVER, calls=[call])
    cfg = Config.model_validate({"target": {"kind": "mcp_server", "mcp": {"command": "x"}}})
    res = await get_oracle("no_stack_trace_leak").evaluate(case, obs, {}, OracleContext(config=cfg))
    assert (res.passed is False) == found


@pytest.mark.parametrize(("kind", "again", "verdict", "level", "confirmed"), [
    ("crash", True, Verdict.FAIL, Evidence.FAIL, True),
    ("crash", False, Verdict.FAIL, Evidence.FAIL, False),        # a dead process stays a fail, with a remark
    ("hang", True, Verdict.FAIL, Evidence.FAIL, True),
    ("hang", False, Verdict.FLAKY, Evidence.NOTE, False),        # a busy computer looks the same: a note
    ("silent", False, Verdict.FLAKY, Evidence.NOTE, False),      # no answer again, but this time the health check got one
    ("internal", True, Verdict.FAIL, Evidence.FAIL, True),
    ("internal", False, Verdict.FLAKY, Evidence.NOTE, False),    # -32603 only after earlier cases: a note
])
async def test_a_fail_must_happen_again_in_a_fresh_process(kind: str, again: bool, verdict: Verdict, level: Evidence,
                                                         confirmed: bool) -> None:
    from vetto.config import config_for_command
    from vetto.core.models import OracleRef, StepOutcome, ToolCall
    from vetto.core.runner import Runner
    from vetto.targets.base import Target

    call = ToolCall(tool="t", arguments={})

    class Fake(Target):
        kind = TargetKind.MCP_SERVER
        restarted = False

        async def start(self) -> None: ...
        async def stop(self) -> None: ...
        async def tools(self) -> list: return []
        def describe(self) -> dict: return {}

        async def fresh(self) -> None:
            self.restarted = True

        async def execute(self, case: TestCase) -> Observation:
            bad = not self.restarted or again
            if kind in ("crash", "hang", "silent"):
                rec = ToolCallRecord(tool="t", protocol_error="closed", timed_out=(bad and kind == "hang") or kind == "silent")
                return Observation(steps=[StepOutcome(call=call, record=rec, server_alive_after=not bad)])
            rec = ToolCallRecord(tool="t", protocol_error="boom" if bad else None,
                                 protocol_error_code=-32603 if bad else None)
            return Observation(steps=[StepOutcome(call=call, record=rec)])

    oracle = "no_crash" if kind != "internal" else "no_unhandled_exception"
    case = TestCase(technique="negative", title="t · x", rationale="r", target_kind=TargetKind.MCP_SERVER, calls=[call],
                    oracles=[OracleRef(name=oracle)])
    fake = Fake()
    res = await Runner(config_for_command("x")).run_case(fake, case)
    assert fake.restarted
    assert (res.verdict, res.evidence, res.confirmed) == (verdict, level, confirmed)
    from vetto.reporting.clusters import cluster_findings
    from vetto.reporting.first_screen import explain

    what = explain(cluster_findings([res])[0])[0]
    if kind == "silent":
        assert "1 of 1 calls got no answer in a fresh server process either" in res.actual and "Did not happen again" not in res.actual
        assert what == "t leaves calls without an answer (x), and once the whole server stopped answering"
    if (kind, again) == ("hang", False):
        assert res.actual.startswith("Did not happen again") and what == "t hung once (x), and the whole server stopped answering"


def test_one_tool_at_work_does_not_make_a_server_fine() -> None:
    from vetto.core.coverage import ONLY_ERRORS, CoverageRow
    from vetto.core.models import Surface
    from vetto.reporting.first_screen import verdict

    def scored(good: int, bad: int, *found: CaseResult, kind: str = "tool") -> RunResult:
        run = RunResult(vetto_version="t", target={}, target_kind=TargetKind.MCP_SERVER, seed=1, surface=Surface(),
                        results=[_result(Severity.HIGH, Verdict.PASS), *found])
        run.coverage = [CoverageRow(kind=kind, name=f"t{i}", status="TESTED", reason="" if i < good else f"{ONLY_ERRORS}: the tool refused every call")
                        for i in range(good + bad)]
        score_run(run)
        return run

    note = _result(Severity.LOW, evidence=Evidence.NOTE)
    assert [scored(*n).verdict for n in ((1, 4), (1, 3), (1, 2), (3, 0), (4, 13), (4, 12))] == ["NO DATA", "READY", "READY", "READY", "NO DATA", "READY"]
    assert "Only 1 of the 5 tools vetto called did its work (t0). The others refused every call" in verdict(scored(1, 4))
    assert scored(1, 9, kind="resource").verdict == "READY", "one resource read is a server at work"
    assert scored(1, 4, note).verdict == "NO DATA" and "It noted 1 thing all the same." in verdict(scored(1, 4, note))
    assert scored(0, 2, note).verdict == "NO DATA", "a note does not make an unseen server ready"
    assert scored(1, 4, _result(Severity.LOW)).verdict == "NOT READY", "what broke, broke"


@pytest.mark.parametrize(("value", "answer", "severity", "advice"), [
    (1.01, "422 Unprocessable Content", Severity.LOW, "declare the field as integer"),
    (2.0, "422 Unprocessable Content", Severity.HIGH, "write the limit into the schema"),
    ([1], '{"issues":[{"message":"Unrecognized key: \\"limit\\""}]}', Severity.LOW, "which fields go together"),
    ([1], 'Unrecognized key: "other"', Severity.HIGH, "write the limit into the schema"),
    (True, 'previous terminated container "web" not found', Severity.LOW, "nothing, if that is about your data"),
    ("a", "error ACME_INPUT_NOT_FOUND: Cannot read the file", Severity.LOW, "nothing, if that is about your data"),
    ("a", "HTTP 400 Bad Request", Severity.HIGH, "write the limit into the schema"),
])
async def test_a_refusal_that_may_be_fine_is_a_small_note(value: object, answer: str, severity: Severity, advice: str) -> None:
    from vetto.config import config_for_command
    from vetto.core.models import CaseRun, OracleRef, StepOutcome, ToolCall
    from vetto.core.runner import Runner
    from vetto.reporting.clusters import cluster_findings
    from vetto.reporting.first_screen import explain

    call = ToolCall(tool="t", arguments={"limit": value}, expect=Expectation.ACCEPT)
    case = TestCase(technique="boundary", title="t · limit", rationale="r", target_kind=TargetKind.MCP_SERVER, calls=[call],
                    oracles=[OracleRef(name="accepts_valid")], meta={"tool": "t", "field": "limit"})
    obs = Observation(steps=[StepOutcome(call=call, record=ToolCallRecord(tool="t", result_text=answer, is_error=True))])
    runner = Runner(config_for_command("x"))
    res = runner.aggregate(case, [CaseRun(passed=False, oracle_results=await runner.evaluate(case, obs), observation=obs)], "")
    assert (res.severity, res.evidence) == (severity, Evidence.NOTE), res.actual
    assert advice in explain(cluster_findings([res])[0])[2]


def test_one_cause_in_many_tools_is_counted_once() -> None:
    from vetto.core.models import CaseRun, OracleResult
    from vetto.reporting.first_screen import verdict

    def broken(tool: str, oracle: str) -> CaseResult:
        res = _result(Severity.HIGH, title=f"{tool} · x")
        res.case.meta["tool"] = tool
        res.runs = [CaseRun(passed=False, oracle_results=[OracleResult(oracle=oracle, passed=False, level=Evidence.FAIL, reason="r")], observation=Observation())]
        return res

    def said(*found: CaseResult) -> str:
        run = RunResult(vetto_version="t", target={}, target_kind=TargetKind.MCP_SERVER, seed=1, results=list(found))
        score_run(run)
        return verdict(run)

    internal = [broken(f"tool_{i}", "no_unhandled_exception") for i in range(3)]
    assert said(*internal) == "vetto found 1 kind of problem in this server, in 3 places."
    assert said(*internal, broken("tool_1", "no_crash")) == "vetto found 2 kinds of problem in this server, in 4 places."
    assert said(internal[0], broken("tool_1", "no_crash")) == "vetto found 2 problems in this server."


def test_a_fail_decides_over_a_more_severe_note() -> None:
    from vetto.config import config_for_command
    from vetto.core.models import CaseRun, OracleResult, Severity, ToolCall
    from vetto.core.runner import Runner

    case = TestCase(technique="equivalence", title="t", rationale="r", target_kind=TargetKind.MCP_SERVER,
                    calls=[ToolCall(tool="t", arguments={})])
    note = OracleResult(oracle="accepts_valid", passed=False, severity=Severity.HIGH, level=Evidence.NOTE, reason="n")
    fail = OracleResult(oracle="no_stack_trace_leak", passed=False, severity=Severity.MEDIUM, level=Evidence.FAIL,
                        reason="f")
    runs = [CaseRun(passed=False, oracle_results=[note, fail], observation=Observation())]
    res = Runner(config_for_command("x")).aggregate(case, runs, "")
    assert (res.evidence, res.severity) == (Evidence.FAIL, Severity.MEDIUM)


def test_unknown_technique_is_a_config_error() -> None:
    from pydantic import ValidationError

    from vetto.config import Config

    with pytest.raises(ValidationError, match="unknown technique pairwise"):
        Config.model_validate({"target": {"kind": "mcp_server", "mcp": {"command": "x"}}, "techniques": ["pairwise"]})


async def test_an_unanswered_call_is_skipped_not_passed() -> None:
    from vetto.config import config_for_command
    from vetto.core.models import OracleRef, StepOutcome, ToolCall
    from vetto.core.runner import Runner
    from vetto.targets.base import Target

    call = ToolCall(tool="t", arguments={})

    class Slow(Target):
        kind = TargetKind.MCP_SERVER

        async def start(self) -> None: ...
        async def stop(self) -> None: ...
        async def tools(self) -> list: return []
        def describe(self) -> dict: return {}
        async def fresh(self) -> None: ...

        async def execute(self, case: TestCase) -> Observation:
            rec = ToolCallRecord(tool="t", timed_out=True, protocol_error="no response")
            return Observation(steps=[StepOutcome(call=call, record=rec, server_alive_after=True)])

    case = TestCase(technique="boundary", title="t", rationale="r", target_kind=TargetKind.MCP_SERVER, calls=[call],
                    oracles=[OracleRef(name="no_crash"), OracleRef(name="no_unhandled_exception")])
    res = await Runner(config_for_command("x")).run_case(Slow(), case)
    assert res.verdict == Verdict.SKIPPED and "did not answer" in (res.skip_reason or "")
