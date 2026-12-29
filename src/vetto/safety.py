"""Risk classification. vetto never calls a tool that may cause side effects unless allowed."""

from __future__ import annotations

import itertools
import re

from vetto.config import SafetyConfig
from vetto.core.models import Risk, ToolSpec

# A name is split into words and each word is compared with verb forms: the verb itself and its
# inflections ("delete", "deletes", "deleted", "deleting"), never any word that merely starts with it, so
# "dropdown", "settings", "address" and "payments" are not verbs.
#
# A read verb at the start ("get", or "chroma_get" with one namespace word) makes the words after it the
# thing being read: "getOrders", "list_deleted_items", "get_removed_users". After a read verb only the bare
# verb counts ("find_replace", "query_execute", "get_order"), or any form after "and"/"or"/"then"
# ("getAndDeleteUser", "getOrCreateUser", "fetch_and_reset").
_DESTRUCTIVE = ("delete", "remove", "drop", "destroy", "purge", "wipe", "truncate", "erase", "kill",
                "terminate", "revoke", "uninstall", "unlink", "clear", "reset", "rm", "del", "flush", "nuke")
_SIDE_EFFECT = ("create", "add", "insert", "update", "set", "write", "save", "send", "post", "put", "patch",
                "pay", "transfer", "book", "order", "cancel", "exec", "execute", "run", "shell", "deploy",
                "publish", "upload", "move", "rename", "merge", "push", "commit", "invite", "charge", "refund",
                "approve", "submit", "start", "stop", "restart", "install", "replace", "upsert", "modify",
                "restore", "increment", "decrement", "edit", "apply", "mark", "close", "lock", "unlock", "sync",
                "grant", "reject", "accept", "decline", "assign", "unassign", "enable", "disable", "toggle",
                "archive", "unarchive", "subscribe", "unsubscribe", "register", "mutate", "checkout", "checkin",
                "login", "logout", "signin", "signout", "signup", "optin", "optout")
_IRREGULAR = {"send": ("sent",), "run": ("ran",), "write": ("wrote", "written"), "pay": ("paid",)}
# two words that together are an action: "check_out", "logIn", "sign-up"
_PHRASE = re.compile(r"\b(check|log|sign|opt) (out|in|up|on|off)\b")
# What reaches somebody else, or agrees to something in the user's name. "post" is a thing as often as an action ("blog_post_search")
_OUT = ("send", "submit", "publish", "upload", "accept", "approve", "decline", "reject", "pay", "purchase", "buy", "refund", "unsubscribe")
_THING = frozenset({"status", "history", "policy", "details", "info", "limits"})  # "upload_status", "purchase_history": what these read
_READ = ("get", "list", "read", "search", "find", "fetch", "query", "describe", "show", "count", "lookup", "check",
         "view", "stat", "peek", "inspect")
_JOIN = frozenset({"and", "or", "then"})

_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")


def _forms(verb: str) -> set[str]:
    out = {verb, verb + "s", verb + "es", verb + "ed", verb + "ing", *_IRREGULAR.get(verb, ())}
    if verb.endswith("e"):
        out |= {verb + "d", verb[:-1] + "ing"}
    if len(verb) >= 3 and verb[-1] not in "aeiouwxy" and verb[-2] in "aeiou" and verb[-3] not in "aeiou":
        out |= {verb + verb[-1] + "ed", verb + verb[-1] + "ing"}  # drop → dropped, stop → stopping
    return out


_DESTRUCTIVE_FORMS = frozenset().union(*map(_forms, _DESTRUCTIVE))
_SIDE_EFFECT_FORMS = frozenset().union(*map(_forms, _SIDE_EFFECT))


def words(name: str) -> list[str]:
    """Split a tool name into lowercase words: snake_case, kebab-case, dot.case and camelCase."""
    return [w.lower() for part in re.split(r"[^A-Za-z0-9]+", name) for w in _CAMEL.findall(part)]


def _read_lead(ws: list[str]) -> int | None:
    """Index of a read verb that opens the name (first word, or second after one namespace word)."""
    actions = _DESTRUCTIVE_FORMS | _SIDE_EFFECT_FORMS
    for i, w in enumerate(ws[:2]):
        if w in actions:
            return None  # "run_query": the name opens with an action, "query" is its object
        if w.startswith(_READ):
            return i
    return None


