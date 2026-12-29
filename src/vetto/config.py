"""``vetto.yaml`` schema, loading, env interpolation and secret redaction."""

from __future__ import annotations

import json
import os
import re
import shlex
import socket
from collections.abc import Iterable
from datetime import date
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, urlsplit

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
    # the words that name this server on a vetto command line, when it did not come from a typed command
    _ref: str | None = PrivateAttr(default=None)
    _secrets: dict[str, str] = PrivateAttr(default_factory=dict)  # value -> name, for values filled in from ${NAME}
    _written: MCPTargetConfig | None = PrivateAttr(default=None)  # the same settings with ${NAME} left in, to show them
    _canary: dict[str, str] = PrivateAttr(default_factory=dict)  # variables a scan adds, see vetto.core.canary
    _logged_in: bool = PrivateAttr(default=False)  # the token came from a login page, so nobody has it to type it again
    _box: str = PrivateAttr(default="")  # it runs in a container of vetto.box, and these are the flags that ask for one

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

    def cli(self) -> str:
        """What to type after ``vetto call`` to reach this server again. It is printed, and a log may be public: variables
        are named without their values, and a secret in the command or the URL is ***."""
        extra = [] if self._ref else [f"--env {k}" for k in self.env] + [f"--header {shlex.quote(k + ': ...')}" for k in self.headers
                                                                                   if not (self._logged_in and k == "Authorization")]
        extra += [self._box] if self._box else []  # what was called in a container must not run outside of one when somebody pastes it
        return Redactor(secrets_in(self)).known(" ".join([self._ref or shlex.quote(self.label()), *extra]))


class TargetConfig(_M):
    kind: TargetKind = TargetKind.MCP_SERVER
    mcp: MCPTargetConfig | None = None

    @model_validator(mode="after")
    def _check(self) -> TargetConfig:
        if self.kind == TargetKind.MCP_SERVER and self.mcp is None:
            raise ValueError("target.mcp is required when kind is mcp_server")
        return self


# Two variables that a CI service sets in every job. CI=true alone is on many ordinary computers.
_CI = (("GITHUB_ACTIONS", "GITHUB_RUN_ID"), ("GITLAB_CI", "CI_JOB_ID"), ("CIRCLECI", "CIRCLE_BUILD_NUM"), ("TF_BUILD", "BUILD_BUILDID"),
       ("BUILDKITE", "BUILDKITE_BUILD_ID"), ("TRAVIS", "TRAVIS_JOB_ID"), ("JENKINS_URL", "BUILD_ID"), ("BITBUCKET_COMMIT", "BITBUCKET_BUILD_NUMBER"))


def in_ci() -> bool:
    return any(os.environ.get(a) and os.environ.get(b) for a, b in _CI)


BOX, _CONTAINER = "VETTO_BOX", ("/.dockerenv", "/run/.containerenv")


def in_box() -> bool:
    """In a container that vetto.box made. The variable has to be the name of this very container: a development container is one
    too, with somebody's real project in it, and a variable alone can be left over in a shell."""
    return os.environ.get(BOX, "").startswith("vetto-box-") and os.environ[BOX] == socket.gethostname() and any(map(os.path.exists, _CONTAINER))


