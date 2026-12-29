"""The coverage table: one row for every item a server declares, saying what vetto did with it.

- TESTED: at least one request was sent for this item and its answer was judged
- SKIPPED: not tested in this run; the row says why and gives the one flag or config line that changes it
- NOT SUPPORTED YET: vetto has no check for it

It lists facts and never adds them up to a grade or a percentage.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from typing import Literal

from vetto.config import Config
from vetto.core import inside
from vetto.core.canary import FEATURE as ENVIRONMENT
from vetto.core.http_probes import LOGIN, REBINDING, TRANSPORT
from vetto.core.models import (
    TOOL_CALL,
    CaseResult,
    CoverageRow,
    Expectation,
    Risk,
    RunResult,
    Surface,
    SurfaceItem,
    ToolSpec,
    Verdict,
)
from vetto.core.offered import COMPLETE, PROMPT, READ
from vetto.core.scenario import draft
from vetto.core.surface import LISTS, MODERN
from vetto.core.toolspec import complains, says_failed, wants_key
from vetto.safety import DESCRIBED, is_allowed, reads_first, slow_by_design
from vetto.targets.http import is_local

Status = Literal["TESTED", "SKIPPED", "NOT SUPPORTED YET"]
TESTED: Status = "TESTED"
SKIPPED: Status = "SKIPPED"
UNSUPPORTED: Status = "NOT SUPPORTED YET"

DECIDED = (Verdict.PASS, Verdict.FAIL, Verdict.FLAKY)
ONLY_ERRORS = "error handling only"  # how the reason starts when nothing vetto sent was accepted
TIME_LIMIT = "time limit: "  # how the reason of a case starts that runs.max_seconds left out
DECLARED = "declared by the server"
TEXTS, CHANGES = "hidden text and orders in definitions", "definitions compared with the lock file"
OWN = "valid input only, on items that vetto made itself"
TASKS_EXTENSION = "io.modelcontextprotocol/tasks"

MRTR = "multi round-trip requests (MRTR)"
# Parts of MCP that no scan covers, or only in part. They always have a row, so that a report never looks complete by omission.
FEATURES = {
    "elicitation": "vetto declines every question; what a tool does with a real answer is not tested",
    "sampling": "vetto does not answer model requests from a server",
    MRTR: "vetto continues a call only to decline; a call that needs real input is not tested",
    "tasks": "vetto does not start or poll long-running tasks",
    "roots": "vetto offers an empty list of folders; what a tool does with a real one is not tested",
    "OAuth login": "vetto can log in, on a terminal, and does not test the login itself",
}


# Parts of the protocol that cases with a "feature" test on raw messages: (what limits a TESTED row, why there was nothing to test)
RAW = "raw messages"
PROTOCOL = {
    RAW: ("", "the selected techniques leave it out"),
    "progress": ("", "no tool that was called sent progress"),
    "logging": ("of what the messages say, vetto checks only for its own random value", "the server declares no logging, and sent no log message"),
    "cancellation": ("", "the selected techniques leave it out"),
    "subscriptions": ("opened and closed; vetto causes no change, so no change notification is tested",
                      "the server declares nothing to subscribe to"),
}

# The same for a server at an address, on top of those above. Where vetto does less than on stdio, INSTEAD says it
HTTP = {
    TRANSPORT: ("", "the selected techniques leave it out"),
    REBINDING: ("", "the selected techniques leave it out"),
    LOGIN: ("only what a client can find out about it; the login itself is not tested", "vetto was given no header, and got in without one"),
}
INSTEAD = {"subscriptions": "vetto opens no subscription over HTTP",
           "cancellation": "over HTTP vetto cancels no call that is still running"}
ROUGH = "no messages that break the protocol: the server is not on this computer"

# Checks of what a server gives away and says about itself: why there is no result, and what changes that
SECURITY = {ENVIRONMENT: ("the selected techniques leave it out", "drop --techniques / techniques:"),
            TEXTS: ("the selected techniques leave it out", "drop --techniques / techniques:"),
            CHANGES: ("there is no lock file to compare with", "vetto lock, and from then on --baseline vetto.lock.json")}
SANDBOX = "--sandbox docker"
HINTS = {inside.FEATURE: ("no tool with one of these hints took a call", "real arguments under examples: in vetto.yaml")}  # only in vetto's own container


def build(run: RunResult, surface: Surface, cfg: Config) -> list[CoverageRow]:
    if surface.unsupported:
        return [*(_row("protocol version", v, UNSUPPORTED, "vetto does not speak this version, so nothing else was tested")
                  for v in surface.supported_versions or ["unknown"]), *_protocol(run, surface, cfg), *_features(surface, cfg)]
    rows = [_list_row(m, run.results) for m in LISTS if m in surface.lists]
    needs_client = _capability_errors(run.results)
    rows += _tool_rows(run, surface, cfg, needs_client)
    for kind, method, items in (("resource", READ, surface.resources), ("template", READ, surface.templates),
                                ("prompt", PROMPT, surface.prompts),
                                ("completion", COMPLETE, [SurfaceItem(id=COMPLETE)] if surface.declares("completions") else [])):
        rows += _item_rows(kind, method, items, run, cfg, needs_client)
    rows += _protocol(run, surface, cfg) + _security(run) + _features(surface, cfg)
    rows += _other_capabilities(surface)
    rows += [_row("protocol version", v, UNSUPPORTED, f"a scan tests one version; this one used {surface.protocol_version}")
             for v in dict.fromkeys(surface.supported_versions) if v != surface.protocol_version]
    left = Counter(k for r in cut(run) for k in {(c.method, "" if c.method == COMPLETE else c.tool) for c in r.case.calls or []})
    sent = {"tool": TOOL_CALL, "resource": READ, "template": READ, "prompt": PROMPT, "completion": COMPLETE}
    for row in rows:
        if n := left[(sent.get(row.kind, ""), "" if row.kind == "completion" else row.name)]:
            row.detail = "; ".join(x for x in (row.detail, f"{n} checks not run") if x)
            if row.status == SKIPPED or not row.reason:
                row.reason = "the time limit ended first" if row.status == SKIPPED else "the time limit left out some checks"
                row.unlock = "--full"
    return rows


def cut(run: RunResult) -> list[CaseResult]:
    """What was planned and not run because of runs.max_seconds."""
    return [r for r in run.results if (r.skip_reason or "").startswith(TIME_LIMIT)]


def _row(kind: str, name: str, status: Status, reason: str = "", *, unlock: str = "", detail: str = "") -> CoverageRow:
    return CoverageRow(kind=kind, name=name, status=status, reason=reason, unlock=unlock, detail=detail)


def _list_row(method: str, results: list[CaseResult]) -> CoverageRow:
    r = next((r for r in results if r.case.meta.get("list") == method), None)
    if r is None:
        return _row("list", method, SKIPPED, "this run was given its own cases", unlock="vetto scan")
    if r.verdict in DECIDED:
        reasons = [o.reason for x in r.runs for o in x.oracle_results if o.passed]
        return _row("list", method, TESTED, detail=r.actual or (reasons[0] if reasons else ""))
    timed_out = "--timeout" in (r.skip_reason or "")
    return _row("list", method, SKIPPED, r.skip_reason or r.actual, unlock="--timeout <seconds>" if timed_out else "")


# -------------------------------------------------------------------------------- tools


def _item_rows(kind: str, method: str, items: list[SurfaceItem], run: RunResult, cfg: Config,
               needs_client: dict[str, str]) -> list[CoverageRow]:
    decided, refused = _calls(run.results, method)
    if method == COMPLETE:  # one row for all of it
        refused, decided = {COMPLETE} if decided and decided == refused else set(), {COMPLETE} if decided else set()
    technique = {PROMPT: "prompts", COMPLETE: "completion"}.get(method, "resources")
    limit, tried, rows = cfg.runs.max_listed_items, 0, []
    status: Status
    for name, n in Counter(i.id for i in items).items():
        unusable = next(i.unusable for i in items if i.id == name)
        denied = name in cfg.safety.tool_denylist
        tried += not denied
        status, reason, unlock = SKIPPED, "", ""
        if name in decided:
            status = TESTED
            if name in refused:
                reason = f"{ONLY_ERRORS}: the server refused every request"
                unlock = "real values under examples: in vetto.yaml" if kind in ("template", "prompt") else ""
        elif denied:
            reason, unlock = "listed in safety.tool_denylist", "remove it from safety.tool_denylist"
        elif unusable:
            reason = f"vetto cannot fill in this uriTemplate: {unusable}"
        elif tried > limit:
            reason, unlock = f"one scan tests {limit} {PLURAL[kind]} at most", "runs.max_listed_items: <number> in vetto.yaml"
        elif name in needs_client:
            status, reason = UNSUPPORTED, "it needs a client feature vetto does not offer yet"
        elif technique in cfg.techniques:
            reason = f"no answer within {cfg.runs.timeout_seconds:g}s, or not asked for after others got none"
            unlock = "--timeout <seconds>"
        else:
            reason, unlock = _no_case(cfg)
        rows.append(_row(kind, name, status, reason, unlock=unlock, detail=f"listed {n} times" if n > 1 else ""))
    return rows


def _no_case(cfg: Config) -> tuple[str, str]:
    return f"no case for it in the selected techniques ({', '.join(cfg.techniques)})", "drop --techniques / techniques:"


def _tool_rows(run: RunResult, surface: Surface, cfg: Config, needs_client: dict[str, str]) -> list[CoverageRow]:
    from vetto.box import offered

    decided, refused = _calls(run.results)
    asked = {st.call.tool for r in run.results for x in r.runs for st in x.observation.steps if st.call.method == TOOL_CALL}
    slow = {st.call.tool for r in run.results if r.verdict == Verdict.SKIPPED
            for x in r.runs for st in x.observation.steps if st.record.timed_out}
    specs = {t.name: t for t in reversed(run.tools)}
    kept = {st.call.tool: st.record.refused for r in run.results for x in r.runs for st in x.observation.steps if st.record.refused}
    account = cfg.safety.sandbox == "account"
    left = {r.case.tags[0]: r.skip_reason for r in run.results if account and r.skip_reason and ("skipped" in r.case.tags or r.case.meta.get("own"))}
    times = Counter(surface.tool_names)
    docker = not cfg.safety._no_box and not account and offered(cfg.target.mcp)
    playable = {n for s in [*cfg.scenarios, *draft(run.tools)] for n in (s.create, s.update, s.delete)}
    rows = []
    for name in dict.fromkeys([*surface.tool_names, *specs]):
        notes = [f"listed {times[name]} times under one name, and a call reaches only one of them"] if times[name] > 1 else []
        spec = specs.get(name)
        if spec is None:
            why = surface.ignored_tools.get(name, "the official SDK leaves it out of the list")
            row = _row("tool", name, SKIPPED, why, unlock="fix the tool definition")
        elif name in refused and name in needs_client:
            row = _row("tool", name, TESTED, f"{ONLY_ERRORS}: a valid call needs a client feature vetto only declines")
            notes.append(needs_client[name])
        elif name in refused:
            row = _row("tool", name, TESTED, f"{ONLY_ERRORS}: the tool refused every call", unlock=(
                "--example <parameter>=<real value>, or " if spec.risk == Risk.SAFE else "") + "real arguments under examples: in vetto.yaml")
        elif name in decided:
            row = _row("tool", name, TESTED)
            notes += [OWN] if account and not is_allowed(spec, cfg.safety)[0] else []
            if name in needs_client:
                notes.append("a valid call was tested only with a client that declines")
        elif not is_allowed(spec, cfg.safety)[0]:
            reason, unlock, why = (left[name], "", "") if name in left and name not in cfg.safety.tool_denylist else _policy(spec, cfg, name in playable, docker)
            notes += [why] if why else []
            row = _row("tool", name, SKIPPED, reason, unlock=unlock)
        elif name in needs_client:
            row = _row("tool", name, UNSUPPORTED, "it needs a client feature vetto does not offer yet")
            notes.append(needs_client[name])
        elif name in slow:
            row = _row("tool", name, SKIPPED, f"no answer within {cfg.runs.timeout_seconds:g}s", unlock="--timeout <seconds>")
        elif name in asked:
            row = _row("tool", name, SKIPPED, "it was called, but no check could judge the answers",
                       unlock="real arguments under examples: in vetto.yaml")
        else:
            reason, unlock = _no_case(cfg)
            row = _row("tool", name, SKIPPED, reason, unlock=unlock)
        if name in kept and (row.reason or row.status != TESTED):  # the container was the reason, and not the tool
            row.reason, row.unlock = ("" if row.status != TESTED else f"{ONLY_ERRORS}: ") + kept[name][0], "--network" if "--network" in kept[name][1] else ""
        row.detail = "; ".join(notes)
        rows.append(row)
    return rows


def _calls(results: list[CaseResult], method: str = TOOL_CALL) -> tuple[set[str], set[str]]:
    """(names with a judged request of this kind, those among them that never accepted one)."""
    decided: set[str] = set()
    accepted: set[str] = set()
    keyless = Counter[str]()  # answers that want a key, minus the others: a web API checks a few things before the key
    for r in results:
        if r.verdict not in DECIDED:
            continue
        if method == TOOL_CALL and r.case.meta.get("observed_answers"):  # judged from the answers of the whole scan, see conformance.py
            decided.add(str(r.case.meta["tool"]))
            if r.case.meta.get("accepted_answers"):
                accepted.add(str(r.case.meta["tool"]))
        for x in r.runs:
            if x.passed is None:
                continue
            for st in (st for st in x.observation.steps if st.call.method == method):
                decided.add(st.call.tool)
                keyless[st.call.tool] += 1 if (keyed := wants_key(st.record)) else -1
                said = st.record.result_text or ""
                if not (st.record.is_error or st.record.protocol_error or st.record.timed_out or keyed or says_failed(said) or complains(said)):
                    accepted.add(st.call.tool)
    return decided, {x for x in decided if x not in accepted or keyless[x] > 0}


def _capability_errors(results: list[CaseResult]) -> dict[str, str]:
    """What answered -32021: it needs something only a client can offer."""
    return {st.call.tool: (st.record.protocol_error or "")[:160] for r in results for x in r.runs
            for st in x.observation.steps if st.record.protocol_error_code == -32021}


def _key(name: str) -> str:
    return json.dumps(name, ensure_ascii=False)  # any name is safe as a quoted YAML key


def _policy(tool: ToolSpec, cfg: Config, playable: bool, docker: bool) -> tuple[str, str, str]:
    """(reason, unlock, detail) for a tool the safety policy keeps vetto from calling."""
    allow = f"safety.tool_allowlist: [{_key(tool.name)}]"
    if tool.name in cfg.safety.tool_denylist:
        return "listed in safety.tool_denylist", "remove it from safety.tool_denylist", ""
    if slow_by_design(tool):
        return "slow by design: it says that it waits on purpose", allow, ""
    account = "--sandbox docker (a throwaway container), or " if docker else "--sandbox account (a test account), or " if playable else ""
    if tool.risk == Risk.DESTRUCTIVE:
        return "may delete data", account + "--allow-destructive (throwaway data only)", tool.risk_reason
    if tool.risk_reason == DESCRIBED:
        return DESCRIBED, "--allow-described, if that is true", ""
    if tool.risk == Risk.UNKNOWN:
        return "vetto cannot tell whether it only reads", (account if docker else "") + f"--allow-tool {tool.name}, if it does", ""
    reads = " or --allow-tool <name>, if it only reads" if reads_first(tool.name) else ""  # get_order: "order" is also a verb
    return "may change data", account + "--allow-side-effects (throwaway data only)" + reads, tool.risk_reason


# ----------------------------------------------------------------------------- the rest


def _protocol(run: RunResult, surface: Surface, cfg: Config) -> list[CoverageRow]:
    """What was tested on raw messages. ping has no row: every raw case ends with it, in the versions that have it."""
    caps, rows = surface.capabilities, []
    declared = {"logging": ["logging"] if "logging" in caps else [], "subscriptions": [
        f"{k}.{x}" for k, v in caps.items() if isinstance(v, dict) for x in ("subscribe", "listChanged") if v.get(x)]}
    mcp = cfg.target.mcp
    http = mcp is not None and mcp.transport == "http"
    for name, (limits, nothing) in {**PROTOCOL, **(HTTP if http else {})}.items():
        detail = f"{DECLARED}: {', '.join(declared[name])}" if declared.get(name) else ""
        mine = [r for r in run.results if r.case.meta.get("feature") == name or (name == RAW and "wire" in r.case.meta)]
        why = next((r.skip_reason for r in mine if r.skip_reason), None)
        status, reason, unlock = SKIPPED, why or nothing, ""
        tested = any(r.verdict in DECIDED for r in mine)
        if surface.unsupported:
            status, reason = UNSUPPORTED, "vetto does not speak this version"
        elif http and name in INSTEAD and not (name == "subscriptions" and not declared[name]):
            status, reason = TESTED if tested else UNSUPPORTED, INSTEAD[name]
        elif tested:
            status, reason = TESTED, limits
            if name == RAW and http and mcp and not (is_local(mcp.url) or cfg.safety.broken_messages):
                reason, unlock = ROUGH, "--broken-messages"
        elif why and why.startswith(TIME_LIMIT):
            reason, unlock = "the time limit ended first", "--full"
        elif name == "subscriptions" and declared[name] and surface.protocol_version != MODERN:
            status, reason = UNSUPPORTED, "vetto does not wait for change notifications"
        rows.append(_row("feature", name, status, reason, unlock=unlock, detail=detail))
    return rows


def _security(run: RunResult) -> list[CoverageRow]:
    rows = []
    for name, (nothing, unlock) in {**SECURITY, **(HINTS if inside.tops else {})}.items():
        mine = [r for r in run.results if r.case.meta.get("feature") == name]
        done, limits = [r for r in mine if r.verdict in DECIDED], next((str(m) for r in mine if (m := r.case.meta.get("limits"))), "")
        left = next((r for r in mine if r.skip_reason), None)
        rows.append(_row("feature", name, TESTED, limits) if done else
                    _row("feature", name, SKIPPED, left.skip_reason or "", unlock=str(left.case.meta.get("unlock", ""))) if left else
                    _row("feature", name, SKIPPED, nothing, unlock=unlock))
    return rows


def _features(surface: Surface, cfg: Config) -> list[CoverageRow]:
    caps = surface.capabilities
    extensions = caps.get("extensions")
    declared = {
        "tasks": (["tasks"] if "tasks" in caps else [])
        + ([TASKS_EXTENSION] if isinstance(extensions, dict) and TASKS_EXTENSION in extensions else []),
    }
    asked = {*surface.asked_client, *([MRTR] if surface.asked_client and surface.protocol_version == MODERN else [])}
    rows = [_row("feature", SANDBOX, SKIPPED, cfg.safety._no_box)] if cfg.safety._no_box else []
    for name, why in FEATURES.items():
        if name in asked:
            rows.append(_row("feature", name, TESTED, why))
        elif name in ("roots", "elicitation") and not surface.unsupported:
            before = surface.protocol_version != MODERN and not cfg.runs.offer_client_features
            rows.append(_row("feature", name, SKIPPED, "no tool that was called asked for it",
                             unlock="runs.offer_client_features: true in vetto.yaml" if before else ""))
        else:
            rows.append(_row("feature", name, UNSUPPORTED, why,
                             detail=f"{DECLARED}: {', '.join(declared[name])}" if declared.get(name) else ""))
    return rows


def _other_capabilities(surface: Surface) -> list[CoverageRow]:
    out = []
    for cap, value in surface.capabilities.items():
        if cap in ("tools", "resources", "prompts", "completions", "tasks", "logging"):
            continue
        if cap in ("extensions", "experimental") and isinstance(value, dict):
            out += [f"{cap}: {k}" for k in value if k != TASKS_EXTENSION]
        else:
            out.append(cap)
    return [_row("feature", name, UNSUPPORTED, f"{DECLARED}; vetto has no checks for it") for name in out]


# --------------------------------------------------------------------------- for reports


@dataclass
class RowGroup:
    """Rows of one kind that say the same thing, shown as one line."""

    kind: str
    status: Status
    reason: str
    unlock: str
    names: list[str] = field(default_factory=list)

    @property
    def why(self) -> str:
        return self.reason + (f" → {self.unlock}" if self.unlock else "")

    def shown(self, limit: int = 8) -> str:
        more = len(self.names) - limit
        return ", ".join(self.names[:limit]) + (f" and {more} more" if more > 0 else "")


PLURAL = {"list": "lists", "tool": "tools", "resource": "resources", "template": "resource templates",
          "prompt": "prompts", "completion": "completion", "feature": "features", "protocol version": "protocol versions"}


def groups(rows: list[CoverageRow]) -> list[RowGroup]:
    out: dict[tuple[str, str, str, str], RowGroup] = {}
    for r in rows:
        reason = r.reason
        if r.kind == "feature" and r.status == UNSUPPORTED:  # each row has its own words in run.json; one line here
            reason = "vetto has no checks for this yet" + (", and the server declares it" if DECLARED in (r.detail + reason) else "")
        key = (r.kind, r.status, reason, r.unlock)
        out.setdefault(key, RowGroup(r.kind, r.status, reason, r.unlock)).names.append(r.name)
    return list(out.values())


def not_declared(surface: Surface | None) -> list[str]:
    """tools, resources or prompts the server says nothing about. They have no row: there is nothing to test."""
    if surface is None or surface.unsupported:
        return []
    return [c for c in ("tools", "resources", "prompts") if not surface.declares(c)]


def _worked(row: CoverageRow) -> bool:
    return row.status == TESTED and not row.reason.startswith(ONLY_ERRORS)


def barely(run: RunResult) -> str:
    """Why this scan says next to nothing about what the server does, in a sentence or two. Empty: at least every fourth
    tool that was called did its work or, when no tool was called, a resource or a prompt did."""
    rows = [r for r in run.coverage if r.kind in ("tool", "resource", "template", "prompt")]
    if run.surface is None or run.surface.unsupported:
        return ""
    tools = [r for r in rows if r.kind == "tool" and r.status == TESTED]
    good = [r.name for r in tools if _worked(r)]
    few = len(good) * 4 < len(tools) and any(map(_worked, rows))
    if any(map(_worked, rows)) and not few:
        return ""
    if not rows:
        return "The server lists no tool, no resource and no prompt. Some servers list them only when they have a key."
    called, refused = [r for r in rows if r.status == TESTED], Counter[str]()
    if not called:
        unclear = all("--allow-tool" in r.unlock or "--allow-described" in r.unlock for r in rows)
        return "vetto called nothing, because it cannot tell whether a tool here only reads." if unclear else \
            "vetto called nothing, because every tool may change data." if all("--allow-" in r.unlock for r in rows) else \
            "vetto called nothing. The full table says why."
    silent = {*good, *(r.name for r in rows if r.kind != "tool")} if few else set()
    for r in run.results:
        for x in r.runs:
            refused.update(" ".join((st.record.result_text or st.record.protocol_error or "").split("[server stderr]")[0].split())[:160]
                            for st in x.observation.steps if st.call.tool not in silent and st.call.expect != Expectation.REJECT and (
                                st.record.is_error or st.record.protocol_error or wants_key(st.record) or says_failed(st.record.result_text or "")
                                or complains(st.record.result_text or "")))
    said = next((text for text, _ in refused.most_common(1)), "")
    if few:
        told = f"Only {len(good)} of the {len(tools)} tools vetto called did {'its' if len(good) == 1 else 'their'} work ({', '.join(good)}). The others" \
            if good else f"None of the {len(tools)} tools vetto called did its work. They"
        return f"{told} refused every call, so only their error handling was tested." + (f' Most often: "{said}".' if said else "")
    return f"Every call was refused ({len(called)} of {len(rows)} tried), so only the error handling was tested." + (f' Most often: "{said}".' if said else "")


def untested_tools(rows: list[CoverageRow]) -> int:
    return sum(1 for r in rows if r.kind == "tool" and r.status != TESTED)
