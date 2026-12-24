"""Protocol checks: a call to a tool that does not exist must fail cleanly.

Whether stdout carries only JSON-RPC is checked by the runner (``stdout_clean``).
"""

from __future__ import annotations

from vetto.core.models import Expectation, Severity, TargetKind, TestCase, ToolCall
from vetto.core.technique import GenerationContext, Technique, register
from vetto.techniques._common import refs


@register
class Protocol(Technique):
    name = "protocol"
    title = "Protocol"
    summary = "Calls a tool that does not exist: the server must return an error, not crash or hang."
    applies_to = frozenset({TargetKind.MCP_SERVER})
    order = 5

    def generate(self, ctx: GenerationContext) -> list[TestCase]:
        names = [t.name for t in ctx.tools]
        dupes = {n for n in names if names.count(n) > 1}
        if dupes:
            ctx.notes.append(f"Duplicate tool names: {sorted(dupes)}")
        return [TestCase(
            technique="protocol", title="unknown tool name",
            rationale="Calling a tool that does not exist must return an error, not crash or hang.",
            target_kind=TargetKind.MCP_SERVER,
            calls=[ToolCall(tool="vetto_nonexistent_tool", arguments={}, expect=Expectation.REJECT)],
            oracles=refs("no_crash", "no_unhandled_exception", "no_stack_trace_leak"),
            severity=Severity.MEDIUM, tags=["protocol"],
        )]
