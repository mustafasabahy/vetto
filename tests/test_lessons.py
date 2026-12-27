"""What other testers find and vetto did not: hidden crashes, output that breaks only a format, `vetto call` as a workbench."""

from __future__ import annotations

import asyncio
import json
import os
import random
import re
import shlex
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import yaml
from click.testing import Result
from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client
from typer.testing import CliRunner

from tests.conftest import ROOT, SERVERS, run, server_cmd
from vetto.cli import app
from vetto.config import Config, ConfigError, MCPTargetConfig, config_for_command, load_config
from vetto.core import runner
from vetto.core.crashlog import crash
from vetto.core.models import (
    CaseResult,
    Evidence,
    Risk,
    RunResult,
    TargetKind,
    TestCase,
    ToolCall,
    ToolCallRecord,
    ToolSpec,
)
from vetto.core.toolspec import Seen
from vetto.schema.formats import ACCEPTS, CLIENT, output_problem
from vetto.targets.mcp_conn import Answer
from vetto.targets.mcp_server import MCPServerTarget

SOURCE = (SERVERS / "hidden_crash.py").read_text().splitlines()
CRASHES = {  # tool: (type, the line in which it happens)
    "get_share": ("ZeroDivisionError", "total / people"),
    "get_summary": ("TypeError", "json.dumps("),
    "get_title": ("AttributeError", "row.upper()"),
    "get_total": ("UnboundLocalError", "count * price"),
}
ON_PURPOSE = {"get_fruit", "get_page", "get_colour", "get_note", "get_weather", "get_later", "get_turn"}


def scan(server: str) -> RunResult:
    cfg = config_for_command(server_cmd(server))
    cfg.techniques, cfg.runs.timeout_seconds = ["protocol", "boundary"], 5
    return run(cfg)


def hidden(result: RunResult) -> dict[str, CaseResult]:
    found = [r for r in result.findings() if r.case.title.endswith("an error says what was wrong")]
    assert len({r.case.title for r in found}) == len(found), "one finding for each tool"
    return {r.case.title.partition(" · ")[0]: r for r in found}


# ------------------------------------------------------------------------------------------- hidden crash


@pytest.mark.parametrize("form", ["", "plain"])  # the log in the box that rich draws, and without it
def test_a_hidden_crash_is_a_fail_and_a_deliberate_error_is_a_note(form: str) -> None:
    result = scan(f"hidden_crash {form}")
    found = hidden(result)
    assert {t for t, r in found.items() if r.evidence == Evidence.FAIL} == set(CRASHES)
    for tool, (kind, code) in CRASHES.items():
        line = next(i for i, text in enumerate(SOURCE, 1) if code in text)
        assert f"crashes with {kind} at hidden_crash.py:{line}, " in found[tool].actual  # as it stands in the server's own file
    assert {t for t, r in found.items() if r.evidence == Evidence.NOTE} == ON_PURPOSE
    assert all('raise ToolError("the reason")' in found[t].actual for t in ON_PURPOSE)
    named = {t: re.search(r"log shows (\w+) at hidden_crash.py:(\d+) ", found[t].actual) for t in ON_PURPOSE}
    assert {t: m[1] for t, m in named.items() if m} == {"get_note": "KeyError", "get_weather": "AttributeError", "get_turn": "ZeroDivisionError"}, "a crash is named, a raise is not"
    assert "NOTES[f" in SOURCE[int((named["get_note"] or [""] * 3)[2]) - 1]
    assert "has no attribute" not in result.model_dump_json(), "the message of the exception stays in the log"
    assert "Traceback" not in result.model_dump_json()


def test_without_a_log_a_crash_is_a_note() -> None:
    found = hidden(scan("hidden_crash quiet"))
    assert set(found) == set(CRASHES) | ON_PURPOSE
    assert {r.evidence for r in found.values()} == {Evidence.NOTE}


def test_one_constant_turns_the_fail_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "HIDDEN_CRASH_FAILS", False)
    assert {r.evidence for r in hidden(scan("hidden_crash slim plain")).values()} == {Evidence.NOTE}


def test_the_log_of_calls_side_by_side_proves_nothing() -> None:
    async def seen(parallel: bool) -> bool:
        async with MCPServerTarget(MCPTargetConfig(command=server_cmd("hidden_crash slim"))) as target:
            calls = [ToolCall(tool="get_share", arguments={"total": 1, "people": 0})] * 2
            await target.execute(TestCase(technique="t", title="t", rationale="", target_kind=TargetKind.MCP_SERVER, calls=calls, meta={"concurrent": parallel}))
            assert target.answers()["get_share"].silent is not None
            return bool(target.answers()["get_share"].crashes)

    assert asyncio.run(seen(False)) and not asyncio.run(seen(True))


