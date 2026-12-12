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
