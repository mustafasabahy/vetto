"""Judges every raw message of a connection by the rules of JSON-RPC and MCP.

A Watch reads the messages of both directions as they pass, so it sees what the SDK drops, repairs or refuses: line by line
on stdio, whole on HTTP. It keeps no traffic: for each rule it counts the messages it could check, and holds the first one that broke it. Which rules belong
to the negotiated version is decided later, see ``vetto.rules``.
"""

from __future__ import annotations

import json
import time
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from mcp_types.methods import CACHEABLE_METHODS

from vetto.core.canary import Leak, look, needles
from vetto.core.models import TOOL_CALL
from vetto.core.surface import MODERN

META = "io.modelcontextprotocol/"
SPEC_CODES = {-32020: "HeaderMismatch", -32021: "MissingRequiredClientCapability", -32022: "UnsupportedProtocolVersion"}
ASKS_FOR = {"sampling/createMessage": "sampling", "elicitation/create": "elicitation", "roots/list": "roots"}
MAX_LINE = 32 * 1024 * 1024  # a longer line is not judged, and nothing is said about it: vetto keeps no such answer


@dataclass
class Break:
    """The first message that broke a rule."""

    what: str
    request: dict[str, Any] | None  # the request it belongs to, to send again
    script: list[Any] | None = None  # or everything that was sent, when the raw client sent it
    greet: bool = True


def as_message(line: bytes) -> dict[str, Any] | None:
    """The JSON-RPC message in a line. None for anything else, such as a log line, also one written as JSON."""
    try:
        m = json.loads(line.decode("utf-8", "replace"))
    except (ValueError, RecursionError):
        return None
    meant = isinstance(m, dict) and ("jsonrpc" in m or str(m.get("method")).startswith("notifications/")
                                     or ("id" in m and ("result" in m or isinstance(m.get("error"), dict))))
    return m if meant else None


def key(ident: Any) -> tuple[bool, Any] | None:
    """An id or a token to look up. The text "1" is not the number 1; None: neither text nor a number."""
    return (isinstance(ident, str), ident) if isinstance(ident, (str, int, float)) and not isinstance(ident, bool) else None


def short(value: Any, limit: int = 120) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text if len(text) <= limit else text[:limit] + "…"


