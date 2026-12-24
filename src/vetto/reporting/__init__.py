"""Report writers: JSON, HTML, JUnit XML, SARIF, shields.io badge, Markdown."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from vetto.core.models import RunResult

if TYPE_CHECKING:
    from vetto.config import Config, ReportConfig


def write_reports(run: RunResult, cfg: Config | None, report_cfg: ReportConfig | None = None,
                  comparison: Any = None) -> dict[str, str]:
    rc = report_cfg or (cfg.report if cfg else None)
    assert rc is not None
    out = Path(rc.output_dir)
    files = [f for f in rc.formats if f != "terminal"]
    if not files:
        return {}
    out.mkdir(parents=True, exist_ok=True)
    paths: dict[str, str] = {}
    if "json" in files:
        p = out / "run.json"
        p.write_text(run.model_dump_json(indent=1))
        paths["json"] = str(p)
    if "html" in files:
        from vetto.reporting.html import render_html

        p = out / "report.html"
        p.write_text(render_html(run, comparison), encoding="utf-8")
        paths["html"] = str(p)
    if "junit" in files:
        from vetto.reporting.ci import junit_xml

        p = out / "junit.xml"
        p.write_text(junit_xml(run), encoding="utf-8")
        paths["junit"] = str(p)
    if "sarif" in files:
        from vetto.reporting.ci import sarif

        p = out / "results.sarif"
        from vetto.reporting.ci import sarif_location

        p.write_text(sarif(run, sarif_location(cfg)), encoding="utf-8")
        paths["sarif"] = str(p)
    if "badge" in files:
        from vetto.reporting.ci import badge_json

        p = out / "badge.json"
        p.write_text(badge_json(run), encoding="utf-8")
        paths["badge"] = str(p)
    if "markdown" in files:
        from vetto.reporting.ci import markdown_summary

        p = out / "summary.md"
        p.write_text(markdown_summary(run, comparison), encoding="utf-8")
        paths["markdown"] = str(p)
    return paths
