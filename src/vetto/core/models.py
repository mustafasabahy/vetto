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
from typing import Any, ClassVar, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator


class TargetKind(StrEnum):
    MCP_SERVER = "mcp_server"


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
    def rank(self) -> int:
        return {"critical": 4, "high": 3, "medium": 2, "low": 1, "info": 0}[self.value]


class Evidence(StrEnum):
    """The two outcomes of a finding; see docs/oracles.md.

    fail: an observed fact that needs no interpretation (the process died, a hang that health checks
    confirm, JSON-RPC -32603, output that breaks the tool's own outputSchema, a payload that ran),
    confirmed again in a fresh server process. note: worth knowing, never fails a run by itself (input
    the schema forbids was accepted, unless --strict; valid input rejected; a text that looks like SQL).
    """

    FAIL = "fail"
    NOTE = "note"

    @classmethod
    def _missing_(cls, value: object) -> Evidence | None:
        # run.json and vetto.lock.json written before the two outcomes: proven, likely, advice
        return {"proven": cls.FAIL, "likely": cls.NOTE, "advice": cls.NOTE}.get(str(value))

    @property
    def rank(self) -> int:
        return 2 if self is Evidence.FAIL else 1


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

    # keys written by older versions (agent testing, grades, cost) that are dropped when a file is read
    _LEGACY: ClassVar[frozenset[str]] = frozenset()

    @model_validator(mode="before")
    @classmethod
    def _drop_legacy(cls, data: Any) -> Any:
        if isinstance(data, dict) and cls._LEGACY:
            return {k: v for k, v in data.items() if k not in cls._LEGACY}
        return data


# --------------------------------------------------------------------------- tools

TOOL_CALL = "tools/call"
NO_TOOL = "vetto_nonexistent_tool"
ABSOLUTE = "the same file by its absolute path"  # label of a call that shows whether a tool has a folder of its own


class ToolSpec(Model):
    """A tool. Prompts and resource templates take this form too when cases are generated for them."""

    name: str
    method: str = Field(default=TOOL_CALL, exclude=True)  # what uses it: tools/call, prompts/get, resources/read
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any] | None = None
    read_only_hint: bool | None = None
    destructive_hint: bool | None = None
    idempotent_hint: bool | None = None
    open_world_hint: bool | None = None
    risk: Risk = Risk.UNKNOWN
    risk_reason: str = ""

    @property
    def label(self) -> str:
        """The start of a case title: a prompt and a tool may share a name."""
        return {"prompts/get": "prompt ", "resources/read": "template "}.get(self.method, "") + self.name


class ToolCall(Model):
    """One request. For anything but tools/call, vetto.core.offered says how the fields map to it."""

    tool: str
    method: str = TOOL_CALL
    arguments: dict[str, Any] = Field(default_factory=dict)
    expect: Expectation = Expectation.ANY
    label: str = ""  # e.g. "create", "get after delete"
    # For state-transition sequences: copy a value captured from an earlier step.
    # Maps argument name -> capture name.
    use_captures: dict[str, str] = Field(default_factory=dict)
    capture_as: str | None = None


# ------------------------------------------------------------------------ surface


class ListWalk(Model):
    """What happened when vetto asked for one list, page by page."""

    method: str
    declared: bool  # the server declares the capability this list belongs to
    pages: int = 0
    items: int = 0
    repeated_cursor: str | None = None  # a nextCursor the server had already sent: following it never ends
    stale_pages: int = 0  # pages in a row that repeated known items, when that stopped the walk
    stopped: str | None = None  # vetto's own limit was reached before the last page
    cache_scopes: list[str] = Field(default_factory=list)  # the different cacheScope values over all pages
    refused: str | None = None  # the official SDK rejects the answer: it does not match the MCP schema
    error: str | None = None
    error_code: int | None = None
    timed_out: bool = False
    died: bool = False

    @property
    def complete(self) -> bool:
        return self.error is None and self.repeated_cursor is None and not self.stale_pages and self.stopped is None


class SurfaceItem(Model):
    """A resource, a resource template or a prompt, as the server lists it."""

    id: str  # the uri, the uriTemplate or the prompt name
    name: str = ""
    mime_type: str | None = None
    arguments: list[dict[str, Any]] = Field(default_factory=list)  # of a prompt, or the variables of a template
    unusable: str = ""  # why vetto cannot fill in this template
    values: dict[str, str] = Field(default_factory=dict, exclude=True)  # real values the server itself gave
    confirmed: bool = Field(default=False, exclude=True)  # they come from a listed resource, so it must be readable


class Surface(Model):
    protocol_version: str = ""
    handshake: Literal["initialize", "server/discover", ""] = ""
    supported_versions: list[str] = Field(default_factory=list)  # what server/discover says it also speaks
    server_name: str = ""
    server_version: str = ""
    capabilities: dict[str, Any] = Field(default_factory=dict)
    lists: dict[str, ListWalk] = Field(default_factory=dict)
    resources: list[SurfaceItem] = Field(default_factory=list)
    templates: list[SurfaceItem] = Field(default_factory=list)
    prompts: list[SurfaceItem] = Field(default_factory=list)
    ignored_tools: dict[str, str] = Field(default_factory=dict)  # listed, but a client must not use them: why
    asked_client: list[str] = Field(default_factory=list)  # client features a tool used: roots, elicitation
    unsupported: str | None = None  # the SDK shares no protocol version with this server: nothing was listed
    # in run.json the tools are already under "tools"
    tools: list[ToolSpec] = Field(default_factory=list, exclude=True)
    raw_tools: list[dict[str, Any]] = Field(default_factory=list, exclude=True)
    raw: dict[str, list[dict[str, Any]]] = Field(default_factory=dict, exclude=True)  # list method -> its items as sent
    instructions: str = Field(default="", exclude=True)  # what the server tells every model that uses it
    # one hash for each field of each item, see vetto.analysis.definitions
    definitions: dict[str, dict[str, dict[str, str | None]]] = Field(default_factory=dict)

    def declares(self, capability: str) -> bool:
        return capability in self.capabilities

    @property
    def tool_names(self) -> list[str]:
        """In the order the server sent them, duplicates included."""
        return [str(t.get("name", "")) for t in self.raw_tools]


