"""The Report Card, rendered in the terminal with rich."""

from __future__ import annotations

from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from vetto.core.models import CaseResult, Evidence, RunResult, Severity, Verdict

SEV_STYLE = {
    Severity.CRITICAL: "bold white on red",
    Severity.HIGH: "bold red",
    Severity.MEDIUM: "yellow",
    Severity.LOW: "cyan",
    Severity.INFO: "dim",
}
EVIDENCE_STYLE = {Evidence.FAIL: "bold red", Evidence.NOTE: "dim"}
VERDICT_STYLE = {"READY": "bold green", "READY WITH NOTES": "bold yellow", "NOT READY": "bold red", "NO DATA": "dim"}


def bar(passed: int, decided: int, width: int = 12) -> Text:
    """How many decided cases passed, drawn as a bar: a count, not a score."""
    if decided == 0:
        return Text("·" * width, style="dim")
    filled = round(passed / decided * width)
    style = "green" if passed == decided else "red"
    return Text("█" * filled, style=style) + Text("░" * (width - filled), style="dim")


def report_card(run: RunResult) -> Panel:
    t = Table(show_header=True, header_style="bold", box=None, pad_edge=False, expand=True)
    t.add_column("Technique", ratio=3, no_wrap=True)
    t.add_column("", width=12)
    t.add_column("pass", justify="right", width=7)
    t.add_column("failed", justify="right", width=6)
    t.add_column("Worst finding", ratio=6, overflow="ellipsis", no_wrap=True)
    for s in run.scores:
        decided = s.passed + s.failed + s.flaky
        if decided == 0 and s.skipped and not s.failed:
            continue
        frac = f"{s.passed}/{decided}" if decided else "-"
        bad = s.failed + s.flaky
        t.add_row(s.title, bar(s.passed, decided), frac, Text(str(bad), style="red" if bad else "dim"),
                  Text(s.worst or "✓", style="dim" if not s.worst else ""))
    target = run.target.get("target", "")
    title = Text.assemble(("vetto ", "bold"), ("Report Card", "bold magenta"), ("  ·  ", "dim"), (str(target), "cyan"))
    overall = Text.assemble(("Verdict: ", "bold"), (run.verdict, VERDICT_STYLE.get(run.verdict, "")))
    reasons = Text("\n".join(f"  • {r}" for r in run.verdict_reasons), style="dim")
    counts = _counts(run)
    parts: list[Table | Text] = [t, Text(""), overall]
    if run.findings():
        parts.append(evidence_line(run))
    if run.suppressed_findings():
        parts.append(suppressed_line(run))
    return Panel(Group(*parts, reasons, Text(""), Text(counts, style="dim")), title=title,
                 title_align="left", border_style="magenta")


def evidence_line(run: RunResult) -> Text:
    from vetto.core.scoring import evidence_counts

    c = evidence_counts(run)
    return Text.assemble(("Findings: ", "bold"), (f"{c['fail']} fail", "bold"), " · ", (f"{c['note']} note", "dim"),
                         ("   (only a fail makes it NOT READY; notes never fail a run)", "dim"))


def suppressed_line(run: RunResult) -> Text:
    s = run.suppressed_findings()
    waived = sum(1 for r in s if (r.suppressed or "").startswith("waived"))
    return Text(f"Not counted: {len(s) - waived} in baseline · {waived} waived (listed in run.json)",
                style="dim")


def _counts(run: RunResult) -> str:
    c = {v: 0 for v in Verdict}
    for r in run.results:
        c[r.verdict] += 1
    parts = [f"{c[Verdict.PASS]} passed", f"{c[Verdict.FAIL]} failed", f"{c[Verdict.FLAKY]} flaky",
             f"{c[Verdict.SKIPPED]} skipped"]
    if c[Verdict.ERROR]:
        parts.append(f"{c[Verdict.ERROR]} tool errors")
    s = " · ".join(parts)
    dur = (run.finished_at - run.started_at).total_seconds() if run.finished_at else 0
    return s + f" · {dur:.1f}s"


