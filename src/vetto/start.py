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
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from vetto.config import (
    _SECRET_KEY_HINT,
    ConfigError,
    MCPTargetConfig,
    Redactor,
    config_for_command,
    secrets_in,
)

DEMO = "vetto:demo"
PACKAGES = {"pypi": ("PyPI", "uvx"), "npm": ("npm", "npx -y")}
IN_FOLDER = (".mcp.json", ".cursor/mcp.json", ".vscode/mcp.json", "claude_desktop_config.json")
SOURCES = ("claude-desktop", "cursor", "windsurf", "vscode")
_FILL = re.compile(r"\$\{(?:(env|input):)?([\w.-]+)(?::-([^}]*))?\}")
_PLACEHOLDER = re.compile(r"(?i)<.*>|\[.*\]|x{3,}|\.{3}|(your|my|insert|enter|replace|paste|put)[ _-].*|.*[ _-]here|change[ _-]?me")


def printable(text: str) -> str:
    """Text from a file or a server, made safe to show: control and invisible characters become visible."""
    return "".join(c if c.isprintable() else f"\\x{ord(c):02x}" for c in text)


@dataclass
class Server:
    name: str  # what --server takes
    mcp: MCPTargetConfig | None = None
    asks: bool = True
    problem: str = ""  # why it cannot be used
    missing: dict[str, str] = field(default_factory=dict)  # values the config leaves open -> what it says about them
    fill: Callable[[dict[str, str]], Server] | None = None  # the same server with those values

    def shown(self) -> str:
        """Exactly what would run, on one line, with secrets hidden. Only a word that cannot be shell code is hidden in
        the command, and only for what the command itself says: an env value must not be able to blank a part of it."""
        if self.mcp is None:
            return printable(self.problem)
        found = secrets_in(self.mcp)
        words = secrets_in(self.mcp.model_copy(update={"env": {}, "headers": {}}))
        command = Redactor([w for w in words if not re.search(r"[\s;|&$`<>()]", w)]).known(self.mcp.label())
        env = "".join(f" {k}={'***' if v in found else shlex.quote(v)}" for k, v in self.mcp.env.items())
        parts = [command, f"   (with{env})" if env else "", f"   (in {self.mcp.cwd})" if self.mcp.cwd else "",
                 f"   (sends {', '.join(self.mcp.headers)})" if self.mcp.headers else ""]
        return printable("".join(parts))


def command(argv: list[str], name: str = "", *, asks: bool = True, ref: str | None = None) -> Server:
    mcp = MCPTargetConfig(command=shlex.join(argv))
    mcp._ref = ref
    return Server(name or argv[0], mcp, asks)


def typed(target: str) -> Server:
    return Server(target, config_for_command(target).target.mcp, asks=False)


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
            raise ConfigError(f"No target, and nothing in this folder that vetto knows ({', '.join(IN_FOLDER)}, package.json with "
                              '"bin", pyproject.toml with [project.scripts], server.py). Try: vetto scan "<command, package, '
                              'URL or folder>", or vetto demo to see one.')
        same = {(s.name, s.shown()): s for s in here}  # one server is often written down for several clients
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
            raise ConfigError(f'vetto found no server in {target}: no package.json with "bin", no pyproject.toml with '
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
    server = Server(f"{kind}:{name}", MCPTargetConfig(command=f"{PACKAGES[kind][1]} {name}"))
    assert server.mcp
    server.mcp._ref = shlex.quote(server.name)
    return server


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
    paths = dict(zip(SOURCES, (apps / "Claude/claude_desktop_config.json", home / ".cursor/mcp.json",
                               home / ".codeium/windsurf/mcp_config.json", apps / "Code/User/mcp.json"), strict=True))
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

    def fill(value: Any) -> str:
        def one(m: re.Match[str]) -> str:
            kind, var, default = m.groups()
            if var in places:
                return places[var]
            found = given.get(var) if var in given or kind == "input" else os.environ.get(var) or default
            if found is None:
                missing[var] = inputs.get(var, "") if kind == "input" else ""
                return m.group(0)
            filled[found] = var
            return found
        return _FILL.sub(one, value if isinstance(value, str) else json.dumps(value))

    env = {}
    for k, v in (raw.get("env") or {}).items():
        env[k] = given[k] if k in given else fill(v)
        if k not in given and (_PLACEHOLDER.fullmatch(str(v)) or (v == "" and _SECRET_KEY_HINT.search(k))):
            missing[k] = "the config has no real value for it"
    url, program = raw.get("url") or raw.get("serverUrl"), raw.get("command")
    if raw.get("type") == "sse":
        return Server(name, problem="it uses the old SSE transport, which vetto cannot test")
    if not isinstance(url or program, str):
        return Server(name, problem='it has no "command" and no "url"')
    if url:
        mcp = MCPTargetConfig(transport="http", url=fill(url), headers={str(k): fill(v) for k, v in (raw.get("headers") or {}).items()})
    else:
        no_project = folder == Path(".") or path in map(home_config, SOURCES)
        cwd = fill(raw["cwd"]) if raw.get("cwd") else None if no_project else str(folder)
        mcp = MCPTargetConfig(command=shlex.join([fill(program), *map(fill, raw.get("args") or [])]), cwd=cwd,
                              env={k: v for k, v in env.items() if v or k not in given})
    mcp._ref = shlex.join([_short(path) if path.is_absolute() else str(path), "--server", name])
    mcp._secrets = filled
    return Server(name, mcp, missing=missing, fill=lambda more: _entry(path, name, raw, inputs, {**given, **more}))
