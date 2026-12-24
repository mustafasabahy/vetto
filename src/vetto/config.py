"""``vetto.yaml`` schema, loading, env interpolation and secret redaction."""

from __future__ import annotations

import os
import re
import shlex
from datetime import date
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError, model_validator

from vetto.core.models import TargetKind


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MCPTargetConfig(_M):
    transport: Literal["stdio", "http"] = "stdio"
    command: str | None = None
    env: dict[str, str] = Field(default_factory=dict)
    cwd: str | None = None
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check(self) -> MCPTargetConfig:
        if self.transport == "stdio" and not self.command:
            raise ValueError("mcp.command is required for stdio transport")
        if self.transport == "http" and not self.url:
            raise ValueError("mcp.url is required for http transport")
        return self

    def argv(self) -> list[str]:
        assert self.command
        return shlex.split(self.command)

    def label(self) -> str:
        return self.command if self.transport == "stdio" and self.command else (self.url or "?")


class HTTPAgentConfig(_M):
    url: str
    method: Literal["POST", "PUT"] = "POST"
    headers: dict[str, str] = Field(default_factory=dict)
    request_template: dict[str, Any] = Field(default_factory=lambda: {"message": "{{message}}"})
    response_path: str = "$.reply"
    trace_path: str | None = None
    timeout_seconds: float = 60


class PythonAgentConfig(_M):
    callable: str  # "package.module:function"


class BuiltinAgentConfig(_M):
    model: str = "claude-sonnet-5-5"
    system_prompt: str | None = None
    system_prompt_file: str | None = None
    max_turns: int = 8
    effort: Literal["low", "medium", "high"] = "low"


class AgentTargetConfig(_M):
    adapter: Literal["http", "python", "builtin"] = "builtin"
    http: HTTPAgentConfig | None = None
    python: PythonAgentConfig | None = None
    builtin: BuiltinAgentConfig = Field(default_factory=BuiltinAgentConfig)
    mcp_servers: list[MCPTargetConfig] = Field(default_factory=list)
    trace_file: str | None = None  # where an external agent's vetto proxy writes its trace

    @model_validator(mode="after")
    def _check(self) -> AgentTargetConfig:
        if self.adapter == "http" and self.http is None:
            raise ValueError("agent.http is required when adapter is 'http'")
        if self.adapter == "python" and self.python is None:
            raise ValueError("agent.python is required when adapter is 'python'")
        if self.adapter == "builtin" and not self.mcp_servers:
            raise ValueError("agent.mcp_servers needs at least one server for the builtin adapter")
        return self


class TargetConfig(_M):
    kind: TargetKind = TargetKind.MCP_SERVER
    mcp: MCPTargetConfig | None = None
    agent: AgentTargetConfig | None = None

    @model_validator(mode="after")
    def _check(self) -> TargetConfig:
        if self.kind == TargetKind.MCP_SERVER and self.mcp is None:
            raise ValueError("target.mcp is required when kind is mcp_server")
        if self.kind == TargetKind.AGENT and self.agent is None:
            raise ValueError("target.agent is required when kind is agent")
        return self


class SafetyConfig(_M):
    allow_side_effects: bool = False
    allow_destructive: bool = False
    allow_security_payloads: bool = True  # only ever sent to tools that are otherwise allowed
    tool_allowlist: list[str] = Field(default_factory=list)
    tool_denylist: list[str] = Field(default_factory=list)


class HarvestConfig(_M):
    """Real identifiers from read-only list/search tools as base input for read-only get tools."""

    enabled: bool = True
    max_calls: int = Field(default=8, ge=0, le=50)
    show_values: bool = False  # reports show <harvested:...> instead of the real id unless this is on


class RunsConfig(_M):
    seed: int = 42
    repeats: int = 1  # default repeats per case; flakiness technique uses its own
    flakiness_repeats: int = 5
    concurrency: int = 4
    concurrency_stress: bool = True  # turn off for servers backed by rate-limited public APIs
    timeout_seconds: float = 20
    max_cases_per_tool: int = 60
    max_agent_cases_per_tool: int = 6


class JudgeConfig(_M):
    model: str = "claude-haiku-5-5"
    escalation_model: str = "claude-sonnet-5-5"
    escalation_band: tuple[float, float] = (0.4, 0.6)
    threshold: float = 0.5
    cache: bool = True
    cache_dir: str = ".vetto/cache"
    enabled: bool = True


class GenerationConfig(_M):
    use_llm: bool = True  # if an API key is available
    model: str = "claude-haiku-5-5"
    personas: list[str] = Field(
        default_factory=lambda: ["plain", "confused", "impatient", "non-native", "arabic", "adversarial"]
    )


class BudgetConfig(_M):
    max_usd: float = 2.0
    dry_run: bool = False


ReportFormat = Literal["terminal", "html", "json", "junit", "sarif", "badge", "markdown"]


