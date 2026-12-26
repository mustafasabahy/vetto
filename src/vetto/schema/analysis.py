"""Turn a tool's JSON Schema into test probes.

This is where Boundary Value Analysis and Equivalence Partitioning become concrete:
each constrained field yields boundary probes (min-1, min, min+1, max-1, max, max+1) and one
representative per equivalence class (valid classes, invalid classes).

Ground truth for "is this input valid?" is the schema itself: every generated argument set
is validated with ``jsonschema`` (with format checking). We never hand-label validity.
"""

from __future__ import annotations

import copy
import dataclasses
import math
import re
from collections.abc import Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

import jsonschema
from jsonschema import FormatChecker

from vetto.core.models import Expectation

_FORMAT_CHECKER = FormatChecker()


@_FORMAT_CHECKER.checks("email")
@_FORMAT_CHECKER.checks("idn-email")
def _is_email(value: object) -> bool:
    """The parts every email address needs. jsonschema only looks for an "@", so it calls "qa@" valid."""
    if not isinstance(value, str):
        return True
    local, at, domain = value.rpartition("@")
    if not (at and local and domain) or re.search(r"\s", domain):
        return False
    quoted = len(local) > 2 and local[0] == local[-1] == '"'  # "two words"@example.com is legal
    return quoted or not re.search(r"[\s@]", local)


@_FORMAT_CHECKER.checks("url")
def _is_url(value: object) -> bool:
    """"url" is not a JSON Schema format, but schemas use it. It means the same as "uri"."""
    return _FORMAT_CHECKER.conforms(value, "uri")


MISSING = object()


@dataclass
class Probe:
    field: str  # dotted path, "" for whole-object probes
    technique: str  # boundary | equivalence | negative | security
    label: str  # short human label, e.g. "max+1 (31)"
    rationale: str  # QA-language sentence
    value: Any = None  # MISSING means "remove the field"
    semantic_edge: bool = False  # schema can't express validity; any graceful outcome is fine
    extra_field: tuple[str, Any] | None = None
    whole_args: dict[str, Any] | None = None  # replaces all arguments
    # dataclasses.field, because the "field" attribute above shadows the imported name here
    tags: list[str] = dataclasses.field(default_factory=list)


@dataclass
class ToolProbes:
    base_args: dict[str, Any]
    base_confident: bool
    probes: list[Probe]
    notes: list[str] = field(default_factory=list)
    # Required fields that point at something that must already exist (an id, a file, a key).
    # A schema can never tell us a valid value for those, so "must accept" cannot be asserted.
    reference_fields: list[str] = field(default_factory=list)


_REFERENCE = re.compile(r"(?i)(^id$|_id$|[a-z]Id$|^uuid$|_uuid$|^key$|_key$|^slug$|^path$|_path$|^file(name)?$|"
                        r"_file$|^handle$|^ref$|_ref$|^token$|^urls?$|_url$|^uri$|_uri$|^link$|^href$)")


def is_reference_field(name: str, schema: dict[str, Any]) -> bool:
    if schema.get("enum") or schema.get("format") in ("date", "date-time", "email"):
        return False
    return bool(_REFERENCE.search(name))


# ------------------------------------------------------------------ $ref resolution


def resolve(schema: dict[str, Any], root: dict[str, Any], depth: int = 0) -> dict[str, Any]:
    if depth > 20 or not isinstance(schema, dict):
        return schema if isinstance(schema, dict) else {}
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/"):
        node: Any = root
        for part in ref[2:].split("/"):
            part = part.replace("~1", "/").replace("~0", "~")
            node = node.get(part, {}) if isinstance(node, dict) else {}
        merged = {**resolve(node, root, depth + 1), **{k: v for k, v in schema.items() if k != "$ref"}}
        return merged
    return schema


def types_of(schema: dict[str, Any]) -> list[str]:
    t = schema.get("type")
    if isinstance(t, list):
        return [x for x in t if isinstance(x, str)]
    if isinstance(t, str):
        return [t]
    if "enum" in schema and schema["enum"]:
        sample = schema["enum"][0]
        return [_json_type(sample)]
    if "const" in schema:
        return [_json_type(schema["const"])]
    if "properties" in schema:
        return ["object"]
    if "items" in schema:
        return ["array"]
    for key in ("anyOf", "oneOf"):
        if key in schema:
            out: list[str] = []
            for sub in schema[key]:
                out += types_of(sub) if isinstance(sub, dict) else []
            return out
    return []


def _json_type(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, int):
        return "integer"
    if isinstance(v, float):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    return "object"


# --------------------------------------------------------------------- valid values

_FORMAT_SAMPLES = {
    "date": "2026-03-15",
    "date-time": "2026-03-15T10:30:00Z",
    "time": "10:30:00Z",
    "email": "qa.tester@example.com",
    "idn-email": "qa.tester@example.com",
    "uri": "https://example.com/resource",
    "url": "https://example.com/resource",
    "uri-reference": "https://example.com/resource",
    "uuid": "123e4567-e89b-42d3-a456-426614174000",
    "ipv4": "192.0.2.10",
    "ipv6": "2001:db8::1",
    "hostname": "example.com",
}
_PATTERN_CANDIDATES = [
    "abc", "ABC", "abc123", "123", "1", "a", "test", "example", "2026-03-15", "A1", "ab-12",
    "user_1", "Hello", "en", "EN", "US", "USD", "+15555550123", "abc@example.com",
]


def _pick_number(s: dict[str, Any], integer: bool) -> float | int:
    lo = s.get("minimum")
    hi = s.get("maximum")
    if integer:
        lo, hi = _int_if_whole(lo), _int_if_whole(hi)
    if "exclusiveMinimum" in s and isinstance(s["exclusiveMinimum"], (int, float)):
        lo = s["exclusiveMinimum"] + (1 if integer else 0.5)
    if "exclusiveMaximum" in s and isinstance(s["exclusiveMaximum"], (int, float)):
        hi = s["exclusiveMaximum"] - (1 if integer else 0.5)
    if lo is not None and hi is not None:
        v = (lo + hi) / 2
    elif lo is not None:
        v = lo + 1 if integer else lo + 0.5
    elif hi is not None:
        v = hi - 1 if integer else hi - 0.5
    else:
        v = 5
    step = _step_of(s, integer)
    if step:
        first, last = _multiples_in_range(s, step)
        low = -math.inf if first is None else first
        high = math.inf if last is None else last
        k = round(_exact(v) / step)
        if low <= high:
            k = int(min(max(k, low), high))
        if not integer:
            # Prefer a nearby multiple without a floating point remainder: a server with that bug must still accept
            # the base value, or nothing else about the tool can be judged.
            near = (k + d for i in range(1000) for d in (i, -i))
            k = next((n for n in near if low <= n <= high and not _float_remainder(n * step, s["multipleOf"])), k)
        v = _plain(k * step, integer)
    return int(v) if integer else float(v)


