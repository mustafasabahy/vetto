"""Output that breaks only a ``format`` of its outputSchema.

JSON Schema lets every client decide whether formats count. The official TypeScript client checks them with ajv-formats, and
refuses the whole answer; the official Python client does not. What the first one refuses is a fail, any other broken format a note.
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Callable
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from vetto.core.models import Evidence
from vetto.schema.analysis import _FORMAT_CHECKER, mismatch

CLIENT = "1.32.3"  # the release of @modelcontextprotocol/sdk that tests/test_lessons.py compares this file with


def _date(s: str) -> bool:
    m = re.fullmatch(r"(?a)(\d{4})-(\d\d)-(\d\d)", s)
    return m is not None and 1 <= int(m[2]) <= 12 and 1 <= int(m[3]) <= calendar.monthrange(int(m[1]), int(m[2]))[1]


def _time(s: str) -> bool:
    m = re.fullmatch(r"(?ai)(\d\d):(\d\d):(\d\d)(?:\.\d+)?(?:z|[+-](\d\d)(?::?(\d\d))?)", s)
    return m is not None and int(m[4] or 0) < 24 and int(m[5] or 0) < 60 and (int(m[1]) < 24 and int(m[2]) < 60 and int(m[3]) < 60 or m[3] == "60")


def _like(pattern: str) -> Callable[[str], bool]:
    return lambda s: re.fullmatch(f"(?ai){pattern}", s) is not None


_LABEL, _ATOM, _BYTE = "[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", "[a-z0-9!#$%&'*+/=?^_`{|}~-]+", r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
# From ajv-formats 3.0.1 (src/formats.ts, MIT, see THIRD_PARTY.md). "uri" and a leap second (:60) are looser: they let
# through some of what the client refuses
ACCEPTS: dict[str, Callable[[str], bool]] = {
    "date": _date, "time": _time, "date-time": lambda s: len(p := re.split("[tT\\s\ufeff]", s)) == 2 and _date(p[0]) and _time(p[1]),
    "duration": _like(r"(?-i:P(?!\Z)(?:(?:\d+Y)?(?:\d+M)?(?:\d+D)?(?:T(?=\d)(?:\d+H)?(?:\d+M)?(?:\d+S)?)?|(?:\d+W)?))"),
    "email": _like(rf"{_ATOM}(?:\.{_ATOM})*@(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"),
    "hostname": lambda s: len(s.removesuffix(".")) <= 253 and _like(rf"{_LABEL}(?:\.{_LABEL})*\.?")(s),
    "ipv4": _like(rf"(?:{_BYTE}\.){{3}}{_BYTE}"),
    "uuid": _like(r"(?:urn:uuid:)?[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"),
    "uri": _like(r"[a-z][a-z0-9+\-.]*:(?:[a-z0-9\-._~!$&'()*+,;=:@/?#\[\]]|%[0-9a-f]{2})*"),
}


_CLIENT, RULES = FormatChecker(()), FormatChecker()
_CLIENT.checkers = {name: (lambda v, ok=ok: not isinstance(v, str) or ok(v), ()) for name, ok in ACCEPTS.items()}  # type: ignore[misc]
# the formats of 2020-12: the global checker has the "time" of draft 3, which knows no time zone
RULES.checkers = {**Draft202012Validator.FORMAT_CHECKER.checkers, **{k: _FORMAT_CHECKER.checkers[k] for k in ("email", "idn-email", "url")}}


def output_problem(data: Any, schema: dict[str, Any]) -> tuple[str | None, Evidence | None]:
    """(what is wrong with an answer, its outcome when only a format is). (None, None): nothing."""
    try:
        refused, broken = mismatch(data, schema, _CLIENT), mismatch(data, schema, RULES)
        if (at := refused or broken) is None:
            return None, None
        if wrong := mismatch(data, schema, None):
            return wrong.message, None
    except Exception:  # noqa: BLE001 - a broken schema has a check of its own
        return None, None
    while at.validator != "format" and at.context:  # inside an anyOf
        at = min(at.context, key=lambda e: (e.validator != "format", not e.context))
    kind, value = at.validator_value if at.validator == "format" else "format", at.instance
    said = f"'{at.json_path.removeprefix('$').removeprefix('.') or 'the answer'}' is {str(value)[:80]!r}, which is no valid {kind}"
    if refused is None:
        return f"{said}. A client that checks formats may refuse the answer", Evidence.NOTE
    fix = f"return a valid {kind}, or take the format out of the outputSchema"
    if kind in ("time", "date-time") and ACCEPTS[kind](f"{value}Z"):
        fix = "add the time zone" + (". In Python, write datetime.now(timezone.utc) instead of datetime.now()" if kind == "date-time" else f", as in {value}Z")
    return f"{said}. The official TypeScript client (SDK {CLIENT}) refuses the whole answer, and the Python client accepts it. Fix: {fix}", Evidence.FAIL
