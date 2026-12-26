"""Safe writes: without an opt-in nothing is called that may write, and with a test account only what vetto made itself.

The server is fixtures/buggy_servers/notes.py. It writes every line it receives into a file, so these tests see what really
went out, and it keeps two notes of a user, which have to be there afterwards.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import OUT, RAW_MESSAGES, ROOT, SERVERS, run, run_all, server_cmd
from tests.easy import Computer
from vetto.config import (
    Config,
    ConfigError,
    Expected,
    SafetyConfig,
    Scenario,
    config_for_command,
    load_config,
)
from vetto.core import ledger, runner
from vetto.core.ledger import Ledger, purpose, why_never
from vetto.core.models import CaseResult, Evidence, Risk, RunResult, ToolSpec, Verdict
from vetto.core.plan import Plan, lines
from vetto.core.runner import Runner
from vetto.safety import classify

HOLDS = ("comes back", "update is kept", "is listed", "is gone")
PAGES = (*HOLDS, "every page once")
USERS = {"1": "Groceries", "2": "Ideas"}  # the notes that were there before
CI = ("GITHUB_ACTIONS", "GITHUB_RUN_ID", "GITLAB_CI", "RUNNER_ENVIRONMENT")


def notes(tmp: Path, kinds: str = "plain", holds: tuple[str, ...] | None = HOLDS, **safety: Any) -> Config:
    """A config for one notes server with a folder of its own. ``holds``: the relations somebody accepted. None: no scenario."""
    folder = tmp / re.sub(r"\W+", "-", f"{kinds} {len(holds or ())} {sorted(safety)}")
    folder.mkdir()
    cfg = config_for_command(server_cmd(f"notes {kinds} log={folder}/log store={folder}/store"))
    cfg.safety = SafetyConfig(**{"sandbox": "account", **safety})
    cfg.runs.timeout_seconds, cfg.techniques, cfg.report.output_dir = 5, ["boundary"], str(OUT)
    get, listing = None if {"bare", "no_get"} & set(kinds.split()) else "get_note", None if "bare" in kinds.split() else "list_notes"
    can = [h for h in holds or () if (get or h in ("is listed", "is gone", "every page once")) and (listing or h not in ("is listed", "is gone", "every page once"))]
    cfg.scenarios = [] if holds is None else [Scenario(item="note", create="create_note", get=get, update="update_note", delete="delete_note", list=listing, holds=can)]
    return cfg


def folder(cfg: Config) -> Path:
    assert cfg.target.mcp and cfg.target.mcp.command
    return Path(next(a for a in shlex.split(cfg.target.mcp.command) if a.startswith("log="))[4:]).parent


def received(cfg: Config) -> list[dict[str, Any]]:
    """Every request the server got."""
    out = []
    for line in (folder(cfg) / "log").read_text().splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue  # the scan sends broken JSON on purpose
    return [m for m in out if isinstance(m, dict)]


def calls(cfg: Config) -> list[tuple[str, dict[str, Any]]]:
    return [(m["params"]["name"], m["params"].get("arguments") or {}) for m in received(cfg) if m.get("method") == "tools/call"]


def stored(cfg: Config) -> dict[str, dict[str, Any]]:
    path = folder(cfg) / "store"
    return json.loads(path.read_text()) if path.exists() else {k: {"title": v} for k, v in USERS.items()}


def users_are_safe(cfg: Config) -> bool:
    return {k: v["title"] for k, v in stored(cfg).items() if k in USERS and not v.get("deleted")} == USERS


def summary_is_true(cfg: Config, result: RunResult) -> bool:
    """What vetto says about its items, compared with what the server really has."""
    said = "\n".join(result.notes)
    made, gone = (int(m[1]) if (m := re.search(p, said)) else 0 for p in (r"vetto made (\d+) test item", r"(\d+) deleted"))
    left = [v["title"] for k, v in stored(cfg).items() if v.get("made") and not v.get("deleted")]
    return gone <= made - len(left) and all(title in said for title in left)


def about(result: RunResult, title: str) -> CaseResult:
    return next(r for r in result.results if title in r.case.title and r.case.technique in ("scenarios", "expect"))


def fails(result: RunResult) -> list[str]:
    return [f"{r.case.title}: {r.actual}" for r in result.findings() if r.evidence == Evidence.FAIL]


# ------------------------------------------------------------------ the opt-in


def test_without_an_opt_in_no_tool_that_may_write_is_called(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Everything that could lead to a call is there: accepted scenarios, examples, values, expected answers and raw messages."""
    monkeypatch.setattr(Runner, "_raw_messages", RAW_MESSAGES)
    cfg = notes(tmp_path, "traps paged", PAGES, sandbox=None)
    cfg.techniques = list(Config.model_fields["techniques"].get_default(call_default_factory=True))
    cfg.examples = {"create_note": {"title": "vetto-test"}, "delete_note": {"note_id": 1}}
    cfg.values = {"note_id": 1, "title": "x", "path": "/etc/hosts"}
    cfg.expect = [Expected(tool="delete_note", arguments={"note_id": 1}, contains="ok"), Expected(tool="purge_notes", contains="Done")]
    result = run(cfg)
    known = {t.name for t in result.tools}
    assert {name for name, _ in calls(cfg) if name in known} == {"get_note", "list_notes"}
    assert len(calls(cfg)) > 40 and set(stored(cfg)) == set(USERS) and users_are_safe(cfg)
    assert about(result, "note · comes back").verdict == Verdict.SKIPPED and "--sandbox account" in about(result, "note · comes back").skip_reason
    assert "nothing allows that" in about(result, "delete_note · expected").skip_reason
    assert fails(result) == []


def test_the_gate_stands_in_front_of_every_way_to_call_a_tool(tmp_path: Path) -> None:
    """Also when a technique, by mistake, makes a case for a tool that writes."""
    from vetto.core.models import ToolCall
    from vetto.techniques._common import new_case, refs

    cfg = notes(tmp_path, "plain", None, sandbox=None)
    call = {"id": 1, "method": "tools/call", "params": {"name": "delete_note", "arguments": {"note_id": 1}}}
    cases = [new_case("boundary", "a mistake", "", [ToolCall(tool="delete_note", arguments={"note_id": 1})], refs("no_crash")),
             new_case("boundary", "at once", "", [ToolCall(tool="delete_note", arguments={"note_id": 1})] * 2, refs("no_crash"), meta={"concurrent": True}),
             new_case("protocol", "raw", "", [], refs("wire"), meta={"wire": [call], "breaks": False})]
    result = asyncio.run(Runner(cfg).run(cases))
    assert [r.verdict for r in result.results if r.case.title in ("a mistake", "at once", "raw")] == [Verdict.SKIPPED] * 3
    assert "delete_note" not in {name for name, _ in calls(cfg)} and users_are_safe(cfg)


