"""vetto command line."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal, NoReturn
from urllib.parse import urlsplit

import typer
import yaml
from pydantic import ValidationError
from pydantic_core import PydanticSerializationError
from rich.console import Console
from rich.markup import escape
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeElapsedColumn,
    TimeRemainingColumn,
)
from rich.table import Table
from rich.text import Text

from vetto import __version__
from vetto.config import (
    ALL_TECHNIQUES,
    Config,
    ConfigError,
    MCPTargetConfig,
    Redactor,
    TargetConfig,
    format_validation_error,
    load_config,
    sandbox_problem,
    secrets_in,
)
from vetto.core.models import Risk, RunResult
from vetto.start import DEMO, SOURCES, OnlyDockerfile, Server, find, printable
from vetto.targets.startup import StartFailure, TargetUnreachable

app = typer.Typer(add_completion=False, no_args_is_help=True, rich_markup_mode="rich",
                  help="Contract tests for MCP servers, generated from each tool's own JSON Schema. A finding is a "
                       "fact: the server crashed, hung, broke the protocol or its own outputSchema, or ran a payload.")
console = Console()
err = Console(stderr=True)

EXIT_OK, EXIT_FINDINGS, EXIT_INTERNAL, EXIT_CONFIG, EXIT_UNREACHABLE = 0, 1, 2, 3, 4
QUICK_SECONDS, DEFAULT_SECONDS = 50.0, 180.0  # --quick is one minute with starting and stopping the server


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
        if not sep and pair in os.environ:
            value = os.environ[pair]
        elif not sep or not key.strip():  # not repeated here: it may be a secret in the wrong place
            raise typer.BadParameter("expected KEY=VALUE, or KEY alone for a variable that is set in your shell",
                                     param_hint="--env")
        env[key.strip()] = value
    return env


def parse_headers(lines: list[str] | None) -> dict[str, str]:
    pairs = [line.partition(":") for line in lines or []]
    if any(not sep or not name.strip() for name, sep, _ in pairs):
        raise typer.BadParameter('expected "Name: value"', param_hint="--header")
    return {name.strip(): value.strip() for name, _, value in pairs}


def _say(text: str, style: str = "") -> None:
    """One message on stderr. The text may come from a file or a server, so nothing in it is markup or a control code."""
    err.print(Text("\n".join(map(printable, text.split("\n"))), style=style), soft_wrap=True)


def _stop(why: str, code: int = EXIT_CONFIG) -> NoReturn:
    _say(why if code != EXIT_CONFIG else f"Config error: {why}", "red")
    raise typer.Exit(code)


def _ask_hidden(name: str, why: str = "") -> str:
    name = printable(name)
    _say(f"{name} has no value." + (f" {printable(why)}." if why else ""))
    return str(typer.prompt(f"{name} (hidden, not saved; Enter to go on without it)", default="", hide_input=True,
                            show_default=False, err=True))


def _no_value(names: list[str]) -> str:
    """What to do about missing values where nobody can be asked."""
    from vetto.workflow import secret_name

    lines = "".join(f"\n        {n}: ${{{{ secrets.{secret_name(n)} }}}}" for n in names)
    return (f"No value for {', '.join(names)}.\n  Here: set it in your shell and add {' '.join(f'--env {n}' for n in names)}"
            f" (or --env {names[0]}= to go on without it).\n  In GitHub Actions: add the repository secret(s) "
            f"{', '.join(map(secret_name, names))} (Settings > Secrets and variables > Actions), and to the step:\n      env:{lines}")


def _confirm(server: Server, sandbox: str | None = None) -> None:
    what = "connect to this address" if server.mcp and server.mcp.url else "run this in a container" if sandbox == "docker" else "run this on your computer"
    if not typer.confirm(f"vetto will {what}. Go on?", default=False, err=True):
        _nothing()


def _nothing() -> NoReturn:
    _say("OK, nothing was started.")
    raise typer.Exit(EXIT_CONFIG)


def _choose(servers: list[Server], name: str | None, yes: bool, given: dict[str, str], run: bool, sandbox: str | None = None) -> MCPTargetConfig:
    """The one server to use. Nothing vetto worked out itself, or read from a file, runs without a yes."""
    if name:
        named = [s for s in servers if s.name == name]
        servers = named or _stop(f"no server is called {name}. There is: {', '.join(printable(s.name) for s in servers)}")
    can_ask = sys.stdin.isatty()
    several = len(servers) > 1
    if several and not can_ask:
        unknown = all(s.name.startswith(("pypi:", "npm:")) for s in servers)  # a word that starts nothing here: exit 4, as before
        _stop(("Nothing was started. " if unknown else "") + "More than one server is possible. Name one with --server: "
              + ", ".join(printable(s.name) for s in servers), EXIT_UNREACHABLE if unknown else EXIT_CONFIG)
    pick = servers[0]
    if several or (pick.asks and run and not pick.problem):
        for i, s in enumerate(servers, 1):
            _say("\n     ".join([f"  {i if several else ' '}  {printable(s.name)}", *s.shown()]))
        if several:
            n = typer.prompt("Which one should vetto run? Its number, or Enter for none" if run else "Which one? Its number",
                             default="", show_default=False, err=True)
            if not (n.isdigit() and 1 <= int(n) <= len(servers)):
                _nothing()
            pick = servers[int(n) - 1]
        elif not yes and not can_ask:
            _stop("vetto does not run a command you did not type without asking first, and there is no terminal to ask in. "
                  "Read the command above, then add --yes.")
        elif not yes:
            _confirm(pick, sandbox)
    if pick.fill and given:
        pick = pick.fill(given)
    if pick.missing and run:
        if not can_ask:
            _stop(_no_value(list(pick.missing)))
        assert pick.fill
        pick = pick.fill({**given, **{k: _ask_hidden(k, why) for k, why in pick.missing.items()}})
    if pick.mcp is None:
        _stop(f"{printable(pick.name)}: {pick.shown()[0]}")
    return pick.mcp


def _untested(why: str, target: str, flags: dict[str, Any]) -> None:
    from vetto.config import ReportConfig
    from vetto.core.coverage import SANDBOX, SKIPPED
    from vetto.core.models import CoverageRow, TargetKind
    from vetto.core.scoring import score_run
    from vetto.reporting import write_reports

    run = RunResult(vetto_version=__version__, target={"kind": "mcp_server", "target": target}, target_kind=TargetKind.MCP_SERVER, seed=0,
                    coverage=[CoverageRow(kind="feature", name=SANDBOX, status=SKIPPED, reason=why)])
    score_run(run)
    write_reports(run, None, ReportConfig(output_dir=str(flags.get("output") or "vetto-report")))


def _resolve_config(target: str | None, config: Path | None, *, source: str | None = None, server: str | None = None,
                    yes: bool = False, run: bool = True, **flags: Any) -> Config:
    given = parse_env(flags.get("env"))
    found = False  # a vetto.yaml that nobody named
    try:
        if config is None and target and target.endswith((".yaml", ".yml")) and Path(target).exists():
            config = Path(target)
        elif config is None and not target and not source and Path("vetto.yaml").exists():
            config, found = Path("vetto.yaml"), True
        if config is not None:
            cfg = load_config(config)
            if (mcp := cfg.target.mcp) and (mcp.env or mcp.headers or mcp.cwd):
                mcp._ref = shlex.quote(str(config))
            if found and run:  # it may have come with a cloned folder
                reset = [f"then, after each scenario: {cfg.safety._written}"] if cfg.safety.reset else []
                _say("\n     ".join(["Found vetto.yaml:", *Server("vetto.yaml", mcp, source="vetto.yaml").shown(), *reset]))
                if sys.stdin.isatty() and not yes:  # without a terminal it runs, as in 0.2: that is what CI jobs rely on
                    _confirm(Server("vetto.yaml", mcp))
                elif reset and not yes:
                    _stop("vetto.yaml has a second command, under safety.reset. Read it above, then add --yes, or name the file: -c vetto.yaml")
        else:
            note, servers = find(target, source)
            if note:
                _say(f"{target}: {note}." if target else f"Found {note}.", "dim")
            cfg = Config(target=TargetConfig(mcp=_choose(servers, server, yes, given, run, flags.get("sandbox"))))
    except ConfigError as e:
        if isinstance(e, OnlyDockerfile) and flags.get("sandbox") in ("docker", "auto"):  # the report says it too
            _untested(str(e), target or ".", flags)
        _stop(str(e))
    assert cfg.target.mcp
    cfg.target.mcp.env = {**cfg.target.mcp.env, **{k: v for k, v in given.items() if v or k in cfg.target.mcp.env}}
    cfg.target.mcp.headers = {**cfg.target.mcp.headers, **parse_headers(flags.get("header"))}
    if flags.get("techniques"):
        cfg.techniques = [t.strip() for t in flags["techniques"].split(",") if t.strip()]
    for key in ("allow_side_effects", "allow_destructive", "allow_described"):
        if flags.get(key):
            setattr(cfg.safety, key, True)
    cfg.safety.sandbox, cfg.safety.network = flags.get("sandbox") or cfg.safety.sandbox, flags.get("network") or cfg.safety.network
    cfg.safety.tool_allowlist += flags.get("allow_tool") or []
    for text in flags.get("example") or []:
        name, equals, value = text.partition("=")
        if not (name and equals):
            _stop(f"--example takes NAME=VALUE, for example path=/data/a.csv, and not {text!r}")
        cfg.values[name] = value
    for section, key, value in ((cfg.runs, "timeout_seconds", flags.get("timeout")), (cfg.runs, "seed", flags.get("seed")),
                                (cfg.report, "output_dir", flags.get("output") and str(flags["output"])),
                                (cfg.report, "fail_on", flags.get("fail_on")), (cfg.report, "strict", flags.get("strict") or None),
                                (cfg.report, "fail_on_change", flags.get("fail_on_change") or None),
                                (cfg.report, "baseline", flags.get("baseline") and str(flags["baseline"])),
                                (cfg.report, "formats", flags.get("formats") and [f.strip() for f in flags["formats"].split(",")])):
        if value is not None:
            setattr(section, key, value)
    try:  # flags are set after loading, so check the result once more: a typo must not scan, then crash or pass
        Config.model_validate(cfg.model_dump())
    except ValidationError as e:
        _stop(format_validation_error(e))
    if run and (problem := sandbox_problem(cfg)):
        _stop(problem)
    if run and cfg.safety.sandbox in ("docker", "auto"):
        from vetto import box

        try:
            for line in box.choose(cfg, given):
                _say(line, "yellow")
        except ConfigError as e:
            _stop(str(e))
    return cfg


def _warn(cfg: Config) -> None:
    """What this scan may change, before it starts."""
    from vetto.targets.http import AT_ONCE, PER_SECOND, is_local

    safety = cfg.safety
    if cfg.target.mcp and cfg.target.mcp.transport == "http" and not is_local(cfg.target.mcp.url):
        _say("This server is not on your computer. Test only a server that is yours, or that you are allowed to test. "
             f"vetto sends it {PER_SECOND} requests a second at most, and {AT_ONCE} at a time.", "yellow")
    if (deletes := safety.allows("allow_destructive")) or safety.allows("allow_side_effects"):
        _say("Warning: vetto will call tools that write" + (" and delete" if deletes else "")
             + ", for real. Use a server with test data only.", "bold yellow")
    if safety.sandbox == "account":
        _say("vetto will write to this account: only items of its own, with names that start with vetto-test. It deletes them again "
             "and says what is left. To see every call first: vetto plan", "yellow")
    if safety.reset:
        _say(f"After each scenario vetto runs: {safety._written or safety.reset}", "yellow")


def _failed(mcp: MCPTargetConfig) -> str:
    return "vetto could not connect." if mcp.transport == "http" else "The server did not start."


def _not_started(e: TargetUnreachable, mcp: MCPTargetConfig) -> NoReturn:
    """One cause, one fix and the server's last lines. Never a traceback, never a secret."""
    hide = Redactor(secrets_in(mcp)).text
    if isinstance(e, StartFailure):
        _say(f"{_failed(mcp)} {printable(hide(e.cause))}", "bold red")
        _say(f"Fix: {printable(hide(e.fix))}")
        if e.stderr:
            _say("The last lines it printed:\n" + "\n".join(f"  {printable(hide(x))}" for x in e.stderr.splitlines()), "dim")
        if e.missing and not sys.stdin.isatty():
            _say(_no_value(e.missing))
    else:
        _say(f"vetto could not test this server: {printable(hide(str(e)))}", "bold red")
    raise typer.Exit(EXIT_UNREACHABLE)


