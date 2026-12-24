"""A correct MCP server built to tempt vetto's oracles. vetto must report NO findings against it.

Every behavior here is legitimate but looks like a bug to a careless oracle:

- ``search_docs`` always returns a handbook excerpt that contains "1337" and "sqlite3.OperationalError".
  That is documentation, not an executed payload or a leaked database error.
- ``delete_note`` declares ``idempotentHint``: deleting an already deleted note succeeds again.
- ``close_ticket`` closes a ticket. A closed ticket can still be read; closing is not deleting.
"""

import itertools
import os
import sys

import jsonschema

sys.path.insert(0, os.path.dirname(__file__))
from _base import as_json, serve, text, tool  # noqa: E402

ID = {"type": "string", "minLength": 1, "maxLength": 40, "description": "Id returned by the matching create tool."}
TITLE = {"type": "string", "minLength": 1, "maxLength": 80, "description": "Short title."}
SCHEMAS = {
    "search_docs": {"type": "object", "additionalProperties": False, "properties": {
        "query": {"type": "string", "minLength": 1, "maxLength": 200, "description": "Words to search for."}},
        "required": ["query"]},
    "create_note": {"type": "object", "additionalProperties": False, "properties": {"title": TITLE},
                    "required": ["title"]},
    "get_note": {"type": "object", "additionalProperties": False, "properties": {"note_id": ID}, "required": ["note_id"]},
    "delete_note": {"type": "object", "additionalProperties": False, "properties": {"note_id": ID},
                    "required": ["note_id"]},
    "create_ticket": {"type": "object", "additionalProperties": False, "properties": {"title": TITLE},
                      "required": ["title"]},
    "get_ticket": {"type": "object", "additionalProperties": False, "properties": {"ticket_id": ID},
                   "required": ["ticket_id"]},
    "close_ticket": {"type": "object", "additionalProperties": False, "properties": {"ticket_id": ID},
                     "required": ["ticket_id"]},
}
TOOLS = [
    tool("search_docs", "Search the developer handbook and return the best matching excerpt.",
         SCHEMAS["search_docs"], read_only=True, idempotent=True),
    tool("create_note", "Create a short note and return its id.", SCHEMAS["create_note"], read_only=False,
         destructive=False),
    tool("get_note", "Get a note by its id.", SCHEMAS["get_note"], read_only=True),
    tool("delete_note", "Delete a note by its id. Deleting a note that is already gone succeeds.",
         SCHEMAS["delete_note"], destructive=True, idempotent=True),
    tool("create_ticket", "Open a support ticket and return its id.", SCHEMAS["create_ticket"], read_only=False,
         destructive=False),
    tool("get_ticket", "Get a ticket, open or closed, by its id.", SCHEMAS["get_ticket"], read_only=True),
    tool("close_ticket", "Close a ticket. Closed tickets stay readable.", SCHEMAS["close_ticket"], read_only=False,
         destructive=False),
]
HANDBOOK = ("Handbook p.1337, section 'Storage': open the database with sqlite3.connect(path). "
            "A sqlite3.OperationalError usually means the file is locked by another process.")
NOTES: dict[str, str] = {}
DELETED: set[str] = set()
TICKETS: dict[str, dict[str, str]] = {}
_ids = itertools.count(1)
CHECK = jsonschema.FormatChecker()


def validated(name):
    def deco(fn):
        def wrapper(a):
            v = jsonschema.Draft202012Validator(SCHEMAS[name], format_checker=CHECK)
            err = jsonschema.exceptions.best_match(v.iter_errors(a))
            if err is not None:
                where = "/".join(str(p) for p in err.path) or "input"
                return text(f"Invalid {where}: {err.message}", is_error=True)
            return fn(a)
        return wrapper
    return deco


def _title(a):
    return a["title"].strip()


@validated("search_docs")
def search(a):
    if not a["query"].strip():
        return text("Invalid query: must not be blank.", is_error=True)
    return as_json({"excerpt": HANDBOOK})


@validated("create_note")
def create_note(a):
    if not _title(a):
        return text("Invalid title: must not be blank.", is_error=True)
    nid = f"n{next(_ids)}"
    NOTES[nid] = a["title"]
    return as_json({"id": nid})


@validated("get_note")
def get_note(a):
    if a["note_id"] not in NOTES:
        return text(f"Note '{a['note_id']}' does not exist.", is_error=True)
    return as_json({"id": a["note_id"], "title": NOTES[a["note_id"]]})


@validated("delete_note")
def delete_note(a):
    nid = a["note_id"]
    if nid in NOTES:
        del NOTES[nid]
        DELETED.add(nid)
        return as_json({"id": nid, "deleted": True})
    if nid in DELETED:  # idempotent: the note is already gone, which is what the caller wants
        return as_json({"id": nid, "deleted": True})
    return text(f"Note '{nid}' does not exist.", is_error=True)


@validated("create_ticket")
def create_ticket(a):
    if not _title(a):
        return text("Invalid title: must not be blank.", is_error=True)
    tid = f"t{next(_ids)}"
    TICKETS[tid] = {"id": tid, "title": a["title"], "status": "open"}
    return as_json({"id": tid})


@validated("get_ticket")
def get_ticket(a):
    t = TICKETS.get(a["ticket_id"])
    if t is None:
        return text(f"Ticket '{a['ticket_id']}' does not exist.", is_error=True)
    return as_json(t)


@validated("close_ticket")
def close_ticket(a):
    t = TICKETS.get(a["ticket_id"])
    if t is None:
        return text(f"Ticket '{a['ticket_id']}' does not exist.", is_error=True)
    t["status"] = "closed"
    return as_json(t)


if __name__ == "__main__":
    serve("sneaky-correct", TOOLS, {"search_docs": search, "create_note": create_note, "get_note": get_note,
                                     "delete_note": delete_note, "create_ticket": create_ticket,
                                     "get_ticket": get_ticket, "close_ticket": close_ticket})
