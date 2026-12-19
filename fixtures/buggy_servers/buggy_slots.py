"""Booking slots MCP server with PLANTED multipleOf bugs. See BUGS.md."""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from _base import as_json, serve, text, tool  # noqa: E402


def field(name, kind, lo, hi, step):
    return {"type": "object", "properties": {
        name: {"type": kind, "minimum": lo, "maximum": hi, "multipleOf": step, "description": f"The {name} to check."}},
        "required": [name]}


def number(a, name, lo, hi):
    value = a.get(name)
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and lo <= value <= hi
    return value if ok else None


def check_duration(a):
    minutes = number(a, "minutes", 10, 100)
    if minutes is None or not isinstance(minutes, int):
        return text("minutes must be an integer from 10 to 100", is_error=True)
    return as_json({"minutes": minutes // 15 * 15})  # BUG 1: rounds 59 down to 45 and says nothing


def check_price(a):
    price = number(a, "price", 0, 5)
    if price is None:
        return text("price must be a number from 0 to 5", is_error=True)
    if price % 0.1 != 0:  # BUG 2: 0.3 % 0.1 is 0.09999999999999998
        return text("price must be a multiple of 0.1", is_error=True)
    return as_json({"price": price})


TOOLS = [
    tool("check_duration", "Check whether a meeting length fits the slots.", field("minutes", "integer", 10, 100, 15), read_only=True,
         idempotent=True),
    tool("check_price", "Check whether a price is allowed.", field("price", "number", 0, 5, 0.1), read_only=True, idempotent=True),
]

if __name__ == "__main__":
    serve("buggy-slots", TOOLS, {"check_duration": check_duration, "check_price": check_price})
