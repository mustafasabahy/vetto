"""``--sandbox docker``: vetto and the server run together in one throwaway container.

The part on this computer makes the container, copies the project in, installs what the server needs, takes the network away,
starts vetto again inside, and reads its result from a pipe. No folder of this computer is mounted and none of its variables
goes in, so a tool that deletes everything deletes a copy. It is for your own server: it does not hold a hostile one, and such
a server shares the container with vetto, so it could also change the report.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import importlib.metadata
import io
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
from collections.abc import Callable, Container, Iterator
from pathlib import Path
from typing import IO, Any

from vetto import __version__, config
from vetto.config import Config, ConfigError, MCPTargetConfig
from vetto.core import inside
from vetto.core.models import RunResult
from vetto.targets.mcp_conn import resolve_interpreter
from vetto.targets.startup import StartFailure, TargetUnreachable

UV = "0.14.0"
IMAGES = {"node": "node:24.24.0-trixie", "python": f"ghcr.io/astral-sh/uv:{UV}-python3.12-trixie"}  # each about 440 MB to download
SERVER, VETTO = 65534, 65533  # two users, neither of them root: a server that deletes all it can does not delete vetto
HOURS = 2  # a container that nobody could remove ends by itself after this long, and Docker then removes it
LIMITS = ("--user", f"{SERVER}:{SERVER}", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--memory", "2g", "--memory-swap", "2g",
          "--pids-limit", "512", "--init", "--rm", "--network", "bridge")
MAX_BYTES, MAX_FILES = 500_000_000, 50_000

_NODE, _RUNNERS = {"node", "npx", "npm", "pnpm", "yarn", "bun", "bunx", "deno", "tsx", "ts-node"}, {"npx", "bunx", "uvx"}
_CODE = re.compile(r".*\.(py|[cm]?[jt]sx?|sh)")
_MARKS = ("pyproject.toml", "requirements.txt", "package.json", "setup.py")
_SYSTEM = re.compile(r"/(etc|usr|bin|sbin|lib\w*|dev|proc|sys|box|opt|System|Library|Applications)(/.*)?")  # the container has its own
_THERE = {"/", "/tmp", "/var", "/var/tmp", "/home", "/srv", "/mnt", "/media"}  # noqa: S108
_NOT_NEEDED = re.compile(r"\.git|node_modules|__pycache__|\.?venv|\.(tox|nox|mypy_cache|pytest_cache|ruff_cache|DS_Store)")
_SECRET_FILE = re.compile(r"(?i)(\.env(rc|\..+)?|\.(npmrc|pypirc|netrc|git-credentials|aws|ssh|gnupg|kube|docker|azure)|id_(rsa|dsa|ecdsa|ed25519)(\..*)?|"
                          r".*\.(pem|key|p12|pfx|jks|keystore|kdbx|tfstate|tfvars)|[\w.-]*(secrets?|credentials?|service[_-]account)[\w-]*\."
                          r"(json|ya?ml|toml|ini|txt)|token\.(json|pickle)|\.?mcp\.json|claude_desktop_config\.json|vetto\.ya?ml)"
                          r"(?<!\.example)(?<!\.sample)(?<!\.template)")
_TAKES = re.compile(r"-[pcwC]|--(package|call|workspace|from|with(-editable|-requirements)?|python|index(-url)?|extra-index-url|default-index|"
                    r"directory|project|env-file|constraints|overrides|prerelease|resolution|exclude-newer)")  # flags with a value of their own
_OFFLINE = "printf 'offline=true\\n' >> ~/.npmrc; mkdir -p ~/.config/uv; printf 'offline = true\\n' > ~/.config/uv/uv.toml"
# for the server's own Python: its version, and those of its packages that the server's files import
_IMPORTS = r"""import importlib.metadata as m, json, pathlib, re, sys
names = {sys.argv[1]} | {n for f in sys.argv[2:] for n in re.findall(r"^\s*(?:from|import)\s+(\w+)", pathlib.Path(f).read_text("utf-8", "ignore"), re.M)}
found = {d for n, ds in m.packages_distributions().items() if n in names for d in ds}
print(json.dumps(["%d.%d" % sys.version_info[:2], sorted(f"{d}=={m.version(d)}" for d in found if not m.distribution(d).read_text("direct_url.json"))]))"""
Say = Callable[[str], None]


def _docker(*args: str, limit: float = 120, stdin: IO[bytes] | None = None) -> tuple[int, str]:
    """(exit code, what it printed). A docker that hangs is an answer too. Ctrl+C reaches vetto only, which then cleans up."""
    try:
        done = subprocess.run(["docker", *args], stdin=stdin or subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              timeout=limit, start_new_session=True, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)
    return done.returncode, done.stdout.decode(errors="replace").strip()


@functools.cache
def problem(limit: float = 20) -> str:
    """Why Docker makes no container here, in a sentence, or ""."""
    if not shutil.which("docker"):
        return "Docker is not installed here."
    code, said = _docker("version", "--format", "{{.Server.Os}}", limit=limit)
    if code == 0:
        return "" if "linux" in said else "Docker makes Windows containers here, and vetto needs Linux ones."
    if "permission denied" in said.lower():
        return "Docker is installed, but this user may not use it (permission denied)."
    return "Docker is installed, but it is not running. Start Docker Desktop, or: sudo systemctl start docker."


def cannot(mcp: MCPTargetConfig) -> str:
    """Why this server cannot go into a container of vetto, or ""."""
    if mcp.transport != "stdio":
        return "The server runs at an address, and vetto can put only a server that it starts itself into a container."
    if _name(mcp.argv()[0]) in ("docker", "podman", "nerdctl"):
        return ("The server is started with a docker command of its own, and vetto does not put one container into another. What that one may "
                "reach is what the command gives it: its folders (-v), its variables (-e) and the network are the real ones.")
    return "vetto makes containers on macOS and Linux only." if os.name == "nt" else ""


def offered(mcp: MCPTargetConfig | None) -> bool:
    """Worth naming in a report. It starts nothing, so it cannot know whether Docker is running."""
    return bool(mcp and shutil.which("docker") and not cannot(mcp))


def choose(cfg: Config, given: Container[str]) -> list[str]:
    """Settle docker or auto for this computer and this server, and say what follows. ``given``: the variables of --env."""
    s, mcp = cfg.safety, cfg.target.mcp
    assert mcp
    if why := (never := cannot(mcp)) or problem():
        if s.sandbox == "docker" and not never:
            raise ConfigError(f"{why} So there is no container to test in, and nothing was started. With --sandbox auto vetto goes on without "
                              "one, and then calls only tools that read.")
        s._no_box, s.sandbox = why, None
        return [f"{why} So vetto calls only tools that read, and tools that write are not tested."]
    s.sandbox, s.reset, mcp._box = "docker", None, "--sandbox docker" + " --network" * s.network
    key, harmless = config._SECRET_FLAG.search, config._harmless
    kept = {k: v for k, v in mcp.env.items() if k in given or (harmless(v) and not key(k))}
    left, mcp.env = [k for k in mcp.env if k not in kept], kept
    # what else must not go in, wherever it stands in the settings: keys of this shell, and keys that a file has in its command
    keys = {v: n for n, v in os.environ.items() if key(n) or config._random(v) or config._URL_SECRET.search(v)} | mcp._secrets
    mcp._secrets = {v: n for v, n in {**(config.secrets_in(mcp) if mcp._written else {}), **keys}.items() if len(v) >= 6 and not harmless(v) and v not in kept.values()}
    said = [f"Goes in, because you gave it with --env: {', '.join(own)}."] if (own := [k for k in kept if k in given]) else []
    said += [f"Stays out: {', '.join(left)}. If the server needs it, give a test value: --env {left[0]}=<value>."] if left else []
    return said + (["The network stays on, as you asked. What the server reaches there is real, also for tools that write and delete."] if s.network else [])


def _without(value: Any, keys: dict[str, str], found: set[str]) -> Any:
    """The same settings with "not-set" in the place of every key. ``found``: the names of those that were there."""
    if isinstance(value, str):
        for key in sorted((k for k in keys if k in value), key=len, reverse=True):
            value = value.replace(key, "not-set")
            found.add(keys[key])
        return value
    return {k: _without(v, keys, found) for k, v in value.items()} if isinstance(value, dict) else \
        [_without(v, keys, found) for v in value] if isinstance(value, list) else value


def _name(program: str) -> str:
    return re.sub(r"[\d.]+$", "", os.path.basename(program))


# -------------------------------------------------------------------- what goes in


def _wide(path: Path) -> bool:
    return path == Path.home() or path in Path.home().parents


def _named(cfg: Config, mcp: MCPTargetConfig) -> tuple[str, Path | None, list[Path]]:
    """(which image, the folder of the server's own code, all that is copied): what the command, the variables and the examples name on
    this computer."""
    cwd, (program, *words) = Path(os.path.abspath(mcp.cwd or ".")), mcp.argv()

    def there(word: str) -> list[Path]:
        path = os.path.abspath(cwd / word)
        return [Path(path)] if word and len(word) < 1000 and word.isprintable() and os.path.exists(path) and not _SYSTEM.fullmatch(path) else []

    values = [w.partition("=")[2] if w.startswith("-") else w for w in words]
    code = [p for before, w in zip(["", *words], values, strict=False) for p in there(w) if _CODE.fullmatch(p.name) or before in ("--from", "--directory", "--project")]
    if os.sep in program and _name(program) not in {*_NODE, "python", "uv", "uvx"}:
        code = there(program) or code
    project, name = None, _name(program)
    if code or name not in _RUNNERS:  # the nearest folder that lists its packages, else the one the file is in
        own = next(iter(code), cwd)
        own = own if own.is_dir() else own.parent
        project = next((p for p in (own, *own.parents) if not _wide(p) and any((p / m).is_file() for m in _MARKS)), own)
    texts = [json.loads(t) for t in re.findall(r'"(?:[^"\\]|\\.)*"', json.dumps([cfg.values, cfg.examples]))]
    paths = [*([project] if project else []), *(p for w in (*values, *mcp.env.values(), *texts) for p in there(w))]
    image = "node" if name in _NODE or (name not in ("python", "uv", "uvx") and project and (project / "package.json").is_file()) else "python"
    return image, project, [p for p in dict.fromkeys(paths) if not {*p.parents} & {*paths}]


def _files(top: Path) -> tuple[list[Path], list[Path]] | None:
    """(what is copied, what stays out). None: this is a home folder, or too much."""
    take, out, size = list[Path](), list[Path](), 0
    if _wide(top):
        return None
    if not top.is_dir():
        return ([], [top]) if _SECRET_FILE.fullmatch(top.name) else ([top], [])
    for where, folders, files in os.walk(top):
        for name in sorted([*folders, *files]):
            p = Path(where, name)
            if _NOT_NEEDED.fullmatch(name) or _SECRET_FILE.fullmatch(name) or (p / "pyvenv.cfg").exists() or not (p.is_symlink() or os.access(p, os.R_OK)):
                out.append(p)
                if name in folders:
                    folders.remove(name)
                continue
            take.append(p)
            size += p.lstat().st_size
            if size > MAX_BYTES or len(take) > MAX_FILES:
                return None
    return take, out


def _put(tar: tarfile.TarFile, name: str, source: Path | bytes | None = None, user: int = 0) -> None:
    """A file, a link or a folder (None: a new one). Everybody may read it, and only ``user`` may change it."""
    def own(info: tarfile.TarInfo) -> tarfile.TarInfo:
        info.uid, info.gid, info.uname, info.gname = user, user, "", ""
        info.mode = 0o755 if info.isdir() else (info.mode | 0o444) & 0o755
        return info

    if isinstance(source, Path):
        return tar.add(source, name, recursive=False, filter=own)
    new = tarfile.TarInfo(name.lstrip("/"))
    new.type, new.size = tarfile.DIRTYPE if source is None else tarfile.REGTYPE, len(source or b"")
    tar.addfile(own(new), io.BytesIO(source or b""))


def _pack(file: IO[bytes], cfg: Config, mcp: MCPTargetConfig, paths: list[Path], job: dict[str, Any]) -> tuple[list[str], list[Path]]:
    """Write all that goes in as a tar archive, and return (what to tell the user, the folders that lost their .git). Every file keeps
    its place, so a command, a setting and a report mean the same inside and outside."""
    said, repos, cwd, left = list[str](), list[Path](), Path(os.path.abspath(mcp.cwd or ".")), set[str]()
    mine = {Path.cwd(), cwd, *(p if p.is_dir() else p.parent for p in paths)}  # where the server may write, as on this computer
    with tarfile.open(fileobj=file, mode="w") as tar:
        for p in dict.fromkeys(p for here in mine for p in reversed([here, *here.parents]) if str(p) not in _THERE):
            _put(tar, str(p), None, SERVER if mine & {p, *p.parents} else 0)
        for top in paths:
            if (found := _files(top)) is None:
                said.append(f"An empty folder goes in for {top}: vetto copies no home folder, and nothing above {MAX_BYTES // 1_000_000} MB or {MAX_FILES} files.")
                continue
            for p in found[0]:
                _put(tar, str(p), p, SERVER)
            names = [str(p.relative_to(top)) if p != top else p.name for p in found[1]]
            said.append(f"A copy goes in: {top}" + (f", without {', '.join(names[:8])}{f' and {len(names) - 8} more' if len(names) > 8 else ''}" if names else ""))
            repos += [p.parent for p in found[1] if p.name == ".git"]
        for path, user in (("/box", 0), ("/box/home", SERVER), ("/box/vetto", VETTO), ("/box/src", 0)):
            _put(tar, path, None, user)
        for p in (code := Path(__file__).parent).rglob("*"):
            if "__pycache__" not in p.parts:
                _put(tar, f"/box/src/vetto/{p.relative_to(code)}", p)
        settings, (program, *words) = cfg.model_dump(mode="json"), mcp.argv()
        if os.sep in program and _name(program) in {*_NODE, "python", "uv", "uvx"}:  # the container has its own
            settings["target"]["mcp"]["command"] = shlex.join([_name(program), *words])
        settings["report"]["output_dir"] = "vetto-report"  # the hostile files are written there
        if cfg.report.baseline:
            _put(tar, "/box/baseline.json", Path(cfg.report.baseline))
            settings["report"]["baseline"] = "/box/baseline.json"
        job = _without({**job, "config": settings, "ref": mcp.cli(), "tops": ["/box/home", *map(str, dict.fromkeys([cwd, *paths]))]}, mcp._secrets, left)
        _put(tar, "/box/job.json", json.dumps(job).encode())
        _put(tar, "/box/server.yaml", json.dumps({"target": job["config"]["target"]}).encode())  # for vetto call and vetto replay
    return said + ([f"Stays out: {', '.join(sorted(left))}. In its place stands the text not-set."] if left else []), repos


# ------------------------------------------------------- what is installed while there is a network


def _warm(argv: list[str]) -> list[str]:
    """The same command with nothing to run behind it. It fetches the packages and does not start the server."""
    program, words, flags = _name(argv[0]), argv[1:], list[str]()
    if program == "uv" and words[:2] == ["tool", "run"]:
        program, words = "uvx", words[2:]
    start = words[:words.index("run") + 1] if program == "uv" and "run" in words else []
    if program not in ("npx", "uvx") and not start:
        return []
    words = words[len(start):]
    while words and words[0].startswith("-"):
        flags.append(flag := words.pop(0))
        flags += [words.pop(0)] if words and _TAKES.fullmatch(flag) else []
    flags = [f for f in flags if f != "--"]
    named = any(f.startswith(("-p", "--package") if program == "npx" else "--from") for f in flags)
    if program == "npx":
        return ["npx", "-y", *flags, *([] if named else ["-p", *words[:1]]), "-c", "true"]
    return [*(["uv", *start, *flags] if start else ["uvx", *flags, *([] if named else ["--from", *words[:1]])]), "python", "-c", ""]


def _install(mcp: MCPTargetConfig, image: str, project: Path | None) -> list[str]:
    """Shell lines that fetch what the server needs. What its folder says counts; if that says nothing, what its files import, in the
    version that this computer has."""
    argv, lines, cwd, about = shlex.split(resolve_interpreter(mcp.command or "")[0]), list[str](), os.path.abspath(mcp.cwd or "."), dict[str, Any]()
    if project:
        lines.append(f"cd {shlex.quote(str(project))}")
        with contextlib.suppress(OSError, ValueError):  # uv says what is wrong with it
            about = tomllib.loads((project / "pyproject.toml").read_text("utf-8"))
        if image == "node" and (project / "package.json").is_file():
            lines.append("npm ci --no-audit --no-fund --loglevel=error || npm install --no-audit --no-fund --loglevel=error")
        elif about.get("project") or about.get("build-system") or (project / "setup.py").is_file():
            sync = "uv sync -q --no-dev || " if about.get("project") else ""  # without that table (Poetry 1) it installs nothing, and says that all is well
            lines.append(sync + "{ uv venv -q --allow-existing; uv pip install -q .; }")
        elif (project / "requirements.txt").is_file():
            lines += ["uv venv -q", "uv pip install -q -r requirements.txt"]
        elif _name(argv[0]) == "python" and (python := shutil.which(argv[0])):
            module = argv[argv.index("-m") + 1].partition(".")[0] if "-m" in argv[:-1] else ""
            files = [str(p) for p in (_files(project) or ([], []))[0] if p.suffix == ".py"][:500]
            with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):  # then nothing is installed, and the server says what it lacks
                said = subprocess.run([python, "-c", _IMPORTS, module, *files], capture_output=True, text=True, timeout=60, check=True, cwd="/").stdout
                version, packages = json.loads(said)
                lines += [f"uv venv -q --python {version}", *(["uv pip install -q " + shlex.join(packages)] if packages else [])]
    scripts = [w for w in argv[1:] if w.endswith(".py") and _name(argv[0]) == "uv" and os.path.isfile(f := os.path.join(cwd, w))
               and "# /// script" in Path(f).read_text("utf-8", "ignore")]
    return [*lines, f"cd {shlex.quote(cwd)}", *(f"uv sync -q --script {shlex.quote(w)}" for w in scripts), shlex.join(_warm(argv))]


# -------------------------------------------------------------------------- the container


@contextlib.contextmanager
def _signals(handler: Callable[[int, Any], None], *numbers: signal.Signals) -> Iterator[None]:
    before = {n: signal.signal(n, handler) for n in numbers if signal.getsignal(n) != signal.SIG_IGN}  # nohup stays nohup
    try:
        yield
    finally:
        for n, old in before.items():
            signal.signal(n, old)


@contextlib.contextmanager
def _undisturbed() -> Iterator[None]:
    """Ctrl+C waits until this is done: a container that is just being made or removed must not be forgotten."""
    pressed: list[int] = []
    with _signals(lambda n, _: pressed.append(n), signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        yield
    if pressed:
        raise KeyboardInterrupt


@contextlib.contextmanager
def opened(cfg: Config, say: Say, progress: Callable[[str, int, int], None], **job: Any) -> Iterator[Callable[[list[str], Say], tuple[int, str]]]:
    """A container with the server and vetto in it, and a function that runs Python there: (exit code, what it said on stderr).
    The container is gone afterwards, whatever happens."""
    mcp, name = cfg.target.mcp, f"vetto-box-{secrets.token_hex(4)}"
    assert mcp
    kind, project, paths = _named(cfg, mcp)
    image = IMAGES[kind]

    def sure(done: tuple[int, str], failed: str, fix: str = "look at what Docker says below.") -> None:
        if done[0]:
            raise StartFailure(failed, fix, done[1])

    def install(what: str, lines: list[str], fix: str, *more: str) -> None:
        progress(f"installing {what}", 0, 0)
        sure(_docker("exec", *more, name, "sh", "-ec", "\n".join(lines), limit=1200), f"Installing {what} in the container did not work.", fix)

    def run(argv: list[str], heard: Say) -> tuple[int, str]:
        with tempfile.TemporaryFile() as log:
            p = subprocess.Popen(["docker", "exec", "-w", str(Path.cwd()), "--env", "PYTHONPATH=/box/src", name, "/box/vetto/venv/bin/python", "-m", *argv],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log, text=True, errors="replace", start_new_session=True)
            with p:
                try:
                    for line in p.stdout or ():
                        heard(line)
                    code = p.wait()
                finally:
                    p.kill()
            log.seek(0)
            return code, log.read().decode(errors="replace")

    with _signals(lambda n, _: sys.exit(128 + n), signal.SIGTERM, signal.SIGHUP):
        try:
            say(f"The test runs in a throwaway container, {name}, on copies. Nothing of this computer is connected to it"
                + ("." if cfg.safety.network else ", and it has no network."))
            with tempfile.TemporaryFile() as cargo:
                said, repos = _pack(cargo, cfg, mcp, paths, job)
                for line in said:
                    say(line)
                if _docker("image", "inspect", image)[0]:
                    say(f"Docker downloads {image} first, about 440 MB, and keeps it. What vetto and the server need, often 50 to 200 MB, is "
                        "downloaded each time.")
                    progress(f"downloading {image}", 0, 0)
                    sure(_docker("pull", "-q", image, limit=3600), f"Docker could not download {image}.")
                path = ":".join([*([f"{project}/.venv/bin"] if project else []), "/box/vetto/bin", "/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin"])
                env = {config.BOX: name, "HOME": "/box/home", "USER": "nobody", "LOGNAME": "nobody", "LANG": "C.UTF-8", "PATH": path}
                with _undisturbed():
                    sure(_docker("create", "--name", name, "--hostname", name, *LIMITS, *(x for k, v in env.items() for x in ("--env", f"{k}={v}")),
                                 image, "sleep", str(HOURS * 3600)), "Docker could not make the container.")
                cargo.seek(0)
                sure(_docker("cp", "-", f"{name}:/", limit=600, stdin=cargo), "Docker could not copy the server into the container.")
            sure(_docker("start", name), "Docker could not start the container.")
            needs = [m.group() for n in importlib.metadata.requires("vetto") or [] if "extra ==" not in n and (m := re.match(r"[\w.-]+(\[[\w,-]+\])?", n))]
            install("vetto", [f"command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/{UV}/install.sh | UV_INSTALL_DIR=/box/vetto/bin UV_NO_MODIFY_PATH=1 sh",
                              "uv venv -q --python 3.12 /box/vetto/venv", "uv pip install -q --python /box/vetto/venv "
                              + shlex.join(f"{n}=={importlib.metadata.version(n.partition('[')[0])}" for n in needs)],
                    "check that this computer reaches pypi.org, astral.sh and github.com.", "--user", f"{VETTO}:{VETTO}", "--env", "HOME=/box/vetto")
            git = ["git config --global user.name vetto", "git config --global user.email vetto@example.com", "git config --global init.defaultBranch main",
                   *(f"cd {shlex.quote(str(r))}; git init -q; git add -A; git commit -q --allow-empty -m copy" for r in repos)]
            install("the server", [*git, *_install(mcp, kind, project), "" if cfg.safety.network else _OFFLINE],
                    "look at what it says below. It had a copy of your files, and none of your logins and keys.")
            if not cfg.safety.network:
                sure(_docker("network", "disconnect", "bridge", name), "vetto could not take the network away from the container, so it did not start the server.")
            yield run
        finally:
            with _undisturbed():
                for _ in range(20):  # a container that ended by itself is being removed already, and that takes Docker a moment
                    code, out = _docker("rm", "-f", "-v", name)
                    if "already in progress" not in out:
                        break
                    time.sleep(0.5)
                if code and "no such container" not in out.lower():
                    say(f"vetto could not remove the container {name}: {out[-200:]}. It ends by itself within {HOURS} hours, or now: docker rm -f {name}")


def scan(cfg: Config, what: str, lock: bool, progress: Callable[[str, int, int], None], say: Say) -> RunResult:
    """What Runner(cfg).run(), diff() or listed() returns, from a container."""
    got: dict[str, Any] = {}

    def heard(line: str) -> None:
        with contextlib.suppress(ValueError, AttributeError):  # something else that was printed there
            message = json.loads(line)
            if step := message.get("progress"):
                progress(*step)
            elif "say" in message:
                say(message["say"])
            else:
                got.update(message)

    with opened(cfg, say, progress, what=what, lock=lock) as run:
        code, log = run(["vetto.box"], heard)
    if "run" in got:
        return RunResult.model_validate({**got["run"], "vetto_version": __version__})
    if "config" in got:
        raise ConfigError(got["config"])
    if "failed" in got:
        cause, fix, stderr, missing = got["failed"]
        raise StartFailure(cause, f"{fix} In the container it runs as the user nobody" + (", without a network." if not cfg.safety.network else "."), stderr, missing=missing)
    raise TargetUnreachable(f"the container ended before the test did (exit code {code}), so there is no result."
                            + ("\nThe last lines:\n" + "\n".join(f"  {x[:200]}" for x in log.splitlines()[-15:]) if log.strip() else ""))


# ------------------------------------------------------------------- inside the container


def main() -> None:
    from vetto.core.runner import Runner

    def tell(**message: Any) -> None:
        print(json.dumps(message), flush=True)

    job = json.loads(Path("/box/job.json").read_text("utf-8"))
    cfg, inside.tops = Config.model_validate(job["config"]), job["tops"]
    if not config.in_box() or cfg.target.mcp is None or (inside.connected() and not cfg.safety.network):
        return tell(failed=["This is not the closed container that vetto asked for, so it did not start the server.", "please report this as a bug of vetto.", "", []])
    cfg.target.mcp._ref = job["ref"]
    runner, before = Runner(cfg, lambda *step: tell(progress=step)), inside.counters()
    runner.say, runner.locks = (lambda text: tell(say=text)), job["lock"]
    try:
        tell(run=asyncio.run(getattr(runner, job["what"])()).model_dump(mode="json"))
    except ConfigError as e:
        tell(config=str(e))
    except TargetUnreachable as e:
        cause, fix, stderr, missing = (e.cause, e.fix, e.stderr, e.missing) if isinstance(e, StartFailure) else (str(e), "look at the server's own log.", "", [])
        if why := inside.cause(before, stderr):
            cause, fix = f"{cause} Before that, {why[0]}.", why[1]
        tell(failed=[re.sub("this computer", "the container", cause), fix, stderr, missing])


if __name__ == "__main__":
    main()