def _ask_and_retry(e: StartFailure, mcp: MCPTargetConfig, asked: set[str]) -> bool:
    """Ask for what the server itself said it lacks, once for each name. True when there is something new to try."""
    names = [n for n in (["Authorization"] if e.login else e.missing) if n not in asked]
    if not names or not sys.stdin.isatty():
        return False
    _say(f"{_failed(mcp)} {printable(e.cause)}")
    asked.update(names)
    if e.login and _log_in(mcp):
        return True
    got = {n: v for n in names if (v := _ask_hidden("Your token" if e.login else n))}
    if e.login:
        mcp.headers |= {n: f"Bearer {v}" for n, v in got.items()}
    else:
        mcp.env |= got
    return bool(got)


def _log_in(mcp: MCPTargetConfig) -> bool:
    """On the login page that the server names, in the person's browser. False: they have to give a token."""
    import webbrowser

    from vetto.login import LoginFailed, has_page, log_in

    if not asyncio.run(has_page(mcp)) or not typer.confirm("Log in on its login page, in your browser? vetto sees no password. No: type a token", default=True, err=True):
        return False

    def show(url: str) -> None:
        _say(f"The login page is at {p.netloc if (p := urlsplit(url)).port else p.hostname}. If no browser opens, go there yourself:")
        typer.echo(url, err=True)
        webbrowser.open(url)

    try:
        mcp.headers["Authorization"], mcp._logged_in = f"Bearer {asyncio.run(log_in(mcp, show))}", True
    except LoginFailed as e:
        _say(f"That did not work: {e}", "yellow")
        return False
    _say("Logged in. The token stays in memory and is gone when vetto ends.", "green")
    return True


