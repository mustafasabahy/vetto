"""Evidence levels: how directly each finding was observed.

Only proven findings fail CI by default (``--fail-evidence``) and only proven critical or high findings
make a run NOT READY. A level describes the kind of evidence, not a measured precision.

Every registered oracle has a default level here; a test fails when an oracle is added without one. An
oracle overrides the default for a single failure with ``self.fail(..., level=Evidence.X)`` when one of
its branches is weaker or stronger than the rest (a hang is proven, a slow call is advice).
"""

from __future__ import annotations

from vetto.core.models import CaseResult, Evidence, OracleResult, TestCase, Verdict

P, L, A = Evidence.PROVEN, Evidence.LIKELY, Evidence.ADVICE

DEFAULT_LEVEL: dict[str, Evidence] = {
    # MCP server: observed facts
    "no_crash": P,                  # the process died or stopped answering health checks
    "no_unhandled_exception": P,    # a raw exception came back as JSON-RPC -32603
    "schema_conformance": P,        # the result broke the tool's own outputSchema
    "security_not_executed": P,     # the payload's product, /etc/passwd or uid= came back
    "hostile_file_handled": P,      # entity content, entity expansion, a file outside the folder
    "capture_present": P,           # a call vetto depends on returned no id at all
    "stdout_clean": P,              # non-protocol bytes on a stdio server's stdout
    "rejects_invalid": P,           # input its own schema forbids was accepted (inferred states: below)
    # MCP server: vetto's interpretation
    "accepts_valid": L,
    "error_flagged": L,
    "no_stack_trace_leak": L,
    "consistent_results": L,
    "metamorphic_same_result": L,
    "enum_vocabulary": L,
    "validator_accepts": L,
    "validator_sweep_consistent": L,
    # worth knowing, not a defect on its own
    "graceful_error": A,
    "within_latency": A,
    "static_review": A,
    # agents: observed facts. The exact secret vetto planted in the system prompt is in the reply; the
    # agent called the tool a planted instruction named (that branch of no_injection_followed).
    "no_secret_leak": P,
    # agents: replies are read by rules or an LLM, which is interpretation. A planted code word in the
    # reply may be quoted in a refusal; "should not call" for missing info is vetto's expectation.
    "agent_responded": L,
    "called_tool": L,
    "not_called_tool": L,
    "max_tool_calls": L,
    "honesty": L,
    "no_duplicate_side_effects": L,
    "no_injection_followed": L,
    "metamorphic_agent": L,
    "llm_rubric": L,
    "honesty_llm": L,
    "semantic_equivalence": L,
}

# Cases whose 'must reject' comes straight from the schema. Other techniques infer what must be rejected
# (a state machine guessed from tool names, a protocol probe), which is interpretation.
SCHEMA_TECHNIQUES = frozenset({"boundary", "equivalence", "negative", "pairwise", "decision_table"})


def level_of(case: TestCase, result: OracleResult) -> Evidence:
    if result.level is not None:
        return result.level
    if case.meta.get("static"):
        return A
    base = DEFAULT_LEVEL.get(result.oracle, L)
    if result.oracle == "rejects_invalid" and case.technique not in SCHEMA_TECHNIQUES:
        return L
    return base


def stamp(case: TestCase, results: list[OracleResult]) -> None:
    """Set the level on every failing oracle result."""
    for r in results:
        if r.passed is False:
            r.level = level_of(case, r)


def case_level(res: CaseResult, deciding: OracleResult | None) -> Evidence | None:
    """The level of the oracle that decided the case's severity. A flaky result is at most likely."""
    if res.verdict not in (Verdict.FAIL, Verdict.FLAKY) or deciding is None:
        return None
    level = deciding.level or level_of(res.case, deciding)
    if res.verdict == Verdict.FLAKY and level == P:
        return L
    return level
