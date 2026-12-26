"""Shared helpers for building test cases from probes."""

from __future__ import annotations

import re
from typing import Any

from vetto.core.models import (
    Expectation,
    OracleRef,
    Severity,
    TargetKind,
    TestCase,
    ToolCall,
    ToolSpec,
)
from vetto.core.technique import GenerationContext
from vetto.schema.analysis import apply_probe, expectation_for, tool_probes

MCP_ORACLES = {
    Expectation.ACCEPT: ["no_crash", "no_unhandled_exception", "accepts_valid", "no_stack_trace_leak",
                         "schema_conformance"],
    Expectation.REJECT: ["no_crash", "no_unhandled_exception", "rejects_invalid", "no_stack_trace_leak"],
    Expectation.ANY: ["no_crash", "no_unhandled_exception", "no_stack_trace_leak", "schema_conformance"],
}


# Words that state a limit in prose. When a field's description says this, the schema may simply not encode it.
_PROSE_LIMIT = re.compile(r"(?i)\b(must|only|between|one of|at least|at most|no more than|allowed|supported|"
                          r"valid values?|accepted values?)\b")


# Paging and size knobs. Servers often clamp an out-of-range value to the nearest allowed one instead of
# rejecting it. That breaks the declared contract, but it is not dangerous, so it is reported low.
_CLAMP_FIELD = re.compile(r"(?i)(limit|offset|page|page_?size|per_?page|depth|top_?k|max_?\w*|tokens?|rows|results|count)$")


# Tools that run code the caller sends. A traceback in their answer is the output of that code, not a leak.
_CODE_RUNNER = re.compile(r"(?i)(execute|run|eval)[_-]?(code|cell|python|script|notebook)|(code|cell|script)[_-]?(execute|run)")


def runs_user_code(tool: ToolSpec) -> bool:
    return bool(_CODE_RUNNER.search(tool.name))


def field_description(schema: dict[str, Any], field: str | None) -> str:
    """Description of a (dotted) field in an input schema, or ''."""
    node: Any = schema
    for part in (field or "").split("."):
        props = node.get("properties") if isinstance(node, dict) else None
        if not isinstance(props, dict) or part not in props:
            return ""
        node = props[part]
    return str(node.get("description", "")) if isinstance(node, dict) and field else ""


def new_case(technique: str, title: str, rationale: str, calls: list[ToolCall], oracles: list[OracleRef], **more: Any) -> TestCase:
    return TestCase(technique=technique, title=title, rationale=rationale, target_kind=TargetKind.MCP_SERVER, calls=calls,
                    oracles=oracles, **more)


def refs(*names: str, **params_by_name: dict[str, Any]) -> list[OracleRef]:
    return [OracleRef(name=n, params=params_by_name.get(n, {})) for n in names]


def mcp_cases_from_probes(ctx: GenerationContext, technique: str) -> list[TestCase]:
    cases: list[TestCase] = []
    for tool in ctx.callable_tools():
        tp = tool_probes(tool.input_schema, tool.name)
        n = 0
        for probe in tp.probes:
            if probe.technique != technique:
                continue
            if n >= ctx.config.runs.max_cases_per_tool:
                ctx.notes.append(f"{tool.name}: {technique} capped at {n} cases (runs.max_cases_per_tool).")
                break
            args = apply_probe(tp.base_args, probe)
            expect, why = expectation_for(args, tool.input_schema, probe, tp.base_confident, tp.reference_fields)
            sev = Severity.HIGH if expect != Expectation.ANY else Severity.MEDIUM
            oracle_params: dict[str, dict[str, Any]] = {}
            clamp = (probe.technique in ("boundary", "equivalence") and expect == Expectation.REJECT
                     and "missing" not in probe.tags
                     and isinstance(probe.value, (int, float)) and not isinstance(probe.value, bool)
                     and bool(_CLAMP_FIELD.search((probe.field or "").split(".")[-1])))
            if clamp:
                sev = Severity.LOW
                oracle_params["rejects_invalid"] = {"severity": sev.value, "lenient": True}
            elif expect == Expectation.REJECT and ("lenient" in probe.tags or "missing" in probe.tags):
                # the server is more forgiving than its schema (coercion, defaults, ignored fields):
                # a contract mismatch worth fixing, not a dangerous acceptance
                sev = Severity.LOW
                oracle_params["rejects_invalid"] = {"severity": sev.value, "lenient": True}
            if expect == Expectation.ACCEPT and "enum_value" in probe.tags:
                oracle_params["accepts_valid"] = {"enum_value": True}
            elif expect == Expectation.ACCEPT and "unicode_length" in probe.tags:
                sev = Severity.LOW
                oracle_params["accepts_valid"] = {"unicode_length": True}
            elif expect == Expectation.ACCEPT and "decimal_step" in probe.tags:
                sev = Severity.MEDIUM
                oracle_params["accepts_valid"] = {"decimal_step": True}
            elif expect == Expectation.ACCEPT and _PROSE_LIMIT.search(field_description(tool.input_schema, probe.field)):
                # the description states a limit the schema lacks: a rejection may be correct, so report it low
                oracle_params["accepts_valid"] = {"prose_limit": True}
            elif expect == Expectation.ACCEPT and "format_variant" in probe.tags:
                sev = Severity.MEDIUM
                oracle_params["accepts_valid"] = {"format_variant": True}
            field = f"{probe.field}: " if probe.field else ""
            cases.append(TestCase(
                technique=technique,
                title=f"{tool.name} · {field}{probe.label}",
                rationale=f"{probe.rationale} Expected: {expect.value} ({why}).",
                target_kind=TargetKind.MCP_SERVER,
                calls=[ToolCall(tool=tool.name, arguments=args, expect=expect, label=probe.label)],
                oracles=refs(*[o for o in MCP_ORACLES[expect] if not (o == "no_stack_trace_leak" and runs_user_code(tool))],
                             **oracle_params),
                severity=sev,
                tags=[tool.name, probe.field or "*", expect.value, *probe.tags],
                meta={"tool": tool.name, "field": probe.field, "probe": probe.label},
            ))
            n += 1
    return cases
