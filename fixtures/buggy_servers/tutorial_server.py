"""No planted bug: resources, templates and a prompt on the official Python SDK, the way a tutorial writes them.

The SDK turns the plain exceptions into -32603. That must never be a fail. See BUGS.md.
"""

from mcp.server.mcpserver import MCPServer

mcp = MCPServer("notes")
NOTES = {"1": "buy milk", "2": "call mum"}


@mcp.resource("notes://all")
def all_notes() -> str:
    return "\n".join(NOTES.values())


@mcp.resource("notes://item/{note_id}")
def note(note_id: str) -> str:
    if note_id not in NOTES:
        raise ValueError(f"no note called {note_id}")
    return NOTES[note_id]


@mcp.resource("weather://{city}")
def weather(city: str) -> str:
    raise RuntimeError("WEATHER_API_KEY is not set")


@mcp.prompt()
def summarize(text: str) -> str:
    """Summarize a text."""
    return f"Summarize this: {text}"


if __name__ == "__main__":
    mcp.run()
