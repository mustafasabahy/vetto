"""vetto command line."""

from __future__ import annotations

import asyncio
import json
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

import typer
import yaml
from rich.console import Console
from rich.markup import escape
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeElapsedColumn,
)
from rich.table import Table

from vetto import __version__
from vetto.config import ALL_TECHNIQUES, Config, ConfigError, config_for_command, load_config

app = typer.Typer(add_completion=False, no_args_is_help=True, rich_markup_mode="rich",
                  help="Put your MCP server or AI agent through a QA exam: boundary values, equivalence classes, "
                       "state transitions, fault injection, metamorphic testing and more.")
console = Console()
err = Console(stderr=True)

EXIT_OK, EXIT_FINDINGS, EXIT_INTERNAL, EXIT_CONFIG, EXIT_UNREACHABLE = 0, 1, 2, 3, 4


def _version(v: bool) -> None:
    if v:
        console.print(f"vetto {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[bool, typer.Option("--version", callback=_version, is_eager=True,
                                          help="Print the vetto version and exit")] = False,
) -> None:
    pass


def parse_env(pairs: list[str] | None) -> dict[str, str]:
    env: dict[str, str] = {}
    for pair in pairs or []:
        key, sep, value = pair.partition("=")
        if not sep or not key.strip():
            raise typer.BadParameter(f"expected KEY=VALUE, got {pair!r}", param_hint="--env")
        env[key.strip()] = value
    return env


def _resolve_config(target: str | None, config: Path | None, **flags: Any) -> Config:
    try:
        if config is not None:
            cfg = load_config(config)
        elif target and (target.endswith((".yaml", ".yml")) and Path(target).exists()):
            cfg = load_config(target)
        elif target:
            cfg = config_for_command(target)
        elif Path("vetto.yaml").exists():
            cfg = load_config("vetto.yaml")
        else:
            err.print("[red]No target.[/] Pass a command/URL, a config file, or run [bold]vetto init[/].")
            raise typer.Exit(EXIT_CONFIG)
    except ConfigError as e:
        # Escape so brackets in the message are not read as Rich markup.
        err.print(f"[red]Config error:[/] {escape(str(e))}")
        raise typer.Exit(EXIT_CONFIG) from e
    if flags.get("env") and cfg.target.mcp is not None:
        cfg.target.mcp.env = {**cfg.target.mcp.env, **parse_env(flags["env"])}
    if flags.get("techniques"):
        cfg.techniques = [t.strip() for t in flags["techniques"].split(",") if t.strip()]
    for key in ("allow_side_effects", "allow_destructive"):
        if flags.get(key):
            setattr(cfg.safety, key, True)
    if flags.get("repeats"):
        cfg.runs.flakiness_repeats = flags["repeats"]
    if flags.get("timeout"):
        cfg.runs.timeout_seconds = flags["timeout"]
    if flags.get("seed") is not None:
        cfg.runs.seed = flags["seed"]
    if flags.get("output"):
        cfg.report.output_dir = str(flags["output"])
    if flags.get("fail_on"):
        cfg.report.fail_on = flags["fail_on"]
    if flags.get("fail_evidence"):
        cfg.report.fail_evidence = _fail_evidence(flags["fail_evidence"])
    if flags.get("baseline"):
        cfg.report.baseline = str(flags["baseline"])
    if flags.get("formats"):
        cfg.report.formats = [f.strip() for f in flags["formats"].split(",")]  # type: ignore[misc]
    if flags.get("cassette"):
        cfg.cassette.mode = flags["cassette"]
    if flags.get("no_llm"):
        cfg.judge.enabled = False
        cfg.generation.use_llm = False
    return cfg


