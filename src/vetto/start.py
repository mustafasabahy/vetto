"""From the one thing the user already has to a server vetto can start.

A command, a URL, a package name, a folder, a file or an MCP client's config. ``find`` says what the word was taken
as and returns the servers it can mean. It starts nothing and downloads nothing. A server whose command vetto worked
out itself, or read from a file, has ``asks`` set: the command line shows it and asks before anything runs.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import struct
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from vetto.config import _SECRET_KEY_HINT, ConfigError, MCPTargetConfig, config_for_command
from vetto.consent import shown

DEMO = "vetto:demo"
PACKAGES = {"pypi": ("PyPI", "uvx"), "npm": ("npm", "npx -y")}
IN_FOLDER = (".mcp.json", ".cursor/mcp.json", ".vscode/mcp.json", "claude_desktop_config.json")
SOURCES = ("claude-desktop", "cursor", "windsurf", "vscode", "claude-code", "gemini", "kiro", "copilot")
_FILL = re.compile(r"\$\{(?:(env|input):)?([\w.-]+)(?::-([^}]*))?\}")
_PLACEHOLDER = re.compile(r"(?i)<.*>|\[.*\]|x{3,}|\.{3}|(your|my|insert|enter|replace|paste|put)[ _-].*|.*[ _-]here|change[ _-]?me")


# characters Python calls printable and nobody sees, and what GitHub takes for a command in the log of a job
_UNSEEN = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u2800\u3164\uffa0]|(?<=[\ufe00-\ufe0f\U000e0100-\U000e01ef])[\ufe00-\ufe0f\U000e0100-\U000e01ef]")
_WORDS = "[^\x00-\u058f\u2000-\u206f\ufeff\U000e0000-\U000e0fff]"
_JOINER = re.compile(f"(?<={_WORDS})[\u200c\u200d](?={_WORDS})")  # inside Persian or Hindi words, and between emoji
_COMMAND = re.compile(r"(?i):(?=:(?:error|warning|notice|debug|group|endgroup|echo|stop-commands|(?:add|set|save|remove)-[a-z]+)\b[^:]*::)|#(?=#\[)")


def printable(text: str, keep: str = "") -> str:
    """Text from a file or a server, made safe to show: control and invisible characters become visible, in a way that a
    printed command with JSON in it still means the same. ``keep``: characters that stay as they are, such as a line break."""
    def seen(m: re.Match[str]) -> str:
        c = m.group()
        return f"\\x{ord(c):02x}" if c < " " else "".join(f"\\u{unit:04x}" for (unit,) in struct.iter_unpack(">H", c.encode("utf-16-be", "surrogatepass")))
    text = _UNSEEN.sub(seen, _COMMAND.sub(seen, text))
    if text.isprintable():
        return text
    joins = {m.start() for m in _JOINER.finditer(text)}
    return "".join(c if c.isprintable() or c in keep or i in joins else re.sub("(?s).", seen, c) for i, c in enumerate(text))


@dataclass
class Server:
    name: str  # what --server takes
    mcp: MCPTargetConfig | None = None
    asks: bool = True
    problem: str = ""  # why it cannot be used
    missing: dict[str, str] = field(default_factory=dict)  # values the config leaves open -> what it says about them
    fill: Callable[[dict[str, str]], Server] | None = None  # the same server with those values
    source: str = ""  # the file its settings are in

    def shown(self) -> list[str]:
        """What would run, and what is hidden in it, safe to print."""
        return [*map(printable, shown(self.mcp._written or self.mcp, self.source) if self.mcp else [self.problem])]


def command(argv: list[str], name: str = "", *, asks: bool = True, ref: str | None = None) -> Server:
    mcp = MCPTargetConfig(command=shlex.join(argv))
    mcp._ref = ref
    return Server(name or argv[0], mcp, asks)


def typed(target: str) -> Server:
    return Server(target, config_for_command(target).target.mcp, asks=False)


class OnlyDockerfile(ConfigError):
    """A folder whose server has no command of its own."""


def _nothing(folder: Path, why: str) -> ConfigError:
    return OnlyDockerfile(f"{folder} has a Dockerfile and no other sign of a server, and vetto builds no image. Build it yourself, then: "
                          'vetto scan "docker run -i --rm <image>"') if (folder / "Dockerfile").is_file() else ConfigError(why)


def find(target: str | None, source: str | None = None) -> tuple[str, list[Server]]:
    """(what it was taken as, the servers it can mean). The note is empty for a command or a URL typed in full."""
    if source:
        path = home_config(source)
        if not path.is_file():
            raise ConfigError(f"{source} has no MCP config on this computer. vetto looked for {_short(path)}")
        return f"the servers of {source}, from {_short(path)}", client_config(path)
    if target is None:
        here = [*own_servers(Path(".")), *_configs_in(Path("."))]
        if not here:
            raise _nothing(Path("."), f"No target, and nothing in this folder that vetto knows ({', '.join(IN_FOLDER)}, package.json with "
                           '"bin", pyproject.toml with [project.scripts], server.py). Try: vetto scan "<command, package, '
                           'URL or folder>", or vetto demo to see one.')
        same = {(s.name, s.shown()[0]): s for s in here}  # one server is often written down for several clients
        return "the servers this folder describes", list(same.values())
    if target == DEMO:
        return "", [command([sys.executable, "-m", "vetto.demo_server"], DEMO, asks=False, ref=DEMO)]
    kind, _, name = target.partition(":")
    if kind in PACKAGES and name:
        return f"taken as a package on {PACKAGES[kind][0]}", [package(kind, name)]
    if re.fullmatch(r"@[\w.-]+/[\w.-]+(@\S+)?(\s.*)?", target):
        return "taken as a package on npm", [package("npm", target)]
    path = Path(target).expanduser()
    if re.match(r"https?://", target) or (re.search(r"\s", target) and not path.exists()):
        return "", [typed(target)]
    if on_path := (shutil.which(target) if os.sep not in target else None):
        return f"taken as the command {on_path} (for a folder or a file, write ./{target})", [typed(target)]
    if path.is_dir():
        found = own_servers(path) or _configs_in(path)
        if not found:
            raise _nothing(path, f'vetto found no server in {target}: no package.json with "bin", no pyproject.toml with '
                           '[project.scripts], no server.py, no .mcp.json. Give the command that starts it: vetto scan "..."')
        return f"taken as the folder {target}", found
    if path.suffix == ".json" and path.is_file():
        return f"taken as the MCP client config {target}", client_config(path)
    if path.is_file():
        return f"taken as the file {target}", [script(path)]
    if re.search(r"[/\\]|\.(json|ya?ml|py|[cm]?[jt]s|toml)$", target):
        raise ConfigError(f"There is no file or folder {target}")
    if re.fullmatch(r"[\w.-]+==\S+", target):
        return "taken as a package on PyPI", [package("pypi", target)]
    if not re.fullmatch(r"[\w.-]+(\[[\w,-]+\])?(@\S+)?", target):
        return "taken as a command", [typed(target)]
    return ("not a command on your PATH, and not a file or folder here. It may be a package, and the same name can be a "
            "different package on PyPI and on npm"), [package("pypi", target), package("npm", target)]


def package(kind: str, name: str) -> Server:
    """``name`` may carry arguments: "@acme/files /tmp"."""
    mcp = MCPTargetConfig(command=f"{PACKAGES[kind][1]} {name}")
    mcp._ref = shlex.quote(f"{kind}:{name}")
    return Server(f"{kind}:{name}", mcp)


def script(path: Path) -> Server:
    """A file the user named. Only an interpreter is added, so it runs like a typed command."""
    where = str(path) if os.sep in str(path) else f".{os.sep}{path}"
    if path.suffix == ".py" and not os.access(path, os.X_OK):
        return command([_python(path.parent), str(path)], asks=False)
    return command(["node", str(path)] if re.fullmatch(r"\.[cm]?[jt]s", path.suffix) else [where], asks=False)


def _python(folder: Path) -> str:
    own = next((p for p in (folder / ".venv/bin/python", folder / ".venv/Scripts/python.exe") if p.exists()), None)
    return str(own) if own else "python" if shutil.which("python") else "python3"


def own_servers(folder: Path) -> list[Server]:
    """What a project folder says it can run: package.json "bin", pyproject [project.scripts], else server.py."""
    out = []
    pkg = _json(folder / "package.json") if (folder / "package.json").is_file() else {}
    bins = pkg.get("bin") or {}
    for name, file in (bins if isinstance(bins, dict) else {str(pkg.get("name", "server")): bins}).items():
        path = folder / str(file)
        out.append(command(["node", str(path)], name) if path.is_file() else
                   Server(name, problem=f"{path} does not exist yet. Build it first: npm install && npm run build"))
    if (folder / "pyproject.toml").is_file():
        try:
            project = tomllib.loads((folder / "pyproject.toml").read_text(encoding="utf-8"))
        except (ValueError, OSError) as e:
            raise ConfigError(f"Cannot read {folder / 'pyproject.toml'}: {e}") from e
        for name in project.get("project", {}).get("scripts", {}):
            own = folder / ".venv/bin" / name
            out.append(command([str(own)] if own.exists() else ["uv", "run", "--directory", str(folder), name], name))
    if not out and (server := folder / "server.py").is_file():
        out.append(command([_python(folder), str(server)], "server.py"))
    return out


# ------------------------------------------------------------------ configs of MCP clients


def home_config(source: str) -> Path:
    """Where a client keeps its own config. Only read when the user names the client with --from."""
    home, mac = Path.home(), sys.platform == "darwin"
    apps = home / "Library/Application Support" if mac else Path(
        os.environ.get("APPDATA") or home / "AppData/Roaming") if sys.platform == "win32" else Path(
        os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    # the last four paths: Snyk agent-scan, src/agent_scan/well_known_clients.py (Apache-2.0, see THIRD_PARTY.md)
    paths = dict(zip(SOURCES, (apps / "Claude/claude_desktop_config.json", home / ".cursor/mcp.json",
                               home / ".codeium/windsurf/mcp_config.json", apps / "Code/User/mcp.json", home / ".claude.json",
                               home / ".gemini/settings.json", home / ".kiro/settings/mcp.json", home / ".copilot/mcp-config.json"), strict=True))
    if source not in paths:
        raise ConfigError(f"--from takes one of: {', '.join(SOURCES)}")
    return paths[source]


def _short(path: Path) -> str:
    return f"~{os.sep}{path.relative_to(Path.home())}" if path.is_relative_to(Path.home()) else str(path)


def _json(path: Path) -> dict[str, Any]:
    """A JSON object from a file that may have comments and trailing commas, as VS Code allows."""
    try:
        text = path.read_text(encoding="utf-8-sig")
        try:
            data = json.loads(text)
        except ValueError:
            keep = r'("(?:\\.|[^"\\])*")'
            text = re.sub(keep + r"|//[^\n]*|/\*.*?\*/", lambda m: m.group(1) or "", text, flags=re.S)
            data = json.loads(re.sub(keep + r"|,(?=\s*[}\]])", lambda m: m.group(1) or "", text))
    except json.JSONDecodeError as e:
        raise ConfigError(f"{_short(path)} is not valid JSON: line {e.lineno}, column {e.colno}: {e.msg}") from e
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError(f"Cannot read {_short(path)}: {type(e).__name__}") from e
    if not isinstance(data, dict):
        raise ConfigError(f"{_short(path)} is not a JSON object")
    return data


def _configs_in(folder: Path) -> list[Server]:
    """The client configs of a project. Those in the home folder are the user's own: only --from reads them."""
    if folder.resolve() == Path.home().resolve():
        return []
    return [s for f in IN_FOLDER if (folder / f).is_file() for s in client_config(folder / f)]


