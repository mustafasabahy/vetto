"""Statistics, grades and the release verdict."""

from __future__ import annotations

import math
from collections import defaultdict

from vetto.core.models import CaseResult, Evidence, RunResult, Severity, TechniqueScore, Verdict
from vetto.core.technique import technique_title


def wilson(passes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval for a pass rate. Honest for small n (unlike the normal approximation)."""
    if n == 0:
        return 0.0, 1.0
    p = passes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def grade(score: float | None) -> str:
    if score is None:
        return "-"
    for g, cut in (("A", 90), ("B", 80), ("C", 70), ("D", 60)):
        if score >= cut:
            return g
    return "F"


_ORDER = "ABCDF"


def _cap(g: str, results: list[CaseResult]) -> str:
    """A critical finding caps the grade at D, a high finding at C. A grade must never look better than the risk."""
    if g not in _ORDER:
        return g
    worst = max((r.severity.rank for r in results if r.verdict in (Verdict.FAIL, Verdict.FLAKY)), default=0)
    cap = "D" if worst >= Severity.CRITICAL.rank else "C" if worst >= Severity.HIGH.rank else "A"
    return max(g, cap, key=_ORDER.index)


def _weighted(results: list[CaseResult]) -> float | None:
    num = den = 0.0
    for r in results:
        if r.verdict in (Verdict.SKIPPED, Verdict.ERROR):
            continue
        w = max(r.case.severity.weight, 1)
        den += w
        if r.verdict == Verdict.PASS:
            num += w
        elif r.verdict == Verdict.FLAKY:
            num += w * (r.passes / r.total if r.total else 0.5)
    return None if den == 0 else round(100 * num / den, 1)


def score_run(run: RunResult) -> None:
    by_tech: dict[str, list[CaseResult]] = defaultdict(list)
    for r in run.results:
        by_tech[r.case.technique].append(r)
    scores = []
    for tech, rs in by_tech.items():
        s = TechniqueScore(technique=tech, title=technique_title(tech))
        for r in rs:
            if r.verdict == Verdict.PASS:
                s.passed += 1
            elif r.verdict == Verdict.FAIL:
                s.failed += 1
            elif r.verdict == Verdict.FLAKY:
                s.flaky += 1
            elif r.verdict == Verdict.SKIPPED:
                s.skipped += 1
            else:
                s.errors += 1
        s.score = _weighted(rs)
        s.grade = grade(s.score)
        s.grade = _cap(s.grade, rs)
        bad = sorted([r for r in rs if r.verdict in (Verdict.FAIL, Verdict.FLAKY)], key=lambda r: -r.severity.rank)
        if bad:
            s.worst = f"[{bad[0].severity.value}] {bad[0].case.title}: {bad[0].actual[:140]}"
        scores.append(s)
    from vetto.core.technique import all_techniques

    order = {c.name: c.order for c in all_techniques()}
    run.scores = sorted(scores, key=lambda s: order.get(s.technique, 999))

    # contract review reads descriptions, it does not execute anything: it informs, it does not grade
    executed = [r for r in run.results if not r.case.meta.get("static")]
    run.overall_score = _weighted(executed)
    run.overall_grade = grade(run.overall_score)
    # the release verdict follows what the tools did; contract review findings are still reported
    findings = [f for f in run.findings() if not f.case.meta.get("static")]
    # NOT READY needs a proven critical or high failure; a likely one is a risk to look at
    blocking = [f for f in findings if f.verdict == Verdict.FAIL and f.evidence == Evidence.PROVEN]
    crit = [f for f in blocking if f.severity == Severity.CRITICAL]
    high = [f for f in blocking if f.severity == Severity.HIGH]
    run.overall_grade = _cap(run.overall_grade, executed)
    decided = [r for r in executed if r.verdict in (Verdict.PASS, Verdict.FAIL, Verdict.FLAKY)]
    if not decided:
        run.verdict = "NO DATA"
        run.overall_grade = "-"
        run.verdict_reasons = ["No tool was executed and decided. Check skipped reasons and safety settings."]
    elif crit or high:
        run.verdict = "NOT READY"
        run.verdict_reasons = [_reason(f) for f in (crit + high)[:3]]
    elif findings:
        run.verdict = "READY WITH RISKS"
        ranked = sorted(findings, key=lambda f: (-f.severity.rank, -(f.evidence.rank if f.evidence else 0)))
        run.verdict_reasons = [_reason(f) for f in ranked[:3]]
    else:
        run.verdict = "READY"
        run.verdict_reasons = [f"All {len(decided)} decided tests passed."]


def _reason(f: CaseResult) -> str:
    level = f" {f.evidence.value}" if f.evidence else ""
    return f"[{f.severity.value}{level}] {f.case.title}: {f.actual[:120]}"


def evidence_counts(run: RunResult) -> dict[str, int]:
    counts = {e.value: 0 for e in Evidence}
    for f in run.findings():
        if f.evidence:
            counts[f.evidence.value] += 1
    return counts


def exit_code(run: RunResult, fail_on: str, fail_evidence: str = "proven") -> int:
    """1 when a finding is at least as severe as fail_on and at least as well evidenced as fail_evidence."""
    if fail_on == "never":
        return 0
    threshold = Severity(fail_on).rank
    floor = Evidence(fail_evidence).rank
    return 1 if any(f.severity.rank >= threshold and (f.evidence.rank if f.evidence else 0) >= floor
                    for f in run.findings()) else 0
