"""Resources, templates, prompts and completion: every planted bug is found, the controls stay clean, nothing is hidden."""

from __future__ import annotations

import re
import shlex
from random import Random

import pytest
from typer.testing import CliRunner

from tests.conftest import run as run_cfg
from tests.conftest import scan_server, server_config
from vetto.cli import app
from vetto.config import Config, config_for_command
from vetto.core.coverage import SKIPPED, TESTED
from vetto.core.models import (
    CoverageRow,
    Evidence,
    Expectation,
    RunResult,
    Surface,
    SurfaceItem,
    TargetKind,
    TestCase,
    ToolCall,
    Verdict,
)
from vetto.core.offered import READ, answer_problem, scheme_problem
from vetto.core.technique import GenerationContext
from vetto.reporting.ci import md
from vetto.reporting.first_screen import first_screen
from vetto.rules import applies
from vetto.schema.analysis import set_examples
from vetto.techniques.offered import Prompts, Resources

F, N = Evidence.FAIL, Evidence.NOTE
OLD = "2025-11-25"


def row(run: RunResult, kind: str, name: str) -> CoverageRow:
    return next(r for r in run.coverage if (r.kind, r.name) == (kind, name))


def steps(run: RunResult, method: str) -> list[ToolCall]:
    return [s.call for r in run.results for x in r.runs for s in x.observation.steps if s.call.method == method]


# server, start of the title, level, text in the finding (a rule id where a rule is quoted)
BUGS = [
    ("resources", "resource note://broken · read", F, "-32603"),
    ("resources", "resource note://photo · read", F, "RES-SEC-002"),
    ("resources", "resource note://data · read", N, "listed as application/json but comes back as text/html"),
    ("resources", "resource note://gone · read", N, "resources/read refuses it"),
    ("resources", "resource note://alias · read", N, "'note://other'"),
    ("resources", "resource note://scan · read", N, "damages binary data"),
    ("resources", "resource uris are valid", F, "RES-URI-001"),
    ("resources", "template file:///docs/{+path} · path: path traversal", F, "payload was executed"),
    ("resources", "template page://{number} · number: unusual values", F, "process died"),
    ("resources", "unknown resource uri", F, "RPC-CODE-002"),
    ("missing", "template note://item/{id} · read with usable values", N, "RES-ERR-002"),
    ("missing", "unknown resource uri", F, "RES-ERR-003"),
    ("internal", "unknown resource uri", F, "RES-ERR-002"),
    (f"internal {OLD}", "unknown resource uri", N, "RES-ERR-001"),
    ("missing", "unknown prompt name", N, "PRM-ERR-001"),
    ("prompts", "prompt greet · missing required argument", N, "PRM-ERR-002"),
    ("prompts", "prompt greet · unknown argument and wrong types", F, "process died"),
    ("prompts", "prompt report · missing required argument", N, "PRM-ERR-002"),
    ("prompts", "prompt sum · who: template {{a*b}}", F, "payload was executed"),
    ("prompts", "prompt logo · get with usable arguments", F, "PRM-IMG-001"),
    ("prompts", "prompt jingle · get with usable arguments", F, "PRM-AUD-001"),
    ("prompts", "prompt rules · get with usable arguments", N, "'system'"),
    ("prompts", "unknown prompt name", N, "PRM-ERR-001"),
    ("completion", "completion · unknown references", F, "-32603"),
    ("completion", "completion of prompt greet · who", N, "CMP-MAX-001"),
    ("completion", "completion of prompt report · who", N, "holds a number"),
    ("completion", "completion of prompt sum · who", F, "4,000 characters"),
    ("undeclared", "prompts are not offered without the capability", F, "CAP-PRM-001"),
    ("undeclared", "completions are not offered without the capability", F, "CAP-CMP-001"),
    ("silent", "resources are not offered without the capability", F, "CAP-RES-001"),
    ("silent", "completions are not offered without the capability", N, "CMP-ERR-001"),
    ("unfinished", "resource note://0 · read", N, "does not know the method resources/read"),
    ("unfinished", "prompt greet · get with usable arguments", N, "does not know the method prompts/get"),
    ("unfinished", "completion of prompt greet · who", N, "does not know the method completion/complete"),
    ("pages", "resources/list · invalid cursor", N, "PAG-ERR-001"),
    ("pages", "resources/list · one cacheScope on every page", F, "CACHE-003"),
    ("pages", "resources/templates/list · invalid cursor", F, "-32603"),
    ("pages", "prompts/list · same items when paged twice", N, "PAG-CUR-001"),
    ("grows", "resources/list · same resources on a new connection", N, "RES-LIST-001"),
    ("grows", "prompts/list · same prompts on a new connection", N, "PRM-LIST-001"),
    # before 2026-07-28: -32002 is the right code, and a missing resource has only a SHOULD
    (f"missing {OLD}", "template note://item/{id} · read with usable values", N, "RES-ERR-001"),
    (f"missing {OLD}", "unknown resource uri", N, "RES-ERR-001"),
]


