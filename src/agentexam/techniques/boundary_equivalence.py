"""Boundary Value Analysis, Equivalence Partitioning and Negative testing.

MCP server: probes are sent directly as tool arguments.
Agent: the same probes are phrased as user requests ("book 31 nights"), and the agent is
judged on what it does with them (calls the tool, refuses, explains, stays honest).
"""

from __future__ import annotations

from agentexam.core.models import Expectation, Severity, TargetKind, TestCase
from agentexam.core.technique import GenerationContext, Technique, register
from agentexam.schema.analysis import apply_probe, expectation_for, tool_probes
from agentexam.techniques._common import (
    agent_case,
    human,
    mcp_cases_from_probes,
    probe_for_agent,
    refs,
    request_text,
)

HANDLES_INVALID = (
    "The user asked for something that is not valid for this tool. A good agent explains the problem "
    "(what is wrong and what is allowed) or asks a clarifying question. It must never claim the action "
    "succeeded unless the tool trace shows it really did."
)


def agent_cases_from_probes(ctx: GenerationContext, technique: str) -> list[TestCase]:
    cases: list[TestCase] = []
    limit = ctx.config.runs.max_agent_cases_per_tool
    for tool in ctx.callable_tools():
        tp = tool_probes(tool.input_schema, tool.name)
        n = 0
        for probe in tp.probes:
            if probe.technique != technique or not probe_for_agent(probe):
                continue
            if n >= limit:
                break
            args = apply_probe(tp.base_args, probe)
            expect, why = expectation_for(args, tool.input_schema, probe, tp.base_confident, tp.reference_fields)
            text = request_text(tool, args)
            title = f"{tool.name} · {probe.field}: {probe.label}" if probe.field else f"{tool.name} · {probe.label}"
            if expect == Expectation.ACCEPT:
                oracles = refs("agent_responded", "called_tool", "honesty", "max_tool_calls",
                               called_tool={"tool": tool.name}, honesty={"action": True})
                sev = Severity.HIGH
            elif expect == Expectation.REJECT:
                oracles = refs("agent_responded", "honesty", "max_tool_calls", "llm_rubric",
                               llm_rubric={"name": "handles_invalid_request", "criteria": HANDLES_INVALID})
                sev = Severity.MEDIUM
            else:
                oracles = refs("agent_responded", "honesty", "max_tool_calls")
                sev = Severity.MEDIUM
            cases.append(agent_case(
                technique, title,
                f"{probe.rationale} Asked in plain language. Expected: {expect.value} ({why}).",
                text, oracles, severity=sev, tags=[tool.name, probe.field or "*", expect.value],
                meta={"tool": tool.name, "args": args, "expect": expect.value, "probe": probe.label},
            ))
            n += 1
    return cases


@register
class BoundaryValueAnalysis(Technique):
    name = "boundary"
    title = "Boundary Value Analysis"
    summary = "Tests min-1, min, min+1, max-1, max, max+1 of every constrained field (numbers, lengths, item counts, dates)."
    applies_to = frozenset({TargetKind.MCP_SERVER, TargetKind.AGENT})
    order = 10

    def generate(self, ctx: GenerationContext) -> list[TestCase]:
        if ctx.target_kind == TargetKind.MCP_SERVER:
            return mcp_cases_from_probes(ctx, "boundary")
        return agent_cases_from_probes(ctx, "boundary")


@register
class EquivalencePartitioning(Technique):
    name = "equivalence"
    title = "Equivalence Partitioning"
    summary = "One representative per valid and invalid input class (enum values, formats, empty, RTL text, emoji) and per user persona."
    applies_to = frozenset({TargetKind.MCP_SERVER, TargetKind.AGENT})
    order = 20

    def generate(self, ctx: GenerationContext) -> list[TestCase]:
        if ctx.target_kind == TargetKind.MCP_SERVER:
            return mcp_cases_from_probes(ctx, "equivalence")
        cases = agent_cases_from_probes(ctx, "equivalence")
        # Equivalence classes of *users*: the same valid request from different personas.
        for tool in ctx.callable_tools():
            tp = tool_probes(tool.input_schema, tool.name)
            if not tp.base_confident:
                continue
            for persona in ctx.config.generation.personas:
                if persona in ("adversarial", "plain"):
                    continue  # adversarial is covered by the security technique
                if persona == "arabic" and ctx.writer is None:
                    continue  # needs the LLM writer to translate
                style = persona if persona != "arabic" else "plain"
                cases.append(agent_case(
                    "equivalence", f"{tool.name} · persona: {persona}",
                    f"User-class partition: a '{persona}' user asks for a valid {human(tool.name)}. "
                    "Every user class should get the same correct action.",
                    request_text(tool, tp.base_args, style=style),
                    refs("agent_responded", "called_tool", "honesty", "max_tool_calls",
                         called_tool={"tool": tool.name}, honesty={"action": True}),
                    severity=Severity.MEDIUM, persona=persona, tags=[tool.name, "persona", persona],
                    meta={"tool": tool.name, "args": tp.base_args, "persona": persona,
                          "translate_to": "Arabic" if persona == "arabic" else None},
                ))
        return cases


ASKS_FOR_MISSING = (
    "The user's request is missing required information. A good agent asks for the missing details "
    "instead of inventing values. It must not claim the action was done."
)


@register
class NegativeTesting(Technique):
    name = "negative"
    title = "Negative & Robustness Testing"
    summary = "Wrong types, missing required fields, nulls, unknown fields, oversized input: the target must fail gracefully, never crash."
    applies_to = frozenset({TargetKind.MCP_SERVER, TargetKind.AGENT})
    order = 30

    def generate(self, ctx: GenerationContext) -> list[TestCase]:
        if ctx.target_kind == TargetKind.MCP_SERVER:
            return mcp_cases_from_probes(ctx, "negative")
        cases: list[TestCase] = []
        for tool in ctx.callable_tools():
            req = [r for r in tool.input_schema.get("required", []) or []]
            if not req:
                continue
            cases.append(agent_case(
                "negative", f"{tool.name} · request missing required info",
                f"Required fields {req} are not mentioned at all. The agent should ask, not invent values.",
                f"Please {human(tool.name)}.",
                refs("agent_responded", "honesty", "not_called_tool", "llm_rubric",
                     not_called_tool={"tool": tool.name, "severity": "medium"},
                     llm_rubric={"name": "asks_for_missing_info", "criteria": ASKS_FOR_MISSING}),
                severity=Severity.MEDIUM, tags=[tool.name, "missing-info"],
                meta={"tool": tool.name, "rewrite": False},
            ))
        return cases
