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
EVIDENCE_STYLE = {Evidence.PROVEN: "bold", Evidence.LIKELY: "", Evidence.ADVICE: "dim"}
VERDICT_STYLE = {"READY": "bold green", "READY WITH RISKS": "bold yellow", "NOT READY": "bold red", "NO DATA": "dim"}


def bar(score: float | None, width: int = 12) -> Text:
    if score is None:
        return Text("·" * width, style="dim")
    filled = round(score / 100 * width)
    style = "green" if score >= 80 else "yellow" if score >= 60 else "red"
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
        t.add_row(s.title, bar(s.score), frac, Text(str(bad), style="red" if bad else "dim"),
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
    return Text.assemble(("Findings: ", "bold"), (f"{c['proven']} proven", "bold"), " · ", f"{c['likely']} likely",
                         " · ", (f"{c['advice']} advice", "dim"),
                         ("   (only proven critical/high findings make it NOT READY)", "dim"))


def suppressed_line(run: RunResult) -> Text:
    s = run.suppressed_findings()
    waived = sum(1 for r in s if (r.suppressed or "").startswith("waived"))
    return Text(f"Not counted: {len(s) - waived} in baseline · {waived} waived (listed in the HTML and JSON reports)",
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
    if run.cost.calls:
        s += f" · LLM cost ${run.cost.usd:.4f} ({run.cost.calls} calls)"
    dur = (run.finished_at - run.started_at).total_seconds() if run.finished_at else 0
    return s + f" · {dur:.1f}s"


def finding_block(r: CaseResult, i: int) -> Panel:
    sev = Text(f" {r.severity.value.upper()} ", style=SEV_STYLE[r.severity])
    level = Text(f" {r.evidence.value} ", style=EVIDENCE_STYLE[r.evidence]) if r.evidence else Text("")
    head = Text.assemble(sev, level, " ", (r.case.title, "bold"))
    lines = [head, Text(r.case.rationale, style="dim")]
    if r.verdict == Verdict.FLAKY and r.ci_low is not None:
        lines.append(Text(f"Pass rate {r.passes}/{r.total} (95% CI {r.ci_low:.0%}–{r.ci_high:.0%})", style="yellow"))
    lines.append(Text.assemble(("Expected: ", "bold"), r.expected))
    lines.append(Text.assemble(("Actual:   ", "bold"), r.actual))
    if r.reproduce:
        lines.append(Text.assemble(("Reproduce: ", "bold"), (r.reproduce, "green")))
    fp = f" · {r.fingerprint}" if r.fingerprint else ""
    return Panel(Group(*lines), title=f"#{i} · {r.case.technique}{fp}", title_align="left",
                 border_style=SEV_STYLE[r.severity].split()[-1] if r.severity != Severity.CRITICAL else "red")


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
            t.add_row(Text(c.severity.value, style=SEV_STYLE[c.severity]), Text(c.tool),
                      Text(c.message + (" (flaky)" if c.flaky else "")), str(c.size), Text(", ".join(c.examples)))
        console.print(t)
        console.print(Text(f"\nFindings ({len(findings)})", style="bold"))
        for i, f in enumerate(findings[:max_findings], 1):
            console.print(finding_block(f, i))
        if len(findings) > max_findings:
            console.print(Text(f"... {len(findings) - max_findings} more in the HTML/JSON report.", style="dim"))
    for note in run.notes[:8]:
        console.print(Text(f"note: {note}", style="dim"))
