"""Consistency: producer-to-validator checks and validator sweeps.

Two tools that belong together must agree. If one tool (or another server from the same vendor)
generates an artifact, the validator that is meant to check such artifacts must accept it.

A sweep keeps a known-good artifact fixed and varies one field over a list of values, for example
every supported version number. The rest of the file does not change, so a flip from valid to invalid
points at the validator, not at the artifact. A flip is a candidate finding: it still needs a reliable
expected result, which the person who configures the sweep supplies by choosing values that should
all be accepted.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

from vetto.config import ConsistencyCheck
from vetto.core.models import Expectation, Severity, TargetKind, TestCase, ToolCall
from vetto.core.technique import GenerationContext, Technique, register
from vetto.techniques._common import refs


def _set_path(doc: Any, path: str, value: Any) -> None:
    parts = path.split(".")
    cur = doc
    for p in parts[:-1]:
        cur = cur[int(p)] if isinstance(cur, list) else cur.setdefault(p, {})
    last = parts[-1]
    if isinstance(cur, list):
        cur[int(last)] = value
    else:
        cur[last] = value


def _sweep_values(check: ConsistencyCheck) -> list[Any]:
    values: list[Any] = list(check.sweep_values)
    if check.sweep_values_file:
        data = json.loads(Path(check.sweep_values_file).expanduser().read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data = [v for v in data.values() if isinstance(v, (str, int, float))]
        values.extend(data)
    seen: set[str] = set()
    out = []
    for v in values:
        key = json.dumps(v)
        if key not in seen:
            seen.add(key)
            out.append(v)
    return out


def _slug(value: Any) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(value))[:60] or "v"


@register
class ConsistencyTesting(Technique):
    name = "consistency"
    title = "Consistency (producer vs validator)"
    summary = ("A known-good artifact must pass the validator meant for it; varying one field over values that "
               "should all be accepted must not flip the verdict.")
    applies_to = frozenset({TargetKind.MCP_SERVER})
    order = 75

    def generate(self, ctx: GenerationContext) -> list[TestCase]:
        checks = ctx.config.consistency
        if not checks:
            return []
        allowed = {t.name for t in ctx.callable_tools()}
        known = {t.name for t in ctx.tools}
        cases: list[TestCase] = []
        for check in checks:
            if check.validator not in known:
                ctx.notes.append(f"Consistency '{check.name}': validator tool {check.validator!r} is not on this server.")
                continue
            if check.validator not in allowed:
                ctx.notes.append(f"Consistency '{check.name}': validator {check.validator!r} is not allowed by the "
                                 "safety settings, so it was not called.")
                continue
            artifact = Path(check.artifact).expanduser().resolve()
            try:
                doc = json.loads(artifact.read_text(encoding="utf-8"))
            except (OSError, ValueError) as e:
                ctx.notes.append(f"Consistency '{check.name}': cannot read artifact {artifact}: {e}")
                continue
            base_args = {**check.args, check.arg: str(artifact)}
            oracle_params = {"valid_when": check.valid_when}
            source = f" (produced by {check.produced_by})" if check.produced_by else ""
            cases.append(TestCase(
                technique="consistency", title=f"{check.validator} · {check.name}: known-good artifact",
                rationale=f"The artifact {artifact.name}{source} is known to be good, so the validator must accept it.",
                target_kind=TargetKind.MCP_SERVER,
                calls=[ToolCall(tool=check.validator, arguments=base_args, expect=Expectation.ANY, label="known-good")],
                oracles=refs("no_crash", "validator_accepts", validator_accepts=oracle_params),
                severity=Severity.HIGH, tags=[check.validator, "consistency"],
                meta={"check": check.name},
            ))
            if not check.sweep_field:
                continue
            values = _sweep_values(check)
            if not values:
                ctx.notes.append(f"Consistency '{check.name}': sweep_field set but no sweep values.")
                continue
            workdir = Path(check.workdir or Path(ctx.config.report.output_dir) / "consistency").expanduser()
            workdir = (workdir / _slug(check.name)).resolve()
            workdir.mkdir(parents=True, exist_ok=True)
            calls: list[ToolCall] = []
            for value in values:
                variant = copy.deepcopy(doc)
                try:
                    _set_path(variant, check.sweep_field, value)
                except (KeyError, IndexError, ValueError, TypeError) as e:
                    ctx.notes.append(f"Consistency '{check.name}': cannot set {check.sweep_field}: {e}")
                    calls = []
                    break
                vpath = workdir / f"{_slug(check.sweep_field)}={_slug(value)}{artifact.suffix or '.json'}"
                vpath.write_text(json.dumps(variant, indent=2, ensure_ascii=False), encoding="utf-8")
                calls.append(ToolCall(tool=check.validator, arguments={**check.args, check.arg: str(vpath)},
                                      expect=Expectation.ANY, label=str(value)))
            if not calls:
                continue
            cases.append(TestCase(
                technique="consistency",
                title=f"{check.validator} · {check.name}: sweep {check.sweep_field} over {len(calls)} values",
                rationale=(f"Sweep: the same artifact with only '{check.sweep_field}' changed, over {len(calls)} values "
                           "that should all be accepted. Everything else is identical, so every verdict must match."),
                target_kind=TargetKind.MCP_SERVER,
                calls=calls,
                oracles=refs("no_crash", "validator_sweep_consistent",
                             validator_sweep_consistent={**oracle_params, "field": check.sweep_field}),
                severity=Severity.HIGH, tags=[check.validator, "consistency", "sweep"],
                meta={"check": check.name, "workdir": str(workdir)},
            ))
        return cases
