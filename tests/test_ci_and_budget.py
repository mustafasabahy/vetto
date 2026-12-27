"""``vetto ci``, the time limit, the first screen and arithmetic tools."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Annotated

import pytest
import yaml
from pydantic import Field

from tests.conftest import ROOT, SERVERS, run, scan_server, server_cmd, server_config
from tests.easy import Computer
from vetto.config import MCPTargetConfig, SafetyConfig, load_config, secrets_in
from vetto.core.models import CaseResult, Evidence, Risk, RunResult, TestCase, ToolCall, ToolSpec, Verdict


@pytest.fixture
def pc(tmp_path: Path) -> Computer:
    return Computer(tmp_path)


# ------------------------------------------------------------------ vetto ci


def workflow(pc: Computer) -> tuple[dict, dict, str]:
    text = (pc.folder / ".github/workflows/vetto.yml").read_text()
    job = yaml.safe_load(text)["jobs"]["vetto"]
    script = next(s["run"] for s in job["steps"] if "vetto.yaml" in s.get("run", ""))
    return job, next(s for s in job["steps"] if "mustafasabahy/vetto" in s.get("uses", "")), re.search(
        r"<<'VETTO'\n(.*)\nVETTO", script, re.S).group(1)  # type: ignore[union-attr]


def test_ci_writes_a_workflow_that_gives_the_server_the_same_settings(pc: Computer, monkeypatch: pytest.MonkeyPatch) -> None:
    secrets = {"key": "it's \"odd\" $HOME \\ 1", "GITHUB_TOKEN": "ghp_" + "a1B2" * 6, "Authorization": "Bearer abcdef123456"}
    pc.write(".mcp.json", {"mcpServers": {
        "w": {"command": "npx", "args": ["-y", "@acme/w", "--key", secrets["key"], "a b"], "env": {"GITHUB_TOKEN": secrets["GITHUB_TOKEN"], "PLACE": "cairo"}},
        "web": {"type": "http", "url": "https://mcp.acme.example/mcp", "headers": {"Authorization": secrets["Authorization"]}}}})
    done = pc.vetto("ci", ".mcp.json", "--server", "w")
    assert done.code == 0 and "MCP_GITHUB_TOKEN, KEY" in done.out and "Nothing was committed" in done.out, done.out
    job, action, config = workflow(pc)
    assert job["env"] == {"KEY": "${{ secrets.KEY }}", "GITHUB_TOKEN": "${{ secrets.MCP_GITHUB_TOKEN }}"}
    assert not [s for s in secrets.values() if s in pc.files().replace((pc.folder / ".mcp.json").read_text(), "")]
    monkeypatch.setenv("KEY", secrets["key"])
    monkeypatch.setenv("GITHUB_TOKEN", secrets["GITHUB_TOKEN"])
    pc.write("made.yaml", config)
    mcp = load_config(pc.folder / "made.yaml").target.mcp
    assert mcp and mcp.env == {"GITHUB_TOKEN": secrets["GITHUB_TOKEN"], "PLACE": "cairo", "VETTO_KEY": secrets["key"]}
    assert secrets["key"] not in mcp.label(), "0.2.0 writes the command into run.json"
    pc.program("npx", code='for a in "$@"; do echo "$a"; done')
    ran = subprocess.run(mcp.argv(), env={**mcp.env, "PATH": pc.env["PATH"]}, capture_output=True, text=True, check=True)
    assert ran.stdout.splitlines() == ["-y", "@acme/w", "--key", secrets["key"], "a b"]
    inputs = yaml.safe_load((ROOT / "action.yml").read_text())["inputs"]
    assert set(action["with"]) <= set(inputs) and "baseline" not in action["with"]
    assert not any("allow" in str(v) for v in action["with"].values()), "read-only"

    kept = pc.vetto("ci", ".mcp.json", "--server", "web")
    assert kept.code == 3 and "left as it was" in kept.out and workflow(pc)[2] == config
    pc.write("vetto.lock.json", "{}")
    assert pc.vetto("ci", ".mcp.json", "--server", "web", "--yes").code == 0
    job, action, config = workflow(pc)
    assert json.loads(config)["target"]["mcp"]["headers"] == {"Authorization": "Bearer ${AUTHORIZATION}"}
    assert action["with"]["baseline"] == "vetto.lock.json" and action["with"]["upload-sarif"] is True


@pytest.mark.parametrize(("header", "secret", "value", "word"), [
    ("Authorization: Bearer tok-998877", "AUTHORIZATION", "tok-998877", "Bearer"), ("Authorization: Basic dXNlcjpwYXNz", "AUTHORIZATION", "dXNlcjpwYXNz", "Basic"),
    ("X-Api-Key: key-112233", "X_API_KEY", "key-112233", ""), ("Authorization: a b c-998877", "AUTHORIZATION", "a b c-998877", ""),
    ("X-Passphrase: correct horse77battery", "X_PASSPHRASE", "correct horse77battery", "")])
def test_the_secret_is_what_a_person_has(pc: Computer, monkeypatch: pytest.MonkeyPatch, header: str, secret: str, value: str, word: str) -> None:
    """A bare token stored as the secret gives the header that was typed. Before, it gave 401 every Monday."""
    done = pc.vetto("ci", "https://mcp.acme.example/mcp", "--header", header)
    assert done.code == 0 and secret in done.out and value not in done.out + pc.files(), done.out
    assert (f'{secret} is the token alone, without "{word} " in front' in done.out) == bool(word) == ('" in front' in pc.files())
    monkeypatch.setenv(secret, value)
    pc.write("made.yaml", workflow(pc)[2])
    mcp = load_config(pc.folder / "made.yaml").target.mcp
    assert mcp and [f"{k}: {v}" for k, v in mcp.headers.items()] == [header]


def test_a_very_short_token_from_a_variable(pc: Computer) -> None:
    """Fewer than six characters are no secret of their own, only as a part of the header."""
    pc.env["ACME"] = "abc"
    pc.write(".mcp.json", {"mcpServers": {"w": {"type": "http", "url": "https://mcp.acme.example/mcp", "headers": {"Authorization": "Bearer ${ACME}"}}}})
    done = pc.vetto("ci", ".mcp.json")
    assert done.code == 0 and json.loads(workflow(pc)[2])["target"]["mcp"]["headers"] == {"Authorization": "Bearer ${AUTHORIZATION}"}, done.out


def test_the_name_of_a_token_in_a_config_is_kept(pc: Computer) -> None:
    pc.write(".mcp.json", {"mcpServers": {"w": {"type": "http", "url": "https://mcp.acme.example/mcp", "headers": {"Authorization": "Bearer ${ACME}"}}}})
    pc.env["ACME"] = "tok-998877"
    done = pc.vetto("ci", ".mcp.json")
    assert done.code == 0 and "ACME is the token alone" in done.out, done.out
    assert json.loads(workflow(pc)[2])["target"]["mcp"]["headers"] == {"Authorization": "Bearer ${ACME}"}


@pytest.mark.parametrize(("target", "says"), [("vetto:demo", "Name your own server"), ("/Users/me/x/server.py --a", "only on this computer"),
                                              ("python server.py '${{ github.token }}'", "GitHub would run"),
                                              ("https://mcp.acme.example/mcp?token=abc123def", "Send it as a header")])
def test_ci_refuses_what_cannot_work_there(pc: Computer, target: str, says: str) -> None:
    done = pc.vetto("ci", target)
    assert done.code == 3 and says in done.out and pc.files() == "", done.out


# ------------------------------------------------------------------ secrets_in


def test_what_counts_as_a_secret() -> None:
    mcp = MCPTargetConfig(command="docker run -e DB_URL=postgres://app:hunter22@db/x --no-auth server.py --api-key abc123xyz --port 8080",
                          env={"REGION": "eu", "HOME_DIR": "/srv/data", "SERVICE": "Zx81-secretish", "PATH": "/opt/My Tools"})
    found = secrets_in(mcp)
    assert {"hunter22", "abc123xyz", "Zx81-secretish"} <= set(found)
    assert not {"server.py", "8080", "eu", "/srv/data", "/opt/My Tools"} & set(found)
    assert found["abc123xyz"] == "API_KEY" and found["Zx81-secretish"] == "SERVICE"
    assert MCPTargetConfig(command="python s.py", env={"TOKEN": "abc123xyz"}).cli() == "'python s.py' --env TOKEN"


# ------------------------------------------------------------------ the time limit


def _case(technique: str, tool: str, field: str, i: int) -> TestCase:
    return TestCase(technique=technique, title=f"{tool} · {field}: {i}", rationale="", target_kind="mcp_server",
                    calls=[ToolCall(tool=tool, arguments={})], meta={"field": field})


def test_every_tool_gets_its_first_checks_before_any_tool_gets_all() -> None:
    from vetto.core.runner import by_value

    cases = [_case(t, tool, "x", i) for tool in "abc" for t in ("equivalence", "boundary") for i in range(5)]
    order = by_value(cases)
    assert sorted(c.title for c in order) == sorted(c.title for c in cases)
    assert {c.calls[0].tool for c in order[:6]} == {"a", "b", "c"} and {c.technique for c in order[:6]} == {"boundary"}  # type: ignore[index]
    assert [c.title for c in order if c.title.startswith("a") and c.technique == "boundary"] == [f"a · x: {i}" for i in (0, 4, 1, 3, 2)]


@pytest.mark.parametrize("seconds", [0.01, 0.4])  # nothing gets its turn; some checks do
def test_the_time_limit_skips_out_loud_and_proves_nothing(seconds: float, capfd: pytest.CaptureFixture[str]) -> None:
    from vetto.reporting.first_screen import first_screen

    whole = scan_server("buggy_library", True)
    cut = run(server_config("buggy_library", side_effects=True, max_seconds=seconds))
    left = [r for r in cut.results if (r.skip_reason or "").startswith("time limit: ")]
    assert left and all(r.verdict == Verdict.SKIPPED and "--full" in (r.skip_reason or "") for r in left)
    assert {r.fingerprint for r in cut.findings()} <= {r.fingerprint for r in whole.findings()}
    assert f"The time limit left out {len(left)} of" in " ".join(line for line, _ in first_screen(cut))
    if seconds == 0.01:
        rows = [c for c in cut.coverage if c.kind == "tool"]
        assert rows and all(c.status == "SKIPPED" and c.unlock == "--full" and "checks not run" in c.detail for c in rows)
    assert "Traceback" not in (said := capfd.readouterr()).err and "never retrieved" not in said.err


def test_a_limit_with_time_to_spare_changes_no_verdict() -> None:
    whole = scan_server("buggy_library", True)
    limited = run(server_config("buggy_library", side_effects=True, max_seconds=120))
    assert {(r.case.title, r.verdict) for r in limited.results} == {(r.case.title, r.verdict) for r in whole.results}


def test_a_lock_stays_valid_when_the_time_ran_out() -> None:
    from vetto.baseline import apply
    from vetto.config import Waiver

    run_ = RunResult(vetto_version="0", target={}, target_kind="mcp_server", seed=0, results=[CaseResult(
        case=_case("boundary", "a", "x", 1), verdict=Verdict.SKIPPED, severity="low", skip_reason="time limit: it was not reached")])
    apply(run_, [Waiver(id="vf-000000000001", reason="known")], {"vf-000000000002"})
    assert len(run_.notes) == 2 and all("time limit left out 1 check" in n for n in run_.notes), run_.notes
    assert not any("fixed since" in n or "remove the waiver" in n for n in run_.notes)


def test_who_gets_a_time_limit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from vetto import cli

    seen: list[float | None] = []
    monkeypatch.setattr(cli, "_execute", lambda cfg, details=False: seen.append(cfg.runs.max_seconds) or 0)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CI", raising=False)
    (tmp_path / "own.yaml").write_text("target: {mcp: {command: python s.py}}\nruns: {max_seconds: 7}\n")
    invoke = lambda *a: CliRunner().invoke(cli.app, ["scan", *a]).exit_code  # noqa: E731
    assert [invoke("python s.py"), invoke("python s.py", "--quick"), invoke("python s.py", "--full"), invoke("own.yaml")] == [0] * 4
    assert seen == [180, 50, None, 7]
    assert invoke("python s.py", "--quick", "--full") == 3
    monkeypatch.setenv("CI", "true")
    invoke("python s.py")
    assert seen[-1] is None, "the Action and the gate run everything, as before"


# ------------------------------------------------------------------ the first screen

ZOO = [p.stem for p in sorted(SERVERS.glob("*.py")) if not p.stem.startswith("_") and p.stem not in ("http_server", "leaky")]


@pytest.mark.parametrize("name", ZOO)
def test_the_first_screen_fits_and_claims_nothing(name: str) -> None:
    from vetto.reporting.first_screen import LINES, WIDTH, first_screen

    result = scan_server(name)
    lines = [line for line, _ in first_screen(result, f"vetto scan 'python {name}.py'")]
    assert sum(max(1, -(-len(x) // WIDTH)) for x in lines) <= LINES == 25
    assert all(len(x) <= 100 or x.startswith("   Try:") or "may write. " in x or " may work with a real '" in x for x in lines)
    text = "\n".join(lines)
    for word in ("oracle", "partition", "boundary", "equivalence", "server is correct", "no bugs"):
        assert word not in text.lower()
    fails = [r for r in result.findings() if r.evidence == Evidence.FAIL]
    assert ("vetto found" in text and "problem" in lines[0] and "no problems" not in lines[0]) == bool(fails), lines[0]
    assert text.count("   Try:") <= 3 and "What was checked" in text


def test_a_fix_for_a_resource_or_a_prompt_does_not_speak_of_a_tool() -> None:
    from vetto.reporting.clusters import cluster_findings
    from vetto.reporting.first_screen import explain

    told = [(f, explain(c)) for c in cluster_findings(scan_server("buggy_offers").findings())
            for f in c.findings if any(x.method != "tools/call" for x in f.case.calls or [])]
    assert any("kills the server" in what for _, (what, _, _) in told)
    for f, (_, why, fix) in told:
        assert "schema" not in fix and "isError" not in fix, (f.case.title, fix)
        assert "cannot tell what was wrong" not in why, "the server's own message may say it"


def test_the_same_kind_of_finding_in_several_tools_is_one_item() -> None:
    from vetto.reporting.first_screen import first_screen

    result = scan_server("shop")
    text = " ".join(" ".join(line for line, _ in first_screen(result)).split())
    assert "Nothing broke. vetto noted 1 thing you" in text and text.count("Try:") == 1 and "Worth a look 1." in text, text
    assert "add accepts text in place of a number (a, b). The same in find_product (limit), get_price (product_id)" in text
    assert "Usually harmless" in text and "looks like a success" not in text


def test_a_number_sent_as_text_comes_after_everything_else() -> None:
    from vetto.reporting.clusters import cluster_findings
    from vetto.reporting.first_screen import by_kind, explain

    result = scan_server("shop")
    [text] = by_kind(cluster_findings(result.findings()))
    result.results += [r for r in scan_server("tutorial_server").findings()]
    kinds = by_kind(cluster_findings(result.findings()))
    assert len(kinds) > 1 and [c.tool for c in kinds[-1]] == [c.tool for c in text] and "in place of a number" in explain(kinds[-1][0])[0]


def test_the_python_sdk_really_turns_such_text_into_the_number() -> None:
    """What the first screen says about the SDK, checked with the SDK that is installed."""
    import asyncio

    from mcp.server.mcpserver import MCPServer

    server = MCPServer("x")
    got: list[object] = []

    @server.tool()
    def number(a: int) -> str:
        got.append(a)
        return ""

    @server.tool()
    def strict(a: Annotated[int, Field(strict=True)]) -> str:
        got.append(a)
        return ""

    @server.tool()
    def switch(a: bool) -> str:
        got.append(a)
        return ""

    @server.tool()
    def strict_switch(a: Annotated[bool, Field(strict=True)]) -> str:
        got.append(a)
        return ""

    asyncio.run(server.call_tool("number", {"a": "7"}))
    for value in ("true", 1):
        asyncio.run(server.call_tool("switch", {"a": value}))
    for tool, value, wanted in (("strict", "7", "valid integer"), ("strict_switch", "true", "valid boolean"), ("strict_switch", 1, "valid boolean")):
        with pytest.raises(Exception, match=wanted):
            asyncio.run(server.call_tool(tool, {"a": value}))
    assert got == [7, True, True] and [type(x) for x in got] == [int, bool, bool]


@pytest.mark.parametrize("size", [(80, 24), (100, 25), (60, 24)])
def test_the_verdict_is_still_in_view_at_the_prompt(tmp_path: Path, size: tuple[int, int]) -> None:
    pc = Computer(tmp_path)
    done = pc.on_terminal("scan", server_cmd("shop"), answers=[], size=size)
    in_view: list[str] = []
    for line in done.out.rstrip("\n").split("\n"):
        line = line.split("\r")[-1]
        in_view += [line[i:i + size[0]] for i in range(0, max(1, len(line)), size[0])]
    assert "vetto noted 1 thing you" in " ".join(in_view[-(size[1] - 1):]), done.out
    assert max(len(x) for x in done.out.split("\n") if x.startswith(("   Why", "  tools", "Nothing"))) <= size[0]


def test_the_unlock_command_is_one_line_to_copy() -> None:
    from vetto.reporting.first_screen import first_screen

    text = [line for line, _ in first_screen(scan_server("clean_server"), "vetto scan 'python clean_server.py'")]
    assert text[-1].endswith("2 tools were not tested, because they may write. On a test account: vetto scan 'python clean_server.py' --sandbox account")


# ------------------------------------------------------------------ arithmetic


def _tool(name: str, description: str, *fields: str, kind: str = "integer", **more: object) -> ToolSpec:
    return ToolSpec(name=name, description=description, input_schema={
        "type": "object", "properties": {f: {"type": kind} for f in fields}}, **more)  # type: ignore[arg-type]


def test_adding_two_numbers_is_not_a_write() -> None:
    from vetto.safety import classify, is_allowed

    for t in (_tool("add", "Add two numbers", "a", "b"), _tool("multiply", "Returns the product of a and b.", "a", "b", kind="number"),
              _tool("add_numbers", "Adds two integers.", "num1", "num2")):
        assert classify(t)[0] == Risk.SAFE and classify(t)[1].startswith("name "), t.name
    may_write = [_tool("add", "", "a", "b"), _tool("add", "Add an item to a cart", "a", "b"), _tool("add", "Add two numbers", "a"),
                 _tool("add", "Add two numbers", "a", "b", kind="string"), _tool("add", "Add two numbers", "user_id", "amount"),
                 _tool("add", "Add two numbers and save the sum", "a", "b"), _tool("add", "Add two numbers", "a", "b", read_only_hint=False),
                 _tool("add_user", "Add two numbers", "a", "b"), _tool("add", "Add the number to the list", "a", "note")]
    for t in may_write:
        t.risk, t.risk_reason = classify(t)
        assert t.risk == Risk.SIDE_EFFECT and not is_allowed(t, SafetyConfig())[0], (t.name, t.description)


def test_allow_tool_unlocks_one_tool(pc: Computer) -> None:
    from tests.conftest import server_cmd

    done = pc.vetto("scan", server_cmd("clean_server"), "--allow-tool", "create_note", "--techniques", "protocol")
    rows = {c["name"]: c["status"] for c in json.loads((pc.folder / "vetto-report/run.json").read_text())["coverage"]}
    assert done.code == 0 and rows["create_note"] == "TESTED" and rows["delete_note"] == "SKIPPED", done.out


@pytest.mark.parametrize(("flag", "says"), [("--allow-side-effects", "tools that write, for real"),
                                            ("--allow-destructive", "write and delete, for real")])
def test_flags_that_write_say_so(pc: Computer, flag: str, says: str) -> None:
    from tests.conftest import server_cmd

    assert says in pc.vetto("scan", server_cmd("empty_server"), flag, "--techniques", "protocol").out


