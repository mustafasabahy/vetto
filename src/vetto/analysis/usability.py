"""Tips that make a server easier to use for a model. They are an opinion, so they never change a verdict, an exit code, a lock
file or the list of findings."""

from __future__ import annotations

import json
import re
from typing import Any

from vetto.analysis import KINDS, declared
from vetto.core.models import Surface
from vetto.core.surface import LISTS
from vetto.safety import words

LONG = 4000  # characters of one description
CHARS_PER_TOKEN = 4  # the usual rule of thumb for English and JSON; every model counts a little differently


def some(names: list[str], limit: int = 6) -> str:
    return ", ".join(names[:limit]) + (f" and {len(names) - limit} more" if len(names) > limit else "")


def _fields(tool: dict[str, Any]) -> dict[str, Any]:
    schema = tool.get("inputSchema")
    fields = schema.get("properties") if isinstance(schema, dict) else None
    return fields if isinstance(fields, dict) else {}


def _undocumented(tool: dict[str, Any]) -> list[str]:
    """Parameters nobody explains: neither in the schema nor by name in the tool's own description."""
    said = set(re.findall(r"\w+", str(tool.get("description") or "")))
    return [k for k, v in _fields(tool).items() if not (isinstance(v, dict) and str(v.get("description") or "").strip()) and k not in said]


def tips(s: Surface) -> list[str]:
    out = []
    listed: dict[str, dict[str, dict[str, Any]]] = {kind: {} for kind in KINDS.values()}
    for kind, name, item in declared(s):
        listed.setdefault(kind, {}).setdefault(name, item)
    tools = listed["tool"]
    for kind, items in listed.items():
        if kind != "server" and (bare := [n for n, i in items.items() if not str(i.get("description") or "").strip()]):
            use = "chooses a tool by its description" if kind == "tool" else "has only the name to go by"
            out.append(f"{len(bare)} of {len(items)} {kind}{'s' * (len(items) != 1)} {'has' if len(bare) == 1 else 'have'} no description: "
                       f"{some(bare)}. A model {use}.")
    fields = [f"{n}.{f}" for n, t in tools.items() for f in _undocumented(t)]
    if fields:
        total = sum(len(_fields(t)) for t in tools.values())
        out.append(f"{len(fields)} of {total} parameters {'has' if len(fields) == 1 else 'have'} no description: {some(fields)}. "
                   "Say what each one means, and give an example.")
    alike: dict[tuple[str, ...], list[str]] = {}
    for name in tools:
        alike.setdefault(tuple(sorted(w.removesuffix("s") for w in words(name))), []).append(name)
    out += [f"The tools {some(same)} have nearly the same name. A model mixes them up easily." for key, same in alike.items() if key and len(same) > 1]
    said: dict[str, list[str]] = {}
    for name, tool in tools.items():
        said.setdefault(" ".join(str(tool.get("description") or "").split()), []).append(name)
    out += [f"The tools {some(same)} have the same description. A model cannot tell them apart by it." for text, same in said.items() if text and len(same) > 1]
    if long := [f"{n} ({len(str(i['description'])):,} characters)" for items in listed.values() for n, i in items.items()
                if len(str(i.get("description") or "")) > LONG]:
        out.append(f"Very long descriptions: {some(long)}. A model reads them before every answer.")
    return out


def size(s: Surface) -> str:
    """How much room the list of tools takes in front of a model."""
    items = s.raw.get("tools/list") or []
    if not items:
        return ""
    chars, *sizes = (len(json.dumps(x, ensure_ascii=False, separators=(",", ":"))) for x in ({LISTS["tools/list"][0]: items}, *items))
    top = ", ".join(f"{items[i].get('name')} ({sizes[i]:,})" for i in sorted(range(len(items)), key=lambda i: -sizes[i])[:3])
    return f"The list of {len(items)} tool{'s' * (len(items) != 1)} is about {max(1, round(chars / CHARS_PER_TOKEN, -1 if chars > 400 else 0)):,.0f} tokens " \
           f"long ({chars:,} characters divided by {CHARS_PER_TOKEN}). A model reads all of it before it starts.{f' The biggest tools: {top}.' if len(items) > 3 else ''}"
