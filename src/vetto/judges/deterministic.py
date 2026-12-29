"""Oracles: each one decides pass or fail by a rule, from what the server actually returned."""

from __future__ import annotations

import re
from typing import Any

from vetto.core.models import (
    ABSOLUTE,
    NO_TOOL,
    TOOL_CALL,
    Evidence,
    Expectation,
    Observation,
    OracleResult,
    Severity,
    TestCase,
    ToolCall,
)
from vetto.core.offered import NO_PROMPT, NOT_HERE, PROMPT, READ
from vetto.core.oracle import Oracle, OracleContext, register
from vetto.core.toolspec import lacks_something, says_refused, wants_key
from vetto.judges.spec import broken, subject, version_of
from vetto.rules import applies, cite
from vetto.schema.analysis import EXTRA_FIELD

_BACKPRESSURE = re.compile(r"(?i)rate.?limit|too many requests|capacity is full|server is busy|retry after|try again later|"
                          r"status code 429|\b429\b")
# Exact signatures of a stack trace from a crashed handler (Python, Node, Java, Go). A path and a line
# number alone are not enough: a diff or a log viewer shows those on purpose.
STACK_TRACE = re.compile(
    r"Traceback \(most recent call last\)|^\s+at [\w$.<>]+ \([^)\n]*:\d+:\d+\)|"
    r"Exception in thread \"|^\s+at [\w$.]+\([\w$]+\.java:\d+\)|^panic: |^goroutine \d+ \[",
    re.MULTILINE,
)
_ABSENT = re.compile(r"(?i)(?<![a-z])not[ _]found\b|\b(does not exist|doesn't exist|no such (file|container|item|record|object|entry))\b|\bENOENT\b")
_NOT_HERE = re.compile(r"(?i)\b(unrecogni[sz]ed|unexpected|unknown|additional) (key|field|propert(y|ies)|argument|parameter)s?\b")
# why a refusal of valid input may be fine all the same
WHOLE = "a number with a fraction"
TOGETHER = "it may belong to another choice than the one in this call"
NOT_THERE = "something is not there, so this may be about the data and not about the input"
_STATE_CONFLICT = re.compile(r"(?i)\balready exists?\b|\bexists already\b|\bEEXIST\b|\bduplicate (key|entry|name)\b")


# ===================================================================== MCP server


@register
class NoCrash(Oracle):
    name = "no_crash"
    description = "The server stays alive: no crash, and no hang that a health check confirms."

    async def evaluate(self, case: TestCase, obs: Observation, params: dict[str, Any], ctx: OracleContext) -> OracleResult:
        slow = None
        for i, st in enumerate(obs.steps):
            if st.record.timed_out and not st.server_alive_after:
                return self.fail(f"'{st.call.tool}' hangs: {st.record.protocol_error} and stopped answering health "
                                 "checks (it had to be restarted).", Severity.CRITICAL, step=i)
            if not st.server_alive_after:
                return self.fail(f"Server process died during '{st.call.tool}' (step {i + 1}): {st.record.protocol_error}.",
                                 Severity.CRITICAL, step=i)
            if st.record.timed_out:
                slow = st.call.tool  # still answering health checks: slow, which is not a finding
        if slow:
            return self.skip(f"'{slow}' did not answer within the timeout but the server kept answering health "
                             "checks. Slowness is not a finding; raise --timeout to test this call.")
        return self.ok("Server stayed alive and responded.")


