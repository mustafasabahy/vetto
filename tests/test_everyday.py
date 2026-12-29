"""What twenty widely used servers taught vetto: no fail for a habit that is meant, no "no problems" when nothing was seen
at work, and one real value or one key as the next step. The server is fixtures/buggy_servers/everyday.py.
"""

from __future__ import annotations

import asyncio
import functools
from pathlib import Path

import pytest

from tests.conftest import RAW_MESSAGES, SERVERS, run, run_all, server_cmd, server_config
from tests.easy import Computer
from vetto.config import config_for_command
from vetto.core.models import (
    Evidence,
    ListWalk,
    Observation,
    Risk,
    RunResult,
    Severity,
    Surface,
    TargetKind,
    TestCase,
    ToolCallRecord,
    ToolSpec,
)
from vetto.core.oracle import OracleContext, get_oracle
from vetto.core.runner import Runner, fill_values
from vetto.core.scoring import exit_code
from vetto.core.toolspec import complains, lacks_something, says_failed, says_refused, wants_key
from vetto.reporting.ci import badge_json, markdown_summary
from vetto.reporting.clusters import cluster_findings
from vetto.reporting.first_screen import explain, first_screen
from vetto.targets.startup import StartFailure, diagnose
from vetto.techniques.security import opens_any_file, works_it_out

F, N = Evidence.FAIL, Evidence.NOTE
KINDS = ("workbooks", "no_key", "any_file", "wrong_code", "no_list", "writes_only", "one_folder", "joined", "no_browser", "unclear", "says_so",
         "log", "unmarked", "one_works", "offline", "in_words", "other_code", "thinker", "thinker believed", "workbooks with a value")


@functools.cache
def scans() -> dict[str, RunResult]:
    configs = [server_config(f"everyday {k.split()[0]}") for k in KINDS]
    for cfg in configs:
        cfg.techniques = [t for t in cfg.techniques if t != "hostile_files"]  # those are real files, which "workbooks" lacks
    configs[KINDS.index("thinker believed")].safety.allow_described = True
    configs[-1].values = {"path": str(SERVERS / "everyday.py"), "pth": "x"}
    return dict(zip(KINDS, run_all(configs), strict=True))


def screen(kind: str) -> str:
    return " ".join(" ".join(line for line, _ in first_screen(scans()[kind], "vetto scan 'x'")).split())


def test_a_file_reader_that_names_no_folder_is_a_note_and_one_that_leaves_its_folder_a_fail() -> None:
    for kind, levels in (("any_file", {N}), ("one_folder", {F}), ("joined", {F})):
        found = [r for r in scans()[kind].findings() if "etc/passwd" in r.case.title]
        assert found and {r.evidence for r in found} == levels, (kind, [(r.case.title, r.evidence, r.actual) for r in found])
        assert exit_code(scans()[kind]) == (1 if F in levels else 0)
    assert "read_file reads any file on the computer: it returned /etc/passwd" in screen("any_file")
    assert "reads files outside its folder" in screen("joined")


@pytest.mark.parametrize(("name", "about", "field", "is_open"), [
    ("read_file", "Read a file. Only works within allowed directories.", "path", True), ("get_file_info", "", "file_path", True),
    ("read_file", "Reads a file in the project folder.", "path", False), ("read_file", "Path relative to the repository.", "path", False),
    ("load_note", "Loads a note.", "path", False), ("read_file", "Reads a file.", "name", False), ("convert_document", "To Markdown.", "filePath", True),
    ("sftp-download", "Copies a file from the other computer.", "remotePath", True),
])
def test_which_tools_open_any_file(name: str, about: str, field: str, is_open: bool) -> None:
    tool = ToolSpec(name=name, description=about, input_schema={"type": "object", "properties": {field: {"type": "string"}}})
    assert opens_any_file(tool, field) is is_open


def test_the_extra_call_changes_no_case_id() -> None:
    """The id is that of version 0.2, so a finding that somebody accepted stays accepted."""
    case = next(r.case for r in scans()["joined"].results if "path traversal ../etc/passwd" in r.case.title)
    assert len(case.calls or []) == 2
    assert case.id == case.model_copy(update={"calls": (case.calls or [])[1:]}).id


