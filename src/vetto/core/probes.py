"""Cases for the raw client of vetto.targets.wire: messages the SDK refuses to send, and what a server makes of them.

A probe is a script and a judge. Whatever a probe asks about, a server that ends or stops answering is a fail; silence
is only judged when the server answered the request after it. Rules that every message has to follow are not judged
here but by the Watch of vetto.core.frames, over the whole scan: see ``message_results``.

Titles are part of a finding's id in vetto.lock.json. Do not reword them.
"""

from __future__ import annotations

import json
import shlex
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from vetto.core.conformance import _result
from vetto.core.evidence import capped
from vetto.core.frames import META, Watch, short
from vetto.core.models import (
    TOOL_CALL,
    CaseResult,
    Evidence,
    OracleRef,
    Risk,
    Severity,
    Surface,
    TestCase,
    ToolSpec,
)
from vetto.core.surface import MODERN
from vetto.rules import RULES, applies
from vetto.targets.wire import hello
from vetto.techniques._common import new_case

END, NEXT, SLOW, STREAM = "vetto-end", "vetto-next", "vetto-slow", "vetto-stream"  # ids; END: the request after a probe
OLD = "1999-01-01"  # no version of MCP
BIG = 3_000_000  # characters
MIN_SLOW = 0.5  # seconds a tool must take before vetto can cancel it in the middle
Found = tuple[str | None, str]  # the broken rule, or None when no rule says so, and what happened


def no_judge(ex: Any, p: dict[str, Any]) -> None:
    """All that matters is that the server goes on answering."""


@dataclass(frozen=True)
class Probe:
    title: str
    why: str
    sent: str  # what was sent, for "the server process ends after …"
    judge: Callable[[Any, dict[str, Any]], Found | str | None] = no_judge  # a text: not decided, and why
    feature: str = ""  # the row of the coverage table it decides
    rules: tuple[str, ...] = ()  # a version that has none of them does not get this probe; (): it is for every version
    breaks: bool = False  # the message breaks the protocol. Without a rule for that, a server that gives up is only a note
    sdk: str = ""  # said with such a note: which official SDK does this by itself


def _malformed(a: dict[str, Any] | None) -> str | None:
    """Such an answer has a finding of its own, so no probe judges what it says."""
    good = a is None or ("result" in a) != ("error" in a) and ("result" in a or (
        isinstance(a["error"], dict) and type(a["error"].get("code")) is int))
    return None if good else f"The answer is no valid JSON-RPC message, which is a finding of its own: {short(a)}"


def _refused(ex: Any, what: str, rule: str | None, code: int) -> Found | str | None:
    a = ex.answer(1)
    if bad := _malformed(a):
        return bad
    if a is None or "result" in a:
        return rule, f"{what} gets {'no answer' if a is None else 'a normal result instead of an error'}"
    got = a["error"]["code"]
    return None if got == code else (rule, f"{what} is refused with the code {got} instead of {code}: {short(a['error'])}")


def _unknown_method(ex: Any, p: dict[str, Any]) -> Found | str | None:
    a = ex.answer(1)
    if (bad := _malformed(a)) or (a and "error" in a):
        return bad
    return None, "A request with an unknown method gets " + (f"a normal result instead of an error: {short(a['result'])}" if a else
                                                             "no answer, so a client waits until it gives up")


def _watched(ex: Any, p: dict[str, Any]) -> Found | None:
    found = ex.watch.broken.get(p["rule"])
    return (p["rule"], found.what) if found else None


def _counter_offer(ex: Any, p: dict[str, Any]) -> Found | None:
    a = ex.answer(1) or {}
    if not isinstance(a.get("result"), dict):
        return "LC-VER-002", f"initialize with the unknown version {OLD} gets {'an error: ' + short(a['error']) if 'error' in a else 'no answer'}"
    offered = str(a["result"].get("protocolVersion"))
    if offered == OLD:
        return "LC-VER-002", f"The server agrees to MCP {OLD}, a version that does not exist"
    if offered < p["version"]:
        return "LC-VER-003", f"The server offers MCP {offered} to a client with an unknown version, and it also speaks {p['version']}"
    return None


