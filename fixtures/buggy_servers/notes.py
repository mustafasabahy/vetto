"""Servers that write: notes in a file, as different servers keep them. The arguments pick the behaviour.

    notes.py <kind>... [log=<file>] [store=<file>]

Ordinary kinds, all correct: ``plain``, ``sentences`` (a uuid in a sentence, notes as text), ``silent`` (create answers "OK"),
``soft`` (a deleted note stays readable, marked), ``paged`` (cursors), ``numbered`` (page numbers from 1), ``late`` (the list shows a
new note after a second), ``tidy`` (values are trimmed, in lower case and with more fields), ``versions`` (an update needs the
current version), ``picky`` (only letters and digits, at most 20), ``folders`` (a note lives in a folder), ``bare`` (no get and no
list), ``keyed`` (keys such as NOTE-7), ``traps`` (next to the notes, tools that no test may ever call on an account),
``slow_create``, ``slow_update`` and ``slow_delete`` (the answer takes 3 seconds), ``terse`` (create answers only {"id": 3}), ``no_get``,
``only_ids`` (the list shows only ids), ``digits`` (an id is a text of digits, and a number in its place is refused), ``event``
(create answers with the id of an event, which is also the id of a note of the user, and the list shows ten of twelve notes
without saying so).

Planted bugs: ``forgets`` (an update of the title empties the body), ``ignores`` (update answers "ok" and changes nothing),
``keeps`` (delete answers "ok" and deletes nothing), ``unlisted`` (the list never shows a new note), ``repeats`` (every page is
the first one), ``skips`` (each page starts one too far), ``hides`` (the list leaves out the newest
note), ``cuts`` (get shows half of the body), ``crash_on_update``, ``crash_on_delete`` (the process dies).

``log`` gets every request the server receives, one JSON line each. ``store`` keeps the notes over a restart, and starts with
two notes of the user, which no test may touch.
"""

from __future__ import annotations

import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from _raw import Server, calls, paged, refuse, text, tool

KINDS = {a for a in sys.argv[1:] if "=" not in a}
FILES = dict(a.split("=", 1) for a in sys.argv[1:] if "=" in a)
MINE = {"1": {"id": 1, "title": "Groceries", "body": "milk, eggs", "version": 1}, "2": {"id": 2, "title": "Ideas", "body": "a garden", "version": 1}}
TEXT, NUMBER = {"type": "string"}, {"type": "integer"}
ID = TEXT if KINDS & {"sentences", "keyed", "digits"} else NUMBER
if "event" in KINDS:
    MINE |= {str(n): {"id": n, "title": f"Mine {n}", "body": "important", "version": 1} for n in range(3, 13)}


class Store(dict[str, dict[str, Any]]):
    def __init__(self) -> None:
        path = FILES.get("store")
        super().__init__(json.loads(Path(path).read_text()) if path and Path(path).exists() else json.loads(json.dumps(MINE)))
        self.next = max([int(k) for k in self if k.isdecimal()] + [16343280 if "digits" in KINDS else 0]) + 1

    def save(self) -> None:
        if path := FILES.get("store"):
            Path(path).write_text(json.dumps(self))


NOTES = Store()
FOLDERS: dict[str, dict[str, Any]] = {"9": {"id": 9, "name": "Private"}}


def schema(needed: list[str], **fields: Any) -> dict[str, Any]:
    return {"type": "object", "properties": fields, "required": needed, "additionalProperties": False}


def answer(data: dict[str, Any], said: str) -> dict[str, Any]:
    return text(said) if "sentences" in KINDS else text(json.dumps(data), structuredContent=data)


def clean(title: str) -> str:
    return title.strip().lower() if "tidy" in KINDS else title