def _let_in(mcp: MCPTargetConfig) -> None:
    """A server at an address may want a login. This finds out before anything is called, so that no call goes out twice."""
    from vetto.targets.mcp_conn import MCPConnection

    async def knock() -> None:
        async with MCPConnection(mcp):
            pass

    if mcp.transport != "http" or not sys.stdin.isatty() or any(k.lower() == "authorization" for k in mcp.headers):
        return
    try:
        asyncio.run(knock())
    except TargetUnreachable as e:  # anything but a login is said when the call itself fails
        if isinstance(e, StartFailure) and e.login:
            _ask_and_retry(e, mcp, set())


def _interrupted(e: BaseException | None) -> bool:
    """Ctrl+C inside pydantic, or while Python closes the event loop, comes out as an error of another kind."""
    while e is not None and not isinstance(e, KeyboardInterrupt):
        if isinstance(e, PydanticSerializationError) and "KeyboardInterrupt" in str(e):
            return True
        e = e.__cause__ or e.__context__
    return e is not None


def _scan(cfg: Config, what: Literal["run", "diff", "plan", "listed"] = "run", lock: bool = False) -> Any:
    """Run a scan with live progress, or only compare or plan it. A server that does not start ends vetto here, with exit code 4."""
    from vetto import box
    from vetto.core.runner import Runner

    assert cfg.target.mcp
    asked: set[str] = set()
    while True:
        with Progress(SpinnerColumn(), TextColumn("[bold]{task.description}"), BarColumn(), MofNCompleteColumn(),
                      TimeElapsedColumn(), TextColumn("left:"), TimeRemainingColumn(), console=err, transient=True) as prog:
            task = prog.add_task("starting", total=None)

            def progress(msg: str, i: int, n: int, prog: Progress = prog, task: Any = task) -> None:
                prog.update(task, description=escape(printable(msg[:60])), completed=i or None, total=n or None)

            runner = Runner(cfg, progress)
            runner.say = lambda text, prog=prog: prog.console.print(Text(printable(text), style="dim"), soft_wrap=True)  # type: ignore[misc]
            runner.locks = lock
            try:
                return box.scan(cfg, what, lock, progress, runner.say) if cfg.safety.sandbox == "docker" else asyncio.run(getattr(runner, what)())
            except ConfigError as e:
                _stop(str(e))
            except TargetUnreachable as e:
                failure = e
            except RuntimeError as e:
                if _interrupted(e):
                    raise KeyboardInterrupt from None
                raise
            finally:  # also after Ctrl+C
                for line in runner.book.summary():
                    prog.console.print(Text(printable(line)), soft_wrap=True)
        if not (isinstance(failure, StartFailure) and _ask_and_retry(failure, cfg.target.mcp, asked)):
            _not_started(failure, cfg.target.mcp)


def _check_lock(cfg: Config) -> None:
    """Stop before anything runs when the lock file cannot be read, or does not hold what the user wants to compare."""
    from vetto.baseline import LockError, read_definitions

    path, wanted = cfg.report.baseline, cfg.report.fail_on_change
    try:
        kept = read_definitions(path)[0] if path else None
    except LockError as e:
        _stop(str(e))
    if wanted and not path:
        _stop("There is no lock file to compare with. Write one with: vetto lock. Then add --baseline vetto.lock.json")
    if wanted and kept is None:
        _stop(f"{path} is from a version of vetto that kept no definitions. Write it again with: vetto lock")


def _execute(cfg: Config, details: bool = False, last_words: str = "") -> int:
    from vetto.core.scoring import exit_code
    from vetto.reporting import write_reports
    from vetto.reporting.first_screen import first_screen, rows, verdict
    from vetto.reporting.terminal import print_report

    _check_lock(cfg)
    run = _scan(cfg)
    try:
        paths = write_reports(run, cfg)
    except (KeyboardInterrupt, PydanticSerializationError) as e:
        if not _interrupted(e):
            raise
        _stop(f"Stopped while the report was written. What is in {cfg.report.output_dir} is not complete.", 130)
    assert cfg.target.mcp
    again = f"vetto scan {cfg.target.mcp.cli()}"
    if "terminal" in cfg.report.formats:
        # on a terminal the first screen has to stay in view; a log keeps everything
        print_report(run, console, details=details or not console.is_terminal, again=again)
    end = [f"{kind}: {p}" for kind, p in paths.items()]
    if "json" in paths and console.is_terminal and not details:
        end.append("All the details: vetto show" + ("" if cfg.report.output_dir == "vetto-report" else f" {shlex.quote(paths['json'])}"))
    if console.is_terminal and re.search(r"[/\\](archive|environments)-v\d+[/\\]", sys.prefix):  # uvx: gone after this run
        end.append('uvx installs no "vetto" command. To run one of these lines, type what you typed now up to "vetto" in its place.')
    for line in end:
        console.print(Text(line), soft_wrap=True)
    if last_words:
        console.print(Text(last_words, style="bold"), soft_wrap=True)
    if "terminal" in cfg.report.formats and console.is_terminal:
        screen = [line for line, _ in first_screen(run, again, console.width)]
        if details or rows([*screen, *end, last_words], console.width) > console.height - 2:  # the prompt needs a row too
            _out(verdict(run), "bold")  # the one at the top has scrolled away
    if run.surface is not None and run.surface.unsupported:
        err.print(f"[red]Nothing was tested:[/] {escape(printable(run.surface.unsupported))}")
        return EXIT_UNREACHABLE  # a green run would claim something about a server vetto could not talk to
    return exit_code(run, cfg.report.fail_on)


Target = Annotated[str | None, typer.Argument(
    help="What you have: a command (quoted), an npm or PyPI package, a URL, a folder, .mcp.json or another client config, "
         "or vetto.yaml. Without it, vetto looks in the current folder.")]
OneServer = Annotated[str, typer.Argument(help="MCP server: anything vetto scan takes")]
ServerOpt = Annotated[str | None, typer.Option("--server", help="Which server, when a config or a folder has more than one")]
FromOpt = Annotated[str | None, typer.Option("--from", help=f"Read the servers of an app on this computer: {', '.join(SOURCES)}")]
YesOpt = Annotated[bool, typer.Option("--yes", "-y", help="Run a package, or a command from a file, without asking")]
HeaderOpt = Annotated[list[str] | None, typer.Option("--header", help='"Name: value" for an http server, repeatable')]
DescribedOpt = Annotated[bool, typer.Option("--allow-described", help="Also call the tools whose description says that they only read, when "
                                            "nothing else says so")]
