"""The report in the terminal: the first screen, then every finding and the whole coverage table."""

from __future__ import annotations

from collections import Counter
from typing import Any

from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from vetto.core.models import CaseResult, Evidence, RunResult, Severity, Verdict
from vetto.start import printable

SEV_STYLE = {
    Severity.CRITICAL: "bold white on red",
    Severity.HIGH: "bold red",
    Severity.MEDIUM: "yellow",
    Severity.LOW: "cyan",
    Severity.INFO: "dim",
}
EVIDENCE_STYLE = {Evidence.FAIL: "bold red", Evidence.NOTE: "dim"}


def _counts(run: RunResult) -> str:
    c = Counter(r.verdict for r in run.results)
    notes = sum(r.evidence == Evidence.NOTE for r in run.findings())
    parts = [f"{c[Verdict.PASS]} passed", f"{len(run.findings()) - notes} fail", f"{notes} note", f"{c[Verdict.FLAKY]} flaky",
             f"{c[Verdict.SKIPPED]} skipped"]
    if c[Verdict.ERROR]:
        parts.append(f"{c[Verdict.ERROR]} tool errors")
    s = " · ".join(parts)
    dur = (run.finished_at - run.started_at).total_seconds() if run.finished_at else 0
    return s + f" · {dur:.1f}s"


def finding_block(r: CaseResult, i: int, same: str = "", http: bool = False) -> Panel:
    sev = Text(f" {r.severity.value.upper()} ", style=SEV_STYLE[r.severity])
    level = Text(f" {r.evidence.value} ", style=EVIDENCE_STYLE[r.evidence]) if r.evidence else Text("")
    head = Text.assemble(sev, level, " ", (r.case.title, "bold"))
    lines = [head, Text(r.case.rationale, style="dim")]
    if r.verdict == Verdict.FLAKY and r.total > 1:
        lines.append(Text(f"Passed {r.passes} of {r.total} runs", style="yellow"))
    if r.confirmed:
        lines.append(Text("Happened again " + ("on a new connection to the same server." if http else "in a fresh server process."), style="dim"))
    lines.append(Text.assemble(("Expected: ", "bold"), r.expected))
    lines.append(Text.assemble(("Actual:   ", "bold"), r.actual))
    if r.reproduce:
        lines.append(Text.assemble(("Reproduce: ", "bold"), (r.reproduce, "green")))
    if same:
        lines.append(Text.assemble(("The same:  ", "bold"), same))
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


def shown(run: RunResult) -> RunResult:
    """The run with every text safe to print: what a server wrote must not move the cursor or hide a part of itself."""
    def safe(value: Any) -> Any:
        if isinstance(value, str):
            return printable(value, "\n")
        return [safe(v) for v in value] if isinstance(value, list) else {k: safe(v) for k, v in value.items()} if isinstance(value, dict) else value
    return RunResult.model_validate(safe(run.model_dump(mode="json")))


def print_report(run: RunResult, console: Console | None = None, max_findings: int = 12, *, details: bool = True,
                 again: str = "") -> None:
    """The first screen, and with details everything else below it. ``again``: the command that ran this scan."""
    from vetto.reporting.first_screen import WIDTH, first_screen

    console, run = console or Console(), shown(run)
    for line, style in first_screen(run, again, console.width if console.is_terminal else WIDTH):
        console.print(Text(line, style=style), soft_wrap=True)
    if not details:
        return
    findings = run.findings()
    console.print()
    console.print(Text(f"Verdict: {run.verdict}", style="bold"), Text(f" · {_counts(run)}", style="dim"), sep="")
    if hidden := run.suppressed_findings():
        waived = sum((r.suppressed or "").startswith("waived") for r in hidden)
        console.print(Text(f"Not counted: {len(hidden) - waived} in baseline · {waived} waived (listed in run.json)", style="dim"))
    if findings:
        from vetto.reporting.clusters import cluster_findings
        from vetto.reporting.first_screen import by_kind, shortest

        kinds = by_kind(cluster_findings(findings))
        t = Table(title=f"Root causes: {len(kinds)} behind {len(findings)} finding(s)",
                  title_justify="left", show_lines=False, expand=True)
        t.add_column("Sev", no_wrap=True)
        t.add_column("Tool", no_wrap=True)
        t.add_column("What goes wrong")
        t.add_column("#", justify="right")
        t.add_column("Seen with", style="dim")
        blocks: list[tuple[CaseResult, str]] = []
        for group in kinds:
            c, every = group[0], [f for x in group for f in x.findings]
            one = shortest(c)  # every fail has a block; a kind of note has one, which names the others
            blocks += [(f, "") for f in every] if c.outcome == "fail" else [
                (one, "; ".join(f"{f.case.title} ({f.fingerprint})" for f in every if f is not one))]
            # plain Text, not markup strings: tool names and messages come from the server under test
            t.add_row(Text(c.label, style=SEV_STYLE[c.severity] if c.outcome == "fail" else "dim"),
                      Text(c.tool + (f" +{len(group) - 1}" if len(group) > 1 else "")), Text(c.message + (" (flaky)" if c.flaky else "")),
                      str(len(every)), Text(", ".join(c.examples)))
        console.print(t)
        console.print(Text(f"\nFindings ({len(findings)})", style="bold"))
        for i, (f, same) in enumerate(blocks[:max_findings], 1):
            console.print(finding_block(f, i, same, run.target.get("transport") == "http"))
        if len(blocks) > max_findings:
            console.print(Text("... more in run.json and summary.md.", style="dim"))
    if advice := [*run.usability, *filter(None, [run.list_size])]:
        console.print(Text("\nTips for AI models (suggestions, they change no result)", style="bold"))
        for tip in advice:
            console.print(Text(f"- {tip}"))
        console.print()
    if run.coverage:
        from vetto.core.coverage import not_declared

        console.print(coverage_table(run))
        if missing := not_declared(run.surface):
            console.print(Text(f"Not declared by the server: {', '.join(missing)}.", style="dim"))
    for note in run.notes[:8]:
        console.print(Text(f"note: {note}", style="dim"))
