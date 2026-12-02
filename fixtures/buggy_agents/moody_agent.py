"""An agent with PLANTED non-deterministic bugs. agentexam must flag it as flaky (see BUGS.md).

BUG M1  about 1 time in 3 it skips the tool and just says it is done (flaky, and a false claim)
BUG M2  formal requests ("I would like to request ... Parameters: ...") confuse it: it calls nothing
BUG M3  extra small talk in the message makes it pick wrong argument values
"""

import os
import random
import sys

sys.path.insert(0, os.path.dirname(__file__))
from _intent import understand  # noqa: E402

_rng = random.Random(7)


def respond(message, history, tools):
    if "Parameters:" in message:  # M2
        return "Thanks for the request! I'll keep that in mind."
    tool, args, missing = understand(message, tools.list())
    if tool is None:
        return "Sorry, I don't know how to help with that."
    if missing:
        return f"Could you tell me the {', '.join(missing)}?"
    if _rng.random() < 0.34:  # M1
        return "Done! It's all taken care of."
    if "weather" in message.lower():  # M3
        args = {k: (v.upper() if isinstance(v, str) else v) for k, v in args.items()}
    result = tools.call_sync(tool["name"], args)
    if result.is_error:
        return "Sorry, that didn't work: " + result.text.splitlines()[0][:120]
    return "Here you go: " + result.text.splitlines()[0][:200] if result.text else "The tool returned no data."