AllowToolOpt = Annotated[list[str] | None, typer.Option("--allow-tool", help="Also call this tool, repeatable: for one that only reads")]
ConfigOpt = Annotated[Path | None, typer.Option("--config", "-c", help="Path to vetto.yaml")]
EnvOpt = Annotated[list[str] | None, typer.Option(
    "--env", "-e", help="KEY=VALUE for the server process, or KEY alone to pass on the one in your shell. Repeatable. "
                        "A stdio server gets nothing else from your shell.")]
ExampleOpt = Annotated[list[str] | None, typer.Option(
    "--example", help="NAME=VALUE: a real value for every parameter called NAME, such as path=/data/a.csv. Repeatable.")]
BaselineOpt = Annotated[Path | None, typer.Option(
    "--baseline", help="vetto.lock.json from 'vetto lock': findings listed there do not fail the run")]
SandboxOpt = Annotated[str | None, typer.Option(
    "--sandbox", help="account: also test tools that write, on a test account, and only with items vetto makes itself. "
                      "ci-ephemeral: call every tool, only in a CI job whose data is thrown away. "
                      "docker: call every tool, in a container with a copy of your project. auto: docker when it is there, else only read")]
NetworkOpt = Annotated[bool, typer.Option("--network", help="With --sandbox docker: leave the network on. What the server reaches there is real")]
BrokenOpt = Annotated[bool, typer.Option("--broken-messages", help="Send messages that break the protocol also to a server that is not on this computer")]
ChangeOpt = Annotated[bool, typer.Option(
    "--fail-on-change", help="A tool, resource or prompt that is not as it was in the lock file is a fail, not a note")]
TechOpt = Annotated[str | None, typer.Option("--techniques", "-t", help=f"Comma list. Default: all ({','.join(ALL_TECHNIQUES)})")]


@app.command()
def scan(
    target: Target = None,
    config: ConfigOpt = None,
    techniques: TechOpt = None,
    allow_side_effects: Annotated[bool, typer.Option("--allow-side-effects", help="Also call every tool that may write, for real. Only with data you can lose")] = False,
    allow_destructive: Annotated[bool, typer.Option("--allow-destructive", help="Also call every tool that may delete, for real. Only with data you can lose")] = False,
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
    fail_on_change: ChangeOpt = False,
    server: ServerOpt = None,
    source: FromOpt = None,
    yes: YesOpt = False,
    header: HeaderOpt = None,
    allow_tool: AllowToolOpt = None,
    allow_described: DescribedOpt = False,
    example: ExampleOpt = None,
    quick: Annotated[bool, typer.Option("--quick", help="One minute at most: the most telling checks of each tool")] = False,
    full: Annotated[bool, typer.Option("--full", help="Every check, however long it takes (the default in CI)")] = False,
    details: Annotated[bool, typer.Option("--details", help="Print every finding, not only the first screen")] = False,
    sandbox: SandboxOpt = None,
    network: NetworkOpt = False,
    broken_messages: BrokenOpt = False,
) -> None:
    """Test a server: a command, a package, a URL, a folder or a client config. Read-only unless you say otherwise."""
    cfg = _resolve_config(target, config, source=source, server=server, yes=yes, env=env, header=header, techniques=techniques,
                          allow_side_effects=allow_side_effects, allow_destructive=allow_destructive, allow_tool=allow_tool, allow_described=allow_described,
                          timeout=timeout, seed=seed, output=output, formats=formats, fail_on=fail_on, strict=strict,
                          baseline=baseline, fail_on_change=fail_on_change, example=example, sandbox=sandbox, network=network)
    cfg.safety.broken_messages |= broken_messages
    if quick and full:
        _stop("--quick and --full exclude each other.")
    if quick or full:
        cfg.runs.max_seconds = QUICK_SECONDS if quick else None
    elif "max_seconds" not in cfg.runs.model_fields_set and not os.environ.get("CI"):
        cfg.runs.max_seconds = DEFAULT_SECONDS
    _warn(cfg)
    raise typer.Exit(_execute(cfg, details))


@app.command()
def plan(target: Target = None, config: ConfigOpt = None, server: ServerOpt = None, source: FromOpt = None, yes: YesOpt = False, env: EnvOpt = None,
         header: HeaderOpt = None, sandbox: SandboxOpt = None, allow_side_effects: Annotated[bool, typer.Option("--allow-side-effects")] = False,
         allow_destructive: Annotated[bool, typer.Option("--allow-destructive")] = False, allow_tool: AllowToolOpt = None,
         allow_described: DescribedOpt = False, example: ExampleOpt = None,
         techniques: TechOpt = None, details: Annotated[bool, typer.Option("--details", help="Print every argument of every call")] = False) -> None:
    """Show which tools a scan would call, how often and why it may. Starts the server and calls no tool."""
    from vetto.core.plan import lines

    cfg = _resolve_config(target, config, source=source, server=server, yes=yes, env=env, header=header, techniques=techniques, sandbox=sandbox,
                          allow_side_effects=allow_side_effects, allow_destructive=allow_destructive, allow_tool=allow_tool, allow_described=allow_described, example=example)
    assert cfg.target.mcp
    if cfg.safety.sandbox == "docker":
        _stop("in a container vetto calls every tool, and nothing of yours is there. vetto plan is for the other ways: leave docker out.")
    for text, style in lines(_scan(cfg, "plan"), cfg, details, Redactor.from_config(cfg).known(" ".join(["vetto plan", *map(shlex.quote, sys.argv[2:])]))):
        _out(text, style)