class CoverageRow(Model):
    """One declared item and what vetto did with it. See vetto.core.coverage."""

    kind: str  # list, tool, resource, template, prompt, completion, feature, protocol version
    name: str
    status: Literal["TESTED", "SKIPPED", "NOT SUPPORTED YET"]
    reason: str = ""  # why it was not tested, or what limits a TESTED row
    unlock: str = ""  # the flag or vetto.yaml line that changes it, when there is one
    detail: str = ""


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
    _LEGACY = frozenset({"conversation", "faults"})

    calls: list[ToolCall] | None = None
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
            # without the default method: older versions had no other, and their ids must stay valid
            "calls": [c.model_dump(mode="json", exclude={"method"} if c.method == TOOL_CALL else None)
                      for c in self.calls or [] if c.label != ABSOLUTE],  # added later: the case is the same one
            "conversation": None,  # kept so case ids match those of older versions
            "faults": [],
        }
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
        return f"{self.technique[:4]}-{digest[:10]}"


# --------------------------------------------------------------------- observation


class ToolCallRecord(Model):
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    result_text: str = ""
    structured: Any = None
    raw: dict[str, Any] | None = Field(default=None, exclude=True)  # the result as sent, for anything but a tool
    is_error: bool = False
    protocol_error: str | None = None
    protocol_error_code: int | None = None
    _LEGACY = frozenset({"injected_fault"})

    latency_ms: float = 0.0
    timed_out: bool = False
    output_schema_error: str | None = None
    output_level: Evidence | None = Field(default=None, exclude=True)  # when the output breaks only a format, see schema/formats.py
    refused: tuple[str, str] | None = Field(default=None, exclude=True)  # what vetto's own container kept from the server during this call


class StepOutcome(Model):
    """Result of one request."""

    call: ToolCall
    record: ToolCallRecord
    server_alive_after: bool = True
    output_schema_error: str | None = None


class Observation(Model):
    _LEGACY = frozenset({"replies", "trace", "agent_error"})

    steps: list[StepOutcome] = Field(default_factory=list)
    duration_ms: float = 0.0
    meta: dict[str, Any] = Field(default_factory=dict)
    exchange: Any = Field(default=None, exclude=True)  # what the raw client saw, see vetto.targets.wire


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
    _LEGACY = frozenset({"ci_low", "ci_high"})
    case: TestCase
    verdict: Verdict
    runs: list[CaseRun] = Field(default_factory=list)
    passes: int = 0
    total: int = 0
    severity: Severity = Severity.MEDIUM
    evidence: Evidence | None = None  # for failures: the level of the failing oracle that decided severity
    expected: str = ""
    actual: str = ""
    reproduce: str = ""
    skip_reason: str | None = None
    fingerprint: str = ""  # stable id of a finding, for baselines and waivers (see vetto/baseline.py)
    suppressed: str | None = None  # "waived: <reason>" or "in baseline": reported, but does not count
    confirmed: bool | None = None  # a fail ran again in a fresh server process: True reproduced, False did not


class TechniqueScore(Model):
    technique: str
    title: str
    passed: int = 0
    failed: int = 0
    flaky: int = 0
    skipped: int = 0
    errors: int = 0
    _LEGACY = frozenset({"grade", "score"})
    worst: str | None = None


class RunResult(Model):
    vetto_version: str
    target: dict[str, Any]
    target_kind: TargetKind
    seed: int
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    finished_at: datetime | None = None
    tools: list[ToolSpec] = Field(default_factory=list)
    surface: Surface | None = None  # None in files written before 0.3
    coverage: list[CoverageRow] = Field(default_factory=list)
    results: list[CaseResult] = Field(default_factory=list)
    scores: list[TechniqueScore] = Field(default_factory=list)

    _LEGACY = frozenset({"overall_grade", "overall_score", "cost"})

    @model_validator(mode="before")
    @classmethod
    def _old_verdict(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("verdict") == "READY WITH RISKS":
            return {**data, "verdict": "READY WITH NOTES"}
        return data

    verdict: Literal["READY", "READY WITH NOTES", "NOT READY", "NO DATA"] = "NO DATA"
    verdict_reasons: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    usability: list[str] = Field(default_factory=list)  # tips, one sentence or two each. They never count
    list_size: str = ""  # how much of a model's room the list of tools takes, in words

    def findings(self) -> list[CaseResult]:
        """Failures that count. Waived and baselined ones are in suppressed_findings()."""
        bad = [r for r in self.results if r.verdict in (Verdict.FAIL, Verdict.FLAKY) and r.suppressed is None]
        return sorted(bad, key=lambda r: (-r.severity.rank, r.case.technique, r.case.title))

    def suppressed_findings(self) -> list[CaseResult]:
        bad = [r for r in self.results if r.verdict in (Verdict.FAIL, Verdict.FLAKY) and r.suppressed is not None]
        return sorted(bad, key=lambda r: (-r.severity.rank, r.case.technique, r.case.title))


# every word that a report may only have in this exact form
OWN_WORDS = frozenset(str(w) for words in (TargetKind, Risk, Severity, Evidence, Verdict, Expectation, *(
    get_args(m.model_fields[f].annotation) for m, f in ((Surface, "handshake"), (CoverageRow, "status"), (RunResult, "verdict")))) for w in words)
