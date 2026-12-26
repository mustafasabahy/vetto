"""Output that breaks only a ``format`` of its outputSchema.

JSON Schema lets every client decide whether it checks formats. The official TypeScript client does, with ajv-formats, and
refuses the whole answer; the official Python client does not. So the outcome depends on what the TypeScript client was seen to
do: what it refuses is a fail, and whatever else breaks a format is a note.
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Callable
from typing import Any

import jsonschema

from vetto.core.models import Evidence
from vetto.schema.analysis import _FORMAT_CHECKER, mismatch

CLIENT = "1.32.3"  # the release of @modelcontextprotocol/sdk that tests/test_lessons.py compares this file with


def _date(s: str) -> bool:
    m = re.fullmatch(r"(?a)(\d{4})-(\d\d)-(\d\d)", s)
    return m is not None and 1 <= int(m[2]) <= 12 and 1 <= int(m[3]) <= calendar.monthrange(int(m[1]), int(m[2]))[1]


def _time(s: str) -> bool:
    m = re.fullmatch(r"(?ai)(\d\d):(\d\d):(\d\d(?:\.\d+)?)(?:z|([+-])(\d\d)(?::?(\d\d))?)", s)
    if m is None or (off_h := int(m[5] or 0)) > 23 or (off_m := int(m[6] or 0)) > 59:
        return False
    hour, minute, sign = int(m[1]), int(m[2]), -1 if m[4] == "-" else 1
    if hour <= 23 and minute <= 59 and float(m[3]) < 60:
        return True
    utc = minute - off_m * sign  # a leap second, at the end of a day in UTC
    return hour - off_h * sign - (utc < 0) in (23, -1) and utc in (59, -1) and float(m[3]) < 61


def _date_time(s: str) -> bool:
    parts = re.split("[tT\\s\ufeff]", s)
    return len(parts) == 2 and _date(parts[0]) and _time(parts[1])


def _like(pattern: str) -> Callable[[str], bool]:
    return lambda s: re.fullmatch(f"(?ai){pattern}", s) is not None


_LABEL, _ATOM, _BYTE = "[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", "[a-z0-9!#$%&'*+/=?^_`{|}~-]+", r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
# From ajv-formats 3.0.1 (src/formats.ts, MIT, see THIRD_PARTY.md). "uri" is looser: it lets through what the client may refuse
ACCEPTS: dict[str, Callable[[str], bool]] = {
    "date": _date, "time": _time, "date-time": _date_time,
    "duration": _like(r"(?-i:P(?!\Z)(?:(?:\d+Y)?(?:\d+M)?(?:\d+D)?(?:T(?=\d)(?:\d+H)?(?:\d+M)?(?:\d+S)?)?|(?:\d+W)?))"),
    "email": _like(rf"{_ATOM}(?:\.{_ATOM})*@(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"),
    "hostname": lambda s: len(s.removesuffix(".")) <= 253 and _like(rf"{_LABEL}(?:\.{_LABEL})*\.?")(s),
    "ipv4": _like(rf"(?:{_BYTE}\.){{3}}{_BYTE}"),
    "uuid": _like(r"(?:urn:uuid:)?[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"),
    "uri": _like(r"[a-z][a-z0-9+\-.]*:(?:[a-z0-9\-._~!$&'()*+,;=:@/?#\[\]]|%[0-9a-f]{2})*"),
}


def _checker(rules: dict[str, Any]) -> jsonschema.FormatChecker:
    out = jsonschema.FormatChecker(formats=())
    out.checkers = rules
    return out


_CLIENT = _checker({name: (lambda v, ok=ok: not isinstance(v, str) or ok(v), ()) for name, ok in ACCEPTS.items()})
# the formats of 2020-12: the global checker has the "time" of draft 3, which knows no time zone
RULES = _checker({**jsonschema.Draft202012Validator.FORMAT_CHECKER.checkers, **{k: _FORMAT_CHECKER.checkers[k] for k in ("email", "idn-email", "url")}})


def _leaves(err: Any) -> list[Any]:
    return [x for e in err.context for x in _leaves(e)] if err.context else [err]


def output_problem(data: Any, schema: dict[str, Any]) -> tuple[str | None, Evidence | None]:
    """(what is wrong with an answer, its outcome when only a format is). (None, None): nothing."""
    try:
        refused, broken = mismatch(data, schema, _CLIENT), mismatch(data, schema, RULES)
        if (err := refused or broken) is None:
            return None, None
        if wrong := mismatch(data, schema, None):
            return wrong.message, None
    except Exception:  # noqa: BLE001 - a broken schema has a check of its own
        return None, None
    at = next((x for x in _leaves(err) if x.validator == "format"), err)
    kind, value = at.validator_value if at.validator == "format" else "format", at.instance
    said = f"'{at.json_path.removeprefix('$').removeprefix('.') or 'the answer'}' is {str(value)[:80]!r}, which is no valid {kind}"
    if refused is None:
        return f"{said}. A client that checks formats may refuse the answer", Evidence.NOTE
    fix = f"return a valid {kind}, or take the format out of the outputSchema"
    if kind in ("time", "date-time") and ACCEPTS[kind](f"{value}Z"):
        fix = "add the time zone" + (". In Python, write datetime.now(timezone.utc) instead of datetime.now()" if kind == "date-time" else f", as in {value}Z")
    return f"{said}. The official TypeScript client (SDK {CLIENT}) refuses the whole answer, and the Python client accepts it. Fix: {fix}", Evidence.FAIL