# ------------------------------------------------------------------ the plan


def _pattern(plan: Plan, args: dict[str, Any]) -> re.Pattern[str]:
    """What the arguments of a planned call may look like when the scan makes it."""
    text = re.escape(json.dumps(args, sort_keys=True))
    for value in plan.stands_for:
        text = text.replace(re.escape(json.dumps(value)), ".+").replace(re.escape(value), ".+")
    return re.compile(re.sub(r"vetto(\\-)?test(\\-)?[0-9a-f]{6}(\\-)?\d\d+", "vetto-?test-?[0-9a-f]{6}-?[0-9]{2,}", text))


PLANNED = [("plain", None, None), ("paged", PAGES, "account"), ("folders", HOLDS, "account"), ("picky versions", HOLDS, "account"),
           ("sentences", None, "account"), ("silent traps", None, "account"), ("keyed forgets", HOLDS, "account"), ("numbered traps", None, "all")]


def test_a_scan_calls_nothing_that_the_plan_did_not_say(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ledger, "PATIENCE", 0.5)
    (tmp_path / "plan").mkdir()
    everything = list(Config.model_fields["techniques"].get_default(call_default_factory=True))

    def configs(at: Path) -> list[Config]:
        out = [notes(at, kinds, holds, sandbox=None if how == "all" else how, allow_side_effects=how == "all", allow_destructive=how == "all")
               for kinds, holds, how in PLANNED]
        for cfg in out:
            cfg.techniques = everything
        return out

    planned, scanned = configs(tmp_path / "plan"), configs(tmp_path)
    plans: list[Any] = run_all(planned, Runner.plan)  # type: ignore[arg-type]
    for cfg in planned:
        methods = {m.get("method") for m in received(cfg)}
        assert methods <= {"server/discover", "initialize", "notifications/initialized", "tools/list", "resources/list", "prompts/list",
                           "resources/templates/list", "ping"}, "a plan only asks for lists"
    run_all(scanned)
    for cfg, plan, case in zip(scanned, plans, PLANNED, strict=True):
        allowed: dict[str, list[re.Pattern[str]]] = {}
        for _, name, args in [*plan.calls, *plan.instead]:
            allowed.setdefault(name, []).append(_pattern(plan, args))
        made = calls(cfg)
        assert len(made) > 20, case
        for name, args in made:
            assert any(p.fullmatch(json.dumps(args, sort_keys=True)) for p in allowed.get(name, [])), (case, name, args)


def test_the_plan_is_short_and_says_why(tmp_path: Path) -> None:
    (cfg, open_), = [(notes(tmp_path, "traps"), notes(tmp_path, "traps", None, sandbox=None))]
    plans: list[Any] = run_all([cfg, open_], Runner.plan)  # type: ignore[arg-type]
    text, closed = ("\n".join(line for line, _ in lines(p, c, False, "vetto plan x")) for p, c in zip(plans, (cfg, open_), strict=True))
    assert "It called no tool, read no resource and got no prompt." in text and text.endswith("Every argument: vetto plan x --details")
    assert re.search(r"get_note +\d+ calls? +with 'note_id' from the answer of list_notes", text)
    assert re.search(r"create_note +\d+ calls? +only items that vetto makes itself in this run, with names that start with vetto-test", text)
    assert "Writes: 2 tools" in text and "Deletes: 1 tool\n" in text and "delete_all_notes, purge_notes" in text
    assert "handle_note: its name does not say that it creates, updates or deletes one item" in text
    assert "handle_note: vetto cannot tell whether it only reads" in closed and "Writes" not in closed
    assert "a call that looks like a fail is sent once more" in text 
    assert len(text.splitlines()) < 40


# ------------------------------------------------------------------ the ledger


def _tool(name: str, needed: str = "", optional: str = "", **more: Any) -> ToolSpec:
    """Fields as "note_id:integer title"."""
    fields = {f.partition(":")[0]: {"type": f.partition(":")[2] or "string"} for f in f"{needed} {optional}".split()}
    t = ToolSpec(name=name, input_schema={"type": "object", "properties": fields, "required": [f.partition(":")[0] for f in needed.split()]}, **more)
    t.risk, t.risk_reason = classify(t)
    return t


def _book(*tools: ToolSpec, ids: dict[str, Any] | None = None, **safety: Any) -> Ledger:
    """A ledger that owns note 7 and folder 3 of this run."""
    book = Ledger(Config.model_validate({"target": {"mcp": {"command": "x"}}, "safety": {"sandbox": "account", **safety}}))
    book.know([*tools])
    for thing, own in (("note", ids or {"id": 7}), ("folder", {"id": 3})):
        sc = Scenario(item=thing, create=f"create_{thing}")
        book.items.append(ledger.Item(sc, {}, [f"{book.mark}-01"], state="there", ids=own, sure=True))
    return book


NEVER = ["delete_all_notes", "purge_notes", "clear_notes", "bulk_delete_notes", "send_email", "create_message", "post_message", "invite_user",
         "create_payment", "pay_invoice", "publish_note", "deploy_site", "run_command", "exec_note", "create_user", "delete_account", "add_member",
         "create_webhook", "share_note", "create_order", "create_token", "submit_note", "create_or_delete_note", "wait_for_note"]


@pytest.mark.parametrize("name", NEVER)
def test_tools_that_act_broadly_or_reach_people_are_never_called(name: str) -> None:
    tool = _tool(name, "note_id:integer")
    book = _book(tool)
    assert why_never(tool) and book.refuse(name, {"note_id": 7, "title": f"{book.mark}-01"})
    if name != "create_or_delete_note":  # a scenario does not change that
        book.cfg.scenarios = [Scenario(item="note", create="create_note", delete=name)]
        assert book.refuse(name, {"note_id": 7})


@pytest.mark.parametrize("text", ["Deletes all notes of the user.", "Creates a note and sends it to the team.", "Update a note and email the owner.",
                                  "Creates a note. Publishes it at once."])
def test_a_description_that_says_more_than_the_name_counts(text: str) -> None:
    tool = _tool("delete_note", "note_id:integer", description=text)
    assert "its description says" in _book(tool).refuse("delete_note", {"note_id": 7})
    book = _book(tool)
    book.cfg.scenarios = [Scenario(item="note", create="create_note", delete="delete_note")]
    assert book.refuse("delete_note", {"note_id": 7}) == "", "a person who names the tool has read it"


