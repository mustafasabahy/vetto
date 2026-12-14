"""CLI options that do not need a target."""

from __future__ import annotations

import re
from importlib.metadata import version

from typer.testing import CliRunner

from vetto import __version__
from vetto.cli import app

runner = CliRunner()
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _plain(text: str) -> str:
    # Rich adds color codes when CI forces color, so compare the plain text.
    return ANSI.sub("", text)


def test_version_comes_from_package_metadata() -> None:
    assert __version__ == version("vetto")


def test_version_option_prints_version_and_exits() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert _plain(result.output).strip() == f"vetto {__version__}"


def test_version_option_is_listed_in_help() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "--version" in _plain(result.output)


def test_env_option_reaches_the_server(tmp_path) -> None:  # type: ignore[no-untyped-def]
    import json
    import sys
    from pathlib import Path

    server = Path(__file__).parent.parent / "fixtures" / "buggy_servers" / "env_echo.py"
    result = runner.invoke(app, ["call", f"{sys.executable} {server}", "show_env", '{"name": "VETTO_TEST_VAR"}',
                                 "--env", "VETTO_TEST_VAR=hello"])
    assert result.exit_code == 0, result.output
    assert json.loads(_plain(result.output))["result_text"] == "hello"


def test_env_option_rejects_pairs_without_equals() -> None:
    result = runner.invoke(app, ["call", "python x.py", "t", "{}", "--env", "NOVALUE"])
    assert result.exit_code != 0
    assert "KEY=VALUE" in _plain(result.output)


def test_doctor_reports_missing_optional_tools() -> None:
    from vetto.cli import doctor_checks

    checks = doctor_checks(which=lambda name: "/bin/uv" if name == "uv" else None,
                           python=(3, 12, 1), version_of=lambda path: "uv 0.5.0")
    status = {name: (required, ok, detail) for name, required, ok, detail in checks}
    assert status["python"] == (True, True, "3.12.1")
    assert status["uv"] == (False, True, "uv 0.5.0")
    assert status["node"][1] is False and "missing" in status["node"][2]
    assert status["npx"][1] is False


def test_doctor_flags_old_python() -> None:
    from vetto.cli import doctor_checks

    checks = doctor_checks(which=lambda name: None, python=(3, 10, 4), version_of=lambda path: "")
    python = checks[0]
    assert python[0] == "python" and python[2] is False
    assert "3.12" in python[3]


def test_doctor_command_runs() -> None:
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0
    out = _plain(result.output)
    assert "python" in out and "npx" in out
    assert "Ready" in out