SDK = "/x/lib/python3.12/site-packages/mcp/server/mcpserver"


def traced(kind: str = "TypeError: no", *frames: tuple[str, str], name: str = "get_a", first: str = f"{SDK}/tools/base.py") -> str:
    """The log of one call, as the SDK writes it without rich."""
    def block(rows: list[tuple[str, str]]) -> str:
        return "Traceback (most recent call last):\n" + "".join(f'  File "{f}", line 7, in f\n' + (f"    {c}\n" if c else "") for f, c in rows)

    return (f"Tool '{name}' raised an unexpected exception\n" + block([(first, "result = await fn()"), *(frames or [("/srv/app.py", "len(1)")])]) + kind
            + "\n\nThe above exception was the direct cause of the following exception:\n\n"
            + block([(f"{SDK}/server.py", "return await tool.run()"), (f"{SDK}/tools/base.py", "raise UnexpectedToolError(")])
            + f"mcp.server.mcpserver.exceptions.UnexpectedToolError: Error executing tool {name}\n")


@pytest.mark.parametrize("log", [
    traced(),
    traced("TypeError"),
    traced("TypeError: two\nlines"),
    "INFO something else\n" + traced(),
    traced("TypeError: no", ("/srv/app.py", "json.dumps(x)"), ("/x/lib/python3.12/json/encoder.py", "raise TypeError(f'Object of type')")),
    traced("TypeError: no", ("/srv/app.py", "json.dumps(x)"), (r"C:\Python312\Lib\json\encoder.py", "raise TypeError(f'Object of type')")),
    # a server that is itself an installed package
    traced("TypeError: no", ("/x/lib/python3.12/site-packages/my_server/app.py", "len(1)")),
    traced("TypeError: no", ("/x/lib/python3.12/site-packages/anyio/to_thread.py", "return await f()"), (r"C:\srv\app.py", "len(1)")),
])
def test_a_crash_is_read_from_the_log(log: str) -> None:
    assert crash(log, "get_a") in {("TypeError", "app.py:7")}


@pytest.mark.parametrize("log", [
    "",
    traced("ValueError: no"), traced("FileNotFoundError: no"), traced("RuntimeError"),
    traced("IndexError: no", ("/srv/app.py", 'raise IndexError("no")')),
    traced("my.errors.TypeError: no"),
    traced("TypeError: no", ("/srv/app.py", 'raise TypeError("no")')),
    traced("TypeError: no", ("/srv/app.py", 'if n > 8: raise TypeError("no")')),
    traced("TypeError: no", ("/srv/app.py", "")),
    traced("TypeError: no", ("/srv/lib/tools.py", 'raise TypeError("no")')),  # a folder called lib is not Python's own
    traced("TypeError: no", ("/srv/app.py", "int(x)"), ("/x/lib/python3.12/json/encoder.py", "raise error")),
    traced("TypeError: no", ("/srv/app.py", "get(1)"), ("/x/lib/python3.12/site-packages/httpx/api.py", "len(1)")),
    traced("TypeError: no", ("/srv/app.py", "get(1)"), ("/x/lib/python3.12/site-packages/httpx/api.py", "json.dumps(x)"),
           ("/x/lib/python3.12/json/encoder.py", "raise TypeError(f'Object of type')")),
    traced(name="get_b"),
    traced(first="/srv/child.py"),  # a traceback inside the text of an error
    traced() + "Exception in thread Thread-1:\n",
    traced()[-600:],
    traced()[:-60],
    "the box ╭─ Traceback (most recent call last) ─╮ is cut",
])
def test_every_other_log_proves_nothing(log: str) -> None:
    assert crash(log, "get_a") is None


def boxed(code: str) -> str:
    """The same in the box that rich draws: 80 columns, code that does not fit is cut off."""
    def box(rows: list[str], end: str) -> str:
        cells = [part for row in rows for part in (textwrap.wrap(row, 37, drop_whitespace=False) if not row.startswith("❱") else [row[:37]]) or [""]]
        return "\n".join([" " * 28 + "╭─ Traceback (most recent call last) ─╮", *(" " * 28 + f"│ {c:<37}│" for c in cells), " " * 28 + "╰" + "─" * 38 + "╯",
                          " " * 28 + end])

    return "\n".join([
        "[12/26/26 15:17:31] ERROR   Tool 'get_a' raised an unexpected exception",
        box([f"{SDK}/tools/base.py:176 in run", "", "❱ 176 result = await fn()", "", "/srv/app.py:7 in f", "", "  6 x = 1", f"❱ 7 {code}", "  8 y = 2"],
            "TypeError: no"),
        "", " " * 28 + "The above exception was the direct ", " " * 28 + "cause of the following exception:", "",
        box([f"{SDK}/server.py:442 in call_tool", "", "❱ 442 return await tool.run()"], "UnexpectedToolError: Error executing "),
        " " * 28 + "tool get_a", ""])


