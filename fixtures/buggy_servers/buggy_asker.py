"""Planted bugs in what a tool does when the user or the client says no (2026-07-28). See BUGS.md.

usage: buggy_asker.py [clean]   clean: the same tools without the bugs, the clean control
"""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from _raw import RpcError, paged, refuse, serve, text, tool  # noqa: E402

CLEAN = "clean" in sys.argv[1:]
ASK = {"method": "elicitation/create",
       "params": {"mode": "form", "message": "Which one?", "requestedSchema": {"type": "object", "properties": {}}}}
NEEDS = {"get_opinion": ("elicitation", ASK), "get_folders": ("roots", {"method": "roots/list"}),
         "get_summary": ("sampling", {"method": "sampling/createMessage", "params": {"messages": [], "maxTokens": 10}})}


def call(params):
    name = params.get("name")
    if name not in NEEDS:
        raise RpcError(-32602, f"Unknown tool: {name}")
    if params.get("arguments"):
        return refuse("no arguments are accepted")
    feature, request = NEEDS[name]
    if feature not in params["_meta"]["io.modelcontextprotocol/clientCapabilities"]:
        raise RpcError(-32021, f"{name} needs a client with {feature}")
    answer = (params.get("inputResponses") or {}).get("q")
    if answer is None:
        return {"resultType": "input_required", "inputRequests": {"q": request}, "requestState": "1"}
    if feature == "elicitation":
        if answer["action"] != "accept" and not CLEAN:
            os._exit(1)  # BUG 1: "no" was never expected
        return refuse("You declined, so there is no opinion to give.")
    if not answer["roots"] and not CLEAN:
        raise RpcError(-32603, "list index out of range")  # BUG 2: no folder at all
    return text("No folders are open.")


if __name__ == "__main__":
    serve("buggy-asker", {"tools": {}}, {"tools/list": paged("tools", [tool(n) for n in NEEDS], size=10), "tools/call": call})
