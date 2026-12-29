"""Oracles that judge by the MCP specification: what a server declares, and what it answers besides tool results.

ListAnswers and SpecRule read the surface of the current connection (``ctx.extra["surface"]``) instead of a
call, so a fail is confirmed by listing everything again in a fresh server process.
"""

from __future__ import annotations

import json
from typing import Any

from vetto.analysis.environment import judge
from vetto.core.http_probes import BY_STATUS, plain
from vetto.core.models import (
    Evidence,
    Expectation,
    Observation,
    OracleResult,
    Severity,
    Surface,
    TestCase,
    ToolCall,
)
from vetto.core.offered import (
    COMPLETE,
    EXAMPLE,
    NOT_HERE,
    READ,
    answer_problem,
    completion_values,
    scheme_problem,
)
from vetto.core.oracle import Oracle, OracleContext, register
from vetto.core.probes import END, PROBES, no_judge
from vetto.core.surface import LISTS
from vetto.core.toolspec import lacks_something, name_problem, schema_problem
from vetto.rules import RULES, applies, cite
from vetto.targets.wire import HELLO


def version_of(ctx: OracleContext) -> str:
    surface: Surface | None = ctx.extra.get("surface")
    return surface.protocol_version if surface else ""


def subject(call: ToolCall) -> str:
    name = "" if call.tool == call.method else f" '{call.tool}'"
    return f"{call.method}{name}" + (f" ({call.label})" if call.label else "")


def broken(oracle: Oracle, problem: str, rule: str | None, version: str, severity: Severity, **evidence: Any) -> OracleResult:
    """A failure that quotes its rule. Without one for the negotiated version it is a note."""
    if rule is None or not applies(rule, version):
        return oracle.fail(f"{problem}.", severity, level=Evidence.NOTE, **({"rule": rule} if rule else {}), **evidence)
    sdk = f" {RULES[rule].sdk}" if RULES[rule].sdk else ""
    return oracle.fail(f"{problem}.{sdk} {cite(rule, version)}", severity, level=RULES[rule].level, rule=rule,
                       spec=RULES[rule].url(version), **evidence)


@register
class ListAnswers(Oracle):
    name = "list_answers"
    description = "A list the server declares is answered, page after page, and comes to an end."

    async def evaluate(self, case: TestCase, obs: Observation, params: dict[str, Any], ctx: OracleContext) -> OracleResult:
        surface: Surface | None = ctx.extra.get("surface")
        w = surface.lists.get(params["method"]) if surface else None
        if w is None:
            return self.skip(f"{params['method']} was not asked for.")
        m, capability = w.method, LISTS[w.method][1]
        if w.died:
            what = "hangs: it got no answer, and neither did a health check" if w.timed_out else f"kills the server process: {w.error}"
            return self.fail(f"{m} {what}.", Severity.CRITICAL)
        if w.timed_out:
            return self.skip(f"{m} got {w.error}, though the server kept answering health checks. Not a finding; "
                             "raise --timeout to test it.")
        if w.error is not None:
            if not w.declared and w.error_code == -32603:
                return self.fail(f"The server does not declare {capability}, and answers {m} with an internal error (-32603) "
                                 f"instead of 'method not found': {w.error}", Severity.LOW, level=Evidence.NOTE)
            if not w.declared:
                return self.ok(f"The server does not declare {capability} and lists none.")
            if w.error_code == -32603 and lacks_something(w.error):
                return self.fail(f"{m} fails with a JSON-RPC internal error (-32603): {w.error}. {NOT_HERE}, such as a network, a key or a program. "
                                 "vetto cannot tell whether it works where that is there.", Severity.LOW, level=Evidence.NOTE)
            if w.error_code == -32603:
                return self.fail(f"{m} fails with a JSON-RPC internal error (-32603): {w.error}", Severity.HIGH)
            if w.error_code == -32601 and m == "resources/templates/list":
                return self.ok("The server has no resource templates.")
            return self.fail(f"The server declares {capability} but answers {m} with an error ({w.error_code}): {w.error}",
                             Severity.MEDIUM, level=Evidence.NOTE)
        if w.repeated_cursor is not None:
            return self.fail(f"{m} never ends: page {w.pages} sends the cursor {w.repeated_cursor[:60]!r} again, which "
                             "leads back to a page already read. A client that follows it loops forever.",
                             Severity.MEDIUM, level=Evidence.NOTE)
        if w.stale_pages:
            return self.fail(f"{m} never ends: {w.stale_pages} pages in a row held only items listed before, each with "
                             "a new cursor. The server probably ignores the cursor it is sent.", Severity.MEDIUM,
                             level=Evidence.NOTE)
        if w.refused:
            return self.fail(f"The answer to {m} does not match the MCP schema, so a client built on the official "
                             f"Python SDK refuses the whole list: {w.refused}", Severity.HIGH, level=Evidence.NOTE)
        if w.stopped:
            return self.skip(f"{m}: {w.stopped}.")
        return self.ok(f"{w.items} item(s) on {w.pages} page(s).")


