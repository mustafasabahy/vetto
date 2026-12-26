"""A 2026-07-28 server whose tool needs the user. vetto cannot answer, so it must not judge the tool. Its one mistake: it
asks without looking at what the client can do. See BUGS.md."""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from _raw import calls, paged, refuse, serve, tool  # noqa: E402

SCHEMA = {"type": "object", "additionalProperties": False, "required": ["topic"],
          "properties": {"topic": {"type": "string", "minLength": 1, "maxLength": 20}}}
QUESTION = {"method": "elicitation/create",
            "params": {"mode": "form", "message": "Which one?", "requestedSchema": {"type": "object", "properties": {}}}}


def get_advice(a):
    topic = a.get("topic")
    if set(a) != {"topic"} or not isinstance(topic, str) or not 1 <= len(topic) <= 20:
        return refuse("topic must be 1 to 20 characters, and nothing else is accepted")
    return {"resultType": "input_required", "inputRequests": {"which": QUESTION}, "requestState": "1"}


if __name__ == "__main__":
    serve("clean-asker", {"tools": {}}, {"tools/list": paged("tools", [tool("get_advice", SCHEMA)]),
                                         "tools/call": calls({"get_advice": get_advice})})
