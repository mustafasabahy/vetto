"""Scenarios: create, read, update, list and delete one item of vetto's own, and see whether the answers fit together.

``draft`` guesses from names and schemas which tools belong together. A guess is never a finding: ``vetto init`` writes it as
comments, and only what a person took over into vetto.yaml is judged. What broke is played again in a fresh server process
with new items before it is a fail.
"""

from __future__ import annotations

import json
import re
from typing import Any

from vetto.config import NEEDS, Scenario
from vetto.core import ledger as led
from vetto.core.ledger import (
    CREATE,
    DELETE,
    READ,
    UPDATE,
    Item,
    Ledger,
    answer_of,
    body,
    failed,
    outcome,
    plain,
)
from vetto.core.models import (
    Observation,
    Risk,
    Severity,
    StepOutcome,
    TestCase,
    ToolCall,
    ToolCallRecord,
    ToolSpec,
)
from vetto.safety import words
from vetto.techniques._common import new_case, refs

HOLDS = {"comes back": "what create was given is what get shows",
         "update is kept": "get shows what the update changed, and the rest is as it was",
         "is listed": "the list shows the new item",
         "every page once": "page by page the list shows each item once. vetto makes three",
         "is gone": "after delete, the item is refused, missing or marked as deleted. Leave it out if a deleted item stays readable"}


def draft(tools: list[ToolSpec]) -> list[Scenario]:
    """Which tools work on the same kind of item, as far as names and schemas tell."""
    found: dict[str, dict[str, list[ToolSpec]]] = {}
    for t in tools:
        what, thing = led.purpose(t)
        if what == READ and t.risk == Risk.SAFE:
            what = "get" if led.own_fields(t, thing) else "list" if "list" in words(t.name) or thing.rsplit("_", 1)[-1] not in words(t.name) else ""
        elif led.why_never(t):
            continue
        found.setdefault(thing, {}).setdefault(what, []).append(t)
    out = []
    for thing, by in found.items():
        uses = {k: by[k][0].name for k in ("get", UPDATE, DELETE, "list") if k in by}
        paged = {plain(f) for t in by.get("list", [])[:1] for f in led.fields_of(t)[0]} & {n for names in led.PAGING[1:] for n in names}
        holds = [r for r, need in NEEDS.items() if set(need) <= set(uses) and (r != "every page once" or paged) and (r != "is gone" or {"get", "list"} & set(uses))]
        out += [Scenario.model_validate({"item": thing.replace("_", " "), CREATE: t.name, **uses, "holds": holds}) for t in by.get(CREATE, [])]
    return out


def as_yaml(scenarios: list[Scenario]) -> str:
    """The drafts as comments. Names come from the server, so each is one quoted line."""
    lines = ["# vetto guessed from the names which tools belong together. Nothing here is used until you take the \"# \" away.",
             "# Read each line first: what you accept is a rule, and a server that breaks it gets a FAIL.", "# scenarios:"]
    for s in scenarios:
        lines.append(f"#   - item: {json.dumps(s.item)}")
        lines += [f"#     {k}: {json.dumps(v)}" for k in (CREATE, "get", UPDATE, DELETE, "list") if (v := getattr(s, k))]
        lines += ["#     holds:", *(f"#       - {r}  # {HOLDS[r]}" for r in s.holds)] if s.holds else []
    return "\n".join(lines) + "\n"


def same(sent: Any, got: Any) -> bool:
    """Is it the same value, as an ordinary server may write it: trimmed, another case, 1 or 1.0 or "$1.00", text around it, more
    fields, another order. A date counts as the same: servers write one moment in many ways."""
    if isinstance(got, dict) and not isinstance(sent, dict):
        return any(same(sent, v) for v in got.values())
    if isinstance(sent, dict):
        have = {plain(k): v for k, v in got.items()} if isinstance(got, dict) else {}
        return bool(have) and all(plain(k) not in have or same(v, have[plain(k)]) for k, v in sent.items())
    if isinstance(sent, list):
        return all(any(same(v, g) for g in (got if isinstance(got, list) else re.split("[,;\n]", str(got)))) for v in sent)
    if got is None:
        return not sent
    if isinstance(sent, bool):  # a server may have its own word for it, so only a plain no to a yes counts, or a yes to a no
        return plain(got) not in (("false", "no", "0", "off", "") if sent else ("true", "yes", "1", "on"))
    if isinstance(sent, (int, float)):
        return any(float(n) == sent for n in re.findall(r"-?\d+(?:\.\d+)?(?:e[+-]?\d+)?", str(got).replace(",", "")))
    return bool(re.match(r"\d{4}-\d\d-\d\d|\d\d:\d\d", sent)) or (plain(sent) in plain(got) if len(plain(sent)) > 3 else plain(sent) == plain(got))


_HIDDEN = {"password", "secret", "token", "pin"}  # an ordinary server shows stars instead