@register
class SpecRule(Oracle):
    """params: check, rule, and tool for a check of one tool."""

    name = "spec_rule"
    description = "What the server declares follows the MCP specification it negotiated."

    async def evaluate(self, case: TestCase, obs: Observation, params: dict[str, Any], ctx: OracleContext) -> OracleResult:
        surface: Surface | None = ctx.extra.get("surface")
        if surface is None:
            return self.skip("Nothing was listed.")
        check, rule = params["check"], params["rule"]
        tool = params.get("tool")
        defs = [t for t in surface.raw_tools if str(t.get("name", "")) == tool] if tool is not None else surface.raw_tools
        if tool is not None and not defs:
            return self.skip(f"The server no longer lists '{tool}'.")
        problem: str | None = None
        if check == "uris":
            bad = [p for i in [*surface.resources, *surface.templates] if (p := scheme_problem(i.id))]
            problem = f"{len(bad)} listed uri(s) are not RFC 3986 URIs. {'; '.join(bad[:5])}" if bad else None
        elif check == "cache_scope":
            w = surface.lists.get(params["method"])
            if w and len(w.cache_scopes) > 1:
                problem = (f"The pages of {w.method} carry different cacheScope values ({', '.join(w.cache_scopes)}), so a shared "
                           "cache may keep one page and not another")
        elif check == "capability":
            if defs and not surface.declares("tools"):
                problem = (f"The server lists {len(defs)} tool(s) but does not declare the 'tools' capability, so a client "
                           "that reads the capabilities never asks for them")
        elif check == "unique":
            names = surface.tool_names
            twice = sorted({n for n in names if names.count(n) > 1})
            if twice:
                problem = f"More than one tool is called {', '.join(repr(n) for n in twice[:5])}: a call can reach only one of them"
        elif check == "names":
            found = name_problem(str(tool))
            if found:
                rule, why = found
                problem = f"Tool name {str(tool)[:80]!r}: {why}"
        else:
            key = "inputSchema" if check == "input_schema" else "outputSchema"
            wrong = next((p for d in defs if (key in d or key == "inputSchema") and (p := schema_problem(d.get(key)))), None)
            if wrong:
                problem = f"The {key} of '{tool}' is not a valid JSON Schema: {wrong}"
        if problem is None:
            return self.ok("As the specification says.")
        return broken(self, problem, rule, surface.protocol_version, Severity.LOW if check == "names" else Severity.MEDIUM)


@register
class Refuses(Oracle):
    """params: rule and codes, the error a request for something that does not exist should get.
    With ``undeclared`` (a capability): the server should not offer it at all, and rule is what it breaks if it does."""

    name = "refuses"
    description = "A request for something the server does not have gets the error the specification names."

    async def evaluate(self, case: TestCase, obs: Observation, params: dict[str, Any], ctx: OracleContext) -> OracleResult:
        version, undeclared = version_of(ctx), params.get("undeclared")
        for i, st in enumerate(obs.steps):
            r, method, rule = st.record, st.call.method, params["rule"]
            what = subject(st.call)
            if undeclared:
                if not st.server_alive_after:
                    return self.fail(f"The server does not declare {undeclared}, and {method} makes it stop answering.",
                                     Severity.LOW, level=Evidence.NOTE, step=i)
                raw = r.raw or {}
                items = completion_values(raw) if method == COMPLETE else raw.get(LISTS[method][0])
                if isinstance(items, list) and items:
                    return broken(self, f"{method} returns {len(items)} item(s), but the server does not declare the "
                                  f"'{undeclared}' capability, so a client that reads the capabilities never asks for them",
                                  rule, version, Severity.MEDIUM, step=i)
                if method == COMPLETE and r.protocol_error_code not in (None, 0, -32601):
                    return broken(self, f"The server does not declare {undeclared}, and refuses {method} with the code "
                                  f"{r.protocol_error_code}", "CMP-ERR-001", version, Severity.LOW, step=i)
                continue
            if r.timed_out or not st.server_alive_after:
                continue  # reported by no_crash
            code = r.protocol_error_code
            if not r.protocol_error:
                empty = method == READ and (r.raw or {}).get("contents") == []
                return broken(self, f"{what} got {'an empty result' if empty else 'a normal result'} instead of an error",
                              "RES-ERR-003" if empty and applies("RES-ERR-003", version) else rule, version, Severity.MEDIUM, step=i)
            if code == -32002 and applies("RPC-CODE-002", version):
                return broken(self, f"{what} was refused with the code -32002", "RPC-CODE-002", version, Severity.MEDIUM, step=i)
            # -32603 and a missing method are judged by others; the official Python SDK 1.x sends 0 for every error
            if code not in (*params["codes"], -32601, -32603) and not (code == 0 and not applies("RPC-CODE-002", version)):
                return broken(self, f"{what} was refused with the code {code}: {(r.protocol_error or '')[:200]}", rule, version,
                              Severity.LOW, step=i)
        return self.ok("Refused as it should be.")