def _execute(cfg: Config, plan: Path | None = None) -> int:
    from vetto.core.cost import BudgetExceeded
    from vetto.core.models import TestCase
    from vetto.core.runner import Runner
    from vetto.core.scoring import exit_code
    from vetto.reporting import write_reports
    from vetto.reporting.terminal import print_report
    from vetto.targets.mcp_conn import TargetUnreachable

    if cfg.report.baseline:
        from vetto.baseline import LockError, read_lock

        try:
            read_lock(cfg.report.baseline)
        except LockError as e:
            err.print(f"[red]Config error:[/] {escape(str(e))}")
            return EXIT_CONFIG
    cases = None
    if plan is not None:
        data = yaml.safe_load(plan.read_text()) or {}
        cases = [TestCase.model_validate(c) for c in data.get("cases", [])]

    with Progress(SpinnerColumn(), TextColumn("[bold]{task.description}"), BarColumn(), MofNCompleteColumn(),
                  TimeElapsedColumn(), console=err, transient=True) as prog:
        task = prog.add_task("starting", total=None)

        def progress(msg: str, i: int, n: int) -> None:
            prog.update(task, description=msg[:60], completed=i, total=n or None)

        try:
            run = asyncio.run(Runner(cfg, progress).run(cases))
        except TargetUnreachable as e:
            prog.stop()
            err.print(f"[red]Target unreachable:[/] {escape(str(e))}")
            return EXIT_UNREACHABLE
        except BudgetExceeded as e:
            prog.stop()
            err.print(f"[red]{escape(str(e))}[/]")
            return EXIT_INTERNAL
    paths = write_reports(run, cfg)
    if "terminal" in cfg.report.formats:
        print_report(run, console)
    for kind, p in paths.items():
        console.print(f"[dim]{kind}:[/] {p}")
    return exit_code(run, cfg.report.fail_on, cfg.report.fail_evidence)


Target = Annotated[str | None, typer.Argument(help="MCP server command (quoted), http(s) URL, or vetto.yaml")]
ConfigOpt = Annotated[Path | None, typer.Option("--config", "-c", help="Path to vetto.yaml")]
EnvOpt = Annotated[list[str] | None, typer.Option(
    "--env", "-e", help="KEY=VALUE for the server process, repeatable. A stdio server does not inherit your shell "
                        "environment, so pass what it needs here.")]
BaselineOpt = Annotated[Path | None, typer.Option(
    "--baseline", help="vetto.lock.json from 'vetto lock': findings listed there do not fail the run")]
TechOpt = Annotated[str | None, typer.Option("--techniques", "-t", help=f"Comma list. Default: all ({','.join(ALL_TECHNIQUES)})")]


@app.command()
def scan(
    target: Target = None,
    config: ConfigOpt = None,
    techniques: TechOpt = None,
    allow_side_effects: Annotated[bool, typer.Option("--allow-side-effects", help="Also call tools that may write data (sandbox only!)")] = False,
    allow_destructive: Annotated[bool, typer.Option("--allow-destructive", help="Also call tools that may delete data (sandbox only!)")] = False,
    repeats: Annotated[int | None, typer.Option(help="Repeats for the flakiness technique")] = None,
    timeout: Annotated[float | None, typer.Option(help="Per-call timeout in seconds")] = None,
    seed: Annotated[int | None, typer.Option(help="Random seed")] = None,
    output: Annotated[Path | None, typer.Option("--output", "-o", help="Report directory")] = None,
    formats: Annotated[str | None, typer.Option(help="terminal,html,json,junit,sarif,badge,markdown")] = None,
    fail_on: Annotated[str | None, typer.Option(help="critical|high|medium|low|never")] = None,
    fail_evidence: Annotated[str | None, typer.Option(
        help="proven|likely|advice: the weakest evidence that may fail the run (default proven)")] = None,
    cassette: Annotated[str | None, typer.Option(help="off|record|replay|replay_tools")] = None,
    no_llm: Annotated[bool, typer.Option("--no-llm", help="Never call an LLM (rule-based oracles only)")] = False,
    env: EnvOpt = None,
    baseline: BaselineOpt = None,
) -> None:
    """Generate test cases from the target's own contract, run them, and print the Report Card."""
    cfg = _resolve_config(target, config, env=env, techniques=techniques, allow_side_effects=allow_side_effects,
                          allow_destructive=allow_destructive, repeats=repeats, timeout=timeout, seed=seed,
                          output=output, formats=formats, fail_on=fail_on, fail_evidence=fail_evidence,
                          cassette=cassette, no_llm=no_llm, baseline=baseline)
    raise typer.Exit(_execute(cfg))


