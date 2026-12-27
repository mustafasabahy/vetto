"""Known problems in the packages that a server brings along: what ``pip-audit`` and ``npm audit`` say about them.

vetto works out the list, and those two look it up. Nothing is installed and nothing of the server runs: uv and npm only read
what each package says it needs. An answer that did not come is never the same as "nothing is known": it raises ``CannotTell``.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from vetto.config import MCPTargetConfig

PIP_AUDIT = "pip-audit>=2.9,<3"
SECONDS = 180
PYTHON_LISTS, NPM_LISTS = ("uv.lock", "requirements.txt", "pyproject.toml"), ("package-lock.json", "npm-shrinkwrap.json", "package.json")
NO_CODE = ["--ignore-scripts", "--allow-git=none", "--git=false"]  # npm asks git about a package that lives there, and `false` always says no
# A list may come from somebody else and can write ${NAME} into an address, so these programs get none of the shell's other variables
KEEP = ("PATH", "HOME", "LANG", "TMPDIR", "TEMP", "TMP", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "SYSTEMROOT", "PATHEXT", "HTTPS_PROXY", "HTTP_PROXY",
        "NO_PROXY", "https_proxy", "http_proxy", "no_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS")


class CannotTell(Exception):
    pass


@dataclass
class Known:
    package: str
    version: str
    ident: str
    title: str
    fixed: str = ""  # the first version without it, as far as the database says
    severity: str = ""


@dataclass
class Answer:
    checked: int = 0
    known: list[Known] = field(default_factory=list)
    unchecked: list[str] = field(default_factory=list)


@dataclass
class Source:
    """Where a list of packages comes from. ``kind`` is pypi or npm."""

    kind: str
    name: str  # as a person knows it
    ask: Callable[[], Answer]


def _run(argv: list[str], cwd: Path) -> tuple[str, str]:
    """What it printed, and what it complained about. These programs also end with 1 when they found something."""
    if not (program := shutil.which(argv[0])):
        raise CannotTell(f"this needs {argv[0]}, and it is not installed here (see vetto doctor)")
    try:
        done = subprocess.run([program, *argv[1:]], cwd=cwd, env={k: v for k, v in os.environ.items() if k in KEEP}, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=SECONDS)
    except subprocess.TimeoutExpired:
        raise CannotTell(f"{argv[0]} gave no answer in {SECONDS} seconds") from None
    return done.stdout, done.stderr


def _why(program: str, said: str) -> CannotTell:
    lines = [x for x in said.splitlines() if x.strip() and not re.match(r"WARNING|npm warn|npm error (code|A complete log)", x)]
    return CannotTell(f"{program} could not do it: " + " ".join(" ".join(lines[:4]).split())[:400])


def _json(program: str, out: str, said: str, needs: str) -> dict[str, Any]:
    try:
        data = json.loads(out)
    except ValueError:
        data = None
    if not isinstance(data, dict) or needs not in data:  # without a network npm prints JSON too, and no list of problems is in it
        raise _why(program, said or out)
    return data


def python(argv: list[str], cwd: Path, given: str = "") -> Answer:
    """``argv`` is the uv command that prints one name==version a line. ``given`` is the text of its in.txt."""
    with tempfile.TemporaryDirectory(prefix="vetto-") as tmp:
        if given:
            cwd = Path(tmp)
            (cwd / "in.txt").write_text(given, encoding="utf-8")
        out, said = _run(argv, cwd)
        rounds, answer = [dict[str, str]()], Answer()  # a lock can hold one package twice, for two systems, and pip-audit takes one at a time
        for line in dict.fromkeys(x.partition(" ;")[0].strip() for x in out.splitlines()):
            name, equals, version = line.partition("==")
            if equals:
                free = next((r for r in rounds if name not in r), None)
                if free is None:
                    rounds.append(free := {})
                free[name] = version
            elif line and not line.startswith(("#", "-")):
                answer.unchecked.append(line)
        if not rounds[0] and not answer.unchecked and said.strip():
            raise _why("uv", said)
        for one in filter(None, rounds):
            (Path(tmp) / "pinned.txt").write_text("".join(f"{n}=={v}\n" for n, v in one.items()), encoding="utf-8")
            got = _json("pip-audit", *_run(["uvx", "--quiet", "--from", PIP_AUDIT, "pip-audit", "--no-deps", "--disable-pip", "-r", "pinned.txt", "-f", "json",
                                            "--progress-spinner", "off"], Path(tmp)), "dependencies")
            for p in got["dependencies"]:
                if "vulns" not in p:
                    answer.unchecked.append(f"{p['name']} {one.get(p['name'], '')}".strip())
                    continue
                answer.checked += 1
                seen: set[str] = set()  # the same one comes from more than one database
                for v in p["vulns"]:
                    names = {v["id"], *v.get("aliases", [])}
                    if not names & seen:
                        cve = next((n for n in sorted(names) if n.startswith("CVE-")), v["id"])
                        answer.known.append(Known(p["name"], p["version"], cve, v.get("description") or "", next(iter(v.get("fix_versions") or []), "")))
                    seen |= names
    return answer


def npm(files: list[Path], package: str = "") -> Answer:
    """In a folder of its own, with a copy of these files. ``package``: what to install there, on paper only."""
    with tempfile.TemporaryDirectory(prefix="vetto-") as tmp:
        cwd, lock = Path(tmp), Path(tmp) / "package-lock.json"
        for f in files:
            shutil.copyfile(f, cwd / f.name)
        if package:
            (cwd / "package.json").write_text('{"name": "vetto-looks", "version": "1.0.0", "private": true}', encoding="utf-8")
        said = ""
        if not lock.exists() and not (cwd / "npm-shrinkwrap.json").exists():
            _, said = _run(["npm", "install", "--package-lock-only", *NO_CODE, "--no-fund", "--no-audit", "--omit=dev", *(["--", package] if package else [])], cwd)
        lock = lock if lock.exists() else cwd / "npm-shrinkwrap.json"
        if not lock.exists():
            raise _why("npm", said)
        got = _json("npm audit", *_run(["npm", "audit", "--json", "--package-lock-only", "--omit=dev", *NO_CODE, "--fetch-retries=1"], cwd), "vulnerabilities")
        places = json.loads(lock.read_text(encoding="utf-8")).get("packages", {})
    answer = Answer(int(got.get("metadata", {}).get("dependencies", {}).get("prod", 1)) - 1)  # the folder itself is counted too
    for name, p in got["vulnerabilities"].items():
        version = ", ".join(dict.fromkeys(str(places[n]["version"]) for n in p.get("nodes", []) if "version" in places.get(n, {})))
        for v in p["via"]:
            if isinstance(v, dict):  # a plain name: the problem is in that package, which has a line of its own
                below = re.search(r"<\s*([\w.+-]+)$", v.get("range", ""))
                answer.known.append(Known(name, version, v.get("url", "").rpartition("/")[2], v.get("title", ""), below[1] if below else "", v.get("severity", "")))
    return answer


def _compile(what: str) -> list[str]:
    return ["uv", "pip", "compile", what, "--quiet", "--no-header", "--no-annotate", "--only-binary", ":all:"]  # a source package would have to run to say what it needs


def in_folder(folder: Path) -> list[Source]:
    """What the files in this folder say it needs."""
    out = []
    folder = folder.resolve()
    if name := next((n for n in PYTHON_LISTS if (folder / n).is_file()), None):
        argv = ["uv", "export", "--frozen", "--no-dev", "--no-emit-workspace", "--no-hashes", "--no-annotate", "--no-header", "--quiet"] if name == "uv.lock" else _compile(name)
        out.append(Source("pypi", str(folder / name), lambda: python(argv, folder)))
    if mine := next((n for n in NPM_LISTS if (folder / n).is_file()), None):
        files = [p for n in (mine, "package.json", ".npmrc") if (p := folder / n).is_file()]
        out.append(Source("npm", str(folder / mine), lambda: npm(files)))
    return out


def _options(args: list[str], takes: dict[str, str], plain: set[str]) -> tuple[dict[str, list[str]], str]:
    """(values of the options that name packages or do not matter, the first other word)."""
    got: dict[str, list[str]] = {}
    rest = iter(args)
    for a in rest:
        name, equals, value = a.partition("=")
        if a in plain:
            continue
        if name in takes:
            got.setdefault(takes[name], []).append(value if equals else next(rest, ""))
        elif a.startswith("-"):
            raise CannotTell(f"vetto does not know what {name} changes about the packages of this server")
        else:
            return got, a
    return got, ""


def of_server(mcp: MCPTargetConfig) -> list[Source]:
    """From the command that starts it."""
    if not mcp.command:
        raise CannotTell("the packages of a server at an address cannot be seen from here")
    program, *args = shlex.split(mcp.command)
    program = Path(program).name.removesuffix(".cmd").removesuffix(".exe")
    if [program, *args[:2]] == ["uv", "tool", "run"]:
        program, args = "uvx", args[2:]
    if program == "uvx":
        got, tool = _options(args, {"--from": "from", "--with": "with", "--python": "", "-p": ""}, {"-q", "--quiet", "--refresh", "--isolated", "--no-progress"})
        main = got.get("from", [re.sub(r"@(?=[^@/]+$)", "==", tool).removesuffix("==latest")])
        wants = [*main, *(x for w in got.get("with", []) for x in w.split(","))]
        if not all(re.fullmatch(r"[\w.-]+(\[[\w,. -]+\])?\s*([=<>!~][\w.*+!=<>~, -]*)?", w) for w in wants):
            raise CannotTell(f"{' '.join(wants)} is not a package on PyPI")
        return [Source("pypi", " ".join(wants), lambda: python(_compile("in.txt"), Path("."), "\n".join(wants) + "\n"))]
    if program in ("npx", "bunx"):
        got, tool = _options(args, {"-p": "package", "--package": "package"}, {"-y", "--yes", "-q", "--quiet", "--"})
        wants = got.get("package", [tool])
        if len(wants) != 1 or not re.fullmatch(r"(@[\w.-]+/)?\w[\w.-]*(@[\w.^~<>=*+-]+)?", wants[0]):
            raise CannotTell(f"{' '.join(wants)} is not one package on npm")
        return [Source("npm", wants[0], lambda: npm([], wants[0]))]
    if program in ("docker", "podman"):
        raise CannotTell("the packages of this server are inside an image. Scanners for images can look there")
    for a in [*args, shlex.split(mcp.command)[0]]:  # python server.py, node dist/index.js, uv run --directory ..., .venv/bin/my-server
        path = (Path(mcp.cwd or ".") / Path(a).expanduser()).absolute()
        if path.exists() and (path.suffix or path.is_dir() or ".venv" in path.parts):
            for folder in [path, *path.parents][:5]:
                if folder.is_dir() and folder != Path.home() and (found := in_folder(folder)):
                    return found
    raise CannotTell("vetto found no list of packages for this command. Name its folder: vetto packages ./my-server")
