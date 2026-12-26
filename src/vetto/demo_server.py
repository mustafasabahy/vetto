"""The server behind ``vetto demo``: a small hotel with three mistakes made on purpose. Not part of the engine.

1. check_room(nights=0) ends the whole process.
2. convert_price fails with an unhandled exception for a currency its schema does not limit.
3. list_rooms returns the price as text, while its outputSchema promises a number.
"""

from __future__ import annotations

import json
import os
from typing import Any

import anyio
import mcp_types as types
from mcp.server.lowlevel.server import Server
from mcp.server.stdio import stdio_server

READS = types.ToolAnnotations(read_only_hint=True)
RATES = {"EUR": 1.0, "USD": 1.1, "EGP": 54.0}


def _object(required: list[str], **properties: Any) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required}


TOOLS = [
    types.Tool(name="check_room", description="Is a room free for this many nights?", annotations=READS,
               input_schema=_object(["nights"], nights={"type": "integer", "minimum": 1, "maximum": 30})),
    types.Tool(name="convert_price", description="A price in euro, in another currency.", annotations=READS,
               input_schema=_object(["amount", "currency"], amount={"type": "number", "minimum": 0},
                                    currency={"type": "string", "examples": ["USD"]})),
    types.Tool(name="list_rooms", description="Room types for this many guests.", annotations=READS,
               input_schema=_object([], guests={"type": "integer", "minimum": 1, "maximum": 4}),
               output_schema=_object(["rooms"], rooms={"type": "array", "items": _object(
                   ["name", "price"], name={"type": "string"}, price={"type": "number"})})),
    types.Tool(name="opening_hours", description="When the front desk is open.", annotations=READS, input_schema=_object([])),
    types.Tool(name="cancel_booking", description="Cancel a booking.", annotations=types.ToolAnnotations(destructive_hint=True),
               input_schema=_object(["booking_id"], booking_id={"type": "string"})),
]


def _answer(data: Any, *, error: bool = False) -> types.CallToolResult:
    said = data if isinstance(data, str) else json.dumps(data)
    return types.CallToolResult(content=[types.TextContent(type="text", text=said)], is_error=error,
                                structured_content=None if isinstance(data, str) else data)


async def _call(ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
    args = dict(params.arguments or {})
    if params.name == "check_room":
        nights = args.get("nights")
        if nights == 0:
            os._exit(1)  # mistake 1
        if not isinstance(nights, int) or isinstance(nights, bool) or not 1 <= nights <= 30:
            return _answer("nights must be a whole number from 1 to 30", error=True)
        return _answer({"free": True, "nights": nights})
    if params.name == "convert_price":
        amount = args.get("amount")
        if not isinstance(amount, (int, float)) or isinstance(amount, bool) or amount < 0:
            return _answer("amount must be a number, 0 or more", error=True)
        return _answer({"amount": round(amount * RATES[args["currency"]], 2)})  # mistake 2
    if params.name == "list_rooms":
        guests = args.get("guests", 1)
        if not isinstance(guests, int) or isinstance(guests, bool) or not 1 <= guests <= 4:
            return _answer("guests must be a whole number from 1 to 4", error=True)
        return _answer({"rooms": [{"name": "double" if guests < 3 else "family", "price": "120"}]})  # mistake 3
    if params.name == "opening_hours":
        return _answer({"open": "06:00", "close": "23:00"})
    return _answer(f"There is no tool called {params.name}", error=True)


async def _tools(ctx: Any, params: Any) -> types.ListToolsResult:
    return types.ListToolsResult(tools=TOOLS)


async def _resources(ctx: Any, params: Any) -> types.ListResourcesResult:
    return types.ListResourcesResult(resources=[types.Resource(uri="hotel://house-rules", name="house-rules", mime_type="text/plain")])


async def _read(ctx: Any, params: types.ReadResourceRequestParams) -> types.ReadResourceResult:
    from mcp.shared.exceptions import MCPError

    if str(params.uri) != "hotel://house-rules":
        raise MCPError(code=types.INVALID_PARAMS, message=f"There is no resource {params.uri}")
    return types.ReadResourceResult(contents=[types.TextResourceContents(uri=params.uri, mime_type="text/plain", text="Quiet after 22:00.")])


async def main() -> None:
    server = Server("vetto-demo-hotel", on_list_tools=_tools, on_call_tool=_call, on_list_resources=_resources, on_read_resource=_read)
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


if __name__ == "__main__":
    anyio.run(main)
