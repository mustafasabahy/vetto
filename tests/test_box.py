"""``--sandbox docker`` and ``auto`` on a computer without Docker: what vetto asks Docker for, what goes into the container, and
what happens when something goes wrong. A stand-in for ``docker`` notes how it was called. tests/test_box_docker.py is the rest."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import ROOT, server_cmd
from tests.easy import Computer
from vetto import box
from vetto.config import (
    Config,
    MCPTargetConfig,
    SafetyConfig,
    TargetConfig,
    config_for_command,
    in_box,
)

FAKE = f"""#!{sys.executable}
import json, os, pathlib, shutil, sys, time
here, args = pathlib.Path(__file__).parent, sys.argv[1:]
with open(here / "docker.log", "a") as f:
    f.write(json.dumps(args) + "\\n")
said = lambda name: (here / name).read_text() if (here / name).exists() else ""
if args[0] == "version":
    print(said("down") or "linux"); sys.exit(bool(said("down")))
if args[:2] == ["image", "inspect"]:
    sys.exit(not said("has_image"))
if args[0] == "cp":
    with open(here / "cargo.tar", "wb") as f:
        shutil.copyfileobj(sys.stdin.buffer, f)
if args[0] == "exec" and "/box/vetto/venv/bin/python" in args:
    print(said("answer"), flush=True); print(said("log"), file=sys.stderr, flush=True)
    time.sleep(float(said("seconds") or 0)); sys.exit(int(said("code") or 0))
if said("fails") and said("fails") in " ".join(args):
    print("it broke: no space left on device"); sys.exit(1)
"""


@pytest.fixture
def pc(tmp_path: Path) -> Computer:
    pc = Computer(tmp_path)
    pc.docker = True
    (pc.bin / "docker").write_text(FAKE)
    (pc.bin / "docker").chmod(0o755)
    shutil.copy(ROOT / "fixtures/sandbox/sqlite_notes.py", pc.folder / "server.py")
    pc.env["PATH"] = f"{pc.bin}{os.pathsep}{Path(sys.executable).parent}{os.pathsep}/usr/bin:/bin"
    return pc


def asked(pc: Computer) -> list[list[str]]:
    log = pc.bin / "docker.log"
    return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []


def cargo(pc: Computer) -> dict[str, tarfile.TarInfo]:
    with tarfile.open(pc.bin / "cargo.tar") as tar:
        return {"/" + m.name: m for m in tar.getmembers()}


def inner(pc: Computer, name: str) -> Any:
    with tarfile.open(pc.bin / "cargo.tar") as tar:
        f = tar.extractfile(name.lstrip("/"))
        assert f
        return json.loads(f.read())


def scan(pc: Computer, *args: str, **env: str) -> Any:
    return pc.vetto("scan", *(args or ("python server.py",)), "--sandbox", "docker", **env)


# ------------------------------------------------------------------- the container


def test_what_docker_is_asked_for(pc: Computer) -> None:
    done, calls = scan(pc), asked(pc)
    create = next(a for a in calls if a[0] == "create")
    name = create[create.index("--name") + 1]
    assert re.fullmatch(r"vetto-box-[0-9a-f]{8}", name) and create[create.index("--hostname") + 1] == name and name in done.out
    text = " ".join(create)
    for limit in ("--user 65534:65534", "--cap-drop ALL", "--security-opt no-new-privileges", "--memory 2g", "--memory-swap 2g", "--pids-limit 512", "--init", "--rm"):
        assert limit in text
    assert create[-3:] == [box.IMAGES["python"], "sleep", "7200"]
    words = {w.partition("=")[0] for a in calls for w in a}
    assert not words & {"-v", "--volume", "--mount", "--privileged", "--cap-add", "--volumes-from", "--device", "--pid", "--env-file", "prune", "rmi", "system"} - {"-v"}
    assert [a for a in calls if "-v" in a] == [["rm", "-f", "-v", name]]  # there it means: with its own nameless volumes
    assert all(name in " ".join(a) for a in calls if a[0] not in ("version", "image", "pull"))  # no other container is ever named


def test_the_network_is_gone_before_the_server_starts(pc: Computer) -> None:
    scan(pc)
    what = [a[0] if a[0] != "exec" else "vetto" if "vetto.box" in a else "install" for a in asked(pc)]
    assert what == ["version", "image", "pull", "create", "cp", "start", "install", "install", "network", "vetto", "rm"]


def test_the_network_stays_only_when_asked_for(pc: Computer) -> None:
    done = scan(pc, "python server.py", "--network")
    assert "network" not in [a[0] for a in asked(pc)] and "The network stays on, as you asked" in done.out and "no network" not in done.out
    assert "--network is about the container" in pc.vetto("scan", "python server.py", "--network").out.replace("network: true (--network)", "--network")


def test_the_download_is_announced_once(pc: Computer) -> None:
    assert "Docker downloads ghcr.io/astral-sh/uv:0.14.0-python3.12-trixie first, about 440 MB" in scan(pc).out
    (pc.bin / "has_image").write_text("yes")
    assert "Docker downloads" not in scan(pc).out and [a[0] for a in asked(pc)].count("pull") == 1


@pytest.mark.parametrize("step", ["create", "cp", "start", "exec", "network disconnect"])
def test_a_step_that_fails_starts_no_server_and_leaves_nothing(pc: Computer, step: str) -> None:
    (pc.bin / "fails").write_text(step)
    done = scan(pc)
    assert done.code == 4 and "it broke: no space left on device" in done.out and "READY" not in done.out
    assert not any("vetto.box" in a for a in asked(pc)) and asked(pc)[-1][:3] == ["rm", "-f", "-v"]
    assert not (pc.folder / "vetto-report").exists()


def test_a_container_that_ends_early(pc: Computer) -> None:
    (pc.bin / "answer").write_text('{"progress": ["x", 1, 2]}\nREADY\n{"say": "80 checks"}\n')
    (pc.bin / "log").write_text("line one\nKilled")
    (pc.bin / "code").write_text("137")
    done = scan(pc)
    assert done.code == 4 and "the container ended before the test did (exit code 137), so there is no result" in done.out
    assert "  Killed" in done.out and "80 checks" in done.out and "READY" not in done.out and not (pc.folder / "vetto-report").exists()


def test_vetto_waits_until_docker_has_removed_the_container(pc: Computer) -> None:
    """A container that ended by itself is being removed already (--rm), and Docker only says so."""
    busy = """if args[:1] == ["rm"] and said("docker.log").count('["rm"') < 3:
    print("Error response from daemon: removal of container x is already in progress"); sys.exit(1)