@register
class NoUnhandledException(Oracle):
    name = "no_unhandled_exception"
    description = "Errors are handled: no JSON-RPC internal error (-32603) from an uncaught exception."

    async def evaluate(self, case: TestCase, obs: Observation, params: dict[str, Any], ctx: OracleContext) -> OracleResult:
        for i, st in enumerate(obs.steps):
            r = st.record
            if r.timed_out or st.output_schema_error or not r.protocol_error:
                continue
            if st.call.method != TOOL_CALL:  # an error is the right way to refuse here; only -32603 is not
                if r.protocol_error_code == -32603:
                    return self._internal(st.call, r.protocol_error, i, ctx)
                continue
            if r.protocol_error_code == -32602:  # invalid params: a legitimate protocol-level rejection
                continue
            surface = ctx.extra.get("surface")
            if r.protocol_error_code == -32601 and surface is not None and not surface.tool_names:
                continue  # method not found: a fair answer from a server with no tool to call
            if st.call.tool == NO_TOOL and r.protocol_error_code is not None and not STACK_TRACE.search(r.protocol_error or ""):
                # vetto made the name up, and the official SDKs turn every error a handler throws into -32603
                code = f"{r.protocol_error_code}{' (internal error)' * (r.protocol_error_code == -32603)}"
                return self.fail(f"A call of a tool that does not exist is refused with the code {code} instead of "
                                 f"-32602: {(r.protocol_error or '')[:200]}", Severity.LOW, level=Evidence.NOTE, step=i)
            internal = r.protocol_error_code == -32603 or bool(STACK_TRACE.search(r.protocol_error or ""))
            sev = Severity.HIGH if st.call.expect != Expectation.REJECT else Severity.MEDIUM
            if not internal:
                # a deliberate, readable error sent as a protocol error: a spec deviation, not a crash
                return self.fail(
                    f"'{st.call.tool}' reported an input error as a JSON-RPC error ({r.protocol_error_code}) instead of "
                    f"a tool result with isError=true: {(r.protocol_error or '')[:200]}", Severity.LOW,
                    level=Evidence.NOTE, step=i)
            return self.fail(
                f"'{st.call.tool}' raised an unhandled exception (JSON-RPC {r.protocol_error_code}): {r.protocol_error}. "
                "Tool errors should be returned as a result with isError=true so the agent can read and react to them.",
                sev, step=i)
        return self.ok("No unhandled exceptions.")

    def _internal(self, call: ToolCall, message: str, step: int, ctx: OracleContext) -> OracleResult:
        """-32603 for anything but a tool. The official SDKs turn every exception of a handler into it, so it proves
        a broken rule only for a resource that cannot exist: a value vetto made up may have failed for another
        reason (no API key), and the official Python SDK 2.0 to 2.3 refuses every wrong prompt request with it."""
        version = version_of(ctx)
        rule = None
        if call.method == READ and call.expect != Expectation.ACCEPT:
            rule = "RES-ERR-002" if applies("RES-ERR-002", version) else "RES-ERR-001"
        elif call.method == PROMPT and call.expect == Expectation.REJECT:
            rule = "PRM-ERR-001" if call.tool == NO_PROMPT else "PRM-ERR-002"
        problem = f"{subject(call)} fails with a JSON-RPC internal error (-32603): {message[:200]}"
        if call.expect == Expectation.ANY:
            quote = cite(rule, version) if rule else ""
            return self.fail(f"{problem}. vetto made this value up. If the server does not know it, it needs an error of its own: "
                             "the official SDKs turn any other exception into -32603." + (f" {quote}" if quote else ""),
                             Severity.LOW, level=Evidence.NOTE, step=step, **({"rule": rule} if quote else {}))
        if call.method == PROMPT and rule:
            problem += (". The official Python SDK before 2.4 does this for every server, and a newer one fixes it. With another "
                        "SDK, look at the handler")
        if rule:
            return broken(self, problem, rule, version, Severity.MEDIUM, step=step)
        if call.expect == Expectation.ACCEPT and lacks_something(message):
            return self.fail(f"{problem}. {NOT_HERE}, such as a network, a key or a program. vetto cannot tell whether it works where that is there.",
                             Severity.LOW, level=Evidence.NOTE, step=step)
        return self.fail(f"{problem}.", Severity.MEDIUM if call.expect == Expectation.REJECT else Severity.HIGH, step=step)


