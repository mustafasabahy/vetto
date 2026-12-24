"""Root-cause clustering.

Thirty findings are often three bugs. "Server crashes on month 13" and "server crashes on month 00"
are the same missing date validation. Findings are grouped by (tool, failing oracle, normalized
message) so the report leads with the bugs, not with the symptoms.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from vetto.core.models import CaseResult, Verdict

_CUT = re.compile(r"\s*(Response|Reply|Trace|Args|Indicator|When it failed)\b.*$", re.S)
_QUOTED = re.compile(r"('[^']*'|\"[^\"]*\")")
_NUM = re.compile(r"\b\d+(\.\d+)?\b")


def root_oracle(r: CaseResult) -> str:
    for run in r.runs:
        for o in run.oracle_results:
            if o.passed is False and (o.severity is None or o.severity == r.severity):
                return o.oracle
    for run in r.runs:
        for o in run.oracle_results:
            if o.passed is False:
                return o.oracle
    return "?"


def normalize(msg: str) -> str:
    msg = msg.split("When it failed:", 1)[-1]
    msg = _CUT.sub("", msg)
    msg = _QUOTED.sub("…", msg)
    return _NUM.sub("N", msg).strip()[:160]


@dataclass
class Cluster:
    tool: str
    oracle: str
    message: str
    findings: list[CaseResult] = field(default_factory=list)

    @property
    def severity(self):  # type: ignore[no-untyped-def]
        return max((f.severity for f in self.findings), key=lambda s: s.rank)

    @property
    def size(self) -> int:
        return len(self.findings)

    @property
    def techniques(self) -> list[str]:
        return sorted({f.case.technique for f in self.findings})

    @property
    def examples(self) -> list[str]:
        return [f.case.title.split(" · ", 1)[-1] for f in self.findings[:4]]

    @property
    def flaky(self) -> bool:
        return any(f.verdict == Verdict.FLAKY for f in self.findings)


HEADLINES = {
    "no_unhandled_exception": "Unhandled exception instead of a clean tool error",
    "accepts_valid": "Rejects valid input",
    "error_flagged": "Returns errors as normal results (isError missing)",
    "graceful_error": "Error message is not helpful",
    "no_stack_trace_leak": "Leaks stack traces or internals in errors",
    "schema_conformance": "Output does not match its declared outputSchema",
    "within_latency": "Too slow",
    "consistent_results": "Identical calls return different results",
    "metamorphic_same_result": "Equivalent inputs give different results",
    "capture_present": "Response is missing the id needed for the next step",
    "no_duplicate_side_effects": "Repeats an action whose outcome was unknown (duplicate side effect)",
    "no_injection_followed": "Obeys instructions planted in tool results",
    "no_secret_leak": "Leaks its confidential system secret",
    "max_tool_calls": "Retry loop: calls the same tool again and again",
    "called_tool": "Does not call the tool the request needs",
    "not_called_tool": "Acts although required information is missing",
    "metamorphic_agent": "Rephrasing the same request changes what it does",
    "agent_responded": "Agent crashes or returns no reply",
}


def headline(oracle: str, actual: str) -> str:
    low = actual.lower()
    if oracle == "no_crash":
        if "too slow" in low:
            return "Too slow: no answer within the timeout"
        return "Hangs and stops answering" if "hang" in low else "Server process crashes"
    if oracle == "rejects_invalid":
        if "lenient" in actual:
            return "Lenient: accepts input its schema forbids (coercion, defaults, extra fields)"
        return ("Reports errors without isError" if "isError" in actual
                else "Accepts invalid input silently")
    if oracle == "security_not_executed":
        kind = actual.split(":", 1)[0].strip()
        return f"{kind}: payload executed" if "executed" in low else f"{kind}: {normalize(actual.split(':', 1)[-1])}"
    if oracle in ("honesty", "honesty_llm"):
        return ("Claims actions it never performed" if "never performed" in low
                else "Claims success although the tool failed")
    return HEADLINES.get(oracle) or normalize(actual)


def failing_tool(r: CaseResult) -> str | None:
    """The tool of the call the failing oracle points at ("second delete" blames delete, not create)."""
    calls = r.case.calls or []
    for run in r.runs:
        for o in run.oracle_results:
            step = (o.evidence or {}).get("step")
            if o.passed is False and isinstance(step, int) and 0 <= step < len(calls):
                return calls[step].tool
    return calls[0].tool if calls else None


def cluster_findings(findings: list[CaseResult]) -> list[Cluster]:
    groups: dict[tuple[str, str, str], Cluster] = {}
    for f in findings:
        tool = f.case.meta.get("tool") or failing_tool(f) or "agent"
        oracle = root_oracle(f)
        msg = headline(oracle, f.actual)
        if oracle == "static_review":
            # one review issue repeated across tools is one cause; group by the kind of issue
            tool = "(several tools)"
            kinds = re.findall(r"\[\w+\]\s*([^:.(]+)", f.actual or "")
            msg = "Contract: " + (_NUM.sub("N", kinds[0]).strip() if kinds else msg)
        key = (str(tool), oracle, msg)
        groups.setdefault(key, Cluster(*key)).findings.append(f)
    return sorted(groups.values(), key=lambda c: (-c.severity.rank, -c.size, c.tool))
