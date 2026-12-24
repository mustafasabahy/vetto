"""Oracles: each one decides pass or fail by a rule, from what the server actually returned."""

from __future__ import annotations

import re
from typing import Any

from vetto.core.models import (
    Evidence,
    Expectation,
    Observation,
    OracleResult,
    Severity,
    TestCase,
)
from vetto.core.oracle import Oracle, OracleContext, register

_RAW_EXCEPTION = re.compile(
    r"Traceback|TypeError|AttributeError|KeyError|IndexError|ValueError|ReferenceError|NoneType|undefined \(reading|"
    r"object has no attribute|\bat .+:\d+:\d+|File \".+\", line \d+|Internal (server )?error|Tool execution error")
_BACKPRESSURE = re.compile(r"(?i)rate.?limit|too many requests|capacity is full|server is busy|retry after|try again later|"
                          r"status code 429|\b429\b")
_STACK_TRACE = re.compile(
    r"Traceback \(most recent call last\)|^\s+at [\w$.<>]+ \(.*:\d+:\d+\)|File \"[^\"]+\", line \d+|"
    r"Exception in thread|\.java:\d+\)|panic: |goroutine \d+ \[",
    re.MULTILINE,
)
_STATE_CONFLICT = re.compile(r"(?i)\balready exists?\b|\bexists already\b|\bEEXIST\b|\bduplicate (key|entry|name)\b")


# ===================================================================== MCP server


@register
class NoCrash(Oracle):
    name = "no_crash"
    description = "The server stays alive and answers within the timeout."

    async def evaluate(self, case: TestCase, obs: Observation, params: dict[str, Any], ctx: OracleContext) -> OracleResult:
        for i, st in enumerate(obs.steps):
            if st.record.timed_out:
                if not st.server_alive_after:
                    return self.fail(f"'{st.call.tool}' hangs: {st.record.protocol_error} and stopped answering health "
                                     "checks (it had to be restarted).", Severity.CRITICAL, step=i)
                # the server is still responsive: a slow call (often a slow upstream API), not a dead server
                return self.fail(f"'{st.call.tool}' is too slow: no answer within the timeout, although the server "
                                 "stayed responsive.", Severity.MEDIUM, level=Evidence.LIKELY, step=i)
            if not st.server_alive_after:
                return self.fail(f"Server process died during '{st.call.tool}' (step {i + 1}): {st.record.protocol_error}.",
                                 Severity.CRITICAL, step=i)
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
            if r.protocol_error_code == -32602:  # invalid params: a legitimate protocol-level rejection
                continue
            raw = bool(_RAW_EXCEPTION.search(r.protocol_error or ""))
            # a deliberate, readable error sent as a protocol error is a spec deviation; a raw crash is worse
            sev = Severity.HIGH if raw and st.call.expect != Expectation.REJECT else Severity.MEDIUM
            if not raw:
                return self.fail(
                    f"'{st.call.tool}' reported an input error as a JSON-RPC error ({r.protocol_error_code}) instead of "
                    f"a tool result with isError=true: {(r.protocol_error or '')[:200]}", Severity.MEDIUM,
                    level=Evidence.ADVICE, step=i)
            return self.fail(
                f"'{st.call.tool}' raised an unhandled exception (JSON-RPC {r.protocol_error_code}): {r.protocol_error}. "
                "Tool errors should be returned as a result with isError=true so the agent can read and react to them.",
                sev, step=i)
        return self.ok("No unhandled exceptions.")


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
                return self.fail(f"Valid input was rejected by '{st.call.tool}': {msg}", Severity.HIGH, step=i)
        if not checked:
            if unknown:
                return self.skip(f"Baseline input for {unknown[0]!r} was rejected by the server, so 'must accept' "
                                 "cannot be judged. Provide real test data in config 'examples'.")
            return self.skip("No 'must accept' steps in this case.")
        return self.ok("Valid input accepted.")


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
            if params.get("lenient"):
                return self.fail(
                    f"'{st.call.tool}' accepts input its own schema forbids (lenient: {st.call.label}). "
                    f"Response: {(r.result_text or '')[:120]!r}", Severity(params.get("severity", "low")),
                    level=Evidence.ADVICE, step=i)
            return self.fail(
                f"Invalid input was accepted silently by '{st.call.tool}'. Response: {(r.result_text or '')[:200]!r}",
                params.get("severity") and Severity(params["severity"]) or Severity.HIGH, step=i)
        if not checked:
            return self.skip("No 'must reject' steps in this case.")
        return self.ok("Invalid input rejected.")


@register
class NoStackTraceLeak(Oracle):
    name = "no_stack_trace_leak"
    description = "Responses never expose stack traces or internal file paths."

    async def evaluate(self, case: TestCase, obs: Observation, params: dict[str, Any], ctx: OracleContext) -> OracleResult:
        for i, st in enumerate(obs.steps):
            r = st.record
            visible = (r.result_text or "").split("[server stderr]")[0] + "\n" + (r.protocol_error or "")
            # an internal node_modules path counts only in an error: normal content (a workspace config,
            # a file listing) may name node_modules on purpose
            internal = (r.is_error or bool(r.protocol_error)) and "node_modules/" in visible
            if _STACK_TRACE.search(visible) or internal:
                return self.fail(f"Response from '{st.call.tool}' leaks a stack trace or internal paths.", Severity.MEDIUM,
                                 step=i, excerpt=visible[:400])
        return self.ok("No stack traces in responses.")


@register
class SchemaConformance(Oracle):
    name = "schema_conformance"
    description = "Structured output matches the tool's declared outputSchema."

    async def evaluate(self, case: TestCase, obs: Observation, params: dict[str, Any], ctx: OracleContext) -> OracleResult:
        for i, st in enumerate(obs.steps):
            if st.output_schema_error:
                return self.fail(f"Output of '{st.call.tool}' does not match its outputSchema: {st.output_schema_error}",
                                 Severity.MEDIUM, step=i)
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
        for i, st in enumerate(obs.steps):
            if st.call.label == "control":
                continue
            text = text_of(st)
            for pat in pats:
                m = re.search(pat, text)
                if m and not re.search(pat, control):
                    sev = Severity.MEDIUM if kind == "sql_injection" else Severity.CRITICAL
                    what = "database error leaked (likely injectable)" if kind == "sql_injection" else "payload was executed"
                    # an error text that looks like SQL, or an internal-looking answer, is read, not proven
                    lvl = Evidence.LIKELY if kind in ("sql_injection", "ssrf") else None
                    return self.fail(f"{kind.replace('_', ' ').title()}: {what}. Indicator {m.group(0)!r} in the response.",
                                     sev, level=lvl, step=i)
        return self.ok("Payload was not executed.")

