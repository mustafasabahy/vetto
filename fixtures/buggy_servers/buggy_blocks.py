"""Planted bugs in tool results. See BUGS.md."""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from _raw import calls, no_args, paged, serve, text, tool  # noqa: E402

PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="


def blocks(*items):
    return no_args(lambda: {"content": list(items)})


HANDLERS = {
    "get_chart": blocks({"type": "image", "data": PNG}),                                              # BUG 1: no mimeType
    "get_photo": blocks({"type": "image", "data": f"data:image/png;base64,{PNG}", "mimeType": "image/png"}),  # BUG 2
    "get_sound": blocks({"type": "audio", "data": "not base64!", "mimeType": "audio/wav"}),           # BUG 3
    "get_report": blocks({"type": "resource_link", "name": "report.pdf"}),                            # BUG 4: no uri
    # BUG 5: the text says less than the structured result
    "get_forecast": no_args(lambda: text("Here is the forecast.", structuredContent={"city": "Oslo", "celsius": 21})),
    "get_total": no_args(lambda: text("total: 12")),                                                  # BUG 6: only text
}
TOTAL = {"type": "object", "properties": {"total": {"type": "number"}}, "required": ["total"]}
TOOLS = [tool(n, **({"outputSchema": TOTAL} if n == "get_total" else {})) for n in HANDLERS]

if __name__ == "__main__":
    serve("buggy-blocks", {"tools": {}}, {"tools/list": paged("tools", TOOLS), "tools/call": calls(HANDLERS)})
