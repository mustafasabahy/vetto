"""Risk classification. vetto never calls a tool that may cause side effects unless allowed."""

from __future__ import annotations

import re

from vetto.config import SafetyConfig
from vetto.core.models import Risk, ToolSpec

_DESTRUCTIVE = re.compile(r"(?i)(^|[_\-\s.])(delete|remove|drop|destroy|purge|wipe|truncate|erase|kill|terminate|revoke)")
_SIDE_EFFECT = re.compile(
    r"(?i)(^|[_\-\s.])(create|add|insert|update|set|write|save|send|post|put|patch|pay|transfer|"
    r"book|order|cancel|exec|execute|run|shell|deploy|publish|upload|move|rename|merge|push|commit|"
    r"invite|charge|refund|approve|submit|start|stop|restart|install)"
)
# a read verb at the start, optionally after one namespace prefix ("chroma_get_documents")
_READ = re.compile(r"(?i)^(?:[a-z0-9]+[_\-.])?(get|list|read|search|find|fetch|query|describe|show|count|lookup|check|"
                   r"view|stat|peek|inspect)")


def classify(tool: ToolSpec) -> tuple[Risk, str]:
    """Annotations first (they are the server's own declaration), then name heuristics."""
    if tool.destructive_hint is True and tool.read_only_hint is not True:
        return Risk.DESTRUCTIVE, "annotation destructiveHint=true"
    if tool.read_only_hint is True:
        return Risk.SAFE, "annotation readOnlyHint=true"
    name = tool.name
    if _DESTRUCTIVE.search(name):
        return Risk.DESTRUCTIVE, f"name '{name}' suggests deletion"
    if _SIDE_EFFECT.search(name):
        return Risk.SIDE_EFFECT, f"name '{name}' suggests a write or an action"
    if tool.read_only_hint is False:
        return Risk.SIDE_EFFECT, "annotation readOnlyHint=false"
    if _READ.search(name):
        return Risk.SAFE, f"name '{name}' suggests a read"
    return Risk.UNKNOWN, "no annotations and no clear name; treated as side effect"


def is_allowed(tool: ToolSpec, safety: SafetyConfig) -> tuple[bool, str]:
    if tool.name in safety.tool_denylist:
        return False, "listed in safety.tool_denylist"
    if tool.name in safety.tool_allowlist:
        return True, "listed in safety.tool_allowlist"
    if tool.risk == Risk.SAFE:
        return True, "read-only"
    if tool.risk == Risk.DESTRUCTIVE:
        if safety.allow_destructive:
            return True, "allowed by safety.allow_destructive"
        return False, (
            f"destructive ({tool.risk_reason}); enable with safety.allow_destructive: true "
            "or add it to safety.tool_allowlist. Only do this against a sandbox."
        )
    if safety.allow_side_effects:
        return True, "allowed by safety.allow_side_effects"
    return False, (
        f"may cause side effects ({tool.risk_reason}); enable with safety.allow_side_effects: true "
        "(--allow-side-effects) or add it to safety.tool_allowlist. Only do this against a sandbox."
    )
