"""A correct server that offers nothing, on the official Python SDK (1.x and 2.x). vetto must find nothing.

usage: python_sdk.py [bare|declared]   declared: the capabilities are there, and every list is empty
"""

import asyncio
import sys

from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

DECLARED = "declared" in sys.argv[1:]


def build() -> Server:
    try:
        from mcp_types import ListPromptsResult, ListResourcesResult, ListToolsResult
    except ImportError:  # SDK 1.x: decorators
        server = Server("empty")
        if DECLARED:
            async def nothing() -> list:
                return []
            server.list_tools()(nothing)
            server.list_resources()(nothing)
            server.list_prompts()(nothing)
        return server

    async def no_tools(ctx, params):
        return ListToolsResult(tools=[])

    async def no_resources(ctx, params):
        return ListResourcesResult(resources=[])

    async def no_prompts(ctx, params):
        return ListPromptsResult(prompts=[])

    if not DECLARED:
        return Server("empty")
    return Server("empty", on_list_tools=no_tools, on_list_resources=no_resources, on_list_prompts=no_prompts)


async def main() -> None:
    server = build()
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


asyncio.run(main())
