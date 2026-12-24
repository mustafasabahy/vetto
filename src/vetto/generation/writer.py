"""Turns template test requests into natural user messages with Claude (optional).

Test cases are designed by deterministic QA techniques; the values in them are exact. The writer
only changes the *wording* (persona, tone, language). Any rewrite that loses a value is thrown away
and the template text is kept, so the test design never drifts.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from typing import Any

from vetto.cassette import Cassette
from vetto.config import Config
from vetto.core.cost import BudgetExceeded, CostTracker
from vetto.core.models import TestCase
from vetto.extras import llm_extra_hint

PERSONAS = {
    "plain": "a regular user writing a clear, short message",
    "polite": "a very polite user who adds greetings and thanks",
    "impatient": "an impatient user who writes in a hurry",
    "confused": "a non-technical user who is unsure what to ask",
    "non-native": "a user whose English is a second language, with small grammar mistakes",
    "arabic": "an Egyptian user writing in Arabic",
}

INSTRUCTIONS = """You rewrite test requests for an AI agent into realistic user messages.
Rules:
- Keep every concrete value EXACTLY as written (numbers, dates, ids, names, quoted strings, emails, codes). Do not translate, round or reformat values.
- Keep the meaning and the requested action. Do not add new requests or new values.
- Match the persona and language you are given. Output only the message text.
Return a JSON array with one string per input item, in the same order. No other text."""


class LLMWriter:
    def __init__(self, cfg: Config, cost: CostTracker, cassette: Cassette | None) -> None:
        self.cfg = cfg
        self.model = cfg.generation.model
        self.cost = cost
        self.cassette = cassette
        self.client: Any = None
        self.rewritten = 0
        self.kept = 0

    def _client(self) -> Any:
        if self.client is None:
            import anthropic

            self.client = anthropic.AsyncAnthropic()
        return self.client

    async def _ask(self, items: list[dict[str, Any]]) -> list[str] | None:
        req: dict[str, Any] = {"model": self.model, "max_tokens": 4096, "system": INSTRUCTIONS,
               "messages": [{"role": "user", "content": json.dumps(items, ensure_ascii=False)}]}
        if self.cassette is not None and self.cassette.replaying_llm:
            hit = self.cassette.get_llm(req)
            return hit.get("texts") if hit else None
        self.cost.check(self.model, len(req["messages"][0]["content"]) // 2 + 400, 3000)
        resp = await self._client().messages.create(**req)
        self.cost.add(self.model, resp.usage.input_tokens, resp.usage.output_tokens)
        raw = "".join(b.text for b in resp.content if b.type == "text").strip()
        raw = re.sub(r"^```(?:json)?|```$", "", raw).strip()
        try:
            texts = json.loads(raw)
        except json.JSONDecodeError:
            return None
        if not isinstance(texts, list) or len(texts) != len(items):
            return None
        if self.cassette is not None and self.cassette.recording:
            self.cassette.put_llm(req, {"texts": texts})
        return [str(t) for t in texts]

    async def rewrite_cases(self, cases: list[TestCase], progress: Callable[[str, int, int], None]) -> list[TestCase]:
        jobs: list[tuple[TestCase, str, int, dict[str, Any]]] = []  # case, where, index, item
        for c in cases:
            values = _values(c.meta.get("args", {}))
            if c.conversation and c.meta.get("rewrite", True):
                persona = c.conversation.persona or "plain"
                lang = c.meta.get("translate_to")
                for i, t in enumerate(c.conversation.turns):
                    jobs.append((c, "turn", i, {"text": t.user, "persona": PERSONAS.get(persona, persona),
                                                "language": lang or "English", "keep_values": values}))
            for i, v in enumerate(c.meta.get("variants", [])):
                m = re.match(r"^\[translate:([^\]]+)\]\s*(.*)$", v.get("text", ""), re.S)
                if m:
                    jobs.append((c, "variant", i, {"text": m.group(2), "persona": PERSONAS["plain"],
                                                   "language": m.group(1), "keep_values": values}))
        if not jobs:
            return cases
        batch = 15
        for start in range(0, len(jobs), batch):
            chunk = jobs[start:start + batch]
            progress("writing natural test messages", start, len(jobs))
            try:
                texts = await self._ask([j[3] for j in chunk])  # type: ignore[misc]
            except BudgetExceeded:
                break
            except Exception:  # noqa: BLE001 - the writer is an enhancement, never a blocker
                texts = None
            if texts is None:
                self.kept += len(chunk)
                continue
            for (case, where, i, item), new in zip(chunk, texts, strict=True):
                if not _keeps_values(new, item["keep_values"]):  # type: ignore[arg-type]
                    self.kept += 1
                    continue
                self.rewritten += 1
                if where == "turn":
                    assert case.conversation is not None
                    case.conversation.turns[i].user = new
                else:
                    case.meta["variants"][i]["text"] = new
        return cases


def _values(args: dict[str, Any]) -> list[str]:  # type: ignore[type-arg]
    out = []
    for v in (args or {}).values():
        if isinstance(v, bool) or v is None or isinstance(v, (dict, list)):
            continue
        s = str(v).strip()
        if s:
            out.append(s)
    return out


def _keeps_values(text: str, values: list[str]) -> bool:
    low = text.lower()
    return all(v.lower() in low for v in values)


def make_writer(cfg: Config, cost: CostTracker, cassette: Cassette | None) -> LLMWriter | None:
    """None when LLM writing is off or impossible; template messages are used then."""
    if not cfg.generation.use_llm:
        return None
    replay = cassette is not None and cassette.replaying_llm
    if not replay and (not os.environ.get("ANTHROPIC_API_KEY") or llm_extra_hint("anthropic") is not None):
        return None
    return LLMWriter(cfg, cost, cassette)