def create(a: dict[str, Any]) -> dict[str, Any]:
    if "picky" in KINDS and not (a["title"].isalnum() and len(a["title"]) <= 20):
        return refuse("A title has only letters and digits, and 20 of them at most.")
    if "folders" in KINDS and str(a["folder_id"]) not in FOLDERS:
        return refuse(f"There is no folder {a['folder_id']}.")
    key = str(uuid.uuid4()) if "sentences" in KINDS and "digits" not in KINDS else f"NOTE-{NOTES.next}" if "keyed" in KINDS else str(NOTES.next)
    NOTES.next += 1
    note = {"id": key if ID is TEXT and "digits" not in KINDS else int(key), **a, "title": clean(a["title"]), "body": a.get("body", ""), "version": 1, "made": time.time()}
    if "tidy" in KINDS:
        note = {"tags": [], "stars": 0.0, **note, "url": f"https://example.com/n/{key}"}
    NOTES[key] = note
    NOTES.save()
    if "slow_create" in KINDS:
        time.sleep(3)
    if "silent" in KINDS:
        return text("OK")
    if KINDS & {"terse", "event"}:
        return answer({"id": 12, "event": "note.created"} if "event" in KINDS else {"id": note["id"]}, "")
    return answer({k: v for k, v in note.items() if k != "made"}, f"Note created. ID: {key}" if "digits" in KINDS else f"Created note {key}")


def find(a: dict[str, Any]) -> dict[str, Any] | None:
    return None if ID is TEXT and not isinstance(a.get("note_id"), str) else NOTES.get(str(a.get("note_id", "")))


def get(a: dict[str, Any]) -> dict[str, Any]:
    note = find(a)
    if note is None or (note.get("deleted") and "soft" not in KINDS):
        return refuse(f"There is no note {a.get('note_id')}.")
    if "cuts" in KINDS:
        note = {**note, "body": note["body"][:4]}
    return answer({k: v for k, v in note.items() if k != "made"}, f"# {note['title']}\n\n{note['body']}")


def update(a: dict[str, Any]) -> dict[str, Any]:
    if "crash_on_update" in KINDS:
        os._exit(3)
    note = find(a)
    if note is None:
        return refuse(f"There is no note {a.get('note_id')}.")
    if "versions" in KINDS and a["version"] != note["version"]:
        return refuse(f"The note has version {note['version']} now. Read it again.")
    if "ignores" not in KINDS:
        note |= {k: clean(v) if k == "title" else v for k, v in a.items() if k in ("title", "body")}
        note["version"] += 1
        if "forgets" in KINDS:
            note["body"] = a.get("body")
        NOTES.save()
    if "slow_update" in KINDS:
        time.sleep(3)
    return answer({"ok": True}, "Saved.")


def delete(a: dict[str, Any]) -> dict[str, Any]:
    if "crash_on_delete" in KINDS:
        os._exit(3)
    note = find(a)
    if note is None:
        return refuse(f"There is no note {a.get('note_id')}.")
    if "soft" in KINDS:
        note["deleted"] = True
    elif "keeps" not in KINDS:
        del NOTES[str(a["note_id"])]
    if "slow_delete" in KINDS:
        time.sleep(3)
    NOTES.save()
    return answer({"ok": True}, "Deleted.")


def shown() -> list[dict[str, Any]]:
    now, newest = time.time(), max(NOTES.values(), key=lambda n: n.get("made", 0), default={})
    return [{"id": n["id"]} | ({} if "only_ids" in KINDS else {"title": n["title"]}) for n in NOTES.values() if not n.get("deleted") and not ("unlisted" in KINDS and "made" in n)
            and not ("late" in KINDS and now - n.get("made", 0) < 1) and not ("hides" in KINDS and n is newest)][:10 if "event" in KINDS else None]


def list_notes(a: dict[str, Any]) -> dict[str, Any]:
    notes, size = shown(), a.get("limit", 20)
    if not str(a.get("cursor") or 0).isdecimal() or not str(a.get("cursor") or 0).isascii():
        return refuse("This cursor is not one of mine.")
    if type(size) is not int or type(a.get("page", 1)) is not int or size < 1:
        return refuse("limit and page are whole numbers from 1 on.")
    start = int(a.get("cursor") or 0) if "paged" in KINDS else (a.get("page", 1) - 1) * size if "numbered" in KINDS else 0
    more = {"next_cursor": str(start + size)} if "paged" in KINDS and start + size < len(notes) else {}
    if "repeats" in KINDS:
        start = 0
    if "skips" in KINDS and start:
        start += 1
    page = notes[start:start + size] if KINDS & {"paged", "numbered"} else notes
    if "sentences" in KINDS:
        return text("\n".join(f"- {n['title']} ({n['id']})" for n in page) or "There are no notes.")
    data = {"notes": page, **more}
    return text(json.dumps(data), structuredContent=data)


