"""Everything a server offers besides tools: resources, resource templates, prompts and completion.

All of it is read-only by definition. A value vetto made up may be refused: that is not a finding, only a
crash, a hang or an internal error is. See docs/techniques/resources-prompts.md.
"""

from __future__ import annotations

from typing import Any

from vetto.core.models import (
    Expectation,
    OracleRef,
    SurfaceItem,
    TargetKind,
    TestCase,
    ToolCall,
    ToolSpec,
)
from vetto.core.offered import (
    COMPLETE,
    NO_PROMPT,
    NO_RESOURCE,
    PROMPT,
    READ,
    chosen,
    completion_args,
    matched,
)
from vetto.core.technique import GenerationContext, Technique, register
from vetto.rules import applies
from vetto.schema.analysis import tool_probes
from vetto.techniques._common import new_case, refs

ACCEPT, REJECT, ANY = Expectation.ACCEPT, Expectation.REJECT, Expectation.ANY
HANDLED = ("no_crash", "no_unhandled_exception", "no_stack_trace_leak")
ODD_VALUES = {"empty": "", "zero": "0", "negative": "-1", "4,000 characters": "a" * 4000, "Unicode": "مرحبا 🎉",
              "reserved characters": "a/b?c#d&e=%zz"}
PREFIXES = {"empty prefix": "", "one letter": "a", "4,000 characters": "a" * 4000, "Unicode prefix": "مرحبا 🎉"}


def _case(technique: str, title: str, rationale: str, calls: list[ToolCall], oracles: list[OracleRef]) -> TestCase:
    return new_case(technique, title, rationale, calls, oracles, tags=[technique, calls[0].tool])


def _odd_values(technique: str, spec: ToolSpec, base: dict[str, Any]) -> list[TestCase]:
    """One case for each argument, so that one missing check is one finding."""
    return [_case(technique, f"{spec.label} · {field}: unusual values",
                  "A caller can put any text here. It may be refused, but the handler must survive it.",
                  [ToolCall(tool=spec.name, method=spec.method, arguments={**base, field: v}, label=label)
                   for label, v in ODD_VALUES.items()], refs(*HANDLED))
            for field in spec.input_schema["properties"]]


@register
class Resources(Technique):
    name = "resources"
    title = "Resources"
    summary = "Reads every listed resource, fills in every template, and asks for a resource that does not exist."
    applies_to = frozenset({TargetKind.MCP_SERVER})
    order = 6

    def generate(self, ctx: GenerationContext) -> list[TestCase]:
        s = ctx.surface
        if s is None:
            return []
        out: list[TestCase] = []
        for r in chosen(s.resources, ctx.config):
            out.append(_case("resources", f"resource {r.id} · read", "A client reads what the server lists.",
                             [ToolCall(tool=r.id, method=READ, expect=ACCEPT)], refs(*HANDLED, "offered_answer", offered_answer={
                                 "mime": r.mime_type, "listed": True, "first": not out})))
        items = {t.id: t for t in s.templates}
        for spec in ctx.offered(READ):
            base = tool_probes(spec.input_schema, spec.name).base_args
            yours = ctx.config.examples.get(spec.name)
            # with a value that vetto made up among them, a refusal says nothing
            real = items[spec.name].confirmed or (yours is not None and set(base) <= set(yours))
            out.append(_case("resources", f"{spec.label} · read with usable values", "A client fills in the variables.",
                             [ToolCall(tool=spec.name, method=READ, arguments=base, expect=ACCEPT if real else ANY)],
                             refs(*HANDLED, "offered_answer", offered_answer={
                                 "mime": items[spec.name].mime_type, "first": not out, "example": bool(yours and real)})))
            out += _odd_values("resources", spec, base)
        # a server that lists nothing may have no resources at all, and a template that takes any uri has this one too
        if (s.resources or s.templates) and all(not t.unusable and matched(t.id, NO_RESOURCE) is None for t in s.templates):
            rule, codes = ("RES-ERR-002", [-32602]) if applies("RES-ERR-002", s.protocol_version) else ("RES-ERR-001", [-32002, -32602])
            out.append(_case("resources", "unknown resource uri", "A client must be able to tell 'not found' from an empty file.",
                             [ToolCall(tool=NO_RESOURCE, method=READ, expect=REJECT)],
                             refs(*HANDLED, "refuses", refuses={"rule": rule, "codes": codes})))
        return out


