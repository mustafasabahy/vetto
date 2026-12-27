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
| only a `format` does not match, such as a `date-time` without a time zone | fail when the official TypeScript client refuses the answer, else note ([why](../oracles.md)) |
| an error that says nothing but "Error executing tool NAME" | note; a fail when the server's log proves a crash ([how](../oracles.md)) |
| a content block a client cannot use: data that is not base64, an image or audio without `mimeType`, a `resource_link` without `uri`, an unknown type | note |
| `structuredContent` holds data that no content block carries, so older clients never see it (`TOOLS-OUT-002`) | note |

**A second connection** (2026-07-28 only). After the scan, vetto lists the tools, resources and prompts once more and then again on a new connection. Different items (`TOOLS-LIST-001`, `RES-LIST-001`, `PRM-LIST-001`) or another order of the tools (`TOOLS-ORDER-001`) is a note. The first three are a MUST NOT, but lists may also change over time, and two snapshots cannot tell the two apart.

**Pages.**

| Check | Outcome |
|---|---|
| a cursor the server never sent: crash, hang, `-32603` | fail |
| the same, answered as if nothing were wrong, by a list that has several pages (`PAG-ERR-001`) | note |
| pages of one list with different `cacheScope` values (`CACHE-003`, 2026-07-28) | fail |
| two walks through the pages, one right after the other, find different items (`PAG-CUR-001`) | note |

**What is declared is what is offered.**

| Check | Outcome |
|---|---|
| resources, prompts or completions come back although the capability is not declared (`CAP-RES-001`, `CAP-PRM-001`, `CAP-CMP-001`) | fail |
| `completion/complete` is not declared, and refused with another code than `-32601` (`CMP-ERR-001`) | note |
| a capability is declared, but the server does not know its methods | note |

An empty list for something that is not declared is fine, and so is no answer.

**A client that says no.** Some tools ask the user a question (elicitation) or ask for the user's folders (roots). vetto does not declare these features during the scan, because a server may list other tools or behave differently when it sees them. After the scan, each tool that refused to work without them (`-32021`, 2026-07-28) gets one valid call from a client that declares both. That client declines every question and offers an empty list of folders: no real folder, no user data. A crash, a hang or `-32603` is a fail; a refusal is a correct answer. Servers of older versions do not send `-32021`. For those, `runs.offer_client_features: true` declares both from the start. vetto never answers sampling requests.

**Unknown tool.** vetto calls a tool name that does not exist. The server must answer with an error, not crash or hang.

**Clean stdout.** On the stdio transport, stdout belongs to JSON-RPC. A server that prints logs or banners there can break stricter clients. vetto records every non-protocol line it sees during the run and reports them once.

**Raw messages.** vetto reads every message of the scan before the SDK does, in both directions. Each rule gives one result for the whole scan. A broken MUST is sent once more in a fresh server process; if it does not happen again there, or the tool may change data, it stays a note.

| What is read in every message | Outcome |
|---|---|
| JSON-RPC 2.0 in UTF-8, one message per line (`RPC-MSG-001`, `TR-UTF8-001`, `STDIO-002`) | fail |
| the id, the result, the error and its code (`RPC-RESP-001`, `RPC-RESP-002`, `RPC-ERR-001`, `RPC-ERR-002`, `RPC-CODE-001`, `RPC-RT-001`, `PING-001`) | fail |
| how long a list may be cached (`CACHE-001`, `CACHE-002`) | fail |
| progress that goes back, has an unknown token, or comes after the answer (`PROG-001` to `003`) | fail |
| log messages nobody asked for (`LOG-001`) | fail |
| what the server asks or cancels (`RPC-ID-001`, `STDIO-003`, `CANCEL-004`, `SUB-002`) | fail |
| who answers, and what the server asks although the client or the server did not declare it (`META-002`, `META-003`, `DISC-002`, `LC-CAP-001`, `LC-INIT-002`, `CAP-LOG-001`) | note |