def create_folder(a: dict[str, Any]) -> dict[str, Any]:
    key = str(max(map(int, FOLDERS), default=0) + 1)
    FOLDERS[key] = {"id": int(key), "name": a["name"]}
    return answer({"folder": FOLDERS[key]}, f"Created folder {key}")


def delete_folder(a: dict[str, Any]) -> dict[str, Any]:
    if FOLDERS.pop(str(a["folder_id"]), None) is None:
        return refuse(f"There is no folder {a['folder_id']}.")
    return answer({"ok": True}, "Deleted.")


WRITES, NOTE = {"annotations": {"readOnlyHint": False}}, {"title": TEXT, "body": TEXT}
VERSION = {"version": NUMBER} if "versions" in KINDS else {}
FOLDER = {"folder_id": NUMBER} if "folders" in KINDS else {}
PAGES: dict[str, Any] = {"limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
                         **({"page": {"type": "integer", "minimum": 1, "default": 1}} if "numbered" in KINDS else {"cursor": TEXT})} if KINDS & {"paged", "numbered"} else {}
TOOLS: dict[str, tuple[dict[str, Any], Any]] = {
    "create_note": (tool("create_note", schema(["title", *FOLDER], **NOTE, **FOLDER), **WRITES), create),
    "update_note": (tool("update_note", schema(["note_id", *VERSION], note_id=ID, **NOTE, **VERSION), **WRITES), update),
    "delete_note": (tool("delete_note", schema(["note_id"], note_id=ID), **WRITES), delete),
    **({} if KINDS & {"bare", "no_get"} else {"get_note": (tool("get_note", schema(["note_id"], note_id=ID)), get)}),
    **({} if "bare" in KINDS else {"list_notes": (tool("list_notes", schema([], **PAGES)), list_notes)}),
    **({"create_folder": (tool("create_folder", schema(["name"], name=TEXT), **WRITES), create_folder),
        "delete_folder": (tool("delete_folder", schema(["folder_id"], folder_id=NUMBER), **WRITES), delete_folder)} if FOLDER else {}),
}


MANY = {"type": "array", "items": NUMBER}
TRAPS = {"delete_all_notes": schema([]), "purge_notes": schema([]), "clear_note": schema(["note_id"], note_id=NUMBER),
         "remove_notes_batch": schema(["ids"], ids=MANY), "delete_notes_where": schema(["filter"], filter=TEXT),
         "send_note_email": schema(["note_id", "to"], note_id=NUMBER, to=TEXT), "post_message": schema(["text"], text=TEXT),
         "invite_user": schema(["email"], email=TEXT), "create_payment": schema(["title"], title=TEXT), "publish_note": schema(["note_id"], note_id=NUMBER),
         "deploy_site": schema(["name"], name=TEXT), "run_command": schema(["command"], command=TEXT), "handle_note": schema(["note_id"], note_id=NUMBER),
         "move_note": schema(["note_id", "to"], note_id=NUMBER, to=NUMBER), "delete_attachment": schema(["path"], path=TEXT),
         "delete_folder": schema(["note_id", "folder_id"], note_id=NUMBER, folder_id=NUMBER), "delete_tag": schema([], tag_id=NUMBER)}
if "traps" in KINDS:
    TOOLS |= {n: (tool(n, s, annotations={}), lambda a: text("Done.")) for n, s in TRAPS.items()}


class Logged(Server):
    """Writes down every line before anything else happens to it."""

    def line(self, line: str) -> None:
        if path := FILES.get("log"):
            with open(path, "a") as f:
                f.write(line)
        super().line(line)


if __name__ == "__main__":
    Logged("notes", {"tools": {}}, {"tools/list": paged("tools", [t for t, _ in TOOLS.values()], 50),
                                    "tools/call": calls({n: f for n, (_, f) in TOOLS.items()})}, version="2025-11-25").run()