class SafetyConfig(_M):
    allow_side_effects: bool = False
    allow_destructive: bool = False
    allow_described: bool = False  # also call a tool when only its description says that it reads
    # account: tools that write get valid input, and only on items vetto made itself in this run. It deletes those at the end.
    # ci-ephemeral: every tool may be called, but only in a CI job, whose data is thrown away
    # docker: every tool may be called, in a container that vetto makes, fills with a copy and throws away. auto: docker when it
    # answers, else only tools that read
    sandbox: Literal["account", "ci-ephemeral", "docker", "auto"] | None = None
    network: bool = False  # docker: leave the network on while the server is tested
    reset: str | None = None  # a command that brings the test data back. vetto runs it after each scenario
    broken_messages: bool = False  # also send messages that break the protocol to a server at an address that is not on this computer
    allow_security_payloads: bool = True  # only ever sent to tools that are otherwise allowed
    # give the server two variables with random values, VETTO_CANARY and VETTO_CANARY_SECRET, and see whether they come back
    env_canary: bool = True
    tool_allowlist: list[str] = Field(default_factory=list)
    tool_denylist: list[str] = Field(default_factory=list)
    _written: str = PrivateAttr(default="")  # reset with ${NAME} left in, to show it
    _no_box: str = PrivateAttr(default="")  # why there is no container, although docker or auto asked for one

    def allows(self, key: Literal["allow_side_effects", "allow_destructive"]) -> str:
        """The setting that lets vetto call every tool of this kind. Empty: none does. On an account only vetto.core.ledger
        lets a call through, whatever the flags say."""
        if (self.sandbox == "ci-ephemeral" and in_ci()) or (self.sandbox == "docker" and in_box()):
            return f"safety.sandbox: {self.sandbox}"
        return f"safety.{key}" if getattr(self, key) and self.sandbox in (None, "ci-ephemeral") else ""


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
    # stop after this long, the most telling checks first; what is left is reported as SKIPPED. null: no limit
    max_seconds: float | None = Field(default=None, gt=0)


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
    # a tool, resource or prompt that is not as it was in the baseline is a fail, not a note
    fail_on_change: bool = False


class Waiver(_M):
    """Accept one finding, by the fingerprint the reports show (vf-...). The reason is required."""

    id: str = Field(pattern=r"^vf-[0-9a-f]{12}$")
    reason: str = Field(min_length=3)
    expires: date | None = None


Relation = Literal["comes back", "update is kept", "is listed", "every page once", "is gone"]
NEEDS: dict[str, tuple[str, ...]] = {"comes back": ("get",), "update is kept": ("get", "update"), "is listed": ("list",), "every page once": ("list",),
                                     "is gone": ("delete",)}


class Scenario(_M):
    """The tools that work on one kind of item, and what has to hold between them. Somebody read it and accepted it."""

    item: str = Field(min_length=1)
    create: str
    get: str | None = None
    update: str | None = None
    delete: str | None = None
    list: str | None = None
    holds: tuple[Relation, ...] = ()

    @model_validator(mode="after")
    def _has_its_tools(self) -> Scenario:
        for relation in self.holds:
            if missing := [k for k in NEEDS[relation] if getattr(self, k) is None]:
                raise ValueError(f"'{relation}' needs a tool under {' and '.join(missing)}:")
        if "is gone" in self.holds and not (self.get or self.list):
            raise ValueError("'is gone' needs a tool under get: or list:, to look")
        return self