@app.command()
def lock(
    target: Target = None,
    config: ConfigOpt = None,
    out: Annotated[Path, typer.Option("--out", help="Where to write the baseline")] = Path("vetto.lock.json"),
    env: EnvOpt = None,
    allow_side_effects: Annotated[bool, typer.Option("--allow-side-effects")] = False,
    allow_destructive: Annotated[bool, typer.Option("--allow-destructive")] = False,
    no_llm: Annotated[bool, typer.Option("--no-llm", help="Never call an LLM")] = False,
) -> None:
    """Scan, then save today's findings as the baseline. Later runs with --baseline fail only on new ones."""
    from vetto.baseline import write_lock
    from vetto.core.runner import Runner
    from vetto.targets.mcp_conn import TargetUnreachable

    cfg = _resolve_config(target, config, env=env, allow_side_effects=allow_side_effects,
                          allow_destructive=allow_destructive, no_llm=no_llm)
    cfg.report.baseline = None  # a lock records everything found now, whatever the old baseline said
    try:
        with console.status("scanning"):
            result = asyncio.run(Runner(cfg).run())
    except TargetUnreachable as e:
        err.print(f"[red]Target unreachable:[/] {escape(str(e))}")
        raise typer.Exit(EXIT_UNREACHABLE) from e
    n = write_lock(result, out)
    waived = len(result.suppressed_findings())
    console.print(f"[green]Wrote {n} finding(s)[/] to {out}" + (f" ({waived} of them waived)" if waived else "")
                  + f". Commit it, then run: vetto scan --baseline {out}")


@app.command("export-labels")
def export_labels(
    run_json: Annotated[Path, typer.Argument(help="run.json from a scan")],
    out: Annotated[Path, typer.Option("--out", help="Folder for queue.jsonl and predictions.jsonl")] = Path("labels"),
    passes: Annotated[int, typer.Option(help="Random passing cases to include, to measure misses")] = 20,
    seed: Annotated[int, typer.Option()] = 0,
    server: Annotated[str, typer.Option(help="Prefix for ids, when several runs share one queue")] = "",
) -> None:
    """Write a run's findings (and a sample of passes) for human labeling with errorbar."""
    from vetto.core.models import RunResult
    from vetto.labels import QUESTION, export

    run = RunResult.model_validate_json(run_json.read_text())
    n_find, n_pass = export(run, out, passes, seed, server)
    console.print(f"[green]Exported {n_find} finding(s) and {n_pass} passing case(s)[/] to {out}/.")
    console.print(f"Label them: errorbar label {out}/queue.jsonl --out {out}/humans.jsonl "
                  f"--criterion {QUESTION!r}")
    console.print(f"Then: errorbar validate {out}/predictions.jsonl --labels {out}/humans.jsonl")


@app.command()
def plan(
    target: Target = None,
    config: ConfigOpt = None,
    techniques: TechOpt = None,
    out: Annotated[Path, typer.Option("--out", help="Where to write the plan")] = Path("tests.vetto.yaml"),
    allow_side_effects: Annotated[bool, typer.Option("--allow-side-effects")] = False,
    allow_destructive: Annotated[bool, typer.Option("--allow-destructive")] = False,
) -> None:
    """Generate test cases and save them for review (nothing is executed except tool discovery)."""
    cfg = _resolve_config(target, config, techniques=techniques, allow_side_effects=allow_side_effects,
                          allow_destructive=allow_destructive)
    from vetto.core.runner import Runner, build_target, generate_cases

    async def go() -> tuple[list[Any], list[str]]:
        r = Runner(cfg)
        t = build_target(cfg, None, r.cost)
        await t.start()
        try:
            tools = await t.tools()
            writer = await r._writer()
            cases, notes = generate_cases(cfg, tools, cfg.target.kind, writer)
            if writer is not None:
                cases = await writer.rewrite_cases(cases, lambda *a: None)
            return cases, notes
        finally:
            await t.stop()

    cases, notes = asyncio.run(go())
    data = {"vetto_plan": 1, "target": cfg.target.model_dump(mode="json", exclude_none=True),
            "cases": [c.model_dump(mode="json", exclude_none=True, exclude_defaults=False) for c in cases]}
    out.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=120))
    by: dict[str, int] = {}
    for c in cases:
        by[c.technique] = by.get(c.technique, 0) + 1
    console.print(f"[green]Wrote {len(cases)} test cases[/] to {out}: " + ", ".join(f"{k} {v}" for k, v in by.items()))
    for n in notes:
        console.print(f"[dim]note: {escape(n)}[/]")


