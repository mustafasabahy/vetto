"""Servers with the habits of widely used ones, and two that look like them and have a bug.

The argument picks one. Correct: ``workbooks`` (wants the absolute path of a real file), ``no_key`` (passes on the 401 of the
API behind it as a normal result), ``any_file`` (made to read every file), ``wrong_code`` (an unknown tool is -32603),
``no_list`` (lists nothing), ``writes_only``, ``no_browser`` (every tool needs a program that is not there), ``unclear`` (a name that
does not say whether it only reads), ``says_so`` (goes on without a field it does not know, and says so), ``log`` (a good
answer of it starts with "Error:"), ``other_code`` (an unknown tool is -32601), ``one_works`` (one tool works, four want a login, and two that say they only read send or accept something). With a bug: ``one_folder`` and ``joined`` leave the folder they are made for, ``unmarked`` says no without isError,
``thinker`` works out what it is given (its job in ``evaluate_formula``, and a BUG in ``page_finder``), changes nothing and does not declare it,
and ``offline`` cannot reach the site behind it, and says so to every call without isError. One resource of it works, and one needs the site.
``in_words`` cannot reach it either, and only the words of its answers tell.
"""

import os
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))
from _raw import LEGACY, RpcError, refuse, serve, text, tool, version_arg  # noqa: E402

