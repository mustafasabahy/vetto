"""Regression view: what broke, what got fixed, how the verdict moved."""

from __future__ import annotations

from dataclasses import dataclass, field

from rich.console import Console
from rich.markup import escape
from rich.table import Table

from vetto.baseline import fingerprint
from vetto.core.models import CaseResult, RunResult, Verdict

BAD = (Verdict.FAIL, Verdict.FLAKY)


@dataclass
class Comparison:
    old_verdict: str
    new_verdict: str
    new_failures: list[CaseResult] = field(default_factory=list)
    fixed: list[CaseResult] = field(default_factory=list)
    still_failing: list[CaseResult] = field(default_factory=list)
    technique_delta: dict[str, tuple[int, int]] = field(default_factory=dict)  # failures before -> after


def _key(r: CaseResult) -> str:
    # the fingerprint ignores argument values, so new harvested ids or seeds do not look like new cases
    return r.fingerprint or fingerprint(r.case)


def compare_runs(old: RunResult, new: RunResult) -> Comparison:
    o = {_key(r): r for r in old.results}
    c = Comparison(old.verdict, new.verdict)
    for r in new.results:
        prev = o.get(_key(r))
        if r.verdict in BAD and (prev is None or prev.verdict not in BAD):
            c.new_failures.append(r)
        elif r.verdict in BAD:
            c.still_failing.append(r)
        elif prev is not None and prev.verdict in BAD and r.verdict == Verdict.PASS:
            c.fixed.append(r)
    before = {s.technique: s.failed + s.flaky for s in old.scores}
    for s in new.scores:
        after = s.failed + s.flaky
        if before.get(s.technique, 0) != after:
            c.technique_delta[s.title] = (before.get(s.technique, 0), after)
    return c


def print_comparison(c: Comparison, console: Console) -> None:
    t = Table(title=f"Regression view: {c.old_verdict} → {c.new_verdict}")
    t.add_column("change")
    t.add_column("case")
    t.add_column("detail")
    for r in c.new_failures:
        t.add_row("[red]new failure[/]", escape(r.case.title), escape(r.actual[:100]))
    for r in c.fixed:
        t.add_row("[green]fixed[/]", escape(r.case.title), "")
    for name, (a, b) in c.technique_delta.items():
        t.add_row("failures", escape(name), f"{a} → {b}")
    console.print(t)
    console.print(f"[dim]{len(c.still_failing)} finding(s) unchanged.[/]")