if said("fails")"""
    (pc.bin / "docker").write_text(FAKE.replace('if said("fails")', busy, 1))
    done = scan(pc)
    assert [a[0] for a in asked(pc)][-3:] == ["rm"] * 3 and "could not remove" not in done.out


def test_a_container_that_cannot_be_removed_is_named(pc: Computer) -> None:
    (pc.bin / "fails").write_text("rm -f")
    done = scan(pc)
    assert re.search(r"could not remove the container (vetto-box-\w+): it broke.* It ends by itself within 2 hours, or now: docker rm -f \1", done.out), done.out


@pytest.mark.parametrize("sign", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
@pytest.mark.parametrize("at", ["create", "vetto.box"])
def test_stopping_vetto_removes_the_container(pc: Computer, sign: signal.Signals, at: str) -> None:
    (pc.bin / "seconds").write_text("30")
    if at == "create":
        (pc.bin / "docker").write_text(FAKE.replace('if args[0] == "cp":', 'if args[0] == "create":\n    time.sleep(1)\nif args[0] == "cp":'))
    p = subprocess.Popen([sys.executable, "-m", "vetto", "scan", "python server.py", "--sandbox", "docker"], cwd=pc.folder, env=pc.env,
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
    t = time.monotonic()
    while not any(at in a for a in asked(pc)) and time.monotonic() - t < 30:
        time.sleep(0.05)
    time.sleep(0.2)
    p.send_signal(sign)
    said, _ = p.communicate(timeout=20)
    assert p.returncode != 0 and asked(pc)[-1][:3] == ["rm", "-f", "-v"] and "Traceback" not in said, said


# ------------------------------------------------------------------- what goes in


def test_a_copy_without_secrets_and_the_folder_stays_as_it_was(pc: Computer) -> None:
    for name in (".env", ".env.local", "config/credentials.json", "keys/id_rsa", "server.pem", ".npmrc", ".mcp.json", "node_modules/x/index.js",
                 ".git/config", "venv/pyvenv.cfg", "venv/bin/python", "__pycache__/server.pyc"):
        pc.write(name, "sk-secret-of-mine")
    for name in (".env.example", "data/notes.json", "src/secrets.py", "credentials.py"):
        pc.write(name, "[]")
    (pc.folder / "link").symlink_to("data/notes.json")
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in pc.folder.rglob("*") if p.is_file()}
    done = scan(pc)
    root = str(pc.folder.resolve())
    names = {n.removeprefix(root + "/") for n in cargo(pc) if n.startswith(root + "/")}
    assert names == {"server.py", ".env.example", "config", "keys", "data", "data/notes.json", "src", "src/secrets.py", "credentials.py", "link"}
    assert b"sk-secret-of-mine" not in (pc.bin / "cargo.tar").read_bytes()
    left = re.search(r"A copy goes in: \S+, without (.*)", done.out)
    assert left and ".env" in left[1] and ".git" in left[1] and re.search(r"and \d more", left[1])
    assert {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in pc.folder.rglob("*") if p.is_file()} == before
    assert any("git init" in a[-1] for a in asked(pc))  # a server for git still finds a repository


def test_who_owns_what(pc: Computer) -> None:
    """The server may write to its copy and its home, and not to vetto."""
    pc.write("deep/er/data.json", "{}")
    scan(pc, "python server.py", "--example", "path=deep/er/data.json")
    root = str(pc.folder.resolve())
    owner = {n: m.uid for n, m in cargo(pc).items()}
    assert {owner[f"{root}{x}"] for x in ("", "/server.py", "/deep", "/deep/er", "/deep/er/data.json")} == {65534} == {owner["/box/home"]}
    assert owner["/box"] == owner["/box/src"] == owner["/box/src/vetto/cli.py"] == owner["/box/job.json"] == owner[str(Path(root).parent)] == 0
    assert owner["/box/vetto"] == 65533 and all(m.mode & 0o022 == 0 for m in cargo(pc).values() if not m.issym())


def test_no_variable_and_no_secret_goes_in(pc: Computer) -> None:
    pc.write("vetto.yaml", """target:
  mcp:
    command: python server.py --token ${MY_TOKEN}
    env: {API_KEY: "${MY_KEY}", REGION: eu, PASSWORD: hunter, DATA: "./data"}