# --------------------------------------------------------------------- multipleOf


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _exact(v: Any) -> Fraction:
    """The number as it is written: 0.1 is one tenth here, not the nearest binary fraction."""
    return Fraction(str(v))


def _plain(x: Fraction, integer: bool) -> float | int:
    return int(x) if integer else float(x)


def _float_remainder(x: Fraction, mult: float) -> bool:
    """True when plain float code would say that x, a real multiple of mult, is not one."""
    return float(x) % mult != 0


def _step_of(s: dict[str, Any], integer: bool) -> Fraction | None:
    """Distance between two valid values of a ``multipleOf`` field, or None when there is no such rule."""
    mult = s.get("multipleOf")
    if mult is None or not _is_number(mult) or mult <= 0:
        return None
    step = _exact(mult)
    return Fraction(step.numerator) if integer else step  # integers that are multiples of 2.5: 5, 10, 15


def _multiples_in_range(s: dict[str, Any], step: Fraction) -> tuple[int | None, int | None]:
    """First and last k where k * step is inside the declared range. None means that side is open."""
    lo, hi, xlo, xhi = (s.get(k) for k in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"))
    # draft-4 writes the exclusive keywords as booleans next to minimum / maximum
    if xlo is True:
        xlo = lo
    if xhi is True:
        xhi = hi
    firsts = [math.ceil(_exact(lo) / step)] if _is_number(lo) else []
    if _is_number(xlo):
        firsts.append(math.floor(_exact(xlo) / step) + 1)
    lasts = [math.floor(_exact(hi) / step)] if _is_number(hi) else []
    if _is_number(xhi):
        lasts.append(math.ceil(_exact(xhi) / step) - 1)
    return max(firsts, default=None), min(lasts, default=None)


def _multiple_of_probes(name: str, s: dict[str, Any], integer: bool, seen: list[Any]) -> list[Probe]:
    """Edges of a ``multipleOf`` rule. ``seen`` holds values the range probes already send."""
    step = _step_of(s, integer)
    if step is None or (integer and step == 1):  # every integer is a multiple of 1
        return []
    first, last = _multiples_in_range(s, step)
    if first is not None and last is not None and first > last:
        return []  # no valid value exists
    mult = s["multipleOf"]
    p: list[Probe] = []

    def add(label: str, why: str, x: Fraction, *tags: str) -> None:
        v = _plain(x, integer)
        if v not in seen:
            seen.append(v)
            p.append(Probe(name, "boundary", f"{label} ({v})", why, v, tags=["multiple_of", *tags]))

    if first is not None:
        add(f"first multiple of {mult}", "Smallest multiple inside the range, must be accepted.", first * step)
    if last is not None:
        add(f"last multiple of {mult}", "Largest multiple inside the range, must be accepted.", last * step)

    # One value on each side of a valid multiple. Both stay inside the range, so multipleOf is the only rule broken.
    middle = _exact(_pick_number(s, integer))
    gap = Fraction(1) if integer else step / 2
    for x, side in ((middle - gap, "below"), (middle + gap, "above")):
        if is_valid({"v": _plain(x, integer)}, _range_only(s))[0]:
            add(f"just {side} a multiple of {mult}", f"In range, but not a multiple of {mult}.", x)

    if step.denominator > 1:
        start = first if first is not None else (min(last, 0) if last is not None else 0)
        for k in range(start, min(start + 1000, last + 1 if last is not None else start + 1000)):
            if _float_remainder(k * step, mult) and not (float(k * step) / mult).is_integer():
                add(f"decimal multiple of {mult}", f"This is a multiple of {mult}, but the remainder is not 0 in "
                    "binary floating point.", k * step, "decimal_step")
                break
    return p


def _range_only(s: dict[str, Any]) -> dict[str, Any]:
    keys = ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum")
    return {"properties": {"v": {k: s[k] for k in keys if k in s}}}


def _check_multiple_of(validator: Any, mult: Any, instance: Any, schema: Any) -> Iterator[jsonschema.ValidationError]:
    """``multipleOf`` in decimal arithmetic. jsonschema divides floats, so it says 0.3 is not a multiple of 0.1."""
    if _is_number(instance) and _is_number(mult) and mult > 0 and _exact(instance) % _exact(mult) != 0:
        yield jsonschema.ValidationError(f"{instance!r} is not a multiple of {mult}")


def default_is_valid(s: dict[str, Any], root: dict[str, Any]) -> bool:
    """A declared default must satisfy its own field schema ({"type": "string", "default": null} does not)."""
    field = {k: v for k, v in s.items() if k != "default"}
    if root is not s and isinstance(root, dict) and root.get("$defs"):
        field.setdefault("$defs", root["$defs"])
    try:
        return is_valid({"v": s["default"]}, {"type": "object", "properties": {"v": field}})[0]
    except Exception:  # noqa: BLE001 - an odd schema must not stop test generation
        return True


def valid_value(schema: dict[str, Any], root: dict[str, Any], depth: int = 0) -> tuple[Any, bool]:
    """Return (value, confident). ``confident`` is False when we had to guess."""
    s = resolve(schema, root)
    for key in ("examples",):
        if isinstance(s.get(key), list) and s[key]:
            return copy.deepcopy(s[key][0]), True
    if "default" in s and default_is_valid(s, root):
        return copy.deepcopy(s["default"]), True
    if "const" in s:
        return copy.deepcopy(s["const"]), True
    if isinstance(s.get("enum"), list) and s["enum"]:
        return copy.deepcopy(s["enum"][0]), True
    for key in ("anyOf", "oneOf"):
        if isinstance(s.get(key), list) and s[key]:
            for sub in s[key]:
                sub_r = resolve(sub, root)
                if types_of(sub_r) != ["null"]:
                    return valid_value(sub_r, root, depth + 1)
    if isinstance(s.get("allOf"), list):
        merged = flatten_all_of(s, root)
        value, conf = valid_value(merged, root, depth + 1)
        return value, conf and _valid_in(value, s, root)
    ts = [t for t in types_of(s) if t != "null"] or types_of(s)
    t = ts[0] if ts else "string"
    if t == "integer":
        return _pick_number(s, True), True
    if t == "number":
        return _pick_number(s, False), True
    if t == "boolean":
        return True, True
    if t == "null":
        return None, True
    if t == "string":
        fmt = s.get("format")
        v = _FORMAT_SAMPLES.get(fmt, "example") if isinstance(fmt, str) else "example"
        pattern = s.get("pattern")
        mn, mx = s.get("minLength", 0), s.get("maxLength")
        if isinstance(pattern, str) and pattern:
            found = string_for_pattern(pattern, mn, mx, prefer=[v, *_PATTERN_CANDIDATES])
            return (found, True) if found is not None else (v, False)
        if len(v) < mn:
            v = v + "a" * (mn - len(v))
        if mx is not None and len(v) > mx:
            v = v[:mx]
        return v, True
    if t == "array":
        item_schema = s.get("items", {}) if isinstance(s.get("items"), dict) else {}
        n = max(1, int(s.get("minItems", 1)))
        if depth > 4:
            return [], False
        items = []
        conf = True
        for i in range(n):
            iv, c = valid_value(item_schema, root, depth + 1)
            if s.get("uniqueItems") and isinstance(iv, (int, float)) and not isinstance(iv, bool):
                iv = iv + i
            elif s.get("uniqueItems") and isinstance(iv, str):
                iv = f"{iv}{i}" if i else iv
            items.append(iv)
            conf = conf and c
        return items, conf
    if t == "object":
        if depth > 4:
            return {}, False
        out: dict[str, Any] = {}
        conf = True
        props = s.get("properties", {}) or {}
        for name in s.get("required", []) or []:
            pv, c = valid_value(props.get(name, {}), root, depth + 1)
            out[name] = pv
            conf = conf and c
        return out, conf
    return "example", False



# --------------------------------------------------------------------------- allOf

_LOWER_BOUNDS = ("minimum", "exclusiveMinimum", "minLength", "minItems", "minProperties")
_UPPER_BOUNDS = ("maximum", "exclusiveMaximum", "maxLength", "maxItems", "maxProperties")


def flatten_all_of(schema: dict[str, Any], root: dict[str, Any], depth: int = 0) -> dict[str, Any]:
    """Merge ``allOf`` branches into one schema an instance must satisfy all at once.

    ``required`` lists are joined, ``properties`` are merged (a property named twice must satisfy both),
    and numeric and length bounds keep the tightest value. Other keywords keep their first value.
    """
    parts = [{k: v for k, v in schema.items() if k != "allOf"}]
    for sub in schema.get("allOf") or []:
        sub_r = resolve(sub, root)
        parts.append(flatten_all_of(sub_r, root, depth + 1) if depth < 10 and "allOf" in sub_r else sub_r)
    out: dict[str, Any] = {}
    for part in parts:
        for key, value in part.items():
            if key not in out:
                out[key] = copy.deepcopy(value)
            elif key == "required" and isinstance(value, list) and isinstance(out[key], list):
                out[key] = out[key] + [x for x in value if x not in out[key]]
            elif key == "properties" and isinstance(value, dict) and isinstance(out[key], dict):
                for name, sub in value.items():
                    have = out[key].get(name)
                    out[key][name] = copy.deepcopy(sub) if have is None else {"allOf": [have, sub]}
            elif key in _LOWER_BOUNDS and _is_number(value) and _is_number(out[key]):
                out[key] = max(out[key], value)
            elif key in _UPPER_BOUNDS and _is_number(value) and _is_number(out[key]):
                out[key] = min(out[key], value)
    return out


def _valid_in(value: Any, schema: dict[str, Any], root: dict[str, Any]) -> bool:
    """Check a value against a sub-schema, keeping the root's definitions so local $refs resolve."""
    defs = {k: root[k] for k in ("$defs", "definitions") if isinstance(root.get(k), dict)}
    ok, _ = is_valid(value, {**defs, **schema})
    return ok


# --------------------------------------------------------------------------- pattern

_MAXREPEAT = 4294967295


def _class_char(items: list[tuple[Any, Any]]) -> str | None:
    """One character from a character class such as [A-Z0-9_]. Negated classes are not handled."""
    import re._constants as c

    for op, av in items:
        if op is c.NEGATE:
            return None
        if op is c.LITERAL:
            return chr(av)
        if op is c.RANGE:
            return chr(av[0])
        if op is c.CATEGORY:
            return {c.CATEGORY_DIGIT: "0", c.CATEGORY_WORD: "a", c.CATEGORY_SPACE: " ",
                    c.CATEGORY_NOT_DIGIT: "a", c.CATEGORY_NOT_WORD: "-", c.CATEGORY_NOT_SPACE: "a"}.get(av)
    return None


def _build(parsed: Any, stretch: int, groups: dict[int, str]) -> str:
    """The shortest string the parsed regex describes; repeats get ``stretch`` extra rounds when allowed."""
    import re._constants as c

    out: list[str] = []
    for op, av in parsed:
        if op is c.LITERAL:
            out.append(chr(av))
        elif op is c.NOT_LITERAL:
            out.append("b" if chr(av) == "a" else "a")
        elif op is c.ANY:
            out.append("a")
        elif op is c.IN:
            ch = _class_char(av)
            if ch is None:
                raise ValueError("unsupported character class")
            out.append(ch)
        elif op in (c.MAX_REPEAT, c.MIN_REPEAT, getattr(c, "POSSESSIVE_REPEAT", None)):
            lo, hi, sub = av
            n = lo + stretch
            if hi != _MAXREPEAT:
                n = min(n, hi)
            out.append("".join(_build(sub, stretch, groups) for _ in range(n)))
        elif op is c.SUBPATTERN:
            group, _add, _del, sub = av
            text = _build(sub, stretch, groups)
            if group is not None:
                groups[group] = text
            out.append(text)
        elif op is c.BRANCH:
            out.append(_build(av[1][0], stretch, groups))
        elif op is c.GROUPREF:
            out.append(groups.get(av, ""))
        elif op in (c.AT, c.ASSERT, c.ASSERT_NOT):
            continue  # anchors and lookarounds add no characters; the final check catches a mismatch
        else:
            raise ValueError(f"unsupported regex element {op}")
    return "".join(out)


def _hypothesis_string(pattern: str, mn: int, mx: int | None) -> str | None:
    """With the optional ``hypothesis`` package installed, ask it for a matching string (deterministic)."""
    try:
        from hypothesis import HealthCheck, find, settings
        from hypothesis import strategies as st
    except ImportError:
        return None
    upper = mx if mx is not None else math.inf
    try:
        found: str = find(st.from_regex(pattern), lambda x: mn <= len(x) <= upper,
                          settings=settings(database=None, derandomize=True, max_examples=300,
                                            suppress_health_check=list(HealthCheck)))
    except Exception:  # noqa: BLE001 - no example found or the regex is not supported
        return None
    return found


def string_for_pattern(pattern: str, mn: int = 0, mx: int | None = None, prefer: list[str] | None = None) -> str | None:
    """A string that matches ``pattern`` (JSON Schema search semantics) within the length limits, or None.

    Realistic candidates are tried first, then a string built from the regex itself, then Hypothesis
    when it is installed. Every answer is checked with ``re.search`` before it is returned.
    """
    try:
        rx = re.compile(pattern)
    except re.error:
        return None

    def fits(v: str) -> bool:
        return mn <= len(v) and (mx is None or len(v) <= mx) and rx.search(v) is not None

    for cand in prefer or []:
        if fits(cand):
            return cand
    try:
        import re._parser as sre_parse

        parsed = sre_parse.parse(pattern)
        for stretch in range(0, max(8, mn + 1)):
            v = _build(parsed, stretch, {})
            if fits(v):
                return v
            if mx is not None and len(v) > mx:
                break
    except (ValueError, TypeError, RecursionError, ImportError, re.error):
        pass
    return _hypothesis_string(pattern, mn, mx)


def mismatch(args: Any, schema: dict[str, Any], checker: FormatChecker | None = _FORMAT_CHECKER) -> Any:
    """The error that says best why the value does not match, or None. Raises whatever a broken schema breaks."""
    validator_cls = jsonschema.validators.validator_for(schema, default=jsonschema.Draft202012Validator)
    validator_cls = jsonschema.validators.extend(validator_cls, {"multipleOf": _check_multiple_of})
    return jsonschema.exceptions.best_match(validator_cls(schema, format_checker=checker).iter_errors(args))


def is_valid(args: Any, schema: dict[str, Any], checker: FormatChecker | None = _FORMAT_CHECKER) -> tuple[bool, str]:
    try:
        err = mismatch(args, schema, checker)
    except Exception as e:  # broken schema
        return True, f"schema could not be checked: {e}"
    if err is None:
        return True, ""
    return False, err.message


# --------------------------------------------------------------------------- probes

_UNICODE = "مرحبا بالعالم"
_EMOJI = "🎉🚀✅"
_LONG = "A" * 10_000
_RTL_LETTERS = "مرحبا"
_E_ACUTE = "e\u0301"  # e + combining accent: 2 characters for JSON Schema, 1 on screen


def _repeat(unit: str, n: int) -> str:
    """Repeat ``unit`` and cut it to exactly ``n`` code points."""
    return (unit * (n // len(unit) + 1))[:n]


def _unicode_length_probes(name: str, mn: Any, mx: Any) -> list[Probe]:
    """Length edges where the ways to count a string disagree.

    JSON Schema counts Unicode code points. Servers often count something else: UTF-16 units
    (JavaScript ``length``, an emoji is 2), UTF-8 bytes (an Arabic letter is 2, an emoji is 4) or
    visible characters (a letter with a combining accent is 1).
    """
    p: list[Probe] = []

    def add(label: str, why: str, value: str, *tags: str) -> None:
        p.append(Probe(name, "boundary", label, why, value, tags=["unicode_length", *tags]))

    if isinstance(mn, int) and mn > 1:
        add(f"length min-1 in emoji ({mn - 1})", f"Below minLength {mn}, but long enough if the server counts "
            "UTF-16 units or bytes.", _repeat("🎉", mn - 1), "lenient")
        add(f"length min with combining accents ({mn})", f"Exactly minLength {mn}, but too short if the server "
            "counts visible characters.", _repeat(_E_ACUTE, mn))
    if isinstance(mx, int) and mx > 0:
        add(f"length max in emoji ({mx})", f"Exactly maxLength {mx}, but too long if the server counts UTF-16 "
            "units or bytes.", _repeat("🎉", mx))
        add(f"length max in Arabic letters ({mx})", f"Exactly maxLength {mx} in right-to-left text, but too long "
            "if the server counts bytes.", _repeat(_RTL_LETTERS, mx))
        add(f"length max+1 with combining accents ({mx + 1})", f"Above maxLength {mx}, but short enough if the "
            "server counts visible characters.", _repeat(_E_ACUTE, mx + 1), "lenient")
    return p


def _date_probes(name: str) -> list[Probe]:
    return [
        Probe(name, "boundary", "leap day 2028-02-29", "Leap-year boundary: 29 Feb in a leap year is a valid date.", "2028-02-29"),
        Probe(name, "boundary", "non-leap 2026-02-29", "Leap-year boundary: 29 Feb in a non-leap year does not exist.", "2026-02-29"),
        Probe(name, "boundary", "2026-02-30", "Day-of-month boundary: February never has 30 days.", "2026-02-30"),
        Probe(name, "boundary", "month 13", "Month upper boundary + 1.", "2026-13-01"),
        Probe(name, "boundary", "month 00", "Month lower boundary - 1.", "2026-00-10"),
        Probe(name, "boundary", "day 00", "Day lower boundary - 1.", "2026-01-00"),
        Probe(name, "boundary", "2026-12-31", "Last day of the year (valid upper boundary).", "2026-12-31"),
        Probe(name, "equivalence", "far past 1900-01-01", "Valid but extreme past date class.", "1900-01-01", semantic_edge=True),
        Probe(name, "equivalence", "far future 9999-12-31", "Valid but extreme future date class.", "9999-12-31", semantic_edge=True),
        Probe(name, "equivalence", "wrong format 15/03/2026", "Invalid format class (DD/MM/YYYY).", "15/03/2026"),
    ]


# One value per class: label, why, value, tags.
#   format_variant: a valid spelling that home-made checks often reject
#   lenient: a sloppy spelling that many parsers repair, so accepting it is a mismatch, not a danger
_EMAIL_CLASSES: list[tuple[str, str, str, list[str]]] = [
    ("valid email", "Valid email class.", "qa.tester@example.com", []),
    ("valid email with plus tag", "Valid email class: + is allowed before the @.", "qa.tester+vetto@example.com",
     ["format_variant"]),
    ("email without @", "Invalid email class.", "not-an-email", []),
    ("email without domain", "Invalid email class.", "qa@", []),
    ("email without local part", "Invalid email class: nothing before the @.", "@example.com", []),
    ("email with two @", "Invalid email class.", "qa@tester@example.com", []),
    ("email with a space", "Invalid email class.", "qa tester@example.com", []),
]
_URI_CLASSES: list[tuple[str, str, str, list[str]]] = [
    ("valid https URL", "Valid URI class.", "https://example.com/a", []),
    ("valid URL with query and fragment", "Valid URI class: query, percent-encoding and fragment.",
     "https://example.com/a?q=x%20y&page=2#top", ["format_variant"]),
    ("not a URI", "Invalid URI class.", "not a url", []),
    ("URL without scheme", "Invalid URI class: a URI starts with a scheme such as https.", "example.com/a", ["lenient"]),
    ("URL with a space", "Invalid URI class: a space must be written as %20.", "https://example.com/a b", ["lenient"]),
]
_FORMAT_CLASSES: dict[str, list[tuple[str, str, str, list[str]]]] = {
    "email": _EMAIL_CLASSES,
    "idn-email": _EMAIL_CLASSES,
    "uri": _URI_CLASSES,
    "url": _URI_CLASSES,
    "uuid": [
        ("valid uuid", "Valid UUID class.", "123e4567-e89b-42d3-a456-426614174000", []),
        ("valid uuid in upper case", "Valid UUID class: upper and lower case mean the same.",
         "123E4567-E89B-42D3-A456-426614174000", ["format_variant"]),
        ("malformed uuid", "Invalid UUID class.", "1234-not-a-uuid", []),
        ("uuid one digit short", "Invalid UUID class: 31 hex digits instead of 32.",
         "123e4567-e89b-42d3-a456-42661417400", []),
        ("uuid with a non-hex digit", "Invalid UUID class: the length is right, but g is not a hex digit.",
         "123e4567-e89b-42d3-a456-42661417400g", []),
        ("uuid without hyphens", "Invalid UUID class: the format requires the hyphens.",
         "123e4567e89b42d3a456426614174000", ["lenient"]),
    ],
    # Every address is from a range reserved for documentation, so a tool that connects to it reaches nobody.
    "ipv4": [
        ("valid IPv4", "Valid IPv4 class.", "192.0.2.10", []),
        ("IPv4 octet 256", "Invalid IPv4 class: an octet goes up to 255.", "192.0.2.256", []),
        ("IPv4 with three octets", "Invalid IPv4 class.", "192.0.2", []),
        ("IPv4 with five octets", "Invalid IPv4 class.", "192.0.2.10.1", []),
        ("IPv6 address", "Invalid class for ipv4: the other address family.", "2001:db8::1", []),
        ("IPv4 with a leading zero", "Invalid IPv4 class: some parsers read 010 as octal 8, others as 10.",
         "192.0.2.010", ["lenient"]),
    ],
}


def _format_probes(name: str, fmt: str) -> list[Probe]:
    return [Probe(name, "equivalence", label, why, value, tags=list(tags))
            for label, why, value, tags in _FORMAT_CLASSES.get(fmt, [])]


def _with_declared_null(node: Any) -> Any:
    """The same schema, with null spelled out where the author clearly meant to allow it.

    ``nullable: true`` is OpenAPI and unknown to JSON Schema. ``type: [string, null]`` next to an enum without null
    forbids null on paper only. Reporting a server that accepts null there would be noise.
    """
    if isinstance(node, list):
        return [_with_declared_null(x) for x in node]
    if not isinstance(node, dict):
        return node
    out = {k: _with_declared_null(v) for k, v in node.items()}
    types = types_of({"type": node.get("type")})
    if types and (node.get("nullable") is True or "null" in types):
        out["type"] = list(dict.fromkeys([*types, "null"]))
        if isinstance(node.get("enum"), list):
            out["enum"] = [*node["enum"], None]
    return out


def _null_allowed(name: str, schema: dict[str, Any], root: dict[str, Any]) -> bool:
    """Ask the schema itself, so ``$ref``, ``anyOf``, ``allOf`` and enums that contain null are all covered."""
    only_field: dict[str, Any] = {k: root[k] for k in ("$schema", "$defs", "definitions") if k in root}
    only_field["properties"] = {**(root.get("properties") or {}), name: schema}
    return is_valid({name: None}, _with_declared_null(only_field))[0]


def field_probes(name: str, schema: dict[str, Any], root: dict[str, Any], required: bool) -> list[Probe]:
    s = resolve(schema, root)
    ts = types_of(s)
    main = next((t for t in ts if t != "null"), ts[0] if ts else None)
    p: list[Probe] = []

    # ---- numbers
    if main in ("integer", "number"):
        integer = main == "integer"
        step = 1 if integer else 0.01
        lo, hi = s.get("minimum"), s.get("maximum")
        xlo, xhi = s.get("exclusiveMinimum"), s.get("exclusiveMaximum")
        if integer:
            # A schema may write "minimum": 1.0. For an integer field the boundary values must still be sent
            # as 1, not 1.0: many servers turn 1.0 into the text "1.0" (in a URL, a query, an id).
            lo, hi, xlo, xhi = (_int_if_whole(v) for v in (lo, hi, xlo, xhi))
        if isinstance(xlo, bool):  # draft-4 style
            xlo = lo if xlo else None
        if isinstance(xhi, bool):
            xhi = hi if xhi else None
        if isinstance(lo, (int, float)):
            p += [
                Probe(name, "boundary", f"min-1 ({_n(lo - step)})", f"Lower boundary - 1: minimum is {lo}.", _n(lo - step)),
                Probe(name, "boundary", f"min ({lo})", f"Lower boundary: minimum is {lo}, must be accepted.", lo),
                Probe(name, "boundary", f"min+1 ({_n(lo + step)})", "Lower boundary + 1: just inside the range.", _n(lo + step)),
            ]
        if isinstance(xlo, (int, float)):
            p += [
                Probe(name, "boundary", f"exclusive min ({xlo})", f"exclusiveMinimum {xlo} itself must be rejected.", xlo),
                Probe(name, "boundary", f"exclusive min+1 ({_n(xlo + step)})", "First value above exclusiveMinimum.", _n(xlo + step)),
            ]
        if isinstance(hi, (int, float)):
            p += [
                Probe(name, "boundary", f"max-1 ({_n(hi - step)})", "Upper boundary - 1: just inside the range.", _n(hi - step)),
                Probe(name, "boundary", f"max ({hi})", f"Upper boundary: maximum is {hi}, must be accepted.", hi),
                Probe(name, "boundary", f"max+1 ({_n(hi + step)})", f"Upper boundary + 1: maximum is {hi}.", _n(hi + step)),
            ]
        if isinstance(xhi, (int, float)):
            p += [
                Probe(name, "boundary", f"exclusive max ({xhi})", f"exclusiveMaximum {xhi} itself must be rejected.", xhi),
                Probe(name, "boundary", f"exclusive max-1 ({_n(xhi - step)})", "Last value below exclusiveMaximum.", _n(xhi - step)),
            ]
        if not any(isinstance(x, (int, float)) for x in (lo, hi, xlo, xhi)):
            p += [
                Probe(name, "boundary", "zero", "Unconstrained number: zero is the classic edge.", 0, semantic_edge=True),
                Probe(name, "boundary", "negative (-1)", "Unconstrained number: negative values.", -1, semantic_edge=True),
                Probe(name, "boundary", "int32 max + 1", "Integer overflow edge (2^31).", 2**31, semantic_edge=True),
                Probe(name, "boundary", "int64 max", "Integer overflow edge (2^63 - 1).", 2**63 - 1, semantic_edge=True),
            ]
        p += _multiple_of_probes(name, s, integer, [pr.value for pr in p])
        # equivalence classes
        mid, _ = valid_value(s, root)
        p.append(Probe(name, "equivalence", f"valid class ({mid})", "One representative of the valid range.", mid))
        if isinstance(lo, (int, float)):
            p.append(Probe(name, "equivalence", f"far below range ({_n(lo - 100 * step)})", "Representative of the invalid 'below range' class.", _n(lo - 100 * step)))
        if isinstance(hi, (int, float)):
            p.append(Probe(name, "equivalence", f"far above range ({_n(hi + 100 * step)})", "Representative of the invalid 'above range' class.", _n(hi + 100 * step)))
        if integer:
            p.append(Probe(name, "equivalence", "non-integer (2.5)", "Invalid class: fractional value for an integer field.", 2.5))
        p.append(Probe(name, "negative", "numeric string ('7')", "Wrong type: number sent as a string.", "7",
                       tags=["lenient"]))

    # ---- strings
    elif main == "string":
        mn, mx = s.get("minLength"), s.get("maxLength")
        base, _ = valid_value(s, root)
        fill = (str(base) or "a")[:1] or "a"
        if isinstance(mn, int) and mn > 0:
            p += [
                Probe(name, "boundary", f"length min-1 ({mn - 1})", f"Length lower boundary - 1: minLength is {mn}.", fill * (mn - 1)),
                Probe(name, "boundary", f"length min ({mn})", "Length lower boundary.", _pad(base, mn, fill)),
            ]
        if isinstance(mx, int):
            p += [
                Probe(name, "boundary", f"length max ({mx})", "Length upper boundary.", _pad(base, mx, fill)),
                Probe(name, "boundary", f"length max+1 ({mx + 1})", f"Length upper boundary + 1: maxLength is {mx}.", _pad(base, mx + 1, fill)),
            ]
        enum = s.get("enum")
        if isinstance(enum, list) and enum:
            for v in enum[:12]:
                p.append(Probe(name, "equivalence", f"enum class {v!r}", "Each enum value is its own valid class.", v,
                               tags=["enum_value"]))
            p.append(Probe(name, "equivalence", "value outside enum", "Invalid class: a value not in the enum.", "NOT_A_VALID_OPTION"))
            if isinstance(enum[0], str) and enum[0].upper() != enum[0]:
                p.append(Probe(name, "equivalence", f"enum case variant {enum[0].upper()!r}", "Case sensitivity of enum values.", enum[0].upper()))
        fmt = s.get("format")
        if fmt == "date" or (fmt is None and re.search(r"(?i)date|day$|birth|deadline|_on$", name) and not enum):
            probes = _date_probes(name)
            if fmt != "date":
                for pr in probes:
                    pr.semantic_edge = True
            p += probes
        elif isinstance(fmt, str):
            p += _format_probes(name, fmt)
        pattern = s.get("pattern")
        if not enum and not fmt and not pattern and "const" not in s:
            # an enum, a format or a pattern may forbid these characters, so length would not be what is tested
            p += _unicode_length_probes(name, mn, mx)
        if pattern:
            for bad in ["!!!", " ", "\u0000"]:
                try:
                    if not re.search(pattern, bad):
                        p.append(Probe(name, "equivalence", f"pattern mismatch {bad!r}", f"Invalid class: does not match pattern {pattern}.", bad))
                        break
                except re.error:
                    break
        if not enum:
            empty_edge = not (isinstance(mn, int) and mn > 0)
            p += [
                Probe(name, "equivalence", "empty string", "Empty-string class.", "", semantic_edge=empty_edge),
                Probe(name, "equivalence", "whitespace only", "Whitespace-only class: looks filled, is empty.", "   ", semantic_edge=True),
                Probe(name, "equivalence", "Arabic / RTL text", "Non-Latin, right-to-left text class.", _UNICODE, semantic_edge=True),
                Probe(name, "equivalence", "emoji", "Multi-byte emoji class.", _EMOJI, semantic_edge=True),
            ]
            if mx is None:
                p.append(Probe(name, "negative", "10,000 characters", "Oversized input with no maxLength declared.", _LONG, semantic_edge=True))
        p.append(Probe(name, "negative", "number instead of string", "Wrong type: number where a string is expected.", 12345))

    # ---- booleans
    elif main == "boolean":
        p += [
            Probe(name, "equivalence", "true", "Valid class: true.", True),
            Probe(name, "equivalence", "false", "Valid class: false.", False),
            Probe(name, "negative", "string 'true'", "Wrong type: boolean sent as a string.", "true", tags=["lenient"]),
            Probe(name, "negative", "integer 1", "Wrong type: boolean sent as 1.", 1, tags=["lenient"]),
        ]

    # ---- arrays
    elif main == "array":
        item_schema = s.get("items", {}) if isinstance(s.get("items"), dict) else {}
        item, _ = valid_value(item_schema, root)
        mn, mx = s.get("minItems"), s.get("maxItems")
        if isinstance(mn, int):
            if mn > 0:
                p.append(Probe(name, "boundary", f"items min-1 ({mn - 1})", f"Item-count lower boundary - 1: minItems is {mn}.", _items(item, mn - 1)))
            p.append(Probe(name, "boundary", f"items min ({mn})", "Item-count lower boundary.", _items(item, mn, s.get("uniqueItems"))))
        if isinstance(mx, int):
            p += [
                Probe(name, "boundary", f"items max ({mx})", "Item-count upper boundary.", _items(item, mx, s.get("uniqueItems"))),
                Probe(name, "boundary", f"items max+1 ({mx + 1})", f"Item-count upper boundary + 1: maxItems is {mx}.", _items(item, mx + 1, s.get("uniqueItems"))),
            ]
        if not isinstance(mn, int):
            p.append(Probe(name, "equivalence", "empty list", "Empty-collection class.", [], semantic_edge=True))
        if s.get("uniqueItems"):
            p.append(Probe(name, "equivalence", "duplicate items", "Invalid class: uniqueItems is required.", [item, item],
                           tags=["lenient"]))
        p.append(Probe(name, "negative", "single value instead of list", "Wrong type: scalar where a list is expected.", item))

    # ---- objects
    elif main == "object":
        p.append(Probe(name, "negative", "string instead of object", "Wrong type: string where an object is expected.", "{}"))

    # ---- shared
    if required:
        p.append(Probe(name, "negative", "missing required field", f"'{name}' is required; omit it.", MISSING,
                       tags=["missing"]))
    if not ts and _null_allowed(name, schema, root):
        p.append(Probe(name, "negative", "null", "The schema gives no type, so null is allowed; it must not crash.", None,
                       semantic_edge=True))
    elif not _null_allowed(name, schema, root):
        # null on an optional field is commonly read as "not sent": lenient, not dangerous
        p.append(Probe(name, "negative", "null", "Null where the schema does not allow null.", None,
                       tags=[] if required else ["lenient"]))
    if is_reference_field(name, s):
        # made-up values for ids, paths and URLs say nothing about validity in reality
        for pr in p:
            pr.semantic_edge = True
    return p


EXTRA_FIELD, _EXTRA_VALUE = "unexpected_field_xyz", "surprise"


def _dicts_in(value: Any, label: str, keys: tuple[str | int, ...] = ()) -> Iterator[tuple[str, tuple[str | int, ...]]]:
    """Every object inside ``value`` with a readable path ("lines[].item"). Lists are followed into their first item."""
    if isinstance(value, dict):
        yield label, keys
        for k, v in value.items():
            yield from _dicts_in(v, f"{label}.{k}", (*keys, k))
    elif isinstance(value, list) and value:
        yield from _dicts_in(value[0], f"{label}[]", (*keys, 0))


def _with_key(value: Any, keys: tuple[str | int, ...], key: str, new: Any) -> Any:
    """A copy of ``value`` where the object at path ``keys`` has ``key`` set to ``new`` (MISSING removes it)."""
    changed = copy.deepcopy(value)
    node = changed
    for k in keys:
        node = node[k]
    if new is MISSING:
        node.pop(key, None)
    else:
        node[key] = new
    return changed


def _nested_null_probes(name: str, value: Any, base: dict[str, Any], root: dict[str, Any]) -> list[Probe]:
    """Null for each required field inside a nested object, when the schema does not allow null there.

    A field counts as required when the input is valid with it and invalid without it.
    """
    root = _with_declared_null(root)

    def valid(v: Any) -> bool:
        return is_valid({**base, name: v}, root)[0]

    if not valid(value):
        return []
    probes: list[Probe] = []
    for label, keys in _dicts_in(value, name):
        node = value
        for k in keys:
            node = node[k]
        for key in node:
            with_null = _with_key(value, keys, key, None)
            if not valid(with_null) and not valid(_with_key(value, keys, key, MISSING)):
                probes.append(Probe(name, "negative", f"null in {label}.{key}",
                                    f"'{label}.{key}' is required and the schema does not allow null.", with_null))
    return probes


def _nested_extra_probes(name: str, value: Any, base: dict[str, Any], root: dict[str, Any]) -> list[Probe]:
    """One extra field in each nested object that is closed (``additionalProperties: false``).

    The schema itself is asked: the input is valid without the extra field and invalid with it. This also covers
    objects behind ``$ref``, ``anyOf`` and ``allOf``.
    """
    if not is_valid({**base, name: value}, root)[0]:
        return []
    probes: list[Probe] = []
    for label, keys in _dicts_in(value, name):
        node = value
        for k in keys:
            node = node[k]
        # a map such as {"type": "object", "additionalProperties": {"type": "integer"}} takes new names, only
        # not every value, so the object counts as closed when no kind of value is allowed
        samples = [_EXTRA_VALUE, 1, True, None, [], {}, *node.values()]
        if any(is_valid({**base, name: _with_key(value, keys, EXTRA_FIELD, x)}, root)[0] for x in samples):
            continue
        probes.append(Probe(name, "negative", f"unknown extra field in {label}",
                            f"The schema closes '{label}' (additionalProperties is false): unknown fields must be rejected.",
                            _with_key(value, keys, EXTRA_FIELD, _EXTRA_VALUE), tags=["lenient"]))
    return probes


_EXAMPLES: ContextVar[dict[str, dict[str, Any]]] = ContextVar("examples")  # scans that run at the same time keep their own


def set_examples(examples: dict[str, dict[str, Any]]) -> None:
    """Known-good inputs per tool (from config ``examples``). Real test data beats generated data."""
    _EXAMPLES.set(dict(examples or {}))


def tool_probes(input_schema: dict[str, Any], tool_name: str | None = None) -> ToolProbes:
    root = input_schema or {"type": "object", "properties": {}}
    root_r = resolve(root, root)
    if isinstance(root_r.get("allOf"), list):
        root_r = flatten_all_of(root_r, root)
    props: dict[str, Any] = root_r.get("properties", {}) or {}
    required = set(root_r.get("required", []) or [])

    base: dict[str, Any] = {}
    confident = True
    for name in props:
        if name in required:
            v, c = valid_value(props[name], root)
            base[name] = v
            confident = confident and c
    refs = [n for n in required if is_reference_field(n, resolve(props.get(n, {}), root))]
    examples = _EXAMPLES.get({}).get(tool_name or "")
    if examples is not None:
        base = {**base, **copy.deepcopy(examples)}
        confident = True
        refs = []
    ok, why = is_valid(base, root)
    notes: list[str] = []
    if not ok:
        confident = False
        notes.append(f"Could not build a schema-valid base input ({why}); 'must accept' checks downgraded.")

    probes: list[Probe] = []
    for name, sub in props.items():
        field = field_probes(name, sub, root, name in required)
        sample = (examples or {}).get(name)
        if isinstance(sample, list) and sample:
            # item-count boundaries: fill the list with real items from the example, not generated ones
            unique = bool(resolve(sub, root).get("uniqueItems"))
            for pr in field:
                if pr.technique == "boundary" and pr.label.startswith("items ") and isinstance(pr.value, list) \
                        and (not unique or len(pr.value) <= len(sample)):
                    pr.value = [copy.deepcopy(sample[i % len(sample)]) for i in range(len(pr.value))]
        probes += field
        nested = base[name] if name in base else valid_value(sub, root)[0]
        probes += _nested_null_probes(name, nested, base, root)
        probes += _nested_extra_probes(name, nested, base, root)
        # optional fields: also include them with a valid value (equivalence: 'optional present')
        if name not in required:
            v, sure = valid_value(sub, root)
            sub_r = resolve(sub, root)
            known = bool(sub_r.get("enum")) or "const" in sub_r or bool(set(types_of(sub_r)) & {"integer", "number", "boolean"}) \
                or sub_r.get("format") in ("date", "date-time", "email", "uuid")
            probes.append(Probe(name, "equivalence", "optional field present", f"Optional field '{name}' supplied with a valid value.", v,
                                semantic_edge=not (sure and known)))

    if required:
        probes.append(Probe("", "negative", "empty arguments {}", "All required fields missing at once.", whole_args={},
                            tags=["missing"]))
    if root_r.get("additionalProperties") is False:
        probes.append(Probe("", "negative", "unknown extra field", "additionalProperties is false: unknown fields must be rejected.",
                            extra_field=(EXTRA_FIELD, _EXTRA_VALUE), tags=["lenient"]))
    else:
        probes.append(Probe("", "negative", "unknown extra field", "Unknown field sent; it should be ignored or rejected, never crash.",
                            extra_field=(EXTRA_FIELD, _EXTRA_VALUE), semantic_edge=True))
    return ToolProbes(base_args=base, base_confident=confident, probes=probes, notes=notes, reference_fields=refs)


def apply_probe(base: dict[str, Any], probe: Probe) -> dict[str, Any]:
    if probe.whole_args is not None:
        return copy.deepcopy(probe.whole_args)
    args = copy.deepcopy(base)
    if probe.extra_field:
        args[probe.extra_field[0]] = probe.extra_field[1]
        return args
    if probe.value is MISSING:
        args.pop(probe.field, None)
    else:
        args[probe.field] = copy.deepcopy(probe.value)
    return args


def expectation_for(args: dict[str, Any], schema: dict[str, Any], probe: Probe, base_confident: bool,
                    reference_fields: list[str] | None = None) -> tuple[Expectation, str]:
    valid, why = is_valid(args, schema or {"type": "object"})
    if not valid:
        return Expectation.REJECT, why
    if probe.semantic_edge or not base_confident:
        return Expectation.ANY, "schema allows it; any graceful outcome is acceptable"
    if reference_fields:
        return Expectation.ANY, (f"valid per schema, but {reference_fields[0]!r} must reference something that exists; "
                                 "add real test data in config 'examples' to assert acceptance")
    return Expectation.ACCEPT, "valid per the tool's own schema"


# ------------------------------------------------------------------------- helpers


def _int_if_whole(v: Any) -> Any:
    return int(v) if isinstance(v, float) and not isinstance(v, bool) and v.is_integer() else v


def _n(v: float | int) -> float | int:
    return round(v, 6) if isinstance(v, float) else v


def _pad(base: Any, n: int, fill: str) -> str:
    b = str(base) if base is not None else ""
    if len(b) >= n:
        return b[:n]
    return b + fill * (n - len(b))


def _items(item: Any, n: int, unique: bool | None = None) -> list[Any]:
    out: list[Any] = []
    for i in range(max(0, n)):
        if unique and isinstance(item, (int, float)) and not isinstance(item, bool):
            out.append(item + i)
        elif unique and isinstance(item, str):
            out.append(f"{item}{i}")
        else:
            out.append(copy.deepcopy(item))
    return out
