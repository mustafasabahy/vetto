"""Test cases and results that come from the surface and from the answers seen, not from a generated call.

- every list is answered and ends (always checked)
- tool definitions follow the specification
- tool results are well formed: one result per tool over all its calls, so one bug is one finding
- what is not declared is not offered, and a cursor the server never sent is survived
- from 2026-07-28 on, two connections see the same lists

Titles are part of a finding's id in vetto.lock.json. Do not reword them.
"""

from __future__ import annotations

import json
import shlex
from typing import Any

from vetto.config import Config
from vetto.core.frames import short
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
    TestCase,
    ToolCall,
    ToolSpec,
    Verdict,
)
from vetto.core.offered import COMPLETE, PROMPT, READ, chosen, completion_args
from vetto.core.surface import LISTS
from vetto.core.toolspec import Seen
from vetto.rules import RULES, applies, cite
from vetto.schema.analysis import tool_probes
from vetto.techniques._common import new_case, refs


def _case(title: str, rationale: str, oracle: str, params: dict[str, Any], **meta: Any) -> TestCase:
    return new_case("protocol", title, rationale, [], [OracleRef(name=oracle, params=params)], tags=["spec"],
                    meta={"inspect": True, **meta})


def list_cases(surface: Surface) -> list[TestCase]:
    """One case per list that was asked for. Its verdict decides the list's row in the coverage table."""
    return [_case(f"{m} · answers and ends", "Clients read a list page by page until the server sends no cursor.",
                  "list_answers", {"method": m}, list=m) for m in LISTS if m in surface.lists]


def request_cases(surface: Surface, cfg: Config) -> list[TestCase]:
    """Pagination and capability honesty: requests a correct server refuses, or answers with nothing."""
    out = []
    for m, w in surface.lists.items():
        if w.complete:
            # a server that never pages may ignore a cursor it never sent
            judge = ["no_crash", "no_unhandled_exception", *(["refuses"] if w.pages > 1 else [])]
            out.append(new_case("protocol", f"{m} · invalid cursor", "Cursors expire, and clients keep them.",
                                [ToolCall(tool=m, method=m, arguments={"cursor": "vetto-invalid-cursor"}, expect=Expectation.REJECT,
                                          label="unknown cursor")],
                                refs(*judge, refuses={"rule": "PAG-ERR-001", "codes": [-32602]}), tags=["spec"]))
    probes = [(cap, rule, ToolCall(tool=f"{cap}/list", method=f"{cap}/list"))
              for cap, rule in (("resources", "CAP-RES-001"), ("prompts", "CAP-PRM-001"))]
    for method, items in ((PROMPT, surface.prompts), (READ, surface.templates)):
        probes += [("completions", "CAP-CMP-001", ToolCall(tool=i.id, method=COMPLETE, arguments=completion_args(
            i, method, i.arguments[0]["name"], ""))) for i in chosen(items, cfg) if i.arguments][:3 - len(probes)]
    return out + [new_case("protocol", f"{cap} are not offered without the capability",
                           "Clients read the capabilities to know what to ask for.", [call],
                           refs("refuses", refuses={"rule": rule, "undeclared": cap}), tags=["spec"], meta={"timeout": 5.0})
                  for cap, rule, call in probes if not surface.declares(cap)]


def definition_cases(surface: Surface) -> list[TestCase]:
    v = surface.protocol_version
    names = surface.tool_names
    out = []
    if surface.resources or surface.templates:
        out.append(_case("resource uris are valid", "A client parses the uri before it reads.",
                         "spec_rule", {"check": "uris", "rule": "RES-URI-001"}))
    out += [_case(f"{m} · one cacheScope on every page", "A cache stores a list page by page.",
                  "spec_rule", {"check": "cache_scope", "rule": "CACHE-003", "method": m})
            for m, w in surface.lists.items() if w.pages > 1 and applies("CACHE-003", v)]
    if not names:
        return out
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
    compared = {c.tool for case in planned if any(o.name == "schema_conformance" for o in case.oracles)
                for c in case.calls or []}
    out = []
    for t in tools:
        if t.output_schema and t.name not in compared and (tp := tool_probes(t.input_schema, t.name)).base_confident:
            out.append(new_case("protocol", f"{t.name} · valid call returns what outputSchema declares",
                                "Clients read structuredContent by the declared schema.",
                                [ToolCall(tool=t.name, arguments=tp.base_args, expect=Expectation.ACCEPT)],
                                refs("no_crash", "no_unhandled_exception", "schema_conformance"), tags=["spec"]))
    return out


def declined_cases(tools: list[ToolSpec]) -> list[TestCase]:
    return [new_case("protocol", f"{t.name} · the client declines",
                     "The user may say no, and a client may have no folder open. A refusal is a fair answer to that.",
                     [ToolCall(tool=t.name, arguments=tool_probes(t.input_schema, t.name).base_args)],
                     refs("no_crash", "no_unhandled_exception", "no_stack_trace_leak", "schema_conformance"), tags=["spec"])
            for t in tools]


