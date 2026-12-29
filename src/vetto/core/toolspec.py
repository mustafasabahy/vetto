"""Facts about tool definitions and tool results, compared with what the MCP specification says of them.

The functions here find a problem and describe it in words; which outcome it gets (a broken MUST is a
fail, everything else a note) depends on the rule and the negotiated version, see vetto.rules.
"""

from __future__ import annotations

import base64
import binascii
import copy
import json
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import jsonschema
from jsonschema.validators import validator_for

from vetto.core.models import ToolCallRecord

if TYPE_CHECKING:
    from vetto.targets.mcp_conn import Answer

NAME_CHARS = re.compile(r"[A-Za-z0-9_.-]*")
NAME_MAX = 128
_MIME = re.compile(r"[A-Za-z0-9][\w.+-]*/[A-Za-z0-9][\w.+-]*\s*(;.*)?", re.S)
_URI = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:.+", re.S)


# --------------------------------------------------------------------------- definitions


def schema_problem(schema: Any) -> str | None:
    """Why this is not a valid JSON Schema object, or None. Undecidable (an unknown dialect) counts as None.

    Checked against the dialect the schema names, 2020-12 when it names none. ``format`` is not asserted:
    a ``pattern`` may be a JavaScript regex that Python cannot compile.
    """
    if not isinstance(schema, dict):
        return f"it is {kind_of(schema)}, not a JSON Schema object"
    named = schema.get("$schema")
    if named is None:
        cls = jsonschema.Draft202012Validator
    else:
        cls = validator_for({"$schema": named}, default=None) if isinstance(named, str) else None
        if cls is None:
            return None if isinstance(named, str) else f"$schema is {kind_of(named)}, not a string"
    try:
        err = jsonschema.exceptions.best_match(cls(cls.META_SCHEMA).iter_errors(schema))
    except Exception:  # noqa: BLE001 - e.g. nested deeper than Python recurses: not decided
        return None
    if err is None:
        return None
    where = ".".join(str(p) for p in err.absolute_path)
    if err.validator == "anyOf" and where.rsplit(".", 1)[-1] == "type":
        return f"at '{where}': {err.instance!r} is not a JSON Schema type"
    return (f"at '{where}': " if where else "") + err.message[:200]


def usable_schema(schema: dict[str, Any], name: str = "") -> dict[str, Any]:
    """The schema to generate cases from: itself, or without its broken keywords when they stop generation.

    One tool with ``"properties": "string"`` must not end the scan of all the others. The broken schema is
    reported by its own check.
    """
    from vetto.schema.analysis import tool_probes

    if schema_problem(schema) is None:
        return schema
    try:
        tool_probes(schema, name)
        return schema
    except Exception:  # noqa: BLE001 - whatever a broken schema breaks
        pass
    fixed = copy.deepcopy(schema)
    check = jsonschema.Draft202012Validator(jsonschema.Draft202012Validator.META_SCHEMA)
    for _ in range(200):
        err = next(iter(check.iter_errors(fixed)), None)
        if err is None:
            return fixed
        if not err.absolute_path:
            break
        *parents, last = err.absolute_path
        node: Any = fixed
        for part in parents:
            node = node[part]
        del node[last]
    return {}


def name_problem(name: str) -> tuple[str, str] | None:
    """(rule id, problem) for a tool name outside the naming rules."""
    if not 1 <= len(name) <= NAME_MAX:
        return "TOOLS-NAME-001", f"the name is {len(name)} characters long"
    if not NAME_CHARS.fullmatch(name):
        bad = sorted({c for c in name if not NAME_CHARS.fullmatch(c)})
        return "TOOLS-NAME-002", f"the name contains {', '.join(repr(c) for c in bad[:5])}"
    return None


# ------------------------------------------------------------------------------- results


def kind_of(v: Any) -> str:
    return {type(None): "null", bool: "a boolean", str: "a string", list: "a list", dict: "an object"}.get(type(v), "a number")


def base64_problem(data: Any) -> str | None:
    if not isinstance(data, str):
        return "is missing" if data is None else f"is {kind_of(data)}, not base64 text"
    if data.startswith("data:"):
        return "is a data: URL, not the base64 text alone"
    try:
        base64.b64decode("".join(data.split()), validate=True)  # line breaks are common and harmless
    except (binascii.Error, ValueError) as e:
        return f"is not valid base64 ({e})"
    return None


