"""Decision table testing for conditional schemas.

A schema with ``if`` / ``then`` / ``else`` or ``oneOf`` is a small decision table: some conditions pick
which rule applies, and each rule has its own outcome. This technique writes one call per rule, plus the
calls that break a rule ("format is csv but delimiter is missing", "matches two oneOf branches at once").
The tool's own schema decides whether each call must be accepted or rejected.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from vetto.core.models import Expectation, Severity, TargetKind, TestCase, ToolCall
from vetto.core.technique import GenerationContext, Technique, register
from vetto.schema.analysis import (
    Probe,
    expectation_for,
    is_valid,
    resolve,
    tool_probes,
    types_of,
    valid_value,
)
from vetto.techniques._common import MCP_ORACLES, refs


@dataclass
class Rule:
    label: str  # one column of the table, in plain words
    args: dict[str, Any]


def _with_defs(sub: Any, root: dict[str, Any]) -> Any:
    if isinstance(sub, dict) and root.get("$defs") and "$defs" not in sub:
        return {**sub, "$defs": root["$defs"]}
    return sub


def _matches(args: dict[str, Any], sub: Any, root: dict[str, Any]) -> bool:
    if isinstance(sub, bool):
        return sub
    return is_valid(args, _with_defs(sub, root))[0]


def _fill(sub: Any, root: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    """Base args plus a valid value for every field the subschema names."""
    args = copy.deepcopy(base)
    if not isinstance(sub, dict):
        return args
    s = resolve(sub, root)
    props = s.get("properties", {}) or {}
    root_props = resolve(root, root).get("properties", {}) or {}
    for name in [*props, *(s.get("required", []) or [])]:
        field = props.get(name)
        if isinstance(field, dict) and field:
            args[name] = valid_value(field, root)[0]
        elif name not in args:
            args[name] = valid_value(root_props.get(name, {}), root)[0]
    return args


def _alternatives(name: str, root: dict[str, Any]) -> list[Any]:
    """Other values a field can take according to the root schema, used to make a condition false."""
    field = resolve((resolve(root, root).get("properties", {}) or {}).get(name, {}), root)
    if isinstance(field.get("enum"), list):
        return list(field["enum"])
    if types_of(field) == ["boolean"]:
        return [True, False]
    return [valid_value(field, root)[0]]


def _negate(cond: Any, root: dict[str, Any], args: dict[str, Any]) -> dict[str, Any] | None:
    """Change or drop one field so that ``cond`` no longer holds. None when we cannot."""
    if not isinstance(cond, dict):
        return None
    c = resolve(cond, root)
    required = set(resolve(root, root).get("required", []) or [])
    for name in [*(c.get("properties", {}) or {}), *(c.get("required", []) or [])]:
        for value in _alternatives(name, root):
            trial = {**args, name: value}
            if not _matches(trial, cond, root):
                return trial
        if name not in required and name in args:
            trial = {k: v for k, v in args.items() if k != name}
            if not _matches(trial, cond, root):
                return trial
    return None


def _violate(sub: Any, root: dict[str, Any], args: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """Break ``sub`` while keeping the rest: drop a field it requires, or give a field another value."""
    if not isinstance(sub, dict):
        return None
    s = resolve(sub, root)
    root_required = set(resolve(root, root).get("required", []) or [])
    for name in s.get("required", []) or []:
        if name in args and name not in root_required:
            return f"without '{name}'", {k: v for k, v in args.items() if k != name}
    for name in s.get("properties", {}) or {}:
        for value in _alternatives(name, root):
            trial = {**args, name: value}
            if not _matches(trial, sub, root):
                return f"{name}={value}", trial
    return None


def _conditionals(schema: dict[str, Any]) -> list[dict[str, Any]]:
    """The top-level schema and each of its ``allOf`` parts that hold an ``if`` or a ``oneOf``."""
    root = resolve(schema, schema)
    parts = [root, *[resolve(p, schema) for p in root.get("allOf", []) or [] if isinstance(p, dict)]]
    return [p for p in parts if "if" in p or isinstance(p.get("oneOf"), list)]


def decision_rules(schema: dict[str, Any], base: dict[str, Any]) -> list[Rule]:
    """One row per rule of the decision table, and one per way of breaking a rule."""
    root = schema or {}
    rules: list[Rule] = []
    for n, part in enumerate(_conditionals(root), 1):
        tag = f"#{n} " if len(_conditionals(root)) > 1 else ""
        if "if" in part:
            cond = part["if"]
            yes = _fill(cond, root, base)
            if _matches(yes, cond, root):
                then = part.get("then")
                then_args = _fill(then, root, yes)
                what = " (then forbids it)" if then is False else ", then satisfied" if isinstance(then, dict) else ""
                rules.append(Rule(f"{tag}if holds{what}", then_args))
                broken = _violate(part.get("then"), root, then_args)
                if broken:
                    rules.append(Rule(f"{tag}if holds, then broken ({broken[0]})", broken[1]))
            no = _negate(cond, root, yes)
            if no is not None:
                else_args = _fill(part.get("else"), root, no)
                rules.append(Rule(f"{tag}if fails" + (", else satisfied" if "else" in part else ""), else_args))
                broken = _violate(part.get("else"), root, else_args) if "else" in part else None
                if broken:
                    rules.append(Rule(f"{tag}if fails, else broken ({broken[0]})", broken[1]))
        if isinstance(part.get("oneOf"), list):
            branches = part["oneOf"]
            for i, branch in enumerate(branches, 1):
                rules.append(Rule(f"{tag}oneOf branch {i} of {len(branches)}", _fill(branch, root, base)))
            if len(branches) > 1:
                both = {**_fill(branches[0], root, base), **_fill(branches[1], root, base)}
                rules.append(Rule(f"{tag}oneOf branches 1 and 2 at once", both))
            rules.append(Rule(f"{tag}oneOf no branch", copy.deepcopy(base)))
    seen: list[dict[str, Any]] = []
    unique: list[Rule] = []
    for r in rules:
        if r.args not in seen:
            seen.append(r.args)
            unique.append(r)
    return unique


@register
class DecisionTableTesting(Technique):
    name = "decision_table"
    title = "Decision Table Testing"
    summary = "One call per rule of an if/then/else or oneOf schema, plus calls that break each rule."
    applies_to = frozenset({TargetKind.MCP_SERVER})
    order = 27

    def generate(self, ctx: GenerationContext) -> list[TestCase]:
        cases: list[TestCase] = []
        for tool in ctx.callable_tools():
            schema = tool.input_schema or {}
            if not _conditionals(schema):
                continue
            tp = tool_probes(schema, tool.name)
            props = resolve(schema, schema).get("properties", {}) or {}
            # the base input can fail the whole schema because of the very conditions under test, so judge
            # confidence by the field values alone
            confident = all(valid_value(props.get(n, {}), schema)[1] for n in tp.base_args)
            rules = decision_rules(schema, tp.base_args)
            limit = ctx.config.runs.max_cases_per_tool
            if len(rules) > limit:
                ctx.notes.append(f"{tool.name}: decision table capped at {limit} of {len(rules)} cases "
                                 "(runs.max_cases_per_tool).")
                rules = rules[:limit]
            probe = Probe("", "decision_table", "rule", "One rule of a conditional schema.")
            for rule in rules:
                expect, why = expectation_for(rule.args, schema, probe, confident, tp.reference_fields)
                cases.append(TestCase(
                    technique=self.name,
                    title=f"{tool.name} · {rule.label}",
                    rationale=f"Decision table rule: {rule.label}. Expected: {expect.value} ({why}).",
                    target_kind=TargetKind.MCP_SERVER,
                    calls=[ToolCall(tool=tool.name, arguments=rule.args, expect=expect, label=rule.label)],
                    oracles=refs(*MCP_ORACLES[expect]),
                    severity=Severity.HIGH if expect != Expectation.ANY else Severity.MEDIUM,
                    tags=[tool.name, "decision_table", expect.value],
                    meta={"tool": tool.name, "rule": rule.label},
                ))
        return cases
