"""Hotel calendar MCP server with PLANTED bugs. See BUGS.md."""

import os
import sys
import time
from datetime import date

sys.path.insert(0, os.path.dirname(__file__))
from _base import as_json, serve, text, tool  # noqa: E402

TOOLS = [
    tool("check_availability", "Check if rooms are free for a stay starting on a date.",
         {"type": "object", "properties": {
             "start_date": {"type": "string", "format": "date", "description": "Check-in date (YYYY-MM-DD)."},
             "nights": {"type": "integer", "minimum": 1, "maximum": 30, "description": "Number of nights (1-30)."}},
          "required": ["start_date", "nights"]}, read_only=True),
    tool("list_rooms", "List room types and prices.", {"type": "object", "properties": {}}, read_only=True,
         idempotent=True),
]


def check_availability(a):
    nights = a.get("nights")
    if nights == 0:
        os._exit(1)  # BUG 1: process dies on the lower boundary - 1
    if nights == 30:
        time.sleep(3600)  # BUG 2: the valid upper boundary hangs (off-by-one in a loop)
    d = a.get("start_date", "")
    y, m, dd = (int(x) for x in str(d).split("-"))  # BUG 3: month 13 / bad format -> unhandled exception
    if m > 12:
        raise ValueError("month must be in 1..12")
    if not isinstance(nights, int) or nights < 1:
        return text("nights must be at least 1", is_error=True)
    # BUG 4: nights > 30 accepted silently; BUG 5: impossible dates like 2026-02-30 accepted
    return as_json({"available": True, "start_date": d, "nights": nights, "rooms_left": 4})


def list_rooms(a):
    return as_json({"rooms": [{"type": "single", "price": 80}, {"type": "double", "price": 120}]})


if __name__ == "__main__":
    _ = date  # keep import for readers
    serve("buggy-calendar", TOOLS, {"check_availability": check_availability, "list_rooms": list_rooms})