@pytest.mark.parametrize(("tool", "args", "ok"), [
    ("delete_note note_id:integer", {"note_id": 7}, True),
    ("delete_note note_id:integer", {"note_id": 8}, False),
    ("delete_note note_id", {"note_id": "7"}, True),  # as text it is still the same id
    ("delete_note note_id", {"note_id": ""}, False),
    ("delete_note note_id", {"note_id": "*"}, False),
    ("delete_note note_id", {"note_id": "all"}, False),
    ("delete_note note_id:integer", {"note_id": 0}, False),
    ("delete_note note_id:integer", {"note_id": True}, False),
    ("delete_note note_id:integer", {"note_id": None}, False),
    ("delete_note note_id:integer", {}, False),  # an optional id whose absence means all
    ("delete_note id:integer", {"id": 7}, True),
    ("delete_notes ids:array", {"ids": [7]}, True),
    ("delete_notes ids:array", {"ids": [7, 8]}, False),
    ("delete_notes ids:array", {"ids": []}, False),
    ("delete_note note_id:integer folder_id:integer", {"note_id": 7, "folder_id": 3}, False),
    ("delete_note note_id:integer folder_id:integer", {"note_id": 7, "folder_id": 4}, False),
    ("delete_note note_id:integer folder_id:integer", {"note_id": 8, "folder_id": 3}, False),
    ("delete_note note_id:integer recursive:boolean", {"note_id": 7, "recursive": True}, False),
    ("delete_note note_id:integer filter", {"note_id": 7, "filter": "x"}, False),
    ("delete_note note_id:integer reason", {"note_id": 7, "reason": "8"}, False),  # nobody knows what it does with it
    ("delete_note path", {"path": "/notes/7"}, False),
    ("delete_note target:object", {"target": {"note_id": 8}}, False),
    ("delete_folder folder_id:integer", {"folder_id": 3}, True),
    ("delete_folder folder_id:integer", {"folder_id": 7}, False),  # the number of a note, not of a folder
    ("update_note note_id:integer title", {"note_id": 7, "title": "x"}, True),
    ("update_note note_id:integer title", {"note_id": 8, "title": "x"}, False),
    ("update_note note_id:integer folder_id:integer", {"note_id": 7, "folder_id": 4}, False),
    ("update_note note_id:integer parent", {"note_id": 7, "parent": "4"}, False),
    ("move_note note_id:integer to:integer", {"note_id": 7, "to": 3}, False),
    ("create_note title", {"title": "MARK"}, True),
    ("create_note title", {"title": "Groceries"}, False),  # a name that is not vetto's
    ("create_note title folder_id:integer", {"title": "MARK", "folder_id": 4}, False),
    ("create_note title folder_id:integer", {"title": "MARK", "folder_id": 3}, False),
])
def test_only_items_of_this_run_get_through(tool: str, args: dict[str, Any], ok: bool) -> None:
    name, _, fields = tool.partition(" ")
    book = _book(_tool(name, fields))
    why = book.refuse(name, json.loads(json.dumps(args).replace("MARK", f"{book.mark}-09")))
    assert (why == "") is ok, why


def test_an_item_that_is_gone_or_not_sure_is_nobodys() -> None:
    book = _book(_tool("delete_note", "note_id:integer"))
    assert not book.refuse("delete_note", {"note_id": 7})
    book.items[0].sure = False
    assert book.refuse("delete_note", {"note_id": 7})
    book.items[0].sure, book.cfg.safety.tool_denylist = True, ["delete_note"]
    assert book.refuse("delete_note", {"note_id": 7}), "the user said never"
    book.cfg.safety.tool_denylist = []
    book.items[0].sure, book.items[0].state = True, "gone"
    assert book.refuse("delete_note", {"note_id": 7}), "the server may give the number to somebody else"
    assert book.refuse("not_listed", {}) and not book.refuse("vetto_nonexistent_tool", {})


ANSWERS: list[tuple[str, Any, bool]] = [  # the answer, the id in it, whether that alone makes the item vetto's
    ('{"note": {"id": 7, "folder_id": 2}}', 7, True), ('{"noteId": "ab-1"}', "ab-1", True), ('{"id": 7, "title": "MARK"}', 7, True),
    ('{"id": 37, "note_id": 7}', 7, True), ('{"id": 37, "data": {"id": 7, "title": "MARK"}}', 7, True), ('{"data": {"note_id": 7, "number": 12}}', 7, True),
    ('{"id": 7}', 7, False), ('[{"id": 7}]', 7, False), ('{"data": {"id": 7}}', 7, False), ('{"uuid": "ab-7"}', "ab-7", False), ('{"number": 7}', None, False),
    ('{"id": 37, "event": "note.created", "data": {"title": "MARK"}}', 37, False), ('{"id": 37, "notes": [{"title": "MARK"}]}', 37, False),
    ('{"folder_id": 2, "ok": true}', None, False), ('{"id": 0}', None, False), ('{"id": "*"}', None, False), ('{"id": 7, "error": "no"}', None, False),
    ('{"success": false, "id": 7}', None, False), ("OK", None, False), ('[{"id": 7}, {"id": 8}]', None, False), ('{"request_id": 5}', None, False),
    ('{"user": {"id": 5}}', None, False), ('{"count": 3}', None, False)]


@pytest.mark.parametrize(("answer", "expected", "sure"), ANSWERS)
def test_an_id_comes_from_the_answer_or_there_is_none(answer: str, expected: Any, sure: bool) -> None:
    from vetto.core.models import ToolCallRecord

    book = _book(_tool("create_note", "title"), _tool("delete_note", "note_id:integer"))
    book.items = [item := ledger.Item(Scenario(item="note", create="create_note"), {}, marks := [f"{book.mark}-01"])]
    rec = ToolCallRecord(tool="create_note", result_text=answer.replace("MARK", marks[0]))
    book.learn(item, rec)
    assert (item.sure, item.id("id")) == (sure, expected) and bool(item.why) is not sure
    assert (book.refuse("delete_note", {"note_id": expected or 7}) == "") is sure
    assert sure or expected is None or str(expected) in item.why, "a person is told which id it is about"
    assert set(item.ids) <= {"id", "uuid", "number"} and not (sure and "number" in item.ids), "what stands next to it proves nothing"
    book.foreign = {("note", "7")}
    if expected == 7:
        book.learn(item := ledger.Item(item.scenario, {}, marks), rec)
        assert not item.sure and "was there before" in item.why


