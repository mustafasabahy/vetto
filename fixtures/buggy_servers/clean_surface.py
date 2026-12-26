"""The clean control for buggy_lists, buggy_definitions, buggy_blocks and buggy_sessions. See BUGS.md.

Everything here is correct and close to the edge: lists of several pages, an empty page in the middle, a
JavaScript regex in a schema, a name of 128 characters, every kind of content block, structured results
whose text says the same in other words. Must produce zero findings for every protocol version.

usage: clean_surface.py [protocol version]
"""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from _raw import calls, no_args, paged, refuse, serve, text, tool, version_arg  # noqa: E402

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


def resources(params):
    """Three pages, the middle one empty: a filter ran after the page was cut."""
    cursor = params.get("cursor")
    if cursor is None:
        return {"resources": [{"uri": "note://1", "name": "one", "mimeType": "text/plain"}], "nextCursor": "b"}
    if cursor == "b":
        return {"resources": [], "nextCursor": "c"}
    return {"resources": [{"uri": "note://2", "name": "two"}]}


if __name__ == "__main__":
    # before 2026-07-28 an empty nextCursor was read as "no more pages"
    end = {} if version_arg() == "2026-07-28" else {"nextCursor": ""}
    serve("clean-surface", {"tools": {}, "resources": {}, "prompts": {"listChanged": True}, "completions": {}}, {
        "tools/list": paged("tools", TOOLS), "tools/call": calls(HANDLERS), "resources/list": resources,
        "resources/templates/list": paged("resourceTemplates", [{"uriTemplate": "note://{id}", "name": "note"}]),
        "prompts/list": lambda p: {"prompts": [{"name": "greet", "arguments": [{"name": "who", "required": True}]}], **end}})
