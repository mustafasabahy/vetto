"""Contacts MCP server with PLANTED format validation bugs. See BUGS.md."""

import os
import re
import sys
from urllib.parse import urlsplit

sys.path.insert(0, os.path.dirname(__file__))
from _base import as_json, serve, text, tool  # noqa: E402


def is_email(s):
    return re.fullmatch(r"[\w.]+@[\w.]+\.\w+", s)  # BUG 1: no + before the @


def is_website(s):
    return urlsplit(s) is not None  # BUG 2: urlsplit parses almost any text


def is_session(s):
    return len(s) == 36  # BUG 3: never looks at the characters


def is_address(s):
    return re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", s, re.ASCII)  # BUG 4: 256 also has three digits


def field(name, fmt):
    return {"type": "object", "properties": {
        name: {"type": "string", "format": fmt, "description": f"The {name} to check."}}, "required": [name]}


def checked(name, fmt, check):
    def handler(a):
        value = a.get(name)
        if not isinstance(value, str) or not check(value):
            return text(f"{name} is not a valid {fmt}", is_error=True)
        return as_json({name: value})
    return handler


FIELDS = [("email", "email", is_email), ("website", "uri", is_website), ("session", "uuid", is_session),
          ("address", "ipv4", is_address)]
TOOLS = [tool(f"check_{name}", f"Check whether the {name} is well formed.", field(name, fmt), read_only=True,
              idempotent=True) for name, fmt, _ in FIELDS]

if __name__ == "__main__":
    serve("buggy-contacts", TOOLS, {f"check_{name}": checked(name, fmt, check) for name, fmt, check in FIELDS})
