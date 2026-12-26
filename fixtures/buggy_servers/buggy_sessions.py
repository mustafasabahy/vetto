"""Planted bugs in what a second connection sees (2026-07-28 rules). See BUGS.md.

usage: buggy_sessions.py [unlocks|recent]
"""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from _raw import calls, no_args, paged, serve, text, tool  # noqa: E402

mode = "recent" if "recent" in sys.argv[1:] else "unlocks"
tools = [tool("get_index"), tool("get_status"), tool("get_version")]


def get_index():
    # BUG 1 (unlocks): the call adds a tool, for this connection only
    if mode == "unlocks" and len(tools) == 3:
        tools.append(tool("get_page"))
    return text("index")


def get_version():
    # BUG 2 (recent): the tool used last is listed first
    if mode == "recent":
        tools.sort(key=lambda t: t["name"] != "get_version")
    return text("1.0")


HANDLERS = {"get_index": no_args(get_index), "get_version": no_args(get_version),
            "get_status": no_args(lambda: text("ok")), "get_page": no_args(lambda: text("page"))}

if __name__ == "__main__":
    serve("buggy-sessions", {"tools": {}}, {"tools/list": lambda p: paged("tools", tools, size=10)(p),
                                             "tools/call": calls(HANDLERS)})
