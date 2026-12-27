"""The two outcomes: fail and note.

A fail is an observed fact (see ``DEFAULT_LEVEL``) and only a fail can make a run NOT READY or fail CI.
Everything else vetto saw is a note. With ``--strict``, input the schema clearly forbids that was
accepted is a fail too.

Every registered oracle has a default outcome here; a test fails when an oracle is added without one. An
oracle overrides it for a single failure with ``self.fail(..., level=Evidence.NOTE)`` when one of its
branches is an interpretation rather than a fact.
"""

from __future__ import annotations

from typing import Any

from vetto.core.models import CaseResult, Evidence, OracleResult, TestCase, Verdict

F, N = Evidence.FAIL, Evidence.NOTE

# Raw messages over HTTP. vetto.rules says which of their rules can be a fail. Until those were compared with ordinary servers of
# the official SDKs over HTTP, every one of them is a note, and this is the one place that changes it
HTTP_IS_CHECKED = False


def capped(meta: dict[str, Any]) -> bool:
    return bool(meta.get("http")) and not HTTP_IS_CHECKED


DEFAULT_LEVEL: dict[str, Evidence] = {
    "no_crash": F,                  # the process died, or the call and a health check both got no answer
    "no_unhandled_exception": F,    # JSON-RPC -32603 or a raw stack trace instead of a tool result
    "schema_conformance": F,        # the result broke the tool's own outputSchema
    "security_not_executed": F,     # the payload's product, /etc/passwd or uid= came back
    "hostile_file_handled": F,      # entity content, entity expansion, a file outside the folder
    "stdout_clean": F,              # non-protocol bytes on a stdio server's stdout
    "no_stack_trace_leak": F,       # an exact stack trace signature in an error
    "list_answers": F,              # a declared list crashes, hangs or answers -32603 (its other failures are notes)
    "spec_rule": N,                 # a fail only for a MUST in the negotiated version, see vetto.rules
    "refuses": N,                   # the same
    "offered_answer": N,            # the same
    "wire": F,                      # the server ends or hangs after a raw message; a broken rule has the level of the rule
    "environment": F,               # a random value vetto put in the server's environment came back
    "definition_text": N,           # hidden text, or an order for the model, in what a tool says about itself
    "definition_change": N,         # not what the lock file says (a fail with report.fail_on_change)
    "hidden_error": N,              # an error that tells the model nothing (a fail when the server's log proves a crash)
    "result_shape": N,              # a content block a client cannot use, structured output without text
    "relation": F,                  # a relation between tools that the user accepted in vetto.yaml does not hold
    "expected": F,                  # an answer is not what the user wrote under expect:
    "annotation": N,                # a tool that says readOnlyHint or idempotentHint changed something (in vetto's own container)
    "rejects_invalid": N,           # input its own schema forbids was accepted (a fail with --strict)
    "accepts_valid": N,             # valid input was rejected: the tool is not covered
}

# Cases whose 'must reject' comes straight from the schema.
SCHEMA_TECHNIQUES = frozenset({"boundary", "equivalence", "negative"})


def level_of(case: TestCase, result: OracleResult, strict: bool = False) -> Evidence:
    if capped(case.meta):
        return N
    if result.level is not None:
        return result.level
    if (strict and result.oracle == "rejects_invalid" and case.technique in SCHEMA_TECHNIQUES
            and (result.evidence or {}).get("clear")):
        return F
    return DEFAULT_LEVEL.get(result.oracle, N)


def stamp(case: TestCase, results: list[OracleResult], strict: bool = False) -> None:
    """Set the outcome on every failing oracle result."""
    for r in results:
        if r.passed is False:
            r.level = level_of(case, r, strict)


def case_level(res: CaseResult, deciding: OracleResult | None) -> Evidence | None:
    """The outcome of the oracle that decided the case. A result that did not reproduce is a note."""
    if res.verdict not in (Verdict.FAIL, Verdict.FLAKY) or deciding is None:
        return None
    level = deciding.level or level_of(res.case, deciding)
    return N if res.verdict == Verdict.FLAKY else level