def test_the_wrong_code_for_an_unknown_tool_is_a_note() -> None:
    run = scans()["wrong_code"]
    assert [(r.case.title, r.evidence) for r in run.findings()] == [("unknown tool name", N)]
    assert "gets the wrong error code: -32603 instead of -32602" in screen("wrong_code") and "nonexistent_tool breaks" not in screen("wrong_code")


def test_the_report_names_the_code_that_the_server_sent() -> None:
    assert [(r.case.title, r.evidence) for r in scans()["other_code"].findings()] == [("unknown tool name", N)]
    assert "gets the wrong error code: -32601 instead of -32602 Why: -32601 says that the server does not know" in screen("other_code")
    assert "-32603" not in screen("other_code") and "refused with the code -32601 instead of -32602" in scans()["other_code"].findings()[0].actual


def test_a_failure_that_only_the_data_tells_is_no_work_done() -> None:
    """{"success": false} without isError, for each valid call: vetto said READY WITH NOTES and "Nothing broke" about it."""
    run = scans()["offline"]
    assert run.verdict == "NO DATA" and exit_code(run) == 0, run.verdict_reasons
    assert "None of the 2 tools vetto called did its work" in screen("offline") and "could not resolve host: pages.invalid" in screen("offline")
    rows = {r.name: r for r in run.coverage if r.kind in ("tool", "resource")}
    assert rows["list_pages"].reason.startswith("error handling only") and rows["get_page"].reason.startswith("error handling only")
    assert not rows["pages://help"].reason, "the resource did its work"


def test_a_failure_that_valid_input_gets_too_is_no_refusal_of_wrong_input() -> None:
    run = scans()["offline"]
    found = [r for r in run.findings() if r.case.meta.get("tool") in ("list_pages", "get_page")]
    assert found and {r.evidence for r in found} == {N} and all("Valid input gets the same answer" in r.actual for r in found), [r.actual for r in found]
    assert "says that a call failed, but does not mark the answer as an error" in screen("offline") and "refuses wrong input" not in screen("offline")
    must = [o for r in run.results for x in r.runs for o in x.oracle_results if o.oracle == "accepts_valid"]
    assert must and all(o.passed is None for o in must), "nothing is claimed about what a tool must accept that never worked"


def test_nothing_seen_at_work_is_never_called_fine() -> None:
    for kind, says in (("workbooks", "Every call was refused (2 of 2 tried)"), ("no_list", "lists no tool, no resource and no prompt"),
                       ("no_key", "Every call was refused (1 of 1 tried)"), ("writes_only", "every tool may change data"),
                       ("no_browser", "Install one with: npx install-browser"), ("unclear", "cannot tell whether a tool here only reads")):
        run = scans()[kind]
        assert run.verdict == "NO DATA" and exit_code(run) == 0, (kind, run.verdict, run.verdict_reasons)
        assert f"vetto could not really test this server. {run.verdict_reasons[0][:40]}" in screen(kind) and says in screen(kind), screen(kind)
        assert "found no problems" not in screen(kind) and '"no data"' in badge_json(run)
        assert "could not really test this server. " in markdown_summary(run).splitlines()[2]
    assert "must be absolute" in screen("workbooks"), "in the server's own words"
    assert scans()["wrong_code"].verdict == "READY WITH NOTES"


def test_one_tool_of_five_at_work_is_not_called_fine() -> None:
    run = scans()["one_works"]
    assert run.verdict == "NO DATA" and exit_code(run) == 0, run.verdict_reasons
    assert "Only 1 of the 5 tools vetto called did its work (list_pages). The others refused every call" in screen("one_works")
    assert 'Most often: "Log in first: acme login".' in screen("one_works")


