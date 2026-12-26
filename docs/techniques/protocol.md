# Protocol

Checks that come from the MCP specification rather than from one tool's schema. A finding that rests on the specification quotes it, with a rule id from [spec-rules.md](../spec-rules.md), and only for the protocol version the server negotiated. A broken MUST is a fail, a broken SHOULD a note.

**Lists.** vetto asks for `tools/list`, and for the resource, template and prompt lists the server declares, and follows each to its last page. These checks run whatever `--techniques` says.

| What vetto sees | Outcome |
|---|---|
| the list kills the process, hangs it, or answers `-32603` | fail |
| a cursor that was sent before, or pages that only repeat known items: a client that follows them never stops | note |
| a declared list answered with another error | note |
| an answer the official Python SDK refuses to parse | note |

**Tool definitions.**

| Check | Outcome |
|---|---|
| tools are listed but the `tools` capability is not declared (`CAP-TOOLS-001`) | fail |
| `inputSchema` is not a valid JSON Schema object (`TOOLS-SCHEMA-001`) | fail from 2025-11-25 on, else note |
| `outputSchema` is not a valid JSON Schema (`SCHEMA-VALID-001`) | fail from 2025-11-25 on, else note |
| a name longer than 128 characters, with other characters than `A-Z a-z 0-9 _ - .`, or used twice (`TOOLS-NAME-001` to `003`) | note, from 2025-11-25 on |

A schema is checked against the dialect it names, or 2020-12 when it names none. An unknown dialect is not judged, and neither is a `pattern` that only JavaScript can compile.

**Tool results.** Judged from every answer of the scan, and reported once per tool.

| Check | Outcome |
|---|---|
| a tool with an `outputSchema` returns no `structuredContent`, or one that does not match (`TOOLS-OUT-001`) | fail |
| a content block a client cannot use: data that is not base64, an image or audio without `mimeType`, a `resource_link` without `uri`, an unknown type | note |
| `structuredContent` holds data that no content block carries, so older clients never see it (`TOOLS-OUT-002`) | note |

**A second connection** (2026-07-28 only). After the scan, vetto lists the tools once more and then again on a new connection. Different tools (`TOOLS-LIST-001`) or another order (`TOOLS-ORDER-001`) is a note. The first is a MUST NOT, but lists may also change over time, and two snapshots cannot tell the two apart.

**Unknown tool.** vetto calls a tool name that does not exist. The server must answer with an error, not crash or hang.

**Clean stdout.** On the stdio transport, stdout belongs to JSON-RPC. A server that prints logs or banners there can break stricter clients. vetto records every non-protocol line it sees during the run and reports them once.
