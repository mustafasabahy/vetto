"""Known problems in a server's packages. uv, npm and their databases are stand-ins here: the tests need no network."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.easy import Computer
from vetto.config import MCPTargetConfig
from vetto.packages import CannotTell, of_server

UV = """[ "$1" = export ] && printf 'numpy==1.26.4 ; python_full_version < "3.13"\\nnumpy==2.0.0 ; python_full_version >= "3.13"\\n' && exit
[ "$3" = - ] && cat > {bin}/asked || cat "$3" > {bin}/asked
printf 'jinja2==2.11.2\\nours==1.0 ; sys_platform == "linux"\\nhere @ file:///srv/here\\n'"""
# pip-audit: jinja2 has one problem under two names, ours is not in the database, and one name twice is an error, as in the real one
UVX = r"""cat pinned.txt >> {bin}/audited; echo -- >> {bin}/audited; env > {bin}/env
[ "$(cut -d= -f1 pinned.txt | sort | uniq -d)" ] && echo "ERROR: duplicate requirements" >&2 && exit 1
{python} -I - <<'P'
import json
bad = [{"id": "PYSEC-1", "aliases": ["CVE-2020-1"], "fix_versions": ["2.11.3"], "description": "slow\n  \x1b[31mregex"},
       {"id": "GHSA-1", "aliases": ["CVE-2020-1", "PYSEC-1"], "fix_versions": ["2.11.3"], "description": "slow regex"}]
out = []
for line in open("pinned.txt").read().split():
    n, v = line.split("==")
    out.append({"name": n, "skip_reason": "not found"} if n == "ours" else {"name": n, "version": v, "vulns": bad if n == "jinja2" else []})