def _show(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= 80 else text[:77] + "..."


def differs(want: dict[str, Any], rec: ToolCallRecord, before: dict[str, Any]) -> tuple[list[str], bool]:
    """(the fields that are not as they should be, whether the answer shows any of them). ``before``: what was shown last time,
    so a field that is missing now is a difference too."""
    have = body(want, answer_of(rec))
    seen = {k: v for k, v in want.items() if plain(k) in {**have, **before} and not _HIDDEN & set(words(k))}
    return [f"'{k}' should be {_show(v)} and is {_show(have.get(plain(k)))}" for k, v in seen.items() if not same(v, have.get(plain(k)))], bool(have and seen)


class Play:
    """One go through a scenario with new items: every step, and what became of each relation."""

    def __init__(self, sc: Scenario, book: Ledger) -> None:
        self.sc, self.book = sc, book
        self.steps: list[StepOutcome] = []
        self.said: dict[str, tuple[bool | None, str, int]] = {}  # relation -> (it holds, or None; what vetto saw; steps until then)
        self.left_out: dict[str, str] = {}  # tool -> why it was not called
        self.stopped = ""  # why the steps ended early

    def decide(self, relation: str, holds: bool | None, saw: str, took: float = 0) -> None:
        late = f" vetto looked for {took:.0f} s." if holds is False and took else f". It took {took:.1f} s to show up." if took else ""
        self.said[relation] = holds, saw + late, len(self.steps)

    async def run(self) -> None:
        sc, book, steps = self.sc, self.book, self.steps
        if sc.list:  # what is there already is not vetto's
            for answer in (await book.pages(sc, steps, lambda answer: True))[0]:
                book.foreign |= {(led.thing_of(sc.item), i) for i in led.ids_in(answer)}
        items = [await book.create(sc, steps, f"item{n or ''}") for n in range(3 if "every page once" in sc.holds else 1)]
        item = items[0]
        if item.state == "not made":
            self.left_out[sc.create] = item.why
            return
        before = await self._comes_back(item)
        if "is listed" in sc.holds or (sc.list and item.ids and not item.sure):  # a list can also show that the id is the new item's
            (found, why), took = await book.settle(steps, lambda: book.listed(item, steps), lambda x: x[0] or bool(x[1]))
            self.decide("is listed", True if found else None if why else False,
                        f"{sc.list} shows the new item" if found else why or f"{sc.create} made it, and {sc.list} does not show it.", took)
        if "every page once" in sc.holds:
            await self._pages([i for i in items if i.state != "not made"])
        if sc.update:
            await self._update(item, before)
        if sc.delete:
            at, took = len(steps), await book.remove(item, steps)
            if sc.delete not in {st.call.tool for st in steps[at:]}:
                self.left_out[sc.delete] = item.why or f"the item was {item.state} before vetto called it"
            self.decide("is gone", {"there": False, "unknown": None}.get(item.state, True) if item.deleted else None,
                        f"{sc.delete} answered without an error, and {sc.get if item.readable else sc.list} still shows the item."
                        if item.deleted and item.state == "there" else f"the item is {item.state}" if item.state in led.GONE else item.why, took)

    async def _comes_back(self, item: Item) -> dict[str, Any]:
        """Reads the new item back, which also shows that it is vetto's. Returns the fields that get shows."""
        name, sure = self.sc.get, item.sure
        want = "comes back" in self.sc.holds or not sure
        rec, took = await self.book.settle(self.steps, lambda: self.book.look(item, self.steps), lambda r: r is None or not want or not (
            failed(r) or differs(item.sent, r, {})[0]) and item.shows(answer_of(r)))
        if rec is None or failed(rec):
            self.decide("comes back", False if rec and led.refused(rec) and item.sure else None,
                        f"{self.sc.create} made it, and {outcome(rec)}" if rec else item.why or f"vetto has nothing to call {name} with", took)
            return {}
        wrong, seen = differs(item.sent, rec, {})
        seen = seen or item.shows(answer_of(rec))
        if not sure and not item.sure:  # perhaps it is another item, and then its fields prove nothing
            self.decide("comes back", None, item.why, took)
            return {}
        self.decide("comes back", not wrong if seen else None, f"After {self.sc.create}, {name} shows: {'; '.join(wrong)}." if wrong else
                    f"{name} shows what was sent" if seen else f"{name} shows none of the fields that were sent", took)
        return body(item.sent, answer_of(rec))

    async def _pages(self, items: list[Item]) -> None:
        def where(pages: list[Any]) -> list[list[int]]:
            return [[n for n, page in enumerate(pages, 1) if i.named_in(page)] for i in items]

        (pages, why), took = await self.book.settle(self.steps, lambda: self.book.pages(self.sc, self.steps, small=True),
                                                    lambda x: bool(x[1]) or all(len(w) == 1 for w in where(x[0])))
        wrong = [f"{i.marks[0]} is on {f'the pages {w}' if w else 'no page'}" for i, w in zip(items, where(pages), strict=True) if len(w) != 1]
        why = why or ("everything fitted on one page" if len(pages) < 2 else "") or next(
            (b for i, w in zip(items, where(pages), strict=True) if not w and (b := self.book.blind(i, pages))), "")
        self.decide("every page once", None if why else not wrong,
                    why or f"{self.sc.list} was read in {len(pages)} pages. {'; '.join(wrong) or 'Each new item is on one of them'}.", took)

    async def _update(self, item: Item, before: dict[str, Any]) -> None:
        name, book = str(self.sc.update), self.book
        args, uses, why = book.fill(book.tools[name], UPDATE, item.thing, item)
        new = {k: v for k, v in args.items() if k not in led.own_fields(book.tools[name], item.thing) and k not in uses}
        item.marks = led.OURS.findall(json.dumps(new)) + item.marks  # before the call: the scan may be stopped while it runs
        rec = None if why else await book.send(name, args, uses, self.steps)
        if rec is None or failed(rec):
            self.left_out |= {name: why} if why else {}
            self.decide("update is kept", None, outcome(rec) if rec else why)
            return
        was = {k: item.sent[k] for k in new if k in item.sent}
        item.data |= {plain(k): v for d in ({**new}, *led.dicts(answer_of(rec))) for k, v in d.items()}
        # what the update did not name has to stay, as far as get showed it as it was sent
        item.sent = {**{k: v for k, v in item.sent.items() if plain(k) in before and same(v, before[plain(k)])}, **new}

        def wrong(r: ToolCallRecord) -> list[str]:
            text = plain(answer_of(r)) if isinstance(answer_of(r), str) else ""
            return differs(item.sent, r, before)[0] + [f"'{k}' should be {_show(new[k])} and is still {_show(v)}" for k, v in was.items()
                                                       if isinstance(v, str) and plain(v) in text and plain(new[k]) not in text]

        got, took = await book.settle(self.steps, lambda: book.look(item, self.steps), lambda r: r is None or "update is kept" not in self.sc.holds
                                      or not (failed(r) or wrong(r)))
        if got is None or failed(got):
            self.decide("update is kept", False if got and led.refused(got) and item.readable else None, f"After {name}, {outcome(got)}" if got else item.why, took)
            return
        seen = differs(new, got, {})[1] or item.shows(answer_of(got))
        self.decide("update is kept", not wrong(got) if seen else None, f"After {name}, {self.sc.get} shows: {'; '.join(wrong(got))}." if seen and wrong(got) else
                    f"{self.sc.get} shows the change" if seen else f"{self.sc.get} shows none of the fields that {name} was given", took)

    def cases(self) -> list[tuple[TestCase, str]]:
        """(a case, the relation or the tool it is about) for everything this scenario can tell."""
        sc, calls, end = self.sc, _repeatable(self.steps), (None, "", len(self.steps))
        out = [(new_case("scenarios", f"{sc.item} · {relation}", f"Accepted in vetto.yaml: {HOLDS[relation]}.", _repeatable(self.steps[:self.said.get(relation, end)[2]]),
                         refs("relation"), severity=Severity.HIGH, tags=[sc.item], meta={"tool": sc.create}), str(relation)) for relation in sc.holds]
        for name in dict.fromkeys(filter(None, (sc.create, sc.update, sc.delete))):
            last = max((i for i, c in enumerate(calls, 1) if c.tool == name), default=0)
            out.append((new_case("scenarios", f"{name} · a valid call, on an item of vetto's own", "Valid input gets an answer, not a crash.", calls[:last],
                                 refs("no_crash", "no_unhandled_exception", "no_stack_trace_leak", "schema_conformance"), tags=[name],
                                 meta={"tool": name, "own": True}), name))
        return out

    def observed(self, about: str) -> Observation:
        """What the case about one relation or tool is judged by."""
        why = self.stopped or next(iter(self.left_out.values()), "vetto did not get that far")
        if about in self.sc.holds:
            holds, saw, n = self.said.get(about, (None, why, len(self.steps)))
            return Observation(steps=self.steps[:n], meta={"holds": holds, "saw": saw})
        return Observation(steps=[st for st in self.steps if st.call.tool == about], meta={"saw": self.left_out.get(about, why)})


def _repeatable(steps: list[StepOutcome]) -> list[ToolCall]:
    """The steps for vetto replay: ids come from the answers, and the names are the same in every scan."""
    names: dict[str, str] = {}
    out: list[ToolCall] = []
    for st in steps:
        args = json.dumps({k: v for k, v in st.call.arguments.items() if k not in st.call.use_captures})
        for m in led.OURS.findall(args):
            args = args.replace(m, names.setdefault(m, f"vetto-test-{len(names) + 1:02d}".replace("-", "-" if "-" in m else "")))
        call = st.call.model_copy(update={"arguments": json.loads(args)})
        out += [call] if call not in out[-1:] else []
    return out
