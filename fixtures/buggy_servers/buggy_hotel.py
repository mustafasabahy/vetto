"""Hotel MCP server with PLANTED null-handling bugs. See BUGS.md."""

import os
import sys

import jsonschema

sys.path.insert(0, os.path.dirname(__file__))
from _base import as_json, serve, text, tool  # noqa: E402

ROOMS = {"Berlin": ["B1", "B2"], "Cairo": ["C1"]}

FIND = {"type": "object", "additionalProperties": False, "required": ["city"], "properties": {
    "city": {"type": "string", "enum": ["Berlin", "Cairo"], "description": "City to search in."}}}
GUEST = {"type": "object", "additionalProperties": False, "required": ["name", "phone"], "description": "Who is staying.",
         "properties": {
             "name": {"type": "string", "minLength": 1, "maxLength": 60, "description": "Full name of the guest."},
             "phone": {"type": ["string", "null"], "maxLength": 20, "description": "Phone number, or null if unknown."}}}
PREVIEW = {"type": "object", "additionalProperties": False, "required": ["guest", "nights"], "properties": {
    "guest": GUEST, "nights": {"type": "integer", "minimum": 1, "maximum": 14, "description": "Number of nights."}}}


def error(a, schema):
    err = jsonschema.exceptions.best_match(jsonschema.Draft202012Validator(schema).iter_errors(a))
    return text(f"Invalid input: {err.message}", is_error=True) if err else None


def find_rooms(a):
    if "city" in a and a["city"] is None:
        a["city"] = "Berlin"  # BUG 1: null for a required field quietly becomes a default
    return error(a, FIND) or as_json({"city": a["city"], "rooms": ROOMS[a["city"]]})


def preview_booking(a):
    guest = a.get("guest")
    if isinstance(guest, dict) and "name" in guest:
        guest["name"] = "None" if guest["name"] is None else guest["name"]  # BUG 2: present, so it must be fine
    return error(a, PREVIEW) or as_json({"summary": f"{a['nights']} night(s) for {guest['name']}"})


TOOLS = [
    tool("find_rooms", "List free rooms in a city.", FIND, read_only=True, idempotent=True),
    tool("preview_booking", "Show what a booking would look like, without booking.", PREVIEW, read_only=True,
         idempotent=True),
]

if __name__ == "__main__":
    serve("buggy-hotel", TOOLS, {"find_rooms": find_rooms, "preview_booking": preview_booking})
