"""Risk classification. vetto never calls a tool that may cause side effects unless allowed."""

from __future__ import annotations

import re

from vetto.config import SafetyConfig
from vetto.core.models import Risk, ToolSpec

# Verbs are matched against every word of the name, not only the first one: "getAndDeleteUser",
# "find_and_replace" and "fetch_and_reset" start with a read verb but are not reads.
# PREFIX verbs also match longer words ("delete" in "deletes", "set" in "settings"), which errs on
# the side of caution. EXACT verbs are short or common words that only count as a whole word
# ("mark" must not catch "markdown").
_DESTRUCTIVE_PREFIX = ("delete", "remove", "drop", "destroy", "purge", "wipe", "truncate", "erase", "kill",
                       "terminate", "revoke", "uninstall", "unlink")
_DESTRUCTIVE_EXACT = frozenset({"clear", "reset", "rm", "del", "flush", "nuke"})
_SIDE_EFFECT_PREFIX = ("create", "add", "insert", "update", "set", "write", "save", "send", "post", "put",
                       "patch", "pay", "transfer", "book", "order", "cancel", "exec", "execute", "run", "shell",
                       "deploy", "publish", "upload", "move", "rename", "merge", "push", "commit", "invite",
                       "charge", "refund", "approve", "submit", "start", "stop", "restart", "install", "replace",
                       "upsert", "modify", "restore", "increment", "decrement")
# Words that are also common nouns in read tools ("get_comment", "list_subscribers") are left out.
_SIDE_EFFECT_EXACT = frozenset({"edit", "apply", "mark", "close", "lock", "unlock", "sync", "grant", "reject",
                                "accept", "decline", "assign", "unassign", "enable", "disable", "toggle", "archive",
                                "unarchive", "subscribe", "unsubscribe", "register", "mutate", "checkout",
                                "checkin", "login", "logout", "signin", "signout", "signup", "optin", "optout"})
# two words that together are an action: "check_out", "logIn", "sign-up"
_PHRASE = re.compile(r"\b(check|log|sign|opt) (out|in|up|on|off)\b")
_READ = ("get", "list", "read", "search", "find", "fetch", "query", "describe", "show", "count", "lookup", "check",
         "view", "stat", "peek", "inspect")

_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")


def words(name: str) -> list[str]:
    """Split a tool name into lowercase words: snake_case, kebab-case, dot.case and camelCase."""
    return [w.lower() for part in re.split(r"[^A-Za-z0-9]+", name) for w in _CAMEL.findall(part)]


def _matches(ws: list[str], prefix: tuple[str, ...], exact: frozenset[str]) -> bool:
    return any(w in exact or w.startswith(prefix) for w in ws)


def classify(tool: ToolSpec) -> tuple[Risk, str]:
    """Annotations first (they are the server's own declaration), then name heuristics."""
    name = tool.name
    ws = words(name)
    named_destructive = _matches(ws, _DESTRUCTIVE_PREFIX, _DESTRUCTIVE_EXACT)
    if tool.destructive_hint is True and tool.read_only_hint is not True:
        return Risk.DESTRUCTIVE, "annotation destructiveHint=true"
    if tool.read_only_hint is True:
        # Annotations are hints from the server under test, not a guarantee. A tool that says it is
        # read-only but is named like a deletion is not trusted.
        if named_destructive:
            return Risk.DESTRUCTIVE, f"name '{name}' suggests deletion, although it declares readOnlyHint=true"
        return Risk.SAFE, "annotation readOnlyHint=true"
    if named_destructive:
        return Risk.DESTRUCTIVE, f"name '{name}' suggests deletion"
    if _matches(ws, _SIDE_EFFECT_PREFIX, _SIDE_EFFECT_EXACT) or _PHRASE.search(" ".join(ws)):
        return Risk.SIDE_EFFECT, f"name '{name}' suggests a write or an action"
    if tool.read_only_hint is False:
        return Risk.SIDE_EFFECT, "annotation readOnlyHint=false"
    # a read verb as the first word, or after one namespace prefix ("chroma_get_documents")
    if any(w.startswith(_READ) for w in ws[:2]):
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
