"""Tiny server for tests: returns one environment variable. Used to check that --env reaches the server."""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from _base import serve, text, tool  # noqa: E402

TOOLS = [tool("show_env", "Return the value of one environment variable.",
              {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}, read_only=True)]

if __name__ == "__main__":
    serve("env-echo", TOOLS, {"show_env": lambda a: text(os.environ.get(a.get("name", ""), "<unset>"))})