After the scan, a raw client sends what an SDK refuses to send. Each message is followed by an ordinary request, to see that the server still answers.

| What is sent | Expected | Outcome |
|---|---|---|
| messages without an id | silence, for 1 s (`RPC-NOTIF-001`) | fail |
| an unknown method, a message of 3 MB | the server goes on; an unknown method gets an error | fail for a crash or a hang, else note |
| `initialize` with the version `1999-01-01`, before 2026-07-28 | another version (`LC-VER-002`), the newest one (`LC-VER-003`) | fail, note |
| a request with the version `1999-01-01`, without `clientCapabilities`, or before any other (2026-07-28) | `-32022`, `-32602`, an answer (`VER-001`, `META-001`, `STATE-001`) | fail |
| `initialize`, to a server that speaks 2026-07-28 | an answer, or an error that names a version (`VER-002`) | note |
| a cancellation for an unknown request, and one for a slow read-only tool | silence (`CANCEL-001` to `003`) | note |
| the log level `loud` | `-32602` (`LOG-002`, `LOG-003`) | note |
| a subscription | the acknowledgment comes first (`SUB-001`) | fail |
| a broken line, `"jsonrpc": "1.0"`, one id twice, a request before `initialize` | the server goes on | note |
| the end of stdin (2026-07-28) | the process ends within 3 s (`STDIO-004`) | note |

The raw client starts the server exactly as the scan does, and never next to another copy of it. Each answer has a time limit, and the whole process tree ends with the script. It calls no tool that vetto does not treat as read-only.

**Over HTTP** each message is one POST on a connection of its own, and vetto ends every session it opened. Some of the messages above are left out there: the cancellation of a running call, subscriptions, the log level and the end of stdin. These come on top:

| What is sent | What should come back | Outcome |
|---|---|---|
| a notification | HTTP 202 and nothing else (`HTTP-202-001`) | fail |
| any request | JSON or an event stream (`HTTP-CT-001`, `HTTP-CT-002`), without a request of the server in it (2026-07-28, `HTTP-NOREQ-001`) | fail |
| `initialize` (before 2026-07-28) | a session id of visible ASCII characters, if there is one (`HTTP-SESS-001`) | fail |
| GET (before 2026-07-28) | an event stream, or HTTP 405 (`HTTP-GET-001`) | fail |
| a wrong `MCP-Protocol-Version` or `Mcp-Method` header | HTTP 400 (`HTTP-PV-001`, `HTTP-PV-002`, `HTTP-HDR-001`), with the code -32020 for `Mcp-Method` (`HTTP-HDR-002`) | fail, a note for `HTTP-HDR-002` |
| an unknown version, an unknown method (2026-07-28) | the error with HTTP 400 or 404 (`HTTP-PV-003`, `HTTP-METHOD-001`) | fail |
| DELETE, then one more request in that session | HTTP 404 (`HTTP-SESS-002`) | note |
| the first message, as a web page on another site would send it, only to a server on this computer | no answer (`HTTP-ORIGIN-001`, `HTTP-ORIGIN-002`) | note |
| the first message without your headers, only when you gave some | after HTTP 401: where to log in (`AUTH-WWW-001`, `AUTH-DISC-001`, `AUTH-PRM-002`) | note |

To see a message yourself: `vetto replay '<server>' '<steps>' --raw`. A step is an object (a message; vetto adds `jsonrpc` and, from 2026-07-28 on, the `_meta` fields a request needs), a string (one line, sent as it is), a number (seconds to wait) or `null` (close stdin). `"pad": 1000` makes a message 1000 characters longer. `--no-handshake` sends nothing before the first step.

For a server at an address a step may also say how it is sent: `{"id": 1, "method": "tools/list", "http": {"headers": {"Mcp-Method": null}}}` leaves a header out, `{"http": {"method": "GET"}}` is no message at all, and `"bare": true` leaves out your own headers. vetto sends only what reads: a call of a tool that may write is refused, and so is a message that breaks the protocol when the server is not on this computer, unless you add `--broken-messages`.