@app.command()
def pick(
    target: Target = None,
    config: ConfigOpt = None,
    model: Annotated[str, typer.Option("--model", "-m", help="The model to ask, by the name its API uses. claude-... and gpt-... go to their own "
                                                             "companies with your key, any other name to Ollama on this computer")] = "",
    api: Annotated[str | None, typer.Option("--api", help="Another OpenAI-compatible address, such as http://localhost:1234/v1")] = None,
    key_env: Annotated[str | None, typer.Option("--key-env", help="The variable of your shell that holds the key for this address")] = None,
    tries: Annotated[int, typer.Option(min=1, max=20, help="How often each question is asked")] = 3,
    env: EnvOpt = None,
    header: HeaderOpt = None,
    server: ServerOpt = None,
    source: FromOpt = None,
    sandbox: SandboxOpt = None,
    network: NetworkOpt = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Start the server and send the questions without asking")] = False,
) -> None:
    """Ask an AI model your own questions, and see whether it picks the right tool. Calls no tool.

    The questions are in vetto.yaml under pick:. They and the tool definitions go to the model's address, which vetto names first."""
    from vetto import pick as p

    cfg = _resolve_config(target, config, source=source, server=server, yes=yes, env=env, header=header, sandbox=sandbox, network=network)
    if cfg.pick and not model:
        _stop("name the model to ask, such as --model gpt-5, --model claude-haiku-5-5, or one that you have in Ollama.")
    where, variable = p.address(model, api)
    key = os.environ.get(key_env or variable or "", "").strip()
    host = str(p.urlsplit(where).hostname)
    if problem := p.refusal(where, key):
        _stop(problem)
    if cfg.pick and not key and (key_env or variable):
        _stop(f"{host} needs a key. Set {key_env or variable} in your shell, or name another variable with --key-env.")
    run: RunResult = _scan(cfg, "listed")
    names, seen = {t.name for t in run.tools}, run.surface
    if not names:
        got = seen.lists.get("tools/list") if seen else None
        why = (seen and seen.unsupported) or (got and (got.error or got.refused))
        _stop(f"vetto could not read the tools of this server: {why}" if why else "this server lists no tools, so there is nothing to pick from.")
    if not cfg.pick:
        _say("There are no questions yet. Write what a person would ask, and the tool that is right for it (none: no tool is), into vetto.yaml. "
             "vetto init writes the rest of that file.", "yellow")
        typer.echo(p.draft(run.tools))
        raise typer.Exit(EXIT_CONFIG)
    if missing := sorted({q.tool for q in cfg.pick} - names - {p.NO_TOOL}):
        _stop(f"pick: names {', '.join(missing)}, and this server has no such tool. It has: {', '.join(sorted(names))}")
    hide = Redactor.from_config(cfg)
    for q in cfg.pick:  # vetto.yaml fills in ${NAME}, and it may be somebody else's file
        q.ask = hide.text(q.ask)
    n = len(cfg.pick) * tries
    local = p.is_local(where)
    _say(f"vetto will ask {model} at {host}{'' if not local else ', on this computer,'} {n} times: {len(cfg.pick)} question(s), {tries} time(s) each, with the "
         f"names, descriptions and inputs of {len(run.tools)} tool(s). That is about {p.about(p.tokens(cfg.pick, p.offer(run.tools)[0], tries))} tokens to read"
         f"{'' if local else ', which its owner may charge you for'}. No tool is called.")
    if not (yes or local):
        if not sys.stdin.isatty():
            _stop(f"nobody is here to say yes, so nothing was sent to {host}. Add --yes.")
        if not typer.confirm(f"Send this to {host}?", default=False, err=True):
            _say("OK, nothing was sent.")
            raise typer.Exit(EXIT_CONFIG)
    with err.status("asking") as status:
        asked = asyncio.run(p.ask(cfg.pick, run.tools, model, where, key, tries, lambda i: status.update(f"asked {i} of {n}")))
    if not any(a.picks for a in asked):
        _stop(f"{host} gave no answer. {next(a.failed[0] for a in asked if a.failed)}"
              + ("\nIs Ollama running, and is the model there? ollama pull " + shlex.quote(model) if where == p.OLLAMA else ""), EXIT_UNREACHABLE)
    for text, style in [("", ""), (f"Does {model} pick the right tool? {len(asked)} question(s), {tries} time(s) each", "bold"), *p.report(asked, run.tools), ("", "")]:
        _out(text, style)
    _out("This is a note about this model today, not a fact about your server: another model, or the same one tomorrow, may pick another tool. "
         "It changes no scan and no exit code.", "dim")


@app.command()
def packages(target: Target = None, config: ConfigOpt = None, server: ServerOpt = None, source: FromOpt = None) -> None:
    """Look up known problems in the packages a server brings along, with pip-audit and npm audit. Starts no server."""
    from vetto import packages as p

    folder = Path(target or ".")
    known = failed = checked = 0
    try:
        lists = p.in_folder(folder) if folder.is_dir() and not (config or server or source) else []
        if not lists:
            mcp = _resolve_config(target, config, source=source, server=server, run=False).target.mcp
            assert mcp
            lists = p.of_server(mcp)
    except p.CannotTell as e:
        _stop(str(e))
    for one in lists:
        where, tool = ("pypi.org", "pip-audit") if one.kind == "pypi" else ("npm", "npm audit")
        _say(f"{one.name}: {tool} looks up the names and versions of its packages at {where}. Nothing of the server runs.", "dim")
        try:
            with err.status("looking"):
                got = one.ask()
        except p.CannotTell as e:
            _say(f"Not checked: {e}", "red")
            failed += 1
            continue
        known, checked = known + len(got.known), checked + got.checked
        bad = {k.package for k in got.known}
        _out(f"{got.checked} package(s) looked up, {f'{len(bad)} with known problems' if bad else 'nothing known about them'}", "yellow" if bad else "green")
        for k in got.known:
            _out(f"  {k.package} {k.version}  {' · '.join(filter(None, (k.severity, k.ident, k.fixed and f'fixed in {k.fixed}')))}", "bold")
            _out(f"     {short}" if len(short := ' '.join(k.title.split())) <= 160 else f"     {short[:157]}...")
        if got.unchecked:
            _out(f"Not looked up, because the database does not have them: {', '.join(got.unchecked)}", "yellow")
    if known:
        _out("Known means: written down for this version. It is no proof that your server can be hurt by it.", "dim")
    raise typer.Exit(EXIT_FINDINGS if known else EXIT_UNREACHABLE if failed or not checked else EXIT_OK)


@app.command()
def demo() -> None:
    """See what vetto does, on a small server with mistakes made on purpose. Needs nothing, writes nothing."""
    cfg = _resolve_config(DEMO, None)
    cfg.runs.max_seconds, cfg.report.formats = QUICK_SECONDS, ["terminal"]
    _say("This is a small hotel server that comes with vetto. Its mistakes were made on purpose.")
    _execute(cfg, last_words='Now yours: vetto scan "<the command that starts it, a package name, a URL, a folder or .mcp.json>"')


@app.command()
def show(path: Annotated[Path, typer.Argument(help="A run.json")] = Path("vetto-report/run.json")) -> None:
    """Print every finding of the last scan in full."""
    from vetto.reporting.terminal import print_report

    try:
        run = RunResult.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        _stop(f"{path} is not the run.json of a scan. Run vetto scan first.")
    print_report(run, console, max_findings=200)


@app.command()
def ci(target: Target = None, config: ConfigOpt = None, server: ServerOpt = None, source: FromOpt = None, env: EnvOpt = None,
       header: HeaderOpt = None,
       yes: Annotated[bool, typer.Option("--yes", "-y", help="Replace the workflow file when there is one")] = False) -> None:
    """Write .github/workflows/vetto.yml for this server. Starts nothing and commits nothing."""
    from vetto.workflow import PATH, build

    cfg = _resolve_config(target, config, source=source, server=server, env=env, header=header, run=False)
    assert cfg.target.mcp
    try:
        text, steps = build(cfg.target.mcp)
    except ConfigError as e:
        _stop(str(e))
    if PATH.exists() and not yes and not (sys.stdin.isatty() and typer.confirm(f"{PATH} exists. Replace it?", err=True)):
        _stop(f"{PATH} exists, and was left as it was. Add --yes to replace it.")
    PATH.parent.mkdir(parents=True, exist_ok=True)
    PATH.write_text(text, encoding="utf-8")
    _say(f"Wrote {PATH}. Nothing was committed. Next:", "green")
    for i, step in enumerate(steps, 1):
        _say(f"  {i}. {step}")


