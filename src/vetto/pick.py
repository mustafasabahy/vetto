"""``vetto pick``: does an AI model pick the right tool?

The person writes a question and the tool that is right for it. The model gets the question and what the server says about
its tools, and vetto compares two names. No tool is called, and no model writes a question or judges an answer.

Where the questions go is said on the command line only. A vetto.yaml may have come with somebody else's folder, and must not
decide who gets a key.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx
import yaml

from vetto.config import Question, Redactor
from vetto.core.models import ToolSpec
from vetto.start import printable
from vetto.targets.http import is_local

NO_TOOL = "none"  # as the right answer to a question: the model should not use any tool
OLLAMA = "http://localhost:11434/v1"
# how the names of a company's models start -> its address, and the variable its own tools read the key from
HOSTS = ((re.compile(r"claude-"), "https://api.anthropic.com/v1", "ANTHROPIC_API_KEY"),
         (re.compile(r"gpt-(?!oss)|chatgpt-|o\d"), "https://api.openai.com/v1", "OPENAI_API_KEY"))
ATTEMPTS, AT_ONCE, WIDTH = 3, 4, 160
_BUSY = {408, 409, 429, 500, 502, 503, 504, 529}


def address(model: str, api: str | None) -> tuple[str, str | None]:
    """Where to ask this model, and the variable with the key. None: it is not known to need one."""
    if api:
        return api.rstrip("/"), next((key for _, url, key in HOSTS if urlsplit(url).hostname == urlsplit(api).hostname), None)
    return next(((url, key) for name, url, key in HOSTS if name.match(model)), (OLLAMA, None))


def refusal(api: str, key: str) -> str:
    """Why nothing may be sent to this address, or ""."""
    parts = urlsplit(api)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return "--api takes the address of an OpenAI-compatible API, such as http://localhost:11434/v1"
    if key and parts.scheme == "http" and not is_local(api):
        return f"{parts.hostname} is not on this computer, and http:// would send your key there for everyone on the way to read. Use https://"
    return ""


def offer(tools: Sequence[ToolSpec]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """The tools as the API takes them, and each name there -> the tool's own. MCP allows a dot and 128 characters, the APIs do not."""
    out: list[dict[str, Any]] = []
    own: dict[str, str] = {}
    for t in tools:
        short = re.sub(r"[^A-Za-z0-9_-]", "_", t.name)[:60] or "tool"
        name = next(n for n in (short, *(f"{short}_{i}" for i in range(2, len(tools) + 2))) if n not in own)
        own[name] = t.name
        schema = t.input_schema if t.input_schema.get("type") == "object" else {"type": "object", "properties": {}}
        out.append({"type": "function", "function": {"name": name, "description": t.description, "parameters": schema}})
    return out, own


def about(n: int) -> str:
    """A rough number as one: 4,218 is about 4,200."""
    return f"{round(n, 2 - len(str(n))):,}"


def tokens(questions: Sequence[Question], offered: list[dict[str, Any]], tries: int) -> int:
    """Four characters are roughly one token. The definitions go out again with every question."""
    return tries * sum(len(json.dumps(offered, ensure_ascii=False)) + len(q.ask) for q in questions) // 4


@dataclass
class Asked:
    question: Question
    picks: Counter[str] = field(default_factory=Counter)  # tool, or NO_TOOL -> how often
    failed: list[str] = field(default_factory=list)  # tries without an answer, and why. They say nothing about the server

    @property
    def result(self) -> str:
        right, all_ = self.picks[self.question.tool], self.picks.total()
        return "no answer" if not all_ else "always right" if right == all_ else "mixed" if right else "always wrong"


class NoAnswer(Exception):
    pass


def picked(reply: Any, own: dict[str, str]) -> str:
    """The first tool in the model's reply. A reply cut off before it named one is no answer."""
    try:
        choice = reply["choices"][0]
        calls = choice["message"].get("tool_calls") or []
        if calls:
            name = str(calls[0]["function"]["name"])
            return own.get(name, f"{name} (no such tool)")
        if choice.get("finish_reason") in ("length", "content_filter"):
            raise NoAnswer(f"the reply ended early ({choice['finish_reason']})")
    except (KeyError, IndexError, TypeError, AttributeError):
        raise NoAnswer("the reply is not one of an OpenAI-compatible API") from None
    return NO_TOOL