def test_a_tool_that_sends_or_accepts_is_not_called_because_it_says_that_it_only_reads() -> None:
    run = scans()["one_works"]
    called = {st.call.tool for r in run.results for x in r.runs for st in x.observation.steps}
    assert "list_pages" in called and not called & {"send_feedback", "accept_terms"}, called
    rows = {r.name: r for r in run.coverage}
    assert rows["send_feedback"].status == rows["accept_terms"].status == "SKIPPED"
    assert "although it declares readOnlyHint=true" in rows["send_feedback"].detail + rows["send_feedback"].reason


def test_the_next_step_is_one_real_value_or_a_key() -> None:
    assert "2 tools may work with a real 'path': vetto scan 'x' --example path=<a real one>" in screen("workbooks")
    assert "It wants a key. Pass one on from your shell: vetto scan 'x' --env NAME_OF_THE_KEY" in screen("no_key")
    assert "--example" not in screen("no_browser"), "a path is not what is missing"
    assert "If convert_to_markdown only reads: vetto scan 'x' --allow-tool convert_to_markdown" in screen("unclear")
    assert "--allow-side-effects" in screen("writes_only") and "--allow-tool" not in screen("writes_only")
    assert "--example" not in screen("any_file") and "--env" not in screen("any_file")


def test_one_value_serves_every_tool_that_takes_it() -> None:
    run = scans()["workbooks with a value"]
    assert run.verdict == "READY", run.verdict_reasons
    assert "The example for 'path' is used by describe_workbook, read_range." in run.notes
    assert any("Nothing in this server has a parameter called 'pth'" in n for n in run.notes)


def test_a_value_gets_the_type_the_tool_wants() -> None:
    cfg = config_for_command("python server.py")
    cfg.values, cfg.examples = {"id": "7", "path": "7"}, {"b": {"id": 9}}
    tools = [ToolSpec(name=n, risk=Risk.SAFE, input_schema={"type": "object", "properties": {"id": {"type": t}, "path": {"type": "string"}}})
             for n, t in (("a", "integer"), ("b", "integer"), ("c", "string"))]
    fill_values(cfg, tools)
    assert cfg.examples == {"a": {"id": 7, "path": "7"}, "b": {"id": 9, "path": "7"}, "c": {"id": "7", "path": "7"}}


def test_a_field_that_is_ignored_out_loud_is_no_finding() -> None:
    assert scans()["says_so"].findings() == []
    silent = [r.case.title for r in scans()["wrong_code"].results if "unknown extra field" in r.case.title]
    assert silent, "the check is there"


def test_a_refusal_that_only_words_tell_is_a_note_of_its_own() -> None:
    run = scans()["unmarked"]
    found = run.findings()
    assert found and {r.evidence for r in found} == {N} and all("has no isError: true" in r.actual for r in found), [(r.case.title, r.actual) for r in found]
    assert "list_pages refuses wrong input, but does not mark the answer as an error" in screen("unmarked") and "accepts input" not in screen("unmarked")
    assert exit_code(run) == 0
    assert scans()["log"].findings() == [], "a good answer may start with the word Error"


@pytest.mark.parametrize(("text", "refused"), [
    ("Error: limit is too large", True), ("\u274c Error: no such city", True), ("Validation error: nights must be 1 to 30", True), ("Invalid arguments: x", True),
    ("Error executing tool list_pages: 1 validation error", True), ("Failed: x", True),
    ('{"error": "bad limit"}', True), ('{"success": false, "message": "no"}', True), ('{"status": "error"}', True), ('{"error": null, "rows": []}', False),
    ("Error handling in Go: a guide", False), ("Invalidated 3 keys", False), ("ok", False), ("", False), ('{"errors": 0}', False), ("{", False),
    ("No results. Error: x", False), ('[{"error": "a line of a log"}]', False),
])
def test_which_answers_say_no(text: str, refused: bool) -> None:
    assert says_refused(text) is refused
    assert says_failed(text) is (refused and text.startswith("{")), "words alone may be a line of a log"


