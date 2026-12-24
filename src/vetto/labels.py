"""Export a run for human labeling with errorbar, so vetto's own precision can be measured.

Two files, in errorbar's format (https://github.com/mustafasabahy/errorbar):

- ``queue.jsonl``: one case per line with ``id``, ``input`` (what vetto sent) and ``output`` (what it
  saw and concluded), for ``errorbar label``.
- ``predictions.jsonl``: vetto's verdict per case, ``pass`` false for a finding, with the technique as
  the criterion and the evidence level.

Every finding is exported, plus a seeded random sample of passing cases, so both how often a finding is
real and how often vetto misses a real problem can be estimated. The label question is: "Does the
server behave correctly here?" (yes = pass).
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

from vetto.baseline import fingerprint
from vetto.core.models import CaseResult, RunResult, Verdict

QUESTION = "PASS if the server behaves correctly for this input (vetto's finding, if any, is wrong)."


def _calls(r: CaseResult) -> list[dict[str, Any]]:
    run0 = r.runs[0] if r.runs else None
    steps = run0.observation.steps if run0 else []
    return [{"tool": s.call.tool, "arguments": s.call.arguments,
             "result": (s.record.result_text or s.record.protocol_error or "")[:600],
             "is_error": s.record.is_error, "timed_out": s.record.timed_out} for s in steps]


def export(run: RunResult, out_dir: str | Path, passes: int = 20, seed: int = 0, server: str = "") -> tuple[int, int]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    findings = [r for r in run.results if r.verdict in (Verdict.FAIL, Verdict.FLAKY)]
    ok = [r for r in run.results if r.verdict == Verdict.PASS and not r.case.meta.get("static")]
    sample = random.Random(seed).sample(ok, min(passes, len(ok)))
    queue, preds = [], []
    for r in findings + sample:
        rid = f"{server + ':' if server else ''}{r.fingerprint or fingerprint(r.case)}"
        finding = r.verdict != Verdict.PASS
        queue.append({"id": rid, "input": {"case": r.case.title, "why": r.case.rationale, "calls": _calls(r)},
                      "output": {"vetto": "FINDING" if finding else "no finding", "expected": r.expected,
                                 "actual": r.actual, "reproduce": r.reproduce}})
        preds.append({"id": rid, "pass": not finding, "criterion": r.case.technique,
                      "evidence": r.evidence.value if r.evidence else None,
                      "sample": "all findings" if finding else "random"})
    for name, rows in (("queue.jsonl", queue), ("predictions.jsonl", preds)):
        with (out / name).open("a", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return len(findings), len(sample)
