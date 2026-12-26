"""Error messages for a vetto.yaml that is not valid YAML or does not match the schema."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from vetto.cli import EXIT_CONFIG, app
from vetto.config import ConfigError, load_config

ANSI = re.compile(r"\x1b\[[0-9;]*m")
VALID = "target:\n  kind: mcp_server\n  mcp:\n    command: python server.py\n"


def _write(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "vetto.yaml"
    p.write_text(text)
    return p


def _error(path: Path) -> str:
    with pytest.raises(ConfigError) as info:
        load_config(path)
    return str(info.value)


def test_valid_config_loads(tmp_path: Path) -> None:
    cfg = load_config(_write(tmp_path, VALID))
    assert cfg.target.mcp is not None
    assert cfg.target.mcp.command == "python server.py"


def test_missing_file(tmp_path: Path) -> None:
    assert "Config file not found" in _error(tmp_path / "nope.yaml")


def test_directory_is_not_a_config(tmp_path: Path) -> None:
    assert "is not a file" in _error(tmp_path)


def test_invalid_yaml_names_line_and_column(tmp_path: Path) -> None:
    msg = _error(_write(tmp_path, "target:\n  kind: mcp_server\n   mcp: [oops\n"))
    assert msg.startswith(f"Invalid YAML in {tmp_path / 'vetto.yaml'}: line ")
    assert re.search(r"line \d+, column \d+: ", msg)


def test_empty_file_says_what_is_needed(tmp_path: Path) -> None:
    msg = _error(_write(tmp_path, "# only a comment\n"))
    assert "is empty" in msg and "target" in msg and "vetto init" in msg


def test_top_level_list_is_rejected(tmp_path: Path) -> None:
    assert "must be a mapping" in _error(_write(tmp_path, "- target\n- kind\n"))


def test_unknown_field_shows_its_path(tmp_path: Path) -> None:
    msg = _error(_write(tmp_path, VALID + "runs:\n  repeets: 3\n"))
    assert "1 problem:" in msg
    assert "  line 6, runs.repeets: unknown field (check the spelling)" in msg


def test_every_problem_is_listed_with_its_path(tmp_path: Path) -> None:
    text = VALID + "runs:\n  seed: not-a-number\ntechniques: [boundary, 7]\n"
    msg = _error(_write(tmp_path, text.replace("mcp_server", "spaceship")))
    assert "problems:" in msg
    assert "  line 2, target.kind: " in msg
    assert "  line 6, runs.seed: " in msg
    assert "  line 7, techniques[1]: " in msg


def test_missing_required_section(tmp_path: Path) -> None:
    msg = _error(_write(tmp_path, "runs:\n  seed: 1\n"))
    assert "  target: Field required" in msg


def test_input_values_are_not_echoed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # After ${VAR} interpolation a bad value can be a secret, so it must not appear in the error.
    monkeypatch.setenv("VETTO_TEST_SECRET", "sk-do-not-print-me-123456")
    msg = _error(_write(tmp_path, VALID + "runs:\n  seed: ${VETTO_TEST_SECRET}\n"))
    assert "runs.seed" in msg
    assert "sk-do-not-print-me" not in msg


def test_cli_prints_config_error_and_exits_with_config_code(tmp_path: Path) -> None:
    path = _write(tmp_path, VALID + "runs:\n  repeets: 3\n")
    result = CliRunner().invoke(app, ["scan", "--config", str(path)])
    out = ANSI.sub("", result.output)
    assert result.exit_code == EXIT_CONFIG
    assert "Config error:" in out
    assert "runs.repeets: unknown field" in out
