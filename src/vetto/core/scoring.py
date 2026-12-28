"""Counts per technique and the release verdict. No grades and no scores: see docs/oracles.md#fail-and-note."""

from __future__ import annotations

from collections import Counter, defaultdict

from vetto.core.coverage import barely, untested_tools
from vetto.core.models import CaseResult, Evidence, RunResult, Severity, TechniqueScore, Verdict
from vetto.core.technique import technique_title


def score_run(run: RunResult) -> None:
    by_tech: dict[str, list[CaseResult]] = defaultdict(list)
    for r in run.results:
        by_tech[r.case.technique].append(r)
    scores = []
    for tech, rs in by_tech.items():
        n = Counter(r.verdict for r in rs)
        s = TechniqueScore(technique=tech, title=technique_title(tech), passed=n[Verdict.PASS], failed=n[Verdict.FAIL],
                           flaky=n[Verdict.FLAKY], skipped=n[Verdict.SKIPPED], errors=n[Verdict.ERROR])
        bad = sorted([r for r in rs if r.verdict in (Verdict.FAIL, Verdict.FLAKY)], key=lambda r: -r.severity.rank)
        if bad:
            s.worst = f"[{bad[0].severity.value}] {bad[0].case.title}: {bad[0].actual[:140]}"
        scores.append(s)
    from vetto.core.technique import all_techniques

    order = {c.name: c.order for c in all_techniques()}
    run.scores = sorted(scores, key=lambda s: order.get(s.technique, 999))

    findings = run.findings()
    # NOT READY needs a fail: an observed fact, confirmed in a fresh process. Notes never block.
    blocking = sorted([f for f in findings if f.evidence == Evidence.FAIL], key=lambda f: -f.severity.rank)
    decided = [r for r in run.results if r.verdict in (Verdict.PASS, Verdict.FAIL, Verdict.FLAKY)]
    if not decided:
        run.verdict = "NO DATA"
        run.verdict_reasons = ["No tool was executed and decided. Check skipped reasons and safety settings."]
        if run.surface is not None and run.surface.unsupported:
            run.verdict_reasons = [f"Nothing was tested. {run.surface.unsupported}"]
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
    if decided and (nothing := barely(run)):  # a green word would claim something about a server nobody has seen at work
        run.verdict = "NO DATA" if run.verdict != "NOT READY" else run.verdict
        run.verdict_reasons = [nothing, *(run.verdict_reasons if findings else [])] if run.verdict == "NO DATA" else [*run.verdict_reasons, nothing]
    if decided and (left := untested_tools(run.coverage)):
        run.verdict_reasons.append(f"{left} tool(s) were not tested. The coverage table says why.")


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
