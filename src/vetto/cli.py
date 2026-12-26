"""vetto command line."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

import typer
import yaml
from pydantic import ValidationError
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
from vetto.config import (
    ALL_TECHNIQUES,
    Config,
    ConfigError,
    config_for_command,
    format_validation_error,
    load_config,
)

app = typer.Typer(add_completion=False, no_args_is_help=True, rich_markup_mode="rich",
                  help="Contract tests for MCP servers, generated from each tool's own JSON Schema. A finding is a "
                       "fact: the server crashed, hung, broke the protocol or its own outputSchema, or ran a payload.")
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
    if flags.get("timeout"):
        cfg.runs.timeout_seconds = flags["timeout"]
    if flags.get("seed") is not None:
        cfg.runs.seed = flags["seed"]
    if flags.get("output"):
        cfg.report.output_dir = str(flags["output"])
    if flags.get("fail_on"):
        cfg.report.fail_on = flags["fail_on"]
    if flags.get("strict"):
        cfg.report.strict = True
    if flags.get("baseline"):
        cfg.report.baseline = str(flags["baseline"])
    if flags.get("formats"):
        cfg.report.formats = [f.strip() for f in flags["formats"].split(",")]  # type: ignore[misc]
    try:  # flags are set after loading, so check the result once more: a typo must not scan, then crash or pass
        Config.model_validate(cfg.model_dump())
    except ValidationError as e:
        err.print(f"[red]Config error:[/] {escape(format_validation_error(e))}")
        raise typer.Exit(EXIT_CONFIG) from e
    return cfg


def _execute(cfg: Config) -> int:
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

    with Progress(SpinnerColumn(), TextColumn("[bold]{task.description}"), BarColumn(), MofNCompleteColumn(),
                  TimeElapsedColumn(), console=err, transient=True) as prog:
        task = prog.add_task("starting", total=None)

        def progress(msg: str, i: int, n: int) -> None:
            prog.update(task, description=msg[:60], completed=i, total=n or None)

        try:
            run = asyncio.run(Runner(cfg, progress).run())
        except TargetUnreachable as e:
            prog.stop()
            err.print(f"[red]Target unreachable:[/] {escape(str(e))}")
            return EXIT_UNREACHABLE
    paths = write_reports(run, cfg)
    if "terminal" in cfg.report.formats:
        print_report(run, console)
    for kind, p in paths.items():
        console.print(f"[dim]{kind}:[/] {p}")
    if run.surface is not None and run.surface.unsupported:
        err.print(f"[red]Nothing was tested:[/] {escape(run.surface.unsupported)}")
        return EXIT_UNREACHABLE  # a green run would claim something about a server vetto could not talk to
    return exit_code(run, cfg.report.fail_on)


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
    timeout: Annotated[float | None, typer.Option(help="Per-call timeout in seconds")] = None,
    seed: Annotated[int | None, typer.Option(help="Random seed")] = None,
    output: Annotated[Path | None, typer.Option("--output", "-o", help="Report directory")] = None,
    formats: Annotated[str | None, typer.Option(help="terminal,json,junit,sarif,badge,markdown")] = None,
    fail_on: Annotated[str | None, typer.Option(
        help="critical|high|medium|low|never: lowest severity of a fail that fails the run (default low)")] = None,
    strict: Annotated[bool, typer.Option(
        "--strict", help="Input the schema clearly forbids that was accepted is a fail, not a note")] = False,
    env: EnvOpt = None,
    baseline: BaselineOpt = None,
) -> None:
    """Generate test cases from the server's own contract, run them, and print the report."""
    cfg = _resolve_config(target, config, env=env, techniques=techniques, allow_side_effects=allow_side_effects,
                          allow_destructive=allow_destructive, timeout=timeout, seed=seed,
                          output=output, formats=formats, fail_on=fail_on, strict=strict,
                          baseline=baseline)
    raise typer.Exit(_execute(cfg))


