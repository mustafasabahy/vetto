"""The MCP specification rules vetto checks today: id, keyword, versions and the exact quote.

Every entry is copied from docs/spec-rules.md, where each quote was checked against the published page of
every version listed; tests/test_spec_rules.py fails when the two differ. A rule applies only to a server
that negotiated one of its versions. A broken MUST is a fail, a broken SHOULD a note.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from vetto.core.models import Evidence

V2025_06, V2025_11, V2026_07 = "2025-06-18", "2025-11-25", "2026-07-28"
ALL = (V2025_06, V2025_11, V2026_07)


@dataclass(frozen=True)
class Rule:
    id: str
    keyword: str  # MUST, MUST NOT, SHOULD
    versions: tuple[str, ...]
    quote: str
    page: str  # path and anchor below https://modelcontextprotocol.io/specification/<version>/
    note_only: bool = False  # a MUST that vetto cannot prove broken from what it sees, or that an official SDK breaks
    pages: dict[str, str] = field(default_factory=dict)  # versions whose page or anchor differs
    old: str = ""  # the quote in 2025-06-18, where it differs
    sdk: str = ""  # an official SDK breaks the rule by itself: said next to the finding
    fix: str = ""  # for the first screen
    title: str = ""  # of its result, for a rule that every message has to follow. Part of the finding's id: do not reword it
    feature: str = ""  # the row of the coverage table it decides

    @property
    def level(self) -> Evidence:
        return Evidence.FAIL if self.keyword.startswith("MUST") and not self.note_only else Evidence.NOTE

    def url(self, version: str) -> str:
        return f"https://modelcontextprotocol.io/specification/{version}/{self.pages.get(version, self.page)}"


_VARY = ("This set MAY be empty and MAY change over time (see List Changed Notification), but MUST NOT vary "
         "per-connection or as a side effect of other requests on the connection.")

HTTP, HTTP_ROW = "basic/transports/streamable-http", "HTTP transport rules"
ORIGIN = "refuse a request whose Origin or Host header is not one of your own. The official SDKs can do it when you switch it on."
FIXED_KEY = "This is about a login with OAuth. A server with a fixed key of its own does not need it."
_RULES = [
    Rule("CAP-TOOLS-001", "MUST", ALL,
         "Servers that support tools MUST declare the `tools` capability", "server/tools#capabilities"),
    # a list may also change over time, and two snapshots cannot tell that from a per-connection difference
    Rule("TOOLS-LIST-001", "MUST NOT", (V2026_07,), _VARY, "server/tools#capabilities", note_only=True),
    Rule("TOOLS-ORDER-001", "SHOULD", (V2026_07,),
         "Servers SHOULD return tools in a deterministic order", "server/tools#capabilities"),
    Rule("TOOLS-SCHEMA-001", "MUST", (V2025_11, V2026_07),
         "MUST be a valid JSON Schema object (not `null`)", "server/tools#tool"),
    Rule("SCHEMA-VALID-001", "MUST", (V2025_11, V2026_07),
         "Schemas MUST be valid according to their declared or default dialect", "basic#schema-validation"),
    Rule("TOOLS-NAME-001", "SHOULD", (V2025_11, V2026_07),
         "Tool names SHOULD be between 1 and 128 characters in length (inclusive).", "server/tools#tool-names"),
    Rule("TOOLS-NAME-002", "SHOULD", (V2025_11, V2026_07),
         "The following SHOULD be the only allowed characters: uppercase and lowercase ASCII letters (A-Z, a-z), "
         "digits (0-9), underscore (_), hyphen (-), and dot (.)", "server/tools#tool-names"),
    Rule("TOOLS-NAME-003", "SHOULD", (V2025_11, V2026_07),
         "Tool names SHOULD be unique within a server.", "server/tools#tool-names"),
    Rule("TOOLS-OUT-001", "MUST", ALL,
         "Servers MUST provide structured results that conform to this schema.", "server/tools#output-schema"),
    Rule("TOOLS-OUT-002", "SHOULD", ALL,
         "For backwards compatibility, a tool that returns structured content SHOULD also return the serialized "
         "JSON in a TextContent block.", "server/tools#structured-content"),
    Rule("RPC-CODE-002", "MUST NOT", (V2026_07,),
         "Implementations of this protocol version MUST NOT emit these codes: … -32002 — resource not found "
         "(2025-11-25 and earlier; replaced by -32602).", "basic#error-codes"),
    Rule("CAP-RES-001", "MUST", ALL,
         "Servers that support resources MUST declare the `resources` capability", "server/resources#capabilities"),
    Rule("CAP-PRM-001", "MUST", ALL,
         "Servers that support prompts MUST declare the `prompts` capability", "server/prompts#capabilities"),
    Rule("CAP-CMP-001", "MUST", ALL,
         "Servers that support completions MUST declare the `completions` capability",
         "server/utilities/completion#capabilities"),
    # as TOOLS-LIST-001
    Rule("RES-LIST-001", "MUST NOT", (V2026_07,), _VARY, "server/resources#capabilities", note_only=True),
    Rule("PRM-LIST-001", "MUST NOT", (V2026_07,), _VARY, "server/prompts#capabilities", note_only=True),
    Rule("RES-ERR-001", "SHOULD", (V2025_06, V2025_11),
         "Servers SHOULD return standard JSON-RPC errors for common failure cases: … Resource not found: `-32002`",
         "server/resources#error-handling"),
    Rule("RES-ERR-002", "MUST", (V2026_07,),
         "If the requested resource does not exist, servers MUST return a JSON-RPC error with code `-32602` "
         "(Invalid Params).", "server/resources#error-handling"),
    Rule("RES-ERR-003", "MUST NOT", (V2026_07,),
         "Servers MUST NOT return an empty `contents` array for a non-existent resource.",
         "server/resources#error-handling"),
    Rule("RES-URI-001", "MUST", ALL,
         "Custom URI schemes MUST be in accordance with RFC3986", "server/resources#custom-uri-schemes"),
    Rule("RES-SEC-002", "MUST", ALL, "Binary data MUST be properly encoded", "server/resources#security-considerations"),
    Rule("PRM-ERR-001", "SHOULD", ALL,
         "Servers SHOULD return standard JSON-RPC errors for common failure cases: … Invalid prompt name: `-32602` "
         "(Invalid params)", "server/prompts#error-handling"),
    Rule("PRM-ERR-002", "SHOULD", ALL,
         "Missing required arguments: `-32602` (Invalid params)", "server/prompts#error-handling"),
    Rule("PRM-IMG-001", "MUST", ALL,
         "The image data MUST be base64-encoded and include a valid MIME type.", "server/prompts#image-content"),
    Rule("PRM-AUD-001", "MUST", ALL,
         "The audio data MUST be base64-encoded and include a valid MIME type.", "server/prompts#audio-content"),
    # lowercase in the schema page, so not an RFC 2119 keyword
    Rule("CMP-MAX-001", "MUST (lowercase)", ALL,
         "An array of completion values. Must not exceed 100 items.", "schema#completeresult", note_only=True),
    Rule("CMP-ERR-001", "SHOULD", ALL,
         "Servers SHOULD return standard JSON-RPC errors for common failure cases: … Method not found: `-32601` "
         "(Capability not supported)", "server/utilities/completion#error-handling"),
    Rule("PAG-ERR-001", "SHOULD", ALL,
         "Invalid cursors SHOULD result in an error with code -32602 (Invalid params).",
         "server/utilities/pagination#error-handling"),
    Rule("PAG-CUR-001", "SHOULD", ALL,
         "Servers SHOULD: … Provide stable cursors", "server/utilities/pagination#implementation-guidelines"),
    Rule("CACHE-003", "MUST", (V2026_07,),
         "Servers MUST apply the same `cacheScope` to all response pages for a given list request.",
         "server/utilities/caching#interaction-with-pagination"),
    # ------------------------------------------------------------ the protocol itself, on raw messages
    Rule("RPC-MSG-001", "MUST", ALL,
         "All messages between MCP clients and servers MUST follow the JSON-RPC 2.0 specification.", "basic#messages",
         fix='send "jsonrpc": "2.0" in every message.',
         title="every message is JSON-RPC 2.0"),
    Rule("RPC-RESP-001", "MUST", ALL, "Result responses MUST include the same ID as the request they correspond to.",
         "basic#result-responses", pages={V2025_06: "basic#responses"},
         old="Responses MUST include the same ID as the request they correspond to.",
         fix="copy the id of the request as it is: a number stays a number, and text stays text.",
         title="every answer carries the id of its request"),
    Rule("RPC-RESP-002", "MUST", ALL, "Result responses MUST include a `result` field.",
         "basic#result-responses", pages={V2025_06: "basic#responses"},
         old="Either a `result` or an `error` MUST be set. A response MUST NOT set both.",
         fix="answer with a result, or with an error, and not with both.",
         title="every answer has a result or an error, and not both"),
    Rule("RPC-ERR-001", "MUST", ALL, "Error responses MUST include an `error` field with a `code` and `message`.",
         "basic#error-responses", pages={V2025_06: "basic#responses"},
         old="errors MUST include an error code and message at minimum.",
         fix='answer with {"code": <number>, "message": "<what went wrong>"}.',
         title="every error has a code and a message"),
    Rule("RPC-ERR-002", "MUST", ALL, "Error codes MUST be integers.",
         "basic#error-responses", pages={V2025_06: "basic#responses"}, fix="send a whole number, such as -32602.",
         title="every error code is a whole number"),
    Rule("RPC-ID-001", "MUST", ALL, "Unlike base JSON-RPC, the ID MUST NOT be `null`.", "basic#requests",
         fix="give every request an id of its own.",
         title="no request from the server has the id null"),
    Rule("RPC-NOTIF-001", "MUST", ALL, "The receiver MUST NOT send a response.", "basic#notifications",
         fix="when a message has no id, do what it says and send nothing back, not even an error."),
    Rule("RPC-RT-001", "MUST", (V2026_07,),
         "The `result` MUST include a `resultType` field to indicate the type of the result.", "basic#result-responses",
         fix='add "resultType": "complete" to every result.',
         title="every result says its resultType"),
    Rule("RPC-CODE-001", "MUST", (V2026_07,),
         "Implementations MUST NOT emit any code from this sub-range that is not defined by this specification",
         "basic#error-codes", fix="use a code outside -32020 to -32099 for errors of your own.",
         title="no error code is one that MCP reserves"),
    Rule("LC-INIT-001", "MUST", (V2025_06, V2025_11),
         "The server MUST respond with its own capabilities and information:", "basic/lifecycle#initialization",
         fix="answer initialize with protocolVersion, capabilities and serverInfo.",
         title="the answer to initialize is complete"),
    Rule("LC-VER-001", "MUST", (V2025_06, V2025_11),
         "If the server supports the requested protocol version, it MUST respond with the same version.",
         "basic/lifecycle#version-negotiation", fix="answer with the version the client asked for, when the server speaks it."),
    Rule("LC-VER-002", "MUST", (V2025_06, V2025_11),
         "Otherwise, the server MUST respond with another protocol version it supports.", "basic/lifecycle#version-negotiation",
         fix="for a version the server does not know, answer with the newest one it does know."),
    Rule("LC-VER-003", "SHOULD", (V2025_06, V2025_11),
         "This SHOULD be the latest version supported by the server.", "basic/lifecycle#version-negotiation",
         sdk="The official Go SDK 1.2 offers MCP 2025-06-18 to every such client.",
         fix="offer the newest version the server speaks."),
    Rule("LC-INIT-002", "SHOULD NOT", (V2025_06, V2025_11),
         "The server SHOULD NOT send requests other than pings and logging before receiving the initialized notification.",
         "basic/lifecycle#initialization", fix="wait for notifications/initialized before you ask the client for anything.",
         title="the server sends no request before the client is ready"),
    Rule("LC-CAP-001", "MUST", (V2025_06, V2025_11),
         "Both parties MUST: … Only use capabilities that were successfully negotiated", "basic/lifecycle#operation",
         note_only=True, sdk="The official Python and TypeScript SDKs send such a request without a check.",
         fix="look at the client's capabilities first, and answer without the feature when it is missing.",
         title="the server asks the client only for what it declared"),
    Rule("PING-001", "MUST", (V2025_06, V2025_11),
         "The receiver MUST respond promptly with an empty response:", "basic/utilities/ping#behavior-requirements",
         fix="answer ping with an empty result: {}.",
         title="ping gets an empty answer"),
    Rule("DISC-001", "MUST", (V2026_07,), "Servers MUST implement it.", "server/discover",
         fix="answer server/discover with supportedVersions and capabilities."),
    Rule("DISC-002", "SHOULD", (V2026_07,), "Servers SHOULD include this field.", "server/discover#discoverresult",
         fix='add "io.modelcontextprotocol/serverInfo" to the _meta of the result.',
         title="server/discover says which server answers"),
    Rule("VER-001", "MUST", (V2026_07,),
         "If the server does not implement the requested version (whether the version is unknown to the server, or is a known "
         "version the server has chosen not to support), it MUST respond with an UnsupportedProtocolVersionError listing the "
         "versions it does support:", "basic/versioning#protocol-version-negotiation",
         fix='refuse it with the code -32022 and {"supported": [...], "requested": "..."} as data.'),
    Rule("VER-002", "SHOULD", (V2026_07,),
         "A server that supports only modern versions SHOULD name the protocol versions it supports in any error it returns to "
         "an `initialize` request, on any transport",
         "basic/versioning#backward-compatibility-with-initialization-based-versions",
         fix="name the versions the server speaks in the error for initialize."),
    Rule("META-001", "MUST", (V2026_07,),
         "A request missing any required field is malformed; the server MUST reject it with JSON-RPC error code `-32602` "
         "(Invalid params).", "basic#_meta", fix="check the _meta of every request, and refuse it with -32602 when a field is missing."),
    # the TypeScript SDK checks this. The Python SDK does for its Elicit helper, not for a result the author writes
    Rule("META-002", "MUST", (V2026_07,),
         "A server MUST NOT rely on capabilities the client has not declared.", "basic#_meta", note_only=True,
         sdk="The official Python SDK passes such a result on without a check.",
         fix="look at the client's capabilities first, and answer with the error -32021 when one is missing.",
         title="no result asks for something the client cannot do"),
    Rule("META-003", "SHOULD", (V2026_07,),
         "Servers SHOULD include the following `io.modelcontextprotocol/*` field in every result's `_meta`", "basic#_meta",
         fix='add "io.modelcontextprotocol/serverInfo" to the _meta of every result.',
         title="every result says which server sent it"),
    Rule("STATE-001", "MUST NOT", (V2026_07,),
         "Servers MUST NOT rely on prior requests over the same connection to establish context (e.g., capabilities, protocol "
         "version, client identity).", "basic#statelessness",
         fix="take the version and the capabilities from the _meta of each request."),
    Rule("CAP-LOG-001", "MUST", ALL,
         "Servers that emit log message notifications MUST declare the `logging` capability", "server/utilities/logging#capabilities",
         note_only=True, sdk="The official Python SDK does this for every server that logs through its context.",
         fix="declare the logging capability, or write logs to stderr.",
         title="a server that sends log messages declares logging", feature="logging"),
    Rule("CACHE-001", "MUST", (V2026_07,),
         'Servers MUST include caching hints on results with `resultType: "complete"` returned by the following operations:',
         "server/utilities/caching#cacheable-results", fix='add "ttlMs" and "cacheScope" to the result.',
         title="every list says how long it may be cached"),
    Rule("CACHE-002", "MUST", (V2026_07,),
         "Servers MUST provide a `ttlMs` value that is `>= 0`.", "server/utilities/caching#time-to-live-ttl-field",
         fix="send 0 when the result must not be cached.",
         title="no ttlMs is below zero"),
    Rule("PROG-001", "MUST", ALL,
         "The `progress` value MUST increase with each notification, even if the total is unknown.",
         "basic/utilities/progress#progress-flow", pages={V2026_07: "basic/patterns/progress#progress-flow"},
         fix="send a progress value only when it is higher than the last one.",
         title="progress only goes up", feature="progress"),
    Rule("PROG-002", "MUST", ALL,
         "Progress notifications MUST only reference tokens that: … Were provided in an active request",
         "basic/utilities/progress#behavior-requirements", pages={V2026_07: "basic/patterns/progress#behavior-requirements"},
         fix="send progress only for a request with a progressToken, and copy that token.",
         title="progress belongs to a request", feature="progress"),
    Rule("PROG-003", "MUST", ALL, "Progress notifications MUST stop after completion",
         "basic/utilities/progress#implementation-notes", pages={V2026_07: "basic/patterns/progress#implementation-notes"},
         fix="stop what sends the progress before you send the answer.",
         title="progress ends with the answer", feature="progress"),
    Rule("CANCEL-001", "SHOULD", ALL, "Invalid cancellation notifications SHOULD be ignored",
         "basic/utilities/cancellation#error-handling", pages={V2026_07: "basic/patterns/cancellation#error-handling"},
         fix="ignore a cancellation for a request the server does not know."),
    Rule("CANCEL-002", "SHOULD", (V2025_06, V2025_11),
         "Receivers of cancellation notifications SHOULD: … Not send a response for the cancelled request",
         "basic/utilities/cancellation#behavior-requirements",
         sdk="The official Python SDK 1.x and Go SDK send an answer for every cancelled request.",
         fix="stop the work, and send nothing for the cancelled request."),
    # the same page allows a server to ignore a cancellation it cannot act on
    Rule("CANCEL-003", "MUST NOT", (V2026_07,),
         "Servers SHOULD stop work on a cancelled request as soon as practical and MUST NOT send any further messages for it.",
         "basic/transports/stdio#cancellation", note_only=True, fix="stop the work, and send nothing for the cancelled request."),
    Rule("CANCEL-004", "MUST NOT", (V2026_07,),
         "Servers MUST NOT send `notifications/cancelled` for any other purpose.", "basic/patterns/cancellation",
         fix="answer with an error instead of cancelling.",
         title="the server cancels only subscriptions", feature="cancellation"),
    Rule("LOG-001", "MUST NOT", (V2026_07,),
         "The server MUST NOT emit `notifications/message` for a request that does not include this field.",
         "server/utilities/logging#per-request-log-level",
         fix='send log messages only for a request with "io.modelcontextprotocol/logLevel" in its _meta, or write them to stderr.',
         title="no log message comes without being asked for", feature="logging"),
    Rule("LOG-SEC-001", "MUST NOT", ALL, "Log messages MUST NOT contain: … Credentials or secrets", "server/utilities/logging#security",
         fix="log the names of settings, and never their values."),
    Rule("LOG-002", "SHOULD", (V2025_06, V2025_11),
         "Servers SHOULD return standard JSON-RPC errors for common failure cases: … Invalid log level: `-32602` (Invalid params)",
         "server/utilities/logging#error-handling", sdk="The official TypeScript SDK 1.x answers with -32603, and the Go SDK accepts any level.",
         fix="refuse a level that is not one of the eight in the specification with -32602."),
    Rule("LOG-003", "SHOULD", (V2026_07,),
         "If the `io.modelcontextprotocol/logLevel` value carried in a request's `_meta` is not a recognized log level, the server "
         "SHOULD reject that request with a standard JSON-RPC error: … Invalid log level: `-32602` (Invalid params)",
         "server/utilities/logging#error-handling", sdk="The official Go SDK accepts any level.",
         fix="refuse a level that is not one of the eight in the specification with -32602."),
    Rule("SUB-001", "MUST", (V2026_07,),
         "The server MUST send `notifications/subscriptions/acknowledged` as the first message carrying the subscription's ID in "
         "`_meta` under `io.modelcontextprotocol/subscriptionId`, and MUST NOT send any notification on the subscription before it.",
         "basic/patterns/subscriptions#acknowledgment", fix="send the acknowledgment before anything else on the subscription."),
    Rule("SUB-002", "MUST", (V2026_07,),
         "On notifications delivered via a `subscriptions/listen` stream, the server MUST include "
         "`io.modelcontextprotocol/subscriptionId` in `_meta`", "basic#_meta",
         fix="put the id of the subscriptions/listen request into the _meta of the notification.",
         title="every message of a subscription names it", feature="subscriptions"),
    Rule("TR-UTF8-001", "MUST", ALL, "JSON-RPC messages MUST be UTF-8 encoded.", "basic/transports",
         pages={V2026_07: "basic/transports#messages"},
         fix="write stdout as UTF-8 (Python: PYTHONUTF8=1, or sys.stdout.reconfigure(encoding='utf-8')).",
         title="every message is UTF-8"),
    Rule("STDIO-001", "MUST NOT", ALL,
         "The server MUST NOT write anything to its `stdout` that is not a valid MCP message.",
         "basic/transports#stdio", pages={V2026_07: "basic/transports/stdio"}),
    Rule("STDIO-002", "MUST NOT", ALL,
         "Messages are delimited by newlines, and MUST NOT contain embedded newlines.", "basic/transports#stdio",
         pages={V2026_07: "basic/transports/stdio"}, fix="write each message as one line, without indentation."),
    Rule("STDIO-003", "MUST NOT", (V2026_07,),
         "The server MUST NOT write JSON-RPC requests to `stdout`.", "basic/transports/stdio#receiving-messages",
         fix='answer with "resultType": "input_required" when the server needs something from the client.',
         title="the server sends no requests"),
    Rule("STDIO-004", "SHOULD", (V2026_07,),
         "Servers SHOULD exit promptly when their standard input is closed or reads return end-of-file.",
         "basic/transports/stdio#shutdown", fix="end the process when reading from stdin returns nothing."),
    # Streamable HTTP. Compared with ordinary servers on the official SDKs on 2026-12-27, see docs/precision.md
    Rule("HTTP-202-001", "MUST", ALL, "the server MUST return HTTP status code 202 Accepted with no body.",
         "basic/transports#sending-messages-to-the-server", pages={V2026_07: f"{HTTP}#sending-messages"},
         fix="answer a message without an id with the status 202 and nothing else."),
    Rule("HTTP-CT-001", "MUST", (V2025_06, V2025_11),
         "the server MUST either return `Content-Type: text/event-stream`, to initiate an SSE stream, or `Content-Type: "
         "application/json`, to return one JSON object.", "basic/transports#sending-messages-to-the-server",
         fix="send the answer as application/json or as text/event-stream.", title="a request gets JSON or an event stream", feature=HTTP_ROW),
    Rule("HTTP-CT-002", "MUST", (V2026_07,),
         "If the body is a JSON-RPC request, the server MUST return either `Content-Type: application/json` (a single JSON object) or "
         "`Content-Type: text/event-stream` (an SSE response stream).", f"{HTTP}#sending-messages",
         fix="send the answer as application/json or as text/event-stream.", title="a request gets JSON or an event stream", feature=HTTP_ROW),
    Rule("HTTP-GET-001", "MUST", (V2025_06, V2025_11),
         "The server MUST either return `Content-Type: text/event-stream` in response to this HTTP GET, or else return HTTP 405 Method "
         "Not Allowed", "basic/transports#listening-for-messages-from-the-server",
         fix="answer GET with an event stream, or with the status 405."),
    Rule("HTTP-SESS-001", "MUST", (V2025_06, V2025_11),
         "The session ID MUST only contain visible ASCII characters (ranging from 0x21 to 0x7E).", "basic/transports#session-management",
         fix="use a UUID as the session id.", title="the session id is visible ASCII", feature=HTTP_ROW),
    # an example of the official TypeScript SDK 1.13 to 1.24 answers 400 here, and people copy examples: a note for good
    Rule("HTTP-SESS-002", "MUST", (V2025_06, V2025_11),
         "The server MAY terminate the session at any time, after which it MUST respond to requests containing that session ID with "
         "HTTP 404 Not Found.", "basic/transports#session-management", note_only=True,
         fix="answer a session id that the server does not know with the status 404: only then does a client start a new session."),
    Rule("HTTP-PV-001", "MUST", (V2025_06, V2025_11),
         "If the server receives a request with an invalid or unsupported `MCP-Protocol-Version`, it MUST respond with `400 Bad Request`.",
         "basic/transports#protocol-version-header", fix="check the MCP-Protocol-Version header, and refuse a version the server does not know."),
    Rule("HTTP-PV-002", "MUST", (V2026_07,),
         "If the values do not match, the server MUST reject the request with `400 Bad Request` and a `HeaderMismatch` JSON-RPC error",
         f"{HTTP}#protocol-version-header", fix="compare the MCP-Protocol-Version header with the _meta field of the request."),
    Rule("HTTP-PV-003", "MUST", (V2026_07,),
         "it MUST respond with `400 Bad Request` and an `UnsupportedProtocolVersionError` listing its supported versions",
         f"{HTTP}#protocol-version-header", fix="send this error with the status 400."),
    Rule("HTTP-HDR-001", "MUST", (V2026_07,),
         "Servers that process the request body MUST reject requests where the values specified in the headers do not match the "
         "corresponding values in the request body.", f"{HTTP}#server-validation",
         fix="compare the Mcp-Method and Mcp-Name headers with the request."),
    # the official conformance suite calls this a SHOULD: a note for good
    Rule("HTTP-HDR-002", "MUST", (V2026_07,),
         "When rejecting a request due to header validation failure, servers MUST return HTTP status `400 Bad Request` and MUST include a "
         "JSON-RPC error response using the following error code", f"{HTTP}#server-validation", note_only=True,
         fix="refuse it with the status 400 and the code -32020."),
    Rule("HTTP-METHOD-001", "MUST", (V2026_07,),
         "If the server does not implement the requested RPC method, it MUST respond with `404 Not Found` and a JSON-RPC error with code "
         "`-32601` (`Method not found`).", f"{HTTP}#protocol-version-header", fix="send this error with the status 404."),
    Rule("HTTP-NOREQ-001", "MUST NOT", (V2026_07,), "The server MUST NOT send independent JSON-RPC requests on this stream.",
         f"{HTTP}#receiving-messages", fix='answer with "resultType": "input_required" when the server needs something from the client.',
         title="the server sends no requests", feature=HTTP_ROW),
    # the official TypeScript SDK 1.x does not look at Origin by default, so these two stay a note for good
    Rule("HTTP-ORIGIN-001", "MUST", (V2025_11, V2026_07),
         "If the `Origin` header is present and invalid, servers MUST respond with HTTP 403 Forbidden.",
         "basic/transports#security-warning", pages={V2026_07: f"{HTTP}#security-&-endpoint"}, note_only=True, fix=ORIGIN),
    Rule("HTTP-ORIGIN-002", "MUST", (V2025_06,),
         "Servers MUST validate the `Origin` header on all incoming connections to prevent DNS rebinding attacks",
         "basic/transports#security-warning", note_only=True, fix=ORIGIN),
    # a login is optional in MCP, and a server with a fixed key is not what the first two are about
    Rule("AUTH-WWW-001", "MUST", (V2025_06,),
         "MCP servers MUST use the HTTP header `WWW-Authenticate` when returning a 401 Unauthorized to indicate the location of the "
         "resource server metadata URL", "basic/authorization#authorization-server-location", note_only=True, sdk=FIXED_KEY,
         fix='send WWW-Authenticate: Bearer resource_metadata="<address of the document>" with the status 401.'),
    Rule("AUTH-DISC-001", "MUST", (V2025_11, V2026_07),
         "MCP servers MUST implement one of the following discovery mechanisms to provide authorization server location information to "
         "MCP clients:", "basic/authorization#protected-resource-metadata-discovery-requirements", note_only=True, sdk=FIXED_KEY,
         pages={V2026_07: "basic/authorization/authorization-server-discovery#protected-resource-metadata-discovery-requirements"},
         fix="serve /.well-known/oauth-protected-resource, or name its address in the WWW-Authenticate header."),
    Rule("AUTH-PRM-002", "MUST", ALL,
         "The Protected Resource Metadata document returned by the MCP server MUST include the `authorization_servers` field containing "
         "at least one authorization server.", "basic/authorization#authorization-server-location", note_only=True,
         pages={V2026_07: "basic/authorization/authorization-server-discovery#authorization-server-location"},
         fix="add authorization_servers to the document."),
]
RULES = {r.id: r for r in _RULES}


def applies(rule_id: str, version: str) -> bool:
    return version in RULES[rule_id].versions


def cite(rule_id: str, version: str) -> str:
    """The quote a finding shows, or '' when the rule is not in the negotiated version."""
    r = RULES[rule_id]
    quote = r.old if r.old and version == V2025_06 else r.quote
    return f"MCP {version} says: “{quote}” ({r.id})" if version in r.versions else ""