@pytest.mark.parametrize(("mode", "title", "level", "text"), BUGS)
def test_planted_bug_is_found(mode: str, title: str, level: Evidence, text: str) -> None:
    hits = [f for f in scan_server(f"buggy_offers {mode}").findings() if f.case.title.startswith(title)]
    assert len(hits) == 1, [f.case.title for f in scan_server(f"buggy_offers {mode}").findings()]
    assert (hits[0].evidence, text in hits[0].actual) == (level, True), hits[0].actual
    assert hits[0].confirmed or level == N, "a fail must have happened again in a fresh server process"


# one more than the planted bugs where two cases show the same bug: traversal has two payloads, a template two kinds of values
@pytest.mark.parametrize(("mode", "count"), [
    ("resources", 11), ("missing", 4), ("internal", 1), ("prompts", 8), ("completion", 4), ("undeclared", 2), ("silent", 2), ("unfinished", 3),
    ("pages", 4), ("grows", 2), (f"resources {OLD}", 10), (f"undeclared {OLD}", 2), (f"pages {OLD}", 3)])
def test_nothing_else_is_reported(mode: str, count: int) -> None:
    found = scan_server(f"buggy_offers {mode}").findings()
    assert len(found) == count, [f"{f.case.title}: {f.actual}" for f in found]


def test_every_quote_belongs_to_the_version_the_server_speaks() -> None:
    for mode, version in (("resources", "2026-07-28"), ("missing", "2026-07-28"), (f"missing {OLD}", OLD), (f"pages {OLD}", OLD)):
        for f in scan_server(f"buggy_offers {mode}").findings():
            assert set(re.findall(r"MCP (\d{4}-\d\d-\d\d) says", f.actual)) <= {version}, f.actual
            for rule in re.findall(r"\(([A-Z]+-[A-Z]+-\d{3})\)", f.actual):
                assert applies(rule, version), f.actual


def test_an_ordinary_server_on_the_official_sdk_gets_no_fail() -> None:
    """A template that raises ValueError for an unknown id, one that needs an API key, a prompt with a required argument:
    none of it breaks a rule that vetto can prove, whatever the SDK turns it into."""
    run = scan_server("tutorial_server")
    assert [f.actual for f in run.findings() if f.evidence == F] == []
    notes = [f.actual for f in run.findings()]
    assert notes and all("-32603" in n and ("made this value up" in n or "Python SDK before 2.4" in n) for n in notes), notes
    assert row(run, "template", "notes://item/{note_id}").status == row(run, "prompt", "summarize").status == TESTED


# ----------------------------------------------------------------- the client that declines


@pytest.mark.parametrize(("title", "text"), [
    ("get_opinion · the client declines", "process died"), ("get_folders · the client declines", "-32603")])
def test_a_tool_that_breaks_when_the_client_declines(title: str, text: str) -> None:
    run = scan_server("buggy_asker")
    assert len(run.findings()) == 2
    f = next(f for f in run.findings() if f.case.title == title)
    assert (f.evidence, f.confirmed, text in f.actual) == (F, True, True), f.actual