def _action_words(ws: list[str], *, trust_reads: bool = False) -> list[tuple[str, bool]]:
    """(word, any_form) for each word that may be a verb. any_form=False: only the bare verb counts.

    trust_reads: the server declared readOnlyHint=true. Then only the verb position (the first word, or
    the second after a namespace word) and words after a conjunction count, so "get_kill_switch_status"
    is believed while "chroma_delete_collection" and "getAndDeleteUser" are not.
    """
    lead = _read_lead(ws)
    # the verb position: the first word, or the second after one namespace word ("chroma_delete_x")
    verb_at = {0} if ws and ws[0].startswith(_READ) else {0, 1}
    out: list[tuple[str, bool]] = []
    for i, w in enumerate(ws):
        joined = i > 0 and ws[i - 1] in _JOIN
        if trust_reads:
            if i in verb_at or joined:
                out.append((w, True))
        elif lead is None:
            out.append((w, True))
        elif i > lead:
            out.append((w, joined))
    return out


# add(a, b), "Add two numbers": arithmetic, not an entry in a list. Everything has to say so, or it stays a possible write.
_MATH = frozenset({"add", "sum", "plus", "subtract", "minus", "multiply", "times", "divide", "modulo", "power", "two", "numbers"})
_OPERAND = re.compile(r"(?i)[a-z]|(num(ber)?|n|x|value)?_?(\d|one|two|a|b)|first|second|left|right")
_NUMBERS = frozenset({"number", "numbers", "integer", "integers", "sum", "product", "difference", "quotient"})


def _arithmetic(tool: ToolSpec, ws: list[str]) -> bool:
    fields = tool.input_schema.get("properties") or {}
    said = {w for part in re.findall(r"[A-Za-z]+", tool.description or "") for w in words(part)}
    return (set(ws) <= _MATH and len(fields) >= 2
            and all(_OPERAND.fullmatch(k) and isinstance(v, dict) and v.get("type") in ("integer", "number") for k, v in fields.items())
            and bool(said & _NUMBERS) and not (said - _forms("add")) & (_DESTRUCTIVE_FORMS | _SIDE_EFFECT_FORMS))


# What a tool without annotations and without a read verb in its name may still say of itself: "Validate a form", "Returns the
# version". Only verbs that nobody uses for sending, buying or changing. "report", "scan", "suggest", "open", "return a parcel"
# and "generate" can all reach somebody or leave something behind, so they are not here.
_THINK = ("validate", "verify", "calculate", "compute", "compare", "analyze", "analyse", "explain", "diagnose", "estimate", "parse",
          "detect", "summarize", "retrieve", "recall", "examine", "consultar", "buscar", "obter", "obtener",
          "calcular", "validar", "verificar", "comparar", "analisar", "analizar", "pesquisar")
_TELLS = frozenset().union(*map(_forms, (*_READ, *_THINK))) - _forms("view") | {"returns"}
# verbs that change, send or store something, or steer a program somebody looks at, and are too often plain nouns to go into _SIDE_EFFECT
_CHANGES = ("generate", "import", "export", "download", "trigger", "launch", "schedule", "store", "persist", "record", "ingest", "index",
            "reindex", "rebuild", "reload", "refresh", "relist", "clone", "copy", "duplicate", "convert", "attach", "detach", "connect",
            "reconnect", "disconnect", "undo", "redo", "open", "navigate", "click", "type", "press", "scroll", "select", "switch", "train",
            "fix", "repair", "migrate", "resize", "resume", "pause", "sign", "seal", "pin", "unpin", "forget", "remember", "promote",
            "say", "speak", "tell", "reply", "respond", "notify", "ask", "setup", "init", "initialize", "configure",
            "enviar", "criar", "crear", "excluir", "eliminar", "borrar", "apagar", "baixar", "descargar", "cancelar", "emitir", "manifestar",
            "atualizar", "actualizar", "gravar", "guardar", "salvar", "assinar", "firmar", "pagar")
_CHANGES_FORMS = frozenset().union(*map(_forms, _CHANGES))
# a parameter that makes a tool write, run something, or choose among actions
_ACTS = re.compile(r"(?i)^(dry_?run|confirm\w*|force|apply|commit|persist|store|update|delete|remove|fix|(auto_?)?(save|write|fix)\w*|"
                   r"(out|output|dest\w*|export|download)(_?(path|file|dir\w*|folder|name))?|overwrite|action|operation|op|command|cmd|code|"
                   r"script|sql|method|body|webhook\w*|callback\w*)$")
