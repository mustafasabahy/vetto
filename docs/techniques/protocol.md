# Protocol

Two checks that need no schema:

- **Unknown tool.** vetto calls a tool name that does not exist. The server must answer with an error, not crash or hang.
- **Clean stdout.** On the stdio transport, stdout belongs to JSON-RPC. A server that prints logs or banners there can break stricter clients. vetto records every non-protocol line it sees during the run and reports them once.

Whether structured output matches the tool's declared `outputSchema` is checked on every call, by every technique.