@pytest.mark.parametrize(("text", "failed"), [
    ("Error: fetch failed", True), ("\u274c Unable to list pages. getaddrinfo ENOTFOUND pages.example", True),
    ("Error getting the scene: Could not connect to the app at localhost:9000. Is it running?", True),
    ("Error: No access, refresh token, API key or refresh handler callback is set.", True), ("Failed to read the board: ACME_TOKEN is not set", True),
    ("Error: no such page", False), ("Error handling when a fetch failed: a guide " + "x" * 1500, False), ("3 lines. Error: fetch failed", False),
    ("The last build says: fetch failed", False), ("Unable to find a page about dogs", False),
])
def test_an_error_as_plain_text_about_something_missing_is_no_good_answer(text: str, failed: bool) -> None:
    assert says_failed(text) is failed


def test_a_value_never_reaches_a_tool_that_may_write() -> None:
    """--example path=my-real-file.xlsx with --allow-side-effects must not let save_file write over it."""
    fields = {"type": "object", "properties": {"path": {"type": "string"}}}
    tools = [ToolSpec(name=n, input_schema=fields, risk=r) for n, r in (
        ("read_file", Risk.SAFE), ("save_file", Risk.SIDE_EFFECT), ("delete_file", Risk.DESTRUCTIVE), ("convert", Risk.UNKNOWN), ("allowed", Risk.UNKNOWN))]
    cfg = config_for_command("python server.py")
    cfg.values, cfg.safety.allow_side_effects, cfg.safety.allow_destructive, cfg.safety.tool_allowlist = {"path": "real.xlsx"}, True, True, ["allowed"]
    assert fill_values(cfg, tools) == ["The example for 'path' is used by read_file, allowed."]
    assert set(cfg.examples) == {"read_file", "allowed"}
    cfg.examples = {}
    assert "Only tools that may write" in fill_values(cfg, tools[1:3])[0] and not cfg.examples


def test_a_missing_key_is_not_silent_acceptance() -> None:
    assert scans()["no_key"].findings() == [], "one 401 for every value says nothing about the values"


@pytest.mark.parametrize(("text", "wants"), [
    ('{"status":401,"object":"error","code":"unauthorized"}', True), ("Error: API key is required", True), ("Unauthorized", True),
    ("Missing access token", True), ("Failed to list projects: 401 Unauthorized", True), ('{"error":{"message":"Invalid API key provided"}}', True),
    ("Error executing tool x: No credentials", True), ("You are not authenticated. Run login first.", True),
    ('{"results":[{"title":"Fix 401 errors"}]}', False), ("Room 401 is free", False), ("Error: city not found", False),
    ("The user is unauthorized users list", False), ('{"status":200,"token":"abc"}', False), ("Unauthorized " * 200, False),
])
def test_which_answers_want_a_key(text: str, wants: bool) -> None:
    assert wants_key(ToolCallRecord(tool="x", arguments={}, result_text=text)) is wants


