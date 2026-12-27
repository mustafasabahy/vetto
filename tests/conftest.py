"""Shared helpers: run vetto in-process against the bug zoo."""

from __future__ import annotations

import asyncio
import fcntl
import functools
import os
import shlex
import sys
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from mcp.client import stdio as sdk_stdio

from vetto import box
from vetto.config import Config, config_for_command
from vetto.core.models import RunResult, Verdict
from vetto.core.runner import Runner
from vetto.targets import mcp_conn

ROOT = Path(__file__).resolve().parent.parent
SERVERS = ROOT / "fixtures" / "buggy_servers"
# one report folder per test process: parallel workers sharing one would overwrite each other's hostile files
OUT = Path(tempfile.mkdtemp(prefix="vetto-tests-"))
SCANS: list[Path] = []  # with pytest -n, the folder in which the workers leave their scans for each other


@pytest.fixture(scope="session", autouse=True)
def _shared_scans(tmp_path_factory: pytest.TempPathFactory) -> None:
    if "PYTEST_XDIST_WORKER" in os.environ:
        SCANS.append(tmp_path_factory.getbasetemp().parent)


def server_cmd(name: str) -> str:
    """``name`` may carry arguments: "buggy_lists dies"."""
    script, *args = name.split()
    return shlex.join([sys.executable, f"{SERVERS / script}.py", *args])


# for the servers that hang on purpose
mcp_conn.LIST_PATIENCE, mcp_conn.HEALTH = 6.0, 2.0
sdk_stdio.PROCESS_TERMINATION_TIMEOUT = 0.5  # type: ignore[misc]


# Some computers that run these tests have Docker and some do not, and a report names --sandbox docker only where it is
box.offered = lambda mcp: False


async def _no_raw_messages(*_a: object) -> None:
    return None


# The raw messages cost seconds in every scan, and only tests/test_protocol.py looks at them. It puts them back.
RAW_MESSAGES = Runner._raw_messages
Runner._raw_messages = _no_raw_messages  # type: ignore[assignment, method-assign]


def run(cfg: Config) -> RunResult:
    return asyncio.run(Runner(cfg).run())


def run_all(configs: list[Config], start: Callable[[Runner], Awaitable[RunResult]] = Runner.run) -> list[RunResult]:
    """Nearly all of the time is waiting, so many scans run at once: four for each processor, shared by the workers of
    pytest -n. With more, a correct server answers too late and gets a note."""
    at_once = 4 * (os.cpu_count() or 1) // int(os.environ.get("PYTEST_XDIST_WORKER_COUNT", "1"))

    async def go() -> list[RunResult]:
        gate = asyncio.Semaphore(max(2, min(16, at_once)))

        async def one(cfg: Config) -> RunResult:
            async with gate:
                return await start(Runner(cfg))
        return await asyncio.gather(*map(one, configs))
    return asyncio.run(go())


def server_config(name: str, *, side_effects: bool = False, **runs: object) -> Config:
    cfg = config_for_command(server_cmd(name))
    cfg.runs.timeout_seconds = 3
    cfg.safety.allow_side_effects = side_effects
    cfg.safety.allow_destructive = side_effects
    cfg.report.output_dir = str(OUT)
    for k, v in runs.items():
        setattr(cfg.runs, k, v)
    return cfg


def scan_server(name: str, side_effects: bool = False) -> RunResult:
    """One scan for all tests that look at this server: some take half a minute. Each test gets a copy that it may change."""
    return _scanned(name, side_effects).model_copy(deep=True)


@functools.cache
def _scanned(name: str, side_effects: bool) -> RunResult:
    if not SCANS:
        return run(server_config(name, side_effects=side_effects))
    with open(SCANS[0] / f"{name} {side_effects}.json", "a+", encoding="utf-8") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        file.seek(0)
        if done := file.read():
            return RunResult.model_validate_json(done)
        result = run(server_config(name, side_effects=side_effects))
        file.write(result.model_dump_json())
        return result


def failed(run: RunResult, title_part: str, actual_part: str = "") -> bool:
    """True if some failing (or flaky) result matches."""
    return any(
        r.verdict in (Verdict.FAIL, Verdict.FLAKY) and title_part in r.case.title and actual_part in r.actual
        for r in run.results
    )