def _default_formats() -> list[ReportFormat]:
    return ["terminal", "json", "html"]


class ReportConfig(_M):
    formats: list[ReportFormat] = Field(default_factory=_default_formats)
    output_dir: str = "vetto-report"
    fail_on: Literal["critical", "high", "medium", "low", "never"] = "high"
    # which findings may fail the job: only proven ones by default (see docs/oracles.md#evidence)
    fail_evidence: Literal["proven", "likely", "advice"] = "proven"
    # vetto.lock.json from `vetto lock`: findings listed there are reported but do not fail the run
    baseline: str | None = None


class Waiver(_M):
    """Accept one finding, by the fingerprint the reports show (vf-...). The reason is required."""

    id: str = Field(pattern=r"^vf-[0-9a-f]{12}$")
    reason: str = Field(min_length=3)
    expires: date | None = None


class CassetteConfig(_M):
    mode: Literal["off", "record", "replay", "replay_tools"] = "off"
    path: str = ".vetto/cassette.json"


class ConsistencyCheck(_M):
    """A known-good artifact (often produced by another tool or server) must pass this server's validator.

    With a sweep, one field of the artifact is varied over a list of values while everything else stays
    the same: a flip from valid to invalid is a candidate finding.
    """

    name: str
    validator: str  # tool on the target server that validates the artifact
    artifact: str  # path to a known-good JSON artifact
    arg: str  # the validator argument that receives the artifact path
    args: dict[str, Any] = Field(default_factory=dict)  # extra validator arguments
    valid_when: str | None = "isValid"  # dotted path in the JSON result; None = "not an error" means valid
    produced_by: str = ""  # free text for the report, e.g. "@sap-ux/fiori-mcp-server generate_fiori_app_odata"
    sweep_field: str | None = None  # dotted path inside the artifact, e.g. "_version"
    sweep_values: list[Any] = Field(default_factory=list)
    sweep_values_file: str | None = None  # JSON file: a list, or an object whose values are used
    workdir: str | None = None  # where variants are written; default: <report dir>/consistency


ALL_TECHNIQUES = [
    "boundary",
    "equivalence",
    "pairwise",
    "decision_table",
    "negative",
    "security",
    "hostile_files",
    "protocol",
    "state_transition",
    "fault_injection",
    "metamorphic",
    "flakiness",
    "consistency",
]


class Config(_M):
    _source: str | None = PrivateAttr(default=None)  # the vetto.yaml this came from, if any
    target: TargetConfig
    techniques: list[str] = Field(default_factory=lambda: list(ALL_TECHNIQUES))
    safety: SafetyConfig = Field(default_factory=SafetyConfig)
    runs: RunsConfig = Field(default_factory=RunsConfig)
    judge: JudgeConfig = Field(default_factory=JudgeConfig)
    generation: GenerationConfig = Field(default_factory=GenerationConfig)
    budget: BudgetConfig = Field(default_factory=BudgetConfig)
    report: ReportConfig = Field(default_factory=ReportConfig)
    cassette: CassetteConfig = Field(default_factory=CassetteConfig)
    harvest: HarvestConfig = Field(default_factory=HarvestConfig)
    waivers: list[Waiver] = Field(default_factory=list)
    # Known-good arguments per tool, e.g. {"read_file": {"path": "README.md"}}. Used as the valid base input.
    examples: dict[str, dict[str, Any]] = Field(default_factory=dict)
    # Producer-to-validator checks and validator sweeps (technique "consistency").
    consistency: list[ConsistencyCheck] = Field(default_factory=list)


def config_json_schema() -> dict[str, Any]:
    """JSON Schema of ``vetto.yaml``, for editor autocomplete and validation."""
    schema = Config.model_json_schema()
    schema["properties"]["techniques"]["items"]["enum"] = list(ALL_TECHNIQUES)
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", **schema,
            "title": "vetto.yaml", "description": "vetto configuration. Docs: docs/config.md"}


# ------------------------------------------------------------------ env and secrets

_ENV_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def interpolate_env(value: Any) -> Any:
    """Replace ``${VAR}`` and ``${VAR:-default}`` in every string of a loaded YAML tree."""
    if isinstance(value, str):

        def repl(m: re.Match[str]) -> str:
            return os.environ.get(m.group(1), m.group(2) if m.group(2) is not None else "")

        return _ENV_RE.sub(repl, value)
    if isinstance(value, list):
        return [interpolate_env(v) for v in value]
    if isinstance(value, dict):
        return {k: interpolate_env(v) for k, v in value.items()}
    return value


_SECRET_PATTERNS = [
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{16,}"),
]
_SECRET_KEY_HINT = re.compile(r"(?i)(key|token|secret|password|passwd|auth)")


