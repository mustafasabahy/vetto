"""Shared helpers: run vetto in-process against the bug zoo."""

from __future__ import annotations

import asyncio
import functools
import shlex
import sys
import tempfile
from pathlib import Path

from vetto.config import Config, config_for_command
from vetto.core.models import RunResult, Verdict
from vetto.core.runner import Runner

ROOT = Path(__file__).resolve().parent.parent
SERVERS = ROOT / "fixtures" / "buggy_servers"
# one report folder per test process: parallel workers sharing one would overwrite each other's hostile files
OUT = Path(tempfile.mkdtemp(prefix="vetto-tests-"))


def server_cmd(name: str) -> str:
    """``name`` may carry arguments: "buggy_lists dies"."""
    script, *args = name.split()
    return shlex.join([sys.executable, f"{SERVERS / script}.py", *args])


def run(cfg: Config) -> RunResult:
    return asyncio.run(Runner(cfg).run())


def server_config(name: str, *, side_effects: bool = False, **runs: object) -> Config:
    cfg = config_for_command(server_cmd(name))
    cfg.runs.timeout_seconds = 3
    cfg.safety.allow_side_effects = side_effects
    cfg.safety.allow_destructive = side_effects
    cfg.report.output_dir = str(OUT)
    for k, v in runs.items():
        setattr(cfg.runs, k, v)
    return cfg


@functools.cache
def scan_server(name: str, side_effects: bool = False) -> RunResult:
    return run(server_config(name, side_effects=side_effects))


def failed(run: RunResult, title_part: str, actual_part: str = "") -> bool:
    """True if some failing (or flaky) result matches."""
    return any(
        r.verdict in (Verdict.FAIL, Verdict.FLAKY) and title_part in r.case.title and actual_part in r.actual
        for r in run.results
    )