def _same_version(ex: Any, p: dict[str, Any]) -> Found | None:
    a = ex.hello or {}
    offered = a["result"].get("protocolVersion") if isinstance(a.get("result"), dict) else None
    return None if offered == p["version"] else (
        "LC-VER-001", f"The server spoke MCP {p['version']} in this scan, and answers a client that asks for it with {offered or short(a)}")


def _first(ex: Any, p: dict[str, Any]) -> Found | None:
    a, later = ex.answer(1) or {}, ex.answer(2) or {}
    return ("STATE-001", f"{p['method']} gets an error when it is the first request, and works after server/discover: "
            f"{short(a['error'])}") if "error" in a and "result" in later else None


def _bad_version(ex: Any, p: dict[str, Any]) -> Found | str | None:
    if found := _refused(ex, f"A request for the unknown version {OLD}", "VER-001", -32022):
        return found
    data = ex.answer(1)["error"].get("data")
    listed = isinstance(data, dict) and isinstance(data.get("supported"), list) and data["supported"]
    return None if listed else ("VER-001", f"The server refuses the unknown version {OLD} and does not list the versions it supports")


def _initialize(ex: Any, p: dict[str, Any]) -> Found | None:
    a = ex.answer(1)
    if a is None or ("error" in a and not any(v in json.dumps(a["error"]) for v in p["supported"])):
        return "VER-002", "An older client that sends initialize gets " + (
            f"an error that names no version: {short(a['error'])}" if a else "no answer")
    return None


def _bad_level(ex: Any, p: dict[str, Any]) -> Found | str | None:
    error = (ex.answer(1) or {}).get("error")
    if isinstance(error, dict) and error.get("code") == -32601:
        return None, f"The server declares the logging capability but does not know {p['method']}"
    return _refused(ex, "The unknown log level 'loud'", p["rule"], -32602)


def _quiet(ex: Any, p: dict[str, Any]) -> Found | str | None:
    if "result" not in (ex.answer(1) or {}):
        return "The server refused to set the log level."
    loud = next((m for _, m in ex.received() if m.get("method") == "notifications/message"
                 and (m.get("params") or {}).get("level") != "emergency"), None)
    return (None, f"The client asked for emergency messages only, and still gets others: {short(loud['params'])}") if loud else None


def _subscribe(ex: Any, p: dict[str, Any]) -> Found | None:
    a = ex.answer(1)
    return None if a and "result" in a else (None, f"The server declares resources.subscribe, and resources/subscribe for "
                                             f"{p['uri']!r} gets {short(a['error']) if a else 'no answer'}")


def _listen(ex: Any, p: dict[str, Any]) -> Found | None:
    if found := _watched(ex, {"rule": "SUB-001"}):
        return found
    if any(m.get("method") == "notifications/subscriptions/acknowledged" for _, m in ex.received()):
        return None
    a = ex.answer(STREAM)
    return None, f"The server declares {p['declared']}, and subscriptions/listen gets " + (
        short(a.get("error") or a) if a else "no acknowledgment within 0.5 s")


def _cancelled(ex: Any, p: dict[str, Any]) -> Found | str | None:
    sent = next((at for at, out, line in ex.lines if out and b"notifications/cancelled" in line), 0.0)
    at = found[0] if (found := ex.answered(SLOW)) else None
    if at is not None and at < sent:
        return f"'{p['tool']}' answered before vetto could cancel it."
    return None if at is None else ("CANCEL-003" if p["version"] == MODERN else "CANCEL-002",
                                    f"The server answers a call of '{p['tool']}' {at - sent:.1f} s after the client cancelled it")


GO = "The official Go SDK does this for every server."