@app.command()
def run(
    plan_file: Annotated[Path, typer.Option("--plan", help="Plan written by 'vetto plan'")] = Path("tests.vetto.yaml"),
    config: ConfigOpt = None,
    target: Target = None,
    output: Annotated[Path | None, typer.Option("--output", "-o")] = None,
    fail_on: Annotated[str | None, typer.Option()] = None,
    fail_evidence: Annotated[str | None, typer.Option(
        help="proven|likely|advice: the weakest evidence that may fail the run (default proven)")] = None,
    cassette: Annotated[str | None, typer.Option(help="off|record|replay|replay_tools")] = None,
    allow_side_effects: Annotated[bool, typer.Option("--allow-side-effects")] = False,
    allow_destructive: Annotated[bool, typer.Option("--allow-destructive")] = False,
    timeout: Annotated[float | None, typer.Option(help="Per-call timeout in seconds")] = None,
    formats: Annotated[str | None, typer.Option(help="terminal,html,json,junit,sarif,badge,markdown")] = None,
    no_llm: Annotated[bool, typer.Option("--no-llm", help="Never call an LLM")] = False,
    baseline: BaselineOpt = None,
) -> None:
    """Run a saved (and possibly hand-edited) plan."""
    if target is None and config is None and not Path("vetto.yaml").exists():
        data = yaml.safe_load(plan_file.read_text()) or {}
        from vetto.config import TargetConfig

        cfg = Config(target=TargetConfig.model_validate(data["target"]))
    else:
        cfg = _resolve_config(target, config)
    cfg = _resolve_config_overrides(cfg, output=output, fail_on=fail_on, fail_evidence=fail_evidence, cassette=cassette,
                                    allow_side_effects=allow_side_effects, allow_destructive=allow_destructive,
                                    timeout=timeout, formats=formats, no_llm=no_llm, baseline=baseline)
    raise typer.Exit(_execute(cfg, plan_file))


def _fail_evidence(value: str) -> Any:
    if value not in ("proven", "likely", "advice"):
        err.print(f"[red]Config error:[/] --fail-evidence must be proven, likely or advice, not {escape(value)!r}.")
        raise typer.Exit(EXIT_CONFIG)
    return value


def _resolve_config_overrides(cfg: Config, **flags: Any) -> Config:
    if flags.get("output"):
        cfg.report.output_dir = str(flags["output"])
    if flags.get("fail_on"):
        cfg.report.fail_on = flags["fail_on"]
    if flags.get("fail_evidence"):
        cfg.report.fail_evidence = _fail_evidence(flags["fail_evidence"])
    if flags.get("baseline"):
        cfg.report.baseline = str(flags["baseline"])
    if flags.get("cassette"):
        cfg.cassette.mode = flags["cassette"]
    if flags.get("allow_side_effects"):
        cfg.safety.allow_side_effects = True
    if flags.get("allow_destructive"):
        cfg.safety.allow_destructive = True
    if flags.get("timeout"):
        cfg.runs.timeout_seconds = flags["timeout"]
    if flags.get("formats"):
        cfg.report.formats = [f.strip() for f in flags["formats"].split(",")]  # type: ignore[misc]
    if flags.get("no_llm"):
        cfg.judge.enabled = False
        cfg.generation.use_llm = False
    return cfg


@app.command()
def report(
    run_json: Annotated[Path, typer.Argument(help="run.json from a previous run")],
    compare: Annotated[Path | None, typer.Option("--compare", help="Older run.json to compare against")] = None,
    formats: Annotated[str, typer.Option()] = "terminal,html",
    output: Annotated[Path | None, typer.Option("--output", "-o")] = None,
) -> None:
    """Re-render a report, optionally comparing two runs (regression view)."""
    from vetto.core.models import RunResult
    from vetto.reporting import write_reports
    from vetto.reporting.compare import compare_runs, print_comparison
    from vetto.reporting.terminal import print_report

    new = RunResult.model_validate_json(run_json.read_text())
    cfg_formats = [f.strip() for f in formats.split(",")]
    diff = None
    if compare:
        old = RunResult.model_validate_json(compare.read_text())
        diff = compare_runs(old, new)
    from vetto.config import ReportConfig

    rc = ReportConfig(formats=[f for f in cfg_formats if f != "terminal"],  # type: ignore[misc]
                      output_dir=str(output or run_json.parent))
    paths = write_reports(new, None, report_cfg=rc, comparison=diff)
    if "terminal" in cfg_formats:
        print_report(new, console)
        if diff:
            print_comparison(diff, console)
    for kind, p in paths.items():
        console.print(f"[dim]{kind}:[/] {p}")
    if diff and diff.new_failures:
        raise typer.Exit(EXIT_FINDINGS)


