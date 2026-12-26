"""A correct server over streamable HTTP. With a token it answers 401 to everybody who does not send it.

usage: http_server.py PORT [TOKEN]
"""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import mcp_types as types  # noqa: E402
import uvicorn  # noqa: E402
from _base import text, tool  # noqa: E402
from mcp.server.lowlevel.server import Server  # noqa: E402

TOOL = tool("get_time", "The time.", {"type": "object", "properties": {}}, read_only=True)


async def list_tools(ctx, params):
    return types.ListToolsResult(tools=[TOOL])


async def call_tool(ctx, params):
    return text("noon") if params.name == "get_time" else text("Unknown tool", is_error=True)


def main() -> None:
    port, token = int(sys.argv[1]), (sys.argv[2] if len(sys.argv) > 2 else "")
    app = Server("clock", on_list_tools=list_tools, on_call_tool=call_tool).streamable_http_app()

    async def guarded(scope, receive, send):
        if scope["type"] == "http" and token and dict(scope["headers"]).get(b"authorization") != f"Bearer {token}".encode():
            await send({"type": "http.response.start", "status": 401, "headers": []})
            await send({"type": "http.response.body", "body": b"no"})
            return
        await app(scope, receive, send)

    uvicorn.run(guarded, host="127.0.0.1", port=port, log_level="error")


if __name__ == "__main__":
    main()