def finding_block(r: CaseResult, i: int) -> Panel:
    sev = Text(f" {r.severity.value.upper()} ", style=SEV_STYLE[r.severity])
    level = Text(f" {r.evidence.value} ", style=EVIDENCE_STYLE[r.evidence]) if r.evidence else Text("")
    head = Text.assemble(sev, level, " ", (r.case.title, "bold"))
    lines = [head, Text(r.case.rationale, style="dim")]
    if r.verdict == Verdict.FLAKY and r.total > 1:
        lines.append(Text(f"Passed {r.passes} of {r.total} runs", style="yellow"))
    if r.confirmed:
        lines.append(Text("Happened again in a fresh server process.", style="dim"))
    lines.append(Text.assemble(("Expected: ", "bold"), r.expected))
    lines.append(Text.assemble(("Actual:   ", "bold"), r.actual))
    if r.reproduce:
        lines.append(Text.assemble(("Reproduce: ", "bold"), (r.reproduce, "green")))
    fp = f" · {r.fingerprint}" if r.fingerprint else ""
    return Panel(Group(*lines), title=f"#{i} · {r.case.technique}{fp}", title_align="left",
                 border_style=SEV_STYLE[r.severity].split()[-1] if r.severity != Severity.CRITICAL else "red")


STATUS_STYLE = {"TESTED": "green", "SKIPPED": "yellow", "NOT SUPPORTED YET": "dim"}


def coverage_table(run: RunResult) -> Table:
    """Every declared item, grouped by what vetto did with it. All text is inert: names come from the server."""
    from vetto.core.coverage import PLURAL, groups

    s = run.surface
    version = f" · MCP {s.protocol_version}" if s and s.protocol_version else ""
    t = Table(title=f"Coverage: what this run tested and what it did not{version}", title_justify="left",
              show_lines=False, expand=True)
    t.add_column("What", no_wrap=True)
    t.add_column("Status", no_wrap=True)
    t.add_column("#", justify="right", no_wrap=True)
    t.add_column("Names", ratio=3, overflow="fold")
    t.add_column("Why, and what changes it", ratio=4, style="dim")
    for g in groups(run.coverage):
        t.add_row(Text(PLURAL.get(g.kind, g.kind)), Text(g.status, style=STATUS_STYLE[g.status]), str(len(g.names)),
                  Text(g.shown()), Text(g.why))
    return t


def print_report(run: RunResult, console: Console | None = None, max_findings: int = 12) -> None:
    console = console or Console()
    console.print(report_card(run))
    findings = run.findings()
    if findings:
        from rich.table import Table

        from vetto.reporting.clusters import cluster_findings

        clusters = cluster_findings(findings)
        t = Table(title=f"Root causes: {len(clusters)} behind {len(findings)} finding(s)",
                  title_justify="left", show_lines=False, expand=True)
        t.add_column("Sev", no_wrap=True)
        t.add_column("Tool", no_wrap=True)
        t.add_column("What goes wrong")
        t.add_column("#", justify="right")
        t.add_column("Seen with", style="dim")
        for c in clusters[:15]:
            # plain Text, not markup strings: tool names and messages come from the server under test
            t.add_row(Text(c.label, style=SEV_STYLE[c.severity] if c.outcome == "fail" else "dim"), Text(c.tool),
                      Text(c.message + (" (flaky)" if c.flaky else "")), str(c.size), Text(", ".join(c.examples)))
        console.print(t)
        console.print(Text(f"\nFindings ({len(findings)})", style="bold"))
        for i, f in enumerate(findings[:max_findings], 1):
            console.print(finding_block(f, i))
        if len(findings) > max_findings:
            console.print(Text(f"... {len(findings) - max_findings} more in run.json and summary.md.", style="dim"))
    if run.coverage:
        from vetto.core.coverage import not_declared

        console.print(coverage_table(run))
        if missing := not_declared(run.surface):
            console.print(Text(f"Not declared by the server: {', '.join(missing)}.", style="dim"))
    for note in run.notes[:8]:
        console.print(Text(f"note: {note}", style="dim"))
