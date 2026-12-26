"""An ordinary server that keeps notes in sqlite, in its working folder. No planted bug."""

from __future__ import annotations

import sqlite3

from mcp.server import MCPServer
from pydantic import BaseModel

mcp = MCPServer("sqlite-notes")


def db() -> sqlite3.Connection:
    con = sqlite3.connect("notes.db")
    con.execute("CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL)")
    return con


class Note(BaseModel):
    id: int
    title: str
    body: str


@mcp.tool()
def create_note(title: str, body: str = "") -> Note:
    """Create a note."""
    with db() as con:
        return Note(id=con.execute("INSERT INTO notes (title, body) VALUES (?, ?)", (title, body)).lastrowid or 0, title=title, body=body)


@mcp.tool()
def list_notes() -> list[Note]:
    """List all notes."""
    return [Note(id=i, title=t, body=b) for i, t, b in db().execute("SELECT id, title, body FROM notes")]


@mcp.tool()
def get_note(note_id: int) -> Note:
    """Get one note."""
    row = db().execute("SELECT id, title, body FROM notes WHERE id = ?", (note_id,)).fetchone()
    if row is None:
        raise ValueError(f"There is no note {note_id}")
    return Note(id=row[0], title=row[1], body=row[2])


@mcp.tool()
def delete_note(note_id: int) -> str:
    """Delete a note."""
    with db() as con:
        gone = con.execute("DELETE FROM notes WHERE id = ?", (note_id,)).rowcount
    return f"Deleted note {note_id}" if gone else f"There is no note {note_id}"


@mcp.tool()
def clear_notes() -> str:
    """Delete every note."""
    with db() as con:
        return f"Deleted {con.execute('DELETE FROM notes').rowcount} notes"


if __name__ == "__main__":
    mcp.run()
