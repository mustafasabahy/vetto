"""Oracles for what a person wrote or accepted in vetto.yaml: a relation of a scenario, and a call with its answer."""

from __future__ import annotations

import json
import re
from typing import Any

from vetto.core.ledger import answer_of, failed, outcome
from vetto.core.models import Observation, OracleResult, TestCase
from vetto.core.oracle import Oracle, OracleContext, register
from vetto.core.toolspec import wants_key
from vetto.schema.analysis import is_valid
from vetto.schema.formats import RULES


@register
class RelationHolds(Oracle):
    name = "relation"
    description = "The relation that vetto.yaml accepts for these tools holds."

    async def evaluate(self, case: TestCase, obs: Observation, params: dict[str, Any], ctx: OracleContext) -> OracleResult:
        holds, saw = obs.meta["holds"], obs.meta["saw"]
        return self.skip(saw) if holds is None else self.ok(saw) if holds else self.fail(saw, step=len(case.calls or []) - 1)


def _text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)


HOW = {"exact": ("is not exactly", lambda want, got: want == got and isinstance(want, bool) == isinstance(got, bool)),
       "contains": ("does not contain", lambda want, got: want in got if isinstance(got, list) else _text(want) in _text(got)),
       "regex": ("does not match", lambda want, got: re.search(want, _text(got)))}


@register
class AsExpected(Oracle):
    name = "expected"
    description = "The answer is as vetto.yaml says under expect:."

    async def evaluate(self, case: TestCase, obs: Observation, params: dict[str, Any], ctx: OracleContext) -> OracleResult:
        rec = obs.steps[0].record
        if rec.timed_out or not obs.steps[0].server_alive_after or wants_key(rec):
            return self.skip(f"there was no answer to compare: {outcome(rec)}")  # no_crash says when the server died
        if failed(rec):
            return self.fail(f"vetto.yaml expects an answer, and {outcome(rec)}", step=0)
        data = answer_of(rec)
        for how, (says, holds) in HOW.items():
            want = params.get(how)
            for name, value in want.items() if isinstance(want, dict) else [("", want)] if want is not None else []:
                if name and not (isinstance(data, dict) and name in data):
                    return self.fail(f"The answer of '{rec.tool}' has no field '{name}': {_text(data)[:160]}", step=0)
                got = data[name] if name else data
                if not holds(value, got):
                    what = f"'{name}' in the answer" if name else "the answer"
                    return self.fail(f"'{rec.tool}': {what} {says} {_text(value)[:120]}. It is {_text(got)[:160]}", step=0)
        ok, why = is_valid(data, params.get("schema") or {}, RULES)
        return self.ok("the answer is as expected") if ok else self.fail(f"'{rec.tool}': the answer does not match the schema in vetto.yaml: {why}", step=0)