async def _ask(http: httpx.AsyncClient, body: dict[str, Any], own: dict[str, str], wait: float) -> str:
    for attempt in range(1, ATTEMPTS + 1):
        try:
            r = await http.post("chat/completions", json=body)
        except httpx.HTTPError as e:
            why, pause = f"{type(e).__name__} {e}".strip(), wait * attempt
        else:
            if r.status_code == 200:
                try:
                    return picked(r.json(), own)
                except ValueError:
                    raise NoAnswer("the reply is not JSON") from None
            why = f"HTTP {r.status_code}: {' '.join(r.text.split())[:300]}"
            if r.status_code not in _BUSY:
                break
            asked = r.headers.get("retry-after", "")
            pause = min(float(asked), 30) if re.fullmatch(r"\d+(\.\d+)?", asked) else wait * attempt
        if attempt < ATTEMPTS:
            await asyncio.sleep(pause)
    raise NoAnswer(why)


async def ask(questions: Sequence[Question], tools: Sequence[ToolSpec], model: str, api: str, key: str, tries: int,
              step: Callable[[int], None], timeout: float = 120, wait: float = 2) -> list[Asked]:
    """Every question ``tries`` times, each in a conversation of its own. When the first one gets no answer, the others are not sent."""
    offered, own = offer(tools)
    asked, hide = [Asked(q) for q in questions], Redactor([key])
    turn, done = asyncio.Semaphore(1 if is_local(api) else AT_ONCE), 0

    async def once(http: httpx.AsyncClient, a: Asked) -> None:
        nonlocal done
        async with turn:
            try:
                a.picks[await _ask(http, {"model": model, "messages": [{"role": "user", "content": a.question.ask}], "tools": offered}, own, wait)] += 1
            except NoAnswer as e:
                a.failed.append(hide.text(str(e)))
        done += 1
        step(done)

    async with httpx.AsyncClient(base_url=api + "/", timeout=timeout, headers={"Authorization": f"Bearer {key}"} if key else {}) as http:
        await once(http, asked[0])
        if not asked[0].failed:
            await asyncio.gather(*(once(http, a) for i, a in enumerate(asked) for n in range(tries) if i or n))
    return asked


def _short(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= WIDTH else text[:WIDTH - 1] + "…"


def report(asked: Sequence[Asked], tools: Sequence[ToolSpec]) -> list[tuple[str, str]]:
    """(line, style). Counts and the wrong picks, and no percentage: a few questions are not a measurement."""
    says = {t.name: _short(t.description) or "(no description)" for t in tools}
    count = Counter(a.result for a in asked)
    out = [(f"  {name:<14}{count[name]}", "") for name in ("always right", "mixed", "always wrong", "no answer") if count[name] or name != "no answer"]
    for a in asked:
        if a.picks and a.result != "always right":
            right, n = a.question.tool, a.picks.total()
            out += [("", ""), (f"\"{_short(a.question.ask)}\"", "bold"),
                    ("  picked: " + ", ".join(f"{name if name != NO_TOOL else 'no tool'} {c} of {n}" for name, c in a.picks.most_common()), ""),
                    (f"  right:  {right if right != NO_TOOL else 'no tool'}", "")]
            out += [(f"  {name} says: {says[name]}", "dim") for name in dict.fromkeys([right, *(p for p, _ in a.picks.most_common())]) if name in says]
        if a.failed:
            out += [("", ""), (f"\"{_short(a.question.ask)}\"", "bold"), (f"  no answer in {len(a.failed)} of {len(a.failed) + a.picks.total()} tries: {a.failed[0]}", "yellow")]
    return out


def draft(tools: Sequence[ToolSpec]) -> str:
    """A ``pick:`` block for this server, for a person to fill in."""
    lines = ["pick:"]
    for t in tools[:5]:
        name = yaml.safe_dump(t.name, allow_unicode=False, width=10**6).splitlines()[0]
        lines += [f"  # {_short(printable(t.description)) or 'no description'}", '  - ask: ""', f"    tool: {name}"]
    return "\n".join(lines)