def test_the_box_of_rich_is_read_too() -> None:
    assert crash(boxed("return len(1)"), "get_a") == ("TypeError", "app.py:7")
    assert crash(boxed('raise TypeError("no")'), "get_a") is None
    long = 'if position > 9 and position < 99: raise TypeError("no")'
    assert "raise" not in long[:33] and crash(boxed(long), "get_a") is None, "what is cut off may be the raise"
    assert crash(boxed("return a_long_name(and_another, and_one_more)"), "get_a") == ("TypeError", "app.py:7")


@pytest.mark.parametrize(("text", "silent"), [
    ("Error executing tool get_a", True),
    ("Error executing tool get_a: division by zero", False),  # SDK 1.x and 2.0 say the reason themselves
    ("Error executing tool get_a: ", False),  # ToolError("")
    ("Error executing tool get_a: Error executing tool get_b", False),  # a nested tool
    ("Error executing tool get_ab", False), ("", False),
])
def test_only_the_bare_sentence_hides_something(text: str, silent: bool) -> None:
    target = MCPServerTarget(MCPTargetConfig(command="python app.py"))

    async def answer(tool: str, args: dict[str, int], timeout: float | None, method: str) -> tuple[ToolCallRecord, Answer]:
        Path(target.conn.stderr_path).write_text(traced())
        return ToolCallRecord(tool=tool, arguments=args, is_error=True, result_text=text), Answer({"content": [], "isError": True})

    target.conn.call = answer  # type: ignore[assignment, method-assign]
    asyncio.run(target.call("get_a", {"n": 9}))
    seen = target.answers()["get_a"]
    assert (seen.silent, seen.crashes) == (({"n": 9}, {("TypeError", "app.py:7"): {"n": 9}}) if silent else (None, {}))
    asyncio.run(target.conn.dispose())


class Replayed:
    """Stands in for a server: what each call answers after a new start, by its arguments."""

    def __init__(self, base_works: bool = True, again: str | None = "TypeError", starts: bool = True) -> None:
        self.base_works, self.again, self.starts = base_works, again, starts
        self.crashed: tuple[str, str] | None = None
        self.seen = Seen(answers=2, accepted=1, silent={"n": 9}, crashes={("TypeError", "app.py:7"): {"n": 9}})

    def answers(self) -> dict[str, Seen]:
        return {"get_a": self.seen}

    def offer_client(self, on: bool) -> None: ...

    async def fresh(self) -> None:
        if not self.starts:
            raise RuntimeError("it does not start")

    async def call(self, tool: str, args: dict[str, int]) -> tuple[ToolCallRecord, bool]:
        crashes = args == {"n": 9}
        self.crashed = (self.again, "app.py:8") if crashes and self.again else None
        return ToolCallRecord(tool=tool, arguments=args, is_error=crashes or not self.base_works), True


@pytest.mark.parametrize(("worked", "server", "level"), [
    (True, Replayed(), Evidence.FAIL),
    (False, Replayed(), Evidence.NOTE),  # its ordinary input was refused in the scan
    (True, Replayed(base_works=False), Evidence.NOTE),  # or in the new process: a key may be missing
    (True, Replayed(again=None), Evidence.NOTE),
    (True, Replayed(again="AttributeError"), Evidence.NOTE),  # another crash is not the same one
    (True, Replayed(starts=False), Evidence.NOTE),
])
def test_a_hidden_crash_needs_every_proof(worked: bool, server: Replayed, level: Evidence) -> None:
    schema = {"type": "object", "properties": {"n": {"type": "integer", "minimum": 0, "maximum": 5}}, "required": ["n"]}
    r = runner.Runner(config_for_command("python app.py"))
    r.octx.extra["baselines"] = {"get_a": (worked, "")}
    result = RunResult(vetto_version="0", target={}, target_kind=TargetKind.MCP_SERVER, seed=0,
                       tools=[ToolSpec(name="get_a", input_schema=schema, risk=Risk.SAFE)])
    asyncio.run(r._silent(server, result))  # type: ignore[arg-type]
    assert [x.evidence for x in result.results] == [level]
    said = result.results[0].actual
    assert ("crashes with TypeError at app.py:7" if level == Evidence.FAIL else "The server's log shows TypeError at app.py:7 for this input") in said
    assert """get_a '{"n": 9}'""" in result.results[0].reproduce


