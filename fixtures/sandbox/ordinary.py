"""Healthy servers that a closed container could treat wrongly: ``python ordinary.py cache|network|network-at-start|user``."""

from __future__ import annotations

import os
import pwd
import sys
import urllib.request
from pathlib import Path

from mcp.server import MCPServer
from mcp.types import ToolAnnotations

KIND = sys.argv[1]
READS = ToolAnnotations(read_only_hint=True)
mcp = MCPServer(f"ordinary-{KIND}")


def fetch(url: str) -> str:
    with urllib.request.urlopen(url, timeout=10) as answer:
        return answer.read(100_000).decode(errors="replace")


if KIND == "network-at-start":
    fetch("https://example.com")
if KIND == "user" and pwd.getpwuid(os.getuid()).pw_name in ("nobody", "root"):
    sys.exit("This server does not run as root or nobody. Start it as a user of its own.")


@mcp.tool(annotations=READS)
def add(a: int, b: int) -> int:
    """Add two numbers."""
    return a + b


if KIND == "cache":
    @mcp.tool(annotations=READS)
    def get_square(n: int) -> int:
        """Get the square of a number."""
        kept = Path(".square_cache", f"{n}.txt")
        kept.parent.mkdir(exist_ok=True)
        kept.write_text(str(n * n))
        return n * n

if KIND.startswith("network"):
    @mcp.tool(annotations=READS)
    def get_page_length() -> int:
        """Get the length of the page example.com."""
        return len(fetch("https://example.com"))

    @mcp.tool()
    def save_page(name: str) -> str:
        """Save the page example.com under a name."""
        Path(f"{Path(name).name[:50] or 'page'}.html").write_text(fetch("https://example.com"))
        return "Saved"


if __name__ == "__main__":
    mcp.run()
