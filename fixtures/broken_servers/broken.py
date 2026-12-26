"""Servers that do not start, one mode for each reason vetto explains. No bug in here is ever a finding.

usage: broken.py MODE
"""

import os
import sys
import time

mode = sys.argv[1]
if mode == "module":
    import weather_sdk_that_is_not_installed  # noqa: F401
if mode == "keyerror":
    os.environ["WEATHER_API_KEY"]
if mode == "unset" and not os.environ.get("WEATHER_API_KEY"):
    sys.exit("Error: WEATHER_API_KEY is not set")
if mode == "key":
    sys.exit("An API key is required to use this server")
if mode == "login":
    sys.exit("Not logged in. Run: weather login")
if mode == "exit":
    sys.exit(7)
if mode == "long":
    print("\n".join(f"line {i}" for i in range(40)), file=sys.stderr)
    raise RuntimeError("could not open the database")
if mode == "text":
    print("Usage: weather [options]")
    sys.exit(0)
if mode == "banner":
    print("Weather server ready", flush=True)
    time.sleep(3600)
if mode == "silent":
    time.sleep(3600)
if mode == "unset":  # it got its key: a working server
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "buggy_servers"))
    from _base import serve, text, tool

    serve("weather", [tool("get_weather", "The weather now.", {"type": "object", "properties": {}}, read_only=True)],
          {"get_weather": lambda a: text("sunny")})
