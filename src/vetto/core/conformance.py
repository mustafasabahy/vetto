"""Test cases and results that come from the surface and from the answers seen, not from a generated call.

- every list is answered and ends (always checked)
- tool definitions follow the specification
- tool results are well formed: one result per tool over all its calls, so one bug is one finding
- from 2026-07-28 on, two connections see the same tools in the same order

Titles are part of a finding's id in vetto.lock.json. Do not reword them.
"""

from __future__ import annotations

import json
import shlex
from typing import Any

from vetto.core.models import (
    CaseResult,
    CaseRun,
    Evidence,
    Expectation,
    Observation,
    OracleRef,
    OracleResult,
    Severity,
    Surface,
    TargetKind,
    TestCase,
    ToolCall,
    ToolSpec,
    Verdict,
)
from vetto.core.surface import LISTS
from vetto.core.toolspec import Seen
from vetto.rules import RULES, applies, cite


def _case(title: str, rationale: str, oracle: str, params: dict[str, Any], **meta: Any) -> TestCase:
    return TestCase(technique="protocol", title=title, rationale=rationale, target_kind=TargetKind.MCP_SERVER, calls=[],
                    oracles=[OracleRef(name=oracle, params=params)], tags=["spec"], meta={"inspect": True, **meta})


def list_cases(surface: Surface) -> list[TestCase]:
    """One case per list that was asked for. Its verdict decides the list's row in the coverage table."""
    return [_case(f"{m} · answers and ends", "Clients read a list page by page until the server sends no cursor.",
                  "list_answers", {"method": m}, list=m) for m in LISTS if m in surface.lists]


def definition_cases(surface: Surface) -> list[TestCase]:
    v = surface.protocol_version
    names = surface.tool_names
    if not names:
        return []
    out = []
    if applies("CAP-TOOLS-001", v):
        out.append(_case("the tools capability is declared", "Clients read the capabilities to know what to ask for.",
                         "spec_rule", {"check": "capability", "rule": "CAP-TOOLS-001"}))
    if applies("TOOLS-NAME-003", v):
        out.append(_case("tool names are unique", "A tool is called by its name alone.",
                         "spec_rule", {"check": "unique", "rule": "TOOLS-NAME-003"}))
    declared = {str(t.get("name", "")): t for t in reversed(surface.raw_tools)}
    for name in dict.fromkeys(names):
        if applies("TOOLS-NAME-002", v):
            out.append(_case(f"{name} · name follows the naming rules",
                             "Clients put tool names in prompts, headers and model APIs that accept few characters.",
                             "spec_rule", {"check": "names", "rule": "TOOLS-NAME-002", "tool": name}, tool=name))
        out.append(_case(f"{name} · inputSchema is a valid JSON Schema",
                         "The schema tells a client what to send, and vetto what to test.",
                         "spec_rule", {"check": "input_schema", "rule": "TOOLS-SCHEMA-001", "tool": name}, tool=name))
        if declared[name].get("outputSchema") is not None:
            out.append(_case(f"{name} · outputSchema is a valid JSON Schema",
                             "Clients check structured results against it.",
                             "spec_rule", {"check": "output_schema", "rule": "SCHEMA-VALID-001", "tool": name}, tool=name))
    return out


def output_cases(tools: list[ToolSpec], planned: list[TestCase]) -> list[TestCase]:
    """A plain valid call for each tool with an outputSchema whose result no planned case compares with it: a tool
    without arguments has no boundary or class to test, but its result still has to match."""
    from vetto.schema.analysis import tool_probes
    from vetto.techniques._common import refs

    compared = {c.tool for case in planned if any(o.name == "schema_conformance" for o in case.oracles)
                for c in case.calls or []}
    out = []
    for t in tools:
        if t.output_schema and t.name not in compared and (tp := tool_probes(t.input_schema, t.name)).base_confident:
            out.append(TestCase(
                technique="protocol", title=f"{t.name} · valid call returns what outputSchema declares",
                rationale="Clients read structuredContent by the declared schema.", target_kind=TargetKind.MCP_SERVER,
                calls=[ToolCall(tool=t.name, arguments=tp.base_args, expect=Expectation.ACCEPT)],
                oracles=refs("no_crash", "no_unhandled_exception", "schema_conformance"), tags=["spec"]))
    return out


