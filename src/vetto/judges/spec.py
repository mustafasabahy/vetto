"""Oracles for what a server declares: its lists and its tool definitions, judged by the MCP specification.

They read the surface of the current connection (``ctx.extra["surface"]``) instead of a call, so a fail is
confirmed by listing everything again in a fresh server process.
"""

from __future__ import annotations

from typing import Any

from vetto.core.models import Evidence, Observation, OracleResult, Severity, Surface, TestCase
from vetto.core.oracle import Oracle, OracleContext, register
from vetto.core.surface import LISTS
from vetto.core.toolspec import name_problem, schema_problem
from vetto.rules import RULES, applies, cite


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

    SEVERITY = {"names": Severity.LOW, "unique": Severity.MEDIUM, "capability": Severity.MEDIUM,
                "input_schema": Severity.MEDIUM, "output_schema": Severity.MEDIUM}

    async def evaluate(self, case: TestCase, obs: Observation, params: dict[str, Any], ctx: OracleContext) -> OracleResult:
        surface: Surface | None = ctx.extra.get("surface")
        if surface is None:
            return self.skip("Nothing was listed.")
        check, rule = params["check"], params["rule"]
        tool = params.get("tool")
        defs = [t for t in surface.raw_tools if str(t.get("name", "")) == tool] if tool is not None else surface.raw_tools
        if not defs:
            return self.skip(f"The server no longer lists '{tool}'.")
        problem: str | None = None
        if check == "capability":
            if not surface.declares("tools"):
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
            bad = next((p for d in defs if (key in d or key == "inputSchema") and (p := schema_problem(d.get(key)))), None)
            if bad:
                problem = f"The {key} of '{tool}' is not a valid JSON Schema: {bad}"
        if problem is None:
            return self.ok("As the specification says.")
        version = surface.protocol_version
        level = RULES[rule].level if applies(rule, version) else Evidence.NOTE
        quote = cite(rule, version)
        return self.fail(f"{problem}." + (f" {quote}" if quote else ""), self.SEVERITY[check], level=level, rule=rule,
                         **({"spec": RULES[rule].url(version)} if quote else {}))
