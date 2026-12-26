"""``vetto plan``: what a scan would call, and why it may. The server is started and asked for its lists, and nothing else.

``Rehearsal`` stands in for the server while the ordinary steps of a scan run. It writes down every call and answers with
stand-ins, so the plan comes from the same code as the scan and cannot promise something else.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any

from vetto.config import Config
from vetto.core.ledger import CREATE, DELETE, PATIENCE, Ledger, fields_of, purpose
from vetto.core.models import TOOL_CALL, Risk, ToolCallRecord, ToolSpec
from vetto.core.offered import COMPLETE
from vetto.harvest import noun_of
from vetto.safety import is_allowed
from vetto.schema.analysis import is_valid, resolve, tool_probes, types_of, valid_value


@dataclass
class Plan:
    tools: list[ToolSpec]
    calls: list[tuple[str, str, dict[str, Any]]] = field(default_factory=list)  # (method, tool or uri, arguments), in order
    instead: list[tuple[str, str, dict[str, Any]]] = field(default_factory=list)  # sent when a list shows no id
    stands_for: dict[str, str] = field(default_factory=dict)  # a value in the arguments that is not known yet -> what it will be
    why_not: dict[str, str] = field(default_factory=dict)  # tool -> why no call goes to it

    def shown(self, args: dict[str, Any]) -> str:
        text = json.dumps(args, ensure_ascii=False)
        for value, what in self.stands_for.items():
            text = text.replace(f'"{value}"', f"<{what}>").replace(value, f"<{what}>")
        return text


class Rehearsal:
    def __init__(self, plan: Plan, cfg: Config, book: Ledger) -> None:
        self.plan, self.cfg, self.book = plan, cfg, book
        self.made: list[dict[str, Any]] = []

    def later(self, what: str, schema: dict[str, Any], root: dict[str, Any], number: int = 0) -> Any:
        """A stand-in for a value that only an answer can give, as this schema wants it."""
        number = number or next((int(v) for v, said in self.plan.stands_for.items() if said == what and v.isdecimal()), 7_300_000_000_001 + len(self.plan.stands_for))
        choices = [number] if "integer" in types_of(schema) else [str(number), f"73000000-0000-4000-8000-{str(number)[-12:]}", valid_value(schema, root)[0]]
        value = next((v for v in choices if is_valid(v, {**schema, "$defs": root.get("$defs", {})})[0]), choices[-1])
        self.plan.stands_for[str(value)] = what
        return value

    async def call(self, tool: str, args: dict[str, Any], method: str = TOOL_CALL, timeout: float | None = None) -> tuple[ToolCallRecord, bool]:
        if method == TOOL_CALL and self.book.refuse(tool, args):
            return ToolCallRecord(tool=tool, is_error=True), True
        self.plan.calls.append((method, tool, json.loads(json.dumps(args))))
        rec = ToolCallRecord(tool=tool, arguments=args, structured=self._answer(tool, args))
        if method == COMPLETE:
            rec.raw = {"completion": {"values": [self.later("a value that the server's completion offers", {"type": "string"}, {})]}}
        return rec, True

    def _answer(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        spec = self.book.tools.get(name)
        if sc := next((s for s in self.book.scenarios if name in (s.create, s.get, s.update, s.delete, s.list)), None) if self.made or name in {s.create for s in self.book.scenarios} else None:
            if name == sc.create:
                self.made.append(new := {"next_cursor": self.later("the next page", {"type": "string"}, {}), **args})
                number = 7_300_000_100_000 + len(self.made)
                for t in (self.book.tools.get(n or "") for n in (sc.get, sc.update, sc.delete)):
                    for f, schema in fields_of(t)[0].items() if t else ():
                        if f not in args:
                            what = f"'{f}' from the answer of {name}"
                            new[f] = new[f.rsplit("_", 1)[-1]] = self.later(what, schema, t.input_schema if t else {}, number)
            this = next((m for m in self.made if any(v in m.values() for v in args.values())), self.made[-1])
            return {**this, "items": self.made}
        out: dict[str, Any] = {}  # a list: it gives the ids that other tools need
        for t in self.plan.tools if spec and not tool_probes(spec.input_schema, name).reference_fields else ():
            root = t.input_schema or {}
            for f in tool_probes(root, t.name).reference_fields if t.risk == Risk.SAFE else ():
                near = noun_of(name) in (noun_of(t.name), noun_of(f))
                schema = resolve((resolve(root, root).get("properties") or {}).get(f, {}), root)
                out |= {f: self.later(f"'{f}' from the answer of {name}", schema, root)} if near else {}
        return out


def lines(plan: Plan, cfg: Config, details: bool, again: str) -> list[tuple[str, str]]:
    """(text, style) for a person: counts first, and every argument only when asked for."""
    calls, other, by_tool = Counter[str](), Counter[str](), defaultdict[str, list[str]](list)
    for method, name, args in plan.calls:
        calls[name] += method == TOOL_CALL
        other[method] += method != TOOL_CALL
        if method == TOOL_CALL and (shown := plan.shown(args)) not in by_tool[name]:
            by_tool[name].append(shown)
    called = [t for t in plan.tools if calls[t.name]]
    out = [("vetto started the server and asked what it offers. It called no tool, read no resource and got no prompt.", "dim"),
           (f"A scan would make up to {calls.total()} tool calls, to {len(called)} of {len(plan.tools)} tools.", "bold")]
    kinds = {t.name: "Reads" if t.risk == Risk.SAFE else "Deletes" if t.risk == Risk.DESTRUCTIVE or purpose(t)[0] == DELETE else "Writes" for t in called}
    width = max([len(t.name) for t in called], default=0)
    for kind, style in (("Reads", "green"), ("Writes", "yellow"), ("Deletes", "red")):
        some = [t for t in called if kinds[t.name] == kind]
        out += [(f"{kind}: {len(some)} tool{'s' * (len(some) != 1)}", style)] if some else []
        for t in some:
            ok, why = is_allowed(t, cfg.safety)
            why = "" if why == "read-only" else why if ok else "only items that vetto makes itself in this run" + (
                ", with names that start with vetto-test" if purpose(t)[0] == CREATE else "")
            uses = [w for v, w in plan.stands_for.items() if any(f"<{w}>" in a for a in by_tool[t.name])]
            out.append((f"  {t.name:<{width}}  {calls[t.name]:>4} call{'s' * (calls[t.name] != 1):<1}  {'; '.join(filter(None, (why, 'with ' + ', '.join(uses[:3]) if uses else '')))}".rstrip(), ""))
            out += [(f"      {a}", "dim") for a in by_tool[t.name]] if details else []
    reasons = defaultdict[str, list[str]](list)
    for t in plan.tools:
        if not calls[t.name]:
            reasons[plan.why_not.get(t.name) or "vetto has no check for it"].append(t.name)
    out += [(f"Not called: {len(plan.tools) - len(called)} tools", "dim")] if reasons else []
    for why, names in reasons.items():
        out.append((f"  {', '.join(names if details else names[:4])}{f' and {len(names) - 4} more' if len(names) > 4 and not details else ''}: {why}", ""))
    out += [(f"Other requests: {', '.join(f'{n} {m}' for m, n in other.items() if n)}", "")] if other.total() else []
    again_ = [f"a call that looks like a fail is sent once more, to a newly started server (up to {cfg.runs.max_confirmations})"]
    again_ += [f"vetto reads again what does not show up at once, for up to {PATIENCE:g} seconds"] if any(kinds[t.name] != "Reads" for t in called) else []
    again_ += ["a scenario that breaks is played once more, with new items"] if cfg.scenarios else []
    again_ += ["some messages that break the rules of MCP on purpose. They call only tools that read"] if "protocol" in cfg.techniques else []
    again_ += [f"after each scenario vetto runs: {cfg.safety._written or cfg.safety.reset}"] if cfg.safety.reset else []
    out += [("Also:", ""), *((f"  {a}.", "") for a in again_)]
    if plan.instead and details:
        out.append(("When a list shows no id, these go out instead:", ""))
        out += [(f"  {name} {plan.shown(args)}", "dim") for _, name, args in plan.instead]
    return out if details else [*out, (f"Every argument: {again} --details", "dim")]