@app.command()
def lock(
    target: Target = None,
    config: ConfigOpt = None,
    out: Annotated[Path, typer.Option("--out", help="Where to write the baseline")] = Path("vetto.lock.json"),
    env: EnvOpt = None,
    allow_side_effects: Annotated[bool, typer.Option("--allow-side-effects")] = False,
    allow_destructive: Annotated[bool, typer.Option("--allow-destructive")] = False,
) -> None:
    """Scan, then save today's findings as the baseline. Later runs with --baseline fail only on new ones."""
    from vetto.baseline import write_lock
    from vetto.core.runner import Runner
    from vetto.targets.mcp_conn import TargetUnreachable

    cfg = _resolve_config(target, config, env=env, allow_side_effects=allow_side_effects,
                          allow_destructive=allow_destructive)
    cfg.report.baseline = None  # a lock records everything found now, whatever the old baseline said
    try:
        with console.status("scanning"):
            result = asyncio.run(Runner(cfg).run())
    except TargetUnreachable as e:
        err.print(f"[red]Target unreachable:[/] {escape(str(e))}")
        raise typer.Exit(EXIT_UNREACHABLE) from e
    if result.surface is not None and result.surface.unsupported:
        err.print(f"[red]Nothing was tested, so no baseline was written:[/] {escape(result.surface.unsupported)}")
        raise typer.Exit(EXIT_UNREACHABLE)
    n = write_lock(result, out)
    waived = len(result.suppressed_findings())
    console.print(f"[green]Wrote {n} finding(s)[/] to {out}" + (f" ({waived} of them waived)" if waived else "")
                  + f". Commit it, then run: vetto scan --baseline {out}")


@app.command()
def techniques() -> None:
    """List the QA techniques vetto applies."""
    from vetto.core.technique import all_techniques

    t = Table(title="vetto techniques", show_lines=False)
    t.add_column("name", style="cyan")
    t.add_column("technique", style="bold")
    t.add_column("what it does")
    for cls in all_techniques():
        t.add_row(cls.name, cls.title, cls.summary)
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
    offer_client_features: Annotated[bool, typer.Option(
        "--offer-client-features", help="Declare roots (an empty list) and elicitation (always declined)")] = False,
    timeout: Annotated[float, typer.Option()] = 20,
    env: EnvOpt = None,
) -> None:
    """Run a sequence of requests in one session, as a finding's 'Reproduce' line prints it.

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
        t.offer_client(offer_client_features)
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
) -> list[tuple[str, bool, bool, str]]:
    """Return (name, required, ok, detail) for each tool vetto may need."""
    py = ".".join(str(n) for n in python)
    py_ok = python[:2] >= MIN_PYTHON
    need = ".".join(str(n) for n in MIN_PYTHON)
    checks = [("python", True, py_ok, py if py_ok else f"{py} is too old, vetto needs {need} or newer")]
    for name, why, hint in DOCTOR_TOOLS:
        path = which(name)
        checks.append((name, False, bool(path), version_of(path) if path else f"missing: {why} ({hint})"))
    return checks


@app.command()
def doctor() -> None:
    """Check that Python, uv, node and npx are ready, and print what is missing."""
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
    cmd = typer.prompt("Command that starts your MCP server (or its http URL)", default="python server.py")
    transport = "http" if cmd.startswith("http") else "stdio"
    mcp = {"transport": transport, ("url" if transport == "http" else "command"): cmd}
    data: dict[str, Any] = {"target": {"kind": "mcp_server", "mcp": mcp}}
    side = typer.confirm("Is this a sandbox where tools may create/change data?", default=False)
    data["safety"] = {"allow_side_effects": side, "allow_destructive": False}
    data["report"] = {"formats": ["terminal", "json", "markdown"], "fail_on": "low"}
    path.write_text("# vetto configuration. Docs: docs/config.md\n" + yaml.safe_dump(data, sort_keys=False))
    console.print(f"[green]Wrote {path}.[/] Next: [bold]vetto scan -c {path}[/]")


def entry() -> None:  # pragma: no cover
    try:
        app()
    except KeyboardInterrupt:
        sys.exit(130)

