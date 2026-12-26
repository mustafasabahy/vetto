"""The clean control for buggy_lists, buggy_definitions, buggy_blocks, buggy_sessions and buggy_offers. See BUGS.md.

Everything here is correct and close to the edge: lists of several pages, an empty page in the middle, a
JavaScript regex in a schema, a name of 128 characters, every kind of content block, structured results
whose text says the same in other words, a collection that returns several resources, a prompt that repeats
its arguments, a completion that covers only some arguments. Must produce zero findings for every protocol version.

usage: clean_surface.py [protocol version] [slow_list]
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
from _raw import RpcError, calls, no_args, paged, refuse, serve, text, tool, version_arg  # noqa: E402

PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
LONGEST = "get_" + "x" * 124
WORD = {"type": "object", "additionalProperties": False, "required": ["word"],
        "properties": {"word": {"type": "string", "enum": ["one", "two"]},
                       "script": {"type": "string", "pattern": "^\\p{L}+$"}}}  # \p{L} is not a Python regex
TOTAL = {"type": "object", "properties": {"total": {"type": "number"}, "done": {"type": "boolean"}}, "required": ["total"]}
DRAFT7 = {"$schema": "http://json-schema.org/draft-07/schema#", "type": "object",
          "properties": {"pair": {"type": "array", "items": [{"type": "string"}, {"type": "string"}]}}}


def blocks(*items):
    return no_args(lambda: {"content": list(items)})


def lookup(a):
    if set(a) - {"word", "script"} or a.get("word") not in ("one", "two"):
        return refuse("word must be 'one' or 'two', and nothing else is accepted")
    if "script" in a and not (isinstance(a["script"], str) and a["script"].isalpha()):
        return refuse("script must be letters")
    return text(f"{a['word']} means a number")


HANDLERS = {
    "get_word.meaning-v2": lookup,
    LONGEST: no_args(lambda: text("ok")),
    "get_image": blocks({"type": "image", "data": PNG, "mimeType": "image/png"}),
    "get_sound": blocks({"type": "audio", "data": "UklGRg==", "mimeType": "audio/wav; codecs=1"}),
    "get_link": blocks({"type": "resource_link", "name": "a", "uri": "note://1"}),
    "get_embedded": blocks({"type": "resource", "resource": {"uri": "note://1", "text": "hi"}},
                           {"type": "resource", "resource": {"uri": "note://2", "blob": "aGk=\n"}}),
    "get_total": no_args(lambda: text("The total is 1,234.", structuredContent={"total": 1234, "done": True})),
    "get_nothing": blocks(),
}
SCHEMAS = {"get_word.meaning-v2": {"schema": WORD}, "get_total": {"outputSchema": TOTAL}}
TOOLS = [tool(n, **SCHEMAS.get(n, {})) for n in HANDLERS]
TOOLS[3]["inputSchema"] = {**TOOLS[3]["inputSchema"], "$schema": "https://json-schema.org/draft/2020-12/schema"}
TOOLS[4]["inputSchema"] = {**TOOLS[4]["inputSchema"], "$schema": DRAFT7["$schema"], "definitions": {"old": DRAFT7}}


MODERN = version_arg() == "2026-07-28"
RESOURCES = {
    "note://1": {"mimeType": "text/plain", "text": "one"},
    "note://2": {"mimeType": "text/plain; charset=utf-8", "text": "two"},
    "note+v2://two%20words": {"mimeType": "application/octet-stream", "blob": "aGk=\n"},
    "urn:isbn:0451450523": {"mimeType": "image/svg+xml", "text": "<svg/>"},  # an image that is text
    "note://empty": {"text": ""},
}
NAMES = ["one", "two", "three"]


def resources(params):
    """Three pages, the middle one empty: a filter ran after the page was cut."""
    listed = [{"uri": u, "name": u, "mimeType": r.get("mimeType", "text/plain")} for u, r in RESOURCES.items()]
    pages = {None: (listed[:2], "b"), "b": ([], "c"), "c": ([*listed[2:], {"uri": "note://all", "name": "all"}], None)}
    if params.get("cursor") not in pages:
        raise RpcError(-32602, "Invalid cursor")
    items, more = pages[params.get("cursor")]
    return {"resources": items, **({"nextCursor": more} if more else {})}


def read(params):
    uri = params.get("uri")
    if uri == "note://all":  # one read may return several resources, each under its own uri
        return {"contents": [{"uri": u, **r} for u, r in RESOURCES.items()]}
    if uri not in RESOURCES:
        raise RpcError(-32602 if MODERN else -32002, f"Resource not found: {uri}")
    return {"contents": [{"uri": uri, **RESOURCES[uri]}]}


PROMPTS = [{"name": "greet", "arguments": [{"name": "who", "required": True}, {"name": "tone"}]}, {"name": "logo"}]


def get(params):
    args = params.get("arguments") or {}
    if params.get("name") == "logo":
        return {"messages": [{"role": "user", "content": {"type": "image", "data": PNG, "mimeType": "image/png"}},
                             {"role": "assistant", "content": {"type": "resource", "resource": {"uri": "note://1", "text": "one"}}}]}
    if params.get("name") != "greet" or not isinstance(args.get("who"), str) or not all(isinstance(v, str) for v in args.values()):
        raise RpcError(-32602, "Unknown prompt, or 'who' is missing or not text")
    # the arguments come back as text: an echo is not an effect
    return {"messages": [{"role": "user", "content": {"type": "text", "text": f"Say hello: {args}"}}]}


def complete(params):
    ref, argument = params["ref"], params["argument"]
    if ref.get("name") not in ("greet", "logo") and ref.get("uri") != "note://{id}":
        raise RpcError(-32602, "Unknown reference")
    if argument["name"] == "tone":
        raise RpcError(-32602, "No completion for this argument")
    return {"completion": {"values": [n for n in NAMES if n.startswith(argument["value"])], "hasMore": False}}


if __name__ == "__main__":
    # before 2026-07-28 an empty nextCursor was read as "no more pages"
    end = {} if MODERN else {"nextCursor": ""}
    wait = 1.5 if "slow_list" in sys.argv else 0
    serve("clean-surface", {"tools": {}, "resources": {}, "prompts": {"listChanged": True}, "completions": {}}, {
        "tools/list": paged("tools", TOOLS), "tools/call": calls(HANDLERS), "resources/list": resources, "resources/read": read,
        "resources/templates/list": paged("resourceTemplates", [{"uriTemplate": "note://{id}", "name": "note"}]),
        "prompts/list": lambda p: time.sleep(wait) or {"prompts": PROMPTS, **end}, "prompts/get": get, "completion/complete": complete})
