"""Manifest validator MCP server with a PLANTED consistency bug. See BUGS.md.

Modeled on a real bug: a validator loads a per-version schema whose allowed-version list
forgets some versions, so a correct manifest is rejected just because of its version number.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from _base import as_json, serve, text, tool  # noqa: E402

SUPPORTED = ["1.0.0", "1.1.0", "1.2.0", "1.3.0", "1.4.0"]
KNOWN_TO_SCHEMA = ["1.0.0", "1.1.0", "1.3.0", "1.4.0"]  # BUG: 1.2.0 is supported but missing here

TOOLS = [
    tool("validate_manifest", "Validates a manifest file. Returns {isValid, errors}.",
         {"type": "object", "properties": {
             "path": {"type": "string", "description": "Absolute path to the manifest file."}},
          "required": ["path"]}, read_only=True, idempotent=True),
]


def validate(a):
    try:
        with open(a.get("path", "")) as f:
            doc = json.load(f)
    except (OSError, ValueError) as e:
        return text(f"Cannot read manifest: {e}", is_error=True)
    errors = []
    if doc.get("version") not in KNOWN_TO_SCHEMA:
        errors.append({"instancePath": "/version", "message": "must be equal to one of the allowed values"})
    if not isinstance(doc.get("id"), str) or not doc.get("id"):
        errors.append({"instancePath": "/id", "message": "must be a non-empty string"})
    return as_json({"isValid": not errors, "errors": errors})


if __name__ == "__main__":
    serve("buggy-validator", TOOLS, {"validate_manifest": validate})
