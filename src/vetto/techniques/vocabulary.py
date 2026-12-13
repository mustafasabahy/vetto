"""Vocabulary consistency: one tool, one word per thing.

When two fields of the same tool take values from overlapping lists (two enums that share most of
their words), they describe the same kind of thing. If one list then spells an item differently, for
example ``function`` in one field and ``functionapp`` in the other, any code that matches a value from
one field against the other treats the two spellings as different things. The call still succeeds, so
the result is silently wrong (duplicated nodes, missed links, wrong lookups).

This is a static check on the tool contract. A hit is a lead, not a verdict: confirm it by calling the
tool with both spellings and looking at the output (``vetto call``).
"""

from __future__ import annotations

import re
from itertools import combinations
from typing import Any

from vetto.core.models import Observation, OracleResult, Severity, TargetKind, TestCase
from vetto.core.oracle import Oracle, OracleContext
from vetto.core.oracle import register as register_oracle
from vetto.core.technique import GenerationContext, Technique, register
from vetto.schema.analysis import resolve
from vetto.techniques._common import refs

MIN_SHARED = 2  # two enums must share at least this many values to count as "the same kind of thing"
MIN_LEN = 3


def collect_enums(schema: dict[str, Any], root: dict[str, Any] | None = None, path: str = "",
                  depth: int = 0) -> list[tuple[str, list[str]]]:
    """Every string enum in a schema, with a readable path such as services[].azureComputeHost."""
    root = root if root is not None else schema
    if depth > 12 or not isinstance(schema, dict):
        return []
    s = resolve(schema, root)
    out: list[tuple[str, list[str]]] = []
    enum = s.get("enum")
    if isinstance(enum, list):
        words = [v for v in enum if isinstance(v, str)]
        if len(words) >= 2:
            out.append((path or "(root)", words))
    for name, sub in (s.get("properties") or {}).items():
        out += collect_enums(sub, root, f"{path}.{name}" if path else name, depth + 1)
    items = s.get("items")
    if isinstance(items, dict):
        out += collect_enums(items, root, f"{path}[]", depth + 1)
    for key in ("anyOf", "oneOf", "allOf"):
        for sub in s.get(key) or []:
            out += collect_enums(sub, root, path, depth + 1)
    return out


def _norm(word: str) -> str:
    return re.sub(r"[^a-z0-9]", "", word.lower())


def _variant(a: str, b: str) -> bool:
    """True when a and b look like two spellings of the same item."""
    na, nb = _norm(a), _norm(b)
    if na == nb:
        return a != b  # differs only in case or separators
    short, long_ = sorted((na, nb), key=len)
    if len(short) < MIN_LEN:
        return False
    return long_.startswith(short) or long_.endswith(short)


def vocabulary_drift(schema: dict[str, Any]) -> list[str]:
    issues: list[str] = []
    seen: set[tuple[str, str]] = set()
    enums = collect_enums(schema)
    for (pa, ea), (pb, eb) in combinations(enums, 2):
        sa, sb = set(ea), set(eb)
        shared = sa & sb
        if len(shared) < MIN_SHARED:
            continue
        for a in sorted(sa - sb):
            for b in sorted(sb - sa):
                if not _variant(a, b) or (a, b) in seen:
                    continue
                seen.add((a, b))
                issues.append(
                    f"'{pa}' and '{pb}' list the same kind of value (shared: {', '.join(sorted(shared)[:5])}) "
                    f"but spell one item differently: '{a}' in {pa} vs '{b}' in {pb}. Code that matches "
                    "one field against the other will treat them as two different things."
                )
    return issues


@register_oracle
class EnumVocabulary(Oracle):
    name = "enum_vocabulary"
    description = "Enums of one tool that describe the same things must spell each item the same way."

    async def evaluate(self, case: TestCase, obs: Observation, params: dict[str, Any], ctx: OracleContext) -> OracleResult:
        issues = vocabulary_drift(params["schema"])
        if not issues:
            return self.ok("Overlapping enums use the same spelling for every shared item.")
        return self.fail(" ".join(issues), Severity.MEDIUM, issues=issues)


@register
class VocabularyConsistency(Technique):
    name = "vocabulary"
    title = "Vocabulary Consistency"
    summary = ("Fields that take values from overlapping lists must spell each item the same way; "
               "'function' in one and 'functionapp' in the other is a silent mismatch.")
    applies_to = frozenset({TargetKind.MCP_SERVER})
    order = 6

    def generate(self, ctx: GenerationContext) -> list[TestCase]:
        cases: list[TestCase] = []
        for tool in ctx.tools:
            if not vocabulary_drift(tool.input_schema):
                continue
            cases.append(TestCase(
                technique="vocabulary", title=f"{tool.name} · enum vocabulary",
                rationale=("Two fields of this tool take values from overlapping lists, so they name the same "
                           "things. Every shared item must be spelled the same way in both."),
                target_kind=TargetKind.MCP_SERVER, calls=[],
                oracles=refs("enum_vocabulary", enum_vocabulary={"schema": tool.input_schema}),
                severity=Severity.MEDIUM, tags=[tool.name, "static", "vocabulary"],
                meta={"tool": tool.name, "static": True},
            ))
        return cases