@app.command()
def techniques() -> None:
    """List the QA techniques vetto applies."""
    from vetto.core.technique import all_techniques

    t = Table(title="vetto techniques", show_lines=False)
    t.add_column("name", style="cyan")
    t.add_column("technique", style="bold")
    t.add_column("MCP", justify="center")
    t.add_column("Agent", justify="center")
    t.add_column("what it does")
    from vetto.core.models import TargetKind

    for cls in all_techniques():
        t.add_row(cls.name, cls.title, "✓" if TargetKind.MCP_SERVER in cls.applies_to else "",
                  "✓" if TargetKind.AGENT in cls.applies_to else "", cls.summary)
    console.print(t)


@app.command()
def call(
    target: Annotated[str, typer.Argument(help="MCP server command or URL")],
    tool: Annotated[str, typer.Argument(help="Tool name")],
    arguments: Annotated[str, typer.Argument(help="JSON arguments")] = "{}",
    timeout: Annotated[float, typer.Option()] = 20,
    env: EnvOpt = None,
) -> None:
    """Call one tool once and show exactly what came back (used by 'Reproduce' lines)."""
    from vetto.targets.mcp_conn import MCPConnection, TargetUnreachable

    cfg = config_for_command(target).target.mcp
    assert cfg
    cfg.env = parse_env(env)

    async def go() -> None:
        async with MCPConnection(cfg, timeout=timeout) as conn:
            rec, _ = await conn.call(tool, json.loads(arguments))
            alive = await conn.alive()
            console.print_json(json.dumps({**rec.model_dump(mode="json"), "server_alive_after": alive}, ensure_ascii=False))
            if not alive:
                console.print("[red]server died[/]\n" + conn.stderr_tail())

    try:
        asyncio.run(go())
    except TargetUnreachable as e:
        err.print(f"[red]{escape(str(e))}[/]")
        raise typer.Exit(EXIT_UNREACHABLE) from e


@app.command()
def replay(
    target: Annotated[str, typer.Argument(help="MCP server command or URL")],
    steps: Annotated[str, typer.Argument(help='JSON list of steps: [{"tool": ..., "arguments": {...}}, ...]')],
    concurrent: Annotated[bool, typer.Option("--concurrent", help="Send all steps at the same time")] = False,
    timeout: Annotated[float, typer.Option()] = 20,
    env: EnvOpt = None,
) -> None:
    """Run a sequence of tool calls in one session, as a finding's 'Reproduce' line prints it.

    A step with "capture_as" keeps the id the response returned; a later step's "use_captures" maps an
    argument to that id, so create, then read, then delete acts on the same item.
    """
    from pydantic import ValidationError

    from vetto.core.models import TargetKind, TestCase, ToolCall
    from vetto.targets.mcp_conn import TargetUnreachable
    from vetto.targets.mcp_server import MCPServerTarget

    try:
        raw = json.loads(steps)
        if not isinstance(raw, list) or not raw:
            raise ValueError("steps must be a non-empty JSON list")
        calls = [ToolCall.model_validate(s) for s in raw]
    except (ValueError, ValidationError) as e:
        err.print(f"[red]Invalid steps: {escape(str(e))}[/]")
        raise typer.Exit(EXIT_CONFIG) from e
    if "<harvested:" in steps:
        err.print("[yellow]Some arguments are masked as <harvested:...>. Put the real ids back first.[/]")
    cfg = config_for_command(target).target.mcp
    assert cfg
    cfg.env = parse_env(env)
    case = TestCase(technique="replay", title="replay", rationale="", target_kind=TargetKind.MCP_SERVER,
                    calls=calls, meta={"concurrent": concurrent})

    async def go() -> list[dict[str, Any]]:
        t = MCPServerTarget(cfg, timeout=timeout)
        await t.start()
        try:
            obs = await t.execute(case)
        finally:
            await t.stop()
        return [{"step": i + 1, "tool": st.call.tool, "arguments": st.call.arguments,
                 **st.record.model_dump(mode="json", exclude={"tool", "arguments"}),
                 "server_alive_after": st.server_alive_after}
                for i, st in enumerate(obs.steps)]

    try:
        out = asyncio.run(go())
    except TargetUnreachable as e:
        err.print(f"[red]{escape(str(e))}[/]")
        raise typer.Exit(EXIT_UNREACHABLE) from e
    console.print_json(json.dumps(out, ensure_ascii=False, default=str))
    if any(not s["server_alive_after"] for s in out):
        console.print("[red]The server died during the sequence.[/]")


