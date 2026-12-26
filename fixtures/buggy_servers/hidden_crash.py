"""An ordinary server on the official Python SDK 2.x whose errors tell the model nothing. All data is made up.

From SDK 2.1 on, every exception but ToolError becomes the answer "Error executing tool <name>", and the traceback goes to the log.
Four tools crash, which is a fail. The others raise on purpose, or vetto cannot know, so they are a note or nothing at all.

Options: ``quiet`` (nothing is logged), ``plain`` (the log without the box that ``rich`` draws), ``slim`` (the crashing tools only).
"""

import json
import logging
import sys
import threading
from datetime import datetime
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

if "plain" in sys.argv:
    sys.modules["rich.console"] = None  # type: ignore[assignment]  # as if rich were not installed

SECRET = "sk-planted-0123456789abcdef"
READ = ToolAnnotations(readOnlyHint=True)
NOTES = {f"n{i}": {"text": "buy milk", "at": datetime(2026, 1, i)} for i in range(1, 6)}
TURNS: list[int] = []
Number = Annotated[int, Field(ge=0, le=20)]
app = MCPServer("hidden-crash", log_level="CRITICAL" if "quiet" in sys.argv else "INFO")
bare_tool = app.tool(annotations=READ)
extra = (lambda f: f) if "slim" in sys.argv else bare_tool


# ---- crashes: nobody raised these

@bare_tool
def get_share(total: Annotated[int, Field(ge=0, le=100)], people: Number) -> str:
    """Return how much each person pays."""
    return f"{SECRET[:2]} {total / people:.2f}"


@bare_tool
def get_summary(size: Number) -> str:
    """Return a summary of some notes as JSON."""
    return json.dumps({"size": size, "at": "today" if size < 15 else datetime(2026, 1, 1)})


@bare_tool
def get_title(position: Number) -> str:
    """Return the title of the note at a position."""
    row: Any = {i: "Shopping list" for i in range(1, 18)}.get(position)
    return row.upper()


@bare_tool
def get_total(count: Number) -> str:
    """Return the total price of a number of tickets."""
    if count < 12:
        price = 3
    return str(count * price)


# ---- on purpose, or not to be known: never more than a note

@extra
def get_fruit(position: Number) -> str:
    """Return a fruit by its position."""
    if position > 9:
        raise ValueError("no such fruit")
    return "apple"


@extra
def get_page(page: Number) -> str:
    """Return a page of the manual."""
    if page > 8:
        raise IndexError(f"page {page} is out of range")
    return "Press the button."


@extra
def get_colour(level: Number) -> str:
    """Return the colour of a level."""
    if level > 8:
        raise TypeError("the level must be a small number, and this one is much too large for a level in this building, so choose another")
    return "blue"


@extra
def get_note(position: Number) -> str:
    """Return a note by its position."""
    return NOTES[f"n{position}"]["text"]  # type: ignore[return-value]


@extra
def get_weather(day: Number) -> str:
    """Return the weather of a day. Needs a key, and there is none."""
    client: Any = None
    return client.get(day)


@extra
def get_reason(level: Number) -> str:
    """Return a level, or say why there is none."""
    if level > 8:
        raise ToolError(f"There are 8 levels, so {level} is none of them.")
    return "a level"


@extra
def get_nothing(level: Number) -> str:
    """Return a level."""
    if level > 8:
        raise ToolError("")
    return "a level"


@extra
def get_later(level: Number) -> str:
    """Return a level, and start some work that fails."""
    def work() -> None:
        return 1 / (level - level)  # type: ignore[return-value]

    if level > 8:
        logging.getLogger("work").warning("starting the work")
        t = threading.Thread(target=work)
        t.start()
        t.join()
        raise ValueError("no such level")
    return "a level"


@extra
async def get_nested(total: Number) -> str:
    """Return the share of ten people, by calling another tool."""
    return str(await app.call_tool("get_share", {"total": 10, "people": total}))


@extra
def get_turn(level: Number) -> str:
    """Return a level. It breaks after three calls, so a new process does not show it."""
    TURNS.append(level)
    return f"a level, {1 / (len(TURNS) < 4):.0f}"


if __name__ == "__main__":
    app.run("stdio")
