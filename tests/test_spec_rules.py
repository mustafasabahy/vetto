"""The rules vetto runs are the ones in docs/spec-rules.md, word for word, and only for their versions."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from vetto.core.models import Evidence
from vetto.core.toolspec import name_problem, schema_problem, usable_schema
from vetto.rules import RULES, applies, cite

CATALOG = Path(__file__).resolve().parent.parent / "docs" / "spec-rules.md"


def catalog() -> dict[str, list[str]]:
    rows = {}
    for line in CATALOG.read_text(encoding="utf-8").splitlines():
        if m := re.match(r"\| `([A-Z]+(?:-[A-Z0-9]+)*-\d+)` \|", line):
            rows[m[1]] = [c.strip() for c in line.strip("|").split(" | ")]
    return rows


@pytest.mark.parametrize("rule_id", list(RULES))
def test_rule_matches_the_catalog(rule_id: str) -> None:
    rule = RULES[rule_id]
    _, level, versions, quote, source, _, outcome, phase = catalog()[rule_id]
    assert (level, versions) == (rule.keyword, ", ".join(rule.versions))
    older = f"<br>2025-06-18: “{rule.old}”" if rule.old else ""
    assert quote.replace("`", "") == f"“{rule.quote}”{older}".replace("`", "")
    assert all(f"]({rule.url(v)})" in source for v in rule.versions), source
    assert phase[:2] in ("1a", "1b", "2a", "2b", "4")
    assert outcome == ("FAIL candidate" if rule.level == Evidence.FAIL else "NOTE")


def test_catalog_count_is_right() -> None:
    assert f"All {len(catalog())} rules were fetched" in CATALOG.read_text(encoding="utf-8")


def test_a_should_is_never_a_fail() -> None:
    assert all(r.level == Evidence.NOTE for r in RULES.values() if r.keyword.startswith("SHOULD"))


def test_a_rule_is_quoted_only_for_its_versions() -> None:
    assert applies("TOOLS-SCHEMA-001", "2025-11-25") and not applies("TOOLS-SCHEMA-001", "2025-06-18")
    assert cite("TOOLS-SCHEMA-001", "2025-06-18") == ""
    assert "2026-07-28" in cite("TOOLS-SCHEMA-001", "2026-07-28")


@pytest.mark.parametrize("schema", [
    {}, {"type": "object"},
    {"properties": {"a": {"type": "string", "pattern": r"^\p{L}+$"}}},      # valid in JavaScript, not in Python
    {"properties": {"a": {"type": "string", "pattern": "(?<year>[0-9]{4})"}}},
    {"$schema": "http://json-schema.org/draft-07/schema#", "properties": {"a": {"items": [{"type": "string"}]}}},
    {"$schema": "https://example.com/own-dialect", "type": 3},              # unknown dialect: not decided
    {"type": "object", "x-anything": None},
])
def test_valid_schemas_pass(schema: dict[str, object]) -> None:
    assert schema_problem(schema) is None


@pytest.mark.parametrize(("schema", "part"), [
    (None, "null"), ("object", "a string"), ([], "a list"), (True, "a boolean"),
    ({"type": "int"}, "'int' is not a JSON Schema type"),
    ({"properties": {"a": "string"}}, "properties.a"),
    ({"required": "a"}, "required"),
    ({"properties": {"a": {"items": [{"type": "string"}]}}}, "properties.a.items"),  # the default is 2020-12
    ({"$schema": 7}, "$schema"),
])
def test_invalid_schemas_are_named(schema: object, part: str) -> None:
    assert part in (schema_problem(schema) or "")


@pytest.mark.parametrize("field", [
    "string", None, {"type": "string", "minLength": "3"}, {"type": "integer", "minimum": "0", "maximum": None},
    {"type": "string", "pattern": 3},
])
def test_a_broken_schema_does_not_stop_case_generation(field: object) -> None:
    from vetto.schema.analysis import tool_probes

    schema = {"type": "object", "properties": {"bad": field, "good": {"type": "integer", "minimum": 1}}, "required": ["good"]}
    probes = tool_probes(usable_schema(schema), "get_x").probes
    assert any(p.field == "good" and p.technique == "boundary" for p in probes)


def test_a_usable_schema_is_left_alone() -> None:
    """Case ids depend on it: a broken schema that generated cases before keeps generating the same ones."""
    odd = {"type": "object", "properties": {"a": {"type": "int"}}}
    assert usable_schema(odd) is odd


@pytest.mark.parametrize(("name", "rule"), [
    ("get_user.v2-beta", None), ("x" * 128, None), ("", "TOOLS-NAME-001"), ("x" * 129, "TOOLS-NAME-001"),
    ("get user", "TOOLS-NAME-002"), ("café", "TOOLS-NAME-002"), ("a/b", "TOOLS-NAME-002"), ("get\n", "TOOLS-NAME-002"),
])
def test_tool_names(name: str, rule: str | None) -> None:
    found = name_problem(name)
    assert (found[0] if found else None) == rule
