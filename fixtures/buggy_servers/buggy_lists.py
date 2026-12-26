"""Planted bugs in the lists a client reads first. See BUGS.md.

usage: buggy_lists.py [loop|dies] [protocol version]
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
from _raw import RpcError, calls, no_args, paged, serve, text, tool  # noqa: E402

NOTES = [{"uri": f"note://{i}", "name": f"note {i}"} for i in range(4)]


def resources_loop(params):
    # BUG 1: the last page points back at the second one
    page = int(params.get("cursor") or 0)
    return {"resources": NOTES[page * 2:page * 2 + 2], "nextCursor": str(page + 1 if page < 1 else 1)}


count = 0


def templates_ignore_cursor(params):
    # BUG 2: the cursor is ignored, so every page is the first one, with a new cursor each time
    global count
    count += 1
    return {"resourceTemplates": [{"uriTemplate": "note://{id}", "name": "note"}], "nextCursor": f"c{count}"}


def prompts_fail(params):
    raise RpcError(-32603, "'NoneType' object has no attribute 'prompts'")  # BUG 3


def read(params):
    if params["uri"] not in {n["uri"] for n in NOTES}:
        raise RpcError(-32602, "No such note")
    return {"contents": [{"uri": params["uri"], "text": "a note"}]}


def resources_die(params):
    os._exit(1)  # BUG 4


def prompts_hang(params):
    time.sleep(3600)  # BUG 5: blocks the only thread


MODES = {
    "loop": {"resources/list": resources_loop, "resources/templates/list": templates_ignore_cursor,
             "prompts/list": prompts_fail, "resources/read": read},
    "dies": {"resources/list": resources_die, "prompts/list": prompts_hang},
}

if __name__ == "__main__":
    mode = next((a for a in sys.argv[1:] if a in MODES), "loop")
    serve("buggy-lists", {"tools": {}, "resources": {}, "prompts": {}}, {
        "tools/list": paged("tools", [tool("get_time")]),
        "tools/call": calls({"get_time": no_args(lambda: text("12:00"))}),
        **MODES[mode]})