@register
class Prompts(Technique):
    name = "prompts"
    title = "Prompts"
    summary = "Gets every listed prompt with valid, missing, unknown and wrongly typed arguments."
    applies_to = frozenset({TargetKind.MCP_SERVER})
    order = 7

    def generate(self, ctx: GenerationContext) -> list[TestCase]:
        out: list[TestCase] = []
        for spec in ctx.offered(PROMPT):
            required, names = spec.input_schema["required"], list(spec.input_schema["properties"])
            base = {k: v for k, v in tool_probes(spec.input_schema, spec.name).base_args.items() if k in names}
            full = {**{n: p["examples"][0] for n, p in spec.input_schema["properties"].items()}, **base}

            def get(args: dict[str, Any], expect: Expectation = ANY, label: str = "", name: str = spec.name) -> ToolCall:
                return ToolCall(tool=name, method=PROMPT, arguments=args, expect=expect, label=label)

            real = set(required) <= set(ctx.config.examples.get(spec.name, {}))
            steps = [get(base, ACCEPT if real else ANY)] + ([get(full, label="with every optional argument")] if full != base else [])
            out.append(_case("prompts", f"{spec.label} · get with usable arguments", "A client shows what comes back to a model.",
                             steps, refs(*HANDLED, "offered_answer", offered_answer={"first": not out, "example": bool(real and base)})))
            if required:
                out.append(_case("prompts", f"{spec.label} · missing required argument",
                                 "The list says it is required, so a call without it is the caller's mistake to be told about.",
                                 [get({k: v for k, v in base.items() if k != n}, REJECT, f"without {n!r}") for n in required],
                                 refs(*HANDLED, "refuses", refuses={"rule": "PRM-ERR-002", "codes": [-32602]})))
            # only a crash or a hang counts: official SDKs answer -32603 to these before the server's own code runs
            wrong = [get({**base, n: v}, label=f"{n!r} is {what}") for n in names
                     for what, v in (("a number", 5), ("null", None), ("a list", ["a"]))]
            out.append(_case("prompts", f"{spec.label} · unknown argument and wrong types", "Any client can send these.",
                             [get({**base, "vetto_unknown": "x"}, label="unknown argument"), *wrong], refs("no_crash")))
            out += _odd_values("prompts", spec, base)
        if out:
            out.append(_case("prompts", "unknown prompt name", "A prompt that does not exist must be refused with an error.",
                             [ToolCall(tool=NO_PROMPT, method=PROMPT, expect=REJECT)],
                             refs(*HANDLED, "refuses", refuses={"rule": "PRM-ERR-001", "codes": [-32602]})))
        return out


@register
class Completion(Technique):
    name = "completion"
    title = "Completion"
    summary = "Asks for completions of every prompt argument and template variable, when the server declares them."
    applies_to = frozenset({TargetKind.MCP_SERVER})
    order = 8

    def generate(self, ctx: GenerationContext) -> list[TestCase]:
        s = ctx.surface
        if s is None or not s.declares("completions"):
            return []

        def ask(item: SurfaceItem, method: str, argument: str, value: str, expect: Expectation, label: str) -> ToolCall:
            return ToolCall(tool=item.id, method=COMPLETE, expect=expect, label=label,
                            arguments=completion_args(item, method, argument, value))

        out = [_case("completion", "completion · unknown references", "The reference comes from the client, so it can be wrong.",
                     [ask(SurfaceItem(id=NO_PROMPT), PROMPT, "x", "", REJECT, "unknown prompt"),
                      ask(SurfaceItem(id=NO_RESOURCE), READ, "x", "", REJECT, "unknown template")], refs(*HANDLED))]
        for method, items in ((PROMPT, s.prompts), (READ, s.templates)):
            for item in chosen(items, ctx.config):
                for name in (a["name"] for a in item.arguments):
                    out.append(_case(
                        "completion", f"completion of {'prompt' if method == PROMPT else 'template'} {item.id} · {name}",
                        "Clients ask while the user types.",
                        [ask(item, method, name, v, ACCEPT, label) for label, v in PREFIXES.items()],
                        refs(*HANDLED, "offered_answer", offered_answer={"first": len(out) == 1})))
        return out
