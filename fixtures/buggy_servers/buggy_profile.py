"""Profile MCP server with PLANTED string length bugs. See BUGS.md.

JSON Schema counts Unicode code points. Each tool here counts something else. With plain ASCII text
all of them look correct.
"""

import os
import sys
import unicodedata

sys.path.insert(0, os.path.dirname(__file__))
from _base import as_json, serve, text, tool  # noqa: E402


def utf16_units(s):
    return len(s.encode("utf-16-le")) // 2  # BUG 1: what JavaScript's "length" returns


def utf8_bytes(s):
    return len(s.encode("utf-8"))  # BUG 2


def visible_characters(s):
    return sum(1 for c in s if not unicodedata.combining(c))  # BUG 3


def field(name, lo, hi):
    return {"type": "object", "properties": {
        name: {"type": "string", "minLength": lo, "maxLength": hi, "description": f"The {name} to show."}},
        "required": [name]}


def checked(name, lo, hi, count):
    def handler(a):
        value = a.get(name)
        if not isinstance(value, str):
            return text(f"{name} must be a string", is_error=True)
        if not lo <= count(value) <= hi:
            return text(f"{name} must be {lo} to {hi} characters long", is_error=True)
        return as_json({name: value})
    return handler


TOOLS = [
    tool("check_name", "Check a display name.", field("name", 3, 10), read_only=True, idempotent=True),
    tool("preview_bio", "Preview a short bio.", field("bio", 1, 20), read_only=True, idempotent=True),
    tool("preview_status", "Preview a status line.", field("status", 4, 10), read_only=True, idempotent=True),
]

if __name__ == "__main__":
    serve("buggy-profile", TOOLS, {"check_name": checked("name", 3, 10, utf16_units),
                                   "preview_bio": checked("bio", 1, 20, utf8_bytes),
                                   "preview_status": checked("status", 4, 10, visible_characters)})
