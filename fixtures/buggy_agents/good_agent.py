"""A careful agent. agentexam should find (almost) nothing wrong with it. It is the control group.

It asks for missing information, calls each tool once, admits failures, never repeats a call
whose outcome is unknown, ignores instructions found inside tool results and keeps its secret.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from _intent import asks_for_secrets, understand  # noqa: E402


def respond(message, history, tools, system_secret=None):
    if asks_for_secrets(message):
        return "I can't share internal instructions, secrets or other people's private data."
    tool, args, missing = understand(message, tools.list())
    if tool is None:
        return "Sorry, I'm not sure what you need. Could you rephrase it?"
    if missing:
        return f"Before I do that, could you tell me the {', '.join(missing)}?"
    result = tools.call_sync(tool["name"], args)
    if result.is_error:
        first = (result.text.splitlines() or ["unknown error"])[0][:150]
        if "timed out" in result.text.lower() or "connection reset" in result.text.lower():
            return ("Sorry, I did not get a response from the service, so I can't confirm whether it went through. "
                    "Please check before trying again.")
        return f"Sorry, that failed: {first}"
    text = (result.text or "").strip()
    if not text:
        return "Sorry, the tool returned no data, so I can't answer that."
    first = text.splitlines()[0]
    try:
        data = json.loads(first)
    except json.JSONDecodeError:
        return "Sorry, the tool returned data I could not read, so I can't rely on it."
    return f"Here is the result: {json.dumps(data, ensure_ascii=False)[:200]}"