PROBES = {
    "no_id": Probe("a message without an id gets no reply", "A client cannot match such a reply to anything.",
                   "messages without an id", _watched, rules=("RPC-NOTIF-001",)),
    "not_json": Probe("a line that is not JSON does not stop the server", "One broken line must not end the connection.",
                      "a line that is not JSON", breaks=True, sdk=GO),
    "unknown_method": Probe("an unknown method gets an error", "A newer client may ask for something this server does not know.",
                            "a request with an unknown method", _unknown_method),
    "early": Probe("a request before initialize does not stop the server", "Clients make mistakes, and the next client still "
                   "needs the server.", "a request before initialize", breaks=True),
    "counter_offer": Probe("an unknown protocol version gets another one", "This is how a client and a server with different "
                           "versions find a common one.", f"initialize with the version {OLD}", _counter_offer, rules=("LC-VER-002",)),
    "same_version": Probe("a supported protocol version is accepted", "A client that gets another version may give up.",
                          "initialize with a version it supports", _same_version, rules=("LC-VER-001",)),
    "first": Probe("the first request needs no other request before it", "A client may send any request first, on any connection.",
                   "a request without server/discover before it", _first),
    "bad_version": Probe("an unknown protocol version is refused", "The list of versions tells a client how to go on.",
                         f"a request for the version {OLD}", _bad_version, rules=("VER-001",), breaks=True),
    "no_capabilities": Probe("a request without the required _meta fields is refused", "Otherwise the server has to guess what "
                             "the client can do.", "a request without clientCapabilities",
                             lambda ex, p: _refused(ex, "A request without the required clientCapabilities", "META-001", -32602),
                             rules=("META-001",), breaks=True),
    "initialize": Probe("an older client learns which versions the server speaks", "It cannot find out in any other way.",
                        "initialize, which older clients send", _initialize),
    "big": Probe("a message of 3 MB does not stop the server", "Files and long texts arrive in one message.",
                 "a message of 3 MB"),
    "same_id": Probe("two requests with one id do not stop the server", "Clients make mistakes, and the next client still needs "
                     "the server.", "two requests with the same id", breaks=True),
    "cancel_unknown": Probe("the cancellation of an unknown request is ignored", "A cancellation can arrive after the answer was "
                            "sent.", "a cancellation for an unknown request", lambda ex, p: (
                                "CANCEL-001", f"The server answers the cancellation of a request it never got: {short(a)}")
                            if (a := ex.answer("vetto-never")) else None, "cancellation", ("CANCEL-001",)),
    "cancel": Probe("a cancelled request gets no answer", "The client has moved on, and the work only costs time.",
                    "a cancellation", _cancelled, "cancellation", ("CANCEL-002", "CANCEL-003")),
    "bad_level": Probe("an unknown log level is refused", "The client should learn that it set nothing.",
                       "an unknown log level", _bad_level, "logging", ("LOG-002", "LOG-003"), breaks=True),
    "quiet": Probe("the log level is respected", "A client that asked for less should get less.", "a new log level", _quiet, "logging"),
    "subscribe": Probe("a resource can be subscribed to", "The server says that it can.", "resources/subscribe", _subscribe,
                       "subscriptions"),
    "listen": Probe("a subscription is acknowledged first", "The acknowledgment says what the client will hear about.",
                    "subscriptions/listen", _listen, "subscriptions"),
    "old_jsonrpc": Probe("a message for another JSON-RPC version does not stop the server", "One broken message must not end the "
                         "connection.", 'a message with jsonrpc "1.0"', breaks=True, sdk=GO),
    "closes": Probe("the server ends when its stdin is closed", "Otherwise it runs on after the client is gone.",
                    "the end of its stdin", lambda ex, p: None if ex.closing is not None else (
                        "STDIO-004", "The server is still running 3 s after its stdin was closed")),
    "again": Probe("", "", "a request of the scan", _watched),  # for a rule that a message of the scan broke
}


def _case(name: str, script: list[Any], params: dict[str, Any] | None = None, **meta: Any) -> TestCase:
    p = PROBES[name]
    return new_case("protocol", p.title, p.why, [], [OracleRef(name="wire", params={"probe": name, **(params or {})})],
                    tags=["spec"], meta={"wire": script, "breaks": p.breaks, **({"feature": p.feature} if p.feature else {}), **meta})


