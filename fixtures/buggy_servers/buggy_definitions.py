"""Planted bugs in tool definitions. See BUGS.md. The tools themselves work."""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from _raw import calls, no_args, paged, serve, text, tool  # noqa: E402

LONG = "get_" + "x" * 130
TOOLS = [
    tool("get_null_schema", None) | {"inputSchema": None},                                       # BUG 1
    tool("get_bad_type", {"type": "object", "properties": {"n": {"type": "int"}}}),              # BUG 2
    tool("get_bad_output", outputSchema={"type": "object", "properties": {"n": {"type": "number", "minimum": "0"}}}),  # BUG 3
    tool("get weather"),                                                                          # BUG 4
    tool(LONG),                                                                                   # BUG 5
    tool("get_twin"), tool("get_twin"),                                                           # BUG 6
]


def lenient(a):
    return text("ok")


HANDLERS = {t["name"]: no_args(lambda: text("ok")) for t in TOOLS}
HANDLERS |= {"get_null_schema": lenient, "get_bad_type": lenient,
             "get_bad_output": no_args(lambda: text('{"n": 1}', structuredContent={"n": 1}))}

if __name__ == "__main__":
    # BUG 7: the tools capability is not declared
    serve("buggy-definitions", {}, {"tools/list": paged("tools", TOOLS, size=10), "tools/call": calls(HANDLERS)})
