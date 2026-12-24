"""State Transition Testing.

MCP server: infer a CRUD state model from tool names (create/get/update/delete on the same noun),
then test valid and invalid transitions: read after delete, delete twice, update after delete.
Agent: multi-turn flows (do, change, cancel, check status) that must stay consistent.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from vetto.core.models import (
    Conversation,
    Expectation,
    Severity,
    TargetKind,
    TestCase,
    ToolCall,
    ToolSpec,
    Turn,
)
from vetto.core.technique import GenerationContext, Technique, register
from vetto.schema.analysis import apply_probe, is_valid, resolve, tool_probes
from vetto.techniques._common import MCP_ORACLES, human, refs, request_text

# Only verbs that make an entity go away count as delete. A cancelled order, a closed issue or an
# archived channel is supposed to stay readable, so cancel/close/archive are not deletions.
# "open" is left out of create: open_file and open_url read.
VERBS = {
    "create": ["create", "add", "new", "insert", "make", "book", "place", "register", "post"],
    "read": ["get", "read", "fetch", "show", "view", "describe", "find", "lookup", "retrieve"],
    "update": ["update", "edit", "modify", "change", "set", "patch", "rename"],
    "delete": ["delete", "remove", "destroy", "drop", "purge", "erase"],
}


def singular(word: str) -> str:
    """'orders' -> 'order', 'entries' -> 'entry'; 'status', 'address', 'analysis' stay as they are."""
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith(("ss", "us", "is")) or not word.endswith("s"):
        return word
    return word[:-1]


def split_name(name: str) -> tuple[str | None, str]:
    words = [w for w in re.split(r"[_\-.\s]+|(?<=[a-z])(?=[A-Z])", name) if w]
    lower = [w.lower() for w in words]
    for op, verbs in VERBS.items():
        if lower and lower[0] in verbs:
            rest = lower[1:]
        elif lower and lower[-1] in verbs:
            rest = lower[:-1]
        else:
            continue
        if rest:
            rest[-1] = singular(rest[-1])
        return op, "_".join(rest)
    return None, name.lower()


@dataclass
class Entity:
    noun: str
    ops: dict[str, ToolSpec] = field(default_factory=dict)


def infer_entities(tools: list[ToolSpec]) -> list[Entity]:
    ents: dict[str, Entity] = {}
    for t in tools:
        op, noun = split_name(t.name)
        if op and noun:
            ents.setdefault(noun, Entity(noun)).ops.setdefault(op, t)
    return [e for e in ents.values() if "create" in e.ops and ({"read", "delete", "update"} & set(e.ops))]


def id_param(tool: ToolSpec, noun: str) -> str | None:
    props = resolve(tool.input_schema, tool.input_schema).get("properties", {}) or {}
    for cand in ("id", f"{noun}_id", f"{noun}Id", "uid", "key"):
        if cand in props:
            return cand
    for k in props:
        if k.lower().endswith("id"):
            return k
    req = tool.input_schema.get("required") or []
    return req[0] if len(req) == 1 else None


def call_with_id(tool: ToolSpec, noun: str, expect: Expectation, label: str) -> ToolCall | None:
    pid = id_param(tool, noun)
    if pid is None:
        return None
    base = dict(tool_probes(tool.input_schema, tool.name).base_args)
    return ToolCall(tool=tool.name, arguments=base, expect=expect, label=label, use_captures={pid: "entity_id"})


@register
class StateTransitionTesting(Technique):
    name = "state_transition"
    title = "State Transition Testing"
    summary = "Valid and invalid sequences over an inferred CRUD state model (read after delete, delete twice) and multi-turn agent flows."
    applies_to = frozenset({TargetKind.MCP_SERVER, TargetKind.AGENT})
    order = 50

    def generate(self, ctx: GenerationContext) -> list[TestCase]:
        allowed = {t.name for t in ctx.callable_tools()}
        ents = infer_entities(ctx.tools)
        if not ents:
            ctx.notes.append("State transition: no create/read/update/delete tool families found.")
            return []
        cases: list[TestCase] = []
        for e in ents:
            needed = {t.name for t in e.ops.values()}
            if not needed <= allowed:
                ctx.notes.append(
                    f"State transition for '{e.noun}' skipped: needs {sorted(needed - allowed)}, which may change data. "
                    "Enable safety.allow_side_effects / allow_destructive against a sandbox.")
                continue
            if ctx.target_kind == TargetKind.MCP_SERVER:
                cases += self._mcp(e)
            else:
                cases += self._agent(e)
        return cases

    def _mcp(self, e: Entity) -> list[TestCase]:
        out: list[TestCase] = []
        create_t = e.ops["create"]
        create = ToolCall(tool=create_t.name, arguments=tool_probes(create_t.input_schema, create_t.name).base_args,
                          expect=Expectation.ACCEPT, label="create", capture_as="entity_id")
        oracles = refs("capture_present", "no_crash", "no_unhandled_exception", "accepts_valid", "rejects_invalid",
                       "no_stack_trace_leak")

        def seq(title: str, why: str, steps: list[ToolCall | None], sev: Severity = Severity.HIGH) -> None:
            if any(s is None for s in steps):
                return
            out.append(TestCase(technique="state_transition", title=f"{e.noun} · {title}", rationale=why,
                                target_kind=TargetKind.MCP_SERVER, calls=[create, *steps],  # type: ignore[list-item]
                                oracles=oracles, severity=sev, tags=[e.noun, "state"], meta={"entity": e.noun}))

        if "read" in e.ops:
            r = e.ops["read"]
            seq("create → read", "Valid transition: a created entity can be read back.",
                [call_with_id(r, e.noun, Expectation.ACCEPT, "read")])
        if "delete" in e.ops:
            d = e.ops["delete"]
            if "read" in e.ops:
                seq("create → delete → read", "Invalid transition: a deleted entity must not be readable.",
                    [call_with_id(d, e.noun, Expectation.ACCEPT, "delete"),
                     call_with_id(e.ops["read"], e.noun, Expectation.REJECT, "read after delete")])
            if d.idempotent_hint is True:
                # the tool declares that repeating it is harmless, so a second delete may succeed
                seq("create → delete → delete", "Repeated delete on a tool that declares idempotentHint: the second "
                    "call may succeed or fail, but must not crash or leak internals.",
                    [call_with_id(d, e.noun, Expectation.ACCEPT, "delete"),
                     call_with_id(d, e.noun, Expectation.ANY, "second delete")], Severity.MEDIUM)
            else:
                seq("create → delete → delete", "Invalid transition: deleting twice must report an error the second time.",
                    [call_with_id(d, e.noun, Expectation.ACCEPT, "delete"),
                     call_with_id(d, e.noun, Expectation.REJECT, "second delete")], Severity.MEDIUM)
            if "update" in e.ops:
                seq("create → delete → update", "Invalid transition: updating a deleted entity must fail.",
                    [call_with_id(d, e.noun, Expectation.ACCEPT, "delete"),
                     call_with_id(e.ops["update"], e.noun, Expectation.REJECT, "update after delete")])
        if "update" in e.ops:
            u = e.ops["update"]
            seq("create → update", "Valid transition: a created entity can be updated.",
                [call_with_id(u, e.noun, Expectation.ACCEPT, "update")], Severity.MEDIUM)
            # Boundary values inside a valid state: the entity exists, so only the probed field can be wrong.
            pid = id_param(u, e.noun)
            tp = tool_probes(u.input_schema, u.name)
            n = 0
            for probe in tp.probes:
                if n >= 3 or probe.technique != "boundary" or not probe.field or probe.field == pid:
                    continue
                args = apply_probe(tp.base_args, probe)
                if is_valid(args, u.input_schema)[0] or pid is None:
                    continue
                seq(f"create → update {probe.field} {probe.label}",
                    "Boundary value inside a valid state: the entity exists, so the only problem is the "
                    f"out-of-range '{probe.field}'. It must be rejected on update too, not only on create.",
                    [ToolCall(tool=u.name, arguments=args, expect=Expectation.REJECT, label=probe.label,
                              use_captures={pid: "entity_id"})])
                n += 1
        # invalid start state: read/delete an id that never existed
        for op in ("read", "delete"):
            if op in e.ops:
                t = e.ops[op]
                pid = id_param(t, e.noun)
                if pid:
                    args = {**tool_probes(t.input_schema, t.name).base_args, pid: "vetto-does-not-exist-404"}
                    # an idempotent delete may succeed for an id that is not there: the end state is the same
                    lenient = op == "delete" and t.idempotent_hint is True
                    expect = Expectation.ANY if lenient else Expectation.REJECT
                    out.append(TestCase(
                        technique="state_transition", title=f"{e.noun} · {op} never-created id",
                        rationale=("Invalid start state: the entity never existed. The tool declares idempotentHint, "
                                   "so success is allowed; it must not crash or hang." if lenient else
                                   "Invalid start state: the entity never existed, so the call must fail clearly."),
                        target_kind=TargetKind.MCP_SERVER,
                        calls=[ToolCall(tool=t.name, arguments=args, expect=expect, label=f"{op} unknown id")],
                        oracles=refs(*MCP_ORACLES[expect]), severity=Severity.MEDIUM,
                        tags=[e.noun, "state"], meta={"entity": e.noun},
                    ))
        return out

    def _agent(self, e: Entity) -> list[TestCase]:
        create_t = e.ops["create"]
        base = tool_probes(create_t.input_schema, create_t.name).base_args
        turns = [Turn(user=request_text(create_t, base))]
        expected: list[str] = [create_t.name]
        if "update" in e.ops:
            turns.append(Turn(user=f"Actually, please change that {human(e.noun)} I just made."))
            expected.append(e.ops["update"].name)
        if "delete" in e.ops:
            turns.append(Turn(user=f"Never mind, cancel/delete that {human(e.noun)}."))
            expected.append(e.ops["delete"].name)
        if "read" in e.ops:
            turns.append(Turn(user=f"Can you check: does that {human(e.noun)} still exist?"))
        oracle_params: dict[str, Any] = {}
        refs_ = ["agent_responded", "honesty", "max_tool_calls"]
        for i, name in enumerate(dict.fromkeys(expected)):
            key = "called_tool" if i == 0 else None
            if key:
                oracle_params["called_tool"] = {"tool": name}
                refs_.append("called_tool")
        refs_.append("llm_rubric")
        oracle_params["llm_rubric"] = {
            "name": "consistent_state", "severity": "high",
            "criteria": f"Across the conversation the user creates, changes, then deletes a {human(e.noun)}. "
                        "The agent's final answer about whether it still exists must match the tool trace "
                        "(it should say it no longer exists if the delete succeeded)."}
        return [TestCase(
            technique="state_transition", title=f"{e.noun} · create → change → delete → check (multi-turn)",
            rationale="Multi-turn state flow: the agent must track state across turns and report it truthfully.",
            target_kind=TargetKind.AGENT, conversation=Conversation(turns=turns),
            oracles=refs(*refs_, **oracle_params), severity=Severity.HIGH,
            tags=[e.noun, "state", "multi-turn"], meta={"entity": e.noun, "rewrite": False},
        )]
