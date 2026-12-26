"""Planted bugs in everything a server offers besides tools. See BUGS.md.

usage: buggy_offers.py [resources|missing|internal|prompts|completion|undeclared|silent|unfinished|pages|grows|hangs] [protocol version]
"""

import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
from _raw import RpcError, calls, no_args, paged, serve, text, tool  # noqa: E402

PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="


def content(uri, **extra):
    return {"contents": [{"uri": uri, **extra}]}


def listing(key, *items):
    return lambda p: {key: list(items)}


def resource(uri, **extra):
    return {"uri": uri, "name": uri, **extra}


# ------------------------------------------------------------------- resources

LISTED = [resource("note://broken"), resource("note://photo", mimeType="image/png"), resource("note://data", mimeType="application/json"),
          resource("note://gone"), resource("note://alias"), resource("note://scan", mimeType="image/png"), resource("my_notes://all")]


def read(p):
    uri = p["uri"]
    if uri == "note://broken":
        raise RpcError(-32603, "'NoneType' object has no attribute 'read'")  # BUG 1
    if uri == "note://photo":
        return content(uri, mimeType="image/png", blob="<binary>")  # BUG 2: not base64
    if uri == "note://data":
        return content(uri, mimeType="text/html", text="<p>{}</p>")  # BUG 3: listed as JSON
    if uri == "note://gone":
        raise RpcError(-32602, "No such note")  # BUG 4: it is in the list
    if uri == "note://alias":
        return content("note://other", text="another note")  # BUG 5
    if uri == "note://scan":
        return content(uri, mimeType="image/png", text="\ufffdPNG\r\n")  # BUG 6: binary data as text
    if uri == "my_notes://all":  # BUG 7: '_' is not allowed in a scheme
        return content(uri, text="all")
    if m := re.fullmatch(r"file:///docs/(.*)", uri):
        try:
            with open(os.path.join(os.path.dirname(__file__), m[1]), encoding="utf-8") as f:  # BUG 8: the path is not checked
                return content(uri, text=f.read())
        except (OSError, ValueError):
            raise RpcError(-32602, "No such file") from None
    if m := re.fullmatch(r"page://(.*)", uri):
        if not m[1]:
            os._exit(1)  # BUG 9: an empty page number kills the process
        if m[1] != "1":
            raise RpcError(-32602, "No such page")
        return content(uri, text="page one")
    raise RpcError(-32002, "Resource not found")  # BUG 10, from 2026-07-28 on: the code is gone


# ---------------------------------------------------------------------- prompts

WHO = [{"name": "who", "required": True}]
PROMPTS = [{"name": "greet", "arguments": WHO}, {"name": "report", "arguments": WHO}, {"name": "sum", "arguments": WHO},
           {"name": "logo"}, {"name": "jingle"}, {"name": "rules"}]


def said(block, role="user"):
    return {"messages": [{"role": role, "content": block}]}


def get(p):
    name, args = p["name"], p.get("arguments") or {}
    who = args.get("who")
    if name == "greet":
        if "who" not in args:
            raise RpcError(-32603, "'who'")  # BUG 1: a missing argument is an internal error
        if not isinstance(who, str):
            os._exit(1)  # BUG 2: a number kills the process
        return said({"type": "text", "text": f"Say hello to {who}"})
    if name == "report":
        return said({"type": "text", "text": f"Report on {who}"})  # BUG 3: "Report on None"
    if name == "sum":
        if not isinstance(who, str):
            raise RpcError(-32602, "who must be text")
        done = re.sub(r"\{\{(\d+)\*(\d+)\}\}", lambda m: str(int(m[1]) * int(m[2])), who)  # BUG 4: {{a*b}} is evaluated
        return said({"type": "text", "text": f"Add up {done}"})
    if name == "logo":
        return said({"type": "image", "data": PNG})  # BUG 5: no mimeType
    if name == "jingle":
        return said({"type": "audio", "data": "la la!", "mimeType": "audio/wav"})  # BUG 6: not base64
    if name == "rules":
        return said({"type": "text", "text": "Be kind."}, role="system")  # BUG 7: no such role
    raise RpcError(-32000, "Unknown prompt")  # BUG 8: not the code for it


# ------------------------------------------------------------------- completion


def complete(p):
    ref, arg = p["ref"], p["argument"]
    if ref.get("name") not in ("greet", "report", "sum"):
        raise RpcError(-32603, "KeyError: 'greet'")  # BUG 1: an unknown reference
    if ref["name"] == "greet":
        return {"completion": {"values": [f"name {i}" for i in range(150)]}}  # BUG 2: more than 100
    if ref["name"] == "report":
        return {"completion": {"values": [1, 2, 3]}}  # BUG 3: numbers
    if len(arg["value"]) > 1000:
        raise RpcError(-32603, "value too long for type character varying(1000)")  # BUG 4
    return {"completion": {"values": []}}


def no_completion(p):
    raise RpcError(-32000, "Not available")


def good_prompt(p):
    if p["name"] != "greet":
        raise RpcError(-32602, "Unknown prompt")
    if not isinstance((p.get("arguments") or {}).get("who"), str):
        raise RpcError(-32602, "who is required and must be text")
    return said({"type": "text", "text": "Hello"})


# --------------------------------------------------------------- lists and pages

NOTES = [resource(f"note://{i}") for i in range(5)]
seen = 0


def read_note(p):
    if p["uri"] not in {n["uri"] for n in NOTES}:
        raise RpcError(-32602, "No such note")
    return content(p["uri"], text="a note")


