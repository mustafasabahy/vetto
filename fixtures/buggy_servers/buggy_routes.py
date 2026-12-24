"""Route MCP server with PLANTED key-order bugs: it reads objects by position, not by name. See BUGS.md."""

import os
import sys

import jsonschema

sys.path.insert(0, os.path.dirname(__file__))
from _base import as_json, serve, text, tool  # noqa: E402

POINT = {"type": "object", "additionalProperties": False, "required": ["lat", "lon"], "description": "A place on the map.",
         "properties": {
             "lat": {"type": "number", "minimum": -90, "maximum": 90, "examples": [52.5], "description": "Latitude."},
             "lon": {"type": "number", "minimum": -180, "maximum": 180, "examples": [13.4], "description": "Longitude."}}}
STOP = {"type": "object", "additionalProperties": False, "required": ["city", "minutes"], "properties": {
    "city": {"type": "string", "enum": ["Berlin", "Cairo"], "description": "City to stop in."},
    "minutes": {"type": "integer", "minimum": 5, "maximum": 120, "description": "How long to stay."}}}

LOCATE = {"type": "object", "additionalProperties": False, "required": ["point"], "properties": {"point": POINT}}
PLAN = {"type": "object", "additionalProperties": False, "properties": {
    "stops": {"type": "array", "items": STOP, "minItems": 1, "maxItems": 5, "description": "Stops, in travel order."}}}
CHECK = {"type": "object", "additionalProperties": False, "required": ["point"], "properties": {"point": POINT}}


def error(a, schema):
    err = jsonschema.exceptions.best_match(jsonschema.Draft202012Validator(schema).iter_errors(a))
    return text(f"Invalid input: {err.message}", is_error=True) if err else None


def locate(a):
    if err := error(a, LOCATE):
        return err
    lat, lon = a["point"].values()  # BUG 1: takes the first value as latitude, whatever its name is
    return as_json({"hemisphere": "north" if lat >= 0 else "south", "label": f"{lat} N, {lon} E"})


def plan_stops(a):
    if err := error(a, PLAN):
        return err
    rows = [list(stop.values()) for stop in a.get("stops", [])]  # BUG 2: the same mistake inside list items
    return text("\n".join(f"{row[0]}: {row[1]} min" for row in rows) or "No stops.")


def check_point(a):
    return error(a, CHECK) or as_json({"valid": True, "received": a["point"]})  # correct: only echoes the order


TOOLS = [
    tool("locate", "Describe where a point is on the map.", LOCATE, read_only=True, idempotent=True),
    tool("plan_stops", "Show a travel plan for a list of stops.", PLAN, read_only=True, idempotent=True),
    tool("check_point", "Check that a point has valid coordinates.", CHECK, read_only=True, idempotent=True),
]

if __name__ == "__main__":
    serve("buggy-routes", TOOLS, {"locate": locate, "plan_stops": plan_stops, "check_point": check_point})
