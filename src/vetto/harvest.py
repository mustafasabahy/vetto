"""ID harvesting: real identifiers for tools that need them.

A generated base input for ``get_note(note_id)`` is a made-up id the server rightly rejects, so every
"must accept" check for that tool is skipped. Before cases are generated, vetto calls the read-only
tools that need no arguments (``list_notes``, ``search_docs`` with defaults), collects identifier
values from their JSON results, and uses a matching one as the base input of each tool that takes an
identifier. A value from the user's ``examples`` always wins.

Only identifiers are kept (never the rest of a response), only read-only tools the safety policy already
allows are called or fed, and the number of calls is capped. Harvested values are real data, so reports
show them as ``<harvested:...>`` unless ``harvest.show_values`` is on.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from vetto.config import Config
from vetto.core.models import Risk, Surface, SurfaceItem, ToolCallRecord, ToolSpec
from vetto.core.offered import COMPLETE, PROMPT, READ, chosen, completion_args, completion_values, matched
from vetto.safety import is_allowed, words
from vetto.schema.analysis import is_valid, resolve, tool_probes, types_of

CallFn = Callable[[str, dict[str, Any]], Awaitable[tuple[ToolCallRecord, bool]]]

# keys whose values identify something; "name" and "title" are left out (labels, not keys)
_ID_KEY = re.compile(r"(?i)^(id|uuid|key|slug|handle|ref|path|file|filename)$|_(id|uuid|key|slug|path)$|[a-z](Id|Uuid|Key)$")
_LIST_VERBS = frozenset({"list", "search", "find", "query", "browse", "all", "recent", "get", "fetch", "show"})
_MAX_VALUES_PER_KEY = 5


@dataclass
class Harvest:
    # key name -> [(value, noun of the list it came from)]
    values: dict[str, list[tuple[Any, str]]] = field(default_factory=dict)
    sources: dict[str, str] = field(default_factory=dict)  # tool that needs an id -> producer tool
    examples: dict[str, dict[str, Any]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def add(self, key: str, value: Any, noun: str) -> None:
        bucket = self.values.setdefault(key, [])
        if len(bucket) < _MAX_VALUES_PER_KEY and all(v != value for v, _ in bucket):
            bucket.append((value, noun))


def singular(word: str) -> str:
    """'orders' -> 'order', 'entries' -> 'entry'; 'status', 'address', 'analysis' stay as they are."""
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith(("ss", "us", "is")) or not word.endswith("s"):
        return word
    return word[:-1]


def noun_of(tool_name: str) -> str:
    """'list_notes' -> 'note', 'getNoteById' -> 'note', 'chroma_get_documents' -> 'document'."""
    ws = [w for w in words(tool_name) if w not in _LIST_VERBS and w not in ("by", "id", "ids", "one", "single")]
    return singular(ws[-1]) if ws else ""


def _json_of(rec: ToolCallRecord) -> Any:
    if rec.structured is not None:
        return rec.structured
    body = (rec.result_text or "").split("[server stderr]")[0].strip()
    if not body.startswith(("{", "[")):
        return None
    try:
        return json.loads(body)
    except ValueError:
        return None


def collect(data: Any, noun: str, into: Harvest, depth: int = 0) -> None:
    """Identifier values in a JSON result. A list under a key ("notes": [...]) names the noun."""
    if depth > 6:
        return
    if isinstance(data, dict):
        for k, v in data.items():
            if isinstance(v, (str, int)) and not isinstance(v, bool) and _ID_KEY.search(k) and str(v).strip():
                into.add(k, v, noun)
            elif isinstance(v, (dict, list)):
                collect(v, singular(k.lower()) if isinstance(v, list) else noun, into, depth + 1)
    elif isinstance(data, list):
        for item in data[:50]:
            collect(item, noun, into, depth + 1)


def _producers(tools: list[ToolSpec], cfg: Any) -> list[ToolSpec]:
    out = []
    for t in tools:
        if t.risk != Risk.SAFE or not is_allowed(t, cfg.safety)[0]:
            continue
        tp = tool_probes(t.input_schema, t.name)
        if tp.reference_fields or not tp.base_confident:
            continue  # it needs an id itself, or vetto cannot build a valid input for it
        out.append(t)
    # list-style names first: they are the ones that return many ids
    return sorted(out, key=lambda t: (0 if set(words(t.name)) & {"list", "search", "all", "browse"} else 1, t.name))


def _pick(param: str, schema: dict[str, Any], tool_noun: str, h: Harvest) -> Any | None:
    want = set(types_of(schema)) or {"string"}

    def fits(v: Any) -> bool:
        return ("integer" in want and isinstance(v, int)) or ("string" in want and isinstance(v, str)) or \
            ("number" in want and isinstance(v, (int, float)))

    p = param.lower()
    p_noun = singular(re.sub(r"(?i)(_?(id|uuid|key|slug|path))$", "", param).strip("_").lower()) or tool_noun
    # 1. the same key ("note_id" in the list and in the tool)  2. a plain "id" of the same noun
    for key, vals in h.values.items():
        if key.lower() == p:
            for v, _ in vals:
                if fits(v):
                    return v
    for key, vals in h.values.items():
        if key.lower() in ("id", "uuid", "key", "slug"):
            for v, noun in vals:
                if fits(v) and noun and noun in (p_noun, tool_noun):
                    return v
    return None


async def harvest(call: CallFn, tools: list[ToolSpec], cfg: Any, max_calls: int = 8) -> Harvest:
    h = Harvest()
    consumers = []
    for t in tools:
        # one hop, read into read: a harvested id is never fed into a tool that writes or deletes
        if t.name in (cfg.examples or {}) or t.risk != Risk.SAFE or not is_allowed(t, cfg.safety)[0]:
            continue
        tp = tool_probes(t.input_schema, t.name)
        if tp.reference_fields:
            consumers.append((t, tp))
    if not consumers:
        return h
    producer_of: dict[str, str] = {}
    for t in _producers(tools, cfg)[:max_calls]:
        rec, _alive = await call(t.name, tool_probes(t.input_schema, t.name).base_args)
        if rec.is_error or rec.protocol_error or rec.timed_out:
            continue
        before = {k: len(v) for k, v in h.values.items()}
        collect(_json_of(rec), noun_of(t.name), h)
        for k, v in h.values.items():
            if len(v) > before.get(k, 0):
                producer_of.setdefault(k, t.name)
    if not h.values:
        return h
    for t, tp in consumers:
        root = t.input_schema or {}
        props = resolve(root, root).get("properties", {}) or {}
        args = dict(tp.base_args)
        used = []
        for param in tp.reference_fields:
            picked = _pick(param, resolve(props.get(param, {}), root), noun_of(t.name), h)
            if picked is not None:
                args[param] = picked
                used.append(param)
        if used and is_valid(args, root)[0]:
            h.examples[t.name] = args
            src = next((producer_of[k] for k in h.values if k in producer_of), "")
            h.sources[t.name] = src
    if h.examples:
        shown = ", ".join(f"{name} (from {h.sources[name]})" if h.sources.get(name) else name for name in h.examples)
        h.notes.append(f"Used real identifiers returned by the server as base input for: {shown}. "
                       "Set examples in vetto.yaml to choose them yourself, or harvest: false to turn this off.")
    return h


async def known_values(call: Callable[..., Awaitable[tuple[ToolCallRecord, bool]]], surface: Surface, cfg: Config) -> list[str]:
    """Real values for template variables and prompt arguments, stored on each item: from a listed resource the
    template matches, else the first one the server's own completion offers. Returns the completed ones."""
    completed: list[str] = []
    todo: list[tuple[str, SurfaceItem]] = [(PROMPT, p) for p in chosen(surface.prompts, cfg)]
    for t in chosen(surface.templates, cfg):
        t.values = next((v for r in surface.resources if (v := matched(t.id, r.id)) and all(v.values())), {})
        t.confirmed = bool(t.values)
        todo += [] if t.confirmed else [(READ, t)]
    for method, item in todo if cfg.harvest.enabled and surface.declares("completions") else []:
        for name in (a["name"] for a in item.arguments):
            rec, _alive = await call(item.id, completion_args(item, method, name, ""), COMPLETE)
            if rec.timed_out or rec.protocol_error_code == -32601:
                return completed
            if value := next((v for v in completion_values(rec.raw) if isinstance(v, str) and v), None):
                item.values[name] = value
                completed.append(value)
    return completed
