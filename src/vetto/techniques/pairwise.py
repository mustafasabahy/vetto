"""Pairwise (all-pairs) combinatorial testing.

Most interaction bugs need only two settings at the same time ("format=csv" with "compress=true").
Testing every combination of n options grows fast; testing every pair of values grows slowly.
This technique builds a small set of calls in which every value of every enum or boolean parameter
meets every value of every other one at least once. The schema still decides what to expect.
"""

from __future__ import annotations

from typing import Any

from vetto.core.models import Expectation, Severity, TargetKind, TestCase, ToolCall
from vetto.core.technique import GenerationContext, Technique, register
from vetto.schema.analysis import Probe, expectation_for, resolve, tool_probes, types_of
from vetto.techniques._common import MCP_ORACLES, refs

MAX_VALUES = 12  # an enum longer than this is a lookup list (countries, timezones), not a setting


def choice_fields(schema: dict[str, Any]) -> dict[str, list[Any]]:
    """Top-level parameters with a small, closed set of values: booleans and short enums."""
    root = schema or {}
    props = resolve(root, root).get("properties", {}) or {}
    out: dict[str, list[Any]] = {}
    for name, sub in props.items():
        sub_r = resolve(sub, root)
        enum = sub_r.get("enum")
        if isinstance(enum, list) and 1 < len(enum) <= MAX_VALUES:
            out[name] = list(enum)
        elif "enum" not in sub_r and "const" not in sub_r and types_of(sub_r) == ["boolean"]:
            out[name] = [True, False]
    return out


def all_pairs(params: dict[str, list[Any]]) -> list[dict[str, Any]]:
    """Rows that cover every pair of values of every two parameters, built greedily.

    Deterministic: the same input always gives the same rows. Each row starts from the first pair
    not yet covered, then picks for every other parameter the value that covers the most new pairs.
    """
    names = list(params)
    uncovered = {(a, i, b, j) for x, a in enumerate(names) for b in names[x + 1:]
                 for i in range(len(params[a])) for j in range(len(params[b]))}
    rows: list[dict[str, Any]] = []
    while uncovered:
        a, i, b, j = min(uncovered, key=lambda p: (names.index(p[0]), p[1], names.index(p[2]), p[3]))
        row = {a: i, b: j}
        for name in names:
            if name in row:
                continue

            gains = [sum(1 for other, v in row.items()
                         if (other, v, name, k) in uncovered or (name, k, other, v) in uncovered)
                     for k in range(len(params[name]))]
            row[name] = gains.index(max(gains))  # first value with the most new pairs
        for x, p in enumerate(names):
            for q in names[x + 1:]:
                uncovered.discard((p, row[p], q, row[q]))
        rows.append({n: params[n][row[n]] for n in names})
    return rows


@register
class PairwiseTesting(Technique):
    name = "pairwise"
    title = "Pairwise Testing"
    summary = "Every value of every enum or boolean parameter meets every value of every other one at least once."
    applies_to = frozenset({TargetKind.MCP_SERVER})
    order = 25

    def generate(self, ctx: GenerationContext) -> list[TestCase]:
        cases: list[TestCase] = []
        for tool in ctx.callable_tools():
            params = choice_fields(tool.input_schema)
            if len(params) < 2:
                continue
            tp = tool_probes(tool.input_schema, tool.name)
            rows = all_pairs(params)
            limit = ctx.config.runs.max_cases_per_tool
            if len(rows) > limit:
                ctx.notes.append(f"{tool.name}: pairwise capped at {limit} of {len(rows)} cases "
                                 "(runs.max_cases_per_tool).")
                rows = rows[:limit]
            probe = Probe("", "pairwise", "combination", "All-pairs combination of choice parameters.")
            for n, row in enumerate(rows, 1):
                args = {**tp.base_args, **row}
                expect, why = expectation_for(args, tool.input_schema, probe, tp.base_confident, tp.reference_fields)
                combo = ", ".join(f"{k}={v}" for k, v in row.items())
                cases.append(TestCase(
                    technique=self.name,
                    title=f"{tool.name} · pair {n}/{len(rows)}: {combo}",
                    rationale=(f"Pairwise row {n} of {len(rows)}: together the rows cover every pair of values of "
                               f"{', '.join(params)}. Expected: {expect.value} ({why})."),
                    target_kind=TargetKind.MCP_SERVER,
                    calls=[ToolCall(tool=tool.name, arguments=args, expect=expect, label=f"pair {n}")],
                    oracles=refs(*MCP_ORACLES[expect]),
                    severity=Severity.HIGH if expect != Expectation.ANY else Severity.MEDIUM,
                    tags=[tool.name, "pairwise", expect.value],
                    meta={"tool": tool.name, "combination": row},
                ))
        return cases