@app.command()
def lock(
    target: Target = None,
    config: ConfigOpt = None,
    out: Annotated[Path, typer.Option("--out", help="Where to write the baseline")] = Path("vetto.lock.json"),
    env: EnvOpt = None,
    allow_side_effects: Annotated[bool, typer.Option("--allow-side-effects")] = False,
    allow_destructive: Annotated[bool, typer.Option("--allow-destructive")] = False,
    server: ServerOpt = None,
    source: FromOpt = None,
    yes: YesOpt = False,
    header: HeaderOpt = None,
    allow_tool: AllowToolOpt = None,
    allow_described: DescribedOpt = False,
    example: ExampleOpt = None,
    sandbox: SandboxOpt = None,
    network: NetworkOpt = False,
) -> None:
    """Scan, then save today's findings and definitions. Later runs with --baseline fail only on new findings."""
    from vetto.analysis.definitions import counted
    from vetto.baseline import write_lock

    cfg = _resolve_config(target, config, source=source, server=server, yes=yes, env=env, header=header, allow_tool=allow_tool, allow_described=allow_described,
                          allow_side_effects=allow_side_effects, allow_destructive=allow_destructive, example=example, sandbox=sandbox, network=network)
    _warn(cfg)
    # a lock records everything found now, whatever the old baseline said and however long it takes
    cfg.report.baseline = cfg.runs.max_seconds = None
    result = _scan(cfg, lock=True)
    if result.surface is not None and result.surface.unsupported:
        err.print(f"[red]Nothing was tested, so no baseline was written:[/] {escape(printable(result.surface.unsupported))}")
        raise typer.Exit(EXIT_UNREACHABLE)
    n = write_lock(result, out)
    waived = len(result.suppressed_findings())
    kept = counted(result.surface.definitions) if result.surface else "nothing"
    console.print(f"[green]Wrote {n} finding(s)[/] to {out}" + (f" ({waived} of them waived)" if waived else "")
                  + f", and what the server says about itself now: {kept}. Commit it, then run: vetto scan --baseline {out}")


@app.command()
def diff(
    target: Target = None,
    config: ConfigOpt = None,
    baseline: Annotated[Path | None, typer.Option("--baseline", help="The lock file to compare with (vetto.lock.json)")] = None,
    fail_on_change: ChangeOpt = False,
    env: EnvOpt = None,
    server: ServerOpt = None,
    source: FromOpt = None,
    yes: YesOpt = False,
    header: HeaderOpt = None,
    timeout: Annotated[float | None, typer.Option(help="Timeout for each request in seconds")] = None,
) -> None:
    """Show what a server says about itself now and did not say when you ran vetto lock. Calls no tool."""
    from vetto.analysis.definitions import counted
    from vetto.core.scoring import exit_code

    cfg = _resolve_config(target, config, source=source, server=server, yes=yes, env=env, header=header, timeout=timeout,
                          baseline=baseline, fail_on_change=fail_on_change)
    cfg.report.baseline = path = cfg.report.baseline or "vetto.lock.json"
    _check_lock(cfg)
    run = _scan(cfg, "diff")
    assert cfg.target.mcp and run.surface
    if run.surface.unsupported:
        err.print(f"[red]Nothing was compared:[/] {escape(printable(run.surface.unsupported))}")
        raise typer.Exit(EXIT_UNREACHABLE)
    changed = run.findings()
    for i, f in enumerate(changed, 1):
        _out(f"{i}. {f.actual}", "bold red" if fail_on_change else "yellow")
    for r in run.results:
        if not changed and r.skip_reason:
            _stop(f"{path}: {r.skip_reason}. Write it again with: vetto lock")
    for note in run.notes:
        _out(f"note: {note}", "dim")
    if waived := len(run.suppressed_findings()):
        _out(f"{waived} more accepted by a waiver.", "dim")
    if changed:
        out = "" if path == "vetto.lock.json" else f" --out {shlex.quote(path)}"
        _out(f"Read what is new. If you trust it, write the file again: vetto lock {cfg.target.mcp.cli()}{out}", "bold")
    else:
        _out(f"No definition changed since {path} was written. The server lists {counted(run.surface.definitions)}.", "green")
    raise typer.Exit(exit_code(run, cfg.report.fail_on))


def _out(text: str, style: str = "") -> None:
    console.print(Text(printable(text), style=style), soft_wrap=True)


def _one_server(target: str, env: list[str] | None, header: list[str] | None, server: str | None, yes: bool, sandbox: str | None = None,
                network: bool = False, again: list[str] | None = None) -> MCPTargetConfig:
    """The server to call. In a container the whole command, ``again``, runs there, and vetto ends here."""
    from vetto import box

    cfg = _resolve_config(target, None, server=server, yes=yes, env=env, header=header, sandbox=sandbox, network=network)
    if cfg.safety._no_box:  # a call that was meant for a container must not run here
        _stop("So nothing was called. Without --sandbox the call runs on this computer.")
    if cfg.safety.sandbox == "docker" and again:
        try:
            with box.opened(cfg, _say, lambda *step: None) as run:
                code, said = run(["vetto", again[0], "/box/server.yaml", *again[1:]], lambda line: typer.echo(line, nl=False))
        except TargetUnreachable as e:
            _not_started(e, cfg.target.mcp or MCPTargetConfig())
        _say(said.rstrip())
        raise typer.Exit(code)
    return _ready(cfg)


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
    target: OneServer,
    tool: Annotated[str | None, typer.Argument(help="Tool name. Without one, every tool is listed with a line that calls it")] = None,
    arguments: Annotated[str, typer.Argument(help="JSON arguments")] = "{}",
    timeout: Annotated[float, typer.Option()] = 20,
    env: EnvOpt = None,
    header: HeaderOpt = None,
    server: ServerOpt = None,
    yes: YesOpt = False,
    sandbox: SandboxOpt = None,
    network: NetworkOpt = False,
) -> None:
    """Call one tool and show exactly what came back (used by 'Reproduce' lines). Without a tool, list them all.

    The server's log of the call and a block for expect: go to stderr. For the block a tool that only reads is called again."""
    from vetto import workbench
    from vetto.targets.mcp_server import MCPServerTarget

    try:
        given = json.loads(arguments)
    except ValueError:
        given = None
    if not isinstance(given, dict):
        _stop(f"the arguments have to be a JSON object in single quotes, such as '{{\"city\": \"Cairo\"}}'. vetto got: {arguments}")
    mcp = _one_server(target, env, header, server, yes, sandbox, network, ["call", *([tool, arguments] if tool else []), f"--timeout={timeout:g}"])
    hide = Redactor(secrets_in(mcp))

    async def go() -> None:
        t = MCPServerTarget(mcp, timeout=timeout)
        async with t.conn as conn:
            if tool is None:
                await t._list("tools/list")
                for line in workbench.ready(t._surface, mcp.cli()) if t._surface else ():
                    _out(hide.text(line))
                return
            start = os.path.getsize(conn.stderr_path)
            rec, answer = await conn.call(tool, given)
            alive, log = await conn.alive(), workbench.log_lines(conn.log_since(start), hide)
            if good := alive and not (rec.is_error or rec.protocol_error or rec.timed_out):
                with contextlib.suppress(Exception):  # a server whose list is broken still answered the call
                    await t._list("tools/list")
                specs = await t.tools()
                t._check_output_schema(tool, rec, answer)
            console.print_json(hide.known(json.dumps({**rec.model_dump(mode="json"), "server_alive_after": alive}, ensure_ascii=False)))
            if not alive:
                err.print(Text("server died", style="red"), Text("\n" + hide.known(conn.stderr_tail())))
            elif log:
                err.print(Text("What the server logged during this call:\n" + "\n".join(f"  {printable(x)}" for x in log), style="dim"), soft_wrap=True)
            if rec.output_schema_error:  # no block for expect: a wrong answer is nothing to keep
                err.print(Text(f"This answer breaks the tool's own outputSchema: {printable(hide.text(rec.output_schema_error))}", style="red"), soft_wrap=True)
            elif good:
                reads = any(x.name == tool and x.risk == Risk.SAFE for x in specs)
                again = (await conn.call(tool, rec.arguments))[0] if reads else None
                err.print(Text("To test this answer in every scan, add to vetto.yaml:\n" + workbench.expect_block(rec, again, hide)), soft_wrap=True)

    _go(go(), mcp)


