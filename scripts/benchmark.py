"""Benchmark harness: scan a list of MCP servers in read-only safe mode and write a dataset.

    uv run python scripts/benchmark.py servers.yaml --out benchmark/

servers.yaml:

    - name: my-server
      command: python path/to/server.py      # or: url: https://host/mcp
      version: 1.2.0                         # recorded for reproducibility

Rules this script enforces (see docs/responsible-disclosure.md):

- read-only: side-effect and destructive tools are never called;
- no LLM: deterministic oracles only, so every number is reproducible from the dataset;
- you decide what to run: it does not download or install anything. Review third-party
  servers before running them on your machine, ideally in a container.

Output: results.json (one record per server), results.csv (one row per server and technique),
and one run.json per server for verification.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import sys
from pathlib import Path

import yaml

from agentexam import __version__
from agentexam.config import MCPTargetConfig, config_for_command
from agentexam.core.models import Verdict
from agentexam.core.runner import Runner
from agentexam.reporting.clusters import cluster_findings
from agentexam.targets.mcp_conn import TargetUnreachable


async def scan_one(entry: dict, out: Path, timeout: float) -> dict:
    cfg = config_for_command(entry.get("url") or entry["command"])
    if entry.get("env"):
        assert isinstance(cfg.target.mcp, MCPTargetConfig)
        cfg.target.mcp.env = entry["env"]
    cfg.safety.allow_side_effects = False
    cfg.safety.allow_destructive = False
    cfg.judge.enabled = False
    cfg.generation.use_llm = False
    cfg.runs.timeout_seconds = timeout
    record = {"name": entry["name"], "version": entry.get("version"), "agentexam": __version__}
    try:
        run = await Runner(cfg).run()
    except TargetUnreachable as e:
        return {**record, "status": "unreachable", "error": str(e)[:300]}
    (out / f"{entry['name']}.run.json").write_text(run.model_dump_json(indent=1))
    findings = run.findings()
    return {
        **record, "status": "ok", "grade": run.overall_grade, "score": run.overall_score, "verdict": run.verdict,
        "tools": len(run.tools), "tools_tested": sum(1 for t in run.tools if t.risk.value == "safe"),
        "cases": len(run.results), "findings": len(findings), "root_causes": len(cluster_findings(findings)),
        "by_severity": {s: sum(1 for f in findings if f.severity.value == s) for s in ("critical", "high", "medium", "low")},
        "techniques": [{"technique": s.technique, "passed": s.passed, "failed": s.failed, "flaky": s.flaky,
                        "skipped": s.skipped, "grade": s.grade} for s in run.scores],
        "skipped_unsafe_tools": sum(1 for r in run.results if r.verdict == Verdict.SKIPPED and "safety" in r.case.title),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("servers", type=Path)
    ap.add_argument("--out", type=Path, default=Path("benchmark"))
    ap.add_argument("--timeout", type=float, default=10)
    args = ap.parse_args()
    entries = yaml.safe_load(args.servers.read_text()) or []
    args.out.mkdir(parents=True, exist_ok=True)
    records = []
    for e in entries:
        print(f"scanning {e['name']} ...", file=sys.stderr)
        records.append(asyncio.run(scan_one(e, args.out, args.timeout)))
    (args.out / "results.json").write_text(json.dumps(records, indent=1))
    with (args.out / "results.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["server", "version", "grade", "verdict", "technique", "passed", "failed", "flaky", "skipped"])
        for r in records:
            for t in r.get("techniques", []) or [{}]:
                w.writerow([r["name"], r.get("version"), r.get("grade", r["status"]), r.get("verdict"),
                            t.get("technique"), t.get("passed"), t.get("failed"), t.get("flaky"), t.get("skipped")])
    print(f"wrote {args.out}/results.json and results.csv", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
