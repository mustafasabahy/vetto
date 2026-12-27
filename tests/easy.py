"""Helpers for the tests of the first steps with vetto: a command line run as a new user would run it.

Every run gets a fake HOME and its own folder. The real home folder is never the one vetto sees.
"""

from __future__ import annotations

import fcntl
import json
import os
import pty
import re
import select
import shlex
import signal
import socket
import struct
import subprocess
import sys
import termios
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tests.conftest import ROOT, SERVERS, server_cmd

BROKEN = ROOT / "fixtures" / "broken_servers" / "broken.py"
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


@dataclass
class Done:
    code: int
    out: str  # stdout and stderr together
    seconds: float = 0.0


# vetto as "python -m vetto" runs it, but without the raw messages of tests/test_protocol.py, which cost seconds in every scan
WITHOUT_RAW = """import runpy, vetto.core.runner as r
async def nothing(*a): pass
r.Runner._raw_messages = nothing
runpy.run_module("vetto", run_name="__main__", alter_sys=True)"""


NO_DOCKER = "import vetto.box; vetto.box.offered = lambda mcp: False\n"


class Computer:
    """A clean computer: an empty home, an empty project folder, and only the programs a test puts on PATH."""

    raw = False
    docker = False  # True: vetto looks for Docker on PATH, as it does for a user

    def __init__(self, tmp: Path) -> None:
        self.home, self.folder, self.bin = tmp / "home", tmp / "project", tmp / "bin"
        for d in (self.home, self.folder, self.bin):
            d.mkdir()
        self.env = {"HOME": str(self.home), "PATH": f"{self.bin}:/usr/bin:/bin", "LANG": "en_US.UTF-8", "COLUMNS": "100", "TERM": "xterm"}

    def program(self, name: str, server: str = "clean_server", code: str = "") -> Path:
        """A stand-in for npx, uvx, node ... that notes how it was called and starts a server from fixtures/."""
        path = self.bin / name
        path.write_text(f"#!/bin/sh\necho \"${{0##*/}} $*\" >> {self.bin}/calls\n{code or 'exec ' + server_cmd(server)}\n")
        path.chmod(0o755)
        return path

    def calls(self) -> list[str]:
        log = self.bin / "calls"
        return [x.strip() for x in log.read_text().splitlines()] if log.exists() else []

    def write(self, path: str, data: Any, *, home: bool = False) -> Path:
        file = (self.home if home else self.folder) / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(data if isinstance(data, str) else json.dumps(data))
        return file

    def _argv(self, args: tuple[str, ...]) -> list[str]:
        return [sys.executable, *(["-m", "vetto"] if self.raw else ["-c", ("" if self.docker else NO_DOCKER) + WITHOUT_RAW]), *args]

    def vetto(self, *args: str, **env: str) -> Done:
        """Without a terminal, as in CI."""
        t = time.monotonic()
        p = subprocess.run(self._argv(args), cwd=self.folder, env={**self.env, **env}, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=200)
        return Done(p.returncode, _ANSI.sub("", p.stdout), time.monotonic() - t)

    def on_terminal(self, *args: str, answers: list[tuple[str, str]], size: tuple[int, int] = (100, 50), **env: str) -> Done:
        """On a real pseudo-terminal. ``answers``: (text to wait for, what to type then). ``size``: columns and rows."""
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", size[1], size[0], 0, 0))
        env = {"COLUMNS": str(size[0]), **env}

        def own_terminal() -> None:
            os.setsid()
            fcntl.ioctl(slave, termios.TIOCSCTTY, 0)  # getpass reads from the controlling terminal

        t = time.monotonic()
        p = subprocess.Popen(self._argv(args), cwd=self.folder, env={**self.env, **env}, stdin=slave, stdout=slave, stderr=slave,
                             preexec_fn=own_terminal, close_fds=True)
        os.close(slave)
        seen, at, todo = "", 0, list(answers)
        try:
            while time.monotonic() - t < 200:
                if select.select([master], [], [], 0.2)[0]:
                    try:
                        chunk = os.read(master, 65536)
                    except OSError:  # Linux: the other side is closed
                        break
                    if not chunk:
                        break
                    seen += _ANSI.sub("", chunk.decode(errors="replace"))
                elif p.poll() is not None:
                    break
                if todo and (found := seen.find(todo[0][0], at)) >= 0:
                    at = found + len(todo[0][0])
                    time.sleep(0.3)  # getpass switches the echo off after it printed its question
                    os.write(master, todo.pop(0)[1].encode() + b"\n")
            code = p.wait(timeout=30)
        finally:
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGKILL)
            os.close(master)
        assert not todo, f"vetto never asked {todo[0][0]!r}:\n{seen}"
        return Done(code, seen.replace("\r\n", "\n"), time.monotonic() - t)

    def files(self) -> str:
        """Everything written in the project folder and in the home folder, as one text."""
        return "\n".join(f"{p}\n{p.read_text(errors='replace')}" for d in (self.folder, self.home) for p in sorted(d.rglob("*")) if p.is_file())


def entry(server: str = "clean_server", **more: Any) -> dict[str, Any]:
    """A server as an MCP client's config writes it."""
    program, *args = shlex.split(server_cmd(server))
    return {"command": program, "args": args, **more}


def broken(mode: str) -> str:
    return shlex.join([sys.executable, str(BROKEN), mode])


class HttpServer:
    def __init__(self, token: str = "") -> None:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}/mcp"
        self.process = subprocess.Popen([sys.executable, str(SERVERS / "http_server.py"), str(self.port), *([token] if token else [])])

    def __enter__(self) -> HttpServer:
        for _ in range(200):
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", self.port)) == 0:
                    return self
            time.sleep(0.1)
        raise RuntimeError("the http server did not start")

    def __exit__(self, *exc: object) -> None:
        self.process.kill()
        self.process.wait()
