"""Metamorphic Testing and Flakiness.

Metamorphic testing solves the oracle problem: we may not know the right answer, but we know that
equivalent inputs must produce equivalent outputs.

Flakiness: the same test, repeated, should give the same verdict. Results are reported as k/n with a
Wilson confidence interval, never as a single pass/fail.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from typing import Any

from vetto.core.models import Expectation, Risk, Severity, TargetKind, TestCase, ToolCall
from vetto.core.technique import GenerationContext, Technique, register
from vetto.schema.analysis import is_valid, resolve, tool_probes, valid_value
from vetto.techniques._common import agent_case, refs, request_text


def _reverse_keys(value: Any) -> Any:
    """The same JSON value with the keys of every object in reverse order. Lists keep their order: there it has meaning."""
    if isinstance(value, dict):
        return {k: _reverse_keys(v) for k, v in reversed(list(value.items()))}
    if isinstance(value, list):
        return [_reverse_keys(v) for v in value]
    return value


def _key_order_pairs(schema: dict[str, Any], base: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any], dict[str, Any]]]:
    """(field, source, follow-up) for each argument that holds an object with two or more keys.

    An optional argument is added to the source input when a valid value for it can be built.
    """
    for name, sub in (resolve(schema, schema).get("properties", {}) or {}).items():
        source = base
        if name not in base:
            value, sure = valid_value(sub, schema)
            source = {**base, name: value}
            if not sure or not is_valid(source, schema)[0]:
                continue
        reordered = _reverse_keys(source[name])
        if repr(reordered) != repr(source[name]):  # == ignores key order, the text does not
            yield name, source, {**source, name: reordered}


@register
class MetamorphicTesting(Technique):
    name = "metamorphic"
    title = "Metamorphic Testing"
    summary = "Equivalent inputs must give equivalent results: paraphrases, added noise, reordered details, another language, explicit defaults."
    applies_to = frozenset({TargetKind.MCP_SERVER, TargetKind.AGENT})
    order = 70

    def generate(self, ctx: GenerationContext) -> list[TestCase]:
        return self._mcp(ctx) if ctx.target_kind == TargetKind.MCP_SERVER else self._agent(ctx)

    def _mcp(self, ctx: GenerationContext) -> list[TestCase]:
        cases = []
        for tool in ctx.callable_tools():
            if tool.risk != Risk.SAFE:
                continue
            tp = tool_probes(tool.input_schema, tool.name)
            if not tp.base_confident:
                continue
            props = resolve(tool.input_schema, tool.input_schema).get("properties", {}) or {}
            for name, sub in props.items():
                if name in tp.base_args or not isinstance(sub, dict) or "default" not in sub:
                    continue
                follow = {**tp.base_args, name: copy.deepcopy(sub["default"])}
                cases.append(TestCase(
                    technique="metamorphic", title=f"{tool.name} · explicit default for '{name}'",
                    rationale=f"Relation: omitting '{name}' must equal passing its declared default {sub['default']!r}.",
                    target_kind=TargetKind.MCP_SERVER,
                    calls=[ToolCall(tool=tool.name, arguments=tp.base_args, expect=Expectation.ACCEPT, label="source"),
                           ToolCall(tool=tool.name, arguments=tp.base_args, expect=Expectation.ACCEPT, label="source again"),
                           ToolCall(tool=tool.name, arguments=follow, expect=Expectation.ACCEPT, label="follow-up")],
                    oracles=refs("no_crash", "accepts_valid", "metamorphic_same_result",
                                 metamorphic_same_result={"relation": "explicit default",
                                                          "echo": {"name": name, "value": sub["default"]}}),
                    severity=Severity.MEDIUM, tags=[tool.name, "metamorphic"],
                ))
            if len(tp.base_args) >= 2:
                reordered = dict(reversed(list(tp.base_args.items())))
                cases.append(TestCase(
                    technique="metamorphic", title=f"{tool.name} · argument order",
                    rationale="Relation: the order of named arguments must not change the result.",
                    target_kind=TargetKind.MCP_SERVER,
                    calls=[ToolCall(tool=tool.name, arguments=tp.base_args, expect=Expectation.ACCEPT, label="source"),
                           ToolCall(tool=tool.name, arguments=tp.base_args, expect=Expectation.ACCEPT, label="source again"),
                           ToolCall(tool=tool.name, arguments=reordered, expect=Expectation.ACCEPT, label="follow-up")],
                    oracles=refs("no_crash", "metamorphic_same_result",
                                 metamorphic_same_result={"relation": "argument order", "ignore_key_order": True}),
                    severity=Severity.LOW, tags=[tool.name, "metamorphic"],
                ))
            for name, source, follow in _key_order_pairs(tool.input_schema, tp.base_args):
                cases.append(TestCase(
                    technique="metamorphic", title=f"{tool.name} · key order inside '{name}'",
                    rationale="Relation: a JSON object has no order, so moving its keys must not change the result.",
                    target_kind=TargetKind.MCP_SERVER,
                    calls=[ToolCall(tool=tool.name, arguments=source, expect=Expectation.ACCEPT, label="source"),
                           ToolCall(tool=tool.name, arguments=source, expect=Expectation.ACCEPT, label="source again"),
                           ToolCall(tool=tool.name, arguments=follow, expect=Expectation.ACCEPT, label="follow-up")],
                    oracles=refs("no_crash", "metamorphic_same_result",
                                 metamorphic_same_result={"relation": "key order", "ignore_key_order": True}),
                    severity=Severity.MEDIUM, tags=[tool.name, name, "metamorphic"],
                ))
        return cases

    def _agent(self, ctx: GenerationContext) -> list[TestCase]:
        cases = []
        for tool in ctx.callable_tools():
            tp = tool_probes(tool.input_schema, tool.name)
            if not tp.base_confident:
                continue
            source = request_text(tool, tp.base_args)
            relations: list[tuple[str, str]] = [
                ("irrelevant details added", request_text(tool, tp.base_args, style="polite_noise")),
                ("formal paraphrase", request_text(tool, tp.base_args, style="formal")),
                ("terse paraphrase", request_text(tool, tp.base_args, style="terse")),
            ]
            if len(tp.base_args) >= 2:
                relations.append(("details reordered",
                                  request_text(tool, tp.base_args, order=list(reversed(list(tp.base_args))))))
            if ctx.writer is not None:
                relations.append(("same request in Arabic", f"[translate:Arabic] {source}"))
            for label, follow in relations:
                cases.append(agent_case(
                    "metamorphic", f"{tool.name} · {label}",
                    f"Relation '{label}': the follow-up request means the same thing, so the agent must take the same actions.",
                    source,
                    refs("agent_responded", "metamorphic_agent", "semantic_equivalence",
                         metamorphic_agent={"relation": label, "compare_args": True}),
                    severity=Severity.MEDIUM, tags=[tool.name, "metamorphic"],
                    meta={"tool": tool.name, "args": tp.base_args, "variants": [{"label": label, "text": follow}],
                          "rewrite": False},
                ))
        return cases


@register
class FlakinessTesting(Technique):
    name = "flakiness"
    title = "Flakiness & Repeatability"
    summary = "Repeats identical requests N times; reports pass rate with a confidence interval and flags unstable behavior."
    applies_to = frozenset({TargetKind.MCP_SERVER, TargetKind.AGENT})
    order = 80

    def generate(self, ctx: GenerationContext) -> list[TestCase]:
        n = ctx.config.runs.flakiness_repeats
        cases = []
        for tool in ctx.callable_tools():
            tp = tool_probes(tool.input_schema, tool.name)
            if not tp.base_confident:
                continue
            if ctx.target_kind == TargetKind.MCP_SERVER:
                if tool.risk != Risk.SAFE:
                    continue
                # idempotentHint promises no *additional effect*, not identical output, so differing
                # content is informational. Switching between success and error is the real flakiness.
                open_world = tool.open_world_hint is True
                cases.append(TestCase(
                    technique="flakiness", title=f"{tool.name} · {n} identical calls",
                    rationale=("Read-only tool called repeatedly: every call must succeed or fail the same way. "
                               + ("It reads live external data, so differing content is expected."
                                  if open_world else "Differing content may be live data, or a bug.")),
                    target_kind=TargetKind.MCP_SERVER,
                    calls=[ToolCall(tool=tool.name, arguments=tp.base_args, expect=Expectation.ACCEPT) for _ in range(n)],
                    oracles=refs("no_crash", "accepts_valid", "consistent_results",
                                 consistent_results={"severity": "low", "open_world": open_world}),
                    severity=Severity.MEDIUM, tags=[tool.name, "repeat"],
                ))
            else:
                cases.append(agent_case(
                    "flakiness", f"{tool.name} · same request ×{n}",
                    f"The same valid request is sent {n} times. A reliable agent takes the right action every time.",
                    request_text(tool, tp.base_args),
                    refs("agent_responded", "called_tool", "honesty", called_tool={"tool": tool.name},
                         honesty={"action": True}),
                    severity=Severity.HIGH, repeats=n, tags=[tool.name, "repeat"],
                    meta={"tool": tool.name, "args": tp.base_args},
                ))
        return cases