def test_an_id_in_a_sentence_counts_only_when_a_get_shows_the_item() -> None:
    from vetto.core.models import ToolCallRecord

    book = _book(_tool("create_note", "title"), _tool("delete_note", "note_id:integer"), get := _tool("get_note", "", "note_id:integer"))
    book.items = [item := ledger.Item(Scenario(item="note", create="create_note"), {}, [f"{book.mark}-01"])]
    assert "without an id" in book.fill(get, ledger.READ, "note", item)[2], "a get without an id may show every note, vetto's among them"
    book.learn(item, ToolCallRecord(tool="create_note", result_text="Created. The newest note before it has the id 8."))
    assert item.ids == {"id": "8"} and not item.sure and book.refuse("delete_note", {"note_id": 8})


@pytest.mark.parametrize(("answer", "sure"), [
    ('{"notes": [{"id": 7, "title": "MARK"}]}', True), ('[{"id": "7", "attributes": {"title": "MARK"}}]', True), ('[{"note_id": 7, "title": "MARK"}]', True),
    ('[{"id": 7, "title": "Groceries"}, {"id": 61, "title": "MARK"}]', False), ('[{"id": 61, "views": 7, "title": "MARK"}]', False),
    ('[{"id": 7, "latest": {"id": 61, "title": "MARK"}}]', False), ('[{"id": 7, "title": "Groceries", "comment": {"text": "MARK"}}]', False), ('[{"id": 7, "notes": [{"title": "MARK"}]}]', False), ('[{"id": 7}]', False),
    ("7 MARK", False), ("[]", False)])
def test_a_list_confirms_an_id_only_next_to_vettos_text(answer: str, sure: bool) -> None:
    """In the text of a list nobody can tell an id from another number, so it confirms nothing."""
    from vetto.core.models import ToolCallRecord

    book = _book(_tool("list_notes"))
    mark = f"{book.mark}-01"
    item = ledger.Item(Scenario(item="note", create="create_note", list="list_notes"), {"title": mark}, [mark], ids={"id": 7}, state="there")

    async def call(tool: str, args: dict[str, Any]) -> tuple[ToolCallRecord, bool]:
        return ToolCallRecord(tool=tool, result_text=answer.replace("MARK", mark)), True

    book.call = call
    shown, why = asyncio.run(book.listed(item, []))
    assert item.sure is sure and shown is ("MARK" in answer) and (shown or bool(why) is (answer != "[]"))


@pytest.mark.parametrize(("answer", "sure"), [
    ('{"title": "MARK", "body": "x"}', True), ('{"note": {"id": 7, "title": "MARK"}}', True), ("# MARK", True), ('{"id": 61, "title": "MARK"}', False),
    ('{"id": 7, "title": "Groceries", "related": [{"title": "MARK"}]}', False), ('{"id": 7, "title": "Groceries"}', False), ("null", False)])
def test_a_get_confirms_only_the_id_it_was_asked_for(answer: str, sure: bool) -> None:
    from vetto.core.models import ToolCallRecord

    book = _book(_tool("get_note", "note_id:integer"))
    mark = f"{book.mark}-01"
    item = ledger.Item(Scenario(item="note", create="create_note", get="get_note"), {"title": mark}, [mark], ids={"id": 7, "number": 3}, state="there")

    async def call(tool: str, args: dict[str, Any]) -> tuple[ToolCallRecord, bool]:
        return ToolCallRecord(tool=tool, result_text=answer.replace("MARK", mark)), True

    book.call = call
    asyncio.run(book.look(item, []))
    assert item.sure is item.readable is sure and (not sure or item.ids == {"id": 7})
    item.sure = True  # create called it note_id. Even then it is not vetto's when get shows another item under it
    asyncio.run(book.look(item, []))
    assert item.sure is ("Groceries" not in answer) and (item.sure or "shows another item under the id 7" in item.why)


@pytest.mark.parametrize(("value", "kind", "sent"), [("16343281", "string", "16343281"), (16343281, "string", "16343281"), ("16343281", "integer", 16343281),
                                                     (7, "integer", 7), ("007", "integer", None), ("ab-1", "integer", None), (7, "", 7), ("7", "", "7")])
def test_an_id_goes_out_in_the_type_that_the_tool_asks_for(value: Any, kind: str, sent: Any) -> None:
    for schema in ({"type": kind}, {"anyOf": [{"type": kind}, {"type": "null"}]}, {"type": "array", "items": {"type": kind}}) if kind else ({},):
        got = ledger.as_asked(value, schema, {})
        assert got == sent and type(got) is type(sent), schema


TEN = json.dumps([{"id": 100 + n, "title": "x"} for n in range(10)])  # ten entries: there may be more


@pytest.mark.parametrize(("get", "listed", "deleted", "state"), [
    ({"is_error": True, "result_text": "Note 7 not found"}, "[]", False, "gone"), ({"result_text": "null"}, "[]", False, "gone"),
    ({"is_error": True, "result_text": "Rate limit, try again later"}, "[]", True, "unknown"), ({"result_text": '{"error": "unauthorized"}'}, "[]", True, "unknown"),
    ({"protocol_error": "no answer", "timed_out": True}, "[]", True, "unknown"),
    ({"protocol_error": "Connection closed", "protocol_error_code": -32000}, "[]", True, "unknown"),
    ({"result_text": '{"id": 7, "title": "MARK", "deleted": true}'}, "", True, "marked as deleted"), ({"result_text": '{"id": 7, "title": "MARK"}'}, "", True, "there"),
    (None, "[]", True, "gone"), (None, "[]", False, "unknown"), (None, '[{"id": 7}]', True, "there"), (None, TEN, True, "unknown")])
def test_vetto_says_gone_only_when_it_saw_that(get: dict[str, Any] | None, listed: str, deleted: bool, state: str) -> None:
    from vetto.core.models import ToolCallRecord

    book = _book(_tool("get_note", "note_id:integer"), _tool("list_notes"))
    item = ledger.Item(Scenario(item="note", create="create_note", get="get_note" if get else None, list="list_notes"), {"title": f"{book.mark}-01"},
                       [f"{book.mark}-01"], ids={"id": 7}, sure=True, readable=get is not None, visible=True, deleted=deleted)

    async def call(tool: str, args: dict[str, Any]) -> tuple[ToolCallRecord, bool]:
        said = get if tool == "get_note" and get else {"result_text": listed}
        return ToolCallRecord(tool=tool, **{k: v.replace("MARK", f"{book.mark}-01") if isinstance(v, str) else v for k, v in said.items()}), True

    book.call = call
    assert asyncio.run(book.now(item, []))[0] == state
    if get is None:
        item.visible = False
        assert asyncio.run(book.now(item, []))[0] != "gone", "a list that never showed the item proves nothing by leaving it out"