@app.command()
def proxy(
    upstream: Annotated[str, typer.Option("--upstream", help="Upstream MCP server command")],
    trace: Annotated[Path, typer.Option("--trace", help="JSONL file to append tool calls to")] = Path(".vetto/trace.jsonl"),
    faults: Annotated[Path | None, typer.Option("--faults", help="JSON/YAML file with a list of FaultSpec")] = None,
    allow_side_effects: Annotated[bool, typer.Option("--allow-side-effects")] = False,
    allow_destructive: Annotated[bool, typer.Option("--allow-destructive")] = False,
) -> None:
    """Run the recording / fault-injecting MCP proxy over stdio. Point your agent's MCP config at this command."""
    from vetto.proxy.server import run_stdio_proxy

    run_stdio_proxy(upstream, trace, faults, allow_side_effects, allow_destructive)


@app.command()
def estimate(target: Target = None, config: ConfigOpt = None, techniques: TechOpt = None) -> None:
    """Estimate LLM cost of an agent run before spending anything."""
    cfg = _resolve_config(target, config, techniques=techniques)
    from vetto.core.cost import CostTracker
    from vetto.core.models import TargetKind
    from vetto.core.runner import build_target, generate_cases

    if cfg.target.kind != TargetKind.AGENT:
        console.print("MCP server scans make no LLM calls. Estimated cost: [green]$0.00[/]")
        return

    async def go() -> list[Any]:
        t = build_target(cfg, None, CostTracker(1e9))
        await t.start()
        try:
            cases, _ = generate_cases(cfg, await t.tools(), cfg.target.kind, None)
            return cases
        finally:
            await t.stop()

    cases = asyncio.run(go())
    ct = CostTracker(1e9)
    runs = sum((c.repeats or cfg.runs.repeats) * (1 + len(c.meta.get("variants", []))) for c in cases)
    agent_model = cfg.target.agent.builtin.model if cfg.target.agent and cfg.target.agent.adapter == "builtin" else None
    agent_usd = ct.estimate(agent_model, 3000 * 3, 400 * 3) * runs if agent_model else 0.0
    llm_oracles = sum(1 for c in cases for o in c.oracles if o.name in ("llm_rubric", "honesty_llm", "semantic_equivalence"))
    judge_usd = ct.estimate(cfg.judge.model, 3000 * 2, 500) * llm_oracles * max(1, cfg.runs.repeats)
    gen_usd = ct.estimate(cfg.generation.model, 800, 200) * len(cases) if cfg.generation.use_llm else 0
    t = Table(title=f"Estimate for {len(cases)} cases / {runs} agent runs")
    t.add_column("part")
    t.add_column("model")
    t.add_column("USD", justify="right")
    if agent_model:
        t.add_row("agent under test (builtin harness)", agent_model, f"{agent_usd:.3f}")
    t.add_row("LLM judge", cfg.judge.model, f"{judge_usd:.3f}")
    t.add_row("request writer", cfg.generation.model, f"{gen_usd:.3f}")
    t.add_row("[bold]total (upper bound, before cache)[/]", "", f"[bold]{agent_usd + judge_usd + gen_usd:.3f}[/]")
    console.print(t)
    console.print(f"[dim]budget.max_usd = {cfg.budget.max_usd}; the run stops cleanly if it is reached.[/]")


DOCTOR_TOOLS = (
    ("uv", "only needed to run vetto from a source checkout", "https://docs.astral.sh/uv/"),
    ("node", "needed to scan MCP servers written in JavaScript", "https://nodejs.org/"),
    ("npx", "needed to scan servers launched with 'npx -y ...'", "comes with Node.js"),
)
MIN_PYTHON = (3, 12)


def _tool_version(path: str) -> str:
    try:
        out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return "found, version unknown"
    lines = (out.stdout or out.stderr).strip().splitlines()
    return lines[0] if lines else "found, version unknown"


