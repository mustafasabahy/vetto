# Oracles

An oracle decides whether a test passed. Every oracle is a rule about what the server returned; none asks a model.

| Oracle | Decides |
|---|---|
| `no_crash` | the process stayed alive and answered, or at least kept answering health checks (a hang and a crash are reported separately) |
| `no_unhandled_exception` | errors are tool results, not JSON-RPC internal errors (`-32603`) |
| `accepts_valid` | schema-valid input is accepted (skipped if the server rejects even the baseline input) |
| `rejects_invalid` | input the tool's own schema forbids is not accepted silently, and a refusal or a failure is marked with `isError: true` |
| `no_stack_trace_leak` | no tracebacks or internal paths in a response |
| `schema_conformance` | structured output matches `outputSchema` |
| `security_not_executed` | a payload was not executed (proof values, file signatures) |
| `hostile_file_handled` | a hostile file is refused or parsed safely: no XXE, no entity explosion, no zip slip, no silent loss |
| `stdout_clean` | a stdio server writes only JSON-RPC to stdout |
| `list_answers` | a declared list is answered and comes to an end |
| `spec_rule` | capabilities, tool names, schemas, resource uris and `cacheScope` follow the MCP specification of the negotiated version |
| `result_shape` | content blocks are usable, structured data is also in the content, and a new connection sees the same lists |
| `hidden_error` | an error tells the model more than the Python SDK's own "Error executing tool NAME" ([below](#an-error-that-hides-a-crash)) |
| `offered_answer` | what comes back for a resource, a prompt or a completion is what was asked for, and a client can use it |
| `wire` | a server goes on after a message the SDK cannot send, and every raw message follows JSON-RPC and the negotiated MCP version |
| `environment` | no value of an environment variable comes back in anything the server sends |
| `definition_text` | a definition holds no hidden text and no orders for the model |
| `definition_change` | a definition is as it was when the lock file was written |
| `relation` | a relation that a person accepted under `scenarios:` holds between create, get, update, delete and list |
| `expected` | the answer to a call under `expect:` is as `vetto.yaml` says |
| `annotation` | only with `--sandbox docker`: a tool with `readOnlyHint` changed nothing, and a second equal call of a tool with `idempotentHint` changed nothing more. Always a note |
| `refuses` | a request for something that does not exist, or is not declared, gets the error the specification names |

A tool that answers bad input with `isError: true` passes. Slowness on its own is never a finding.

## Fail and note

Every finding has a severity (how bad it would be) and one of two outcomes.

| Outcome | Meaning | Examples |
|---|---|---|
| **fail** | An observed fact, seen again in a fresh server process. | The process died. A call and a health check both got no answer. JSON-RPC `-32603` for a call of a tool that exists. An exact stack trace signature (`Traceback (most recent call last)`, `at f (file.js:1:2)`) in an error. Output that breaks the tool's own `outputSchema` ([only a format](#output-that-breaks-only-a-format) counts when the official TypeScript client refuses it). Non-protocol output on stdout. A MUST of the negotiated MCP version is broken, and the finding quotes it ([spec-rules.md](spec-rules.md)). The run's canary product, `/etc/passwd` content or `uid=` came back from a payload. Entity content or a file outside the folder from a hostile file. The random value that vetto put into the server's environment came back. A tool of a Python server crashed and told the model nothing ([when](#an-error-that-hides-a-crash)). With `--fail-on-change` only: a definition is not as it was in the lock file. |
| **note** | Worth knowing; never fails a run. | Input the tool's own schema forbids was accepted (a fail with `--strict` when the violation is clear: out of range, wrong type, missing field). Valid input was rejected, so the tool was not really covered. A readable error sent as a JSON-RPC error instead of `isError`. An answer to forbidden input that begins with "Error:" or the like and has no `isError: true`. An unknown tool answered with `-32603` instead of `-32602`. `/etc/passwd` from a tool that names no folder it is limited to ([why](techniques/security.md)). An error that reads like SQL. A SHOULD of the MCP specification is not followed. An error says nothing but `Error executing tool NAME`. A description hides text or gives the model orders. A definition changed since the lock file. In a container of vetto: a tool that says `readOnlyHint` changed something. A fail that did not happen again in a fresh process. |

What was not tested at all is in the [coverage table](coverage.md), and what vetto cannot test yet on [this page](limits.md).

