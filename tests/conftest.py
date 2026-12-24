"""Shared helpers: run vetto in-process against the bug zoo."""

from __future__ import annotations

import asyncio
import functools
import os
import shlex
import sys
import tempfile
from pathlib import Path

import pytest

from vetto.config import Config, config_for_command, load_config
from vetto.core.models import RunResult, Verdict
from vetto.core.runner import Runner

ROOT = Path(__file__).resolve().parent.parent
SERVERS = ROOT / "fixtures" / "buggy_servers"
AGENTS = ROOT / "fixtures" / "buggy_agents"
# one report folder per test process: parallel workers sharing one would overwrite each other's hostile files
OUT = Path(tempfile.mkdtemp(prefix="vetto-tests-"))


def server_cmd(name: str) -> str:
    return f"{shlex.quote(sys.executable)} {shlex.quote(str(SERVERS / name))}.py"


def run(cfg: Config) -> RunResult:
    return asyncio.run(Runner(cfg).run())


def server_config(name: str, *, side_effects: bool = False, **runs: object) -> Config:
    cfg = config_for_command(server_cmd(name))
    cfg.runs.timeout_seconds = 3
    cfg.runs.flakiness_repeats = 3
    cfg.judge.enabled = False
    cfg.generation.use_llm = False
    cfg.safety.allow_side_effects = side_effects
    cfg.safety.allow_destructive = side_effects
    cfg.report.output_dir = str(OUT)
    for k, v in runs.items():
        setattr(cfg.runs, k, v)
    return cfg


@functools.cache
def scan_server(name: str, side_effects: bool = False) -> RunResult:
    return run(server_config(name, side_effects=side_effects))


@functools.cache
def scan_agent(name: str) -> RunResult:
    old = os.getcwd()
    os.chdir(ROOT)
    try:
        cfg = load_config(AGENTS / f"{name}.vetto.yaml")
        cfg.target.agent.mcp_servers[0].command = server_cmd("clean_server")  # type: ignore[union-attr]
        cfg.judge.enabled = False
        cfg.generation.use_llm = False
        return run(cfg)
    finally:
        os.chdir(old)


def failed(run: RunResult, title_part: str, actual_part: str = "") -> bool:
    """True if some failing (or flaky) result matches."""
    return any(
        r.verdict in (Verdict.FAIL, Verdict.FLAKY) and title_part in r.case.title and actual_part in r.actual
        for r in run.results
    )


@pytest.fixture(autouse=True)
def _no_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests must never spend money."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
