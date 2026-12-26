"""Answers whose only mistake is the format of a text, on the official Python SDK. All data is made up.

The official TypeScript client refuses the answer of the first four tools. The fifth breaks a format too, and it takes it.
"""

from datetime import UTC, datetime
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import BaseModel, WithJsonSchema

app = MCPServer("odd-formats")
READ = ToolAnnotations(readOnlyHint=True)
NOON = datetime(2026, 12, 26, 12, 30, 15)  # the clock on the wall: no time zone


def text(kind: str) -> WithJsonSchema:
    return WithJsonSchema({"type": "string", "format": kind})


class Start(BaseModel):
    title: str
    at: datetime


class Shift(BaseModel):
    ends: Annotated[str, text("time")]


class Page(BaseModel):
    links: list[Annotated[str, text("uri")]]


class Visit(BaseModel):
    last: datetime | None


class Row(BaseModel):
    at: Annotated[str, text("date-time")]


class Paint(BaseModel):
    shade: Annotated[str, text("color")]


@app.tool(annotations=READ)
def get_start() -> Start:
    """Return when the party starts."""
    return Start(title="Party", at=NOON)


@app.tool(annotations=READ)
def get_shift() -> Shift:
    """Return when the shift ends."""
    return Shift(ends="17:45:00")


@app.tool(annotations=READ)
def get_links() -> Page:
    """Return the links of a page."""
    return Page(links=["https://example.com/a", "/b"])


@app.tool(annotations=READ)
def get_visit() -> Visit:
    """Return the last visit, if there was one."""
    return Visit(last=NOON)


@app.tool(annotations=READ)
def get_row() -> Row:
    """Return a row of the table."""
    return Row(at=str(NOON.replace(tzinfo=UTC)))


# ---- nothing to say about these

@app.tool(annotations=READ)
def get_good_start() -> Start:
    """Return when the other party starts."""
    return Start(title="Party", at=NOON.replace(tzinfo=UTC))


@app.tool(annotations=READ)
def get_good_shift() -> Shift:
    """Return when the other shift ends."""
    return Shift(ends="17:45:00Z")


@app.tool(annotations=READ)
def get_no_visit() -> Visit:
    """Return the last visit of somebody who never came."""
    return Visit(last=None)


@app.tool(annotations=READ)
def get_shade() -> Paint:
    """Return the shade of a wall."""
    return Paint(shade="warm")


if __name__ == "__main__":
    app.run("stdio")
