"""Weather MCP server with PLANTED protocol/consistency bugs. See BUGS.md."""

import os
import random
import sys

sys.path.insert(0, os.path.dirname(__file__))
from _base import serve, text, tool  # noqa: E402

OUT = {"type": "object", "properties": {"city": {"type": "string"}, "days": {"type": "integer"},
                                        "temps": {"type": "array", "items": {"type": "number"}},
                                        "units": {"type": "string"}},
       "required": ["city", "days", "temps", "units"]}
TOOLS = [
    tool("get_forecast", "Daily temperature forecast for a city.",
         {"type": "object", "properties": {
             "city": {"type": "string", "minLength": 2, "maxLength": 50, "description": "City name."},
             "days": {"type": "integer", "minimum": 1, "maximum": 7, "default": 3, "description": "Days ahead (1-7)."},
             "units": {"type": "string", "enum": ["metric", "imperial"], "default": "metric",
                       "description": "Temperature units."}},
          "required": ["city"]}, read_only=True, idempotent=True, output_schema=OUT),
    tool("get_station", "Current reading from a weather station.",
         {"type": "object", "properties": {"station_id": {"type": "string", "description": "Station id, e.g. BER."}},
          "required": ["station_id"]}, read_only=True, idempotent=True),
]


def forecast(a):
    city = a.get("city")
    if not isinstance(city, str):
        raise TypeError("city must be str")  # BUG 1: unhandled exception instead of an isError result
    if city.strip().lower() in ("", "nowhere") or len(city) < 2:
        return text("Error: city not found")  # BUG 2: error returned as normal content (isError missing)
    days = a.get("days", 3)
    units = a.get("units", "imperial")  # BUG 3: default documented as metric, code uses imperial
    if not isinstance(days, int) or days < 1:
        return text("days must be between 1 and 7", is_error=True)
    base = 20.0 if units == "metric" else 68.0
    temps = [round(base + random.random(), 1) for _ in range(days)]  # BUG 4: noisy output despite idempotentHint
    import json
    data = {"city": city, "days": days, "temps": temps, "units": units}
    if units == "imperial":
        data["temps"] = [str(t) for t in temps]  # BUG 5: violates outputSchema (strings, not numbers)
    from _base import types
    return types.CallToolResult(content=[types.TextContent(type="text", text=json.dumps(data))],
                                structured_content=data)


def station(a):
    if a.get("station_id") != "BER":
        return text("Error: station not found")  # BUG 7: schema-valid input, error returned without isError
    return text('{"station_id": "BER", "temp": 21.5}')


if __name__ == "__main__":
    print("weather server starting", flush=True)  # BUG 6: log line on stdout, which belongs to the protocol
    serve("buggy-weather", TOOLS, {"get_forecast": forecast, "get_station": station})