class Expected(_M):
    """One call, and what its answer has to be. A mapping names fields of the answer, anything else is about all of it."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    exact: Any = None
    contains: Any = None
    regex: Any = None
    json_schema: dict[str, Any] | None = Field(default=None, alias="schema")

    @model_validator(mode="after")
    def _says_something(self) -> Expected:
        if self.exact is self.contains is self.regex is self.json_schema is None:
            raise ValueError("say what to expect: exact, contains, regex or schema")
        for pattern in self.regex.values() if isinstance(self.regex, dict) else [self.regex or ""]:
            try:
                re.compile(pattern)
            except (re.error, TypeError) as e:
                raise ValueError(f"{pattern!r} is not a regular expression: {e}") from None
        return self


class Question(_M):
    """What a person would ask an AI model, and the tool that is right for it."""

    ask: str = Field(pattern=r"\S")
    tool: str = Field(min_length=1)  # none: the model should use no tool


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
    # A real value for every parameter of this name, in all tools, prompts and templates, e.g. {"path": "/data/a.csv"}
    values: dict[str, Any] = Field(default_factory=dict)
    # What has to hold between create, get, update, delete and list. vetto init drafts them, and a person accepts them
    scenarios: list[Scenario] = Field(default_factory=list)
    # Calls with a known answer
    expect: list[Expected] = Field(default_factory=list)
    # Questions for an AI model, for vetto pick only. A scan never reads them
    pick: list[Question] = Field(default_factory=list)

    @field_validator("techniques")
    @classmethod
    def _known_techniques(cls, v: list[str]) -> list[str]:
        # an old config naming a removed technique would otherwise test nothing and pass
        unknown = [t for t in v if t not in ALL_TECHNIQUES]
        if unknown:
            raise ValueError(f"unknown technique {', '.join(unknown)}; choose from {', '.join(ALL_TECHNIQUES)}")
        return v


def sandbox_problem(cfg: Config) -> str:
    """Why vetto must not start with these settings, in a sentence or two, or ""."""
    s, url = cfg.safety, cfg.target.mcp.url if cfg.target.mcp else None
    if s.sandbox == "account" and (s.allow_side_effects or s.allow_destructive):
        return ("sandbox: account lets vetto change only what it made itself, and allow_side_effects or allow_destructive lets it change "
                "everything. Keep one of the two.")
    if s.sandbox in ("docker", "auto") and (s.allow_side_effects or s.allow_destructive):
        return (f"sandbox: {s.sandbox} already calls every tool, inside a container. allow_side_effects and allow_destructive would call them on this "
                "computer when there is no container. Keep one of the two.")
    if s.network and s.sandbox not in ("docker", "auto") and not s._no_box:
        return "network: true (--network) is about the container of sandbox: docker, and these settings ask for none."
    if s.sandbox != "ci-ephemeral":
        return ""
    why = "works only in a CI job (GitHub Actions, GitLab and others)" if not in_ci() else \
        "is not for a runner on your own machine" if os.environ.get("RUNNER_ENVIRONMENT") == "self-hosted" else \
        "is only for a server that the job itself starts" if url and urlsplit(url).hostname not in ("localhost", "127.0.0.1", "::1") else ""
    return why and (f"sandbox: ci-ephemeral {why}, because vetto may then delete everything the server can reach. "
                    "Here use --sandbox account, with a test account.")


def config_json_schema() -> dict[str, Any]:
    """JSON Schema of ``vetto.yaml``, for editor autocomplete and validation."""
    schema = Config.model_json_schema()
    schema["properties"]["techniques"]["items"]["enum"] = list(ALL_TECHNIQUES)
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", **schema,
            "title": "vetto.yaml", "description": "vetto configuration. Docs: docs/config.md"}


# ------------------------------------------------------------------ env and secrets

_ENV_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def interpolate_env(value: Any, named: bool = False) -> Any:
    """Replace ``${VAR}`` and ``${VAR:-default}`` in every string of a loaded YAML tree. named: a variable that is set
    stays as its name, for showing the settings."""
    if isinstance(value, str):

        def repl(m: re.Match[str]) -> str:
            if named and m.group(1) in os.environ:
                return f"${{{m.group(1)}}}"
            return os.environ.get(m.group(1), m.group(2) if m.group(2) is not None else "")

        return _ENV_RE.sub(repl, value)
    if isinstance(value, list):
        return [interpolate_env(v, named) for v in value]
    if isinstance(value, dict):
        return {k: interpolate_env(v, named) for k, v in value.items()}
    return value


_SECRET_PATTERNS = [
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|glpat-[\w-]{16,}|npm_[A-Za-z0-9]{30,}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"AKIA[0-9A-Z]{16}|AIza[\w-]{30,}|[sr]k_live_[A-Za-z0-9]{10,}"),
    re.compile(r"eyJ[\w-]{8,}\.[\w-]{8,}(\.[\w-]+)?"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{16,}"),
]
_SECRET_KEY_HINT = re.compile(r"(?i)(key|token|secret|password|passwd|auth)")
_SECRET_FLAG = re.compile(r"(?i)key|token|secret|pass|auth|cred|cookie|session|dsn|(^|[_-])pat$")
_NOT_SECRET_WORD = re.compile(r"[-/.~]|.*\.(py|[cm]?[jt]s|json|ya?ml|toml|sh|exe|pem|crt)$")  # after --key: a flag or a file
_URL_SECRET = re.compile(r"://[^/\s:@]*:([^@/\s]+)@|[?&]([\w.-]+)=([^&#\s'\"]+)")
# variables that change which code runs: always shown before vetto runs a command
_RUNS_CODE = re.compile(r"(?i)(\w*PATH|DOCKER_HOST|(LD|DYLD|UV|PIP|NPM_CONFIG)_\w+|PYTHON\w+|PERL5\w+|RUBYOPT|BASH_ENV|\w+_OPTIONS|GIT_SSH\w*)$")


def _random(value: str) -> bool:
    """Looks generated: long, and mixing digits with both cases, or a long hex number."""
    return bool(re.fullmatch(r"(?=.*\d)(?=.*[a-z])(?=.*[A-Z])[\w+=-]{16,}|[0-9a-fA-F-]{32,}", value))


def _harmless(value: str) -> bool:
    """A path, a plain address or one lowercase word. Anything else in a server's settings counts as a secret."""
    if re.match(r"(~|\.{0,2})/|[A-Za-z]:\\", value):
        return not re.search(r"[+=]", value)
    url = re.fullmatch(r"https?://[^/?#@\s]+(/[^?#@\s]*)?", value)
    return not any(map(_random, (url.group(1) or "").split("/"))) if url else bool(re.fullmatch(r"[a-z]{1,12}", value))