@pytest.mark.parametrize(("printed", "cause", "shown"), [
    ("\x1b[31mERROR\x1b[39m [11:11]: \x1b[36mACME_ACCESS_TOKEN environment variable is not set\x1b[39m\n\x1b[32mINFO\x1b[39m Either set ACME_ACCESS_TOKEN or use OAuth\n",
     "ACME_ACCESS_TOKEN is not set", "ERROR [11:11]: ACME_ACCESS_TOKEN"),
    ("Traceback (most recent call last):\n  File \"x.py\", line 6, in main\nValueError: Error: No database URL provided. Please specify via 'DATABASE_URI' environment variable.\n",
     "DATABASE_URI is not set", "No database URL"),
    ("ERROR: A connection string is required.\nPlease give it in one of these ways:\n" + "\n".join(f"  - kind{i}: x://{i}" for i in range(20)),
     'Its last words: "A connection string is required."', "ERROR: A connection string is required."),
    ("ERROR: A connection string is required.\n\n1. As a flag\n5. In a file\n\nExample formats:\n" + "\n".join(f"  - kind{i}: x://{i}" for i in range(20)),
     'Its last words: "A connection string is required."', "ERROR: A connection string is required."),
    ("ERROR ACME_KEY not set, using the default\nINFO server stopped\n", "vetto cannot tell why", "INFO server stopped"),
    # the last words of real servers, with other names
    ("Error: No API key. Set ACME_API_KEY or use --key=<your-key>\n", "ACME_API_KEY is not set", "No API key"),
    ("Error: An Acme API key is required via --api-key, ACME_API_KEY, --api-key-file, or ACME_API_KEY_FILE.\nInvalid configuration\n",
     "says that ACME_API_KEY is not set", "Invalid configuration"),
    ('{"message":"Fatal error when starting","level":"error","data":{"message":"The environment variable SERVER is not set","stack":"Error: x\\n at y"}}\n',
     "says that SERVER is not set", "Fatal error when starting"),
    ('{"message":"The environment variable SERVER is not set","level":"info"}\n', "vetto cannot tell why", "SERVER"),
    ('{"level":30,"msg":"CACHE_DIR is not set"}\n', "vetto cannot tell why", "CACHE_DIR"),
    ('{"level":60,"msg":"ACME_URL is not set"}\n', "says that ACME_URL is not set", "ACME_URL"),
    ('ZodError: [\n  {\n    "code": "invalid_type",\n    "path": [\n      "ACME_URL"\n    ],\n    "message": "Invalid input: expected string, received undefined"\n  }\n]\n'
     "    at f (x:1)\n\nNode.js v24.1.0\n", "says that ACME_URL is not set", "ACME_URL"),
    ("[ERROR:acme] Authorization Error: No valid authorization token found\n[ERROR:acme] Recommended actions:\n[ERROR:acme] 1. Run acme init\n"
     "[ERROR:acme] 2. Use acme session\n", "wants you to log in first", "1. Run acme init"),
    ('{"text": "ERROR ACME_ORG and ACME_ID must be set in environment variables\\n", "record": {}}\n  + Exception Group Traceback (most recent call last):\n'
     '  |   File "/x.py", line 12, in <module>\n  +-+---------------- 1 ----------------\n    | Traceback (most recent call last):\n'
     '    |   File "/y.py", line 63, in f\n    |     sys.exit(1)\n    | SystemExit: 1\n    +------------------------------------\n',
     "says that ACME_ORG and ACME_ID are not set", "ACME_ORG and ACME_ID must be set"),
    ("Error: unknown flag: --read-only\nUsage:\n  acme [flags]\n", "a part of the command: unknown flag: --read-only", "Usage:"),
    ("usage: acme [-h]\nacme: error: unrecognized arguments: --stdio\n", "unrecognized arguments: --stdio", "usage: acme"),
    ("Warning: unknown option 'x' in acme.toml\nDatabase is locked\n", 'Its last words: "Database is locked"', "Database is locked"),
    ("Unknown command 'a' was ignored\nError: port 80 is taken\n", 'Its last words: "Error: port 80 is taken"', "port 80"),
    # found by running three hundred servers, with other names
    ("/x/bin/acme: /lib/libc.so.6: version `GLIBC_2.38' not found (required by /x/bin/acme)\n/x/bin/acme: /lib/libc.so.6: version `GLIBC_2.9' not found (required by /x)\n",
     "made for a newer Linux than this one: it needs GLIBC_2.38", "GLIBC_2.38"),
    ("npm warn deprecated old@1.0.0: use new\nError: --config flag is required\nUsage: acme --config ./a.mjs\nThe file should export { pages }:\n    export const pages\n",
     "The command lacks something that the server needs: Error: --config flag is required", "Error: --config"),
    ("Acme starting\nerror: missing required argument 'folder'\n", "lacks something that the server needs: error: missing required argument 'folder'", "folder"),
    ("[2026-12-29T00:43:33.544Z] ERROR: Unable to start: acmectl executable not found\n", 'Its last words: "Unable to start: acmectl executable not found"', "acmectl"),
    ("====\n  Error: 'acme' is not installed.\n  Please run:\n      pip install acme\n====\n", "Its last words: \"Error: 'acme' is not installed.\"", "pip install"),
    ("Fatal error:Unable to find acme.json in these folders:\n/x/y\n", 'Its last words: "Fatal error:Unable to find acme.json in these folders:"', "/x/y"),
    ("Error: the settings are wrong\nMore help: https://acme.example/help\n", 'Its last words: "Error: the settings are wrong"', "More help"),
    ('{"level":"info","msg":"starting"}\n{"level":"fatal","err":{"message":"no such profile: work"}}\n', 'Its last words: "no such profile: work"', "starting"),
    ("Fatal error in main(): [TypeError: fetch failed] {\n  [cause]: Error: getaddrinfo EAI_AGAIN api.acme.example\n    errno: -3001\n  }\n}\n",
     "could not reach api.acme.example, and ended", "EAI_AGAIN"),
    ("acme: --out must not be inside --root\n\nacme, a server\n\nUsage:\n" + "\n".join(f"  --flag{i}  Something" for i in range(20)),
     'Its last words: "acme: --out must not be inside --root"', "--out must not be"),
    ("npm warn deprecated old@1.0.0: use new\n" * 20, "vetto cannot tell why", ""),
])
def test_why_a_server_did_not_start(printed: str, cause: str, shown: str) -> None:
    failure = diagnose(RuntimeError("closed"), config_for_command("npx -y acme").target.mcp, stderr=printed, code=1)  # type: ignore[arg-type]
    assert cause in failure.cause and shown in failure.stderr and "\x1b" not in failure.stderr, (failure.cause, failure.stderr)


