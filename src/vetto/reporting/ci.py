"""CI-facing formats: JUnit XML, SARIF 2.1.0, shields.io endpoint badge, Markdown job summary."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as _xml_escape
from xml.sax.saxutils import quoteattr as _xml_quoteattr

from vetto import __version__
from vetto.core.models import CaseResult, Evidence, RunResult, Severity, Verdict
from vetto.start import printable


# XML 1.0 forbids control characters even when escaped, and others hide or turn around text: printable() shows them as codes
def escape(text: str, entities: dict[str, str] | None = None) -> str:
    return _xml_escape(printable(text, "\n\t"), entities or {})


def quoteattr(text: str, entities: dict[str, str] | None = None) -> str:
    return _xml_quoteattr(printable(text, "\n\t"), entities or {})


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
    """Severity sets the level of a fail; a vetto note is a SARIF note."""
    if f.evidence != Evidence.FAIL:
        return "note"
    return _SARIF_LEVEL[f.severity]


def sarif_location(cfg: Any) -> str | None:
    """A file in the repository the findings can point at: the config, else the server script, else (in
    GitHub Actions) the workflow file that ran vetto, else none.

    Code scanning needs a location on every result, and pointing at a vetto.yaml that does not exist
    shows the finding on a missing file."""
    src = getattr(cfg, "_source", None) if cfg is not None else None
    cwd = Path.cwd().resolve()
    candidates: list[str] = [src] if src else []
    mcp = getattr(getattr(cfg, "target", None), "mcp", None)
    if mcp is not None and mcp.command:
        with contextlib.suppress(ValueError):  # unbalanced quotes: no script to point at
            candidates += [w for w in shlex.split(mcp.command)[1:] if not w.startswith("-")]
    for c in candidates:
        p = Path(c)
        p = (cwd / p if not p.is_absolute() else p).resolve()
        if p.is_file() and p.is_relative_to(cwd):
            return p.relative_to(cwd).as_posix()
    # GITHUB_WORKFLOW_REF = owner/repo/.github/workflows/ci.yml@refs/heads/main
    ref = os.environ.get("GITHUB_WORKFLOW_REF", "")
    if "/.github/workflows/" in ref:
        return ".github/workflows/" + ref.split("/.github/workflows/", 1)[1].split("@", 1)[0]
    return None


def sarif(run: RunResult, location: str | None = None) -> str:
    rules: dict[str, dict[str, Any]] = {}
    results = []
    for f in run.findings():
        rule_id = f"vetto/{f.case.technique}"
        rules.setdefault(rule_id, {"id": rule_id, "name": f.case.technique,
                                   "shortDescription": {"text": f"vetto {f.case.technique} finding"}})
        res: dict[str, Any] = {
            "ruleId": rule_id,
            "level": sarif_level(f),
            # "](" would start a link: a viewer shows [text](address) in a message as one
            "message": {"text": printable(f"{f.case.title}: {f.actual}\nExpected: {f.expected}\nReproduce: {f.reproduce}", "\n").replace("](", "]\\(")},
            "partialFingerprints": {"vettoFinding/v1": f.fingerprint or f.case.id},
            "properties": {"severity": f.severity.value, "evidence": f.evidence.value if f.evidence else None,
                           "technique": f.case.technique, "case_id": f.case.id, "fingerprint": f.fingerprint},
        }
        if location:
            res["locations"] = [{"physicalLocation": {"artifactLocation": {"uri": location}}}]
        results.append(res)
    doc = {"$schema": "https://json.schemastore.org/sarif-2.1.0.json", "version": "2.1.0",
           "runs": [{"tool": {"driver": {"name": "vetto", "version": __version__,
                                         "informationUri": "https://github.com/mustafasabahy/vetto",
                                         "rules": list(rules.values())}}, "results": results}]}
    return json.dumps(doc, indent=1, ensure_ascii=False)


def badge_json(run: RunResult) -> str:
    """shields.io endpoint: 'contract: passing', or how many fails there are. No letter grade."""
    from vetto.core.scoring import evidence_counts

    fails = evidence_counts(run)["fail"]
    if run.verdict == "NO DATA":
        message, color = "no data", "lightgrey"
    elif fails:
        message, color = f"{fails} failing", "red"
    else:
        message, color = "passing", "brightgreen"
    return json.dumps({"schemaVersion": 1, "label": "contract", "message": message, "color": color})


_MD_SPECIAL = re.compile(r"([\\`*_{}\[\]()#+!|~>-])")


def md(text: Any, limit: int = 200) -> str:
    """Server text as inert Markdown: one line, no HTML, no links, images or mentions, no table breaks.

    Tool names, titles and results come from the server under test, and the summary is posted on the
    job page, so a hostile server must not be able to add links, images, HTML or fake headings to it."""
    s = printable(" ".join(str(text).split()))
    if len(s) > limit:
        s = s[: limit - 1] + "…"
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    # a zero-width space keeps @name from notifying someone; a backslash or an entity does not
    return _MD_SPECIAL.sub(r"\\\1", s).replace("@", "@&#8203;")


def coverage_markdown(run: RunResult) -> list[str]:
    """The coverage table. One line per kind and reason; run.json has one row per item."""
    from vetto.core.coverage import PLURAL, groups, not_declared

    if not run.coverage:
        return []
    s = run.surface
    version = f" (MCP {md(s.protocol_version, 30)})" if s and s.protocol_version else ""
    lines = ["", f"### Coverage{version}", "", "Everything the server declares, and what this run did with it.", "",
             "| What | Status | Count | Names | Why, and what changes it |", "|---|---|---|---|---|"]
    for g in groups(run.coverage):
        lines.append(f"| {PLURAL.get(g.kind, g.kind)} | {g.status} | {len(g.names)} | {md(g.shown(20), 600)} | {md(g.why, 300)} |")
    if missing := not_declared(s):
        lines += ["", f"Not declared by the server: {', '.join(missing)}."]
    return lines


def _code(text: str) -> str:
    """A command as inert Markdown: only as many backticks as began a code span can end it."""
    ticks = "`" * (max(map(len, re.findall("`+", text)), default=0) + 1)
    return f"{ticks} {printable(text)} {ticks}"


def markdown_summary(run: RunResult) -> str:
    """Three lines for a person who reads nothing else, then the details."""
    from vetto.reporting.clusters import cluster_findings
    from vetto.reporting.first_screen import by_kind, in_three_lines, shortest, told

    lines = [f"## vetto: {run.verdict}", ""]
    for name, text in in_three_lines(run):
        lines += [f"**{name}:** {md(text, 700)}", ""]
    if suppressed := run.suppressed_findings():
        waived = sum(1 for r in suppressed if (r.suppressed or "").startswith("waived"))
        lines += [f"Not counted: {len(suppressed) - waived} in baseline · {waived} waived", ""]
    if findings := run.findings():
        kinds = by_kind(cluster_findings(findings))
        lines += ["### What vetto found", ""]
        for i, group in enumerate(kinds[:20], 1):
            what, why, fix = told(group)
            command = shortest(group[0]).reproduce
            lines.append(f"{i}. **{group[0].label}:** {md(what, 500)}")
            lines += [f"   - Why: {md(why, 500)}"] if why else []
            lines += [f"   - See it: {_code(command) if len(command) <= 600 else 'the command is long, run.json has it'}"] if command else []
            lines += [f"   - What to do: {md(fix, 500)}"] if fix else []
        lines += [f"\n{len(kinds) - 20} more in run.json."] if len(kinds) > 20 else []
        lines += ["", f"<details><summary>Every finding with its id ({len(findings)}), for a waiver</summary>", "",
                  "| Id | Level | Check | What came back |", "|---|---|---|---|"]
        lines += [f"| `{f.fingerprint}` | {f.severity.value} {f.evidence.value if f.evidence else ''} | {md(f.case.title, 120)} | {md(f.actual, 300)} |"
                  for f in findings[:100]]
        lines += ["", *([f"{len(findings) - 100} more in run.json.", ""] if len(findings) > 100 else []), "</details>"]
    if advice := [*run.usability, *filter(None, [run.list_size])]:
        lines += ["", "### Tips for AI models", "", "Suggestions. They change no result.", "", *(f"- {md(tip, 600)}" for tip in advice)]
    lines += coverage_markdown(run)
    if scores := [s for s in run.scores if s.passed + s.failed + s.flaky]:
        lines += ["", "### Checks", "", "| Technique | Checks | With a finding |", "|---|---|---|"]
        lines += [f"| {md(s.title, 60)} | {s.passed + s.failed + s.flaky} | {s.failed + s.flaky} |" for s in scores]
    return "\n".join(lines) + "\n"