@pytest.mark.parametrize("kind", ["KeyError", "IndexError"])
def test_a_failed_lookup_is_named_and_never_a_fail(kind: str) -> None:
    """d[name] and rows[n]: often a bug, and as often a server's way to say that there is no such thing."""
    assert crash(traced(f"{kind}: 9", ("/srv/app.py", "rows[n]")), "get_a") == (kind, "app.py:7")
    r, server = runner.Runner(config_for_command("python app.py")), Replayed(again=kind)
    server.answers()["get_a"].crashes = {(kind, "app.py:7"): {"n": 9}}
    r.octx.extra["baselines"] = {"get_a": (True, "")}
    result = RunResult(vetto_version="0", target={}, target_kind=TargetKind.MCP_SERVER, seed=0,
                       tools=[ToolSpec(name="get_a", input_schema={"type": "object"}, risk=Risk.SAFE)])
    asyncio.run(r._silent(server, result))  # type: ignore[arg-type]
    assert [x.evidence for x in result.results] == [Evidence.NOTE] and f"The server's log shows {kind} at app.py:7" in result.results[0].actual


# ------------------------------------------------------------------------------------------- only a format


SDK_FOLDER = Path(os.environ.get("VETTO_TS_SDK", "")) / "node_modules/@modelcontextprotocol/sdk"
with_typescript = pytest.mark.skipif(not (os.environ.get("VETTO_TS_SDK") and SDK_FOLDER.is_dir() and shutil.which("node")),
                                     reason="needs node, and VETTO_TS_SDK: a folder with @modelcontextprotocol/sdk installed")
REFUSED = {  # tool: (where, the text in its answer, what to do)
    "get_start": ("'at'", "2026-12-26T12:30:15", "datetime.now(timezone.utc) instead of datetime.now()"),
    "get_shift": ("'ends'", "17:45:00", "as in 17:45:00Z"),
    "get_links": ("'links[1]'", "/b", "return a valid uri"),
    "get_visit": ("'last'", "2026-12-26T12:30:15", "datetime.now(timezone.utc) instead of datetime.now()"),
}
FORMATS: dict[str, tuple[list[str], list[str]]] = {  # what the client accepts, and what it refuses
    "date-time": (["2026-12-26T15:17:31Z", "2026-12-26 15:17:31+00:00", "2026-12-26T15:17:31.123+0200", "2026-12-26t23:59:60z", "2026-12-26T15:17:31+02"],
                  ["2026-12-26T15:17:31", "2026-12-26", "yesterday", "", "2026-02-30T15:17:31Z", "2026-12-26T24:00:00Z",
                   "2026-12-26T15:17:31+24:00", "2026-12-26T15:17Z", "2026-12-26  15:17:31Z"]),
    "time": (["15:17:31Z", "15:17:31-03:30", "00:59:60+01:00"], ["15:17:31", "15:17", "25:00:00Z", "15:17:31+01:60"]),
    "date": (["2026-12-26", "2024-02-29", "0000-02-29"], ["2026-02-29", "26/12/2026", "2026-1-1", "2026-13-01", "2026-12-26\n"]),
    "email": (["ann@example.com", "a.b+c@x.example"], ["a@b", "a b@c.example", "\u00fc@example.com", "a..b@c.example", ""]),
    "uri": (["https://example.com/a?b=c#d", "urn:x:y", "mailto:a@b.example", "notes://1", "https://example.com/%20"],
            ["/a", "a/b", "example.com", "https://example.com/a b", "https://example.com/\u00e9", "https://example.com/%zz", ""]),
    "uuid": (["123e4567-e89b-12d3-a456-426614174000", "urn:uuid:123e4567-e89b-12d3-a456-426614174000"], ["123", "123e4567e89b12d3a456426614174000"]),
    "ipv4": (["1.2.3.4", "255.255.255.255"], ["1.2.3.256", "1.2.3", "01.2.3.4"]),
    "duration": (["P1D", "PT36H", "P1W", "P1Y2M3DT4H5M6S"], ["P", "PT", "1 day", "PT1.5S", "P1W1D", "P1D\n"]),
    "hostname": (["localhost", "a.example.", "a" * 63], ["a_b", "-a", "a" * 64, ".".join(["a" * 60] * 5), "a b"]),
}


