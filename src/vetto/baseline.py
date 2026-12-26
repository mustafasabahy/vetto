"""Baselines and waivers: fail CI only on findings that are new, and on none that a person accepted.

Every finding gets a fingerprint from its technique and case title. Both come from the tool's schema,
not from the data a call returned, so the fingerprint survives a rerun, a new seed and new harvested ids.

- ``vetto lock`` writes the current findings to ``vetto.lock.json``. With ``--baseline vetto.lock.json``
  (or ``report.baseline``), a finding listed there is reported but no longer fails the run.
- ``waivers:`` in vetto.yaml accepts one finding by fingerprint, with a required reason and an optional
  expiry date. An expired waiver stops counting, and the run notes say so.
- the lock file also holds a hash of every definition the server lists, see vetto.analysis.definitions.

A suppressed finding still shows in every report, marked as such, and never disappears silently.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter, ValidationError

from vetto.core.coverage import cut
from vetto.core.models import CaseResult, RunResult, TestCase, Verdict

LOCK_VERSION = 1


def fingerprint(case: TestCase) -> str:
    digest = hashlib.sha256(f"{case.technique}\n{case.title}".encode()).hexdigest()
    return f"vf-{digest[:12]}"


def stamp(run: RunResult) -> None:
    for r in run.results:
        if r.verdict in (Verdict.FAIL, Verdict.FLAKY) and not r.fingerprint:
            r.fingerprint = fingerprint(r.case)


def lock_data(run: RunResult) -> dict[str, Any]:
    items = [r for r in run.results if r.verdict in (Verdict.FAIL, Verdict.FLAKY)]
    return {
        "vetto_lock": LOCK_VERSION,
        "vetto_version": run.vetto_version,
        "written_at": datetime.now(UTC).isoformat(timespec="seconds"),
        **({"protocol_version": run.surface.protocol_version, "definitions": run.surface.definitions}
           if run.surface and run.surface.definitions else {}),  # older versions of vetto do not look at these two
        "findings": [{"id": r.fingerprint or fingerprint(r.case), "title": r.case.title, "severity": r.severity.value,
                      "evidence": r.evidence.value if r.evidence else None}
                     for r in sorted(items, key=lambda r: r.case.title)],
    }


def write_lock(run: RunResult, path: str | Path) -> int:
    data = lock_data(run)
    Path(path).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    return len(data["findings"])


class LockError(ValueError):
    pass


def _load(path: str | Path) -> dict[str, Any]:
    p = Path(path)
    try:
        data = json.loads(p.read_text())
    except FileNotFoundError as e:
        raise LockError(f"Baseline {p} does not exist. Write one with: vetto lock") from e
    except ValueError as e:
        raise LockError(f"Baseline {p} is not valid JSON ({e}).") from e
    if not isinstance(data, dict) or data.get("vetto_lock") != LOCK_VERSION:
        raise LockError(f"Baseline {p} is not a vetto.lock.json file (version {LOCK_VERSION}).")
    return data


def read_lock(path: str | Path) -> set[str]:
    return {str(f["id"]) for f in _load(path).get("findings", []) if isinstance(f, dict) and "id" in f}


def read_definitions(path: str | Path) -> tuple[dict[str, dict[str, dict[str, str | None]]] | None, str]:
    """(what the server listed when the lock file was written, the protocol version then). None: the file does not say."""
    data = _load(path)
    if "definitions" not in data:
        return None, ""
    try:
        found = TypeAdapter(dict[str, dict[str, dict[str, str | None]]]).validate_python(data["definitions"])
    except ValidationError as e:
        raise LockError(f"The definitions in {path} are damaged. Write the file again with: vetto lock") from e
    return found, str(data.get("protocol_version", ""))


def apply(run: RunResult, waivers: list[Any], baseline: set[str] | None, today: date | None = None) -> None:
    """Mark findings that a waiver or the baseline accepts. Adds a note for every waiver that did not apply."""
    today = today or datetime.now(UTC).date()
    stamp(run)
    # a scan that ran out of time cannot say that something is fixed
    partial = f"the time limit left out {len(left)} check(s), so it may not be fixed (--full runs them)" if (left := cut(run)) else ""
    by_id: dict[str, list[CaseResult]] = {}
    for r in run.results:
        if r.fingerprint:
            by_id.setdefault(r.fingerprint, []).append(r)
    for w in waivers:
        hits = by_id.get(w.id, [])
        if w.expires is not None and w.expires < today:
            if hits:
                run.notes.append(f"Waiver {w.id} expired on {w.expires.isoformat()}, so the finding counts again: "
                                 f"{hits[0].case.title}.")
            continue
        if not hits and partial:
            run.notes.append(f"Waiver {w.id} matched no finding, but {partial}.")
            continue
        if not hits:
            run.notes.append(f"Waiver {w.id} matched no finding. The problem may be fixed: remove the waiver.")
            continue
        for r in hits:
            r.suppressed = f"waived: {w.reason}"
    if baseline is not None:
        fresh = 0
        for r in run.results:
            if r.fingerprint and r.suppressed is None:
                if r.fingerprint in baseline:
                    r.suppressed = "in baseline"
                else:
                    fresh += 1
        gone = len(baseline - set(by_id))
        known = len(baseline & set(by_id))
        run.notes.append(f"Baseline: {fresh} new finding(s), {known} already known"
                         + ("." if not gone else f", {gone} not seen, but {partial}." if partial else
                            f", {gone} fixed since the baseline was written (run vetto lock to update it)."))