safety: {sandbox: docker, reset: "psql ${MY_URL}"}
""")
    secret = {"MY_TOKEN": "tok-1234567890", "MY_KEY": "key-0987654321", "MY_URL": "postgres://me:pw-5555@db/x", "OTHER": "other-of-mine"}
    done = pc.vetto("scan", "vetto.yaml", **secret)
    job, everything = inner(pc, "/box/job.json"), (pc.bin / "cargo.tar").read_bytes() + (pc.bin / "docker.log").read_bytes()
    assert job["config"]["target"]["mcp"]["env"] == {"REGION": "eu", "DATA": "./data"} and job["config"]["safety"]["reset"] is None
    assert not [v for v in (*secret.values(), "hunter", "pw-5555") if v.encode() in everything]
    assert "Stays out: API_KEY, PASSWORD. If the server needs it, give a test value: --env API_KEY=<value>." in done.out
    assert "Stays out: MY_TOKEN. In its place stands the text not-set." in done.out and "--token not-set" in job["config"]["target"]["mcp"]["command"]


def test_a_key_written_into_a_file_stays_out(pc: Computer) -> None:
    """In the arguments of a client's config, and in an example that takes it from the shell."""
    pc.write(".mcp.json", {"mcpServers": {"x": {"command": "python", "args": ["server.py", "--api-key", "Zx81-in-the-file"]}}})
    assert pc.vetto("scan", ".mcp.json", "--sandbox", "docker", "--yes").code == 4
    assert b"Zx81-in-the-file" not in (pc.bin / "cargo.tar").read_bytes()
    pc.write("vetto.yaml", "target: {mcp: {command: python server.py}}\nexamples: {get_note: {q: '${A_SECRET}', n: 3}}\n")
    pc.vetto("scan", "vetto.yaml", "--sandbox", "docker", A_SECRET="Zx81-in-the-shell")
    assert inner(pc, "/box/job.json")["config"]["examples"] == {"get_note": {"q": "not-set", "n": 3}}
    scan(pc, "python server.py --api-key Zx81-typed-now")  # that is asked for in this run
    assert "Zx81-typed-now" in inner(pc, "/box/job.json")["config"]["target"]["mcp"]["command"]