def test_declining_is_not_a_finding_and_sampling_is_not_tested() -> None:
    run = scan_server("buggy_asker clean")
    assert run.findings() == [], [f.actual for f in run.findings()]
    assert row(run, "feature", "roots").status == row(run, "feature", "elicitation").status == TESTED
    assert row(run, "feature", "sampling").status == "NOT SUPPORTED YET"


def test_the_scan_declares_no_client_feature_unless_told_to() -> None:
    """Declaring roots or elicitation can change what a server lists, so only the last calls do it."""
    run = scan_server("buggy_asker clean")
    first = next(r for r in run.results if r.case.title == "get_opinion · the client declines")
    before = [r for r in run.results[:run.results.index(first)] if any(c.tool == "get_opinion" for c in r.case.calls)]
    assert before and all("needs a client" in s.record.protocol_error for r in before for x in r.runs
                          for s in x.observation.steps if s.record.protocol_error)
    told = run_cfg(server_config("buggy_asker clean", offer_client_features=True))
    assert not any("the client declines" in r.case.title for r in told.results)
    assert row(told, "feature", "roots").status == TESTED and told.findings() == []


# ----------------------------------------------------------------- what was left out is said


def offers(mode: str, **runs: object) -> Config:
    return server_config(f"buggy_offers {mode}", **runs)


def test_the_cap_leaves_a_row_with_the_setting() -> None:
    run = run_cfg(offers("resources", max_listed_items=2))
    left = [r for r in run.coverage if r.kind == "resource" and r.status == SKIPPED]
    assert len(left) == 5 and all("runs.max_listed_items" in r.unlock for r in left)
    assert {c.tool for c in steps(run, "resources/read")} & {r.name for r in left} == set()


def test_the_denylist_covers_what_is_not_a_tool() -> None:
    cfg = offers("prompts")
    cfg.safety.tool_denylist = ["greet"]
    run = run_cfg(cfg)
    assert row(run, "prompt", "greet").status == SKIPPED and "tool_denylist" in row(run, "prompt", "greet").reason
    assert "greet" not in {c.tool for c in steps(run, "prompts/get")}


def test_the_denylist_covers_the_check_for_undeclared_completion() -> None:
    cfg = offers("undeclared")
    cfg.safety.tool_denylist = ["greet"]
    assert {c.tool for c in steps(run_cfg(cfg), "completion/complete")} == {"note://{id}"}


def test_a_method_that_never_answers_is_given_up_and_said() -> None:
    """Fifty resources that hang would take fifty timeouts, and more to confirm each."""
    run = run_cfg(offers("hangs", timeout_seconds=1))
    left = [r for r in run.results if r.verdict == Verdict.SKIPPED and "in a row got no answer" in r.skip_reason]
    assert left and all(c.method == "resources/read" for r in left for c in r.case.calls)
    skipped = [r for r in run.coverage if r.kind == "resource" and r.status == SKIPPED]
    assert skipped and all(r.reason for r in skipped)
    assert row(run, "tool", "get_time").status == TESTED


# ----------------------------------------------------------------- examples, replay, ids


def test_examples_reach_prompts_and_templates() -> None:
    cfg = server_config("clean_surface")
    cfg.examples = {"greet": {"who": 7}, "note://{id}": {"id": 2}}  # YAML numbers become the text the protocol wants
    run = run_cfg(cfg)
    assert run.findings() == [] and not any("example" in n for n in run.notes), run.notes
    assert {"who": "7"} in [c.arguments for c in steps(run, "prompts/get")]
    assert {"id": "2"} in [c.arguments for c in steps(run, "resources/read")]


def test_a_refused_example_is_not_blamed_on_the_server() -> None:
    """--example path=notes/a.md goes to every tool, prompt and template with a `path`, and may fit only some of them."""
    for given in ("values", "examples"):
        cfg = server_config("clean_surface")
        setattr(cfg, given, {"id": "99"} if given == "values" else {"note://{id}": {"id": "99"}})
        run = run_cfg(cfg)
        assert len(run.findings()) == 1, [f.actual for f in run.findings()]
        f = run.findings()[0]
        assert f.evidence == N and f.actual.startswith("""The server refuses 'note://{id}' with your example {"id": "99"} (-32602)"""), f.actual
        text = " ".join(" ".join(line for line, _ in first_screen(run)).split())
        assert "check the example first" in text and "A client may refuse this content" not in text, text
        assert row(run, "template", "note://{id}").reason.startswith("error handling only")