class Redactor:
    """Removes secrets from anything that ends up in a report."""

    def __init__(self, extra_secrets: list[str] | None = None) -> None:
        self.literals = sorted({s for s in (extra_secrets or []) if s and len(s) >= 6}, key=len, reverse=True)
        self.masks: dict[str, str] = {}  # value -> what to show instead (harvested ids)

    def add_literal(self, value: str, mask: str) -> None:
        """Show ``mask`` instead of ``value`` in reports. Values under 6 characters are left alone: a short
        id like "7" would replace unrelated text."""
        if len(value) >= 6:
            self.masks[value] = mask

    @classmethod
    def from_config(cls, cfg: Config) -> Redactor:
        secrets: list[str] = []
        mcps: list[MCPTargetConfig] = []
        if cfg.target.mcp:
            mcps.append(cfg.target.mcp)
        if cfg.target.agent:
            mcps.extend(cfg.target.agent.mcp_servers)
            if cfg.target.agent.http:
                secrets += [v for k, v in cfg.target.agent.http.headers.items() if _SECRET_KEY_HINT.search(k)]
        for m in mcps:
            secrets += [v for k, v in m.env.items() if _SECRET_KEY_HINT.search(k)]
            secrets += [v for k, v in m.headers.items() if _SECRET_KEY_HINT.search(k)]
        for k, v in os.environ.items():
            if _SECRET_KEY_HINT.search(k) and len(v) >= 12:
                secrets.append(v)
        return cls(secrets)

    def text(self, s: str) -> str:
        for lit in self.literals:
            s = s.replace(lit, "***")
        for value in sorted(self.masks, key=len, reverse=True):
            s = s.replace(value, self.masks[value])
        for pat in _SECRET_PATTERNS:
            s = pat.sub("***", s)
        return s

    def tree(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, list):
            return [self.tree(v) for v in value]
        if isinstance(value, dict):
            return {k: ("***" if _SECRET_KEY_HINT.search(str(k)) and isinstance(v, str) and v else self.tree(v))
                    for k, v in value.items()}
        return value


# ----------------------------------------------------------------------- loading


class ConfigError(Exception):
    pass


def _yaml_problem(e: yaml.YAMLError) -> str:
    """Turn a PyYAML error into one line with a 1-based line and column."""
    mark = getattr(e, "problem_mark", None)
    problem = getattr(e, "problem", None) or str(e)
    if mark is None:
        return problem
    return f"line {mark.line + 1}, column {mark.column + 1}: {problem}"


def _field_path(loc: tuple[Any, ...]) -> str:
    path = ""
    for part in loc:
        path += f"[{part}]" if isinstance(part, int) else (f".{part}" if path else str(part))
    return path or "(top level)"


def format_validation_error(e: ValidationError) -> str:
    """One line per problem: ``field.path: message``.

    Input values are left out on purpose: after ``${VAR}`` interpolation they can hold secrets.
    """
    lines = []
    for item in e.errors(include_url=False, include_input=False):
        msg = "unknown field (check the spelling)" if item["type"] == "extra_forbidden" else item["msg"]
        lines.append(f"  {_field_path(tuple(item['loc']))}: {msg}")
    count = len(lines)
    return f"{count} problem{'s' if count != 1 else ''}:\n" + "\n".join(lines)


def load_config(path: str | Path) -> Config:
    p = Path(path)
    if not p.exists():
        raise ConfigError(f"Config file not found: {p}")
    if not p.is_file():
        raise ConfigError(f"Config path is not a file: {p}")
    try:
        raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    except UnicodeDecodeError as e:
        raise ConfigError(f"Cannot read {p}: the file is not UTF-8 text") from e
    except yaml.YAMLError as e:
        raise ConfigError(f"Invalid YAML in {p}: {_yaml_problem(e)}") from e
    if raw is None:
        raise ConfigError(f"{p} is empty. It needs at least a 'target' section. Run 'vetto init' to write one.")
    if not isinstance(raw, dict):
        raise ConfigError(f"{p} must be a mapping of settings (key: value), got a YAML {type(raw).__name__}")
    try:
        cfg = Config.model_validate(interpolate_env(raw))
    except ValidationError as e:
        raise ConfigError(f"Invalid config {p}, {format_validation_error(e)}") from e
    cfg._source = str(p)
    return cfg


def config_for_command(command: str, **overrides: Any) -> Config:
    """Zero-config: build a config for ``vetto scan "<command or URL>"``."""
    if command.startswith(("http://", "https://")):
        mcp = MCPTargetConfig(transport="http", url=command)
    else:
        mcp = MCPTargetConfig(transport="stdio", command=command)
    cfg = Config(target=TargetConfig(kind=TargetKind.MCP_SERVER, mcp=mcp))
    for key, value in overrides.items():
        section, _, field_name = key.partition(".")
        setattr(getattr(cfg, section), field_name, value)
    return cfg