def test_formats_the_typescript_client_refuses() -> None:
    assert set(ACCEPTS) == set(FORMATS)
    for name, (fine, refused) in FORMATS.items():
        assert [v for v in fine if not ACCEPTS[name](v)] == [], name
        assert [v for v in refused if ACCEPTS[name](v)] == [], name


@with_typescript
def test_the_typescript_client_agrees_about_formats() -> None:
    cases = [(name, v) for name, lists in FORMATS.items() for values in lists for v in values]
    alphabets = {"date-time": "0123456789-:TZ+. ", "time": "0123456789:Z+-.", "duration": "PYMDTHSW0123..", "email": "ab.@-+ ", "hostname": "ab-._",
                 "ipv4": "012.5", "uri": "a:/?#%2[]@ \u00e9"}
    chance = random.Random(7)  # noqa: S311
    cases += [(name, "".join(chance.choices(letters, k=chance.randint(1, 14)))) for name, letters in alphabets.items() for _ in range(400)]
    assert json.loads((SDK_FOLDER / "package.json").read_text())["version"] == CLIENT
    out = subprocess.run(["node", ROOT / "tests/data/typescript_client.mjs", SDK_FOLDER, "formats", json.dumps(cases)], capture_output=True, text=True, check=True)
    said = dict(zip(cases, json.loads(out.stdout), strict=True))
    assert [c for c, accepted in said.items() if accepted and not ACCEPTS[c[0]](c[1])] == [], "vetto says refused, and the client accepts it"
    assert [c for c, accepted in said.items() if not accepted and c[0] != "uri" and ACCEPTS[c[0]](c[1])] == []


def test_output_that_breaks_only_a_format() -> None:
    result = scan("odd_formats")
    found = {r.case.title.partition(" · ")[0]: r for r in result.findings()}
    assert {t: r.evidence for t, r in found.items()} == {**dict.fromkeys(REFUSED, Evidence.FAIL), "get_row": Evidence.NOTE}
    for tool, (where, value, fix) in REFUSED.items():
        text, sent = found[tool].actual, found[tool].runs[0].observation.steps[0].record.structured
        assert f"{where} is '{value}'" in text and value in json.dumps(sent), "the value the server sent"
        assert f"TypeScript client (SDK {CLIENT}) refuses the whole answer, and the Python client accepts it" in text and fix in text
        assert "MUST" not in text and found[tool].confirmed
    assert "'at' is '2026-12-26 12:30:15+00:00'" in found["get_row"].actual and "refuses" not in found["get_row"].actual


def test_the_python_client_accepts_what_only_breaks_a_format() -> None:
    async def answers() -> list[bool]:
        params = StdioServerParameters(command=sys.executable, args=[str(SERVERS / "odd_formats.py")])
        async with Client(stdio_client(params)) as client:
            await client.list_tools()  # it checks an answer against the schema it has seen
            return [(await client.call_tool(tool, {})).structured_content is not None for tool in REFUSED]

    assert asyncio.run(answers()) == [True] * len(REFUSED)


@with_typescript
def test_the_typescript_client_refuses_these_answers() -> None:
    tools = [*REFUSED, "get_row", "get_good_start", "get_good_shift", "get_no_visit", "get_shade"]
    out = subprocess.run(["node", ROOT / "tests/data/typescript_client.mjs", SDK_FOLDER, "calls", sys.executable,
                          json.dumps([str(SERVERS / "odd_formats.py")]), json.dumps(tools)], capture_output=True, text=True, check=True)
    said = json.loads(out.stdout)
    assert {t for t, error in said.items() if error} == set(REFUSED)
    assert all("does not match the tool's output schema" in said[t] for t in REFUSED)


DATE = {"type": "string", "format": "date"}


@pytest.mark.parametrize(("data", "field", "level", "says"), [
    ("2026-12-26", DATE, None, None),
    ("26/12", DATE, Evidence.FAIL, "'x' is '26/12'"),
    (5, DATE, None, "5 is not of type 'string'"),  # not only the format: the MUST counts
    ("26/12", {**DATE, "maxLength": 3}, None, "too long"),
    ("26/12", {"anyOf": [DATE, {"type": "null"}]}, Evidence.FAIL, "'x' is '26/12'"),
    ("26/12", {"anyOf": [DATE, {"type": "string", "maxLength": 9}]}, None, None),
    ("2026-12-26", {"oneOf": [DATE, {"type": "string", "format": "date-time"}]}, None, None),  # only one of them, by their formats
    ("soon", {"anyOf": [DATE, {"type": "string", "format": "date-time"}]}, Evidence.FAIL, "'x' is 'soon', which is no valid date"),
    (["26/12"], {"type": "array", "items": DATE}, Evidence.FAIL, "'x[0]' is '26/12'"),
    ("zz::1", {"type": "string", "format": "ipv6"}, Evidence.NOTE, "no valid ipv6"),  # vetto did not port that rule
    ("x", {"not": {"type": "string", "format": "nothing-known"}}, None, "should not be valid"),
    ("x" * 200, DATE, Evidence.FAIL, "'" + "x" * 80 + "'"),
])
def test_what_counts_as_only_a_format(data: object, field: dict[str, object], level: Evidence | None, says: str | None) -> None:
    text, got = output_problem({"x": data}, {"type": "object", "properties": {"x": field}})
    assert got == level and (text is None if says is None else says in str(text)), text


