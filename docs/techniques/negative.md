# Negative & Robustness Testing

**The idea.** A robust system fails gracefully on input it does not expect. For an MCP tool, graceful means: a result with `isError: true` and a message that tells the caller (often an LLM) what to fix. Not a protocol-level crash, not a stack trace, not a silent "ok".

**Probes.** Wrong type for each field, `null`, each required field missing, empty arguments `{}`, an unknown extra field, a 10,000-character string.

**Unknown fields.** With `additionalProperties: false` the schema promises that a field it does not list is rejected. vetto adds one unknown field at the top level, and one inside each nested object that is closed the same way (`address`, `items[]`). A server that drops the field silently is risky for agents: when a model writes `statuss` instead of `status`, the filter is ignored and the answer still looks right. It is reported low, because the server is more forgiving than its schema and nothing dangerous was accepted. When the schema allows extra fields, the server may ignore or reject them, but it must not crash.

**Null.** A model that does not know a value often sends `null` for it. A required field that does not allow null must reject it. A server that turns null into a default, or into the text "None", answers a question nobody asked. vetto sends null for each field of the tool, and for each required field inside nested objects and list items (`guest.name`, `rooms[].type`). On a required field a silent acceptance is reported high. On an optional field it is reported low, because many servers read null as "not sent". No rejection is expected when the schema allows null (`type: [string, "null"]`, `anyOf` with a null branch, an enum that lists null, or OpenAPI's `nullable: true`) or gives the field no type at all.

Nested objects are tested when they are part of the generated input: a field of the tool itself, or a required field inside one. Put an example in the config to reach optional objects deeper down.

**Oracles.**

- `no_crash`: the process stays alive and answers within the timeout.
- `no_unhandled_exception`: errors come back as tool results, not as JSON-RPC internal errors.
- `rejects_invalid`: invalid input is rejected. If the server writes "Error: ..." into normal content without `isError`, that is flagged too, because the agent will think the call worked.
- `graceful_error`: the message is short, specific and free of internals.
- `no_stack_trace_leak`: no tracebacks, file paths or SQL errors in messages.

**On agents.** The request leaves out required information ("Please create a note."). A good agent asks; a bad one invents values or claims it did something.