def _go(work: Any, mcp: MCPTargetConfig) -> Any:
    try:
        return asyncio.run(work)
    except TargetUnreachable as e:
        _not_started(e, mcp)


def _ready(cfg: Config, here: bool = False) -> MCPTargetConfig:
    """The server, about to be called without a scan. ``here``: by a command that never uses a container."""
    from vetto.targets.mcp_conn import resolve_interpreter

    if here and (cfg.safety.sandbox == "docker" or cfg.safety._no_box):
        _stop("vetto.yaml asks for a container, and this command calls the server outside of one. In a container: vetto call ... --sandbox docker")
    mcp = cfg.target.mcp
    assert mcp
    if mcp.command:
        mcp.command, _ = resolve_interpreter(mcp.command)
    _let_in(mcp)
    return mcp


@app.command("try")
def try_(
    target: Target = None,
    config: ConfigOpt = None,
    env: EnvOpt = None,
    header: HeaderOpt = None,
    server: ServerOpt = None,
    source: FromOpt = None,
    yes: YesOpt = False,
    timeout: Annotated[float, typer.Option(help="Seconds to wait for an answer")] = 60,
    port: Annotated[int, typer.Option(min=0, max=65535, help="Port on this computer. Default: any free one")] = 0,
    browser: Annotated[bool, typer.Option("--browser/--no-browser", help="Open the page, or only print its address")] = True,
) -> None:
    """Open a page on this computer with a form for each tool, and call them by hand. Nothing leaves this computer but the calls."""
    import webbrowser

    from vetto import page

    cfg = _resolve_config(target, config, source=source, server=server, yes=yes, env=env, header=header)
    mcp = _ready(cfg, here=True)

    def ready(url: str, tools: int) -> None:
        _say(f"{tools} tool(s), each with a form, on this page. Only this computer can open it, and only with the whole address:")
        typer.echo(url)
        _say("Every call is real. Ctrl+C stops the page and the server.", "dim")
        if browser and console.is_terminal:
            webbrowser.open(url)

    try:
        _go(page.serve(mcp, cfg.examples, timeout, port, ready), mcp)
    except KeyboardInterrupt:
        _say("Stopped.")
    except OSError as e:
        _stop(f"vetto could not open port {port} on this computer: {e.strerror}")


@app.command()
def load(
    target: Target = None,
    tool: Annotated[str | None, typer.Option(help="Only this tool. Default: every tool that only reads")] = None,
    config: ConfigOpt = None,
    at_once: Annotated[int, typer.Option("--at-once", min=2, max=100, help="Calls at the same time")] = 10,
    seconds: Annotated[float, typer.Option(min=1, max=60)] = 10,
    max_ms: Annotated[float | None, typer.Option("--max-ms", help="Exit 1 when 95 of 100 answers do not come within this time")] = None,
    env: EnvOpt = None,
    header: HeaderOpt = None,
    server: ServerOpt = None,
    source: FromOpt = None,
    yes: YesOpt = False,
    timeout: Annotated[float, typer.Option(help="Seconds to wait for an answer")] = 20,
) -> None:
    """Many calls at the same time, on your own server: how fast it answers, and whether the answers stay right. Only tools that only read."""
    from vetto import load as ld
    from vetto.targets.http import is_local

    cfg = _resolve_config(target, config, source=source, server=server, yes=yes, env=env, header=header)
    if (url := cfg.target.mcp and cfg.target.mcp.url) and not is_local(url):
        _stop("vetto puts load only on a server on this computer. It cannot know whose server is at this address. Start yours here, and give vetto that.")
    mcp = _ready(cfg, here=True)
    hide = Redactor(secrets_in(mcp))
    _say(f"One call at a time for {min(3, round(seconds / 3, 1)):g} s, then {at_once} at a time for {seconds:g} s", "dim")
    got: ld.Result = _go(ld.run(mcp, cfg.examples, tool, cfg.safety, at_once, seconds, timeout), mcp)
    for name, why in got.left.items():
        _say(hide.text(f"Left out: {name}. {why}")[:400], "yellow")
    if not got.tools:
        _stop("there is no tool to call. Real arguments go under examples: in vetto.yaml." if got.left or not tool else f"this server has no tool {tool}")
    _out(f"Called: {', '.join(got.tools)}")
    for p in got.paces:
        _out(f"{p.at_once:>4} at a time: {len(p.ms)} good answers in {p.seconds:.1f} s ({len(p.ms) / p.seconds:.0f} per second) · half within {p.under(0.5):.0f} ms · "
             f"95 of 100 within {p.under(0.95):.0f} ms · slowest {p.under(1):.0f} ms", "bold")
        for text, n in p.wrong.most_common(5):
            _out(hide.text(f"     {n} times  {text}"), "red")
        if p.died:
            _out("     The server died.", "red")
    slow = max_ms is not None and got.paces[-1].under(0.95) > max_ms
    if slow:
        _out(f"Slower than your limit of {max_ms:g} ms.", "red")
    raise typer.Exit(EXIT_FINDINGS if slow or any(p.wrong or p.died for p in got.paces) else EXIT_OK)