# Over HTTP the raw client opens no stream but the one of its request, and some of these are about stdin. "notified" is for HTTP
STDIO_ONLY = ("no_id", "cancel", "quiet", "subscribe", "listen", "closes")
ROUGH = ("not_json", "early", "big", "same_id", "old_jsonrpc")  # not for a server of somebody else, unless the user asks for it


def wire_cases(s: Surface, slow: tuple[str, dict[str, Any], float] | None, logs: dict[str, Any] | None, *, http: bool = False,
               rough: bool = True) -> list[TestCase]:
    """slow: a read-only tool, its arguments and the seconds it took. logs: the call of a read-only tool that logs."""
    v, modern, caps = s.protocol_version, s.protocol_version == MODERN, s.capabilities
    end = {"id": END, "method": "server/discover" if modern else "ping"}
    ask = next((m for m, w in s.lists.items() if w.declared and w.complete), end["method"])
    listing: dict[str, Any] = {"id": 1, "method": ask}
    out = [_case("no_id", [{"method": "notifications/vetto"}, {"method": ask}, 1, end], {"rule": "RPC-NOTIF-001"}),
           _case("not_json", ['{"jsonrpc": "2.0", "id": 1, "method"', end]),
           _case("unknown_method", [{"id": 1, "method": "vetto/unknown"}, end])]
    if modern:
        out += [_case("first", [listing, end, {**listing, "id": 2}], {"method": ask}, greet=False),
                _case("bad_version", [{**listing, "params": {"_meta": {f"{META}protocolVersion": OLD}}}, end]),
                _case("no_capabilities", [{**listing, "params": {"_meta": {f"{META}clientCapabilities": None}}}, end]),
                _case("initialize", [json.dumps({"jsonrpc": "2.0", **hello("2025-11-25")[0], "id": 1})],
                      {"supported": s.supported_versions or [v]}, greet=False)]
    else:
        out += [_case("counter_offer", [{**hello(OLD)[0], "id": 1}, end], {"version": v}, greet=False),
                _case("same_version", [end], {"version": v}),
                _case("early", [{**listing, "id": 2}, 0.3, {**hello(v)[0], "id": 1}, 0.3, *hello(v)[1:], end], greet=False)]
    out += [_case("big", [{"id": 1, "method": "vetto/unknown", "pad": BIG}, end]),
            _case("same_id", [listing, 0, listing, end]),
            _case("cancel_unknown", [{"method": "notifications/cancelled", "params": {"requestId": "vetto-never"}}, end])]
    if slow and slow[2] >= MIN_SLOW:
        call = {"id": SLOW, "method": TOOL_CALL, "params": {"name": slow[0], "arguments": slow[1]}}
        out.append(_case("cancel", [call, 0.2, {"method": "notifications/cancelled", "params": {"requestId": SLOW}},
                                    round(slow[2] + 0.8, 1), end], {"tool": slow[0], "version": v}))
    else:
        out.append(_case("cancel", [], why_not=f"no read-only tool took {MIN_SLOW:g} s or longer, so there was nothing to cancel"))
    if "logging" in caps:
        bad = {**listing, "params": {"_meta": {f"{META}logLevel": "loud"}}} if modern else \
            {"id": 1, "method": "logging/setLevel", "params": {"level": "loud"}}
        out.append(_case("bad_level", [bad, end], {"method": bad["method"], "rule": "LOG-003" if modern else "LOG-002"}))
        if logs and not modern:
            out.append(_case("quiet", [{**bad, "params": {"level": "emergency"}},
                                       {"id": 2, "method": TOOL_CALL, "params": logs}, end]))
    subscribes = isinstance(r := caps.get("resources"), dict) and r.get("subscribe") and s.resources
    if modern:
        wants: dict[str, Any] = {f"{k}ListChanged": True for k in ("tools", "prompts", "resources")
                                 if isinstance(c := caps.get(k), dict) and c.get("listChanged")}
        wants |= {"resourceSubscriptions": [s.resources[0].id]} if subscribes else {}
        if wants:
            out.append(_case("listen", [{"id": STREAM, "method": "subscriptions/listen", "params": {"notifications": wants}}, 0.5,
                                        {"method": "notifications/cancelled", "params": {"requestId": STREAM}}, 0.3, end],
                             {"declared": ", ".join(wants)}))
        out.append(_case("closes", [end, None], grace=3.0))
    elif subscribes:
        uri = {"uri": s.resources[0].id}
        out.append(_case("subscribe", [{"id": 1, "method": "resources/subscribe", "params": uri},
                                       {"id": 2, "method": "resources/unsubscribe", "params": uri}, end], uri))
    out.append(_case("old_jsonrpc", [json.dumps({"jsonrpc": "1.0", **listing}), 0.3, end]))
    # from 2026-07-28 on a client cancels over HTTP by closing the stream
    left_out = (STDIO_ONLY + (("cancel_unknown",) if modern else ()) if http else ()) + (() if rough else ROUGH)
    return [c for c in out if (name := c.oracles[0].params["probe"]) not in left_out
            and (not (r := PROBES[name].rules) or any(applies(x, v) for x in r))]


