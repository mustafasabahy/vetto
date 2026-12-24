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
    # observed facts
    "no_crash": P,                  # the process died or stopped answering health checks
    "no_unhandled_exception": P,    # a raw exception came back as JSON-RPC -32603
    "schema_conformance": P,        # the result broke the tool's own outputSchema
    "security_not_executed": P,     # the payload's product, /etc/passwd or uid= came back
    "hostile_file_handled": P,      # entity content, entity expansion, a file outside the folder
    "stdout_clean": P,              # non-protocol bytes on a stdio server's stdout
    "rejects_invalid": P,           # input its own schema forbids was accepted
    # vetto's interpretation
    "accepts_valid": L,
    "no_stack_trace_leak": L,
}

# Cases whose 'must reject' comes straight from the schema.
SCHEMA_TECHNIQUES = frozenset({"boundary", "equivalence", "negative"})


def level_of(case: TestCase, result: OracleResult) -> Evidence:
    if result.level is not None:
        return result.level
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