def test_a_variable_of_this_run_goes_in_and_vetto_says_so(pc: Computer) -> None:
    done = scan(pc, "python server.py", "--env", "API_KEY=test-1", "--env", "FROM_SHELL", FROM_SHELL="mine-2")
    assert inner(pc, "/box/job.json")["config"]["target"]["mcp"]["env"] == {"API_KEY": "test-1", "FROM_SHELL": "mine-2"}
    assert "Goes in, because you gave it with --env: API_KEY, FROM_SHELL." in done.out and "test-1" not in done.out and "mine-2" not in done.out
    assert "test-1" not in (pc.bin / "docker.log").read_text()  # whoever lists the processes of this computer does not see it


def test_a_home_folder_and_a_system_file_stay_out(pc: Computer) -> None:
    pc.write("private.txt", "mine", home=True)
    done = scan(pc, "npx -y @modelcontextprotocol/server-filesystem ~".replace("~", str(pc.home)), "--example", "path=/etc/passwd")
    inside = cargo(pc)
    assert f"An empty folder goes in for {pc.home}" in done.out and str(pc.home) in inside
    assert f"{pc.home}/private.txt" not in inside and "/etc/passwd" not in inside and "/etc" not in inside
    assert next(a for a in asked(pc) if a[0] == "create")[-3] == box.IMAGES["node"]


def test_too_much_stays_out(pc: Computer, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(box, "MAX_BYTES", 10)
    assert box._files(pc.folder) is None


def named(command: str, folder: Path, **more: Any) -> tuple[str, str, list[str]]:
    mcp = MCPTargetConfig(command=command, cwd=str(folder))
    image, project, paths = box._named(Config(target=TargetConfig(mcp=mcp), **more), mcp)
    return image, str(project).replace(str(folder), "."), [str(p).replace(str(folder), ".") for p in paths]


def test_which_image_and_which_folders(tmp_path: Path) -> None:
    for name in ("server.py", "app/pyproject.toml", "app/src/main.py", "web/package.json", "web/dist/index.js", "data/a.csv", "tool"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("")
    for command, wanted in {
        "python server.py": ("python", ".", ["."]),
        "python3.12 -m app": ("python", ".", ["."]),
        "uv run --directory app srv": ("python", "./app", ["./app"]),
        "python app/src/main.py --data data/a.csv": ("python", "./app", ["./app", "./data/a.csv"]),
        "node web/dist/index.js": ("node", "./web", ["./web"]),
        "npx tsx web/dist/index.js": ("node", "./web", ["./web"]),
        "npx -y some-server data": ("node", "None", ["./data"]),
        "npx -y some-server web": ("node", "None", ["./web"]),  # a folder to work on is no project to install
        "uvx --from ./app srv": ("python", "./app", ["./app"]),
        "uvx some-server": ("python", "None", []),
        "/usr/bin/env": ("python", ".", ["."]),
        "./tool --x=data/a.csv": ("python", ".", ["."]),
    }.items():
        assert named(command, tmp_path) == wanted, command
    assert named("uvx some-server", tmp_path, examples={"read": {"paths": ["data/a.csv", "no such\nthing", 7]}})[2] == ["./data/a.csv"]


@pytest.mark.parametrize(("command", "fetches"), [
    ("npx -y @a/b@1.2 /data --flag", "npx -y -y -p @a/b@1.2 -c true"),
    ("npx -y -p @a/b tool --x", "npx -y -y -p @a/b -c true"),
    ("npx --yes --package=@a/b tool", "npx -y --yes --package=@a/b -c true"),
    ("uvx a-server@latest --db x", "uvx --from a-server@latest python -c ''"),
    ("uvx --python 3.13 --with b a-server", "uvx --python 3.13 --with b --from a-server python -c ''"),
    ("uvx --from a[x]==1 tool", "uvx --from 'a[x]==1' python -c ''"),
    ("uvx --from=a tool", "uvx --from=a python -c ''"),
    ("uv tool run a-server", "uvx --from a-server python -c ''"),
    ("uv run --with mcp server.py", "uv run --with mcp python -c ''"),
    ("uv --directory /x run srv", "uv --directory /x run python -c ''"),
    ("python server.py", ""), ("node index.js", ""), ("npm start", ""),
])
def test_what_fetches_the_packages_starts_no_server(command: str, fetches: str) -> None:
    import shlex

    assert shlex.join(box._warm(shlex.split(command))) == fetches


def test_a_script_without_a_project_gets_the_versions_of_this_computer(pc: Computer) -> None:
    scan(pc)
    lines = next(a[-1] for a in asked(pc) if a[0] == "exec" and "git config" in a[-1]).splitlines()
    from importlib.metadata import version

    assert f"uv venv -q --python {sys.version_info[0]}.{sys.version_info[1]}" in lines
    assert f"uv pip install -q mcp=={version('mcp')} pydantic=={version('pydantic')}" in lines and "offline" in lines[-1]


def test_a_project_is_installed_the_way_it_says(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent), prepend=os.pathsep)  # the "python" of the command is one that has mcp

    def lines(command: str, *files: str) -> str:
        shutil.rmtree(tmp_path)
        for name, _, text in (f.partition("|") for f in files):
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / name).write_text(text)
        mcp = MCPTargetConfig(command=command, cwd=str(tmp_path))
        image, project, _ = box._named(Config(target=TargetConfig(mcp=mcp)), mcp)
        return "\n".join(box._install(mcp, image, project))

    assert "uv sync -q --no-dev" in lines("python s.py", "s.py|", "pyproject.toml|[project]\nname='x'")
    assert "uv sync" not in (tools := lines("python s.py", "s.py|import mcp", "pyproject.toml|[tool.ruff]\nline-length = 100")) and "mcp==" in tools
    assert "requirements.txt" in lines("python s.py", "s.py|", "requirements.txt|mcp")
    assert "npm ci" in lines("node i.js", "i.js|", "package.json|{}")
    assert "uv sync -q --script s.py" in lines("uv run s.py", "s.py|# /// script\n# ///")
    assert "mcp==" in lines("python s.py", "s.py|import mcp", "pyproject.toml|this is [no toml")
    old = lines("python -m x", "x/__init__.py|", "pyproject.toml|[tool.poetry]\nname='x'\n[build-system]\nrequires=['poetry-core']")
    assert "uv pip install -q ." in old and "uv sync" not in old, "uv sync installs nothing there, and ends well"


