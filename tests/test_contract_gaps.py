"""allOf merging, pattern values, XML-safe JUnit, and one-session replay of multi-step findings."""

from __future__ import annotations

import json
import subprocess
import sys
import xml.dom.minidom

import pytest

from tests.conftest import ROOT, server_cmd
from vetto.config import config_for_command
from vetto.core.models import TargetKind, TestCase, ToolCall
from vetto.reporting.ci import escape, quoteattr
from vetto.schema.analysis import flatten_all_of, is_valid, string_for_pattern, tool_probes, valid_value
from vetto.targets.mcp_server import MCPServerTarget

TWO_PARTS = {"allOf": [
    {"type": "object", "properties": {"a": {"type": "integer", "minimum": 1}}, "required": ["a"]},
    {"properties": {"b": {"type": "string"}, "a": {"maximum": 3}}, "required": ["b"]},
]}


def test_all_of_keeps_every_required_field() -> None:
    value, confident = valid_value(TWO_PARTS, TWO_PARTS)
    assert set(value) == {"a", "b"} and confident
    assert is_valid(value, TWO_PARTS)[0]


def test_all_of_merges_bounds_and_properties() -> None:
    merged = flatten_all_of(TWO_PARTS, TWO_PARTS)
    assert merged["required"] == ["a", "b"]
    assert valid_value(merged["properties"]["a"], TWO_PARTS)[0] in (1, 2, 3)


def test_all_of_at_the_top_of_a_tool_schema_gets_probes() -> None:
    tp = tool_probes(TWO_PARTS)
    assert tp.base_confident and set(tp.base_args) == {"a", "b"}
    assert {p.field for p in tp.probes} >= {"a", "b"}


def test_all_of_through_a_ref() -> None:
    root = {"$defs": {"Id": {"type": "string", "minLength": 3}},
            "type": "object", "properties": {"x": {"allOf": [{"$ref": "#/$defs/Id"}, {"maxLength": 5}]}},
            "required": ["x"]}
    tp = tool_probes(root)
    assert tp.base_confident and 3 <= len(tp.base_args["x"]) <= 5


@pytest.mark.parametrize("pattern", [
    r"^ORD-\d{6}$", r"^[A-Z]{3}$", r"^(foo|bar)-\d+$", r"^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$",
    r"^\w{2}(-\w{2})?$", r"^v\d+\.\d+\.\d+$", r"^[^0-9a-z]{3}$",
])
def test_string_for_pattern_matches(pattern: str) -> None:
    import re

    v = string_for_pattern(pattern)
    assert v is not None and re.search(pattern, v)


def test_string_for_pattern_respects_lengths() -> None:
    assert len(string_for_pattern(r"^x+$", 5, 8) or "") == 5
    assert string_for_pattern(r"^ORD-\d{6}$", 0, 4) is None
    assert string_for_pattern("(") is None


def test_pattern_field_gets_a_confident_valid_value() -> None:
    schema = {"type": "object", "properties": {"order": {"type": "string", "pattern": r"^ORD-\d{6}$"}},
              "required": ["order"]}
    tp = tool_probes(schema)
    assert tp.base_confident and tp.base_args == {"order": "ORD-000000"}


def test_junit_text_with_control_characters_is_valid_xml() -> None:
    doc = f"<a b={quoteattr('q\x1b[31m\x00')}>{escape('t\x07<&\ufffe')}</a>"
    xml.dom.minidom.parseString(doc)
    assert "\\x1b" in doc and "\\x07" in doc


def _target() -> MCPServerTarget:
    cfg = config_for_command(server_cmd("buggy_orders")).target.mcp
    assert cfg
    return MCPServerTarget(cfg)


def test_single_call_reproduces_with_vetto_call() -> None:
    case = TestCase(technique="t", title="t", rationale="", target_kind=TargetKind.MCP_SERVER,
                    calls=[ToolCall(tool="get_order", arguments={"order_id": "x"})])
    assert _target().reproduce(case).startswith("vetto call ")


def test_sequences_and_concurrency_reproduce_in_one_session() -> None:
    calls = [ToolCall(tool="create_order", arguments={"item": "a", "quantity": 1}, capture_as="id"),
             ToolCall(tool="get_order", arguments={"order_id": "x"}, use_captures={"order_id": "id"})]
    seq = TestCase(technique="t", title="t", rationale="", target_kind=TargetKind.MCP_SERVER, calls=calls)
    line = _target().reproduce(seq)
    assert line.startswith("vetto replay ") and "\n" not in line and '"use_captures"' in line
    conc = seq.model_copy(update={"meta": {"concurrent": True}})
    assert _target().reproduce(conc).endswith(" --concurrent")


def test_replay_keeps_state_between_steps() -> None:
    """The printed line for 'create, delete, read' must show the planted bug: the deleted order comes back."""
    steps = [{"tool": "create_order", "arguments": {"item": "pen", "quantity": 2}, "capture_as": "id"},
             {"tool": "delete_order", "arguments": {"order_id": "?"}, "use_captures": {"order_id": "id"}},
             {"tool": "get_order", "arguments": {"order_id": "?"}, "use_captures": {"order_id": "id"}}]
    r = subprocess.run([sys.executable, "-m", "vetto", "replay", server_cmd("buggy_orders"), json.dumps(steps)],
                       cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    created = json.loads(out[0]["result_text"])["id"]
    assert out[2]["arguments"] == {"order_id": created}
    assert json.loads(out[2]["result_text"])["deleted"] is True


def test_replay_rejects_bad_steps() -> None:
    r = subprocess.run([sys.executable, "-m", "vetto", "replay", server_cmd("buggy_orders"), "{}"],
                       cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert r.returncode == 3
