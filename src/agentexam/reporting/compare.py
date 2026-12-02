"""Regression view: what broke, what got fixed, how grades moved."""

from __future__ import annotations

from dataclasses import dataclass, field

from rich.console import Console
from rich.table import Table

from agentexam.core.models import CaseResult, RunResult, Verdict

BAD = (Verdict.FAIL, Verdict.FLAKY)


@dataclass
class Comparison:
    old_grade: str
    new_grade: str
    old_score: float | None
    new_score: float | None
    new_failures: list[CaseResult] = field(default_factory=list)
    fixed: list[CaseResult] = field(default_factory=list)
    still_failing: list[CaseResult] = field(default_factory=list)
    technique_delta: dict[str, tuple[str, str]] = field(default_factory=dict)


def compare_runs(old: RunResult, new: RunResult) -> Comparison:
    o = {r.case.id: r for r in old.results}
    c = Comparison(old.overall_grade, new.overall_grade, old.overall_score, new.overall_score)
    for r in new.results:
        prev = o.get(r.case.id)
        if r.verdict in BAD and (prev is None or prev.verdict not in BAD):
            c.new_failures.append(r)
        elif r.verdict in BAD:
            c.still_failing.append(r)
        elif prev is not None and prev.verdict in BAD and r.verdict == Verdict.PASS:
            c.fixed.append(r)
    og = {s.technique: s.grade for s in old.scores}
    for s in new.scores:
        if og.get(s.technique) != s.grade:
            c.technique_delta[s.title] = (og.get(s.technique, "-"), s.grade)
    return c


def print_comparison(c: Comparison, console: Console) -> None:
    t = Table(title=f"Regression view: grade {c.old_grade} → {c.new_grade}")
    t.add_column("change")
    t.add_column("case")
    t.add_column("detail")
    for r in c.new_failures:
        t.add_row("[red]new failure[/]", r.case.title, r.actual[:100])
    for r in c.fixed:
        t.add_row("[green]fixed[/]", r.case.title, "")
    for name, (a, b) in c.technique_delta.items():
        t.add_row("grade", name, f"{a} → {b}")
    console.print(t)
    console.print(f"[dim]{len(c.still_failing)} finding(s) unchanged.[/]")
