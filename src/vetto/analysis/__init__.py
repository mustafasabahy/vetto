"""Checks that read what a server says about itself. None of them calls a tool."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from vetto.core.models import Surface
from vetto.core.surface import LISTS

KINDS = {"tools/list": "tool", "resources/list": "resource", "resources/templates/list": "template", "prompts/list": "prompt"}
INSTRUCTIONS = "server instructions"


def label(kind: str, name: str) -> str:
    """How a title names an item: a prompt and a tool may share a name."""
    return name if kind in ("tool", "server") else f"{kind} {name}"


def declared(s: Surface) -> Iterator[tuple[str, str, dict[str, Any]]]:
    """(kind, name or uri, the item as the server sent it) for everything a model may get to read."""
    for method, items in s.raw.items():
        yield from ((KINDS[method], str(i.get(LISTS[method][2], "")), i) for i in items)
    if s.instructions:
        yield "server", INSTRUCTIONS, {"instructions": s.instructions}
