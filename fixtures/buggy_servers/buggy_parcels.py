"""Parcel MCP server with PLANTED unknown-field bugs. See BUGS.md."""

import os
import sys

import jsonschema

sys.path.insert(0, os.path.dirname(__file__))
from _base import as_json, serve, text, tool  # noqa: E402

PARCELS = [{"code": "P1", "status": "sent"}, {"code": "P2", "status": "lost"}]


def closed(required, **properties):
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


FIND = closed([], status={"type": "string", "enum": ["sent", "lost"], "description": "Only parcels with this status."})
QUOTE = closed(
    ["address", "items"],
    address=closed(["country"], country={"type": "string", "enum": ["DE", "EG"], "description": "Country code."}),
    items={"type": "array", "minItems": 1, "maxItems": 5, "description": "What is in the parcel.", "items": closed(
        ["grams"], grams={"type": "integer", "minimum": 1, "maximum": 30000, "description": "Weight of the item."})},
)
QUOTE["properties"]["address"]["description"] = "Where the parcel goes."


def error(a, schema):
    err = jsonschema.exceptions.best_match(jsonschema.Draft202012Validator(schema).iter_errors(a))
    return text(f"Invalid input: {err.message}", is_error=True) if err else None


def find_parcels(a):
    a = {k: v for k, v in a.items() if k in FIND["properties"]}  # BUG 1: a misspelled filter just disappears
    return error(a, FIND) or as_json({"parcels": [p for p in PARCELS if a.get("status", p["status"]) == p["status"]]})


def open_nested(schema):
    """The same schema, but nested objects accept any extra field."""
    if not isinstance(schema, dict):
        return schema
    return {k: open_nested(v) for k, v in schema.items() if k != "additionalProperties"}


def quote_delivery(a):
    # BUG 2: unknown fields are checked at the top level only
    bad = error(a, {**open_nested(QUOTE), "additionalProperties": False})
    return bad or as_json({"cents": 400 + sum(i["grams"] for i in a["items"]) // 100})


TOOLS = [
    tool("find_parcels", "List parcels, optionally filtered by status.", FIND, read_only=True, idempotent=True),
    tool("quote_delivery", "Calculate the delivery price of a parcel.", QUOTE, read_only=True, idempotent=True),
]

if __name__ == "__main__":
    serve("buggy-parcels", TOOLS, {"find_parcels": find_parcels, "quote_delivery": quote_delivery})