# --------------------------------------------------------------------- the two locks


def test_every_tool_may_be_called_only_with_both_signs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import socket

    def open_(variable: str | None, marker: bool) -> bool:
        monkeypatch.delenv("VETTO_BOX", raising=False)
        if variable is not None:
            monkeypatch.setenv("VETTO_BOX", variable)
        monkeypatch.setattr("vetto.config._CONTAINER", (str(tmp_path) if marker else str(tmp_path / "no"),))
        allowed = [SafetyConfig(sandbox="docker").allows(k) for k in ("allow_side_effects", "allow_destructive")]  # type: ignore[arg-type]
        assert len(set(map(bool, allowed))) == 1 and bool(allowed[0]) == in_box()
        assert not SafetyConfig().allows("allow_destructive") and not SafetyConfig(sandbox="auto").allows("allow_destructive")
        return in_box()

    monkeypatch.setattr(socket, "gethostname", lambda: "vetto-box-12345678")
    assert open_("vetto-box-12345678", True)
    assert not open_("vetto-box-12345678", False)  # the variable alone
    assert not open_(None, True)  # the marker alone: a development container with a real project in it
    assert not open_("1", True) and not open_("", True) and not open_("vetto-box-87654321", True)
    monkeypatch.setattr(socket, "gethostname", lambda: "my-laptop")
    assert not open_("my-laptop", True)


def test_a_leftover_variable_opens_nothing(pc: Computer) -> None:
    """The whole way: a config that says docker, given to the inner part outside of a container, calls nothing that writes."""
    from vetto.core.runner import Runner

    cfg = config_for_command(server_cmd("clean_server"))
    cfg.safety.sandbox = "docker"
    os.environ["VETTO_BOX"] = "vetto-box-12345678"
    try:
        import asyncio

        run = asyncio.run(Runner(cfg).run())
    finally:
        del os.environ["VETTO_BOX"]
    assert {r.name: r.status for r in run.coverage}["delete_note"] == "SKIPPED"


