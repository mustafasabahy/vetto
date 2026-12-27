"""What vetto can see only because the container around it is its own (see vetto.box): what a call did to the files, and what the
container itself caused."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shlex
import shutil
import sqlite3
import tempfile
from collections import Counter
from collections.abc import Awaitable, Callable
from contextlib import closing, suppress
from pathlib import Path
from typing import Any

from vetto.core.models import CaseResult, Risk, ToolCallRecord, ToolSpec, Verdict

tops: list[str] = []  # the folders a server in this container may write to. Empty: this is not such a container
Content = tuple[str, ...]  # the lines of a text, the values of a JSON file, the rows of a database, or one line that stands for the bytes
FEATURE, NEW = "readOnlyHint and idempotentHint", "is new"
# what a server may write while it reads: a cache, a log, a lock, a temporary file, the files beside an open database
_ORDINARY = re.compile(r"(?i)(.*/)?([\w.-]*cache[\w.-]*|logs?|te?mp|vetto-report|node_modules|\.(venv|npm|local|config)|\.git|.*\.(logs?|lock|te?mp|pyc|pid|swp)|"
                       r".*-(wal|shm|journal))(/.*)?")
_NETWORK = ("it tried to reach the network, and the container has none", "--network leaves the network on. What the server reaches there is then real.")
_FULL = "such a call cannot be tested in this container."
_CAUSES = (_NETWORK, ("the 2 GB of memory of the container were used up", _FULL), ("the container allows no more than 512 processes", _FULL))
# a program or a file that the server looked for: spawn rg ENOENT, open '/data/x', [Errno 13] Permission denied: '/data', rg: not found
_LACKS = re.compile(r"spawn (\S+) E(?:NOENT|ACCES)|(?:[Nn]o such file or directory|[Pp]ermission denied|[Rr]ead-only file system)[^'\"\n]*['\"]([^'\"\n]+)['\"]|"
                    r"(\S+): command not found|sh: \d+: (\S+): not found")


def counters() -> list[int]:
    """How often the kernel refused something in this container: a way to the network, memory, one more process."""
    def number(path: str, pattern: str) -> int:
        with suppress(OSError):
            return int(m.group(1)) if (m := re.search(pattern, Path(path).read_text())) else 0
        return 0
    return [0 if connected() else number("/proc/net/snmp", r"Ip: \d+(?: \d+){10} (\d+)"), number("/sys/fs/cgroup/memory.events", r"\boom_kill (\d+)"),
            number("/sys/fs/cgroup/pids.events", r"\bmax (\d+)")]


def cause(before: list[int], said: str = "", args: Any = None) -> tuple[str, str] | None:
    """(what the container kept from the server since then, what changes that). A file or a program that the server missed counts only
    when no argument of the call named it."""
    given, lacks = [str(v) for v in args.values()] if isinstance(args, dict) else [], ["".join(m) for m in _LACKS.findall(said)]
    return next((c for c, old, new in zip(_CAUSES, before, counters(), strict=True) if new > old), None) or next((
        (f"it wants {name}, and the container does not have that, or not for the user nobody", _FULL) for name in lacks if not any(v in name or name in v for v in given)), None)


def connected() -> bool:
    with suppress(OSError):
        return len(Path("/proc/net/route").read_text().splitlines()) > 1
    return False


def files() -> dict[str, Content]:
    """Every file the server may write to, with what is in it. What is ordinary by its name has only its size."""
    return {str(p): _content(p) for top in tops for where, _, names in os.walk(top) for p in (Path(where, n) for n in names)}


def _ordinary(name: str) -> bool:
    return any(_ORDINARY.fullmatch(name[len(top) + 1:]) for top in tops if name.startswith(top + "/"))


def _content(path: Path) -> Content:
    with suppress(OSError, sqlite3.Error):
        if (size := path.stat().st_size) > 5_000_000 or _ordinary(str(path)):
            return (f"{size} bytes",)
        data = path.read_bytes()
        if data.startswith(b"SQLite format 3\0"):  # a copy is read: the server may be using it
            with tempfile.TemporaryDirectory() as d:
                for end in ("", "-wal", "-journal"):
                    with suppress(FileNotFoundError):
                        shutil.copyfile(f"{path}{end}", f"{d}/db{end}")
                with closing(sqlite3.connect(f"{d}/db")) as db:
                    return tuple(db.iterdump())
        with suppress(UnicodeDecodeError):
            return _lines(data.decode())
        return (f"the bytes {hashlib.sha256(data).hexdigest()[:12]}",)
    return ("it cannot be read",)


def _lines(text: str) -> Content:
    with suppress(ValueError):
        return tuple(json.dumps(json.loads(text), indent=0, ensure_ascii=False).splitlines())
    return tuple(text.splitlines())


def changes(old: dict[str, Content], new: dict[str, Content]) -> dict[str, str]:
    """What is not as it was -> how, in words."""
    out = {}
    for name in sorted(n for n in {*old, *new} if old.get(n) != new.get(n)):
        a, b = old.get(name), new.get(name)
        lost, got = ([*(Counter(x or ()) - Counter(y or ()))] for x, y in ((a, b), (b, a)))
        out[name] = NEW if a is None else "is gone" if b is None else " and ".join(
            f"{verb} {max(lines, key=len).strip()[:120]!r}" + (f" and {len(lines) - 1} more" if lines[1:] else "") for verb, lines in (("lost", lost), ("got", got)) if lines) \
            or "has its lines in another order"
    return out


def _numbers(content: Content | None) -> Content | None:
    return content and tuple(re.sub(r"\d+", "0", x) for x in content)


async def honest(call: Callable[..., Awaitable[tuple[ToolCallRecord, bool]]], tools: list[ToolSpec], found: dict[str, CaseResult], cli: str, twice: bool = False) -> None:
    """Call every tool that says readOnlyHint, and compare all files and what the server lists before and after. ``twice``: the same for
    idempotentHint, where only the second of two equal calls has to change nothing. What this finds is a note, and never a fail."""
    from vetto.core.conformance import _result
    from vetto.schema.analysis import tool_probes

    lists = [t.name for t in tools if t.risk == Risk.SAFE and "list" in t.name.lower() and not t.input_schema.get("required")][:3]
    for t in tools:
        probe, hint = tool_probes(t.input_schema, t.name), "idempotentHint" if twice else "readOnlyHint"
        if not (t.idempotent_hint and not t.read_only_hint if twice else t.read_only_hint) or not probe.base_confident or (
                t.name in found and found[t.name].verdict == Verdict.FAIL):
            continue

        async def answers(tool: str = t.name) -> dict[str, Content]:
            return {f"the answer of {n}": _lines((await call(n, {}))[0].result_text) for n in lists if n != tool}

        for _ in (1, 2) if twice else (1,):
            old = await answers() | files()  # the files last and then first: what a list tool does is not blamed on this one
            rec, _ = await call(t.name, probe.base_args)
            new = files() | await answers()
        if rec.is_error or rec.protocol_error or rec.timed_out:
            continue
        if seen := changes(old, new):  # what goes on changing without this tool is not its work
            calm = await answers() | files()
            await asyncio.sleep(1)
            seen = {n: how for n, how in seen.items() if n not in changes(calm, files() | await answers())}
        told = {n: how for n, how in seen.items() if not (_ordinary(n) or _numbers(old.get(n)) == _numbers(new.get(n)) or (how == NEW and t.name not in found and not twice))}
        res = found[t.name] = _result(
            f"{t.name} · " + ("the second of two equal calls changes nothing" if twice else "a call changes nothing"), f"The tool says {hint}. Clients decide by it "
            + ("whether they may send a call again." if twice else "whether they ask the user first."), "The same files and the same lists before and after the call.",
            f"{t.name} says {hint}, and " + ("the second of two equal calls" if twice else "a call") + " changed something: "
            + "; ".join(f"{n.removeprefix(os.getcwd() + os.sep)} {how}" for n, how in [*told.items()][:3]) + (f"; and {len(told) - 3} more" if len(told) > 3 else "") if told else None,
            oracle="annotation", reproduce=f"vetto call {cli} {shlex.quote(t.name)} {shlex.quote(json.dumps(probe.base_args, ensure_ascii=False))}", feature=FEATURE,
            limits="compared: the files" + (f", and the answers of {', '.join(lists)}" if lists else ""))
        if seen and not told:
            res.actual = f"Only what is ordinary changed (a cache, a log, a number, a first file): {', '.join(n.removeprefix(os.getcwd() + os.sep) for n in [*seen][:5])}"