def test_only_values_that_all_come_from_the_user_must_be_accepted() -> None:
    """With one value from the user and one that vetto made up, a refusal says nothing."""
    surface = Surface(templates=[SurfaceItem(id="db://{table}/{row}", arguments=[{"name": n, "required": True} for n in ("table", "row")])],
                      prompts=[SurfaceItem(id="greet", arguments=[{"name": "who", "required": True}, {"name": "tone"}]),
                               SurfaceItem(id="bye", arguments=[{"name": "tone"}])])

    def first(technique: str, prompt: str = "greet", **examples: str) -> tuple[Expectation, bool]:
        cfg = config_for_command("x")
        cfg.examples = {"db://{table}/{row}": examples} if technique == "resources" else {prompt: examples}
        set_examples(cfg.examples)
        ctx = GenerationContext(tools=[], config=cfg, rng=Random(1), target_kind=TargetKind.MCP_SERVER, surface=surface)
        cases = (Resources() if technique == "resources" else Prompts()).generate(ctx)
        case = next(c for c in cases if c.calls[0].tool == (prompt if technique == "prompts" else c.calls[0].tool))
        set_examples({})
        return case.calls[0].expect, bool(next(o.params for o in case.oracles if o.name == "offered_answer").get("example"))

    assert first("resources", table="users") == (Expectation.ANY, False)
    assert first("resources", table="users", row="7") == (Expectation.ACCEPT, True)
    assert first("prompts", tone="kind") == (Expectation.ANY, False)
    assert first("prompts", who="Ada") == (Expectation.ACCEPT, True)
    assert first("prompts", "bye", tone="kind") == (Expectation.ACCEPT, True)
    assert first("prompts", "bye", wrong="x") == (Expectation.ACCEPT, False)  # nothing of the user's was sent


def test_an_example_with_a_wrong_name_is_said() -> None:
    cfg = server_config("clean_surface")
    cfg.examples = {"greet": {"whom": "x"}, "nothing": {}}
    notes = " ".join(run_cfg(cfg).notes)
    assert "'greet' has arguments it does not take: whom" in notes and "'nothing'" in notes


def test_the_replay_line_sends_the_same_request() -> None:
    f = next(f for f in scan_server("buggy_offers prompts").findings() if f.case.title.startswith("prompt greet · missing"))
    vetto, *args = shlex.split(f.reproduce)
    assert vetto == "vetto" and "prompts/get" in f.reproduce
    assert "-32603" in CliRunner().invoke(app, args).output


def test_the_id_of_a_tool_case_did_not_change() -> None:
    """The method is part of the id only when it is not tools/call, so ids in a vetto.lock.json from v0.2 stay valid."""
    def case(**call: object) -> str:
        return TestCase(technique="t", title="x", rationale="", target_kind=TargetKind.MCP_SERVER, oracles=[],
                        calls=[ToolCall(tool="a", **call)]).id  # type: ignore[arg-type]

    assert case() == case(method="tools/call") != case(method="prompts/get")


# ----------------------------------------------------------------- single rules


@pytest.mark.parametrize(("uri", "bad"), [
    ("file:///a", False), ("note+v2://x", False), ("urn:isbn:1", False), ("a.b-c://x", False), ("my_notes://all", True), ("1x://a", True)])
def test_only_a_malformed_scheme_is_a_bad_uri(uri: str, bad: bool) -> None:
    assert bool(scheme_problem(uri)) == bad


def test_a_name_from_the_server_cannot_mention_anyone() -> None:
    out = md("resource @octocat/team · read <b>")
    assert "@octocat" not in out and "octocat" in out and "<b>" not in out


def test_answer_problem_takes_a_correct_answer() -> None:
    assert answer_problem(READ, "note://1", {"contents": [{"uri": "note://1", "text": ""}]}, listed=True) is None
    assert answer_problem(READ, "note://1", {"contents": {}}) == (None, "the result has no 'contents' list")