_NO_WRITE = re.compile(r"(?i)\bread[- ]only\b|\b(does not|doesn't|do not|don't|never|without|no) (?:\w+ly )?\w+")  # "without modifying": the one word after it
_ON_SCREEN = re.compile(r"(?i)(show|display)\w*\b.*\b(message|notification|dialog|pop-?up|toast|alert|reply)\b")
_LINKS = frozenset({"and", "or", "then", "also", "to", "y", "e", ",", ";", "/", "&", "+"})
# "and redeem it", "by calling it", "then blurs the faces": a verb with an object that vetto does not know may do anything
_AND_ACTS = re.compile(r"(?i)\b(?:and|or|then|also|by)\s+(?:(?:then|also|\w+ly)\s+)?([a-z]+)\s+(?:it|them|him|her|the|an?|its|their|your|this|that|these|"
                       r"those|all|every|each|one)\b")
_HARMLESS = frozenset().union(*map(_forms, ("give", "return", "report", "suggest", "recommend", "extract", "highlight", "flag", "rank", "group", "sort",
                                            "score", "filter", "determine", "see", "tell", "render", "use", "is", "discover", "cite"))) | frozenset(
    ["for", "in", "of", "on", "with", "from", "by", "to", "at", "as", "into", "per", "against", "between", "within", "under", "over", "whether", "if", "how", "what", "which", "when", "where", "why", "about", "across", "during", "after", "before", "since", "until", "not", "only", "both", "are", "was", "were", "has", "have", "does", "do", "can", "may"])
# checking one of these can reach a person or use it up: "Verify a phone number", "Validate a coupon"
_REACHES = re.compile(r"(?i)\b(e-?mails?|phones?|sms|otp|one-time|passcodes?|coupons?|vouchers?|tickets?|identity|cards?)\b")
_CHECKS = _forms("verify") | _forms("validate")
_QUIET = re.compile(r"(?i)\bin[- ]place\b|\b(back(ing|s)? ?up|acknowledg\w*|redeem\w*|consum(es?|ing)|charg(es?|ing)|expires? the)\b")


# A sentence can always say more than a list of words knows ("Verify a user, giving them the blue badge"), so vetto calls such a
# tool only after --allow-described.
DESCRIBED = "only its description says that it reads"


def _says_it_reads(tool: ToolSpec, ws: list[str]) -> bool:
    """Name, description and parameters all have to fit: one word about a change, wherever it stands, and vetto does not call it."""
    said = _NO_WRITE.sub(" ", (tool.description or "")[:4000])
    told = [w.lower() for w in re.findall(r"[^\W\d_]+", said)]
    first = re.split(r"(?<=[.!?])\s|\n", said.strip(), maxsplit=1)[0]
    parts = [x for x in re.findall(r"[a-z]+|[,;/&+]", first.lower()) if not x.endswith("ly")]
    follows = {b for a, b in itertools.pairwise(parts) if a in _LINKS}  # "Validates the form, then stores it"
    actions = _DESTRUCTIVE_FORMS | _SIDE_EFFECT_FORMS
    return (bool(told) and (told[0] in _TELLS or bool(_TELLS & set(ws[:2])))
            and not (set(ws) | follows | {told[0]}) & (_CHANGES_FORMS | set(_OUT)) and not set(told) & actions
            and not {"credit", "credits"} & set(told) and not _ON_SCREEN.match(first) and not _QUIET.search(said)
            and not any(v.lower() not in _TELLS | _HARMLESS for v in _AND_ACTS.findall(first))
            and not (_REACHES.search(f"{first} {' '.join(ws)}") and _CHECKS & {told[0], *ws})
            and not any(_ACTS.match(k) for k in tool.input_schema.get("properties") or {}))


def _is(verbs: tuple[str, ...], forms: frozenset[str], candidates: list[tuple[str, bool]]) -> bool:
    return any(w in forms if any_form else w in verbs for w, any_form in candidates)