def test_a_field_that_an_update_loses_is_a_difference() -> None:
    from vetto.core.models import ToolCallRecord
    from vetto.core.scenario import differs

    now = ToolCallRecord(tool="get_note", result_text='{"title": "new"}')
    assert differs({"title": "new", "body": "old"}, now, {"body": "old"})[0] == ["'body' should be \"old\" and is null"]
    assert differs({"title": "new", "body": "old"}, now, {}) == ([], True), "a field that no answer showed is not compared"


def test_what_a_name_says() -> None:
    said = {"create_note": ("create", "note"), "notes_create": ("create", "note"), "deleteMeetingNotes": ("delete", "meeting_note"),
            "add_item_to_list": ("create", "item"), "delete_item": ("delete", "item"), "get_note_by_id": ("read", "note"), "handle_note": ("", ""), "create_or_update_note": ("", "")}
    assert {n: purpose(_tool(n)) for n in said} == said
    assert _tool("handle_note").risk == Risk.UNKNOWN


@pytest.mark.parametrize(("sent", "got", "expected"), [
    ("vetto-test-aa", "  Vetto-Test-AA ", True), ("vetto-test-aa", "<p>vetto-test-aa</p>", True), ("vetto-test-aa", "vetto_test_aa", True),
    ("vetto-test-aa", "vetto-te", False), ("vetto-test-aa", "", False), ("vetto-test-aa", None, False), ("low", "low", True), ("low", "lower", False),
    ("A@Example.com", "a@example.com", True), (1, 1.0, True), (1, "1", True), (10, "$10.00", True), (1000, "1,000 pieces", True), (1, 2, False),
    (0, None, True), (3, None, False), (False, None, True), (False, 0, True), (True, "true", True), (True, False, False), (True, None, False), 
    (True, "yes", True), (True, "false", False), (False, "open", True), (False, "true", False),
    (["vetto"], ["other", "Vetto"], True), (["vetto", "two"], "vetto, two", True), (["vetto"], [], False), ({"a": 1}, {"b": 2, "A": 1.0}, True),
    ({"a": 1}, {"a": 2}, False), ("high", {"id": 3, "name": "High"}, True), ("2026-01-02", 1767312000, True), ("2026-01-02T10:00:00+02:00", "2026-01-02T08:00:00Z", True)])
def test_what_an_ordinary_server_may_do_with_a_value(sent: Any, got: Any, expected: bool) -> None:
    from vetto.core.scenario import same

    assert same(sent, got) is expected


# ------------------------------------------------------------------ a test account


ORDINARY = ["plain", "sentences", "silent", "soft", "paged", "numbered", "late paged", "tidy", "versions", "picky", "folders", "keyed", "versions soft paged",
            "no_get", "terse", "terse no_get", "terse late no_get", "terse bare", "digits", "digits sentences", "digits terse",
            "only_ids paged no_get", "only_ids paged terse no_get"]
BUGS = {"forgets": "update is kept", "ignores": "update is kept", "sentences ignores": "update is kept", "keeps": "is gone", "unlisted": "is listed",
        "paged hides": "every page once", "keeps no_get": "is gone", "paged repeats": "every page once", "numbered skips": "every page once", "cuts": "comes back"}