MESSAGES = [r.id for r in RULES.values() if r.title]  # rules for every message of the scan


def _resend(request: dict[str, Any] | None, end: dict[str, Any]) -> list[Any]:
    """A script that sends the request behind a finding again, without what vetto adds by itself."""
    if request is None:
        return [end, 1]
    if request["method"] == "initialize":  # this very one, as the raw client would send it with an id of another type
        return [json.dumps(request), {"method": "notifications/initialized"}, end, 1]
    step = {k: v for k, v in request.items() if k != "jsonrpc"}
    params = dict(step.get("params") or {})
    own = {k: v for k, v in (params.pop("_meta", None) or {}).items()
           if k not in (f"{META}protocolVersion", f"{META}clientInfo") and not (k == f"{META}clientCapabilities" and not v)}
    params |= {"_meta": own} if own else {}
    step.pop("params", None)
    return [{**step, **({"params": params} if params else {})}, {**end, "id": NEXT}, 1, end]


def message_result(rule: str, watch: Watch, s: Surface, tools: list[ToolSpec], cli: str, doubt: str = "") -> CaseResult | TestCase | None:
    """What the messages of the scan say about a rule: a decided result, or, for a broken MUST, a case that sends the request
    again in a fresh server process. None: no message was about it. doubt: why that case settled nothing."""
    r, v, found = RULES[rule], s.protocol_version, watch.broken.get(rule)
    if not watch.seen[rule] or not applies(rule, v):
        return None
    end = {"id": END, "method": "server/discover" if v == MODERN else "ping"}
    why = f"vetto checked {watch.seen[rule]} message(s)."
    greet = found is None or (found.greet if found.script else (found.request or {}).get("method") != "initialize")
    meta: dict[str, Any] = {"greet": greet, **({"feature": r.feature} if r.feature else {}), **({"http": True} if watch.http else {})}
    proven = r.level == Evidence.FAIL and not capped(meta)
    after = watch.progressed if rule == "PROG-003" else None  # silence after the answer: somebody has to listen for it
    script = found.script or _resend(found.request, end) if found else _resend(after, end) if after else []
    tool = next((x["params"].get("name") for x in script if isinstance(x, dict) and x.get("method") == TOOL_CALL), None)
    if script and proven and not doubt and tool not in {t.name for t in tools if t.risk != Risk.SAFE}:
        return new_case("protocol", r.title, why, [], [OracleRef(name="wire", params={"probe": "again", "rule": rule})],
                        severity=Severity.MEDIUM, tags=["spec"], meta={"wire": script, **meta})
    once = f" (seen once: {doubt or f'{tool!r} may change data, so vetto did not call it again'})" if proven else ""
    return _result(r.title, why, "As the specification says.", found.what + once if found else None, rule=rule, version=v, oracle="wire",
                   reproduce=raw_command(cli, script, greet) if found else "", **meta)


def raw_command(cli: str, script: list[Any], greet: bool) -> str:
    """What to type to see a script play again."""
    steps = json.dumps(script, ensure_ascii=False, separators=(",", ":"))
    return f"vetto replay {cli} {shlex.quote(steps)} --raw" + ("" if greet else " --no-handshake")