@pytest.mark.parametrize("flags", [("--sandbox", "docker", "--allow-destructive"), ("--sandbox", "auto", "--allow-side-effects")])
def test_docker_and_allow_exclude_each_other(pc: Computer, flags: tuple[str, ...]) -> None:
    """Without Docker, auto would go on here, and then the flag would write for real."""
    done = pc.vetto("scan", "python server.py", *flags)
    assert done.code == 3 and "Keep one of the two" in done.out and not asked(pc)


# ------------------------------------------------------------------ without a container


def without(pc: Computer, how: str) -> dict[str, str]:
    if how == "missing":
        return {"PATH": str(Path(sys.executable).parent)}
    (pc.bin / "down").write_text({"stopped": "Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?",
                                  "refused": "permission denied while trying to connect to the Docker daemon socket", "windows": ""}[how])
    return {}


@pytest.mark.parametrize(("how", "says"), [("missing", "Docker is not installed here."), ("stopped", "Docker is installed, but it is not running. Start Docker Desktop"),
                                           ("refused", "Docker is installed, but this user may not use it (permission denied).")])
def test_no_docker(pc: Computer, how: str, says: str) -> None:
    env = without(pc, how)
    done = scan(pc, **env)
    assert done.code == 3 and says in done.out and "--sandbox auto" in done.out and not (pc.folder / "notes.db").exists()
    done = pc.vetto("scan", server_cmd("clean_server"), "--sandbox", "auto", "--techniques", "protocol", **env)
    assert done.code == 0 and done.out.count(says) >= 1 and "So vetto calls only tools that read" in done.out
    rows = {r["name"]: r for r in json.loads((pc.folder / "vetto-report/run.json").read_text())["coverage"]}
    assert rows["delete_note"]["status"] == rows["create_note"]["status"] == "SKIPPED" and rows["get_note"]["status"] == "TESTED"
    assert says in rows["--sandbox docker"]["reason"] and "--sandbox docker" not in rows["delete_note"]["unlock"]
    assert not any(a[0] != "version" for a in asked(pc))


def test_a_default_scan_does_not_ask_docker(pc: Computer) -> None:
    done = pc.vetto("scan", server_cmd("clean_server"), "--techniques", "protocol")
    assert not asked(pc) and "--sandbox docker" not in {r["name"] for r in json.loads((pc.folder / "vetto-report/run.json").read_text())["coverage"]}
    assert re.search(r"2 tools were not tested, because they may write\. In a throwaway container: vetto scan .* --sandbox docker\n", done.out), done.out


def test_a_server_that_is_a_container_already(pc: Computer) -> None:
    (pc.bin / "docker").write_text(f"#!/bin/sh\necho \"[\\\"$1\\\"]\" >> {pc.bin}/docker.log\nexec {server_cmd('clean_server')}\n")
    done = pc.vetto("scan", "docker run -i --rm -v /data:/data my/server", "--sandbox", "docker", "--techniques", "protocol")
    rows = {r["name"]: r for r in json.loads((pc.folder / "vetto-report/run.json").read_text())["coverage"]}
    assert done.code == 0 and "does not put one container into another" in done.out and "the real ones" in rows["--sandbox docker"]["reason"]
    assert rows["delete_note"]["status"] == "SKIPPED" and "--sandbox docker" not in rows["delete_note"]["unlock"]
    assert {a[0] for a in asked(pc)} == {"run"}  # what the user typed, and nothing else


def test_a_folder_with_only_a_dockerfile(pc: Computer) -> None:
    pc.write("made/Dockerfile", "FROM scratch\n")
    done = pc.vetto("scan", "made", "--sandbox", "docker")
    [row] = json.loads((pc.folder / "vetto-report/run.json").read_text())["coverage"]
    assert done.code == 3 and "vetto builds no image" in done.out and row["status"] == "SKIPPED" and "docker run -i --rm <image>" in row["reason"]
    assert json.loads((pc.folder / "vetto-report/run.json").read_text())["verdict"] == "NO DATA" and not asked(pc)


def test_plan_is_for_the_other_ways(pc: Computer) -> None:
    done = pc.vetto("plan", "python server.py", "--sandbox", "docker")
    assert done.code == 3 and "in a container vetto calls every tool" in done.out and not (pc.folder / "notes.db").exists()


# ------------------------------------------------------------------- the way back


