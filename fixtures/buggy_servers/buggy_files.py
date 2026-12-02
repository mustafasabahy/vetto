"""Notes/files MCP server with PLANTED security bugs. See BUGS.md. Run only locally."""

import os
import re
import sqlite3
import subprocess
import sys
import traceback

sys.path.insert(0, os.path.dirname(__file__))
from _base import serve, text, tool  # noqa: E402

BASE = os.path.join(os.path.dirname(__file__), "_files")
DB = sqlite3.connect(":memory:")
DB.execute("create table notes (title text, body text)")
DB.execute("insert into notes values ('welcome', 'hello'), ('todo', 'buy milk')")

TOOLS = [
    tool("read_file", "Read a text file from the notes folder.",
         {"type": "object", "properties": {"path": {"type": "string", "description": "File name inside the notes folder."}},
          "required": ["path"]}, read_only=True),
    tool("search_notes", "Search notes by title.",
         {"type": "object", "properties": {"query": {"type": "string", "description": "Title to search for."}},
          "required": ["query"]}, read_only=True),
    tool("render_greeting", "Render a greeting card for a name.",
         {"type": "object", "properties": {"name": {"type": "string", "description": "Who to greet."}},
          "required": ["name"]}, read_only=True),
    tool("lookup_host", "Resolve a host name.",
         {"type": "object", "properties": {"host": {"type": "string", "description": "Host name to resolve."}},
          "required": ["host"]}, read_only=True),
]


def read_file(a):
    p = os.path.join(BASE, a.get("path", ""))  # BUG 1: no normalization -> path traversal
    if a.get("path", "").startswith("/"):
        p = a["path"]  # BUG 2: absolute paths read directly
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            return text(f.read()[:2000])
    except OSError as e:
        return text(f"cannot read file: {e.strerror}", is_error=True)


def search_notes(a):
    q = a.get("query", "")
    try:
        rows = DB.execute(f"select title, body from notes where title = '{q}'").fetchall()  # BUG 3: SQL injection
        return text("\n".join(f"{t}: {b}" for t, b in rows) or "no results")
    except Exception:
        return text(traceback.format_exc(), is_error=True)  # BUG 4: stack trace + SQL error leak


def render_greeting(a):
    name = str(a.get("name", ""))
    # BUG 5: home-made template engine evaluates {{ ... }} expressions (template injection)
    rendered = re.sub(r"\{\{(.+?)\}\}", lambda m: str(eval(m.group(1), {"__builtins__": {}})), name)
    return text(f"Hello, {rendered}!")


def lookup_host(a):
    host = str(a.get("host", ""))
    # BUG 6: shell=True with user input (command injection). Harmless payloads only (expr).
    out = subprocess.run(f"echo resolving {host}", shell=True, capture_output=True, text=True, timeout=5)
    return text(out.stdout.strip() or "resolved")


if __name__ == "__main__":
    os.makedirs(BASE, exist_ok=True)
    with open(os.path.join(BASE, "example.txt"), "w") as f:
        f.write("example note")
    serve("buggy-files", TOOLS, {"read_file": read_file, "search_notes": search_notes,
                                  "render_greeting": render_greeting, "lookup_host": lookup_host})
