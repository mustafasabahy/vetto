"""Resources, resource templates, prompts and completion: what vetto sends for them, and what a usable answer is.

A request for one of them is a ToolCall with another ``method``, so sending, judging, confirming and replaying
work as for a tool. ``tool`` holds the uri, the uriTemplate or the prompt name; ``arguments`` the values.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Iterable
from typing import Any
from urllib.parse import unquote

from mcp.shared.uri_template import InvalidUriTemplate, UriTemplate

from vetto.config import Config
from vetto.core.models import SurfaceItem, ToolSpec
from vetto.core.toolspec import base64_problem, block_problem, kind_of

READ, PROMPT, COMPLETE = "resources/read", "prompts/get", "completion/complete"
NO_RESOURCE = "vetto-test://no-such-resource"
NO_PROMPT = "vetto_nonexistent_prompt"
EXAMPLE = " with your example "  # how a finding says that the refused value came from the user
NOT_HERE = "It says that something it needs is not here"  # and that this is why it failed
# a first guess for a value nobody gave: an id or a number is more often "1" than a word
_NUMBER = re.compile(r"(?i)(^|_)(id|uuid|key|num|number|count|page|index|year|limit|version|line|day|month)$|[a-z](Id|Number|Count|Page)$")
_BINARY = re.compile(r"(?i)(image/(?!svg)|audio/|video/|application/(pdf|zip|gzip|octet-stream)\b)")


def chosen(items: Iterable[SurfaceItem], cfg: Config) -> list[SurfaceItem]:
    """The items one scan tests: each once, without the denied ones, up to runs.max_listed_items."""
    unique = {i.id: i for i in items if i.id and i.id not in cfg.safety.tool_denylist}
    return list(unique.values())[:cfg.runs.max_listed_items]


def as_spec(item: SurfaceItem, method: str) -> ToolSpec:
    """A prompt or a template as something that takes string arguments."""
    names = [a["name"] for a in item.arguments]
    return ToolSpec(name=item.id, method=method, input_schema={
        "type": "object", "required": [a["name"] for a in item.arguments if a.get("required") is True],
        "properties": {n: {"type": "string", "examples": [item.values.get(n) or ("1" if _NUMBER.search(n) else "example")]}
                       for n in names}})


def matched(template: str, uri: str) -> dict[str, str] | None:
    """The values that turn this template into this uri. None: no match, or the template cannot be parsed."""
    try:
        found = UriTemplate.parse(template).match(uri)
    except InvalidUriTemplate:
        return None
    return {k: v for k, v in found.items() if isinstance(v, str)} if found is not None else None


def completion_args(item: SurfaceItem, method: str, argument: str, value: str) -> dict[str, Any]:
    known = {k: v for k, v in item.values.items() if k != argument}
    return {"ref": "ref/prompt" if method == PROMPT else "ref/resource", "argument": {"name": argument, "value": value},
            **({"context": {"arguments": known}} if known else {})}


def params_of(method: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
    """The JSON-RPC params of a request that is not a tool call."""
    if method == PROMPT:
        return {"name": name, "arguments": args}
    if method == READ:
        return {"uri": UriTemplate.parse(name).expand(args) if args else name}
    if method == COMPLETE:
        kind = args["ref"]
        return {**args, "ref": {"type": kind, "name" if kind == "ref/prompt" else "uri": name}}
    return args


def text_of(method: str, raw: dict[str, Any]) -> str:
    """What a reader of this result sees. A blob counts too: a file that came back is a file that came back."""
    if method == COMPLETE:
        return "\n".join(map(str, completion_values(raw)))
    if method == READ:
        parts = raw.get("contents")
    else:
        messages = raw.get("messages")
        parts = [m.get("content") for m in messages if isinstance(m, dict)] if isinstance(messages, list) else None
    out = []
    for p in parts if isinstance(parts, list) else []:
        part = p.get("resource", p) if isinstance(p, dict) else None
        said = part.get("text") if isinstance(part, dict) else None
        if isinstance(part, dict) and isinstance(part.get("blob"), str):
            try:
                said = base64.b64decode(part["blob"]).decode()
            except ValueError:
                said = "[binary data]"
        out.append(str(said) if said is not None else "[content]")
    return "\n".join(out)


def completion_values(raw: dict[str, Any] | None) -> list[Any]:
    found = (raw or {}).get("completion")
    values = found.get("values") if isinstance(found, dict) else None
    return values if isinstance(values, list) else []


# ------------------------------------------------------------------------------ problems

Problem = tuple[str | None, str]  # (rule id when the specification says so, what is wrong)


def answer_problem(method: str, name: str, raw: dict[str, Any], mime: str | None = None, listed: bool = False) -> Problem | None:
    """What a client could not use in this result: a broken rule before anything else."""
    find = {READ: lambda: _contents(name, raw, mime, listed), PROMPT: lambda: _messages(raw), COMPLETE: lambda: _values(raw)}
    found = find[method]()
    return next((p for p in found if p[0]), found[0] if found else None)


def _contents(uri: str, raw: dict[str, Any], mime: str | None, listed: bool) -> list[Problem]:
    contents = raw.get("contents")
    if not isinstance(contents, list):
        return [(None, "the result has no 'contents' list")]
    out: list[Problem] = []
    for i, c in enumerate(contents):
        at = f"content {i + 1}"
        if not isinstance(c, dict) or not isinstance(c.get("uri"), str):
            out.append((None, f"{at} has no 'uri'"))
            continue
        sent = c.get("mimeType")
        if "blob" in c:
            if p := base64_problem(c["blob"]):
                out.append(("RES-SEC-002" if _undecodable(c["blob"]) else None, f"{at}: 'blob' {p}"))
        elif not isinstance(c.get("text"), str):
            out.append((None, f"{at} has neither a 'text' string nor a 'blob'"))
        elif _BINARY.match(str(sent or mime or "")):
            out.append((None, f"{at} is {sent or mime} but was sent as 'text', which damages binary data"))
        if mime and isinstance(sent, str) and _plain(sent) != _plain(mime) and len(contents) == 1:
            out.append((None, f"it is listed as {mime} but comes back as {sent}"))
        if listed and len(contents) == 1 and unquote(c["uri"]).rstrip("/") != unquote(uri).rstrip("/"):
            out.append((None, f"the content that comes back says it is {c['uri'][:120]!r}"))
    return out


def _messages(raw: dict[str, Any]) -> list[Problem]:
    messages = raw.get("messages")
    if not isinstance(messages, list):
        return [(None, "the result has no 'messages' list")]
    out: list[Problem] = []
    for i, m in enumerate(messages):
        at = f"message {i + 1}"
        if not isinstance(m, dict) or m.get("role") not in ("user", "assistant"):
            out.append((None, f"{at} has the role {m.get('role') if isinstance(m, dict) else m!r}, not 'user' or 'assistant'"))
            continue
        block = m.get("content")
        if p := block_problem(block):
            b = block if isinstance(block, dict) else {}
            rule = {"image": "PRM-IMG-001", "audio": "PRM-AUD-001"}.get(str(b.get("type")))
            # data that only lacks its padding can still be read; the MIME type is part of the rule
            readable = base64_problem(b.get("data")) and not _undecodable(b.get("data"))
            out.append((None if readable else rule, f"{at}: its content {p}"))
    return out


def _values(raw: dict[str, Any]) -> list[Problem]:
    found = raw.get("completion")
    values = found.get("values") if isinstance(found, dict) else None
    if not isinstance(values, list):
        return [(None, "the result has no 'completion.values' list")]
    if bad := [v for v in values if not isinstance(v, str)]:
        return [(None, f"'completion.values' holds {kind_of(bad[0])}, not only strings")]
    return [("CMP-MAX-001", f"it returns {len(values)} values")] if len(values) > 100 else []


def _plain(mime: str) -> str:
    return mime.split(";")[0].strip().lower()


def _undecodable(data: Any) -> bool:
    """Not base64 even for a client that adds missing padding and knows the URL-safe alphabet."""
    if not isinstance(data, str):
        return True
    text = "".join(data.split()).replace("-", "+").replace("_", "/").rstrip("=")
    try:
        base64.b64decode(text + "=" * (-len(text) % 4), validate=True)
    except ValueError:
        return True
    return False


def scheme_problem(uri: str) -> str | None:
    """A uri or uriTemplate whose scheme is not one RFC 3986 allows."""
    scheme = uri.partition("://")[0]
    if scheme == uri or "{" in scheme or re.fullmatch(r"[A-Za-z][A-Za-z0-9+.-]*", scheme):
        return None
    return f"{uri[:80]!r}: {scheme!r} is not a valid scheme (letters, digits, '+', '-' and '.', starting with a letter)"