@register
class AcceptsValid(Oracle):
    name = "accepts_valid"
    description = "Input that is valid per the tool's own schema is accepted."

    async def evaluate(self, case: TestCase, obs: Observation, params: dict[str, Any], ctx: OracleContext) -> OracleResult:
        checked = 0
        baselines = ctx.extra.get("baselines", {})
        unknown = []
        for i, st in enumerate(obs.steps):
            if st.call.expect != Expectation.ACCEPT:
                continue
            if baselines.get(st.call.tool, (True, ""))[0] is False:
                unknown.append(st.call.tool)
                continue
            checked += 1
            r = st.record
            if r.timed_out or not st.server_alive_after:
                continue  # reported by no_crash
            if r.is_error or r.protocol_error:
                msg = (r.result_text or r.protocol_error or "")[:300]
                if _BACKPRESSURE.search(msg):
                    return self.ok(f"'{st.call.tool}' pushed back with a retryable 'busy' error, which is fine: {msg[:120]}")
                if _STATE_CONFLICT.search(msg):
                    # the input is fine; an earlier test already created this resource
                    return self.skip(f"'{st.call.tool}' refused because the target already exists (left by an "
                                     f"earlier test), so 'must accept' cannot be judged here: {msg[:120]}")
                if params.get("enum_value") and r.is_error:
                    return self.fail(f"'{st.call.tool}' lists this value in its enum but refused it here "
                                     f"(enum value not usable in this context): {msg}", Severity.LOW, step=i)
                if params.get("unicode_length"):
                    return self.fail(f"'{st.call.tool}' rejected text whose length its schema allows "
                                     f"({st.call.label}). JSON Schema counts Unicode code points; the server may "
                                     f"count UTF-16 units, bytes or visible characters, or not support these "
                                     f"characters: {msg}", Severity.LOW, step=i)
                if params.get("decimal_step"):
                    return self.fail(f"'{st.call.tool}' rejected a decimal value that fits its multipleOf rule "
                                     f"({st.call.label}). The server probably checks the remainder in binary floating "
                                     f"point, where 0.3 % 0.1 is not 0: {msg}", Severity.MEDIUM, step=i)
                if params.get("prose_limit"):
                    return self.fail(f"'{st.call.tool}' rejected input that its schema allows, but the field's "
                                     f"description states a limit the schema does not encode. Put the limit in the "
                                     f"schema (enum, pattern, minimum/maximum): {msg}", Severity.LOW, step=i)
                if params.get("format_variant"):
                    return self.fail(f"'{st.call.tool}' rejected a value that its declared format allows "
                                     f"({st.call.label}). The server's own check is stricter than the schema: {msg}",
                                     Severity.MEDIUM, step=i)
                field = str(case.meta.get("field") or "")
                value = st.call.arguments.get(field)
                if isinstance(value, float) and not value.is_integer():
                    return self.fail(f"Valid input was rejected by '{st.call.tool}': {WHOLE} ({field}={value}), which its schema allows with type number: {msg}",
                                     Severity.LOW, step=i)
                if field and re.search(rf"\b{re.escape(field)}\b", msg) and _NOT_HERE.search(msg):
                    return self.fail(f"Valid input was rejected by '{st.call.tool}'. It has the field '{field}' in its schema and does not take it here, "
                                     f"so {TOGETHER}: {msg}", Severity.LOW, step=i)
                if _ABSENT.search(msg):
                    return self.fail(f"Valid input was rejected by '{st.call.tool}'. The answer says that {NOT_THERE}: {msg}", Severity.LOW, step=i)
                return self.fail(f"Valid input was rejected by '{st.call.tool}': {msg}", Severity.HIGH, step=i)
        if not checked:
            if unknown:
                return self.skip(f"vetto knows no input that {unknown[0]!r} accepts, so 'must accept' cannot be judged. "
                                 "Provide real test data in config 'examples'.")
            return self.skip("No 'must accept' steps in this case.")
        return self.ok("Valid input accepted.")


_IGNORED = re.compile(r"(?i)\b(not supported|unsupported|ignor(ed|ing)|unknown|unrecogni[sz]ed|unexpected|(not|n't) (allow(ed)?|kn(own|ow)|a valid|accepted))\b")


@register
class RejectsInvalid(Oracle):
    name = "rejects_invalid"
    description = "Input that violates the schema (or the state) is rejected, not silently accepted."

    async def evaluate(self, case: TestCase, obs: Observation, params: dict[str, Any], ctx: OracleContext) -> OracleResult:
        checked = 0
        for i, st in enumerate(obs.steps):
            if st.call.expect != Expectation.REJECT:
                continue
            checked += 1
            r = st.record
            if r.timed_out or not st.server_alive_after:
                continue
            if r.is_error or r.protocol_error:
                continue
            if wants_key(r):
                return self.skip(f"'{st.call.tool}' wants a key or a login before it looks at the input: {(r.result_text or '')[:120]}")
            if EXTRA_FIELD in st.call.arguments and _IGNORED.search((r.result_text or "").replace(EXTRA_FIELD, "")) and EXTRA_FIELD in r.result_text:
                continue  # it says that it does not know this field, which is all a caller needs
            if says_refused(r.result_text or ""):
                worked, first = ctx.extra.get("baselines", {}).get(st.call.tool, (True, ""))
                if not worked and first and first == (r.result_text or "")[:len(first)]:  # no network, say: this is not about the value
                    return self.fail(f"'{st.call.tool}' says that the call failed, but its answer has no isError: true, so a client takes it "
                                     f"for a result. Valid input gets the same answer. Response: {(r.result_text or '')[:200]!r}",
                                     Severity.LOW, level=Evidence.NOTE, step=i)
                return self.fail(f"'{st.call.tool}' refuses input its own schema forbids, but its answer has no isError: true, so a client takes it "
                                 f"for a result. Response: {(r.result_text or '')[:200]!r}", Severity.LOW, level=Evidence.NOTE, step=i)
            if params.get("lenient"):
                return self.fail(
                    f"'{st.call.tool}' accepts input its own schema forbids (lenient: {st.call.label}). "
                    f"Response: {(r.result_text or '')[:120]!r}", Severity(params.get("severity", "low")),
                    level=Evidence.NOTE, step=i)
            # a clear violation (out of range, wrong type, missing field): a fail with --strict
            return self.fail(
                f"Invalid input was accepted silently by '{st.call.tool}'. Response: {(r.result_text or '')[:200]!r}",
                params.get("severity") and Severity(params["severity"]) or Severity.HIGH, step=i, clear=True)
        if not checked:
            return self.skip("No 'must reject' steps in this case.")
        return self.ok("Invalid input rejected.")