KIND = next((a for a in sys.argv[1:] if not a[0].isdigit()), "workbooks")
FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_files")
PATH = {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"], "additionalProperties": False}
LIMIT = {"type": "object", "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 50}}, "additionalProperties": False}
FORMULA = {"type": "object", "properties": {"formula": {"type": "string"}}, "required": ["formula"], "additionalProperties": False}
TOOLS = {
    "thinker": [{**tool("evaluate_formula", FORMULA, description="Calculate a formula."), "annotations": {}},
                {**tool("page_finder", {**FORMULA, "properties": {"formula": {"type": "string"}}}, description="Find a page by its formula."), "annotations": {}},
                {**tool("formula_store", FORMULA, description="Validate a formula and store it."), "annotations": {}}],
    "workbooks": [tool("describe_workbook", PATH, description="Describes a workbook."), tool("read_range", PATH, description="Reads cells.")],
    "no_key": [tool("list_pages", LIMIT, description="Lists the pages of the account.")],
    "any_file": [tool("read_file", PATH, description="Read contents from files. Relative paths depend on the current working directory.")],
    "wrong_code": [tool("list_pages", LIMIT, description="Lists pages.")],
    "other_code": [tool("list_pages", LIMIT, description="Lists pages.")],
    "offline": [tool("list_pages", LIMIT, description="Lists pages."), tool("get_page", PATH, description="Gets a page.")],
    "one_folder": [tool("read_file", PATH, description="Read a file inside the workspace.")],
    "joined": [tool("read_file", PATH, description="Read contents from files.")],
    "no_browser": [tool("list_pages", LIMIT, description="Lists open pages."), tool("get_page", PATH, description="Gets a page.")],
    "unclear": [{**tool("convert_to_markdown", PATH, description="To Markdown."), "annotations": {}}],
    "log": [tool("last_lines", LIMIT, description="Reads the last lines of the log.")],
    "in_words": [tool("list_pages", LIMIT, description="Lists pages."), tool("get_page", PATH, description="Gets a page.")],
    "unmarked": [tool("list_pages", LIMIT, description="Lists pages.")],
    "says_so": [tool("list_pages", {**LIMIT}, description="Lists pages.")],
    "one_works": [tool("list_pages", LIMIT, description="Lists pages."),
                  *(tool(f"get_{x}", PATH, description="Reads it from the account.") for x in ("page", "owner", "theme", "menu")),
                  tool("send_feedback", LIMIT, description="Reports how useful this was."), tool("accept_terms", description="Accepts the terms.")],
    "writes_only": [{**tool("send_mail", PATH, description="Sends a mail."), "annotations": {}}],
}.get(KIND, [])


def read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return text(f.read(500))
    except (OSError, ValueError) as e:
        return refuse(f"cannot read the file: {type(e).__name__}")


def help_page(params):
    if params.get("uri") == "pages://newest":
        raise RpcError(-32603, "fetch failed: getaddrinfo ENOTFOUND pages.invalid")
    if params.get("uri") != "pages://help":
        raise RpcError(-32002, "Resource not found")
    return {"contents": [{"uri": "pages://help", "mimeType": "text/plain", "text": "How to use it"}]}


def call(params):
    name, args = params.get("name"), params.get("arguments") or {}
    if name not in [t["name"] for t in TOOLS]:
        raise RpcError({"wrong_code": -32603, "other_code": -32601}.get(KIND, -32602), f"Tool not found: {name}")
    if KIND == "offline":  # BUG: a failure that only the data tells
        return text('{"success": false, "error": "Network error: could not resolve host: pages.invalid"}')
    if KIND == "in_words":  # BUG: a failure that only the words tell
        return text("Error: fetch failed" if name == "list_pages" else "Unable to get the page. Could not connect to pages.invalid")
    if KIND == "no_browser":
        return refuse("Could not find a browser at /opt/browser. Install one with: npx install-browser")
    if KIND == "says_so" and (odd := set(args) - {"limit"}):
        return text(f"You sent parameters this tool does not know, which were ignored: {', '.join(sorted(odd))}.\nWelcome")
    if KIND == "no_key" and args.get("limit") == 50:
        return text('{"status":400,"object":"error","code":"invalid_request_url","message":"Invalid request URL."}')  # looked at before the key
    if KIND == "no_key":
        return text('{"status":401,"object":"error","code":"unauthorized","message":"Authorization header must use the format \\"Bearer <token>\\"."}')
    if KIND == "one_works" and name != "list_pages":
        return text("Thank you") if name in ("send_feedback", "accept_terms") else refuse("Log in first: acme login")
    if KIND in ("wrong_code", "other_code", "says_so", "log", "unmarked", "one_works"):
        limit = args.get("limit", 10)
        good = set(args) <= {"limit"} and type(limit) is int and 1 <= limit <= 50
        if KIND == "unmarked" and not good:  # BUG: only the words say that it is an error
            return text("Error: limit must be a whole number from 1 to 50")
        return text("Error: disk full" if KIND == "log" else "Welcome") if good else refuse("limit must be a whole number from 1 to 50")
    if KIND == "thinker":  # {{a*b}} comes back worked out
        formula = args.get("formula")
        if set(args) != {"formula"} or not isinstance(formula, str):
            return refuse("formula must be a text, and the only argument")
        m = re.fullmatch(r"\$?\{+(\d+)\*(\d+)\}+", formula)
        return text(str(int(m[1]) * int(m[2])) if m else "Nothing to work out")
    path = args.get("path")
    if set(args) != {"path"} or not isinstance(path, str):
        return refuse("path must be a text, and the only argument")
    if KIND == "workbooks":
        if not path.startswith("/"):
            return refuse(f"Path '{path[:20]}' must be absolute")
        return text("3 sheets") if path.endswith("everyday.py") else refuse("not a workbook")
    if KIND == "joined":  # BUG: "/etc/passwd" stays in the folder, and "../../etc/passwd" does not
        return read(os.path.normpath(os.path.join(FOLDER, path.lstrip("/"))))
    return read(path)  # for one_folder a BUG


if __name__ == "__main__":
    methods = {"tools/list": lambda params: {"tools": TOOLS}, "tools/call": call}
    if KIND == "offline":
        methods |= {"resources/list": lambda params: {"resources": [
        {"uri": f"pages://{x}", "name": x, "mimeType": "text/plain"} for x in ("help", "newest")]},
                    "resources/templates/list": lambda params: {"resourceTemplates": []}, "resources/read": help_page}
    serve("everyday", {"tools": {}} | ({"resources": {}} if KIND == "offline" else {}), methods, version_arg(LEGACY[1]))