def block_problem(b: Any) -> str | None:
    if not isinstance(b, dict):
        return f"is {kind_of(b)}, not an object"
    kind = b.get("type")
    if kind == "text":
        return None if isinstance(b.get("text"), str) else "(text) has no 'text' string"
    if kind in ("image", "audio"):
        if p := base64_problem(b.get("data")):
            return f"({kind}) 'data' {p}"
        mime = b.get("mimeType")
        if not isinstance(mime, str) or not _MIME.fullmatch(mime):
            return f"({kind}) has no 'mimeType'" if mime is None else f"({kind}) 'mimeType' is {mime!r}, not a MIME type"
        return None
    if kind == "resource_link":
        uri = b.get("uri")
        if not isinstance(uri, str) or not _URI.fullmatch(uri):
            return "(resource_link) has no 'uri'" if uri is None else f"(resource_link) 'uri' is {uri!r}, not a URI"
        return None
    if kind == "resource":
        res = b.get("resource")
        if not isinstance(res, dict) or not isinstance(res.get("uri"), str):
            return "(resource) has no 'resource.uri'"
        if "blob" in res:
            p = base64_problem(res["blob"])
            return f"(resource) 'blob' {p}" if p else None
        return None if isinstance(res.get("text"), str) else "(resource) has neither 'text' nor 'blob'"
    return f"has the unknown type {kind!r}"


def content_problem(answer: Answer) -> str | None:
    """The first content block of a tool result that a client could not use."""
    blocks = answer.raw.get("content")
    if not isinstance(blocks, list):
        return "the result has no 'content' list"
    for i, b in enumerate(blocks):
        if p := block_problem(b):
            return f"content block {i + 1} {p}"
    return f"the result does not match the MCP schema ({answer.refused})" if answer.refused else None


def mirror_problem(raw: dict[str, Any]) -> str | None:
    """A value in structuredContent that no content block carries: a client that reads only content loses it.

    The specification asks for the serialized JSON as text. Text that says the same in other words ("Deleted
    3 files" next to {"message": "Deleted 3 files", "success": true}) loses nothing, so it is not reported.
    """
    data = raw.get("structuredContent")
    if data is None:
        return None
    said = "\n".join(str(v) for v in _leaves(raw.get("content")))
    for v in _leaves(data):
        if isinstance(v, bool) or v == "":
            continue
        if not any(form in said for form in _spellings(v)):
            return f"structuredContent holds {str(v)[:60]!r}, which no content block carries"
    return None


def _leaves(v: Any) -> list[Any]:
    """Every string, number and boolean in a JSON value."""
    out, todo = [], [v]
    while todo:
        x = todo.pop()
        if isinstance(x, dict):
            todo += reversed(x.values())
        elif isinstance(x, list):
            todo += reversed(x)
        elif x is not None:
            out.append(x)
    return out


def _spellings(v: Any) -> set[str]:
    if isinstance(v, str):  # as is, or inside JSON text
        return {v, json.dumps(v)[1:-1], json.dumps(v, ensure_ascii=False)[1:-1]}
    if isinstance(v, float):  # rounded or whole in prose: 21.50 as "21.5", 3.0 as "3"
        return {str(v), f"{v:g}", *([str(int(v))] if v.is_integer() else [])}
    return {str(v), f"{v:,}"}


# a short answer that is about nothing but a missing key: servers in front of a web API often pass its error on as a result
_KEY = r"(unauthori[sz]ed|not authenticated|no access, refresh token, api key|authentication (required|failed|error)|(invalid|missing|no|expired) ([\w-]+ )?(api[ _-]?key|" \
       r"(access |auth\w* |bearer )?token|credentials)|(api[ _-]?key|token|credentials) (is |are )?(required|missing|invalid|not (set|provided|configured)))"
_WANTS_KEY = re.compile(rf"(?is)\W*(\{{.{{0,300}}(\"(status|code|statusCode|status_code)\"\s*:\s*\"?401\b|{_KEY})|"
                        rf"(error|failed|http|request|you|please|api|{_KEY})\b.{{0,150}}(\b401\b|{_KEY})|{_KEY})")


def wants_key(r: ToolCallRecord) -> bool:
    """The server answered that it has no key or no login, whether it marked that as an error or not."""
    text = (r.result_text or r.protocol_error or "").split("[server stderr]")[0]
    return len(text) < 1500 and bool(_WANTS_KEY.match(text))