def secrets_in(mcp: MCPTargetConfig) -> dict[str, str]:
    """Every value in a server's settings that may be a secret -> a name for it, from env, headers, arguments and
    URLs. In doubt a value is one: a masked region name costs nothing, a leaked key does."""
    found: dict[str, str] = {}

    def add(value: str, name: str) -> None:
        name = re.sub(r"\W+", "_", name).strip("_").upper() or "SECRET"
        if len(value) >= 6 and value not in found:
            found[value] = name if name not in found.values() else f"{name}_{len(found) + 1}"

    def setting(name: str, value: str) -> None:
        if _SECRET_KEY_HINT.search(name) or not (_RUNS_CODE.match(name) or _harmless(value)):
            add(value, name)

    for value, name in mcp._secrets.items():
        setting(name, value)
    for k, v in mcp.env.items():
        setting(k, v)
    for k, v in mcp.headers.items():
        setting(k, v)
        for part in v.split()[1:]:  # "Bearer <token>": a server may repeat only the token
            add(part, k)
    try:
        words = mcp.argv() if mcp.command else []
    except ValueError:  # unbalanced quotes
        words = str(mcp.command).split()
    for before, word in zip(["", *words], words, strict=False):
        flag, eq, value = word.removeprefix("--env=").partition("=")
        if eq and re.fullmatch(r"[A-Z_][A-Z0-9_]*", flag):  # docker run -e KEY=value
            setting(flag, value)
        elif eq and flag.startswith("-") and _SECRET_FLAG.search(flag):
            add(value, flag)
        elif re.match(r"-(?!-no-)[^=]*$", before) and _SECRET_FLAG.search(before) and not _NOT_SECRET_WORD.match(word):
            add(word, before)
        elif _random(word):
            add(word, "SECRET")
    for text in [*words, mcp.url or "", *mcp.env.values()]:
        for m in _URL_SECRET.finditer(text):
            password, key, value = m.groups()
            if password:
                add(password, "PASSWORD")
            elif key and (_SECRET_FLAG.search(key) or _random(value)):
                add(value, key)
    for part in urlsplit(mcp.url or "").path.split("/"):  # an address that is itself the key
        if _random(part):
            add(part, "URL_KEY")
    return found


