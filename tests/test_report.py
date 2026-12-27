"""The report for a person who is no expert: three lines at the top, and one line for all notes of the same kind."""

from __future__ import annotations

import io
import re

import pytest
from rich.console import Console

from tests.conftest import scan_server
from vetto.core.models import CaseResult, Evidence, RunResult
from vetto.reporting.ci import _code, markdown_summary
from vetto.reporting.clusters import cluster_findings
from vetto.reporting.first_screen import by_kind, first_screen, told
from vetto.reporting.terminal import print_report


def top(run: RunResult) -> dict[str, str]:
    lines = [x for x in markdown_summary(run).replace("\\", "").splitlines() if x]
    return dict(re.fullmatch(r"\*\*(.+?):\*\* (.+)", x).groups() for x in lines[1:4])  # type: ignore[union-attr, misc]


def full_report(run: RunResult) -> str:
    out = io.StringIO()
    print_report(run, Console(file=out, width=300), max_findings=200)
    return out.getvalue()


@pytest.mark.parametrize(("server", "second", "found", "first", "tested"), [
    ("buggy_calendar", "Fix first", "vetto found 3 problems", "What to do: ", "tools 2 of 2, with "),
    ("shop", "Look at first", "Nothing broke. vetto noted 1 thing you", "add accepts text in place of a number (a, b)", "tools 3 of 3, with "),
    ("everyday", "Do first", "could not really test this server", "2 tools may work with a real 'path': add --example path=", "tools 2 of 2, with "),
    ("clean_server", "Do first", "no problems in what it checked", "nothing has to be fixed", "2 tools were not tested, because they may write. On a test account: add --sandbox account"),
])
def test_three_lines_say_what_was_found_what_to_do_and_how_much_was_tested(server: str, second: str, found: str, first: str, tested: str) -> None:
    said = top(scan_server(server))
    assert list(said) == ["Found", second, "Tested"], said
    assert found in said["Found"] and first in said[second] and tested in said["Tested"], said


def many(field_count: int) -> RunResult:
    """One tool that takes text for each of its numbers, and one that takes null."""
    run = scan_server("shop").model_copy(deep=True)
    note = next(f for f in run.findings() if f.case.meta["field"] == "a")
    run.results = []
    for i in range(field_count):
        for label in ("numeric string ('7')", "null"):
            f = note.model_copy(deep=True)
            f.case.meta |= {"field": f"n{i}", "probe": label}
            f.case.title, f.fingerprint = f"add · n{i}: {label}", f"vf-{label[:2]}{i:010}"
            f.actual = f"'add' accepts input its own schema forbids (lenient: {label}). Response: '12'"
            run.results.append(f)
    return run


def test_twenty_notes_of_one_kind_are_one_line() -> None:
    run = many(20)
    kinds = by_kind(cluster_findings(run.findings()))
    assert [told(k)[0] for k in kinds] == ["add accepts null for a field that may be left out (n0, n10, n11, n12 and 16 more)",
                                           "add accepts text in place of a number (n0, n10, n11, n12 and 16 more)"]
    assert "vetto noted 2 things" in " ".join(line for line, _ in first_screen(run))
    summary = markdown_summary(run)
    assert len(re.findall(r"^\d+\. ", summary, re.M)) == 2 and "Every finding with its id (40)" in summary
    assert all(f"`{f.fingerprint}`" in summary for f in run.findings()), "each id is still there, for a waiver"
    shown = full_report(run)
    assert shown.count("Reproduce:") == 2 and all(f.fingerprint in shown for f in run.findings())


def test_a_fail_is_never_folded_into_another_one() -> None:
    run = scan_server("buggy_calendar")
    fails = [f for f in run.findings() if f.evidence == Evidence.FAIL]
    assert len(fails) > 3 and all(f.fingerprint in full_report(run) for f in fails)


def test_a_refusal_is_quoted() -> None:
    """ "Refuses input its own schema allows" alone leaves the author guessing: the server said why."""
    run = scan_server("buggy_slots")
    kinds = [k for k in by_kind(cluster_findings(run.findings())) if k[0].oracle == "accepts_valid"]
    assert kinds and all(re.search(r'gets an error: ".+"$', told(k)[1]) for k in kinds), [told(k) for k in kinds]


def test_the_wrong_error_code_of_an_sdk_is_not_blamed_on_the_author() -> None:
    text = " ".join(" ".join(line for line, _ in first_screen(scan_server("tutorial_server"))).split())
    assert "the prompt summarize without a required argument gets the wrong error code" in text
    assert "The same in a prompt that does not exist" in text and "update the SDK" in text and "vetto_nonexistent" not in text


@pytest.mark.parametrize("command", ["vetto call 'x' t '{}'", "vetto call 'x' `t` '{\"a\": \"``` ![x](http://e)\"}'", "a\n\n## Fake"])
def test_a_command_cannot_leave_its_code_span(command: str) -> None:
    text = _code(command)
    ticks = re.match("`+", text)[0]  # type: ignore[index]
    assert text.endswith(ticks) and ticks not in re.findall("`+", text)[1:-1] and "\n" not in text


def test_old_reports_can_still_be_shown() -> None:
    """A run.json that vetto 0.2 wrote knows no surface and no coverage."""
    old = scan_server("shop").model_dump(mode="json")
    for key in ("surface", "coverage", "usability", "list_size"):
        del old[key]
    run = RunResult.model_validate(old)
    assert isinstance(run.results[0], CaseResult) and top(run)["Tested"].startswith("nothing the server offers, with ")
    assert "What was checked" in full_report(run)