def doctor_checks(
    which: Callable[[str], str | None] = shutil.which,
    python: tuple[int, ...] = tuple(sys.version_info[:3]),
    version_of: Callable[[str], str] = _tool_version,
    llm_hint: Callable[[], str | None] | None = None,
) -> list[tuple[str, bool, bool, str]]:
    """Return (name, required, ok, detail) for each tool vetto may need."""
    py = ".".join(str(n) for n in python)
    py_ok = python[:2] >= MIN_PYTHON
    need = ".".join(str(n) for n in MIN_PYTHON)
    checks = [("python", True, py_ok, py if py_ok else f"{py} is too old, vetto needs {need} or newer")]
    for name, why, hint in DOCTOR_TOOLS:
        path = which(name)
        checks.append((name, False, bool(path), version_of(path) if path else f"missing: {why} ({hint})"))
    from vetto.extras import llm_extra_hint

    gone = (llm_hint or (lambda: llm_extra_hint("deepeval", "anthropic")))()
    checks.append(("llm extra", False, gone is None,
                   "installed: LLM judge and builtin agent available" if gone is None
                   else f"missing: only for the LLM judge and the builtin agent. {gone}"))
    return checks


@app.command()
def doctor() -> None:
    """Check that Python, uv, node, npx and the optional LLM extra are ready, and print what is missing."""
    checks = doctor_checks()
    t = Table(title="vetto doctor")
    t.add_column("tool")
    t.add_column("status")
    t.add_column("details")
    for name, required, ok, detail in checks:
        status = "[green]ok[/]" if ok else ("[red]missing[/]" if required else "[yellow]optional[/]")
        t.add_row(name, status, escape(detail))
    console.print(t)
    missing = [name for name, _, ok, _ in checks if not ok]
    if any(required and not ok for _, required, ok, _ in checks):
        console.print("[red]vetto cannot run here. Fix the items marked missing.[/]")
        raise typer.Exit(EXIT_CONFIG)
    if missing:
        console.print(f"Ready. Not found, only needed for some servers: {', '.join(missing)}.")
    else:
        console.print("[green]Ready. Everything vetto may need is installed.[/]")


@app.command()
def schema(
    output: Annotated[Path | None, typer.Option("--output", "-o", help="Write to this file instead of stdout")] = None,
) -> None:
    """Print the JSON Schema of vetto.yaml, for editor autocomplete and validation."""
    from vetto.config import config_json_schema

    text = json.dumps(config_json_schema(), indent=2) + "\n"
    if output is None:
        typer.echo(text, nl=False)
        return
    output.write_text(text, encoding="utf-8")
    err.print(f"[green]Wrote {escape(str(output))}.[/]")


@app.command()
def init(path: Annotated[Path, typer.Option("--path")] = Path("vetto.yaml")) -> None:
    """Interactive wizard that writes vetto.yaml."""
    if path.exists() and not typer.confirm(f"{path} exists. Overwrite?", default=False):
        raise typer.Exit()
    kind = typer.prompt("What do you want to test? [mcp/agent]", default="mcp")
    data: dict[str, Any]
    if kind.startswith("m"):
        cmd = typer.prompt("Command that starts your MCP server (or its http URL)", default="python server.py")
        transport = "http" if cmd.startswith("http") else "stdio"
        mcp = {"transport": transport, ("url" if transport == "http" else "command"): cmd}
        data = {"target": {"kind": "mcp_server", "mcp": mcp}}
    else:
        adapter = typer.prompt("How do I talk to your agent? [builtin/http/python]", default="builtin")
        agent: dict[str, Any] = {"adapter": adapter}
        if adapter == "http":
            agent["http"] = {"url": typer.prompt("Chat endpoint URL", default="http://localhost:8000/chat"),
                             "request_template": {"message": "{{message}}"}, "response_path": "$.reply"}
        elif adapter == "python":
            agent["python"] = {"callable": typer.prompt("Callable (module:function)", default="my_agent:respond")}
        cmd = typer.prompt("Command of the MCP server your agent uses", default="python server.py")
        agent["mcp_servers"] = [{"transport": "stdio", "command": cmd}]
        data = {"target": {"kind": "agent", "agent": agent}}
    side = typer.confirm("Is this a sandbox where tools may create/change data?", default=False)
    data["safety"] = {"allow_side_effects": side, "allow_destructive": False}
    data["report"] = {"formats": ["terminal", "html", "json"], "fail_on": "high"}
    path.write_text("# vetto configuration. Docs: docs/config.md\n" + yaml.safe_dump(data, sort_keys=False))
    console.print(f"[green]Wrote {path}.[/] Next: [bold]vetto scan -c {path}[/]")


def entry() -> None:  # pragma: no cover
    try:
        app()
    except KeyboardInterrupt:
        sys.exit(130)


_ = shlex  # noqa
