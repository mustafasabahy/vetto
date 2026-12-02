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
and <name>/run.json + <name>/report.html per server for verification.

Per-server options: env, allow, deny, timeout, repeats, max_cases, examples (real inputs per tool), and
security: false for servers that call a third-party service (no attack payloads are sent there).
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import sys
from pathlib import Path

import yaml

from vetto import __version__
from vetto.config import MCPTargetConfig, config_for_command
from vetto.core.models import RunResult, Verdict
from vetto.core.runner import Runner
from vetto.reporting.clusters import cluster_findings
from vetto.targets.mcp_conn import TargetUnreachable


async def scan_one(entry: dict, out: Path, timeout: float) -> dict:
    cfg = config_for_command(entry.get("url") or entry["command"])
    assert isinstance(cfg.target.mcp, MCPTargetConfig)
    if entry.get("env"):
        cfg.target.mcp.env = entry["env"]
    cfg.safety.allow_side_effects = False
    cfg.safety.allow_destructive = False
    # a tool may be allowed explicitly when it only touches the benchmark's own sandbox
    cfg.safety.tool_allowlist = list(entry.get("allow", []))
    cfg.safety.tool_denylist = list(entry.get("deny", []))
    # servers backed by a third-party service get no attack payloads: we only test systems we may test
    cfg.safety.allow_security_payloads = entry.get("security", True)
    cfg.judge.enabled = False
    cfg.generation.use_llm = False
    network = entry.get("security") is False  # backed by a public API: be gentle, allow slow answers
    cfg.runs.timeout_seconds = entry.get("timeout", max(timeout, 30) if network else timeout)
    cfg.runs.concurrency_stress = entry.get("concurrency_stress", not network)
    cfg.runs.flakiness_repeats = entry.get("repeats", 3)
    cfg.runs.max_cases_per_tool = entry.get("max_cases", 60)
    cfg.examples = entry.get("examples", {})
    cfg.report.output_dir = str(out / entry["name"])
    cfg.report.formats = ["html", "json"]
    record = {"name": entry["name"], "group": entry.get("group"), "version": entry.get("version"),
              "vetto": __version__, "security_payloads": cfg.safety.allow_security_payloads}
    try:
        run = await Runner(cfg).run()
    except TargetUnreachable as e:
        return {**record, "status": "unreachable", "error": str(e)[:300]}
    from vetto.reporting import write_reports

    _drop_rate_limited(run)
    write_reports(run, cfg)
    return summarize(record, run)


_RATE_LIMITED = ("status code 429", "Too Many Requests", "rate limit")


def _drop_rate_limited(run: RunResult) -> None:
    """An upstream 429 says nothing about the server under test: count those cases as skipped."""
    from vetto.core.scoring import score_run

    changed = False
    for r in run.results:
        if r.verdict in (Verdict.FAIL, Verdict.FLAKY) and any(s in (r.actual or "") for s in _RATE_LIMITED):
            r.verdict, r.skip_reason, changed = Verdict.SKIPPED, "upstream rate limit (HTTP 429)", True
    if changed:
        score_run(run)


def summarize(record: dict, run: RunResult) -> dict:
    findings = run.findings()
    executed = {c.tool for r in run.results if r.verdict != Verdict.SKIPPED and not r.case.meta.get("static")
                for c in r.case.calls}
    return {
        **record, "status": "ok", "grade": run.overall_grade, "score": run.overall_score, "verdict": run.verdict,
        "tools": len(run.tools), "tools_tested": len(executed & {t.name for t in run.tools}),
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
    ap.add_argument("--resummarize", action="store_true",
                    help="rebuild results.json/csv from the run.json files already in --out, without scanning")
    args = ap.parse_args()
    entries = yaml.safe_load(os.path.expandvars(args.servers.read_text())) or []  # $BENCH etc.
    args.out.mkdir(parents=True, exist_ok=True)
    records = []
    for e in entries:
        if args.resummarize:
            run = RunResult.model_validate_json((args.out / e["name"] / "run.json").read_text())
            _drop_rate_limited(run)
            (args.out / e["name"] / "run.json").write_text(run.model_dump_json(indent=1))
            records.append(summarize({"name": e["name"], "group": e.get("group"), "version": e.get("version"),
                                      "vetto": __version__,
                                      "security_payloads": e.get("security", True)}, run))
            continue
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
