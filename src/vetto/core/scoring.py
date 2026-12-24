"""Statistics and the release verdict. There are no letter grades: see docs/oracles.md#fail-and-note."""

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
        bad = sorted([r for r in rs if r.verdict in (Verdict.FAIL, Verdict.FLAKY)], key=lambda r: -r.severity.rank)
        if bad:
            s.worst = f"[{bad[0].severity.value}] {bad[0].case.title}: {bad[0].actual[:140]}"
        scores.append(s)
    from vetto.core.technique import all_techniques

    order = {c.name: c.order for c in all_techniques()}
    run.scores = sorted(scores, key=lambda s: order.get(s.technique, 999))

    run.overall_score = _weighted(run.results)
    findings = run.findings()
    # NOT READY needs a fail: an observed fact, confirmed in a fresh process. Notes never block.
    blocking = sorted([f for f in findings if f.evidence == Evidence.FAIL], key=lambda f: -f.severity.rank)
    decided = [r for r in run.results if r.verdict in (Verdict.PASS, Verdict.FAIL, Verdict.FLAKY)]
    if not decided:
        run.verdict = "NO DATA"
        run.verdict_reasons = ["No tool was executed and decided. Check skipped reasons and safety settings."]
    elif blocking:
        run.verdict = "NOT READY"
        run.verdict_reasons = [_reason(f) for f in blocking[:3]]
    elif findings:
        run.verdict = "READY WITH NOTES"
        ranked = sorted(findings, key=lambda f: -f.severity.rank)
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


def exit_code(run: RunResult, fail_on: str = "low") -> int:
    """1 when a fail (not a note) is at least as severe as fail_on."""
    if fail_on == "never":
        return 0
    threshold = Severity(fail_on).rank
    return 1 if any(f.severity.rank >= threshold and f.evidence == Evidence.FAIL for f in run.findings()) else 0
