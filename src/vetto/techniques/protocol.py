"""Static review and protocol conformance.

Static testing (ISTQB): review the tool contract itself before executing anything. A tool with no
description, an unclear schema, or missing safety annotations is a defect: the agent has to guess.
"""

from __future__ import annotations

from typing import Any

from vetto.core.models import (
    Expectation,
    Observation,
    OracleResult,
    Severity,
    TargetKind,
    TestCase,
    ToolCall,
)
from vetto.core.oracle import Oracle, OracleContext
from vetto.core.oracle import register as register_oracle
from vetto.core.technique import GenerationContext, Technique, register
from vetto.schema.analysis import default_is_valid, resolve
from vetto.techniques._common import refs


def review_tool(spec: dict[str, Any]) -> list[tuple[Severity, str]]:
    issues: list[tuple[Severity, str]] = []
    desc = (spec.get("description") or "").strip()
    if not desc:
        issues.append((Severity.MEDIUM, "Tool has no description: the agent cannot know when to use it."))
    elif len(desc) < 20:
        issues.append((Severity.LOW, f"Tool description is very short ({len(desc)} chars): {desc!r}."))
    schema = spec.get("input_schema") or {}
    root = resolve(schema, schema)
    if root.get("type") not in ("object", None):
        issues.append((Severity.HIGH, f"inputSchema type must be 'object', got {root.get('type')!r}."))
    props = root.get("properties", {}) or {}
    for r in root.get("required", []) or []:
        if r not in props:
            issues.append((Severity.MEDIUM, f"Required field '{r}' is not defined in properties."))
    undocumented = [k for k, v in props.items() if not (isinstance(v, dict) and (v.get("description") or v.get("title")))]
    if undocumented and len(props) > 0:
        issues.append((Severity.LOW, f"Fields without a description: {', '.join(undocumented[:8])}."))
    untyped = [k for k, v in props.items() if isinstance(v, dict) and not (v.get("type") or v.get("enum") or v.get("$ref")
                                                                          or v.get("anyOf") or v.get("oneOf") or v.get("const"))]
    if untyped:
        issues.append((Severity.LOW, f"Fields without a type: {', '.join(untyped[:8])} (any value is accepted)."))
    for k, v in props.items():
        if isinstance(v, dict) and v.get("type") in ("integer", "number") and not any(
            x in v for x in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "enum")
        ) and any(w in k.lower() for w in ("count", "limit", "days", "nights", "size", "page", "qty", "quantity", "amount", "age")):
            issues.append((Severity.LOW, f"Numeric field '{k}' looks bounded in reality but declares no minimum/maximum."))
    bad_defaults = [k for k, v in props.items() if isinstance(v, dict) and "default" in v
                    and not default_is_valid(resolve(v, schema), schema)]
    if bad_defaults:
        issues.append((Severity.LOW, f"Default value breaks its own schema: {', '.join(bad_defaults[:8])} "
                                     "(for example a string field whose default is null)."))
    if spec.get("read_only_hint") is None and spec.get("destructive_hint") is None:
        issues.append((Severity.LOW, "No readOnlyHint/destructiveHint annotations: clients cannot tell if this tool is safe."))
    return issues


@register_oracle
class StaticReview(Oracle):
    name = "static_review"
    description = "Review of the tool contract: description, schema quality, safety annotations."

    async def evaluate(self, case: TestCase, obs: Observation, params: dict[str, Any], ctx: OracleContext) -> OracleResult:
        issues = review_tool(params["spec"])
        if not issues:
            return self.ok("Tool contract is clear and complete.")
        worst = max(issues, key=lambda i: i[0].rank)
        return self.fail(" ".join(f"[{s.value}] {m}" for s, m in issues), worst[0], issues=[m for _, m in issues])


@register
class ProtocolReview(Technique):
    name = "protocol"
    title = "Static Review & Protocol Conformance"
    summary = "Reviews each tool contract (descriptions, schema, annotations) and checks MCP error handling for unknown tools."
    applies_to = frozenset({TargetKind.MCP_SERVER})
    order = 5

    def generate(self, ctx: GenerationContext) -> list[TestCase]:
        cases: list[TestCase] = []
        names = [t.name for t in ctx.tools]
        dupes = {n for n in names if names.count(n) > 1}
        for tool in ctx.tools:
            spec = tool.model_dump(mode="json")
            cases.append(TestCase(
                technique="protocol", title=f"{tool.name} · contract review",
                rationale="Static review of the tool contract. Ambiguous contracts make agents guess.",
                target_kind=TargetKind.MCP_SERVER, calls=[],
                oracles=refs("static_review", static_review={"spec": spec}),
                severity=Severity.LOW, tags=[tool.name, "static"], meta={"tool": tool.name, "static": True},
            ))
        if dupes:
            ctx.notes.append(f"Duplicate tool names: {sorted(dupes)}")
        cases.append(TestCase(
            technique="protocol", title="unknown tool name",
            rationale="Calling a tool that does not exist must return an error, not crash or hang.",
            target_kind=TargetKind.MCP_SERVER,
            calls=[ToolCall(tool="vetto_nonexistent_tool", arguments={}, expect=Expectation.REJECT)],
            oracles=refs("no_crash", "rejects_invalid", "no_stack_trace_leak"),
            severity=Severity.MEDIUM, tags=["protocol"],
        ))
        return cases
