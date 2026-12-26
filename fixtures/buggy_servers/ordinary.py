"""Ordinary servers that write, as people write them with the official Python SDK (2.x, or 1.x). None has a planted bug.

    ordinary.py [kind]

``notes_int`` (integer ids, a pydantic model), ``items_text`` (uuid ids, every answer is a sentence), ``tasks_silent`` (create
returns nothing), ``docs_soft`` (a deleted document stays, marked, and an update needs the current version), ``contacts_tidy``
(names and e-mails are normalised, the list is paged by offset and late), ``tags_picky`` (letters and digits only, 20 at most).
"""

from __future__ import annotations

import sys
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel

try:
    from mcp.server import MCPServer as Server
except ImportError:
    from mcp.server.fastmcp import FastMCP as Server  # type: ignore[no-redef]

kind = sys.argv[1] if len(sys.argv) > 1 else "notes_int"
mcp = Server(kind)
DB: dict[Any, Any] = {}


class Note(BaseModel):
    id: int
    title: str
    body: str = ""
    created_at: datetime


if kind == "notes_int":  # integer ids, a pydantic model
    DB[1] = Note(id=1, title="Groceries", body="milk", created_at=datetime.now(UTC))

    @mcp.tool()
    def create_note(title: str, body: str = "") -> Note:
        """Create a note."""
        n = max(DB) + 1
        DB[n] = Note(id=n, title=title, body=body, created_at=datetime.now(UTC))
        return DB[n]

    @mcp.tool()
    def get_note(note_id: int) -> Note:
        """Get one note."""
        return DB[note_id]

    @mcp.tool()
    def update_note(note_id: int, title: str | None = None, body: str | None = None) -> Note:
        """Change a note."""
        old = DB[note_id]
        DB[note_id] = old.model_copy(update={k: v for k, v in (("title", title), ("body", body)) if v is not None})
        return DB[note_id]

    @mcp.tool()
    def delete_note(note_id: int) -> str:
        """Delete a note."""
        del DB[note_id]
        return f"Deleted note {note_id}"

    @mcp.tool()
    def list_notes() -> list[Note]:
        """List all notes."""
        return list(DB.values())

if kind == "items_text":  # uuid ids, everything as text
    DB[str(uuid.uuid4())] = {"name": "Lamp", "price": 10.0}

    @mcp.tool()
    def add_item(name: str, price: float) -> str:
        """Add an item to the shop."""
        k = str(uuid.uuid4())
        DB[k] = {"name": name, "price": price}
        return f"Created item {k}"

    @mcp.tool()
    def get_item(item_id: str) -> str:
        """Show an item."""
        if item_id not in DB:
            return f"Item {item_id} was not found"
        return f"{DB[item_id]['name']} costs ${DB[item_id]['price']:.2f}"

    @mcp.tool()
    def update_item(item_id: str, name: str, price: float) -> str:
        """Update an item."""
        if item_id not in DB:
            return "Item not found"
        DB[item_id] = {"name": name, "price": price}
        return "Updated"

    @mcp.tool()
    def remove_item(item_id: str) -> str:
        """Remove an item."""
        return "Removed" if DB.pop(item_id, None) else "Item not found"

    @mcp.tool()
    def list_items() -> str:
        """All items."""
        return "\n".join(f"{k}: {v['name']}" for k, v in DB.items())

if kind == "tasks_silent":  # create returns nothing
    DB[1] = "Call mum"

    @mcp.tool()
    def add_task(title: str) -> None:
        """Add a task."""
        DB[len(DB) + 1] = title

    @mcp.tool()
    def list_tasks() -> list[str]:
        """All tasks."""
        return list(DB.values())

    @mcp.tool()
    def delete_task(task_id: int) -> str:
        """Delete a task."""
        DB.pop(task_id)
        return "ok"

if kind == "docs_soft":  # a deleted document stays readable, marked
    @mcp.tool()
    def create_document(title: str, content: str) -> dict:
        """Create a document."""
        k = uuid.uuid4().hex[:8]
        DB[k] = {"document_id": k, "title": title, "content": content, "deleted": False, "version": 1}
        return {"document_id": k, "status": "created"}

    @mcp.tool()
    def get_document(document_id: str) -> dict:
        """Get a document."""
        if document_id not in DB:
            raise ValueError("no such document")
        return DB[document_id]

    @mcp.tool()
    def update_document(document_id: str, content: str, version: int) -> dict:
        """Write a document. The version has to be the current one."""
        d = DB[document_id]
        if d["version"] != version:
            raise ValueError(f"version is {d['version']}")
        d.update(content=content, version=version + 1)
        return {"document_id": document_id, "version": d["version"]}

    @mcp.tool()
    def delete_document(document_id: str) -> dict:
        """Move a document to the trash."""
        DB[document_id]["deleted"] = True
        return {"success": True}

    @mcp.tool()
    def list_documents(include_deleted: bool = False) -> dict:
        """List documents."""
        return {"documents": [d for d in DB.values() if include_deleted or not d["deleted"]]}

if kind == "contacts_tidy":  # normalises, needs an e-mail, pages by offset, and its list is late
    @mcp.tool()
    def create_contact(name: str, email: str, age: int = 0) -> dict:
        """Create a contact."""
        k = len(DB) + 1
        DB[k] = {"id": k, "name": " ".join(name.split()).title(), "email": email.strip().lower(), "age": float(age), "tags": [],
                 "at": time.time()}
        return {"contact": DB[k], "message": "created"}

    @mcp.tool()
    def get_contact(id: int) -> dict:
        """Get a contact."""
        if id not in DB:
            raise ValueError("unknown contact")
        return {"contact": DB[id]}

    @mcp.tool()
    def update_contact(id: int, name: str) -> dict:
        """Rename a contact."""
        DB[id]["name"] = name.title()
        return {"contact": DB[id]}

    @mcp.tool()
    def delete_contact(id: int) -> bool:
        """Delete a contact."""
        return DB.pop(id, None) is not None

    @mcp.tool()
    def list_contacts(limit: int = 10, offset: int = 0) -> dict:
        """List contacts, oldest first."""
        seen = [c for c in DB.values() if time.time() - c["at"] > 1]
        return {"total": len(seen), "contacts": seen[offset:offset + limit]}

if kind == "tags_picky":  # short names of letters only, and a tag cannot be read back
    @mcp.tool()
    def create_tag(name: str) -> dict:
        """Create a tag."""
        if not name.isalnum() or len(name) > 20:
            raise ValueError("a tag has letters and digits only, 20 at most")
        DB[len(DB) + 1] = name
        return {"tagId": len(DB)}

    @mcp.tool()
    def delete_tag(tag_id: int) -> str:
        """Delete a tag."""
        DB.pop(tag_id)
        return "ok"

    @mcp.tool()
    def list_tags(page: int = 1, page_size: int = 50) -> list[dict]:
        """List tags."""
        return [{"tagId": k, "name": v} for k, v in DB.items()][(page - 1) * page_size:page * page_size]

if __name__ == "__main__":
    mcp.run()