@register
class OfferedAnswer(Oracle):
    """params: mime and listed for a resource, first for the first case of a technique, example when the values are the user's."""

    name = "offered_answer"
    description = "What the server lists can be used, and the answer is one a client can read."

    async def evaluate(self, case: TestCase, obs: Observation, params: dict[str, Any], ctx: OracleContext) -> OracleResult:
        for i, st in enumerate(obs.steps):
            r, method, name = st.record, st.call.method, st.call.tool
            if r.timed_out or not st.server_alive_after:
                continue
            if r.protocol_error:
                code = r.protocol_error_code
                if code == -32601 and params.get("first"):  # said once, not for every item
                    return self.fail(f"The server declares the capability but does not know the method {method}.",
                                     Severity.MEDIUM, level=Evidence.NOTE, step=i)
                # completion may be offered for some arguments only
                if st.call.expect == Expectation.ACCEPT and method != COMPLETE and code not in (-32601, -32603):
                    # one --example goes to all that take a value of that name, and need not fit each of them
                    return self.fail((f"The server refuses '{name}'{EXAMPLE}{json.dumps(st.call.arguments, ensure_ascii=False)} ({code})"
                                      if params.get("example") else f"The server offers '{name}', but {method} refuses it ({code})")
                                     + f": {r.protocol_error[:200]}",
                                     Severity.MEDIUM, level=Evidence.NOTE, step=i)
                continue
            if found := answer_problem(method, name, r.raw or {}, params.get("mime"), bool(params.get("listed"))):
                return broken(self, f"{subject(st.call)}: {found[1]}", found[0], version_of(ctx), Severity.MEDIUM, step=i)
        return self.ok("Every answer is well formed.")


@register
class Environment(Oracle):
    """params: said, where and name of the message that held a value from the server's environment."""

    name = "environment"
    description = "No value of an environment variable comes back."

    async def evaluate(self, case: TestCase, obs: Observation, params: dict[str, Any], ctx: OracleContext) -> OracleResult:
        found = judge(obs.exchange.watch, params, version_of(ctx))
        if found is None:
            return self.ok("It did not come back.")
        what, rule = found
        return broken(self, what, rule, version_of(ctx), Severity.HIGH) if rule else self.fail(f"{what}.", Severity.HIGH)


@register
class Wire(Oracle):
    """params: probe, a key of PROBES, and whatever its judge reads."""

    name = "wire"
    description = "The server handles any message as the MCP specification says, and goes on answering."

    async def evaluate(self, case: TestCase, obs: Observation, params: dict[str, Any], ctx: OracleContext) -> OracleResult:
        probe, ex, limit = PROBES[params["probe"]], obs.exchange, obs.meta["limit"]
        if not ex.greeted:
            return self.skip(plain(ex, HELLO) or f"The raw client got no valid answer to its first message within {limit:g} s.")
        why, severity, level = "", Severity.CRITICAL, Evidence.FAIL
        if probe.breaks and not probe.rules:
            why, severity, level = f" The client broke the protocol first, so a server may give up. {probe.sdk}", Severity.LOW, Evidence.NOTE
        if ex.ended:
            last = next((f' Its last words: "{line.strip()[:200]}".' for line in reversed(ex.stderr.splitlines()) if line.strip()), "")
            return self.fail(f"The server process ends after {probe.sent} ({ex.ended}).{last}{why}".strip(), severity, level=level)
        # what broken input gets is only of interest when it stops the server, and that shows in the request after it
        if doubt := plain(ex, END) or (plain(ex, 1) if probe.judge not in (no_judge, *BY_STATUS) else ""):
            return self.skip(doubt)
        if END in ex.silent:
            if not ex.received():
                return self.skip(f"The server sent nothing within {limit:g} s. Not a finding; raise --timeout to test it.")
            return self.fail(f"The server stops answering after {probe.sent}: the next request got no answer within {limit:g} s."
                             f"{why}".strip(), severity, level=level)
        found = probe.judge(ex, params)
        if isinstance(found, str):
            return self.skip(found)
        if found:
            return broken(self, found[1], found[0], version_of(ctx), Severity.MEDIUM)
        waited = sum(s for s in case.meta["wire"] if isinstance(s, (int, float)))
        return self.ok(f"vetto waited {waited:g} s, and the server still answered." if waited else "The server still answered.")