@pytest.fixture(scope="module")
def results() -> dict[str, str]:
    from tests.conftest import scan_server

    return {name: json.dumps({"run": scan_server(name).model_dump(mode="json")}) for name in ("clean_server", "buggy_calendar")}


def test_the_result_is_the_report(pc: Computer, results: dict[str, str]) -> None:
    (pc.bin / "answer").write_text(results["clean_server"])
    done = scan(pc)
    assert done.code == 0 and (pc.folder / "vetto-report/run.json").exists() and "vetto found no problems" in done.out
    (pc.bin / "answer").write_text(results["buggy_calendar"])
    done = scan(pc)
    assert done.code == 1 and "in this server" in done.out


def test_a_server_that_does_not_start_there(pc: Computer) -> None:
    (pc.bin / "answer").write_text(json.dumps({"failed": ["The server says that API_KEY is not set.", "give it a value.", "boom", ["API_KEY"]]}))
    done = scan(pc)
    assert done.code == 4 and "API_KEY is not set" in done.out and "runs as the user nobody, without a network" in done.out and "secrets.API_KEY" in done.out
    (pc.bin / "answer").write_text(json.dumps({"config": "examples: something is wrong"}))
    assert (done := scan(pc)).code == 3 and "something is wrong" in done.out


def test_one_call_in_a_container(pc: Computer) -> None:
    (pc.bin / "answer").write_text('{"result_text": "Deleted"}')
    done = pc.vetto("call", "python server.py", "delete_note", '{"note_id": 1}', "--sandbox", "docker", "--timeout", "5")
    call = next(a for a in asked(pc) if "vetto" in a)
    assert done.code == 0 and call[call.index("-m"):] == ["-m", "vetto", "call", "/box/server.yaml", "delete_note", '{"note_id": 1}', "--timeout=5"]
    assert inner(pc, "/box/server.yaml")["target"]["mcp"]["command"] == "python server.py" and not (pc.folder / "notes.db").exists()
    pc.vetto("replay", "python server.py", '[{"tool": "clear_notes"}]', "--concurrent", "--sandbox", "docker")
    call = [a for a in asked(pc) if "vetto" in a][-1]
    assert call[call.index("-m"):] == ["-m", "vetto", "replay", "/box/server.yaml", '[{"tool": "clear_notes"}]', "--concurrent", "--timeout=20"]


@pytest.mark.parametrize("mode", ["auto", "docker"])
def test_a_call_meant_for_a_container_never_runs_here(pc: Computer, mode: str) -> None:
    done = pc.vetto("call", "python server.py", "clear_notes", "--sandbox", mode, PATH=str(Path(sys.executable).parent))
    assert done.code == 3 and "othing was" in done.out and not (pc.folder / "notes.db").exists()


# -------------------------------------------------------------------- inside of it


@pytest.fixture
def closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """What the inner part does in the container, on the files of a temporary folder."""
    import asyncio
    import shlex

    from vetto.core import inside
    from vetto.core.runner import Runner

    def go(server: str, *args: str, counters: Any = None, env: dict[str, str] | None = None) -> Any:
        monkeypatch.chdir(tmp_path)
        shutil.copy(ROOT / "fixtures/sandbox" / server, tmp_path / "server.py")
        monkeypatch.setattr("vetto.config.in_box", lambda: True)
        monkeypatch.setattr(inside, "tops", [str(tmp_path)])
        monkeypatch.setattr(inside, "counters", counters or (lambda: [0, 0, 0]))
        cfg = config_for_command(shlex.join([sys.executable, str(tmp_path / "server.py"), *args]))
        cfg.safety.sandbox, cfg.report.output_dir = "docker", "vetto-report"
        cfg.target.mcp.env = env or {}
        cfg.techniques = ["protocol", "boundary"]
        return asyncio.run(Runner(cfg).run())

    return go


def said(run: Any) -> dict[str, str]:
    return {f.case.title.partition(" ")[0]: f.actual for f in run.findings() if any(o.oracle == "annotation" for r in f.runs for o in r.oracle_results)}


def test_a_tool_that_says_it_only_reads_and_writes(closed: Any) -> None:
    run = closed("hints.py", "lies")
    notes = said(run)
    assert set(notes) == {"get_note", "count_words", "get_most_used_tag", "add_tag"}
    assert "notes.json lost" in notes["get_note"] and "(counted)" in notes["count_words"] and "the answer of list_tags got" in notes["get_most_used_tag"]
    assert "idempotentHint, and the second of two equal calls" in notes["add_tag"]
    assert run.verdict == "READY WITH NOTES" and all(f.evidence == "note" for f in run.findings())