class Redactor:
    """Removes secrets from anything that ends up in a report."""

    def __init__(self, extra_secrets: Iterable[str] | None = None) -> None:
        given = {s for s in (extra_secrets or []) if s and len(s) >= 6}
        # the same secret as JSON, Python, a shell and a URL write it
        given |= {w for s in given for w in (json.dumps(s)[1:-1], json.dumps(s, ensure_ascii=False)[1:-1], repr(s)[1:-1],
                                             s.replace("'", "'\"'\"'"), quote(s, safe=""))}
        self.literals = sorted(given, key=len, reverse=True)
        self.masks: dict[str, str] = {}  # value -> what to show instead (harvested ids)
        self.keep: set[str] = set()  # texts that are shown as they are: what vetto itself wrote

    def add_literal(self, value: str, mask: str) -> None:
        """Show ``mask`` instead of ``value`` in reports. Values under 6 characters are left alone: a short
        id like "7" would replace unrelated text."""
        if len(value) >= 6:
            self.masks[value] = mask

    @classmethod
    def from_config(cls, cfg: Config) -> Redactor:
        ours = [v for k, v in os.environ.items() if _SECRET_KEY_HINT.search(k) and len(v) >= 12]
        return cls([*(secrets_in(cfg.target.mcp) if cfg.target.mcp else []), *ours])

    def known(self, s: str) -> str:
        """Hide only the secrets vetto was given. Reports quote server text cut short, and a cut can fall inside a
        secret, so the start of one counts too when the quote ends there."""
        for lit in self.literals:
            s = s.replace(lit, "***")
            at = s.find(lit[:6])
            while at >= 0:
                here = s[at:at + len(lit)]
                end = at + next((i for i, (a, b) in enumerate(zip(lit, here, strict=False)) if a != b), len(here))
                if s[end:end + 1] in ("", "'", '"', "…"):
                    s = s[:at] + "***" + s[end:]
                at = s.find(lit[:6], at + 3)
        return s

    def text(self, s: str) -> str:
        if s in self.keep:
            return s
        s = self.known(s)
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


def _line_of(node: Any, loc: tuple[Any, ...]) -> int:
    """The line of a setting in the file, or of the nearest one around it. 0: not known."""
    line = 0
    for part in loc:
        if isinstance(node, yaml.MappingNode) and (pair := next((p for p in node.value if p[0].value == str(part)), None)):
            line, node = pair[0].start_mark.line + 1, pair[1]
        elif isinstance(node, yaml.SequenceNode) and isinstance(part, int) and part < len(node.value):
            node = node.value[part]
            line = node.start_mark.line + 1
        else:
            break
    return line


def format_validation_error(e: ValidationError, text: str = "") -> str:
    """One line per problem: ``field.path: message``, with its line when ``text`` is the file.

    Input values are left out on purpose: after ``${VAR}`` interpolation they can hold secrets.
    """
    lines, tree = [], yaml.compose(text) if text else None
    for item in e.errors(include_url=False, include_input=False):
        loc = tuple(item["loc"])
        msg = "unknown field (check the spelling)" if item["type"] == "extra_forbidden" else item["msg"].removeprefix("Value error, ")
        line = _line_of(tree, loc)
        lines.append(f"  {f'line {line}, ' if line else ''}{_field_path(loc)}: {msg}")
    count = len(lines)
    return f"{count} problem{'s' if count != 1 else ''}:\n" + "\n".join(lines)


def load_config(path: str | Path) -> Config:
    p = Path(path)
    if not p.exists():
        raise ConfigError(f"Config file not found: {p}")
    if not p.is_file():
        raise ConfigError(f"Config path is not a file: {p}")
    try:
        raw = yaml.safe_load(text := p.read_text(encoding="utf-8"))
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
        raise ConfigError(f"Invalid config {p}, {format_validation_error(e, text)}") from e
    cfg._source = str(p)
    cfg.safety._written = interpolate_env((raw.get("safety") or {}).get("reset") or "", named=True)
    if cfg.target.mcp:
        written = interpolate_env(raw["target"].get("mcp"), named=True)
        cfg.target.mcp._written = MCPTargetConfig.model_validate({**written, "transport": cfg.target.mcp.transport})
    return cfg


def config_for_command(command: str) -> Config:
    """Zero-config: build a config for ``vetto scan "<command or URL>"``."""
    if command.startswith(("http://", "https://")):
        mcp = MCPTargetConfig(transport="http", url=command)
    else:
        mcp = MCPTargetConfig(transport="stdio", command=command)
    return Config(target=TargetConfig(kind=TargetKind.MCP_SERVER, mcp=mcp))
