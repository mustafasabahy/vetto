"""Report writers and CLI exit codes, end to end (no network)."""

from __future__ import annotations

import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from tests.conftest import ROOT, scan_server, server_cmd
from vetto.config import ReportConfig
from vetto.reporting import write_reports


def test_all_report_formats(tmp_path: Path) -> None:
    result = scan_server("buggy_calendar")
    paths = write_reports(result, None, ReportConfig(
        output_dir=str(tmp_path), formats=["json", "junit", "sarif", "badge", "markdown"]))
    assert set(paths) == {"json", "junit", "sarif", "badge", "markdown"}
    sarif = json.loads(Path(paths["sarif"]).read_text())
    assert sarif["runs"][0]["results"]
    junit = ET.parse(paths["junit"]).getroot()
    assert sum(int(s.get("failures", 0)) for s in junit) > 0
    assert json.loads(Path(paths["badge"]).read_text())["label"] == "contract"
    assert "Root causes" in Path(paths["markdown"]).read_text()


def test_cli_exit_codes(tmp_path: Path) -> None:
    base = [sys.executable, "-m", "vetto", "scan", "--timeout", "3", "--formats", "json", "-o", str(tmp_path)]
    ok = subprocess.run([*base[:4], server_cmd("clean_server"), *base[4:]], cwd=ROOT, capture_output=True)
    assert ok.returncode == 0, ok.stderr.decode()[-500:]
    bad = subprocess.run([*base[:4], server_cmd("buggy_calendar"), *base[4:]], cwd=ROOT, capture_output=True)
    assert bad.returncode == 1
    gone = subprocess.run([*base[:4], "definitely-not-a-command-xyz", *base[4:]], cwd=ROOT, capture_output=True)
    assert gone.returncode == 4
