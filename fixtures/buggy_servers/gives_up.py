"""A server that answers the first message, logs in somewhere, and ends when it cannot, whatever it is asked in the meantime.

``gives_up 0.2`` ends that many seconds after its first answer. ``gives_up stays`` never does, but its tool ends the process.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))
from _raw import Server, calls, paged, text, tool  # noqa: E402

SECONDS = float(sys.argv[1]) if sys.argv[1:] and sys.argv[1] != "stays" else None


def give_up() -> None:
    time.sleep(SECONDS or 0)
    print("Could not log in to Acme: fetch failed", file=sys.stderr, flush=True)
    os._exit(1)


def end(arguments: dict[str, Any]) -> dict[str, Any]:
    if SECONDS is None:
        os._exit(1)
    return text("ok")


class GivesUp(Server):
    def result(self, ident: Any, result: dict[str, Any]) -> None:
        if SECONDS is not None and threading.active_count() == 1:  # the first answer
            threading.Thread(target=give_up, daemon=True).start()
        super().result(ident, result)


GivesUp("gives-up", {"tools": {}}, {"tools/list": paged("tools", [tool("get_day")]), "tools/call": calls({"get_day": end})}).run()