def classify(tool: ToolSpec) -> tuple[Risk, str]:
    """Annotations first (they are the server's own declaration), then name heuristics."""
    name = tool.name
    ws = words(name)
    if tool.destructive_hint is True and tool.read_only_hint is not True:
        return Risk.DESTRUCTIVE, "annotation destructiveHint=true"
    if tool.read_only_hint is True:
        # Annotations are hints from the server under test, not a guarantee. A tool that says it is
        # read-only but is named like a deletion is not trusted, and neither is one that sends something: a call
        # may change nothing on the server and still reach somebody. "run_query" and "deploy_status" are believed.
        if _is(_DESTRUCTIVE, _DESTRUCTIVE_FORMS, _action_words(ws, trust_reads=True)):
            return Risk.DESTRUCTIVE, f"name '{name}' suggests deletion, although it declares readOnlyHint=true"
        if any((w in _OUT and not (w in ("upload", "purchase", "refund") and ws[-1] in _THING))
               or (w == "post" and not any(x.startswith(_READ) for x in ws)) for w, _ in _action_words(ws, trust_reads=True)):
            return Risk.SIDE_EFFECT, f"name '{name}' suggests that it sends or accepts something, although it declares readOnlyHint=true"
        return Risk.SAFE, "annotation readOnlyHint=true"
    candidates = _action_words(ws)
    if _is(_DESTRUCTIVE, _DESTRUCTIVE_FORMS, candidates):
        return Risk.DESTRUCTIVE, f"name '{name}' suggests deletion"
    if tool.read_only_hint is None and _arithmetic(tool, ws):
        return Risk.SAFE, f"name '{name}', its number arguments and its description suggest plain arithmetic"
    if _is(_SIDE_EFFECT, _SIDE_EFFECT_FORMS, candidates) or _PHRASE.search(" ".join(ws)):
        return Risk.SIDE_EFFECT, f"name '{name}' suggests a write or an action"
    if tool.read_only_hint is False:
        return Risk.SIDE_EFFECT, "annotation readOnlyHint=false"
    if _read_lead(ws) is not None:
        return Risk.SAFE, f"name '{name}' suggests a read"
    if tool.read_only_hint is None and _says_it_reads(tool, ws):
        return Risk.UNKNOWN, DESCRIBED
    return Risk.UNKNOWN, "no annotations and no clear name; treated as side effect"


# Tools that are slow on purpose: probing them only waits for timeouts. The name decides; a description
# phrase must be explicit ("long-running"), since "waits for" or "delay" also describe ordinary tools.
# the name has to say the tool itself waits: sleep, wait_for_x, long_running_task. A tool that reads a delay
# (get_flight_delay, get_wait_time) is an ordinary tool.
_SLOW_NAME = re.compile(r"(?i)long[_-]?running|^slow([_-]|$)|^(sleep|wait|delay)([_-]|$|(?-i:[A-Z]))")
_SLOW_TEXT = re.compile(r"(?i)\blong[- ]running (operation|task|job)\b|\btakes (several|many) (seconds|minutes)\b")


def reads_first(name: str) -> bool:
    return _read_lead(words(name)) is not None


def slow_by_design(tool: ToolSpec) -> bool:
    return bool(_SLOW_NAME.search(tool.name) or _SLOW_TEXT.search(tool.description or ""))


def is_allowed(tool: ToolSpec, safety: SafetyConfig) -> tuple[bool, str]:
    if tool.name in safety.tool_denylist:
        return False, "listed in safety.tool_denylist"
    if tool.name in safety.tool_allowlist:
        return True, "listed in safety.tool_allowlist"
    if slow_by_design(tool):
        return False, ("slow by design (its name or description says it waits on purpose), so probing it only "
                       "waits for timeouts; add it to safety.tool_allowlist to test it anyway")
    if tool.risk == Risk.SAFE:
        return True, "read-only"
    if tool.risk == Risk.DESTRUCTIVE:
        if by := safety.allows("allow_destructive"):
            return True, f"allowed by {by}"
        return False, (
            f"destructive ({tool.risk_reason}); enable with safety.allow_destructive: true "
            "or add it to safety.tool_allowlist. Only do this against a sandbox."
        )
    if by := safety.allows("allow_side_effects"):
        return True, f"allowed by {by}"
    return False, (
        f"may cause side effects ({tool.risk_reason}); enable with safety.allow_side_effects: true "
        "(--allow-side-effects) or add it to safety.tool_allowlist. Only do this against a sandbox."
    )
