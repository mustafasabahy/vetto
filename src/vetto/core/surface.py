"""The server surface: everything a server declares, listed once per scan.

A ``Surface`` (vetto.core.models) holds who the server is, the protocol version it negotiated, the
capabilities it declares and every tool, resource, resource template and prompt it lists, with each list
followed to its last page. It says what happened to each list too (pages, a repeated cursor, an error), so a
check or the coverage table can report it instead of guessing.

This module only walks and records. What a problem means is decided by the oracles in vetto.judges.spec.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from mcp.shared.uri_template import InvalidUriTemplate, UriTemplate

from vetto.core.models import ListWalk, SurfaceItem

# list method -> (key of the items in the result, capability that covers it, key that identifies an item)
LISTS: dict[str, tuple[str, str, str]] = {
    "tools/list": ("tools", "tools", "name"),
    "resources/list": ("resources", "resources", "uri"),
    "resources/templates/list": ("resourceTemplates", "resources", "uriTemplate"),
    "prompts/list": ("prompts", "prompts", "name"),
}
MODERN = "2026-07-28"  # first version without the initialize handshake
MAX_PAGES = 200
MAX_SECONDS = 60.0  # for one list
MAX_STALE_PAGES = 3  # pages in a row whose items were all listed before


@dataclass
class Page:
    """One page of a list: what the server sent, and the SDK's objection when it refused to parse it."""

    raw: dict[str, Any]
    parsed: Any = None
    refused: str | None = None


class ListFailure(Exception):
    """A list request that got no usable answer."""

    def __init__(self, message: str, code: int | None = None, *, timed_out: bool = False, died: bool = False) -> None:
        super().__init__(message)
        self.code, self.timed_out, self.died = code, timed_out, died


def raw_items(page: Page, method: str) -> list[dict[str, Any]]:
    """The items of one page as sent. Anything that is not a list of objects is left out."""
    items = page.raw.get(LISTS[method][0])
    return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []


PageFn = Callable[[str, str | None], Awaitable[Page]]


async def walk(page: PageFn, method: str, declared: bool, version: str) -> tuple[ListWalk, list[Page]]:
    """Follow one list to its end. Never raises: a failure is recorded in the ListWalk."""
    id_key = LISTS[method][2]
    w = ListWalk(method=method, declared=declared)
    pages: list[Page] = []
    cursor: str | None = None
    sent: set[str] = set()
    known: set[str] = set()
    stale = 0
    t0 = time.monotonic()
    while True:
        try:
            p = await page(method, cursor)
        except ListFailure as e:
            w.error, w.error_code, w.timed_out, w.died = str(e), e.code, e.timed_out, e.died
            break
        w.pages += 1
        w.refused = w.refused or p.refused
        scope = p.raw.get("cacheScope")
        if isinstance(scope, str) and scope not in w.cache_scopes:
            w.cache_scopes.append(scope)
        items = raw_items(p, method)
        ids = {str(i.get(id_key)) for i in items}
        fresh = bool(ids - known)
        if fresh or not items or not known:
            pages.append(p)
            w.items += len(items)
        known |= ids
        stale = 0 if fresh else stale + bool(ids)  # an empty page is allowed anywhere
        nxt = p.raw.get("nextCursor")
        # 2026-07-28: an empty string is a valid cursor. Before that, servers used it to say "no more".
        if nxt is None or (nxt == "" and version != MODERN):
            break
        nxt = str(nxt)
        if nxt in sent:
            w.repeated_cursor = nxt
            break
        if stale >= MAX_STALE_PAGES:
            w.stale_pages = stale
            break
        if w.pages >= MAX_PAGES or time.monotonic() - t0 > MAX_SECONDS:
            w.stopped = f"vetto stopped after {w.pages} pages ({w.items} items), and the list went on"
            break
        sent.add(nxt)
        cursor = nxt
    return w, pages


def items_of(pages: list[Page], method: str) -> list[SurfaceItem]:
    out: list[SurfaceItem] = []
    for raw in (i for p in pages for i in raw_items(p, method)):
        args = raw.get("arguments")
        item = SurfaceItem(
            id=str(raw.get(LISTS[method][2], "")), name=str(raw.get("name", "")),
            mime_type=raw["mimeType"] if isinstance(raw.get("mimeType"), str) else None,
            arguments=[a for a in args if isinstance(a, dict) and isinstance(a.get("name"), str)] if isinstance(args, list) else [])
        if method == "resources/templates/list":
            try:
                item.arguments = [{"name": n, "required": True} for n in UriTemplate.parse(item.id).variable_names]
            except InvalidUriTemplate as e:
                item.unusable = str(e)
        out.append(item)
    return out
