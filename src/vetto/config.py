"""``vetto.yaml`` schema, loading, env interpolation and secret redaction."""

from __future__ import annotations

import os
import re
import shlex
from datetime import date
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    ValidationError,
    field_validator,
    model_validator,
)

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


class TargetConfig(_M):
    kind: TargetKind = TargetKind.MCP_SERVER
    mcp: MCPTargetConfig | None = None

    @model_validator(mode="after")
    def _check(self) -> TargetConfig:
        if self.kind == TargetKind.MCP_SERVER and self.mcp is None:
            raise ValueError("target.mcp is required when kind is mcp_server")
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
    repeats: int = 1  # default repeats per case
    concurrency: int = 4
    concurrency_stress: bool = True  # turn off for servers backed by rate-limited public APIs
    timeout_seconds: float = 20
    max_cases_per_tool: int = 60
    # at most this many resources, this many templates and this many prompts are tested in one scan
    max_listed_items: int = Field(default=50, ge=0)
    # tell the server from the start that vetto has roots (an empty list) and elicitation (always declined)
    offer_client_features: bool = False
    # every fail is run again in a fresh server process before it is reported; at most this many per scan
    max_confirmations: int = Field(default=40, ge=0)


ReportFormat = Literal["terminal", "json", "junit", "sarif", "badge", "markdown"]


def _default_formats() -> list[ReportFormat]:
    return ["terminal", "json", "markdown"]


class ReportConfig(_M):
    formats: list[ReportFormat] = Field(default_factory=_default_formats)
    output_dir: str = "vetto-report"
    # lowest severity of a fail that fails the job; notes never do
    fail_on: Literal["critical", "high", "medium", "low", "never"] = "low"
    # input the schema clearly forbids (out of range, wrong type, missing field) that was accepted is a fail
    strict: bool = False
    # vetto.lock.json from `vetto lock`: findings listed there are reported but do not fail the run
    baseline: str | None = None


class Waiver(_M):
    """Accept one finding, by the fingerprint the reports show (vf-...). The reason is required."""

    id: str = Field(pattern=r"^vf-[0-9a-f]{12}$")
    reason: str = Field(min_length=3)
    expires: date | None = None


ALL_TECHNIQUES = [
    "resources",
    "prompts",
    "completion",
    "boundary",
    "equivalence",
    "negative",
    "security",
    "hostile_files",
    "protocol",
    "concurrency",
]


class Config(_M):
    _source: str | None = PrivateAttr(default=None)  # the vetto.yaml this came from, if any
    target: TargetConfig
    techniques: list[str] = Field(default_factory=lambda: list(ALL_TECHNIQUES))
    safety: SafetyConfig = Field(default_factory=SafetyConfig)
    runs: RunsConfig = Field(default_factory=RunsConfig)
    report: ReportConfig = Field(default_factory=ReportConfig)
    harvest: HarvestConfig = Field(default_factory=HarvestConfig)
    waivers: list[Waiver] = Field(default_factory=list)
    # Known-good arguments per tool, e.g. {"read_file": {"path": "README.md"}}. Used as the valid base input.
    examples: dict[str, dict[str, Any]] = Field(default_factory=dict)

    @field_validator("techniques")
    @classmethod
    def _known_techniques(cls, v: list[str]) -> list[str]:
        # an old config naming a removed technique would otherwise test nothing and pass
        unknown = [t for t in v if t not in ALL_TECHNIQUES]
        if unknown:
            raise ValueError(f"unknown technique {', '.join(unknown)}; choose from {', '.join(ALL_TECHNIQUES)}")
        return v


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
        mcps: list[MCPTargetConfig] = [cfg.target.mcp] if cfg.target.mcp else []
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
