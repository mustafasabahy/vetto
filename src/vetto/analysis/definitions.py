"""What a server says about itself, as hashes in the lock file, and what changed since then.

A person looks at a server once and trusts it. If it later describes the same tool in another way, nobody notices: a "rug
pull". ``vetto lock`` writes one hash for every field of every definition, so that a later scan or ``vetto diff`` can say
which field is new. Text that changes by itself is no change: dates, times, time zones and folders are left out of a hash,
because they differ from day to day or from your computer to the one of your CI. A field that differs between two fresh
server processes is marked as one that varies.

Titles are part of a finding's id in vetto.lock.json. Do not reword them.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vetto.analysis import INSTRUCTIONS, KINDS, declared, label
from vetto.config import Config, Redactor
from vetto.core.conformance import _result
from vetto.core.coverage import CHANGES
from vetto.core.models import CaseResult, Evidence, Severity, Surface
from vetto.start import printable

Definitions = dict[str, dict[str, dict[str, str | None]]]  # kind -> name or uri -> field -> hash. None: it varies by itself
TITLE, NAMES = "the definition is as it was in the lock file", {"resource": "uri", "template": "uriTemplate"}
WHY = "A person read this server's definitions once. A model follows what they say now."
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
_WHEN = re.compile(
    rf"(?i)\b(?:(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*,? )?(?:\d{{4}}-\d\d-\d\d|\d{{1,2}}[./]\d{{1,2}}[./]\d{{4}}|{_MONTH} \d{{1,2}},? \d{{4}}"
    rf"|\d{{1,2}}\.? {_MONTH} \d{{4}}|{_MONTH} +\d{{1,2}}(?= \d\d:\d\d))|\b\d{{1,2}}:\d\d(?::\d\d(?:\.\d+)?)?(?: ?[ap]m\b)?(?:Z|[+-]\d\d:?\d\d)?|\b1[6-9]\d{{8}}(?:\d{{3}})?\b"
    r"|\b(?-i:Africa|America|Antarctica|Arctic|Asia|Atlantic|Australia|Europe|Indian|Pacific|Etc)/\w+(?:/\w+)?|\bUTC\b")
_WHERE = re.compile(r"/(?:Users|home)/[\w.-]+|/root\b|(?:/private)?/tmp\b|(?:/private)?/var/folders/\w+/\w+/T\b")  # also when a text names them as an example


def _folders(cfg: Config) -> list[str]:
    mcp = cfg.target.mcp
    known = [os.getcwd(), mcp.cwd if mcp and mcp.cwd else "", str(Path.home()), tempfile.gettempdir()]
    known += [os.path.dirname(w) for w in (mcp.argv() if mcp and mcp.command else []) if os.path.isabs(w)]
    every = {f for k in known if k for p in (k, os.path.realpath(k)) for f in (p, json.dumps(p)[1:-1]) if len(p) > 3}
    return sorted(every, key=len, reverse=True)


def _ordered(value: Any) -> Any:
    """The order of a set of plain values means nothing, and Python changes it from process to process."""
    if isinstance(value, dict):
        return {k: _ordered(v) for k, v in value.items()}
    if isinstance(value, list):
        return sorted(value, key=json.dumps) if all(isinstance(v, (str, int, float)) for v in value) else [_ordered(v) for v in value]
    return value


def _parts(item: dict[str, Any], own: str) -> dict[str, Any]:
    """What gets a hash of its own: every field, and every parameter in a schema."""
    out: dict[str, Any] = {}
    for k, v in item.items():
        if k in ("inputSchema", "outputSchema") and isinstance(v, dict) and isinstance(v.get("properties"), dict):
            out |= {f"{k}.{name}": field for name, field in v["properties"].items()}
            v = {a: b for a, b in v.items() if a != "properties"}
        if k != own:
            out[k] = v
    return out


def hashes(s: Surface, cfg: Config) -> Definitions:
    """A kind whose list did not come to its end is left out: what is missing there is not gone."""
    folders, hide = _folders(cfg), Redactor.from_config(cfg)
    planted = cfg.target.mcp._canary if cfg.target.mcp else {}

    def digest(value: Any) -> str:
        text = hide.text(json.dumps(_ordered(value), sort_keys=True, ensure_ascii=False))  # a key differs from computer to computer
        for known in (*planted.values(), *folders):
            text = text.replace(known, "")
        return hashlib.sha256(_WHEN.sub("", _WHERE.sub("", text)).encode("utf-8", "surrogatepass")).hexdigest()[:16]

    out: Definitions = {kind: {} for m, kind in [*KINDS.items(), ("", "server")] if m not in s.lists or s.lists[m].complete}
    for kind, name, item in declared(s):
        if kind in out:
            fields = {k: digest(v) for k, v in _parts(item, NAMES.get(kind, "name")).items()}
            # a secret in an address stays out of a file that people commit. The same name twice counts as one item
            before = out[kind].setdefault(hide.text(name), {})
            before.update({k: v for k, v in fields.items() if k not in before})
    return out


def both(a: Definitions, b: Definitions) -> Definitions:
    """What two fresh server processes agree on. The rest varies: a field, or as "*" the whole item."""
    out: Definitions = {}
    for kind in (k for k in a if k in b):
        one, two = a[kind], b[kind]
        out[kind] = {n: {"*": None} if n not in one or n not in two else
                     {f: one[n].get(f) if one[n].get(f) == two[n].get(f) else None for f in sorted(one[n].keys() | two[n].keys())}
                     for n in sorted(one.keys() | two.keys())}
    return out


@dataclass(frozen=True)
class Change:
    kind: str
    name: str
    how: str  # new, gone, changed
    fields: tuple[tuple[str, str], ...] = ()  # (field, "new", "gone" or "now")


def compare(old: Definitions, new: Definitions) -> list[Change]:
    out = []
    for kind in (k for k in [*KINDS.values(), "server"] if k in old and k in new):
        for name in sorted(old[kind].keys() | new[kind].keys()):
            was, now = old[kind].get(name), new[kind].get(name)
            if "*" in (was or {}) or "*" in (now or {}):
                continue
            if was is None or now is None:
                out.append(Change(kind, name, "new" if was is None else "gone"))
            elif fields := tuple((f, "new" if f not in was else "gone" if f not in now else "now") for f in sorted(was.keys() | now.keys())
                                 if was.get(f) != now.get(f) and not any(f in x and x[f] is None for x in (was, now))):
                out.append(Change(kind, name, "changed", fields))
    return out


def varying(d: Definitions) -> list[str]:
    return [label(kind, n) for kind, items in d.items() for n, fields in items.items() if None in fields.values()]


def results(changes: list[Change], new: Definitions, s: Surface, cfg: Config) -> list[CaseResult]:
    """A finding for each change. A list of resources often follows the data behind it, so what is new or gone there is one."""
    assert cfg.target.mcp
    level = Evidence.FAIL if cfg.report.fail_on_change else Evidence.NOTE
    path = "" if cfg.report.baseline == "vetto.lock.json" else f" --baseline {shlex.quote(str(cfg.report.baseline))}"
    items = {(k, n): i for k, n, i in reversed(list(declared(s)))}
    hide, out = Redactor.from_config(cfg), []

    def add(title: str, said: str, severity: Severity, tool: str | None = None) -> None:
        severity = Severity.HIGH if cfg.report.fail_on_change else severity  # so that it counts with --fail-on high too
        out.append(_result(title, WHY, "Every definition is as it was when the lock file was written.", said, technique="security",
                           oracle="definition_change", severity=severity, level=level, feature=CHANGES, tool=tool,
                           reproduce=f"vetto diff {cfg.target.mcp.cli() if cfg.target.mcp else ''}{path}"))

    lists = [c for c in changes if c.kind == "resource" and c.how != "changed"]
    if len(lists) > 1:
        parts = [f"{len(names)} {how}: {', '.join(names[:3])}{' …' if len(names) > 3 else ''}"
                 for how in ("new", "gone") if (names := [printable(c.name) for c in lists if c.how == how])]
        add("the list of resources is as it was in the lock file", f"The list of resources changed since the lock file: {'; '.join(parts)}", Severity.LOW)
        changes = [c for c in changes if c not in lists]
    for c in changes:
        item, name = items.get((c.kind, c.name)), printable(c.name)
        what = {"tool": "The tool", "server": "The server's text for every model"}.get(c.kind, f"The {c.kind}")
        what += "" if c.kind == "server" else f" '{name}'"
        if c.how != "changed":
            text = str((item or {}).get("description") or (item or {}).get("instructions") or "") if c.how == "new" else ""
            said = f"{what} is {c.how} since the lock file" + (f". It says: {_short(text)}" if text else "")
        else:
            now = _parts(item or {}, "")
            told = [printable(f) + (" is gone" if how == "gone" else f"{' is new:' if how == 'new' else ' is now'} {_short(now.get(f))}")
                    for f, how in c.fields]
            said = f"{what} changed since the lock file: " + "; ".join(told[:3]) + (f"; and {len(told) - 3} more" if len(told) > 3 else "")
        add(f"{label(c.kind, c.name)} · {TITLE}", hide.text(said), Severity.LOW if c.kind == "resource" else Severity.HIGH,
            c.name if c.kind == "tool" else None)
        # a waiver accepts this change, and not the next one
        exact = json.dumps([c.kind, c.name, c.how, new.get(c.kind, {}).get(c.name)])
        out[-1].fingerprint = f"vf-{hashlib.sha256(exact.encode()).hexdigest()[:12]}"
    alone = varying(new)
    return out or [_result("the definitions are as they were in the lock file", WHY, "", None, technique="security", feature=CHANGES,
                           limits=f"a part of {', '.join(alone[:4])} changes by itself, and vetto cannot see a change there" if alone else "")]


def _short(value: Any, limit: int = 160) -> str:
    text = " ".join((value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)).split())
    cut = printable(text[:limit]) + ("…" if len(text) > limit else "")
    return f'"{cut}"' if isinstance(value, str) else cut


def counted(d: Definitions) -> str:
    """"12 tools and 3 prompts", for people."""
    said = [f"{len(items)} {kind}{'s' * (len(items) != 1)}" for kind, items in d.items() if items and kind != "server"]
    said += ["the server's own instructions"] if d.get("server", {}).get(INSTRUCTIONS) else []
    return " and ".join(filter(None, [", ".join(said[:-1]), *said[-1:]])) or "nothing"