def client_config(path: Path) -> list[Server]:
    data = _json(path)
    servers = data.get("mcpServers") or data.get("servers")
    if path == home_config("claude-code"):  # it also keeps the servers that somebody added for one project only
        here = ((data.get("projects") or {}).get(str(Path.cwd())) or {}).get("mcpServers")
        servers = {**(servers or {}), **(here or {})}
    if not isinstance(servers, dict) or not servers:
        raise ConfigError(f'{_short(path)} lists no MCP servers (no "mcpServers" or "servers" in it)')
    inputs = {str(i.get("id")): str(i.get("description") or "") for i in data.get("inputs") or [] if isinstance(i, dict)}
    return [_entry(path, name, raw if isinstance(raw, dict) else {}, inputs, {}) for name, raw in servers.items()]


def _entry(path: Path, name: str, raw: dict[str, Any], inputs: dict[str, str], given: dict[str, str]) -> Server:
    if odd := [k for k, kind in (("args", list), ("env", dict), ("headers", dict)) if not isinstance(raw.get(k) or kind(), kind)]:
        return Server(name, problem=f'its "{odd[0]}" is not written the way MCP clients expect')
    folder = path.parent.parent if path.parent.name in (".cursor", ".vscode") else path.parent
    places = {"workspaceFolder": str(folder.resolve()), "userHome": str(Path.home()), "workspaceFolderBasename": folder.resolve().name}
    missing: dict[str, str] = {}
    filled: dict[str, str] = {}  # value -> the name it was filled in for
    url, program = raw.get("httpUrl") or raw.get("url") or raw.get("serverUrl"), raw.get("command")
    if raw.get("type") == "sse" or (path.parent.name == ".gemini" and url and not raw.get("httpUrl") and not raw.get("type")):  # Gemini: "url" is SSE
        return Server(name, problem="it uses the old SSE transport, which vetto cannot test")
    if not isinstance(url or program, str):
        return Server(name, problem='it has no "command" and no "url"')

    def settings(named: bool) -> MCPTargetConfig:
        """named: with ${NAME} left where a value comes from the user, to show them."""
        def one(m: re.Match[str]) -> str:
            kind, var, default = m.groups()
            if var in places:
                return places[var]
            found = given.get(var) if var in given or kind == "input" else os.environ.get(var)
            if named and found:
                return f"${{{var}}}"
            found = default if found in (None, "") and var not in given else found
            if found is None:
                missing[var] = inputs.get(var, "") if kind == "input" else ""
                return m.group(0)
            filled[found] = var
            return found

        def fill(value: Any) -> str:
            return _FILL.sub(one, value if isinstance(value, str) else json.dumps(value))

        if url:
            return MCPTargetConfig(transport="http", url=fill(url), headers={str(k): fill(v) for k, v in (raw.get("headers") or {}).items()})
        env = {}
        for k, v in (raw.get("env") or {}).items():
            if k not in given and (_PLACEHOLDER.fullmatch(str(v)) or (v == "" and _SECRET_KEY_HINT.search(k))):
                missing[k] = "the config has no real value for it"
            if given.get(k) != "":  # --env NAME= leaves it out
                env[k] = given[k] if k in given else fill(v)
        no_project = folder == Path(".") or path in map(home_config, SOURCES)
        cwd = fill(raw["cwd"]) if raw.get("cwd") else None if no_project else str(folder)
        return MCPTargetConfig(command=shlex.join([fill(program), *map(fill, raw.get("args") or [])]), cwd=cwd, env=env)

    mcp = settings(named=False)
    mcp._written = settings(named=True)
    mcp._ref = shlex.join([_short(path) if path.is_absolute() else str(path), "--server", name])
    mcp._secrets = filled
    return Server(name, mcp, missing=missing, source=str(path),
                  fill=lambda more: _entry(path, name, raw, inputs, {**given, **more}))