def _result(title: str, rationale: str, expected: str, problem: str | None, *, rule: str | None = None, version: str = "",
            severity: Severity = Severity.LOW, reproduce: str = "", **meta: Any) -> CaseResult:
    """A decided result. Every problem reported this way is a note."""
    case = TestCase(technique="protocol", title=title, rationale=rationale, target_kind=TargetKind.MCP_SERVER, calls=[],
                    severity=severity, tags=["spec"], meta=meta)
    res = CaseResult(case=case, verdict=Verdict.PASS, severity=severity, passes=1, total=1, expected=expected)
    if problem is None:
        return res
    quote = cite(rule, version) if rule else ""
    res.verdict, res.passes, res.evidence, res.reproduce = Verdict.FAIL, 0, Evidence.NOTE, reproduce
    res.actual = f"{problem}." + (f" {quote}" if quote else "")
    res.runs = [CaseRun(passed=False, observation=Observation(), oracle_results=[OracleResult(
        oracle="result_shape", passed=False, reason=res.actual, severity=severity, level=Evidence.NOTE,
        evidence={"rule": rule, "spec": RULES[rule].url(version)} if rule and quote else {})])]
    return res


def result_checks(seen: dict[str, Seen], surface: Surface, target: str) -> list[CaseResult]:
    """One decided result per tool that answered, from everything it answered during the scan."""
    v = surface.protocol_version
    known = set(surface.tool_names)

    def call(tool: str, args: dict[str, Any]) -> str:
        return f"vetto call {shlex.quote(target)} {shlex.quote(tool)} {shlex.quote(json.dumps(args, ensure_ascii=False))}"

    out = []
    for tool, s in seen.items():
        if tool not in known or not s.answers:
            continue
        problem, args, _ = s.content or (None, {}, "")
        out.append(_result(
            f"{tool} · result content is well formed",
            "Clients pass content blocks on to a model or a screen: data must decode and say what it is.",
            "Every content block has its required fields, and binary data is base64.",
            problem and f"'{tool}': {problem}", severity=Severity.MEDIUM, reproduce=call(tool, args), tool=tool,
            observed_answers=s.answers, accepted_answers=s.accepted))
        if s.structured and applies("TOOLS-OUT-002", v):
            problem, args, _ = s.mirror or (None, {}, "")
            out.append(_result(
                f"{tool} · structured result is also sent as text",
                "A client that does not read structuredContent sees only the text blocks.",
                "The content blocks carry the data that is in structuredContent.",
                problem and f"'{tool}': {problem}", rule="TOOLS-OUT-002", version=v, reproduce=call(tool, args), tool=tool,
                observed_answers=s.answers, accepted_answers=s.accepted))
    return out


def stability_checks(used: list[str] | None, fresh: list[str] | None, version: str) -> list[CaseResult]:
    """Compare the tools listed on the connection the scan used with those on a new one, taken back to back."""
    if used is None or fresh is None or not (used or fresh) or not applies("TOOLS-LIST-001", version):
        return []
    gone, new = sorted(set(used) - set(fresh)), sorted(set(fresh) - set(used))
    diff = "; ".join(f"{label}: {', '.join(names[:5])}" for label, names in
                     (("only on the used connection", gone), ("only on the new one", new)) if names)
    out = [_result("tools/list · same tools on a new connection",
                   "A client that connects later must find the tools an earlier one found.",
                   "Both connections list the same tools.",
                   f"A new connection lists different tools ({diff})" if diff else None,
                   rule="TOOLS-LIST-001", version=version, severity=Severity.MEDIUM)]
    if not diff:
        out.append(_result("tools/list · same order on a new connection",
                           "A stable order keeps a client's prompt cache valid.", "Both connections list the tools in the same order.",
                           "The same tools come in a different order on a new connection" if used != fresh else None,
                           rule="TOOLS-ORDER-001", version=version))
    return out