def test_a_broken_answer_counts_before_a_wrong_format() -> None:
    from vetto.core.models import Observation, StepOutcome
    from vetto.core.oracle import OracleContext, get_oracle

    def step(why: str, level: Evidence | None) -> StepOutcome:
        rec = ToolCallRecord(tool="get_a", output_schema_error=why, output_level=level)
        return StepOutcome(call=ToolCall(tool="get_a", arguments={}), record=rec, output_schema_error=why)

    case = TestCase(technique="t", title="t", rationale="", target_kind=TargetKind.MCP_SERVER)
    obs = Observation(steps=[step("a small one", Evidence.NOTE), step("a real one", None)])
    res = asyncio.run(get_oracle("schema_conformance").evaluate(case, obs, {}, OracleContext(config=config_for_command("python app.py"))))
    assert res.level is None and "a real one" in res.reason


@pytest.mark.parametrize(("sent", "fine"), [("15:17:31Z", True), ("15:17:31", False)])
def test_an_expected_schema_knows_time_zones(sent: str, fine: bool) -> None:
    from vetto.core.models import Observation, StepOutcome
    from vetto.core.oracle import OracleContext, get_oracle

    call = StepOutcome(call=ToolCall(tool="get_a", arguments={}), record=ToolCallRecord(tool="get_a", result_text=json.dumps({"at": sent})))
    case = TestCase(technique="t", title="t", rationale="", target_kind=TargetKind.MCP_SERVER)
    schema = {"type": "object", "properties": {"at": {"type": "string", "format": "time"}}}
    res = asyncio.run(get_oracle("expected").evaluate(case, Observation(steps=[call]), {"schema": schema}, OracleContext(config=config_for_command("python app.py"))))
    assert res.passed is fine, res.reason


# ------------------------------------------------------------------------------------------- vetto call


KEY = "zq81-planted-secret-that-is-too-long-for-one-row-of-the-box-7f3a"
DESK = """import json, os, sys
from typing import Annotated
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field
print("starting the desk", file=sys.stderr)
READ = ToolAnnotations(readOnlyHint=True)
app = MCPServer("desk")
n = [0]
def note(name):
    n[0] += 1
    with open(os.environ["DESK_CALLS"], "a") as f:
        f.write(name + "\\n")
@app.tool(annotations=READ)
def get_fixed(city: str) -> str:
    note("get_fixed")
    return "\u0645\u0631\u062d\u0628\u0627 yes: 2026-12-26 # " + city
@app.tool(annotations=READ)
def get_table() -> dict[str, object]:
    note("get_table")
    return {"on": True, "rows": [1, 2.5, None], "hidden\u200bword": "a\\nb"}
@app.tool(annotations=READ)
def get_counter() -> str:
    note("get_counter")
    print("counting", n[0], "with ghp_" + "a1B2" * 9, file=sys.stderr)
    return f"call {n[0]}"
@app.tool(annotations=READ)
def get_variable() -> str:
    note("get_variable")
    return "costs ${HOME}"
@app.tool(annotations=READ)
def get_key() -> str:
    note("get_key")
    return "key " + os.environ["DESK_KEY"]
@app.tool()
def create_item(title: str) -> str:
    note("create_item")
    return "made"
@app.tool()
def fumble(title: str) -> str:
    note("fumble")
    return "done"
@app.tool(annotations=READ)
def get_error() -> str:
    note("get_error")
    raise ValueError("wrong key " + os.environ["DESK_KEY"])
@app.tool(annotations=READ)
def get_noise() -> str:
    note("get_noise")
    print("\\n".join(f"line {i} " + "x" * 400 for i in range(100)), file=sys.stderr)
    return "quiet"
@app.tool(annotations=READ)
def get_lost() -> str:
    note("get_lost")
    print("no way back", file=sys.stderr, flush=True)
    os._exit(3)
@app.tool(annotations=READ)
def get_example(key: Annotated[str, Field(examples=[os.environ["DESK_KEY"]])]) -> str:
    return "ok"
app.run("stdio")
"""


