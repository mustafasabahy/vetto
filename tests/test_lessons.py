"""What other testers find and vetto did not: hidden crashes, output that breaks only a format, `vetto call` as a workbench."""

from __future__ import annotations

import asyncio
import textwrap

import pytest

from tests.conftest import SERVERS, run, server_cmd
from vetto.config import MCPTargetConfig, config_for_command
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
    traced("ValueError: no"), traced("KeyError: 'n9'"), traced("IndexError: no"), traced("FileNotFoundError: no"), traced("RuntimeError"),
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


def test_older_sdks_say_the_reason_themselves() -> None:
    from vetto.core.crashlog import bare
    from vetto.core.models import ToolCallRecord

    def says(text: str) -> bool:
        return bare(ToolCallRecord(tool="get_a", arguments={}, is_error=True, result_text=text))

    assert says("Error executing tool get_a")
    assert not any(map(says, ["Error executing tool get_a: division by zero", "Error executing tool get_a: ", "Error executing tool get_ab", "",
                              "Error executing tool get_a: Error executing tool get_b"]))  # SDK 1.x and 2.0, ToolError(""), a nested tool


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
    assert ("app.py:7" in result.results[0].actual) == (level == Evidence.FAIL)
    assert """get_a '{"n": 9}'""" in result.results[0].reproduce