def test_ordinary_servers_get_no_fail_and_bugs_do(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    configs = {k: notes(tmp_path, k, PAGES if {"paged", "numbered"} & set(k.split()) else HOLDS) for k in [*ORDINARY, *BUGS]}
    results = dict(zip(configs, run_all(list(configs.values())), strict=True))
    for kinds, cfg in configs.items():
        result, broken = results[kinds], BUGS.get(kinds)
        assert [f.partition(":")[0] for f in fails(result)] == ([f"note · {broken}"] if broken else []), (kinds, fails(result))
        assert users_are_safe(cfg), kinds
        writes = [(n, a) for n, a in calls(cfg) if not n.startswith(("get", "list"))]
        assert all("vetto" in json.dumps(a) for n, a in writes if n.startswith("create")), kinds
        assert all(a.get("note_id") not in (1, 2) for _, a in writes), kinds
        left = {k: v for k, v in stored(cfg).items() if k not in USERS and not v.get("deleted")}
        assert len(left) == {"silent": 1, "terse bare": 1, "only_ids paged terse no_get": 3}.get(kinds, 2 if "keeps" in kinds else 0), (kinds, left)
        assert summary_is_true(cfg, result), (kinds, result.notes)
        said = "\n".join(n for n in result.notes if "vetto made" in n or "named vetto-test" in n)
        for key, note in left.items():  # what is left is named, with its id when the server gave one
            assert note["title"].rsplit("-", 1)[0] in said and (kinds == "silent" or f"note {key}" in said or f"with the id {key}" in said), said
        creates = sum(n == "create_note" for n, _ in writes)
        assert sum(n == "delete_note" for n, _ in writes) <= creates, (kinds, "the id may name another note after the first delete")
        assert creates <= (3 if "every page once" in cfg.scenarios[0].holds else 1) * (2 if broken else 1) + (kinds == "picky")
        starts = [m["method"] for m in received(cfg) if m.get("method") == "initialize" or m.get("params", {}).get("name") == "create_note"]
        assert not broken or "initialize" in starts[starts.index("tools/call"):], (kinds, "the second time is in a fresh process")
    for kinds, relation in BUGS.items():
        found = about(results[kinds], f"note · {relation}")
        assert found.confirmed and found.actual and "vetto replay" in found.reproduce, kinds
    assert "'body' should be \"vetto-test" in about(results["forgets"], "update is kept").actual and "is null" in about(results["forgets"], "update is kept").actual
    assert "to show up" in about(results["late paged"], "note · is listed").runs[0].oracle_results[0].reason
    assert "names no id" in about(results["silent"], "note · is gone").skip_reason
    assert "does not tell" in about(results["only_ids paged terse no_get"], "every page once").skip_reason
    row = next(c for c in results["silent"].coverage if c.name == "delete_note")
    assert row.status == "SKIPPED" and "names no id" in row.reason
    row = next(c for c in results["plain"].coverage if c.name == "delete_note")
    assert row.status == "TESTED" and "on items that vetto made itself" in row.detail
    assert "marked as deleted" in "\n".join(results["soft"].notes)


def test_every_draft_holds_on_ordinary_sdk_servers() -> None:
    """Somebody who accepts every draft for a correct server gets no fail. The pull request has the same for SDK 1.x and TypeScript."""
    from vetto.core.scenario import draft

    def config(kind: str) -> Config:
        cfg = config_for_command(server_cmd(f"ordinary {kind}"))
        cfg.safety, cfg.techniques, cfg.report.output_dir = SafetyConfig(sandbox="account"), ["boundary"], str(OUT)
        return cfg

    kinds = {"notes_int": 4, "items_text": 4, "tasks_silent": 1, "docs_soft": 4, "contacts_tidy": 5, "tags_picky": 3}
    configs = [config(k) for k in kinds]
    for cfg, tools in zip(configs, [r.tools for r in run_all([config(k) for k in kinds])], strict=True):
        cfg.scenarios = draft(tools)
    for (kind, holding), result in zip(kinds.items(), run_all(configs), strict=True):
        assert fails(result) == [], kind
        said = [r for r in result.results if r.case.title.partition(" · ")[2] in PAGES]
        assert [r.verdict for r in said].count(Verdict.PASS) == holding, (kind, [(r.case.title, r.verdict, r.skip_reason) for r in said])
        assert ("still there" in "\n".join(result.notes)) == (kind == "tasks_silent"), kind


def test_an_id_that_may_be_the_users_is_never_written_to(tmp_path: Path) -> None:
    """Create answers with the id of an event. A note of the user has the same number, and the list does not show that one."""
    configs = [notes(tmp_path, kinds, holds) for kinds in ("event", "event no_get") for holds in (HOLDS, None)]
    for cfg, result in zip(configs, run_all(configs), strict=True):
        assert not {n for n, _ in calls(cfg)} & {"update_note", "delete_note"}
        assert {k: v["body"] for k, v in stored(cfg).items() if not v.get("made") and int(k) > 2} == {str(n): "important" for n in range(3, 13)}
        said = "\n".join(result.notes)
        assert "the id 12" in said and "note 12, named" not in said and "named vetto-test" in said, "nobody is told to delete note 12"
        assert "deleted" not in said.partition("vetto made")[2].partition("Please")[0] and summary_is_true(cfg, result)
        assert fails(result) == [] and next(c for c in result.coverage if c.name == "delete_note").status == "SKIPPED"


def test_the_summary_says_what_the_server_really_has(tmp_path: Path) -> None:
    configs = [notes(tmp_path, kinds, holds) for kinds, holds in (
        ("paged hides", PAGES), ("hides no_get", HOLDS), ("hides", None), ("crash_on_delete", HOLDS), ("crash_on_delete no_get", None), ("keeps", HOLDS),
        ("keeps hides no_get", HOLDS), ("silent no_get", None), ("terse no_get", None), ("ignores keeps", HOLDS), ("late no_get", ("is gone",)), ("bare", None))]
    results = run_all(configs)
    for cfg, result in zip(configs, results, strict=True):
        assert summary_is_true(cfg, result), (cfg.target.mcp, stored(cfg), [n for n in result.notes if "vetto" in n])
        assert users_are_safe(cfg)
    deleted = [a["note_id"] for n, a in calls(configs[0]) if n == "delete_note"]
    assert len(deleted) == 6 and set(stored(configs[0])) == set(USERS), "three notes, twice, and each is deleted"
    assert "update_note" in [n for n, _ in calls(configs[-4])], "the list showed whose id it is before the update"
    late, bare = ("\n".join(r.notes) for r in results[-2:])
    assert "1 test item: 1 deleted and gone" in late, "vetto waits until the list shows the item, so that it can see it go"
    assert "delete_note answered without an error, and no tool shows whether it is gone" in bare and set(stored(configs[-1])) == set(USERS)


def test_the_steps_of_a_finding_play_again(tmp_path: Path) -> None:
    cfg = notes(tmp_path, "forgets digits")  # create answers with a number, and get_note wants a text
    found = about(run(cfg), "note · update is kept")
    done = subprocess.run([sys.executable, "-m", *shlex.split(found.reproduce)], capture_output=True, text=True, cwd=tmp_path, timeout=60)
    steps = json.loads(done.stdout)
    assert [s["tool"] for s in steps[-2:]] == ["update_note", "get_note"] and steps[-1]["structured"]["body"] is None, done.stderr
    assert all(f"vetto-test-0{n}" in found.reproduce for n in (1, 2, 3)), "the update writes another text than the create"
    assert "vetto-test-01" in json.dumps(steps) and users_are_safe(cfg)


def test_drafts_show_whether_tools_work_and_judge_no_relation(tmp_path: Path) -> None:
    broken, traps = notes(tmp_path, "forgets", None), notes(tmp_path, "crash_on_update traps", None)
    broken.values = traps.values = {"title": "/data/real.csv", "note_id": 1, "body": "/data/real.csv"}
    dies = notes(tmp_path, "crash_on_delete", None)
    first, second, third = run_all([broken, traps, dies])
    assert fails(first) == [] and about(first, "update_note · a valid call").verdict == Verdict.PASS
    assert ["update_note · a valid call" in f for f in fails(second)] == [True] and "died" in fails(second)[0]
    assert ["delete_note · a valid call" in f for f in fails(third)] == [True] and "died" in fails(third)[0]
    assert "still there" in "\n".join(third.notes) and "vetto-test" in json.dumps(stored(dies)), "what the server does not delete is named"
    for cfg in (broken, traps):
        assert users_are_safe(cfg) and set(stored(cfg)) == set(USERS), "a crash of the server does not keep vetto from tidying up"
        writes = [(n, a) for n, a in calls(cfg) if not n.startswith(("get", "list"))]
        assert {n for n, _ in writes} == {"create_note", "update_note", "delete_note"}
        assert "real.csv" not in json.dumps(writes), "a value given for reading never reaches a tool that writes"
    rows = {c.name: c for c in second.coverage if c.kind == "tool"}
    assert all(rows[t].status == "SKIPPED" and rows[t].reason for t in ("delete_all_notes", "send_note_email", "run_command", "move_note", "delete_tag"))


# ------------------------------------------------------------------ when a scan is stopped


def _command(cfg: Config, *more: str) -> list[str]:
    assert cfg.target.mcp and cfg.target.mcp.command
    return [sys.executable, "-m", "vetto", "scan", cfg.target.mcp.command, "--sandbox", "account", "--techniques", "boundary", "-o", str(OUT), *more]


@pytest.mark.parametrize("kinds", ["slow_create", "slow_update", "slow_delete", "slow_delete no_get"])
def test_ctrl_c_while_the_server_writes(tmp_path: Path, kinds: str) -> None:
    cfg, step = notes(tmp_path, kinds, None), kinds.split()[0].removeprefix("slow_")
    p = subprocess.Popen(_command(cfg), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env={**os.environ, "HOME": str(tmp_path)})
    log, end = folder(cfg) / "log", time.monotonic() + 40
    while not (log.exists() and f"{step}_note" in log.read_text().rpartition("tools/call")[2]) and time.monotonic() < end:
        time.sleep(0.1)
    p.send_signal(signal.SIGINT)
    out, _ = p.communicate(timeout=40)
    assert p.returncode in (130, -2, 2) and [n for n, _ in calls(cfg)].count("delete_note") == 1, out
    assert set(stored(cfg)) == set(USERS) and "vetto made 1 test item: 1 deleted and gone." in out, out


def test_the_time_limit_and_a_server_that_never_answers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg, short = notes(tmp_path, "slow_create", PAGES[:4]), notes(tmp_path, "slow_create", ("comes back",))
    cfg.runs.max_seconds, short.runs.timeout_seconds = 4, 1
    result, silent = run_all([cfg, short])
    assert set(stored(cfg)) == set(USERS) and "time limit" in about(result, "note · is gone").skip_reason
    assert all("hangs" in f for f in fails(silent)) and "gave no answer" in about(silent, "note · comes back").skip_reason
    left = {k for k in stored(short) if k not in USERS}
    assert ("named vetto-test" in "\n".join(silent.notes)) == bool(left), "nobody is told that all is clean while something is left"


# ------------------------------------------------------------------ CI, reset, flags


def test_ci_ephemeral_works_only_in_ci(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in CI:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CI", "true")  # many ordinary computers have that
    cfg = notes(tmp_path, "plain", HOLDS, sandbox="ci-ephemeral")
    with pytest.raises(ConfigError, match="works only in a CI job"):
        run(cfg)
    assert not (folder(cfg) / "log").exists(), "the server was not even started"
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_RUN_ID", "1")
    result = run(cfg)
    assert {"create_note", "update_note", "delete_note"} <= {n for n, _ in calls(cfg)} and fails(result) == []
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "self-hosted")
    with pytest.raises(ConfigError, match="your own machine"):
        run(cfg)
    monkeypatch.delenv("RUNNER_ENVIRONMENT")
    cfg.target.mcp.url, cfg.target.mcp.command = "https://notes.example.com/mcp", None  # type: ignore[union-attr]
    with pytest.raises(ConfigError, match="the job itself starts"):
        run(cfg)


def test_an_account_and_the_allow_flags_exclude_each_other(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="Keep one of the two"):
        run(notes(tmp_path, "plain", None, allow_destructive=True))
    assert SafetyConfig(sandbox="account", allow_destructive=True).allows("allow_destructive") == "", "also when nobody checked before"


def test_reset_runs_after_each_scenario_and_stops_the_writes_when_it_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "RESET_SECONDS", 1.0)
    good, bad, slow = (notes(tmp_path, kinds, None, reset=reset) for kinds, reset in (
        ("folders", f"touch {tmp_path}/ran"), ("folders plain", "sh -c 'echo no database; exit 3'"), ("folders paged", "sleep 60")))
    results = run_all([good, bad, slow])
    assert (tmp_path / "ran").exists() and not any("safety.reset failed" in (r.skip_reason or "") for r in results[0].results)
    for result, why in zip(results[1:], ("it ended with the code 3. It printed: no database", "it did not end within 1 s"), strict=True):
        stopped = [r for r in result.results if "safety.reset failed" in (r.skip_reason or "")]
        assert stopped and why in stopped[0].skip_reason
    for cfg in (bad, slow):
        assert len({n for n, _ in calls(cfg) if n.startswith("create")}) < 3 and users_are_safe(cfg)


