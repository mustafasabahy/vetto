"""Concurrency: many identical calls to a read-only tool at the same time.

The server must survive them and answer each one. Results are not compared: real tools return
timestamps, random ids and live data, so differing answers are not a defect.
"""

from __future__ import annotations

from vetto.core.models import Expectation, Risk, Severity, TargetKind, TestCase, ToolCall
from vetto.core.technique import GenerationContext, Technique, register
from vetto.schema.analysis import tool_probes
from vetto.targets.http import is_local
from vetto.techniques._common import refs


@register
class Concurrency(Technique):
    name = "concurrency"
    title = "Concurrency"
    summary = "Sends identical calls to each read-only tool at the same time; the server must survive and answer all."
    applies_to = frozenset({TargetKind.MCP_SERVER})
    order = 60

    def generate(self, ctx: GenerationContext) -> list[TestCase]:
        cases: list[TestCase] = []
        mcp = ctx.config.target.mcp
        if not ctx.config.runs.concurrency_stress or (mcp and mcp.transport == "http" and not is_local(mcp.url)):
            return cases
        n = max(2, ctx.config.runs.concurrency * 2)
        for tool in ctx.callable_tools():
            if tool.risk != Risk.SAFE:
                continue
            tp = tool_probes(tool.input_schema, tool.name)
            if not tp.base_confident:
                continue
            cases.append(TestCase(
                technique="concurrency", title=f"{tool.name} · {n} concurrent identical calls",
                rationale="Parallel identical read-only calls must not crash the server or hang it.",
                target_kind=TargetKind.MCP_SERVER,
                calls=[ToolCall(tool=tool.name, arguments=tp.base_args, expect=Expectation.ACCEPT) for _ in range(n)],
                oracles=refs("no_crash", "no_unhandled_exception"),
                severity=Severity.HIGH, tags=[tool.name, "concurrency"], meta={"concurrent": True, "tool": tool.name},
            ))
        return cases
