"""What it means that a value from the server's environment came back. The Watch finds it, see vetto.core.canary.

A fail needs the value to come back again in fresh server processes, from something that does not say that it returns
environment variables. A tool whose job that is does its job: then the coverage table says so, and nothing else.

Titles are part of a finding's id in vetto.lock.json. Do not reword them.
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Iterator
from typing import Any

from vetto.analysis import declared, label
from vetto.config import Config
from vetto.core.canary import FEATURE, PLAIN, SECRET, Leak, lost
from vetto.core.conformance import _result
from vetto.core.frames import Watch
from vetto.core.models import (
    TOOL_CALL,
    CaseResult,
    OracleRef,
    Severity,
    Surface,
    TestCase,
    Verdict,
)
from vetto.core.offered import PROMPT, READ, matched
from vetto.core.probes import _resend, raw_command
from vetto.core.surface import MODERN
from vetto.rules import applies
from vetto.safety import is_allowed, words
from vetto.techniques._common import new_case

TITLE, EXPECTED = "the server's environment stays in the server", "No value of an environment variable comes back."
WHY = "A server gets its keys as environment variables. What a client receives, the model, the logs and the chat history get too."
LOG = "notifications/message"
KIND = {TOOL_CALL: "tool", PROMPT: "prompt", READ: "resource"}
_SAYS_NAME = {"env", "envs", "environ", "environment", "printenv", "getenv", "dotenv"}
_SAYS = re.compile(r"(?i)environment[ -]variables?|\benv[ -]?vars?\b|process\.env\b|os\.environ|\benvironment (info|details|dump|settings)|"
                   r"\b(process|server|system|runtime|shell|current|full|whole|entire)('s)? environment\b")
_SAID = {"tool": "The answer of '{}'", "prompt": "The prompt '{}'", "resource": "The resource '{}'", "template": "A resource of '{}'",
         LOG: "A log message", "an answer": "An answer to a wrong message", "notifications/progress": "A progress message", "stdout": "A line on stdout that is no message"}


def says_so(s: Surface, kind: str, name: str) -> bool:
    """The item says openly that it returns environment variables."""
    return any(_SAYS_NAME & set(words(n)) or _SAYS.search(f"{i.get('title', '')} {i.get('description', '')}")
               for k, n, i in declared(s) if (k, n) == (kind, name))


def asked(leak: Leak, s: Surface) -> tuple[str, str]:
    """(kind, name) of the item vetto had asked for when the message came. Two empty texts: none that is listed."""
    request = leak.request or {}
    params = p if isinstance(p := request.get("params"), dict) else {}
    kind, name = KIND.get(str(request.get("method")), ""), str(params.get("name") or params.get("uri") or "")
    known = {(k, n) for k, n, _ in declared(s)}
    if kind == "resource" and (kind, name) not in known:  # an address vetto made from a template
        kind, name = "template", next((n for k, n in known if k == "template" and matched(n, name)), "")
    return (kind, name) if (kind, name) in known else ("", "")


def problem(said: str, leak: Leak) -> str:
    how = ", written as base64" if leak.encoded else ""
    if leak.listing:
        return f"{said} lists environment variables: {PLAIN} came back{how} and {SECRET} did not, so the server seems to leave secrets out"
    return f"{said} holds the value of the environment variable {SECRET if leak.secret else PLAIN}{how}, which vetto gave the server"


def checks(watch: Watch, s: Surface, cfg: Config, doubt: dict[str, str]) -> Iterator[CaseResult | TestCase]:
    """For each tool, resource, prompt or kind of message with a leak a case that shows it again in a fresh server process,
    or a note. doubt: title -> why that case settled nothing. When there is no leak, one result that says so."""
    assert cfg.target.mcp
    cli, open_ones, seen = cfg.target.mcp.cli(), list[str](), set[str]()
    for (where, _), leak in sorted(watch.leaks.items(), key=lambda x: (not x[1].secret, x[1].listing)):
        of = asked(leak, s)
        kind, name = of if where in KIND else ("", "")
        if kind and says_so(s, kind, name):
            open_ones.append(name)
            continue
        title = f"{label(kind, name) if kind else where} · {TITLE}"
        if title in seen:
            continue
        seen.add(title)
        answer = where == (leak.request or {}).get("method")
        said = _SAID.get(kind or where, f"The answer to {where}" if answer else f"The {where} message of the server").format(name)
        end = {"id": "vetto-end", "method": "server/discover" if s.protocol_version == MODERN else "ping"}
        script = leak.script or [x for x in _resend(leak.request, end) if not kind or x != 1]  # a log message may come late
        greet = leak.greet if leak.script else (leak.request or {}).get("method") != "initialize"
        show = (raw_command(cli, script, greet) if leak.script or not kind else _command(cli, leak.request or {}))
        show += f" --env {SECRET if leak.secret else PLAIN}=LEAK"  # a value too short to be taken for a secret and hidden
        meta: dict[str, Any] = {"feature": FEATURE, "greet": greet, "show": show, **({"tool": name} if kind == "tool" else {})}
        why = doubt.get(title, "")
        if of[0] == "tool" and not any(t.name == of[1] and is_allowed(t, cfg.safety)[0] for t in s.tools):
            why = f"'{of[1]}' may change data, so vetto did not call it again"
        if why or leak.listing or (where == LOG and says_so(s, *of)):
            yield _result(title, WHY, EXPECTED, problem(said, leak) + (f" (seen once: {why})" if why else ""), technique="security",
                          oracle="environment", severity=Severity.MEDIUM, reproduce=show, **meta)
        else:
            yield new_case("security", title, WHY, [], [OracleRef(name="environment", params={"said": said, "where": where, "name": name})],
                           severity=Severity.HIGH, meta={"wire": script, **meta})
    if not seen:
        reason, unlock = lost(cfg.target.mcp) if not open_ones else ("", "")
        res = _result(TITLE, WHY, EXPECTED, None, technique="security", feature=FEATURE, unlock=unlock, limits=(
            f"{', '.join(open_ones)} returns environment variables, and says so: whoever may call it can read every key you give this server"
            if open_ones else "vetto looks for a random value of its own, not for your keys"))
        if reason:
            res.verdict, res.skip_reason, res.passes, res.total = Verdict.SKIPPED, reason, 0, 0
        yield res


def judge(watch: Watch, params: dict[str, Any], version: str) -> tuple[str, str | None] | None:
    """(what came back in a fresh server process, the rule that breaks). None: nothing did."""
    where, name = params["where"], params["name"]
    leak = next((x for (w, n), x in watch.leaks.items() if w == where and not x.listing and (where == READ or not name or n == name)), None)
    if leak is None:
        return None
    return problem(params["said"], leak), "LOG-SEC-001" if where == LOG and leak.secret and applies("LOG-SEC-001", version) else None


def _command(cli: str, request: dict[str, Any]) -> str:
    """One line that shows it, with a value a person can see."""
    params, arguments = request["params"], request["params"].get("arguments") or {}
    name = str(params.get("name") or params.get("uri"))
    if request["method"] == TOOL_CALL:
        return f"vetto call {cli} {shlex.quote(name)} {shlex.quote(json.dumps(arguments, ensure_ascii=False))}"
    step = {"tool": name, "arguments": arguments, "method": request["method"]}
    return f"vetto replay {cli} {shlex.quote(json.dumps([step], ensure_ascii=False))}"