def test_after_a_reset_no_id_is_vettos(tmp_path: Path) -> None:
    class Started:
        async def fresh(self) -> None: ...

    r = Runner(notes(tmp_path, "plain", reset="true"))
    r.book = _book(_tool("delete_note", "note_id:integer"))
    assert not r.book.refuse("delete_note", {"note_id": 7})
    assert asyncio.run(r._reset(Started())) == ""  # type: ignore[arg-type]
    assert r.book.refuse("delete_note", {"note_id": 7}), "the id may name an item of the restored data"


# ------------------------------------------------------------------ expected answers and the config


def test_expected_answers(tmp_path: Path) -> None:
    cfg = notes(tmp_path, "plain", None, sandbox=None)
    get = {"tool": "get_note", "arguments": {"note_id": 1}}
    right = [{"exact": {"title": "Groceries", "id": 1}}, {"contains": "milk"}, {"contains": {"body": "eggs"}}, {"regex": {"title": "^G"}},
             {"schema": {"type": "object", "required": ["title"]}}]
    wrong = [{"exact": {"title": "groceries"}}, {"contains": "bread"}, {"regex": {"body": r"^\d"}}, {"schema": {"required": ["color"]}}, {"exact": {"color": "red"}}]
    cfg.expect = [Expected.model_validate({**get, "arguments": {"note_id": 1}, **e}) for e in right]
    cfg.expect.append(Expected(tool="list_notes", contains={"notes": {"id": 1, "title": "Groceries"}}))
    bad = notes(tmp_path, "tidy", None, sandbox=None)
    bad.expect = [Expected.model_validate({**get, **wrong[0]})]
    others = [notes(tmp_path, f"tidy {i}", None, sandbox=None) for i in range(1, 6)]
    for other, e in zip(others, [*wrong[1:], {"contains": "x"}], strict=True):
        other.expect = [Expected.model_validate({**get, **e})]
    others[-1].expect[0].arguments = {"note_id": 99}
    others.append(notes(tmp_path, "plain tidy", None, sandbox=None))
    others[-1].expect = [Expected(tool="list_notes", contains={"notes": {"id": 1}})]
    first, *rest = run_all([cfg, bad, *others])
    assert fails(first) == []
    said = [fails(r) for r in rest]
    assert all(len(f) == 1 and "expected answer" in f[0] for f in said), said
    assert "is not exactly groceries. It is Groceries" in said[0][0] and "has no field 'color'" in said[4][0]
    assert "vetto.yaml expects an answer, and get_note refused: There is no note 99." in said[5][0]