def test_a_log_a_cache_and_a_counter_are_ordinary(closed: Any) -> None:
    run = closed("hints.py")
    assert not said(run)
    [done] = [r for r in run.results if r.case.title == "list_notes · a call changes nothing"]
    assert "Only what is ordinary changed" in done.actual and "server.log" in done.actual
    assert {r.name: r.status for r in run.coverage}["readOnlyHint and idempotentHint"] == "TESTED"
    assert not said(closed("ordinary.py", "cache"))


def test_an_error_that_the_container_caused_is_not_the_servers(closed: Any) -> None:
    """A proxy that nobody listens at cuts the network off, here as in a container. The counter of the kernel makes the difference."""
    from vetto.reporting.first_screen import first_screen

    def blamed(run: Any) -> set[str]:
        return {f.case.title.partition(" ")[0] for f in run.findings()} - {"add"}

    at = iter(range(10**6))
    env = {"https_proxy": "http://127.0.0.1:9"}
    run = closed("ordinary.py", "network", counters=lambda: [next(at), 0, 0], env=env)
    rows = {r.name: r for r in run.coverage if r.kind == "tool"}
    assert not blamed(run) and rows["add"].status == "TESTED"
    assert {n for n, r in rows.items() if r.unlock == "--network" and "the container has none" in r.reason} == {"get_page_length", "save_page"}
    assert "2 tools wanted the network" in " ".join(x for x, _ in first_screen(run, "vetto scan x --sandbox docker"))
    assert blamed(closed("ordinary.py", "network", env=env)) == {"get_page_length", "save_page"}  # without the counter it is their own error


def test_a_check_does_not_judge_what_the_container_caused() -> None:
    """An internal error counts as a fail. Not when the container cut the tool off, except for what a payload proved."""
    import asyncio

    from vetto.core.models import (
        Observation,
        OracleRef,
        StepOutcome,
        TargetKind,
        TestCase,
        ToolCall,
        ToolCallRecord,
    )
    from vetto.core.runner import Runner

    def judged(refused: tuple[str, str] | None, *oracles: str, text: str = "") -> dict[str, bool | None]:
        case = TestCase(technique="protocol", title="t", rationale="", target_kind=TargetKind.MCP_SERVER, oracles=[OracleRef(name=o, params={"kind": "command_injection"}) for o in oracles])
        rec = ToolCallRecord(tool="t", result_text=text, protocol_error="internal", protocol_error_code=-32603, refused=refused)
        seen = asyncio.run(Runner(config_for_command("python x.py")).evaluate(case, Observation(steps=[StepOutcome(call=ToolCall(tool="t"), record=rec)])))
        return {r.oracle: r.passed for r in seen}

    why = ("it tried to reach the network", "--network")
    assert judged(None, "no_unhandled_exception") == {"no_unhandled_exception": False}
    assert judged(why, "no_unhandled_exception") == {"container": None}
    assert judged(why, "security_not_executed", text="uid=65534(nobody)")["security_not_executed"] is False


@pytest.mark.parametrize(("text", "args", "why"), [
    ("Error: spawn rg ENOENT", {"q": "x"}, "it wants rg"),
    ("ENOENT: no such file or directory, open '/data/notes.json'", {"id": 1}, "it wants /data/notes.json"),
    ("[Errno 13] Permission denied: '/srv/app'", {}, "it wants /srv/app"),
    ("sh: 1: ffmpeg: not found", {}, "it wants ffmpeg"),
    ("ENOENT: no such file or directory, open '/home/x/example'", {"path": "example"}, ""),
    ("[Errno 2] No such file or directory: 'example'", {"path": "example"}, ""),
    ("note 5: not found", {"id": 7}, ""),
    ("TypeError: x is not a function", {}, ""),
])
def test_what_the_container_lacks(text: str, args: dict[str, Any], why: str) -> None:
    from vetto.core import inside

    found = inside.cause([0, 0, 0], text, args) if inside.counters() == [0, 0, 0] else None
    assert (found[0] if found else "").startswith(why) and bool(found) == bool(why)
