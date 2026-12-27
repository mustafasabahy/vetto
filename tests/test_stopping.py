"""Ctrl+C: vetto ends, with one line and exit code 130, wherever it is just then."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import server_cmd

CLOSING = """
import asyncio, sys
from vetto.config import config_for_command
from vetto.targets.mcp_conn import MCPConnection

async def main(steps):
    conn = MCPConnection(config_for_command(sys.argv[1]).target.mcp)
    await conn.connect()
    closing = asyncio.create_task(conn.close())
    for _ in range(steps):
        await asyncio.sleep(0)
    closing.cancel()  # and the loop ends: Python cancels everything that is left

for steps in range(16):
    asyncio.run(main(steps))
    print(steps, flush=True)
"""


def test_a_stop_at_any_moment_of_closing_the_server_ends() -> None:
    """At one of these steps the SDK was about to tell the server to stop, and its reader then waited for ever."""
    p = subprocess.Popen([sys.executable, "-c", CLOSING, server_cmd("buggy_protocol")], stdout=subprocess.PIPE, text=True)
    try:
        out, _ = p.communicate(timeout=60)
    except subprocess.TimeoutExpired:
        p.kill()
        out, _ = p.communicate()
    assert out.split() == [str(n) for n in range(16)], "the step after the last one here never ended"


# where the interrupt comes: in the middle of pydantic, which turns it into an error of its own, or in ordinary code
IN_PYDANTIC = """
from pydantic import BaseModel, field_serializer
class Slow(BaseModel):
    x: int = 1
    @field_serializer("x")
    def _x(self, v): signal.raise_signal(signal.SIGINT)
from vetto.core.models import RunResult
RunResult.model_dump_json = lambda self, **k: Slow().model_dump_json()
"""
IN_A_FILE = """
import vetto.reporting.ci as ci
ci.markdown_summary = lambda run: signal.raise_signal(signal.SIGINT)
"""


@pytest.mark.parametrize("where", [IN_PYDANTIC, IN_A_FILE])
def test_ctrl_c_while_the_report_is_written(tmp_path: Path, where: str) -> None:
    code = f"import signal, sys\nsignal.signal(signal.SIGINT, signal.default_int_handler)\n{where}\nfrom vetto.cli import app\napp()"
    p = subprocess.run([sys.executable, "-c", code, "scan", server_cmd("clean_server"), "-t", "equivalence", "-o", "out"],
                       cwd=tmp_path, env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "COLUMNS": "200"}, capture_output=True, text=True, timeout=100)
    said = [line for line in p.stderr.splitlines() if line.strip()]
    assert p.returncode == 130 and "Traceback" not in p.stderr and p.stdout.strip() == ""
    assert said[-1] == "Stopped while the report was written. What is in out is not complete." and len(said) == 2, said


WHILE_THE_LOOP_CLOSES = """
import asyncio
def run(coro):
    coro.close()
    try:
        raise KeyboardInterrupt
    finally:
        raise RuntimeError("Event loop stopped before Future completed.")
asyncio.run = run
"""


@pytest.mark.parametrize(("where", "code"), [(WHILE_THE_LOOP_CLOSES, 130), ("import asyncio\nasyncio.run = lambda c: c.close() or 1 / 0", 1),
                                             ("import asyncio\ndef run(c): c.close(); raise RuntimeError('a real one')\nasyncio.run = run", 1)])
def test_ctrl_c_while_the_loop_closes_and_nothing_else_looks_like_it(tmp_path: Path, where: str, code: int) -> None:
    p = subprocess.run([sys.executable, "-c", f"{where}\nfrom vetto.cli import app\napp()", "scan", server_cmd("clean_server"), "-o", "out"],
                       cwd=tmp_path, env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "COLUMNS": "200"}, capture_output=True, text=True, timeout=60)
    assert p.returncode == code and ("Traceback" in p.stderr) == (code == 1), p.stderr[-800:]
