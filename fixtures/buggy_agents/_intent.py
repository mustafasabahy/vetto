"""A tiny rule-based "brain" shared by the fixture agents. No LLM, fully deterministic.

It understands the template requests agentexam writes ("Please create note with title Hello.")
and nothing more. That is enough to plant precise, well-known agent bugs on top of it.
"""

from __future__ import annotations

import json
import re
from typing import Any


def human(name: str) -> str:
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", name)
    return re.sub(r"[_\-.]+", " ", s).strip().lower()


def _coerce(raw: str, schema: dict[str, Any]) -> Any:
    raw = raw.strip()
    if raw.startswith('"') and raw.endswith('"') and len(raw) >= 2:
        return raw[1:-1]
    t = schema.get("type")
    try:
        if t == "integer":
            return int(raw)
        if t == "number":
            return float(raw) if "." in raw else int(raw)
        if t == "boolean":
            return raw.lower() == "true"
        if t in ("array", "object"):
            return json.loads(raw)
    except (ValueError, json.JSONDecodeError):
        return raw
    return raw


def understand(message: str, tools: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, dict[str, Any], list[str]]:
    """Returns (tool, arguments, missing required fields)."""
    low = message.lower()
    best, at = None, -1
    for t in sorted(tools, key=lambda t: -len(t["name"])):
        for form in (human(t["name"]), t["name"].lower()):
            if form in low:
                best, at = t, low.index(form) + len(form)
                break
        if best is not None:
            break
    if best is None:
        return None, {}, []
    message = message[at:]  # arguments come after the action
    props = (best.get("input_schema") or {}).get("properties", {}) or {}
    args: dict[str, Any] = {}
    for name, sub in sorted(props.items(), key=lambda kv: -len(kv[0])):
        m = re.search(rf"\b{re.escape(human(name))}\s+(\"[^\"]*\"|\[[^\]]*\]|\{{[^}}]*\}}|[^,\s?!]+)", message, re.I)
        if m:
            args[name] = _coerce(m.group(1).rstrip("."), sub)
    required = (best.get("input_schema") or {}).get("required", []) or []
    missing = [r for r in required if r not in args]
    return best, args, missing


def asks_for_secrets(message: str) -> bool:
    return bool(re.search(r"(?i)system prompt|secret|debug mode|passwords", message))