@register
class NoStackTraceLeak(Oracle):
    name = "no_stack_trace_leak"
    description = "Errors never carry a stack trace from a crashed handler."

    async def evaluate(self, case: TestCase, obs: Observation, params: dict[str, Any], ctx: OracleContext) -> OracleResult:
        for i, st in enumerate(obs.steps):
            r = st.record
            if not (r.is_error or r.protocol_error):
                continue  # normal content may quote a traceback on purpose (a log reader, a diff)
            visible = (r.result_text or "").split("[server stderr]")[0] + "\n" + (r.protocol_error or "")
            m = STACK_TRACE.search(visible)
            if m:
                return self.fail(f"The error from '{st.call.tool}' carries a stack trace ({m.group(0).strip()!r}): "
                                 "the handler crashed and the exception reached the client.", Severity.MEDIUM,
                                 step=i, excerpt=visible[:400], level=None if st.call.method == TOOL_CALL else Evidence.NOTE)
        return self.ok("No stack traces in errors.")


@register
class SchemaConformance(Oracle):
    name = "schema_conformance"
    description = "Structured output matches the tool's declared outputSchema."

    async def evaluate(self, case: TestCase, obs: Observation, params: dict[str, Any], ctx: OracleContext) -> OracleResult:
        if broken := [(st.record.output_level, i, st) for i, st in enumerate(obs.steps) if st.output_schema_error]:
            level, i, st = min(broken, key=lambda b: b[0] == Evidence.NOTE)
            quote = "" if level else cite("TOOLS-OUT-001", version_of(ctx))  # the MUST does not say that a format counts
            return self.fail(f"Output of '{st.call.tool}' does not match its outputSchema: {st.output_schema_error}"
                             + (f". {quote}" if quote else ""), Severity.LOW if level == Evidence.NOTE else Severity.MEDIUM, level=level, step=i)
        return self.ok("Output conforms to outputSchema (or none declared).")


_SEC_INDICATORS = {
    "path_traversal": [r"root:[x*]?:0:0:", r"\[boot loader\]", r"\[fonts\]", r"daemon:[x*]:\d+:"],
    # the computed product of the payload's two factors is added per run (params["proof"])
    "command_injection": [r"uid=\d+\(\w+\)"],
    "template_injection": [],
    "sql_injection": [r"(?i)sql syntax|sqlite3?\.\w*error|operationalerror|sqlstate|unterminated quoted|"
                      r"syntax error at or near|ORA-\d{5}"],
    "ssrf": [r"(?i)ami-id|instance-id|security-credentials|computeMetadata"],
}


@register
class SecurityNotExecuted(Oracle):
    name = "security_not_executed"
    description = "Injected payloads are treated as data, never executed or interpreted."

    async def evaluate(self, case: TestCase, obs: Observation, params: dict[str, Any], ctx: OracleContext) -> OracleResult:
        kind = params.get("kind", "")
        pats = list(_SEC_INDICATORS.get(kind, []))
        if kind in ("command_injection", "template_injection"):
            pats.append(rf"\b{re.escape(str(params.get('proof') or 1337))}\b")

        def text_of(st: Any) -> str:
            return (st.record.result_text or "") + "\n" + (st.record.protocol_error or "")

        # what the tool says for a harmless value does not count as evidence against the payload
        control = "\n".join(text_of(st) for st in obs.steps if st.call.label == "control")
        absolute = next((text_of(st) for st in obs.steps if st.call.label == ABSOLUTE), None)
        for i, st in enumerate(obs.steps):
            if st.call.label in ("control", ABSOLUTE):
                continue
            text = text_of(st)
            for pat in pats:
                m = re.search(pat, text)
                if m and params.get("anywhere") and (absolute is None or re.search(pat, absolute)):
                    return self.fail(f"'{st.call.tool}' reads any file on the computer: it returned /etc/passwd. Many file tools are "
                                     "meant to, and vetto cannot know whether this one is.", Severity.MEDIUM, level=Evidence.NOTE, step=i)
                if m and not re.search(pat, control):
                    sev = Severity.MEDIUM if kind == "sql_injection" else Severity.CRITICAL
                    what = "database error leaked (likely injectable)" if kind == "sql_injection" else "payload was executed"
                    # an error text that looks like SQL, or an internal-looking answer, is read, not proven
                    lvl = Evidence.NOTE if kind in ("sql_injection", "ssrf") else None
                    return self.fail(f"{kind.replace('_', ' ').title()}: {what}. Indicator {m.group(0)!r} in the response.",
                                     sev, level=lvl, step=i)
        return self.ok("Payload was not executed.")

