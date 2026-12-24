"""A bare `python` in the server command must not start vetto's own isolated environment."""

from __future__ import annotations

import os
from pathlib import Path

from vetto.targets.mcp_conn import isolated_tool_env, resolve_interpreter


def fake_python(d: Path) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    p = d / "python"
    p.write_text("#!/bin/sh\n")
    p.chmod(0o755)
    return p


def test_isolated_env_detection(tmp_path: Path) -> None:
    tool = tmp_path / "home" / ".local" / "share" / "uv" / "tools" / "vetto"
    proj = tmp_path / "proj"
    assert isolated_tool_env(str(tool), cwd=str(proj))
    assert not isolated_tool_env(str(proj / ".venv"), cwd=str(proj))  # vetto installed in the project venv
    assert not isolated_tool_env(str(tmp_path / "some" / "venv"), cwd=str(proj))  # unknown: leave it


def test_bare_python_from_vetto_tool_env_is_replaced(tmp_path: Path) -> None:
    tool = tmp_path / ".cache" / "uv" / "archive-v0" / "abc"
    fake_python(tool / "bin")
    other = fake_python(tmp_path / "usr" / "bin")
    path = os.pathsep.join([str(tool / "bin"), str(other.parent)])
    cmd, note = resolve_interpreter("python server.py --flag 'a b'", path=path, prefix=str(tool), cwd=str(tmp_path / "p"))
    assert cmd == f"{other} server.py --flag 'a b'" and note and "isolated environment" in note


def test_left_alone_in_a_project_venv_and_for_other_commands(tmp_path: Path) -> None:
    venv = tmp_path / "proj" / ".venv"
    fake_python(venv / "bin")
    path = str(venv / "bin")
    assert resolve_interpreter("python server.py", path=path, prefix=str(venv), cwd=str(tmp_path / "proj")) == \
        ("python server.py", None)
    assert resolve_interpreter("node server.js", path=path, prefix=str(venv))[1] is None
    assert resolve_interpreter("/opt/py/bin/python server.py", path=path, prefix=str(venv))[1] is None


def test_no_other_python_gives_a_clear_note(tmp_path: Path) -> None:
    tool = tmp_path / "pipx" / "venvs" / "vetto"
    fake_python(tool / "bin")
    cmd, note = resolve_interpreter("python s.py", path=str(tool / "bin"), prefix=str(tool), cwd=str(tmp_path / "p"))
    assert cmd == "python s.py" and note and "full path" in note
