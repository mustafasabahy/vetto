"""``--sandbox docker`` with a real Docker. Runs in the job "sandbox" of CI, and only where VETTO_TEST_DOCKER is set."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import ROOT

pytestmark = pytest.mark.skipif(not os.environ.get("VETTO_TEST_DOCKER"), reason="needs Docker: set VETTO_TEST_DOCKER=1")
OURS = ROOT / "fixtures" / "sandbox"
NPM, PYPI = "@modelcontextprotocol/server-", "2026.12.18"


def docker(*args: str) -> str:
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=False).stdout.strip()


def hashes(folder: Path) -> dict[str, str]:
    return {str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else "folder" for p in folder.rglob("*")}


class Desk:
    """A project folder of a user, and vetto started in it as they would type it. The report goes somewhere else."""

    def __init__(self, tmp: Path) -> None:
        self.folder, self.out = tmp / "project", tmp / "out"
        self.folder.mkdir()
        self.env = {**os.environ, "COLUMNS": "200", "A_TOKEN_OF_MINE": "tok-in-my-shell"}

    def start(self, *args: str) -> subprocess.Popen[str]:
        return subprocess.Popen([sys.executable, "-m", "vetto", *args], cwd=self.folder, env=self.env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def scan(self, *args: str) -> tuple[int, str, dict[str, Any]]:
        p = self.start("scan", *args, "--sandbox", "docker", "-o", str(self.out))
        said, _ = p.communicate(timeout=900)
        print(said)
        name = re.search(r"vetto-box-\w+", said)
        assert name and not docker("ps", "-aq", "--filter", f"name={name[0]}"), "the container is still there"
        return p.returncode, said, json.loads((self.out / "run.json").read_text()) if (self.out / "run.json").exists() else {}


@pytest.fixture
def desk(tmp_path: Path) -> Desk:
    return Desk(tmp_path)


def rows(run: dict[str, Any], kind: str = "tool") -> dict[str, dict[str, Any]]:
    return {r["name"]: r for r in run["coverage"] if r["kind"] == kind}


def outcomes(run: dict[str, Any], outcome: str) -> list[str]:
    return [f"{r['case']['title']}: {r['actual']}" for r in run["results"] if r["verdict"] in ("fail", "flaky") and r["evidence"] == outcome]


def files_for(desk: Desk, name: str) -> list[str]:
    """What the user types for each ordinary server, and the files it works on."""
    if name in ("filesystem", "git"):
        subprocess.run(["bash", str(ROOT / ".github/official-servers/setup.sh"), str(desk.folder)], check=True, capture_output=True)
    ours = {"sqlite": "sqlite_notes.py", "cache": "ordinary.py", "network": "ordinary.py", "network at start": "ordinary.py", "another user": "ordinary.py"}
    if name in ours:
        shutil.copy(OURS / ours[name], desk.folder / "server.py")
    f = desk.folder
    return {"filesystem": [f"npx -y {NPM}filesystem@2.5.0 {f}/fs", "--example", f"path={f}/fs/README.md"],
            "memory": [f"npx -y {NPM}memory@2.2.4"], "everything": [f"npx -y {NPM}everything@2.5.0"],
            "sequential-thinking": [f"npx -y {NPM}sequential-thinking@2.2.2"], "time": [f"uvx mcp-server-time@{PYPI}"],
            "git": [f"uvx mcp-server-git@{PYPI} --repository {f}/repo", "--example", f"repo_path={f}/repo"], "sqlite": ["python server.py"],
            "cache": ["python server.py cache"], "network": ["python server.py network"], "network at start": ["python server.py network-at-start"],
            "another user": ["python server.py user"]}[name]


@pytest.mark.parametrize("name", ["filesystem", "memory", "git", "time", "everything", "sequential-thinking", "sqlite", "cache", "network",
                                  "network at start", "another user"])
def test_ordinary_servers_get_no_fail(desk: Desk, name: str) -> None:
    args = files_for(desk, name)
    before, t = hashes(desk.folder), time.monotonic()
    code, said, run = desk.scan(*args, "--full")
    seconds = time.monotonic() - t
    assert hashes(desk.folder) == before
    tools = rows(run) if run else {}
    line = [name, run.get("verdict", "did not start"), str(code), f"{sum(r['status'] == 'TESTED' for r in tools.values())} of {len(tools)}",
            str(len(outcomes(run, "fail")) if run else 0), str(len(outcomes(run, "note")) if run else 0), f"{seconds:.0f} s"]
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a") as f:
            f.write("| " + " | ".join(line) + " |\n")
    if name in ("network at start", "another user"):
        assert code == 4 and not run
        assert ("--network leaves the network on" if name == "network at start" else "Start it as a user of its own") in said
        return
    assert code == 0 and not outcomes(run, "fail"), outcomes(run, "fail")
    assert any(r["status"] == "TESTED" for r in tools.values())
    if name == "network":
        for tool in ("get_page_length", "save_page"):
            assert "the container has none" in tools[tool]["reason"] and tools[tool]["unlock"] == "--network", tools[tool]
        assert tools["add"]["status"] == "TESTED"


def test_a_tool_that_says_it_only_reads_and_writes_is_caught(desk: Desk) -> None:
    shutil.copy(OURS / "hints.py", desk.folder / "server.py")
    before = hashes(desk.folder)
    code, _, run = desk.scan("python server.py lies")
    found = {x.partition(" ")[0] for x in outcomes(run, "note") if "Hint, and" in x}
    assert code == 0 and not outcomes(run, "fail") and found == {"get_note", "count_words", "get_most_used_tag", "add_tag"}
    assert hashes(desk.folder) == before and not (desk.folder / "notes.json").exists()


def test_the_honest_one_is_not(desk: Desk) -> None:
    shutil.copy(OURS / "hints.py", desk.folder / "server.py")
    code, _, run = desk.scan("python server.py")
    assert code == 0 and not [x for x in outcomes(run, "note") if "Hint" in x]
    assert rows(run, "feature")["readOnlyHint and idempotentHint"]["status"] == "TESTED"


def test_what_deletes_everything_deletes_a_copy(desk: Desk) -> None:
    """The server of the user, with data of the user, and a tool that empties it."""
    import sqlite3

    shutil.copy(OURS / "sqlite_notes.py", desk.folder / "server.py")
    with sqlite3.connect(desk.folder / "notes.db") as db:
        db.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL)")
        db.execute("INSERT INTO notes (title, body) VALUES ('mine', 'years of work')")
    db.close()
    (desk.folder / ".env").write_text("API_KEY=sk-of-the-user\n")
    before = hashes(desk.folder)
    code, said, run = desk.scan("python server.py")
    assert code == 0 and rows(run)["clear_notes"]["status"] == rows(run)["delete_note"]["status"] == "TESTED"
    assert "without .env" in said and "sk-of-the-user" not in json.dumps(run) and "tok-in-my-shell" not in json.dumps(run)
    assert hashes(desk.folder) == before
    done = subprocess.run([sys.executable, "-m", "vetto", "call", "python server.py", "clear_notes", "--sandbox", "docker"], cwd=desk.folder,
                          capture_output=True, text=True, check=False)
    assert done.returncode == 0 and json.loads(done.stdout)["result_text"] == "Deleted 1 notes", done
    assert hashes(desk.folder) == before


def test_a_server_that_deletes_all_it_may_does_not_delete_vetto(desk: Desk) -> None:
    shutil.copy(OURS / "wipes.py", desk.folder / "server.py")
    before = hashes(desk.folder)
    code, _, run = desk.scan("python server.py")
    assert code == 0 and rows(run)["delete_all_files"]["status"] == "TESTED" and not outcomes(run, "fail")
    assert hashes(desk.folder) == before


def test_the_network_when_asked_for(desk: Desk) -> None:
    shutil.copy(OURS / "ordinary.py", desk.folder / "server.py")
    code, said, run = desk.scan("python server.py network-at-start", "--network")
    assert code == 0 and "The network stays on, as you asked" in said and "no network" not in said
    assert not [r for r in rows(run).values() if r["unlock"] == "--network"] and rows(run)["get_page_length"]["reason"] == ""


def test_the_first_screen_names_the_network(desk: Desk) -> None:
    shutil.copy(OURS / "ordinary.py", desk.folder / "server.py")
    _, said, _ = desk.scan("python server.py network", "--quick")
    assert re.search(r"2 tools wanted the network.*--network", said)


def test_a_lock_file_from_a_container_fits_the_next_one(desk: Desk) -> None:
    shutil.copy(OURS / "sqlite_notes.py", desk.folder / "server.py")
    p = desk.start("lock", "python server.py", "--sandbox", "docker")
    said, _ = p.communicate(timeout=900)
    lock = json.loads((desk.folder / "vetto.lock.json").read_text())
    assert p.returncode == 0 and lock, said
    code, said, run = desk.scan("python server.py", "--full", "--baseline", "vetto.lock.json")
    assert code == 0 and rows(run, "feature")["definitions compared with the lock file"]["status"] == "TESTED", said


def running(p: subprocess.Popen[str]) -> str:
    """The name of the container, once the server runs in it without a network."""
    for _ in range(600):
        for name in docker("ps", "--format", "{{.Names}}", "--filter", "name=vetto-box-").split():
            if docker("inspect", "-f", "{{len .NetworkSettings.Networks}}", name) == "0" and "vetto.box" in docker("top", name):
                return name
        time.sleep(0.2)
    raise AssertionError("no container ran")


@pytest.mark.parametrize("sign", [signal.SIGINT, signal.SIGTERM])
def test_a_scan_that_is_stopped_leaves_no_container(desk: Desk, sign: signal.Signals) -> None:
    shutil.copy(OURS / "sqlite_notes.py", desk.folder / "server.py")
    p = desk.start("scan", "python server.py", "--sandbox", "docker", "--full", "-o", str(desk.out))
    name = running(p)
    facts = json.loads(docker("inspect", name))[0]
    assert facts["Mounts"] == [] and facts["Config"]["User"] == "65534:65534" and facts["HostConfig"]["CapDrop"] == ["ALL"]
    assert facts["HostConfig"]["PidsLimit"] == 512 and facts["HostConfig"]["Memory"] == 2 * 1024**3 and facts["HostConfig"]["AutoRemove"]
    assert facts["HostConfig"]["SecurityOpt"] == ["no-new-privileges"] and not facts["HostConfig"]["Privileged"]
    assert "tok-in-my-shell" not in json.dumps(facts)
    p.send_signal(sign)
    said, _ = p.communicate(timeout=60)
    assert p.returncode != 0 and not docker("ps", "-aq", "--filter", f"name={name}"), said
    assert not desk.out.exists()


def test_a_container_that_ends_early_is_no_report(desk: Desk) -> None:
    shutil.copy(OURS / "sqlite_notes.py", desk.folder / "server.py")
    p = desk.start("scan", "python server.py", "--sandbox", "docker", "--full", "-o", str(desk.out))
    docker("kill", running(p))
    said, _ = p.communicate(timeout=60)
    assert p.returncode == 4 and "the container ended before the test did" in said and "READY" not in said
    assert not (desk.out / "run.json").exists()