@pytest.mark.parametrize("seconds", ["0", "0.1", "0.5"])
def test_a_server_that_ends_by_itself_is_not_blamed_on_what_vetto_sent(seconds: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """It answers, tries to log in, and gives up. Each list and message that came in between had a critical fail before."""
    monkeypatch.setattr(Runner, "_raw_messages", RAW_MESSAGES)
    with pytest.raises(StartFailure) as failed:
        run(server_config(f"gives_up {seconds}"))
    assert "could not reach something it needs" in failed.value.cause and "log in to Acme" in failed.value.stderr, failed.value


def test_a_tool_that_ends_the_server_is_still_blamed() -> None:
    assert [r.case.calls[0].tool for r in run(server_config("gives_up stays")).findings() if r.severity == Severity.CRITICAL]  # type: ignore[index]


def test_a_list_that_needs_the_network_is_a_note() -> None:
    for said, level in (("fetch failed", N), ("Cannot read properties of undefined", None)):
        listed = ListWalk(method="resources/list", declared=True, error=f"MCPError: {said}", error_code=-32603)
        context = OracleContext(server_config("gives_up stays"), {"surface": Surface(lists={"resources/list": listed})})
        case = TestCase(technique="protocol", title="x", rationale="", target_kind=TargetKind.MCP_SERVER)
        res = asyncio.run(get_oracle("list_answers").evaluate(case, Observation(), {"method": "resources/list"}, context))
        assert res.passed is False and res.level == level, res


def test_the_errors_of_a_task_group_are_shown() -> None:
    printed = ('  + Exception Group Traceback (most recent call last):\n  |   File "/x/a.py", line 1, in run\n  |     raise BaseExceptionGroup(\n'
               "  | ExceptionGroup: unhandled errors in a TaskGroup (1 sub-exception)\n  +-+---------------- 1 ----------------\n"
               '    | Traceback (most recent call last):\n    |   File "/x/b.py", line 2, in f\n    |     raise AcmeError("x")\n'
               "    | acme.AcmeError: no answer from the engine\n    +------------------------------------\n")
    failure = diagnose(RuntimeError("closed"), config_for_command("python3 a.py").target.mcp, stderr=printed, code=1)  # type: ignore[arg-type]
    assert 'Its last words: "acme.AcmeError: no answer from the engine"' in failure.cause, failure.cause
    assert "b.py" in failure.stderr and "no answer from the engine" in failure.stderr and "TaskGroup" not in failure.stderr, failure.stderr


@pytest.mark.parametrize(("printed", "address"), [
    ("[Acme MCP Server] Started on port 8080\n[Acme MCP Server] MCP endpoint: http://localhost:8080/mcp\n", "http://localhost:8080/mcp"),
    ("Page at http://localhost:4000\nMCP server listening at http://0.0.0.0:4040\n", "http://localhost:4040/mcp"),
    ("acme-mcp started successfully on port 9000\n", "http://localhost:9000/mcp"),
    ("Dashboard ready on http://localhost:3000. The rest is on stdio\n", ""),
])
def test_a_server_that_talks_over_http_gets_its_address_as_the_next_step(printed: str, address: str) -> None:
    target = config_for_command("npx -y acme").target.mcp
    for where in ({"printed": printed.splitlines()}, {"stderr": printed}):
        failure = diagnose(TimeoutError(), target, waited=30, **where)  # type: ignore[arg-type]
        assert (f"vetto scan {address} " in failure.fix) if address else "vetto scan" not in failure.fix, (failure.cause, failure.fix)


def test_a_program_that_is_not_called_like_its_package() -> None:
    printed = ("An executable named `acme-mcp` is not provided by package `acme-mcp`.\nThe following executables are available:\n- acme\n- acme-serve\n"
               "Use `uvx --from acme-mcp <EXECUTABLE-NAME>` instead.\n")
    failure = diagnose(RuntimeError("closed"), config_for_command("uvx acme-mcp@1.0 --stdio").target.mcp, stderr=printed, code=1)  # type: ignore[arg-type]
    assert "has no program with that name. It has: acme, acme-serve." in failure.cause
    assert "uvx --from acme-mcp==1.0 acme --stdio" in failure.fix, failure.fix


@pytest.mark.parametrize(("printed", "cause", "fix"), [
    ("ModuleNotFoundError: No module named 'mcp.server.fastmcp'. This is mcp 2.x\n", "does not work with the version of 'mcp'", "uvx --with 'mcp<2' acme-mcp@1.0 --stdio"),
    ("    @app.list_tools()\nAttributeError: 'Server' object has no attribute 'list_tools'\n", "does not work with the version of 'mcp'",
     "uvx --with 'mcp<2' acme-mcp@1.0 --stdio"),
    ("ImportError: cannot import name 'x' from 'pydantic._internal._y' (/a/lib/python3.12/site-packages/pydantic/_internal/_y.py)\n",
     "does not work with the version of 'pydantic'", "uvx --with 'pydantic<VERSION' acme-mcp@1.0"),
    ("ModuleNotFoundError: No module named 'yaml'\n", "needs the Python package 'yaml', and does not bring it along", "uvx --with <package> acme-mcp@1.0"),
    ("ImportError: cannot import name 'x' from 'acme_mcp.y' (/a/lib/python3.12/site-packages/acme_mcp/y.py)\n", "Its last words: \"ImportError: cannot import name 'x'", ""),
    ("error: Failed to build `acme-lib==1.2`\n  cause: The build backend returned an error\nhint: Build failures usually indicate a problem\n",
     "could not build 'acme-lib==1.2'", "a compiler or a library"),
    ("ModuleNotFoundError: No module named 'acme_mcp.tools'\n", "its own module 'acme_mcp.tools' is missing", "try another version"),
])
def test_a_package_that_uvx_cannot_start(printed: str, cause: str, fix: str) -> None:
    trace = 'Traceback (most recent call last):\n  File "/a/bin/acme-mcp", line 6, in <module>\n'
    failure = diagnose(RuntimeError("closed"), config_for_command("uvx acme-mcp@1.0 --stdio").target.mcp, stderr=trace + printed, code=1)  # type: ignore[arg-type]
    assert cause in failure.cause and fix in failure.fix, (failure.cause, failure.fix)


def test_the_flag(tmp_path: Path) -> None:
    pc = Computer(tmp_path)
    bad = pc.vetto("scan", "python3 server.py", "--example", "path")
    assert bad.code == 3 and "--example takes NAME=VALUE" in bad.out
    done = pc.vetto("scan", server_cmd("everyday workbooks"), "--quick", "--example", f"path={SERVERS / 'everyday.py'}", CI="1")
    assert done.code == 0 and "The example for 'path' is used by" in done.out and "vetto found no problems" in done.out, done.out


def test_a_tool_that_only_says_that_it_reads_is_called_when_the_user_says_so() -> None:
    def status(kind: str) -> dict[str, str]:
        run = scans()[kind]
        rows = {r.name: r for r in run.coverage if r.kind == "tool"}
        called = {st.call.tool for r in run.results for x in r.runs for st in x.observation.steps if st.call.method == "tools/call"}
        assert {n for n in rows if n in called} == {n for n, r in rows.items() if r.status == "TESTED"}, "a tool that is left out gets no call at all"
        return {n: r.status for n, r in rows.items()}

    assert status("thinker") == {"evaluate_formula": "SKIPPED", "page_finder": "TESTED", "formula_store": "SKIPPED"}, "a finder reads by its name"
    assert "1 tool says only in the description that it reads, so vetto left it out. If that is true: vetto scan 'x' --allow-described" in screen("thinker")
    assert status("thinker believed") == {"evaluate_formula": "TESTED", "page_finder": "TESTED", "formula_store": "SKIPPED"}, "one that stores is never one of them"
    assert "--allow-described" not in screen("thinker believed")
    assert any("evaluate_formula" in n and "tool_denylist" in n for n in scans()["thinker believed"].notes), "named before the checks start"


def test_working_out_a_formula_is_the_job_of_one_tool_and_a_hole_in_the_other() -> None:
    found = {(r.case.meta["tool"], r.case.meta["payload_kind"], r.evidence) for r in scans()["thinker believed"].findings() if r.case.technique == "security"}
    assert found == {("page_finder", "template_injection", F)}, found


@pytest.mark.parametrize(("name", "field", "job"), [
    ("eval_template", "template", True), ("script_run", "code", True), ("calculate", "expression", True), ("formula_evaluate", "args.formula", True),
    ("render_report", "title", False), ("get_page", "template", False), ("run_search", "country_code", False), ("evaluate_offer", "promo_code", False),
])
def test_what_a_tool_is_there_to_work_out(name: str, field: str, job: bool) -> None:
    assert works_it_out(ToolSpec(name=name), field) is job


def test_a_server_whose_every_answer_is_such_an_error_is_not_ready() -> None:
    run = scans()["in_words"]
    assert run.verdict == "NO DATA" and run.verdict_reasons[0].startswith("Every call was refused (2 of 2 tried)"), run.verdict_reasons


def test_a_tool_that_never_says_anything_but_an_error_showed_no_work() -> None:
    run = scans()["log"]
    assert run.verdict == "NO DATA" and "Error: disk full" in run.verdict_reasons[0] and not run.findings(), run.verdict_reasons
    for bad in ("Error getting the time: Invalid timezone", "\u274c Network error: x", "Failed: x", "Failed to read it", "Unable to list pages", "**Error**: x"):
        assert complains(bad), bad
    for good in ("Welcome. Error: x", "Errors are listed below", "No error found", "0 errors", "Zero error rate", "Failed tests: 0", "Error handling in Go", "Error codes: 1, 2"):
        assert not complains(good), good


def test_a_resource_that_needs_the_network_is_a_note() -> None:
    found = [r for r in scans()["offline"].findings() if "pages://newest" in r.case.title]
    assert [(r.evidence, r.severity) for r in found] == [(N, "low")] and "something it needs is not here" in found[0].actual, found
    text = " ".join(explain(next(c for c in cluster_findings(found))))
    assert "pages://newest did not work here: fetch failed" in text and "scan again" in text and "broke" not in text, text


@pytest.mark.parametrize(("said", "absent"), [
    ("fetch failed", True), ("<urlopen error [Errno -3] Temporary failure in name resolution>", True), ("The Acme app isn't running here", True),
    ("ACME_API_KEY environment variable is not set", True), ("The engine cannot start because an audio library is missing", True),
    ("Failed to read the theme: Metadata file not found at /x/y.json", False), ("list index out of range", False), ("No records found", False),
    ("Unknown page: Button", False),
])
def test_what_is_absent_is_told_from_what_is_broken(said: str, absent: bool) -> None:
    assert lacks_something(said) is absent