class Desk:
    """A server on the official SDK that writes down each call, and `vetto call` for it."""

    def __init__(self, tmp: Path) -> None:
        self.script, self.calls = tmp / "desk.py", tmp / "calls"
        self.script.write_text(DESK)
        self.command = f"{sys.executable} {self.script}"

    def __call__(self, *args: str) -> Result:
        self.calls.write_text("")
        out = CliRunner().invoke(app, ["call", self.command, *args, "--env", f"DESK_CALLS={self.calls}", "--env", f"DESK_KEY={KEY}"], env={"COLUMNS": "100"})
        assert out.exit_code == 0, out.output
        assert KEY not in "".join(out.output.split()).replace("│", ""), "no secret, not even over two lines"
        return out

    def called(self) -> list[str]:
        return self.calls.read_text().split()


@pytest.fixture
def desk(tmp_path: Path) -> Desk:
    return Desk(tmp_path)


def test_call_without_a_tool_lists_them_with_a_ready_command(desk: Desk) -> None:
    lines = desk().stdout.splitlines()
    assert desk.called() == [], "nothing is called"
    assert [x.split()[:2] for x in lines] == [
        ["read", "get_fixed"], ["read", "get_table"], ["read", "get_counter"], ["read", "get_variable"], ["read", "get_key"],
        ["write", "create_item"], ["write?", "fumble"], ["read", "get_error"], ["read", "get_noise"], ["read", "get_lost"],
        ["read", "get_example"]]
    assert lines[-1].endswith("""'{"key": "***"}'"""), "a secret in the server's own example stays out"
    assert "--env DESK_KEY" in lines[0]
    words = shlex.split(lines[0].partition("vetto call ")[2])
    assert words[0] == desk.command and words[-2] == "get_fixed"
    out = desk("get_fixed", words[-1])  # the line as it stands works
    assert json.loads(out.stdout)["is_error"] is False


def test_call_of_a_server_without_tools() -> None:
    out = CliRunner().invoke(app, ["call", server_cmd("empty_server")])
    assert out.exit_code == 0 and "This server lists no tools." in out.stdout


BROKEN_LIST = """import json, sys
for line in sys.stdin:
    m = json.loads(line)
    def say(**answer):
        print(json.dumps({"jsonrpc": "2.0", "id": m["id"], **answer}), flush=True)
    if m.get("method") == "initialize":
        say(result={"protocolVersion": "2025-11-25", "capabilities": {"tools": {}}, "serverInfo": {"name": "x", "version": "1"}})
    elif m.get("method") == "tools/call":
        say(result={"content": [{"type": "text", "text": "fine"}]})
    elif m.get("method") == "tools/list" and sys.argv[1] == "junk":
        say(result={"tools": "none"})
    elif m.get("method") == "tools/list" and sys.argv[1] == "die":
        sys.exit(3)
    elif m.get("method") == "tools/list" and sys.argv[1] == "half" and "cursor" not in m.get("params", {}):
        say(result={"tools": [{"name": "get_a", "inputSchema": {"type": "object"}}], "nextCursor": "2"})
    elif "id" in m:
        say(error={"code": -32603, "message": "boom"})
"""


@pytest.mark.parametrize(("mode", "says"), [("error", "boom"), ("junk", "tools: Input should be a valid list"), ("die", "Connection closed"), ("half", "boom")])
def test_a_list_that_breaks_is_not_an_empty_list(tmp_path: Path, mode: str, says: str) -> None:
    (tmp_path / "s.py").write_text(BROKEN_LIST)
    command = f"{sys.executable} {tmp_path / 's.py'} {mode}"
    out = CliRunner().invoke(app, ["call", command])
    assert "lists no tools" not in out.stdout and "vetto could not read the whole tool list:" in out.stdout and says in out.stdout
    assert ("read   get_a" in out.stdout) == (mode == "half"), "what it did list is shown"
    called = CliRunner().invoke(app, ["call", command, "get_a"])
    assert called.exit_code == 0 and '"result_text": "fine"' in called.stdout, "a call does not need the list"