class Watch:
    def __init__(self, version: str = "", capabilities: dict[str, Any] | None = None, canary: dict[str, str] | None = None,
                 http: bool = False) -> None:
        self.version, self.capabilities, self.http = version, capabilities, http  # None: not known yet
        self.seen: Counter[str] = Counter()
        self.broken: dict[str, Break] = {}
        self.canary = {name: needles(value) for name, value in (canary or {}).items()}
        self.leaks: dict[tuple[str, str], Leak] = {}  # (where, tool, uri or prompt) -> the worst message with one of the values
        self.noise: list[str] = []  # lines on stdout that are no message
        self.logged: dict[str, Any] | None = None  # the tool call during which a log message came
        self.progressed: dict[str, Any] | None = None  # a tool call that reported progress
        self.opened()

    def opened(self) -> None:
        """A new connection: ids and progress tokens start over."""
        self._rest: dict[bool, list[bytes]] = {True: [], False: []}  # a line that is not complete yet, in pieces
        self._size = {True: 0, False: 0}
        self._requests: dict[Any, dict[str, Any]] = {}
        self._answered: dict[Any, float] = {}
        self._cancelled: set[Any] = set()  # an answer to one of these has a rule of its own
        self._progress: dict[Any, tuple[Any, float | None]] = {}  # token -> (key of its request, the last value)
        self._client: dict[str, Any] = {}  # what the client declared
        self._last: dict[str, Any] | None = None
        self._ready = self._any_log_level = self._sent_garbage = self._notified = False
        self._streams: set[Any] = set()  # subscriptions/listen requests
        self._acknowledged: set[Any] = set()

    def add(self, other: Watch, script: list[Any] | None = None, greet: bool = True, only_leaks: bool = False) -> None:
        """Take over what another connection showed, while it played this script if there was only one."""
        for at, leak in other.leaks.items() if self.canary else ():
            self._leaked(at, replace(leak, script=script, greet=greet))
        if only_leaks:
            return
        self.seen += other.seen
        self.noise += other.noise
        for rule, found in other.broken.items():
            self.broken.setdefault(rule, Break(found.what, found.request, script, greet))

    def feed(self, data: bytes, sent: bool) -> list[bytes]:
        """Take what passed in one direction. Returns the lines that are complete now."""
        end, *more = data.split(b"\n")
        lines: list[bytes] = []
        for start in more:
            lines += [b"".join([*self._rest[sent], end])] if self._size[sent] + len(end) <= MAX_LINE else []
            self._rest[sent], self._size[sent], end = [], 0, start
        self._size[sent] += len(end)
        self._rest[sent].append(end if self._size[sent] <= MAX_LINE else b"")
        for line in lines:
            if line.strip():
                (self._sent if sent else self._received)(line)
        return lines

    def whole(self, message: bytes, sent: bool, status: int = 200) -> None:
        """One message of HTTP. It may stand on many lines there."""
        if message.strip() and sent:
            self._sent(message)
        elif message.strip():
            self._received(message, refusal=status >= 400)

    def answer(self, method: str, message: dict[str, Any] | None, status: int, headers: Mapping[str, str]) -> None:
        """How HTTP itself answered a request with this method, which carried this message. A 4xx or 5xx is a refusal, and a
        proxy can send one in the server's place: it breaks none of these rules."""
        kind = headers.get("content-type", "").partition(";")[0].strip().lower()
        if method == "GET" and status < 300:  # 404 is right for a session that ended, and what a second replica says
            self._check("HTTP-GET-001", None if kind == "text/event-stream" else
                        f"GET gets HTTP {status} with the content type {kind or 'none'!r}")
        if method != "POST" or message is None or status >= 300:
            return
        if "method" in message and "id" in message:
            for rule in ("HTTP-CT-001", "HTTP-CT-002"):
                self._check(rule, None if kind in ("application/json", "text/event-stream") else
                            f"{message['method']} gets HTTP {status} with the content type {kind or 'none'!r}", message)
        else:
            size = headers.get("content-length", "0")
            self._check("HTTP-202-001", f"{message.get('method', 'an answer')} gets HTTP {status}" if status != 202 else
                        f"{message.get('method', 'an answer')} gets HTTP 202 with a body of {size} bytes" if size != "0" else None)
        if (session := headers.get("mcp-session-id")) is not None:
            self._check("HTTP-SESS-001", None if session and all("!" <= c <= "~" for c in session) else
                        "The session id holds characters other than visible ASCII", message)

    def _check(self, rule: str, problem: str | None, request: dict[str, Any] | None = None) -> None:
        self.seen[rule] += 1
        if problem:
            self.broken.setdefault(rule, Break(problem, request or self._last))

    def _leaked(self, at: tuple[str, str], leak: Leak) -> None:
        if at not in self.leaks or (leak.secret, not leak.listing) > (self.leaks[at].secret, not self.leaks[at].listing):
            self.leaks[at] = leak

    def _look(self, line: bytes, m: dict[str, Any] | None) -> None:
        """Did a value from the server's environment come back in this line, and in answer to what?"""
        if not self.canary or (seen := look(line, self.canary)) is None:
            return
        request, where, name = self._last, "stdout" if m is None else str(m.get("method", "")), ""
        if m is not None and "method" not in m:
            of = self._requests.get(key(m.get("id"))) or {}
            params = p if isinstance(p := of.get("params"), dict) else {}
            request, where, name = of or request, str(of.get("method", "an answer")), str(params.get("name") or params.get("uri") or "")
        self._leaked((where, name), Leak(where, request, *seen))

    def _sent(self, line: bytes) -> None:
        if self.canary and look(line, self.canary):  # an id from an earlier answer: from now on an echo proves nothing
            self.canary = {}
        m = as_message(line)
        if m is None or m.get("jsonrpc") != "2.0":
            self._sent_garbage = True
            return
        params = p if isinstance(p := m.get("params"), dict) else {}
        if m.get("method") == "notifications/initialized":
            self._ready = True
        if m.get("method") == "notifications/cancelled":
            self._cancelled.add(key(params.get("requestId")))
        if "id" not in m or "method" not in m or (k := key(m["id"])) is None:
            self._notified |= "id" not in m
            return
        self._requests[k] = self._last = m
        self._answered.pop(k, None)
        meta = p if isinstance(p := params.get("_meta"), dict) else {}
        if (token := key(meta.get("progressToken"))) is not None:
            self._progress[token] = (k, None)
        self._any_log_level |= f"{META}logLevel" in meta
        declared = params.get("capabilities") if m["method"] == "initialize" else meta.get(f"{META}clientCapabilities")
        self._client = declared if isinstance(declared, dict) else self._client
        if m["method"] == "subscriptions/listen":
            self._streams.add(k)

    def _received(self, line: bytes, refusal: bool = False) -> None:
        m = as_message(line)
        self._look(line, m)
        if m is None:
            if len(self.noise) < 50 and not self.http:
                self.noise.append(line.decode("utf-8", "replace").strip()[:2000])
            return
        try:
            line.decode("utf-8")
            self._check("TR-UTF8-001", None)
        except UnicodeDecodeError as e:
            self._check("TR-UTF8-001", f"A message is not UTF-8: byte 0x{line[e.start]:02x} at position {e.start}")
        self._check("RPC-MSG-001", None if m.get("jsonrpc") == "2.0" else f'A message does not say "jsonrpc": "2.0": {short(m)}')
        if "method" not in m:
            # HTTP 4xx refuses the request itself, and its body may be an error without an id. The Python SDK 1.x writes "server-error" there
            self._response({**m, "id": None} if refusal and "error" in m and key(m.get("id")) not in self._requests else m)
        elif "id" in m:
            self._request(m, str(m["method"]))
        else:
            self._notification(str(m["method"]), p if isinstance(p := m.get("params"), dict) else {})

    def _request(self, m: dict[str, Any], method: str) -> None:
        self._check("RPC-ID-001", f"The server sends a {method} request with the id null" if m["id"] is None else None)
        self._check("HTTP-NOREQ-001" if self.http else "STDIO-003", f"The server sends the client a {method} request")
        needs = ASKS_FOR.get(method)
        self._check("LC-CAP-001", f"The server sends {method}, but the client did not declare {needs}"
                    if needs and needs not in self._client else None)
        self._check("LC-INIT-002", f"The server sends {method} before the client said that it is ready"
                    if not self._ready and method != "ping" else None)

    def _notification(self, method: str, params: dict[str, Any]) -> None:
        meta = p if isinstance(p := params.get("_meta"), dict) else {}
        if method == "notifications/message":
            if self._last and self._last["method"] == TOOL_CALL and key(self._last["id"]) not in self._answered:
                self.logged = self._last
            if self.capabilities is not None:
                self._check("CAP-LOG-001", None if "logging" in self.capabilities else
                            f"The server sends log messages, but does not declare the logging capability: {short(params)}")
            if not self._any_log_level:
                self._check("LOG-001", f"The server sends a log message, and no request asked for one: {short(params)}")
        elif method == "notifications/progress":
            self._progressed(params)
        elif method == "notifications/cancelled":
            self._check("CANCEL-004", None if key(params.get("requestId")) in self._streams else
                        f"The server sends notifications/cancelled for {short(params.get('requestId'))}, which is no subscription")
        elif self._streams and method.startswith(("notifications/subscriptions/", "notifications/resources/",
                                                  "notifications/tools/", "notifications/prompts/")):
            stream = key(meta.get(f"{META}subscriptionId"))
            request = self._requests.get(next(iter(self._streams)))
            self._check("SUB-002", None if stream in self._streams else
                        f"{method} arrives on a subscription without its subscriptionId: {short(params)}", request)
            if method == "notifications/subscriptions/acknowledged":
                self._acknowledged.add(stream)
            if stream in self._streams:
                self._check("SUB-001", None if stream in self._acknowledged else
                            f"{method} arrives before notifications/subscriptions/acknowledged", request)

    def _progressed(self, params: dict[str, Any]) -> None:
        token, value = key(params.get("progressToken")), params.get("progress")
        known = self._progress.get(token)
        self._check("PROG-002", None if known else
                    f"A progress notification carries the token {json.dumps(params.get('progressToken'))}, which no request has")
        if known is None:
            return
        of, last = known
        request = self._requests.get(of)
        self.progressed = self.progressed or request
        ended = self._answered.get(of)
        self._check("PROG-003", None if ended is None else "The server sends progress "
                    f"{time.monotonic() - ended:.1f} s after it answered the request", request)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            self._check("PROG-001", None if last is None or value > last else
                        f"Progress goes from {last} to {value}", request)
            self._progress[token] = (of, value)

    def _response(self, m: dict[str, Any]) -> None:
        k = key(m.get("id"))
        request = self._requests.get(k)
        method = str(request["method"]) if request else ""
        has_result, error = "result" in m, m.get("error")
        if m.get("id") is None and self._notified and not self._sent_garbage and not self.http:  # HTTP: see HTTP-202-001
            self._check("RPC-NOTIF-001", f"The server answers a message that has no id: {short(m)}")
        elif request is None and (has_result or m.get("id") is not None) and not self._sent_garbage and k not in self._cancelled:
            twin = next((r for r in self._requests if r and str(r[1]) == str(m.get("id"))), None)
            self._check("RPC-RESP-001", f"The answer to {self._requests[twin]['method']} has the id {json.dumps(m.get('id'))}, and the "
                        f"request had {json.dumps(twin[1])}" if twin else
                        f"The server sends an answer with the id {json.dumps(m.get('id'))}, which no request had",
                        self._requests.get(twin))
            request = self._requests.get(twin)
        elif request is not None:
            self._check("RPC-RESP-001", None)
            self._answered.setdefault(k, time.monotonic())
        about = f"The answer to {request['method']}" if request else "An answer"
        self._check("RPC-RESP-002", f"{about} has neither a result nor an error: {short(m)}" if not has_result and "error" not in m else
                    f"{about} has both a result and an error: {short(m)}" if has_result and error is not None else None, request)
        if error is not None or not has_result:
            if "error" in m:
                self._error(error, about, request)
            return
        result = m["result"]
        if not isinstance(result, dict):
            return
        if method == "initialize":
            lost = [f for f in ("protocolVersion", "capabilities", "serverInfo") if f not in result]
            self._check("LC-INIT-001", f"The answer to initialize has no {', no '.join(lost)}" if lost else None, request)
            self.version = str(result.get("protocolVersion", ""))
        if method in ("initialize", "server/discover") and isinstance(result.get("capabilities"), dict):
            self.capabilities = result["capabilities"]
        if method == "server/discover":
            lost = [f for f in ("supportedVersions", "capabilities") if f not in result]
            self._check("DISC-001", f"The answer to server/discover has no {', no '.join(lost)}" if lost else None, request)
        if method == "ping":
            self._check("PING-001", f"The answer to ping is not empty: {short(result)}" if set(result) - {"_meta"} else None, request)
        self._modern_result(result, method, request)

    def _error(self, error: Any, about: str, request: dict[str, Any] | None) -> None:
        fields = error if isinstance(error, dict) else {}
        lost = [f for f in ("code", "message") if f not in fields]
        self._check("RPC-ERR-001", f"{about} is an error without {' and '.join(lost)}: {short(error)}" if lost else None, request)
        if "code" in fields:
            code = fields["code"]
            whole = type(code) is int or (isinstance(code, float) and code.is_integer())
            self._check("RPC-ERR-002", None if whole else f"{about} has the error code {json.dumps(code)}", request)
            if whole:
                self._check("RPC-CODE-001", f"{about} has the error code {code:g}, which MCP reserves and does not define"
                            if -32099 <= code <= -32020 and code not in SPEC_CODES else None, request)

    def _modern_result(self, result: dict[str, Any], method: str, request: dict[str, Any] | None) -> None:
        meta = ((request or {}).get("params") or {}).get("_meta") or {}
        if meta.get(f"{META}protocolVersion") != MODERN:
            return
        self._check("RPC-RT-001", None if "resultType" in result else f"The answer to {method} has no resultType", request)
        named = isinstance(m := result.get("_meta"), dict) and f"{META}serverInfo" in m
        self._check("DISC-002" if method == "server/discover" else "META-003",
                    None if named else f"The answer to {method} does not say which server sent it", request)
        if result.get("resultType") == "input_required":
            asked = result.get("inputRequests")
            wants = {ASKS_FOR.get(str(r.get("method"))) for r in (asked.values() if isinstance(asked, dict) else []) if isinstance(r, dict)}
            lost = sorted(w for w in wants if w and w not in self._client)
            self._check("META-002", f"The answer to {method} asks for {', '.join(lost)}, and the client declared no such capability"
                        if lost else None, request)
        elif method in CACHEABLE_METHODS and result.get("resultType") == "complete":
            lost = [f for f in ("ttlMs", "cacheScope") if f not in result]
            self._check("CACHE-001", f"The answer to {method} has no {' and no '.join(lost)}" if lost else None, request)
            if isinstance(ttl := result.get("ttlMs"), (int, float)):
                self._check("CACHE-002", f"The answer to {method} has ttlMs {ttl}" if ttl < 0 else None, request)
