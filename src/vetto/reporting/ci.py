"""CI-facing formats: JUnit XML, SARIF 2.1.0, shields.io endpoint badge, Markdown job summary."""

from __future__ import annotations

import json
from typing import Any
from xml.sax.saxutils import escape, quoteattr

from vetto import __version__
from vetto.core.models import CaseResult, Evidence, RunResult, Severity, Verdict

_SARIF_LEVEL = {Severity.CRITICAL: "error", Severity.HIGH: "error", Severity.MEDIUM: "warning",
                Severity.LOW: "note", Severity.INFO: "note"}


def junit_xml(run: RunResult) -> str:
    by: dict[str, list[Any]] = {}
    for r in run.results:
        by.setdefault(r.case.technique, []).append(r)
    suites = []
    for tech, rs in by.items():
        fails = sum(1 for r in rs if r.verdict in (Verdict.FAIL, Verdict.FLAKY))
        skips = sum(1 for r in rs if r.verdict == Verdict.SKIPPED)
        errs = sum(1 for r in rs if r.verdict == Verdict.ERROR)
        cases = []
        for r in rs:
            body = ""
            if r.verdict in (Verdict.FAIL, Verdict.FLAKY):
                msg = f"[{r.severity.value}{' ' + r.evidence.value if r.evidence else ''}] {r.actual}"
                body = f"<failure message={quoteattr(msg[:500])} type={quoteattr(r.severity.value)}>" \
                       f"{escape(r.case.rationale)}\nExpected: {escape(r.expected)}\nActual: {escape(r.actual)}\n" \
                       f"Reproduce: {escape(r.reproduce)}</failure>"
            elif r.verdict == Verdict.SKIPPED:
                body = f"<skipped message={quoteattr((r.skip_reason or '')[:300])}/>"
            elif r.verdict == Verdict.ERROR:
                body = f"<error message={quoteattr(r.actual[:300])}/>"
            cases.append(f'    <testcase classname={quoteattr("vetto." + tech)} name={quoteattr(r.case.title)}>{body}</testcase>')
        suites.append(f'  <testsuite name={quoteattr(tech)} tests="{len(rs)}" failures="{fails}" skipped="{skips}" errors="{errs}">\n'
                      + "\n".join(cases) + "\n  </testsuite>")
    return '<?xml version="1.0" encoding="UTF-8"?>\n<testsuites name="vetto">\n' + "\n".join(suites) + "\n</testsuites>\n"


def sarif_level(f: CaseResult) -> str:
    """Severity sets the level; a likely finding is at most a warning and advice is a note."""
    level = _SARIF_LEVEL[f.severity]
    if f.evidence == Evidence.ADVICE:
        return "note"
    if f.evidence != Evidence.PROVEN and level == "error":
        return "warning"
    return level


def sarif(run: RunResult) -> str:
    rules: dict[str, dict[str, Any]] = {}
    results = []
    for f in run.findings():
        rule_id = f"vetto/{f.case.technique}"
        rules.setdefault(rule_id, {"id": rule_id, "name": f.case.technique,
                                   "shortDescription": {"text": f"vetto {f.case.technique} finding"}})
        results.append({
            "ruleId": rule_id,
            "level": sarif_level(f),
            "message": {"text": f"{f.case.title}: {f.actual}\nExpected: {f.expected}\nReproduce: {f.reproduce}"},
            "properties": {"severity": f.severity.value, "evidence": f.evidence.value if f.evidence else None,
                           "technique": f.case.technique, "case_id": f.case.id},
            "locations": [{"physicalLocation": {"artifactLocation": {"uri": "vetto.yaml"}}}],
        })
    doc = {"$schema": "https://json.schemastore.org/sarif-2.1.0.json", "version": "2.1.0",
           "runs": [{"tool": {"driver": {"name": "vetto", "version": __version__,
                                         "informationUri": "https://github.com/mustafasabahy/vetto",
                                         "rules": list(rules.values())}}, "results": results}]}
    return json.dumps(doc, indent=1, ensure_ascii=False)


def badge_json(run: RunResult) -> str:
    color = {"A": "brightgreen", "B": "green", "C": "yellow", "D": "orange", "F": "red"}.get(run.overall_grade, "lightgrey")
    return json.dumps({"schemaVersion": 1, "label": "QA exam", "message": f"grade {run.overall_grade}", "color": color})


def markdown_summary(run: RunResult, comparison: Any = None) -> str:
    from vetto.core.scoring import evidence_counts

    lines = [f"## vetto Report Card: **{run.overall_grade}** · {run.verdict}", ""]
    if run.findings():
        ev = evidence_counts(run)
        lines += [f"Findings: **{ev['proven']} proven** · {ev['likely']} likely · {ev['advice']} advice", ""]
    lines += ["| Technique | Pass | Grade | Worst finding |", "|---|---|---|---|"]
    for s in run.scores:
        decided = s.passed + s.failed + s.flaky
        if not decided:
            continue
        lines.append(f"| {s.title} | {s.passed}/{decided} | {s.grade} | {(s.worst or '✓').replace('|', '/')[:120]} |")
    findings = run.findings()
    if findings:
        from vetto.reporting.clusters import cluster_findings

        clusters = cluster_findings(findings)
        lines += ["", f"### Root causes ({len(clusters)} behind {len(findings)} findings)", "",
                  "| Severity | Tool | What goes wrong | Findings |", "|---|---|---|---|"]
        for c in clusters[:15]:
            lines.append(f"| {c.severity.value} | `{c.tool}` | {c.message.replace('|', '/')} | {c.size} |")
        lines += ["", f"### Findings ({len(findings)})", ""]
        for f in findings[:20]:
            level = f" {f.evidence.value}" if f.evidence else ""
            lines.append(f"- **[{f.severity.value}{level}]** {f.case.title}: {f.actual[:200]}")
    if comparison is not None:
        lines += ["", "### Compared with previous run", "",
                  f"- New failures: {len(comparison.new_failures)}", f"- Fixed: {len(comparison.fixed)}",
                  f"- Grade: {comparison.old_grade} → {comparison.new_grade}"]
    return "\n".join(lines) + "\n"