def _result(title: str, rationale: str, expected: str, problem: str | None, *, rule: str | None = None, version: str = "",
            severity: Severity = Severity.LOW, reproduce: str = "", oracle: str = "result_shape", technique: str = "protocol",
            level: Evidence = Evidence.NOTE, **meta: Any) -> CaseResult:
    """A decided result. A problem reported this way is a note, unless the user asked for a fail."""
    case = new_case(technique, title, rationale, [], [], severity=severity, tags=["spec"] if technique == "protocol" else [], meta=meta)
    res = CaseResult(case=case, verdict=Verdict.PASS, severity=severity, passes=1, total=1, expected=expected)
    if problem is None:
        return res
    quote = f"{RULES[rule].sdk} {cite(rule, version)}".strip() if rule else ""
    res.verdict, res.passes, res.evidence, res.reproduce = Verdict.FAIL, 0, level, reproduce
    res.actual = f"{problem}." + (f" {quote}" if quote else "")
    res.runs = [CaseRun(passed=False, observation=Observation(), oracle_results=[OracleResult(
        oracle=oracle, passed=False, reason=res.actual, severity=severity, level=level,
        evidence={"rule": rule, "spec": RULES[rule].url(version)} if rule and quote else {})])]
    return res


def result_checks(seen: dict[str, Seen], surface: Surface, server: str) -> list[CaseResult]:
    """One decided result per tool that answered, from everything it answered during the scan."""
    v = surface.protocol_version
    known = set(surface.tool_names)

    def call(tool: str, args: dict[str, Any]) -> str:
        return f"vetto call {server} {shlex.quote(tool)} {shlex.quote(json.dumps(args, ensure_ascii=False))}"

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
        if s.breaks_on is not None:
            out.append(_result(
                f"{tool} · no input gets HTTP 500", "The client learns nothing about what was wrong.", "A bad input gets an answer that says why.",
                f"'{tool}' answers HTTP 500 to {short(s.breaks_on)}, twice, and a call with other arguments worked in between. That status "
                "says that something broke, in the server or behind it", severity=Severity.MEDIUM, reproduce=call(tool, s.breaks_on), tool=tool))
    return out


def silent_check(tool: str, args: dict[str, Any], crash: tuple[str, str] | None, server: str, seen: tuple[str, str] | None = None) -> CaseResult:
    """An error that is only the Python SDK's own sentence. ``crash``: (type, file:line), seen again in a new process. ``seen``: the
    same from the log alone, which proves nothing but says where to look."""
    said = f"the model is only told \"Error executing tool {tool}\""
    return _result(
        f"{tool} · an error says what was wrong", "A model reads the error and tries again. It needs the reason for that.",
        "An error tells the model the reason.",
        f"'{tool}' crashes with {crash[0]} at {crash[1]}, and {said}. The same happened in a new process, right after a call that worked"
        if crash else f"'{tool}' answers with an error, and {said}. " + (f"The server's log shows {seen[0]} at {seen[1]} for this input. " if seen else "")
        + "The official Python SDK hides the text of an ordinary exception from 2.1 on: raise ToolError(\"the reason\") for what the model should know",
        severity=Severity.HIGH if crash else Severity.LOW, level=Evidence.FAIL if crash else Evidence.NOTE, oracle="hidden_error",
        reproduce=f"vetto call {server} {shlex.quote(tool)} {shlex.quote(json.dumps(args, ensure_ascii=False))}", tool=tool)


def stability_checks(method: str, used: list[str] | None, fresh: list[str] | None, version: str) -> list[CaseResult]:
    """Compare what a list holds on the connection the scan used with a new connection, taken back to back."""
    rule, what = {"tools/list": ("TOOLS-LIST-001", "tools"), "resources/list": ("RES-LIST-001", "resources"),
                  "prompts/list": ("PRM-LIST-001", "prompts")}[method]
    if used is None or fresh is None or not (used or fresh) or not applies(rule, version):
        return []
    gone, new = sorted(set(used) - set(fresh)), sorted(set(fresh) - set(used))
    diff = "; ".join(f"{label}: {', '.join(names[:5])}" for label, names in
                     (("only on the used connection", gone), ("only on the new one", new)) if names)
    out = [_result(f"{method} · same {what} on a new connection",
                   f"A client that connects later must find the {what} an earlier one found.",
                   f"Both connections list the same {what}.",
                   f"A new connection lists different {what} ({diff})" if diff else None,
                   rule=rule, version=version, severity=Severity.MEDIUM)]
    if not diff and method == "tools/list":
        out.append(_result("tools/list · same order on a new connection",
                           "A stable order keeps a client's prompt cache valid.", "Both connections list the tools in the same order.",
                           "The same tools come in a different order on a new connection" if used != fresh else None,
                           rule="TOOLS-ORDER-001", version=version))
    return out


def paging_check(method: str, first: list[str] | None, second: list[str] | None, version: str) -> list[CaseResult]:
    """The same pages read twice in a row."""
    if first is None or second is None:
        return []
    return [_result(f"{method} · same items when paged twice", "A client may have to start over.", "Both walks find the same items.",
                    None if sorted(first) == sorted(second) else
                    f"Two walks through the pages, one right after the other, found {len(first)} and {len(second)} items that differ",
                    rule="PAG-CUR-001", version=version)]