What follows:

- **Verdict.** Any fail makes a run NOT READY. Notes alone make it READY WITH NOTES. When vetto saw little or nothing of what the server does, it is NO DATA, with or without notes ([when](coverage.md)).
- **Exit code.** A fail at or above `--fail-on` (default `low`) fails the run. Notes never do.
- **SARIF.** A fail gets the level of its severity. A note is a `note`.
- **Confirmation.** Each fail runs again, alone, in a fresh server process (up to `runs.max_confirmations`, default 40 per scan; past that, a fail is reported without it; raw messages do not count towards it). If it happens again, the report says "Happened again in a fresh server process". If it does not, it becomes a note, except a crash during a call: the process really died, so it stays a fail and the report says it may depend on earlier calls. A hang that does not happen again is a note, because a busy computer looks the same. Over HTTP, vetto cannot restart the server, so the second run goes to the same server.
- **What a person accepted.** vetto drafts scenarios from names, and a draft never judges anything. Only a relation that stands uncommented in `vetto.yaml` can fail, and only after it broke again with new items ([safe-writes.md](safe-writes.md)).
- **Raw messages.** A crash or a hang after a message that follows the protocol is a fail. After a message that breaks it (a line that is not JSON, `"jsonrpc": "1.0"`, two requests with one id, a request before `initialize`) it is a note: the client was wrong first, and the official Go SDK ends the process for the first two by itself.
- **Raw messages over HTTP.** The same, except for [four things that stay a note](limits.md#a-server-at-an-address). A plain HTTP error without an MCP message in it settles nothing: a proxy can send it in the server's place.
- **Silence.** That something did not arrive can only be seen by waiting. So a check for silence listens for a fixed time and then sends one more request. It passes only when that one is answered, and says how long vetto waited.
- **Precedence.** When one case has a fail and a note, the fail decides, whatever the note's severity.
- **Timeouts.** A call that gets no answer while the server still answers a health check is skipped, with the reason, not passed.

## An error that hides a crash

From version 2.1 on, the official Python SDK answers an exception it did not expect with `isError: true` and nothing but `Error executing tool NAME`. The traceback goes to the server's log. A deliberate `raise ValueError("no such fruit")` gets the same words, so the answer proves nothing: vetto reports it once per tool, as a **note**. The model cannot read the reason. `raise ToolError("the reason")` passes it on.

It is a **fail** only when all of this holds:

- vetto started the server itself, and the call did not run side by side with others;
- the tool accepted ordinary input earlier in the scan;
- the log of this call ends in the crash of this tool, and the exception is a `ZeroDivisionError`, `TypeError`, `AttributeError`, `NameError` or `UnboundLocalError`;
- the line where it happened is no `raise`, except inside Python's own standard library (`json.dumps` of a date, for example), and it does not lie in a library the server uses;
- in a new process the ordinary input works first, and then the same call crashes with the same type.

Everything else stays a note: `ValueError`, `KeyError`, `IndexError`, errors of a library, and a log that is missing, cut or silenced. When the log shows where the exception came from, the finding names its type and the line of the server's code, a note too. It never shows the traceback or a value from it.

## Output that breaks only a format

JSON Schema leaves it to each client whether a `format` such as `date-time` counts. The official TypeScript client (SDK 1.32.3) checks formats and refuses the whole answer when one is wrong. The official Python client accepts the same answer. So a server can look fine in one client and be useless in another. The most common case is a Python `datetime.now()` without a time zone: write `datetime.now(timezone.utc)`.

When nothing but a format is wrong, vetto asks what the TypeScript client does:

- **fail**: the client refuses such a value. That was tried for `date-time`, `time`, `date`, `email`, `uri`, `uuid`, `ipv4`, `duration` and `hostname`, and a test compares vetto's rules with the real client.
- **note**: any other value that breaks its format. `2026-12-26 15:17:31+00:00`, with a space, is one: the rules want a `T`, and the client takes it.

The finding names the field, the value and the client. It quotes no rule, because MCP does not say that a format counts.

The outcome of each oracle is set in `src/vetto/core/evidence.py`. An oracle can turn one branch into a note with `self.fail(..., level=Evidence.NOTE)`. A test fails if an oracle has none. Reports from earlier versions still load.
