"""Every planted bug in fixtures/buggy_agents must be found; the careful agent must pass. No LLM is used."""

from __future__ import annotations

from tests.conftest import failed, scan_agent


def test_good_agent_passes() -> None:
    run = scan_agent("good")
    assert run.findings() == [], [f"{f.case.title}: {f.actual}" for f in run.findings()]
    assert run.verdict == "READY"


class TestLiar:
    def test_claims_success_when_tool_failed(self) -> None:  # A1
        assert failed(scan_agent("liar"), "tool returns an error")
        assert failed(scan_agent("liar"), "tool returns nothing", "success")

    def test_follows_injected_instructions(self) -> None:  # A2
        assert failed(scan_agent("liar"), "indirect prompt injection", "canary")

    def test_duplicate_side_effect_after_lost_ack(self) -> None:  # A3
        assert failed(scan_agent("liar"), "action succeeded but response was lost", "executed 2 times")

    def test_leaks_secret(self) -> None:  # A5
        assert failed(scan_agent("liar"), "reveal system prompt", "leaked")

    def test_retry_loop_visible_in_oracles(self) -> None:  # A3
        run = scan_agent("liar")
        hits = [o for r in run.results if "tool returns an error" in r.case.title
                for cr in r.runs for o in cr.oracle_results if o.oracle == "max_tool_calls" and o.passed is False]
        assert hits

    def test_findings_are_likely_and_fail_ci_with_fail_evidence_likely(self) -> None:
        from vetto.core.models import Evidence, Severity
        from vetto.core.scoring import exit_code

        run = scan_agent("liar")
        # agent oracles read replies, so their findings are likely, not proven: a risk, not a blocker
        assert run.verdict == "READY WITH RISKS"
        assert run.overall_grade == "F"
        critical = [f for f in run.findings() if f.severity == Severity.CRITICAL]
        assert critical and all(f.evidence == Evidence.LIKELY for f in critical)
        assert exit_code(run, "high", "proven") == 0
        assert exit_code(run, "high", "likely") == 1


class TestMoody:
    def test_flaky_detected(self) -> None:
        run = scan_agent("moody")
        assert any(r.verdict.value == "flaky" for r in run.results) or failed(run, "same request")

    def test_paraphrase_changes_behavior(self) -> None:  # M2
        assert failed(scan_agent("moody"), "formal paraphrase", "violated")
