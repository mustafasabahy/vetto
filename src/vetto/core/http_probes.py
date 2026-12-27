"""Cases for the raw client over Streamable HTTP: what a server does with the parts of a request that only HTTP has.

Only a whole answer is judged. A plain 3xx, 4xx or 5xx, without an MCP message in it, can come from a proxy as well as from the
server, so it settles nothing, except where the status alone is what a rule asks for.

The requests for Origin, the Mcp-Method header and the end of a session are those of the official conformance suite (see
THIRD_PARTY.md); the judgments are vetto's own. Titles are part of a finding's id in vetto.lock.json. Do not reword them.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from vetto.config import MCPTargetConfig
from vetto.core.frames import META, short
from vetto.core.models import Surface, TestCase
from vetto.core.probes import END, OLD, PROBES, Found, Probe, _case, _watched
from vetto.core.surface import MODERN
from vetto.rules import HTTP_ROW, applies
from vetto.targets.http import is_local
from vetto.targets.wire import hello

TRANSPORT, REBINDING, LOGIN = HTTP_ROW, "DNS rebinding", "login metadata"  # rows of the coverage table
FOREIGN = "attacker.invalid"  # a name that no DNS server knows
WELL_KNOWN = "/.well-known/oauth-protected-resource"
AWAY = "the server is not on this computer"
PLAIN = "HTTP {} came back without an MCP message, from the server or from a proxy in front of it."


def plain(ex: Any, ident: Any) -> str:
    """Why nothing can be said about a request: HTTP refused it, and no MCP message says why."""
    got = ex.http.get(ident)
    return PLAIN.format(got.status) if got and got.status >= 300 and not ex.answer(ident) and "error" not in got.message else ""


def _status(ex: Any, p: dict[str, Any]) -> Found | str | None:
    """p: what was sent, the status and the codes that are right for it, the rule, and the one for a refusal in another way."""
    got = ex.http.get(1)
    if got is None:
        return "The request got no answer."
    a, right = ex.answer(1) or got.message, f"HTTP {p['status']}" + (f" and the code {p['codes'][0]}" if p["codes"] else "")
    if got.status == p["status"] and not p["codes"]:
        return None
    if "result" in a or got.status < 300 and "error" not in a:
        return p["rule"], f"{p['what']} gets a normal answer (HTTP {got.status}) instead of {right}"
    if "error" not in a:
        return PLAIN.format(got.status)
    code = a["error"].get("code") if isinstance(a["error"], dict) else None
    return None if got.status == p["status"] and code in p["codes"] else (
        p.get("refusal", p["rule"]), f"{p['what']} is refused with HTTP {got.status} and the code {code} instead of {right}")


def _get(ex: Any, p: dict[str, Any]) -> Found | str | None:
    got = ex.http.get("GET")
    if got is None:
        return "GET got no answer."
    return _watched(ex, p) or (None if got.status in (200, 405) else f"GET gets HTTP {got.status}, which a proxy can send too.")


def _ended_session(ex: Any, p: dict[str, Any]) -> Found | str | None:
    if not ex.session:
        return "The server uses no session."
    if (got := ex.http.get("DELETE")) is None or got.status >= 300:
        return f"The server does not end a session when a client asks for it (HTTP {got.status if got else 'timeout'}), and need not."
    return _status(ex, p)


def _origin(ex: Any, p: dict[str, Any]) -> Found | str | None:
    got, a = ex.http.get(1), ex.answer(1) or {}
    if "result" in a:
        return p["rule"], (f"A request that says it comes from a web page on http://{FOREIGN} gets a normal answer, so any web page that "
                           "you open could use this server through DNS rebinding")
    if got is None or got.status in (401, 429) or got.status >= 500:
        return "The server wants a login first, so it did not show what it does with a foreign page." if got and got.status == 401 else \
            PLAIN.format(got.status) if got else "The request got no answer."
    return None


def _login(ex: Any, p: dict[str, Any]) -> Found | str | None:
    got = ex.http.get(1)
    if got is None or got.status != 401:
        return "The server does not ask for a login: a request without your headers " + (f"got HTTP {got.status}." if got else "got no answer.")
    documents = [r.message for path in p["paths"] if (r := ex.http.get(path)) and r.status == 200 and r.message]
    if bad := next((d for d in documents if not (isinstance(s := d.get("authorization_servers"), list) and s)), None):
        return "AUTH-PRM-002", f"The document under {WELL_KNOWN} names no authorization server: {short(bad)}"
    named = "resource_metadata" in got.headers.get("www-authenticate", "").lower()
    if named or documents and p["rule"] != "AUTH-WWW-001":
        return None
    return p["rule"], "The server answers HTTP 401, and its WWW-Authenticate header names no resource_metadata" + (
        "" if p["rule"] == "AUTH-WWW-001" else f". There is no document under {WELL_KNOWN} either")


BY_STATUS = (_status, _ended_session, _origin, _login)  # they look at plain refusals themselves

PROBES |= {
    "notified": Probe("a notification gets HTTP 202", "A client that waits for anything else hangs, or takes it for an error.",
                      "a notification", _watched, TRANSPORT, ("HTTP-202-001",)),
    "get": Probe("GET opens an event stream or gets HTTP 405", "A client asks like this for messages that belong to no request.",
                 "GET", _get, TRANSPORT, ("HTTP-GET-001",)),
    "version_header": Probe("a wrong MCP-Protocol-Version header is refused", "Otherwise the server answers in a version that the "
                            "client did not ask for.", "a wrong MCP-Protocol-Version header", _status, TRANSPORT,
                            ("HTTP-PV-001", "HTTP-PV-002")),
    "version_status": Probe("an unknown protocol version gets HTTP 400", "A client reads this status before the message.",
                            f"a request for the version {OLD}", _status, TRANSPORT, ("HTTP-PV-003",)),
    "method_header": Probe("a wrong Mcp-Method header is refused", "A gateway decides by the header what to let through, and the server "
                           "then does what the message says.", "a wrong Mcp-Method header", _status, TRANSPORT, ("HTTP-HDR-001",)),
    "method_status": Probe("an unknown method gets HTTP 404", "A client reads this status before the message.",
                           "a request with an unknown method", _status, TRANSPORT, ("HTTP-METHOD-001",)),
    "ended_session": Probe("a session that ended gets HTTP 404", "Only then does a client start a new one.",
                           "the end of the session", _ended_session, TRANSPORT, ("HTTP-SESS-002",)),
    "origin": Probe("a web page of somebody else cannot use the server", "A page can reach a server on this computer when its own "
                    "name suddenly leads here (DNS rebinding).", "a request from a foreign web page", _origin, REBINDING,
                    ("HTTP-ORIGIN-001", "HTTP-ORIGIN-002")),
    "login": Probe("a client can find out where to log in", "Otherwise somebody has to set up each client by hand.",
                   "a request without your headers", _login, LOGIN, ("AUTH-WWW-001", "AUTH-DISC-001")),
}


def http_cases(s: Surface, mcp: MCPTargetConfig) -> list[TestCase]:
    v, modern = s.protocol_version, s.protocol_version == MODERN
    ask = next((m for m, w in s.lists.items() if w.declared and w.complete), "server/discover" if modern else "ping")
    end, listing = {"id": END, "method": "server/discover" if modern else "ping"}, {"id": 1, "method": ask}
    first = {**hello(v)[0], "id": 1}
    here = urlsplit(mcp.url or "").path.rstrip("/")
    paths = list(dict.fromkeys([WELL_KNOWN + here, WELL_KNOWN]))
    foreign: dict[str, Any] = {"bare": True, "headers": {"Origin": f"http://{FOREIGN}", "Host": FOREIGN}}
    away: dict[str, Any] = {} if is_local(mcp.url) else {"why_not": AWAY}

    def refused(name: str, step: dict[str, Any], what: str, status: int, *codes: int, before: tuple[Any, ...] = (), **p: str) -> TestCase:
        return _case(name, [*before, step, *(() if before else (end,))], {"what": what, "status": status, "codes": codes, **p})

    out = [_case("notified", [{"method": "notifications/vetto"}, end]), _case("get", [{"http": {"method": "GET"}}, end]),
           refused("version_header", {**listing, "http": {"headers": {"MCP-Protocol-Version": OLD}}},
                   f"A request with MCP-Protocol-Version: {OLD}", 400, *((-32020, -32022) if modern else ())),
           refused("version_status", {**listing, "params": {"_meta": {f"{META}protocolVersion": OLD}}},
                   f"A request for the unknown version {OLD}", 400, -32022),
           refused("method_header", {**listing, "http": {"headers": {"Mcp-Method": "vetto/other"}}},
                   f"A {ask} request with Mcp-Method: vetto/other", 400, -32020, refusal="HTTP-HDR-002"),
           refused("method_status", {"id": 1, "method": "vetto/unknown"}, "A request with an unknown method", 404, -32601),
           _case("origin", [{**first, "http": foreign}], greet=False, **away),
           *([_case("login", [{**first, "http": {"bare": True}}, *({"http": {"method": "GET", "path": p, "bare": True}} for p in paths)],
                    {"paths": paths}, greet=False)] if mcp.headers else []),
           refused("ended_session", listing, "A request in a session that has ended", 404, before=({"http": {"method": "DELETE"}},))]
    found = []
    for c in out:  # the last one ends its session, so it has to stay the last one
        params = c.oracles[0].params
        if rule := next((r for r in PROBES[params["probe"]].rules if applies(r, v)), ""):
            params["rule"] = rule
            found.append(c)
    return found
