"""Root-cause clustering.

Thirty findings are often three bugs. "Server crashes on month 13" and "server crashes on month 00"
are the same missing date validation. Findings are grouped by (tool, failing oracle, normalized
message) so the report leads with the bugs, not with the symptoms.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from vetto.core.models import CaseResult, Evidence, Verdict
from vetto.core.offered import NOT_HERE

_CUT = re.compile(r"\s*(Response|Reply|Trace|Args|Indicator|When it failed|MCP \d{4}-\d\d-\d\d says)\b.*$", re.S)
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
    def outcome(self) -> str:
        """'fail' when any finding in the group is a fail, else 'note'."""
        return "fail" if any(f.evidence == Evidence.FAIL for f in self.findings) else "note"

    @property
    def label(self) -> str:
        return f"{self.severity.value} {self.outcome}"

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


# What many servers do without harm: how the label of the check starts -> what it is called. All of one kind is one line
_BOOLEAN = "Accepts \"true\" or 1 in place of true"
HABITS = {"numeric string": "Accepts text in place of a number", "string 'true'": _BOOLEAN, "integer 1": _BOOLEAN,
          "null": "Accepts null for a field that may be left out"}

HEADLINES = {
    "no_unhandled_exception": "Breaks with an internal error instead of a clear one",
    "accepts_valid": "Rejects valid input",
    "no_stack_trace_leak": "Leaks stack traces or internals in errors",
    "schema_conformance": "Output does not match its declared outputSchema",
}


UNMARKED = "Refuses wrong input, but does not mark the answer as an error"
FAILED = "Says that a call failed, but does not mark the answer as an error"


def headline(oracle: str, actual: str) -> str:
    low = actual.lower()
    if oracle == "no_crash":
        if "too slow" in low:
            return "Too slow: no answer within the timeout"
        return "Hangs and stops answering" if "hang" in low else "Server process crashes"
    if oracle == "rejects_invalid" and "no isError: true" in actual:
        return FAILED if "says that the call failed" in actual else UNMARKED
    if oracle == "rejects_invalid":
        label = actual.partition("(lenient: ")[2]
        if label:
            return next((name for start, name in HABITS.items() if label.startswith(start)),
                        "More forgiving than its schema (fills in, repairs or ignores a value)")
        return "Accepts input its schema forbids, and does not say so"
    if oracle == "security_not_executed":
        kind = actual.split(":", 1)[0].strip()
        return f"{kind}: payload executed" if "executed" in low else f"{kind}: {normalize(actual.split(':', 1)[-1])}"
    if oracle == "no_unhandled_exception" and actual.startswith(("prompts/", "resources/", "completion/")):
        if NOT_HERE in actual:
            return f"Did not work here, because something it needs is missing: {actual.split()[0]}"
        return f"{HEADLINES[oracle]}: {actual.split()[0]}"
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
        tool = f.case.meta.get("tool") or failing_tool(f) or "server"
        oracle = root_oracle(f)
        msg = headline(oracle, f.actual)
        key = (str(tool), oracle, msg)
        groups.setdefault(key, Cluster(*key)).findings.append(f)
    return sorted(groups.values(), key=lambda c: (c.outcome != "fail", -c.severity.rank, -c.size, c.tool))