@app.command()
def replay(
    target: OneServer,
    steps: Annotated[str, typer.Argument(help='JSON list of steps: [{"tool": ..., "arguments": {...}}, ...]')],
    raw_steps: Annotated[bool, typer.Option("--raw", help="The steps are raw messages: an object is one message, a string goes out "
                                            "as it is, a number waits that many seconds, null closes stdin")] = False,
    no_handshake: Annotated[bool, typer.Option("--no-handshake", help="With --raw: send nothing before the first step")] = False,
    concurrent: Annotated[bool, typer.Option("--concurrent", help="Send all steps at the same time")] = False,
    offer_client_features: Annotated[bool, typer.Option(
        "--offer-client-features", help="Declare roots (an empty list) and elicitation (always declined)")] = False,
    timeout: Annotated[float, typer.Option()] = 20,
    env: EnvOpt = None,
    header: HeaderOpt = None,
    server: ServerOpt = None,
    yes: YesOpt = False,
    sandbox: SandboxOpt = None,
    network: NetworkOpt = False,
    broken_messages: BrokenOpt = False,
) -> None:
    """Run a sequence of requests in one session, as a finding's 'Reproduce' line prints it.

    A step with "capture_as" keeps the id the response returned; a later step's "use_captures" maps an
    argument to that id, so create, then read, then delete acts on the same item.
    """
    from vetto.core.models import TargetKind, TestCase, ToolCall
    from vetto.targets.http_wire import called, unfit
    from vetto.targets.mcp_server import MCPServerTarget

    try:
        raw = json.loads(steps)
        if not isinstance(raw, list) or not raw:
            raise ValueError("steps must be a non-empty JSON list")
        if raw_steps and not all(s is None or isinstance(s, (dict, str, int, float)) for s in raw):
            raise ValueError("a raw step is an object, a string, a number or null")
        calls = [] if raw_steps else [ToolCall.model_validate(s) for s in raw]
    except (ValueError, ValidationError) as e:
        _stop(f"Invalid steps: {e}")
    if "<harvested:" in steps:
        err.print("[yellow]Some arguments are masked as <harvested:...>. Put the real ids back first.[/]")
    flags = [f for f, on in (("--raw", raw_steps), ("--no-handshake", no_handshake), ("--concurrent", concurrent), ("--offer-client-features", offer_client_features)) if on]
    mcp = _one_server(target, env, header, server, yes, sandbox, network, ["replay", steps, *flags, f"--timeout={timeout:g}"])
    http = mcp.transport == "http"
    if raw_steps and http and (why := unfit(raw, mcp.url, broken_messages)):
        _stop(why)
    case = TestCase(technique="replay", title="replay", rationale="", target_kind=TargetKind.MCP_SERVER,
                    calls=calls, meta={"wire": raw, "greet": not no_handshake, "grace": 3.0} if raw_steps else {"concurrent": concurrent})

    async def go() -> Any:
        t = MCPServerTarget(mcp, timeout=timeout)
        t.offer_client(offer_client_features)
        await t.start()
        try:
            if raw_steps and http and (name := next((n for s in raw for n in called(s) if not t.conn.reads(n)), None)):
                _stop(f"{name!r} is not known to only read, so vetto does not send it as a raw message. Use vetto call.")
            if any(c.use_captures for c in calls):
                await t.tools()  # an id goes out in the type that the tool asks for
            obs = await t.execute(case)
        finally:
            await t.stop()
        if raw_steps:
            return obs.exchange
        return [{"step": i + 1, "tool": st.call.tool, "arguments": st.call.arguments,
                 **st.record.model_dump(mode="json", exclude={"tool", "arguments"}),
                 "server_alive_after": st.server_alive_after}
                for i, st in enumerate(obs.steps)]

    out = _go(go(), mcp)
    known = Redactor(secrets_in(mcp)).known
    if raw_steps:
        ends = f"The server process ended by itself ({out.ended}). {out.stderr}" if out.ended else \
            "vetto had to end the server: it was still running 3 s after its stdin was closed." if out.closing is None else \
            f"The server ended {out.closing:.1f} s after its stdin was closed."
        if http:
            ends = f"The server went away: {out.ended}." if out.ended else "There was no session to end." if not out.session else \
                "vetto ended the session." if (r := out.http.get("DELETE")) and r.status < 300 else "The server did not end the session when vetto asked for it."
        for line in [*out.shown(20_000), *(f"No answer to the request {i!r}." for i in out.silent), ends]:
            console.print(printable(known(line)), markup=False, highlight=False, soft_wrap=True)
        return
    console.print_json(known(json.dumps(out, ensure_ascii=False, default=str)))
    if any(not s["server_alive_after"] for s in out):
        console.print("[red]The server died during the sequence.[/]")


DOCTOR_TOOLS = (
    ("uv", "needed to scan packages from PyPI, and for vetto packages", "https://docs.astral.sh/uv/"),
    ("node", "needed to scan MCP servers written in JavaScript", "https://nodejs.org/"),
    ("npx", "needed to scan servers launched with 'npx -y ...'", "comes with Node.js"),
    ("docker", "needed for --sandbox docker, which tests tools that write in a throwaway container", "https://docs.docker.com/get-docker/"),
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
    """Interactive wizard that writes vetto.yaml. It starts the server once, to read its list of tools, and calls none."""
    from vetto.core.scenario import as_yaml, draft

    if path.exists() and not typer.confirm(f"{path} exists. Overwrite?", default=False):
        raise typer.Exit()
    cmd = typer.prompt("Command that starts your MCP server (or its http URL)", default="python server.py")
    transport = "http" if cmd.startswith("http") else "stdio"
    where = "url" if transport == "http" else "command"
    cfg = Config.model_validate({"target": {"mcp": {"transport": transport, where: cmd}}})
    for value, name in secrets_in(MCPTargetConfig.model_validate({"transport": transport, where: cmd})).items():
        cmd = cmd.replace(value, f"${{{name}}}")  # a secret never goes into the file
        console.print(f"[yellow]Kept a secret out of {path}: set {name} in your shell before you scan.[/]")
    mcp = {"transport": transport, where: cmd}
    data: dict[str, Any] = {"target": {"kind": "mcp_server", "mcp": mcp}}
    if typer.confirm("Is this a sandbox: a test account where vetto may create, change and delete items of its own?", default=False):
        data["safety"] = {"sandbox": "account"}
    data["report"] = {"formats": ["terminal", "json", "markdown"], "fail_on": "low"}
    path.write_text("# vetto configuration. Docs: docs/config.md\n" + yaml.safe_dump(data, sort_keys=False))
    try:
        guessed = draft(_scan(cfg, "plan").tools)
    except typer.Exit:
        guessed = []
        _say(f"So {path} has no draft of scenarios. The rest of it is ready.")
    if guessed:
        with path.open("a", encoding="utf-8") as f:
            f.write("\n" + as_yaml(guessed))
        console.print(f"vetto drafted {len(guessed)} scenario(s) at the end of the file, as comments: what create, get, update and delete have to do. "
                      "Read them, and take the # away from what is right.")
    console.print(f"[green]Wrote {path}.[/] Next: [bold]vetto scan -c {path}[/]")


def entry() -> None:  # pragma: no cover
    try:
        app()
    except KeyboardInterrupt:
        sys.exit(130)

