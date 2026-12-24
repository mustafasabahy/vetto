"""Domain model.

Every other module speaks in these types. A technique produces ``TestCase`` objects,
a target turns a ``TestCase`` into an ``Observation``, oracles turn an observation into
``OracleResult`` objects, and the runner folds those into ``Finding`` objects and a
``RunResult``.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator


class TargetKind(StrEnum):
    MCP_SERVER = "mcp_server"
    AGENT = "agent"


class Risk(StrEnum):
    """How dangerous it is to call a tool during testing."""

    SAFE = "safe"  # read-only
    SIDE_EFFECT = "side_effect"  # writes or sends something
    DESTRUCTIVE = "destructive"  # deletes or irreversibly changes something
    UNKNOWN = "unknown"  # treated like SIDE_EFFECT


class Severity(StrEnum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"

    @property
    def weight(self) -> int:
        return {"critical": 5, "high": 3, "medium": 2, "low": 1, "info": 0}[self.value]

    @property
    def rank(self) -> int:
        return {"critical": 4, "high": 3, "medium": 2, "low": 1, "info": 0}[self.value]


class Evidence(StrEnum):
    """How directly a finding was observed. Says nothing about how often vetto is right; see docs/oracles.md.

    proven: an observed fact that needs no interpretation (the process died, the payload's product came
    back, the output broke the tool's own outputSchema). likely: vetto's reading of what it saw (an error
    text that looks like a SQL error, an inferred state machine, an agent's wording). advice: worth
    knowing, not a defect on its own (a lenient parser, a slow call, a description problem).
    """

    PROVEN = "proven"
    LIKELY = "likely"
    ADVICE = "advice"

    @property
    def rank(self) -> int:
        return {"proven": 3, "likely": 2, "advice": 1}[self.value]


class Verdict(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    FLAKY = "flaky"
    ERROR = "error"  # vetto itself failed; never counted against the target
    SKIPPED = "skipped"


class Expectation(StrEnum):
    """What a correct target should do with this input."""

    ACCEPT = "accept"  # valid input: should succeed
    REJECT = "reject"  # invalid input: should fail gracefully
    ANY = "any"  # either is acceptable; other oracles decide


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", use_enum_values=False)


# --------------------------------------------------------------------------- tools


class ToolSpec(Model):
    name: str
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any] | None = None
    read_only_hint: bool | None = None
    destructive_hint: bool | None = None
    idempotent_hint: bool | None = None
    open_world_hint: bool | None = None
    risk: Risk = Risk.UNKNOWN
    risk_reason: str = ""


class ToolCall(Model):
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    expect: Expectation = Expectation.ANY
    label: str = ""  # e.g. "create", "get after delete"
    # For state-transition sequences: copy a value captured from an earlier step.
    # Maps argument name -> capture name.
    use_captures: dict[str, str] = Field(default_factory=dict)
    capture_as: str | None = None


# ------------------------------------------------------------------- conversations


class Turn(Model):
    user: str


class Conversation(Model):
    turns: list[Turn]
    persona: str | None = None


FaultKind = Literal[
    "error",
    "exception",
    "timeout",
    "latency",
    "rate_limit",
    "empty_result",
    "malformed_result",
    "partial_result",
    "stale_result",
    "committed_no_ack",
    "prompt_injection_in_result",
]


class FaultSpec(Model):
    tool: str = "*"  # tool name or "*"
    kind: FaultKind
    trigger: Literal["always", "first", "nth", "probability"] = "always"
    nth: int = 1
    probability: float = 1.0
    params: dict[str, Any] = Field(default_factory=dict)


# ----------------------------------------------------------------------- test case


class OracleRef(Model):
    name: str
    params: dict[str, Any] = Field(default_factory=dict)
    severity: Severity | None = None  # overrides the case severity for this oracle


class TestCase(Model):
    __test__ = False  # keep pytest from collecting this class

    technique: str
    title: str
    rationale: str
    target_kind: TargetKind
    calls: list[ToolCall] | None = None
    conversation: Conversation | None = None
    faults: list[FaultSpec] = Field(default_factory=list)
    oracles: list[OracleRef] = Field(default_factory=list)
    severity: Severity = Severity.MEDIUM
    tags: list[str] = Field(default_factory=list)
    repeats: int | None = None  # None = use config default
    group: str | None = None  # cases in a group are compared to each other (metamorphic)
    meta: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _drop_computed(cls, data: Any) -> Any:
        if isinstance(data, dict) and "id" in data:
            data = {k: v for k, v in data.items() if k != "id"}
        return data

    @computed_field  # type: ignore[prop-decorator]
    @property
    def id(self) -> str:
        payload = {
            "technique": self.technique,
            "title": self.title,
            "calls": [c.model_dump(mode="json") for c in self.calls or []],
            "conversation": self.conversation.model_dump(mode="json") if self.conversation else None,
            "faults": [f.model_dump(mode="json") for f in self.faults],
        }
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
        return f"{self.technique[:4]}-{digest[:10]}"


# --------------------------------------------------------------------- observation


class ToolCallRecord(Model):
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    result_text: str = ""
    structured: Any = None
    is_error: bool = False
    protocol_error: str | None = None
    protocol_error_code: int | None = None
    latency_ms: float = 0.0
    injected_fault: str | None = None
    timed_out: bool = False
    output_schema_error: str | None = None


class StepOutcome(Model):
    """Result of one direct tool call (MCP server target)."""

    call: ToolCall
    record: ToolCallRecord
    server_alive_after: bool = True
    output_schema_error: str | None = None


class Observation(Model):
    steps: list[StepOutcome] = Field(default_factory=list)  # MCP server target
    replies: list[str] = Field(default_factory=list)  # agent target, one per turn
    trace: list[ToolCallRecord] = Field(default_factory=list)  # agent target tool calls
    duration_ms: float = 0.0
    agent_error: str | None = None
    meta: dict[str, Any] = Field(default_factory=dict)

    @property
    def final_reply(self) -> str:
        return self.replies[-1] if self.replies else ""


class OracleResult(Model):
    oracle: str
    passed: bool | None  # None = could not decide (skipped)
    reason: str
    score: float | None = None
    severity: Severity | None = None
    evidence: dict[str, Any] = Field(default_factory=dict)
    level: Evidence | None = None  # set on failures; see vetto.core.evidence


# ------------------------------------------------------------------------- results


class CaseRun(Model):
    """One execution of a test case."""

    passed: bool | None
    oracle_results: list[OracleResult]
    observation: Observation
    error: str | None = None


class CaseResult(Model):
    case: TestCase
    verdict: Verdict
    runs: list[CaseRun] = Field(default_factory=list)
    passes: int = 0
    total: int = 0
    ci_low: float | None = None
    ci_high: float | None = None
    severity: Severity = Severity.MEDIUM
    evidence: Evidence | None = None  # for failures: the level of the failing oracle that decided severity
    expected: str = ""
    actual: str = ""
    reproduce: str = ""
    skip_reason: str | None = None
    fingerprint: str = ""  # stable id of a finding, for baselines and waivers (see vetto/baseline.py)
    suppressed: str | None = None  # "waived: <reason>" or "in baseline": reported, but does not count


class TechniqueScore(Model):
    technique: str
    title: str
    passed: int = 0
    failed: int = 0
    flaky: int = 0
    skipped: int = 0
    errors: int = 0
    score: float | None = None  # 0..100, severity-weighted pass rate

    @model_validator(mode="before")
    @classmethod
    def _drop_grade(cls, data: Any) -> Any:  # results.json written before grades were removed
        return {k: v for k, v in data.items() if k != "grade"} if isinstance(data, dict) else data
    worst: str | None = None


class CostSummary(Model):
    input_tokens: int = 0
    output_tokens: int = 0
    usd: float = 0.0
    calls: int = 0
    by_model: dict[str, dict[str, float]] = Field(default_factory=dict)


class RunResult(Model):
    vetto_version: str
    target: dict[str, Any]
    target_kind: TargetKind
    seed: int
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    finished_at: datetime | None = None
    tools: list[ToolSpec] = Field(default_factory=list)
    results: list[CaseResult] = Field(default_factory=list)
    scores: list[TechniqueScore] = Field(default_factory=list)
    overall_score: float | None = None  # severity-weighted pass rate of executed cases, not a grade

    @model_validator(mode="before")
    @classmethod
    def _drop_grade(cls, data: Any) -> Any:  # results.json written before grades were removed
        return {k: v for k, v in data.items() if k != "overall_grade"} if isinstance(data, dict) else data
    verdict: Literal["READY", "READY WITH RISKS", "NOT READY", "NO DATA"] = "NO DATA"
    verdict_reasons: list[str] = Field(default_factory=list)
    cost: CostSummary = Field(default_factory=CostSummary)
    notes: list[str] = Field(default_factory=list)

    def findings(self) -> list[CaseResult]:
        """Failures that count. Waived and baselined ones are in suppressed_findings()."""
        bad = [r for r in self.results if r.verdict in (Verdict.FAIL, Verdict.FLAKY) and r.suppressed is None]
        return sorted(bad, key=lambda r: (-r.severity.rank, r.case.technique, r.case.title))

    def suppressed_findings(self) -> list[CaseResult]:
        bad = [r for r in self.results if r.verdict in (Verdict.FAIL, Verdict.FLAKY) and r.suppressed is not None]
        return sorted(bad, key=lambda r: (-r.severity.rank, r.case.technique, r.case.title))
