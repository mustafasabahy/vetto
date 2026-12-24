"""Boundary Value Analysis, Equivalence Partitioning and Negative testing.

Probes come from each tool's JSON Schema and are sent directly as tool arguments.
"""

from __future__ import annotations

from vetto.core.models import TargetKind, TestCase
from vetto.core.technique import GenerationContext, Technique, register
from vetto.techniques._common import mcp_cases_from_probes


@register
class BoundaryValueAnalysis(Technique):
    name = "boundary"
    title = "Boundary Value Analysis"
    summary = "Tests min-1, min, min+1, max-1, max, max+1 of every constrained field (numbers, lengths, item counts, dates)."
    applies_to = frozenset({TargetKind.MCP_SERVER})
    order = 10

    def generate(self, ctx: GenerationContext) -> list[TestCase]:
        return mcp_cases_from_probes(ctx, "boundary")


@register
class EquivalencePartitioning(Technique):
    name = "equivalence"
    title = "Equivalence Partitioning"
    summary = "One representative per valid and invalid input class (enum values, formats, empty, RTL text, emoji)."
    applies_to = frozenset({TargetKind.MCP_SERVER})
    order = 20

    def generate(self, ctx: GenerationContext) -> list[TestCase]:
        return mcp_cases_from_probes(ctx, "equivalence")


@register
class NegativeTesting(Technique):
    name = "negative"
    title = "Negative & Robustness Testing"
    summary = "Wrong types, missing required fields, nulls, unknown fields, oversized input: the server must not crash."
    applies_to = frozenset({TargetKind.MCP_SERVER})
    order = 30

    def generate(self, ctx: GenerationContext) -> list[TestCase]:
        return mcp_cases_from_probes(ctx, "negative")