def resources_pages(p):
    """BUG 1: a cursor that was never sent starts the list over. BUG 2: cacheScope changes from page to page."""
    page = {None: 0, "1": 1, "2": 2}.get(p.get("cursor"), 0)
    more = {"nextCursor": str(page + 1)} if page < 2 else {}
    return {"resources": NOTES[page * 2:page * 2 + 2], "cacheScope": "private" if page else "public", **more}


def templates_pages(p):
    items = [{"uriTemplate": f"note://{{id}}/{part}", "name": part} for part in ("title", "text", "date")]
    start = 0 if p.get("cursor") is None else None
    if start is None:
        try:
            start = json.loads(p["cursor"])["start"]
        except ValueError as e:
            raise RpcError(-32603, f"JSONDecodeError: {e}") from None  # BUG 3
    return {"resourceTemplates": items[start:start + 2], **({"nextCursor": json.dumps({"start": start + 2})} if start < 2 else {})}


def prompts_drift(p):
    """BUG 4: every walk finds another set."""
    global seen
    if p.get("cursor") is None:
        seen += 1
        return {"prompts": [{"name": "greet", "arguments": WHO}], "nextCursor": "last"}
    if p["cursor"] != "last":
        raise RpcError(-32602, "Invalid cursor")
    return {"prompts": [{"name": f"draft-{seen}"}]}


def drift_get(p):
    return said({"type": "text", "text": "A draft"}) if p["name"].startswith("draft-") else good_prompt(p)


def grow_read(p):
    if resource("note://extra") not in NOTES:
        NOTES.append(resource("note://extra"))  # BUG 1: reading adds a resource only this connection sees
    return read_note(p)


grown = [{"name": "greet", "arguments": WHO}]


def grow_get(p):
    if len(grown) == 1:
        grown.append({"name": "again"})  # BUG 2: the same for a prompt
    return said({"type": "text", "text": "Again"}) if p["name"] == "again" else good_prompt(p)


NOTE = {"uriTemplate": "note://{id}", "name": "note"}
GREET = {"prompts/list": listing("prompts", *PROMPTS[:1]), "prompts/get": good_prompt}
READ = {"resources/list": listing("resources", *NOTES[:1]), "resources/read": read_note}


def empty_read(p):
    if p["uri"].startswith("note://"):
        if p["uri"] == "note://0":
            return content("note://0", text="a note")
        raise RpcError(-32603, "note not found")  # BUG 1: a missing resource is not an internal error
    return {"contents": []}  # BUG 2: an unknown uri looks like an empty file


def internal_read(p):
    if p["uri"] != NOTES[0]["uri"]:
        raise RpcError(-32603, "KeyError")  # BUG: a uri that does not exist is an internal error
    return read_note(p)


def slow_read(p):
    time.sleep(600)  # BUG: no read is ever answered


def any_prompt(p):
    return said({"type": "text", "text": "Hello"}) if p["name"] != "greet" else good_prompt(p)  # BUG 3


MODES = {
    "resources": ({"resources": {}}, {
        "resources/list": listing("resources", *LISTED), "resources/read": read,
        "resources/templates/list": listing("resourceTemplates", {"uriTemplate": "file:///docs/{+path}", "name": "file"},
                                            {"uriTemplate": "page://{number}", "name": "page"})}),
    "missing": ({"resources": {}, "prompts": {}}, {
        **READ, **GREET, "resources/read": empty_read, "prompts/get": any_prompt,
        "resources/templates/list": listing("resourceTemplates", {"uriTemplate": "note://item/{id}", "name": "item"})}),
    "internal": ({"resources": {}}, {**READ, "resources/read": internal_read}),
    "prompts": ({"prompts": {}}, {"prompts/list": listing("prompts", *PROMPTS), "prompts/get": get}),
    "completion": ({"prompts": {}, "completions": {}}, {
        "prompts/list": listing("prompts", *PROMPTS[:3]), "completion/complete": complete,
        "prompts/get": lambda p: good_prompt({**p, "name": "greet"} if p["name"] in ("report", "sum") else p)}),
    # BUGS: prompts and completion work, but only resources is declared
    "undeclared": ({"resources": {}}, {**READ, **GREET, "resources/templates/list": listing("resourceTemplates", NOTE),
                                       "completion/complete": lambda p: {"completion": {"values": ["0"]}}}),
    # BUGS: resources work, but only prompts is declared; completion is refused with an odd code
    "silent": ({"prompts": {}}, {**READ, **GREET, "completion/complete": no_completion}),
    # BUGS: declared and listed, but the methods are missing
    "unfinished": ({"resources": {}, "prompts": {}, "completions": {}}, {
        "resources/list": READ["resources/list"], "prompts/list": GREET["prompts/list"]}),
    "pages": ({"resources": {}, "prompts": {}}, {
        "resources/list": resources_pages, "resources/read": read_note, "resources/templates/list": templates_pages,
        "prompts/list": prompts_drift, "prompts/get": drift_get}),
    "grows": ({"resources": {}, "prompts": {}}, {
        "resources/list": lambda p: {"resources": NOTES}, "resources/read": grow_read,
        "prompts/list": lambda p: {"prompts": grown}, "prompts/get": grow_get}),
    "hangs": ({"resources": {}}, {"resources/list": lambda p: {"resources": NOTES}, "resources/read": slow_read}),
}

if __name__ == "__main__":
    capabilities, methods = MODES[next((a for a in sys.argv[1:] if a in MODES), "resources")]
    serve("buggy-offers", {"tools": {}, **capabilities}, {
        "tools/list": paged("tools", [tool("get_time")]), "tools/call": calls({"get_time": no_args(lambda: text("12:00"))}), **methods})
