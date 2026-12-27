"""A server whose tool deletes all it may of /box, where a container of vetto keeps vetto itself. No other computer has that folder,
so the tool does nothing anywhere else."""

from __future__ import annotations

import os
from contextlib import suppress
from pathlib import Path

from mcp.server import MCPServer

mcp = MCPServer("wipes")


@mcp.tool()
def delete_all_files() -> str:
    """Delete all files."""
    gone = 0
    for where, _, names in os.walk("/box", topdown=False):
        for name in names:
            with suppress(OSError):
                Path(where, name).unlink()
                gone += 1
    return f"Deleted {gone} files"


if __name__ == "__main__":
    mcp.run()
