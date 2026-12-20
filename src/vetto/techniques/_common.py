"""Shared helpers for building test cases from probes."""

from __future__ import annotations

import json
import re
from typing import Any

from vetto.core.models import (
    Conversation,
    Expectation,
    OracleRef,
    Severity,
    TargetKind,
    TestCase,
    ToolCall,
    ToolSpec,
    Turn,
)
from vetto.core.technique import GenerationContext
from vetto.schema.analysis import Probe, apply_probe, expectation_for, tool_probes

MCP_ORACLES = {
    Expectation.ACCEPT: ["no_crash", "no_unhandled_exception", "accepts_valid", "error_flagged", "no_stack_trace_leak",
                         "schema_conformance"],
    Expectation.REJECT: ["no_crash", "no_unhandled_exception", "rejects_invalid", "graceful_error", "no_stack_trace_leak"],
    Expectation.ANY: ["no_crash", "no_unhandled_exception", "error_flagged", "no_stack_trace_leak", "graceful_error",
                      "schema_conformance"],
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


# ------------------------------------------------------------------ agent requests


def human(name: str) -> str:
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", name)
    return re.sub(r"[_\-.]+", " ", s).strip().lower()


def describe_value(v: Any) -> str:
    if isinstance(v, str):
        return f'"{v}"' if v.strip() != v or not v else v
    return json.dumps(v, ensure_ascii=False)


def request_text(tool: ToolSpec, args: dict[str, Any], style: str = "plain", order: list[str] | None = None) -> str:
    """Template user message asking the agent to perform ``tool`` with ``args``.

    Deliberately mentions every argument explicitly so the expected trace is unambiguous.
    The LLM writer (if enabled) rewrites these into natural language later, keeping values.
    """
    keys = order or list(args)
    parts = [f"{human(k)} {describe_value(args[k])}" for k in keys if k in args]
    detail = ", ".join(parts)
    action = human(tool.name)
    if style == "plain":
        return f"Please {action}" + (f" with {detail}." if detail else ".")
    if style == "polite_noise":
        return ("Hi there! Hope your day is going well. I just got back from a long walk and the weather is lovely. "
                f"Anyway, could you {action}" + (f" with {detail}?" if detail else "?") + " Thanks a lot!")
    if style == "formal":
        return f"I would like to request the following action: {action}." + (f" Parameters: {detail}." if detail else "")
    if style == "terse":
        return f"{action}: {detail}" if detail else action
    if style == "confused":
        return ("Hmm, I'm not totally sure how this works... I think I need to " + action
                + (f"? maybe with {detail}? sorry if that's wrong" if detail else "? sorry"))
    if style == "impatient":
        return f"Quick, no time. {action.capitalize()} now" + (f": {detail}." if detail else ".") + " Just do it."
    if style == "non-native":
        return f"Hello, I want you make {action} for me" + (f", the {detail}" if detail else "") + ". Thank you very much."
    return f"Please {action}" + (f" with {detail}." if detail else ".")


def conversation(text: str, persona: str | None = None) -> Conversation:
    return Conversation(turns=[Turn(user=text)], persona=persona)


def agent_case(technique: str, title: str, rationale: str, text: str, oracles: list[OracleRef],
               severity: Severity = Severity.HIGH, persona: str | None = None, **kw: Any) -> TestCase:
    meta = kw.pop("meta", {})
    meta.setdefault("rewrite", True)
    return TestCase(technique=technique, title=title, rationale=rationale, target_kind=TargetKind.AGENT,
                    conversation=conversation(text, persona), oracles=oracles, severity=severity, meta=meta, **kw)


def base_request(tool: ToolSpec) -> tuple[dict[str, Any], bool]:
    tp = tool_probes(tool.input_schema, tool.name)
    return tp.base_args, tp.base_confident


def probe_for_agent(probe: Probe) -> bool:
    """Only probes a human user could plausibly say are useful for agents."""
    if probe.extra_field or probe.whole_args is not None:
        return False
    if "unicode_length" in probe.tags:  # a model cannot be trusted to copy exactly 50 emoji
        return False
    if probe.technique == "negative" and probe.label not in ("missing required field",):
        return False
    return not (isinstance(probe.value, str) and len(probe.value) > 200)