print(json.dumps({"dependencies": out}))
P
exit 1"""
NPM_SAYS = {"vulnerabilities": {
    "lodash": {"severity": "high", "nodes": ["node_modules/lodash"], "via": [
        {"title": "Command Injection", "url": "https://github.com/advisories/GHSA-35jh", "severity": "high", "range": "<4.17.21"}]},
    "parent": {"severity": "high", "nodes": ["node_modules/parent"], "via": ["lodash"]}}, "metadata": {"dependencies": {"prod": 3}}}
LOCK = {"packages": {"": {}, "node_modules/lodash": {"version": "4.17.15"}, "node_modules/parent": {"version": "1.0.0"}}}


@pytest.fixture
def pc(tmp_path: Path) -> Computer:
    pc = Computer(tmp_path)
    pc.env["MY_API_KEY"] = "k-91xW4Lb8Rk"
    pc.program("uv", code=UV.replace("{bin}", str(pc.bin)))
    pc.program("uvx", code=UVX.replace("{bin}", str(pc.bin)).replace("{python}", sys.executable))
    pc.write("answer.json", NPM_SAYS, home=True)
    pc.write("lock.json", LOCK, home=True)
    pc.program("npm", code=f"ls -A > {pc.bin}/files-$1; [ $1 = install ] && cp {pc.home}/lock.json package-lock.json; [ $1 = audit ] && cat {pc.home}/answer.json; exit 1")
    return pc


def test_a_python_package(pc: Computer) -> None:
    done = pc.vetto("packages", "pypi:hotel@1.2")
    assert done.code == 1 and "1 package(s) looked up, 1 with known problems" in done.out, done.out
    assert done.out.count("CVE-2020-1") == 1 and "jinja2 2.11.2  CVE-2020-1 · fixed in 2.11.3" in done.out
    assert "slow \\x1b[31mregex" in done.out, "the text comes from a database, so it is made safe to print"
    assert "does not have them: here @ file:///srv/here, ours 1.0" in done.out
    assert (pc.bin / "asked").read_text() == "hotel==1.2\n"
    assert "--only-binary :all:" in pc.calls()[0] and "--disable-pip" in pc.calls()[1] and "k-91xW" not in (pc.bin / "env").read_text()
    assert not list(pc.folder.iterdir())


@pytest.mark.skipif(not shutil.which("uv"), reason="needs uv")
def test_the_real_uv_does_not_run_the_python_of_a_folder(pc: Computer) -> None:
    (pc.bin / "uv").unlink()
    (pc.bin / "uv").symlink_to(str(shutil.which("uv")))
    python = pc.write(".venv/bin/python", f'#!/bin/sh\ntouch {pc.folder}/RAN\nexec {sys.executable} "$@"\n')
    python.chmod(0o755)
    pc.write(".venv/pyvenv.cfg", f"home = {Path(sys.executable).parent}\nversion = 3.12.4\n")
    pc.write("requirements.txt", "")
    done = pc.vetto("packages", ".")
    assert "requirements.txt: pip-audit looks up" in done.out and not (pc.folder / "RAN").exists(), done.out


def test_a_lock_with_two_versions_of_one_package_is_looked_up_whole(pc: Computer) -> None:
    pc.write("uv.lock", "")
    pc.write("requirements.txt", "older")
    done = pc.vetto("packages")
    assert done.code == 0 and "2 package(s) looked up, nothing known about them" in done.out, done.out
    assert (pc.bin / "audited").read_text() == "numpy==1.26.4\n--\nnumpy==2.0.0\n--\n"


def test_an_npm_package_and_a_folder_with_a_lock(pc: Computer) -> None:
    done = pc.vetto("packages", "npm:@acme/hotel@1.0.0")
    assert done.code == 1 and "2 package(s) looked up, 1 with known problems" in done.out, done.out
    assert "lodash 4.17.15  high · GHSA-35jh · fixed in 4.17.21" in done.out and "parent" not in done.out
    install = next(c for c in pc.calls() if c.startswith("npm install"))
    assert "--package-lock-only --ignore-scripts" in install and install.endswith("-- @acme/hotel@1.0.0")
    (pc.bin / "calls").unlink()
    for name, data in {"package.json": "{}", "package-lock.json": LOCK, ".npmrc": "registry=https://npm.acme.example\n", ".env": "X=1"}.items():
        pc.write(name, data)
    assert pc.vetto("packages", ".").code == 1
    assert [c.split()[1] for c in pc.calls()] == ["audit"] and (pc.bin / "files-audit").read_text().split() == [".npmrc", "package-lock.json", "package.json"]


@pytest.mark.parametrize("answer", ['{"message": "request to https://registry.npmjs.org failed", "error": {}}', "", "[]", "<html>"])
def test_no_answer_is_never_nothing_known(pc: Computer, answer: str) -> None:
    pc.write("answer.json", answer, home=True)
    pc.program("uvx", code="echo 'ERROR: no network' >&2; exit 1")
    for target in ("npm:hotel", "pypi:hotel"):
        done = pc.vetto("packages", target)
        assert done.code == 4 and "Not checked: " in done.out and "nothing known" not in done.out, done.out
    pc.program("uv", code="echo 'error: No solution found' >&2; exit 1")
    done = pc.vetto("packages", "pypi:hotel")
    assert done.code == 4 and "uv could not do it: error: No solution found" in done.out
    (pc.bin / "uv").unlink()
    assert "this needs uv, and it is not installed here" in pc.vetto("packages", "pypi:hotel").out


def test_the_server_of_a_client_config_is_not_started(pc: Computer) -> None:
    pc.write(".mcp.json", {"mcpServers": {"a": {"command": "uvx", "args": ["--from", "hotel[web]>=1", "hotel-mcp", "--port", "1"], "env": {"K": "<your key>"}}}})
    done = pc.vetto("packages", ".mcp.json")
    assert done.code == 1 and (pc.bin / "asked").read_text() == "hotel[web]>=1\n" and not any("hotel-mcp" in c for c in pc.calls()), done.out


@pytest.mark.parametrize(("command", "name"), [
    ("uvx --from hotel --with a,b hotel-mcp", "hotel a b"), ("uv tool run hotel@latest", "hotel"), ("/opt/bin/uvx -q hotel@1.2 --x", "hotel==1.2"),
    ("npx -y @acme/hotel /tmp", "@acme/hotel"), ("npx --package=hotel@^2 hotel-mcp", "hotel@^2"), ("npx.cmd hotel", "hotel")])
def test_the_package_in_a_command(command: str, name: str) -> None:
    assert [s.name for s in of_server(MCPTargetConfig(command=command))] == [name]


@pytest.mark.parametrize("command", ["uvx --index https://a.example hotel", "uvx --from git+https://a.example/x hotel", "npx github:a/b", "npx -y git+ssh://a/b",
                                     "npx -p a -p b c", "npx --registry=https://a.example hotel", "docker run -i --rm hotel", "hotel-mcp", "uvx", "npx ./here"])
def test_what_vetto_cannot_tell_it_does_not_guess(command: str, tmp_path: Path) -> None:
    with pytest.raises(CannotTell):
        of_server(MCPTargetConfig(command=command, cwd=str(tmp_path)))


def test_the_folder_of_a_command(tmp_path: Path) -> None:
    project = tmp_path / "hotel"
    (project / "dist").mkdir(parents=True)
    for name in ("dist/index.js", "package.json", "server.py", "requirements.txt"):
        (project / name).write_text("{}")
    for command in (f"node {project}/dist/index.js", f"python {project}/server.py", f"uv run --directory {project} hotel"):
        got: list[Any] = of_server(MCPTargetConfig(command=command))
        assert [(s.kind, os.path.basename(s.name)) for s in got] == [("pypi", "requirements.txt"), ("npm", "package.json")]
    assert json.loads((project / "package.json").read_text()) == {}
