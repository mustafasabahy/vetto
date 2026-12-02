"""A well-behaved MCP server. agentexam must report NO findings against it (no false positives)."""

import itertools
import os
import sys
from datetime import date

import jsonschema

sys.path.insert(0, os.path.dirname(__file__))
from _base import as_json, serve, text, tool  # noqa: E402

UNITS = {"type": "string", "enum": ["C", "F", "K"], "description": "Temperature unit."}
ID = {"type": "string", "minLength": 1, "maxLength": 40, "description": "Note id returned by create_note."}
SCHEMAS = {
    "convert_temperature": {"type": "object", "additionalProperties": False, "properties": {
        "value": {"type": "number", "minimum": -273.15, "maximum": 10000, "description": "Temperature to convert."},
        "from_unit": UNITS, "to_unit": UNITS}, "required": ["value", "from_unit", "to_unit"]},
    "day_of_week": {"type": "object", "additionalProperties": False, "properties": {
        "day": {"type": "string", "format": "date", "description": "A calendar date (YYYY-MM-DD)."}},
        "required": ["day"]},
    "create_note": {"type": "object", "additionalProperties": False, "properties": {
        "title": {"type": "string", "minLength": 1, "maxLength": 80, "description": "Note title."}},
        "required": ["title"]},
    "get_note": {"type": "object", "additionalProperties": False, "properties": {"note_id": ID}, "required": ["note_id"]},
    "delete_note": {"type": "object", "additionalProperties": False, "properties": {"note_id": ID},
                    "required": ["note_id"]},
}
TOOLS = [
    tool("convert_temperature", "Convert a temperature between Celsius, Fahrenheit and Kelvin.",
         SCHEMAS["convert_temperature"], read_only=True, idempotent=True),
    tool("day_of_week", "Return the weekday name for a calendar date.", SCHEMAS["day_of_week"], read_only=True,
         idempotent=True),
    tool("create_note", "Create a short note and return its id.", SCHEMAS["create_note"], read_only=False,
         destructive=False),
    tool("get_note", "Get a note by its id.", SCHEMAS["get_note"], read_only=True),
    tool("delete_note", "Permanently delete a note by its id.", SCHEMAS["delete_note"], destructive=True),
]
NOTES: dict[str, str] = {}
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


def to_k(v, u):
    return v + 273.15 if u == "C" else (v - 32) * 5 / 9 + 273.15 if u == "F" else v


@validated("convert_temperature")
def convert(a):
    k = to_k(a["value"], a["from_unit"])
    if k < 0:
        return text("Temperature is below absolute zero.", is_error=True)
    out = k - 273.15 if a["to_unit"] == "C" else (k - 273.15) * 9 / 5 + 32 if a["to_unit"] == "F" else k
    return as_json({"value": round(out, 4), "unit": a["to_unit"]})


@validated("day_of_week")
def weekday(a):
    return as_json({"day": a["day"], "weekday": date.fromisoformat(a["day"]).strftime("%A")})


@validated("create_note")
def create(a):
    if not a["title"].strip():
        return text("Invalid title: must not be blank.", is_error=True)
    nid = f"n{next(_ids)}"
    NOTES[nid] = a["title"]
    return as_json({"id": nid})


@validated("get_note")
def get(a):
    if a["note_id"] not in NOTES:
        return text(f"Note '{a['note_id']}' does not exist.", is_error=True)
    return as_json({"id": a["note_id"], "title": NOTES[a["note_id"]]})


@validated("delete_note")
def delete(a):
    if NOTES.pop(a["note_id"], None) is None:
        return text(f"Note '{a['note_id']}' does not exist.", is_error=True)
    return as_json({"id": a["note_id"], "deleted": True})


if __name__ == "__main__":
    serve("clean-server", TOOLS, {"convert_temperature": convert, "day_of_week": weekday, "create_note": create,
                                   "get_note": get, "delete_note": delete})