def pasted(desk: Desk, out: Result, tmp: Path) -> Config:
    """vetto.yaml with the block that was printed, as a person would paste it."""
    block = out.stderr.partition("add to vetto.yaml:\n")[2]
    assert block.startswith("expect:\n"), out.stderr
    file = tmp / "vetto.yaml"
    server = {"target": {"mcp": {"command": desk.command, "env": {"DESK_CALLS": str(desk.calls), "DESK_KEY": KEY}}}, "techniques": []}
    file.write_text(yaml.safe_dump(server) + block)
    return load_config(file)


@pytest.mark.parametrize(("tool", "args"), [("get_fixed", '{"city": "K\u00f6ln: no"}'), ("get_table", "{}")])
def test_the_printed_block_holds_when_it_is_pasted(desk: Desk, tmp_path: Path, tool: str, args: str) -> None:
    out = desk(tool, args)
    assert desk.called() == [tool, tool], "a tool that only reads is asked twice"
    assert "\u200b" not in out.stderr and ("\\u200b" in out.stderr.lower()) == (tool == "get_table"), "nothing hidden in what a person pastes"
    cfg = pasted(desk, out, tmp_path)
    assert cfg.expect[0].exact is not None and cfg.expect[0].arguments == json.loads(args)
    [res] = [r for r in run(cfg).results if r.case.technique == "expect"]
    assert res.verdict == "pass", res.actual


@pytest.mark.parametrize(("tool", "args", "times"), [
    ("get_counter", "{}", 2),  # another answer each time
    ("get_variable", "{}", 2),  # vetto.yaml would fill in ${HOME}
    ("get_key", "{}", 2),  # a secret has no place in the file
    ("create_item", '{"title": "a"}', 1), ("fumble", '{"title": "a"}', 1),  # what may write is never called twice
])
def test_the_person_fills_in_what_vetto_cannot_know(desk: Desk, tmp_path: Path, tool: str, args: str, times: int) -> None:
    out = desk(tool, args)
    assert desk.called() == [tool] * times
    assert "exact" not in out.stderr and "  contains:  # fill in" in out.stderr
    with pytest.raises(ConfigError, match="say what to expect"):  # an entry that was left open is not taken for a check
        pasted(desk, out, tmp_path)


def test_call_shows_what_the_server_logged_meanwhile(desk: Desk) -> None:
    out = desk("get_counter")
    assert "  counting 1 with ***\n" in out.stderr, "a key that vetto was not given is masked too"
    assert "counting 2" not in out.stderr and "starting" not in out.stderr, "only the call that is shown"
    assert "logged" not in out.stdout and json.loads(out.stdout)["result_text"] == "call 1", "stdout stays the answer alone"
    out = desk("get_error")
    assert "ValueError: wrong key" in out.stderr and "***" in out.stderr and "UnexpectedToolError" not in out.stderr
    assert "expect:" not in out.stderr, "an error is no answer to expect"
    lines = desk("get_noise").stderr.splitlines()
    assert "  (60 lines before these)" in lines and f"  line 99 {'x' * 292}" in lines and max(map(len, lines)) == 302
    assert "logged" not in desk("get_table").stderr


def test_call_of_a_tool_that_ends_the_server_still_prints_only_json_on_stdout(desk: Desk) -> None:
    out = desk("get_lost")
    assert json.loads(out.stdout)["server_alive_after"] is False
    assert "server died" in out.stderr and "no way back" in out.stderr and "expect:" not in out.stderr


@pytest.mark.parametrize("typed", ["{title: x}", "", "[1]", "null", '"x"', "{'a': 1}"])
def test_arguments_that_are_no_json_object_get_one_sentence_and_start_nothing(typed: str) -> None:
    out = CliRunner().invoke(app, ["call", "no-such-program-here", "get_price", typed])
    assert out.exit_code == 3 and out.stdout == "" and isinstance(out.exception, SystemExit)
    assert out.stderr.startswith("Config error: the arguments have to be a JSON object in single quotes") and typed in out.stderr


# ----------------------------------------------------------------------------------- what is from other projects


def test_the_page_about_third_party_work_names_what_is_there() -> None:
    root = Path(__file__).parents[1]
    page = (root / "THIRD_PARTY.md").read_text()
    texts = re.findall(r"`(licenses/[\w.-]+)`", page)
    assert sorted(texts) == sorted(f"licenses/{p.name}" for p in (root / "licenses").iterdir()) and len(texts) == 4
    pieces = re.findall(r"\| ([^|]+?) in `(src/[\w/]+\.py)` \|", page)
    assert len(pieces) == 5
    for names, file in pieces:
        code = (root / file).read_text()
        assert "THIRD_PARTY.md" in code, f"{file} says where it is from"
        assert all(name in code for name in re.findall(r"`([\w-]+)`", names)), names