# what a server says when something around it is missing: the network, the service it is for, a program, a key
_ABSENT = re.compile(r"(?i)\bfetch failed|\bgetaddrinfo\b|\bECONN(REFUSED|RESET)\b|\bENOTFOUND\b|\bETIMEDOUT\b|name resolution|name or service not known|"
                     r"nodename nor servname|\bconnection (was )?refused|network is unreachable|could not (resolve|reach|connect)|(cannot|can't|unable to|failed to) "
                     r"(connect|reach)\b|all connection attempts failed|\bcertificate\b|\b(isn't|is not|not) (running|installed|reachable|logged in|signed in)\b|"
                     r"\b(library|program|executable|binary|command) (is |was )?(missing|not found)|\btry again (shortly|later)|"
                     rf"\b[A-Z][A-Z0-9_]*_(KEY|TOKEN|SECRET|URL)\b.{{0,40}}\b(not set|required|missing)\b|{_KEY}")


def lacks_something(message: str) -> bool:
    """The server says that it could not do its work here, which is no mistake in its code. "File not found" may well be one."""
    return bool(_ABSENT.search(message[:600]))


# "Error: ...", "Invalid input: ...": a word for a refusal at the very start, and then punctuation. "Error handling in Go" is a title
_REFUSED = re.compile(r"(?i)[\W_]*(((input )?validation |type|value )?error|exception|failed|failure|invalid( [\w'\"`]+){0,3})( executing tool [\w.-]+)?\s*[:!]")


def says_refused(text: str) -> bool:
    """An answer that is in words a refusal. Asked only about input that the schema forbids: a log reader may say "Error: ..." too."""
    return bool(_REFUSED.match(text.split("[server stderr]")[0].strip())) or says_failed(text)


# "Error: ...", "Failed to read the board: ...", "Unable to list components. ...", at the very start
_COMPLAINT = re.compile(r"(?i)[\W_]*(((network|connection|request|api|http|server|internal|unexpected|unknown|validation|type|value) )?error|failure|"
                        r"exception|failed(?= to\b|:)|unable to|could not|couldn't|cannot|can't)(?![\w-])(?! handling| codes?\b| messages?\b)")


def complains(text: str) -> bool:
    """It starts as a complaint. One such answer may be a line of a log, but a tool that never says anything else showed no work."""
    return bool(_COMPLAINT.match(text.split("[server stderr]")[0].strip()))


def says_failed(text: str) -> bool:
    """A JSON object that says that the call failed, such as {"success": false}, or a short text that starts as a complaint and
    names what is missing around the server: "Error: fetch failed". A server that sends this without isError did no work, so vetto
    never counts it as a good answer. Only the words "Error: ..." are not enough for that."""
    body = text.split("[server stderr]")[0].strip()
    if len(body) < 1500 and _COMPLAINT.match(body) and lacks_something(body):
        return True
    try:
        data = json.loads(body) if body.startswith("{") else None
    except (ValueError, RecursionError):
        return False
    return isinstance(data, dict) and (bool(data.get("error")) or data.get("success") is False or str(data.get("status")).lower() in ("error", "failed"))


@dataclass
class Seen:
    """What the answers of one tool looked like over the whole scan, generated and baseline calls together."""

    answers: int = 0  # any result, isError included
    accepted: int = 0  # results that do not say that the call failed, with isError or in the data
    structured: int = 0  # results without isError that have structuredContent
    content: tuple[str, dict[str, Any], str] | None = None  # first problem: (problem, arguments, response text)
    mirror: tuple[str, dict[str, Any], str] | None = None
    silent: dict[str, Any] | None = None  # the arguments of the first error that says nothing, see crashlog.py
    crashes: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)  # (type, file:line) in the server's log: arguments
    good: dict[str, Any] | None = None  # the first arguments that were accepted
    breaks_on: dict[str, Any] | None = None  # arguments that get HTTP 500 each time, while those above work
    tries: int = 0  # how often vetto looked for the line above

    def add(self, args: dict[str, Any], rec: ToolCallRecord, answer: Answer | None) -> None:
        if answer is None:
            return
        self.answers += 1
        if self.content is None and (p := content_problem(answer)):
            self.content = (p, args, rec.result_text[:200])
        if rec.is_error or wants_key(rec):
            return
        if not (says_failed(rec.result_text or "") or complains(rec.result_text or "")):
            self.accepted += 1
            self.good = args if self.good is None else self.good
        if answer.raw.get("structuredContent") is not None:
            self.structured += 1
            if self.mirror is None and (p := mirror_problem(answer.raw)):
                self.mirror = (p, args, rec.result_text[:200])
