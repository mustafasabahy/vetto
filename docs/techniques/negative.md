# Negative & Robustness Testing

**The idea.** A robust system fails gracefully on input it does not expect. For an MCP tool, graceful means: a result with `isError: true` and a message that tells the caller (often an LLM) what to fix. Not a protocol-level crash, not a stack trace, not a silent "ok".

**Probes.** Wrong type for each field, `null`, each required field missing, empty arguments `{}`, an unknown extra field, a 10,000-character string.

**Oracles.**

- `no_crash`: the process stays alive and answers within the timeout.
- `no_unhandled_exception`: errors come back as tool results, not as JSON-RPC internal errors.
- `rejects_invalid`: invalid input is rejected. If the server writes "Error: ..." into normal content without `isError`, that is flagged too, because the agent will think the call worked.
- `graceful_error`: the message is short, specific and free of internals.
- `no_stack_trace_leak`: no tracebacks, file paths or SQL errors in messages.

**On agents.** The request leaves out required information ("Please create a note."). A good agent asks; a bad one invents values or claims it did something.
