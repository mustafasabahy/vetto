"""ID harvesting: which values are taken, which tools get them, and which never do."""

from __future__ import annotations

from typing import Any

import anyio

from vetto.config import Config, Redactor
from vetto.core.models import (
    CaseResult,
    CoverageRow,
    RunResult,
    Severity,
    TargetKind,
    TestCase,
    ToolCallRecord,
    ToolSpec,
    Verdict,
)
from vetto.core.runner import Runner
from vetto.harvest import Harvest, collect, harvest, noun_of
from vetto.safety import classify


def spec(name: str, props: dict[str, Any], required: list[str], read_only: bool | None = True) -> ToolSpec:
    t = ToolSpec(name=name, input_schema={"type": "object", "properties": props, "required": required},
                 read_only_hint=read_only)
    t.risk, t.risk_reason = classify(t)
    return t


def cfg(**examples: dict[str, Any]) -> Config:
    return Config.model_validate({"target": {"kind": "mcp_server", "mcp": {"command": "x"}}, "examples": examples})


def fake(responses: dict[str, str]) -> tuple[Any, list[str]]:
    seen: list[str] = []

    async def call(tool: str, args: dict[str, Any]) -> tuple[ToolCallRecord, bool]:
        seen.append(tool)
        return ToolCallRecord(tool=tool, arguments=args, result_text=responses.get(tool, "{}")), True
    return call, seen


ID = {"type": "string"}


def test_noun_of() -> None:
    assert noun_of("list_notes") == "note"
    assert noun_of("getNoteById") == "note"
    assert noun_of("search_documents") == "document"


def test_collect_takes_identifiers_only() -> None:
    h = Harvest()
    collect({"notes": [{"id": "n1", "title": "secret plans", "owner_id": 7, "done": True}]}, "", h)
    assert h.values == {"id": [("n1", "note")], "owner_id": [(7, "note")]}


def test_ids_flow_from_list_into_get() -> None:
    tools = [spec("list_notes", {}, []), spec("get_note", {"note_id": ID}, ["note_id"])]
    call, _ = fake({"list_notes": '{"notes": [{"id": "n-123456"}]}'})
    h = anyio.run(harvest, call, tools, cfg())
    assert h.examples == {"get_note": {"note_id": "n-123456"}}
    assert h.sources["get_note"] == "list_notes"


def test_never_feeds_a_tool_that_writes() -> None:
    tools = [spec("list_notes", {}, []), spec("delete_note", {"note_id": ID}, ["note_id"], read_only=None)]
    call, _ = fake({"list_notes": '{"notes": [{"id": "n-123456"}]}'})
    assert anyio.run(harvest, call, tools, cfg()).examples == {}


def test_user_examples_win_and_skip_the_calls() -> None:
    tools = [spec("list_notes", {}, []), spec("get_note", {"note_id": ID}, ["note_id"])]
    call, seen = fake({"list_notes": '{"notes": [{"id": "n-123456"}]}'})
    h = anyio.run(harvest, call, tools, cfg(get_note={"note_id": "mine"}))
    assert h.examples == {} and seen == []


def test_ids_of_another_noun_are_not_used() -> None:
    tools = [spec("list_users", {}, []), spec("get_invoice", {"invoice_id": ID}, ["invoice_id"])]
    call, _ = fake({"list_users": '{"users": [{"id": "u-123456"}]}'})
    assert anyio.run(harvest, call, tools, cfg()).examples == {}


def test_wrong_type_is_not_used() -> None:
    tools = [spec("list_notes", {}, []), spec("get_note", {"note_id": {"type": "integer"}}, ["note_id"])]
    call, _ = fake({"list_notes": '{"notes": [{"id": "n-123456"}]}'})
    assert anyio.run(harvest, call, tools, cfg()).examples == {}


def test_failed_listing_is_ignored() -> None:
    tools = [spec("list_notes", {}, []), spec("get_note", {"note_id": ID}, ["note_id"])]

    async def call(tool: str, args: dict[str, Any]) -> tuple[ToolCallRecord, bool]:
        return ToolCallRecord(tool=tool, result_text='{"notes": [{"id": "n-1"}]}', is_error=True), True
    assert anyio.run(harvest, call, tools, cfg()).examples == {}


def test_redactor_masks_long_values_only() -> None:
    r = Redactor()
    r.add_literal("n-123456", "<harvested:id>")
    r.add_literal("7", "<harvested:id>")
    assert r.text("get n-123456 page 7") == "get <harvested:id> page 7"


def test_a_value_that_is_also_a_word_of_the_report_does_not_break_the_report() -> None:
    """A server offered today's date as a completion. It was hidden in started_at too, and the scan ended without a report."""
    run = RunResult(vetto_version="1", target={"command": "x"}, target_kind=TargetKind.MCP_SERVER, seed=1, verdict="NOT READY",
                    tools=[spec("export_board_list", {}, [])], notes=["read board and n-123456 at medium on 2030-01-02"],
                    coverage=[CoverageRow(kind="tool", name="export_board_list", status="SKIPPED")])
    run.results = [CaseResult(case=TestCase(technique="boundary", title="medium", rationale="", target_kind=TargetKind.MCP_SERVER), verdict=Verdict.SKIPPED)]
    runner = Runner(cfg())
    for value in (run.started_at.date().isoformat(), "medium", "SKIPPED", "NOT READY", "boundary", "mcp_server", "board_", "n-123456"):
        runner.redactor.add_literal(value, "<harvested:value>")
    out = runner._redact(run)
    assert (out.started_at, out.verdict, out.coverage[0].status, out.results[0].severity) == (run.started_at, "NOT READY", "SKIPPED", Severity.MEDIUM)
    assert out.results[0].case.technique == "boundary" and out.tools[0].name == "export_board_list"
    assert out.notes == ["read board and <harvested:value> at <harvested:value> on 2030-01-02"]


def test_scans_that_run_at_the_same_time_keep_their_own_examples() -> None:
    import asyncio

    from vetto.schema.analysis import set_examples, tool_probes

    async def one(value: str) -> Any:
        set_examples({"get_note": {"note_id": value}})
        await asyncio.sleep(0)
        return tool_probes({"type": "object", "properties": {"note_id": ID}, "required": ["note_id"]}, "get_note").base_args

    async def both() -> list[Any]:
        return await asyncio.gather(one("a"), one("b"))

    assert asyncio.run(both()) == [{"note_id": "a"}, {"note_id": "b"}]