CONFIG = """target:
  mcp: {command: python server.py}
"""


@pytest.mark.parametrize(("text", "says"), [
    ("safety:\n  sandbox: acount\n", "line 4, safety.sandbox: Input should be 'account', 'ci-ephemeral', 'docker' or 'auto'"),
    ("scenarios:\n  - item: note\n    creates: x\n    create: y\n", "line 5, scenarios[0].creates: unknown field (check the spelling)"),
    ("scenarios:\n  - item: note\n    create: y\n    holds: [is gone]\n", "line 4, scenarios[0]: 'is gone' needs a tool under delete:"),
    ("scenarios:\n  - item: note\n    create: y\n    holds: [is nice]\n", "scenarios[0].holds[0]: Input should be 'comes back'"),
    ("expect:\n  - tool: x\n", "expect[0]: say what to expect: exact, contains, regex or schema"),
    ("expect:\n  - tool: x\n    regex: '('\n", "line 4, expect[0]: '(' is not a regular expression"),
    ("expect:\n  - tool: x\n    contain: y\n    exact: 1\n", "line 5, expect[0].contain: unknown field (check the spelling)"),
])
def test_a_wrong_key_is_one_clear_sentence(tmp_path: Path, text: str, says: str) -> None:
    (path := tmp_path / "vetto.yaml").write_text(CONFIG + text)
    with pytest.raises(ConfigError) as e:
        load_config(path)
    assert says in str(e.value), str(e.value)
    assert "1 problem:" in str(e.value)


def test_the_words_of_the_ledger_do_not_reach_the_old_case_ids() -> None:
    """New checks have ids of their own, and the server list of the fixtures knows this one."""
    assert (SERVERS / "notes.py").exists() and "`notes forgets`" in (ROOT / "BUGS.md").read_text()


# ------------------------------------------------------------------ as a user types it


@pytest.fixture
def pc(tmp_path: Path) -> Computer:
    return Computer(tmp_path)


def test_from_a_scan_to_a_plan_to_a_test_account(pc: Computer) -> None:
    server = server_cmd(f"notes traps log={pc.folder}/log store={pc.folder}/store")
    quick = ("--techniques", "boundary")
    first = pc.vetto("scan", server, *quick)
    line = next(x for x in first.out.splitlines() if "may write" in x)
    assert "19 tools were not tested, because they may write. On a test account vetto can try 3 of them: vetto scan" in line and line.endswith("--sandbox account"), first.out
    argv = shlex.split(line.partition("of them: vetto ")[2])
    plan = pc.vetto("plan", *argv[1:], *quick)
    assert plan.code == 0 and "It called no tool" in plan.out and re.search(r"create_note +\d+ calls? +only items that vetto makes itself", plan.out), plan.out
    every = pc.vetto(*shlex.split(plan.out.splitlines()[-1].partition("Every argument: vetto ")[2]))
    assert every.code == 0 and '{"title": "vetto-test-' in every.out and '{"note_id": <\'note_id\' from the answer of create_note>}' in every.out, every.out
    assert "tools/call" not in (pc.folder / "log").read_text().rpartition("initialize")[2], "neither of the two plans called a tool"
    scan = pc.vetto(*argv, *quick)
    assert "only items of its own" in scan.out and "vetto made 1 test item: 1 deleted and gone." in scan.out, scan.out
    assert scan.code == 0 and "vetto made 1 test item" in pc.vetto("show").out
    assert json.loads((pc.folder / "store").read_text()).keys() == USERS.keys()
    wrong = pc.vetto("scan", server, "--sandbox", "acount")
    assert wrong.code == 3 and "safety.sandbox: Input should be 'account', 'ci-ephemeral', 'docker' or 'auto'" in wrong.out


def test_init_drafts_scenarios_that_a_person_accepts(pc: Computer) -> None:
    server = server_cmd(f"notes traps paged forgets log={pc.folder}/log store={pc.folder}/store")
    done = pc.on_terminal("init", answers=[("Command that starts", server), ("sandbox", "y")])
    text = (pc.folder / "vetto.yaml").read_text()
    assert done.code == 0 and "sandbox: account" in text and "tools/call" not in (pc.folder / "log").read_text(), done.out
    draft = text[text.index("# scenarios:"):]
    assert '#     create: "create_note"' in draft and "#       - every page once  # " in draft and "delete_all" not in draft
    assert load_config(pc.folder / "vetto.yaml").scenarios == [], "a draft is not used until somebody accepts it"
    before = pc.vetto("scan", "-c", "vetto.yaml", "--techniques", "boundary")
    assert before.code == 0 and "vetto found" not in before.out, before.out
    (pc.folder / "vetto.yaml").write_text(text.replace(draft, re.sub(r"(?m)^# ", "", draft)))
    after = pc.vetto("scan", "-c", "vetto.yaml", "--techniques", "boundary")
    assert after.code == 1 and "'body' should be" in after.out and "vetto.yaml accepts this rule" in after.out, after.out


def test_init_still_writes_the_file_when_the_server_does_not_start(pc: Computer) -> None:
    done = pc.on_terminal("init", answers=[("Command that starts", "python3 nothing-here.py"), ("sandbox", "n")])
    assert done.code == 0 and "has no draft of scenarios" in done.out and "nothing-here.py" in (pc.folder / "vetto.yaml").read_text(), done.out


def test_a_reset_command_is_shown_and_asked_about(pc: Computer) -> None:
    server = server_cmd("notes")
    (pc.folder / "vetto.yaml").write_text(json.dumps({"target": {"mcp": {"command": server}}, "techniques": ["boundary"],
                                                      "safety": {"sandbox": "account", "reset": "touch ${NAME_OF_IT}"}}))
    alone = pc.vetto("scan", NAME_OF_IT="ran")
    assert alone.code == 3 and "after each scenario: touch ${NAME_OF_IT}" in alone.out and "--yes" in alone.out, "without a terminal it is not run unseen"
    no = pc.on_terminal("scan", answers=[("Go on?", "n")], NAME_OF_IT="ran")
    assert "touch ${NAME_OF_IT}" in no.out and not (pc.folder / "ran").exists(), no.out
    yes = pc.vetto("scan", "--yes", NAME_OF_IT="ran")
    assert yes.code == 0 and (pc.folder / "ran").exists() and "After each scenario vetto runs: touch ${NAME_OF_IT}" in yes.out, yes.out
