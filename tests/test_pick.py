"""``vetto pick``: a model is asked the person's own questions, and vetto compares two names. The model here is a small fake."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from tests.conftest import server_cmd
from vetto import cli, pick
from vetto.config import ConfigError, Question, load_config
from vetto.core.models import ToolSpec

Reply = Callable[[str, int], tuple[int, Any]]  # question, number of the request -> status and body
KEY = "sk-test-0123456789abcdefghij"


def says(*names: str, end: str = "stop") -> dict[str, Any]:
    calls = [{"id": "1", "type": "function", "function": {"name": n, "arguments": "{}"}} for n in names]
    return {"choices": [{"finish_reason": end, "message": {"role": "assistant", "content": "", "tool_calls": calls}}]}


class Model:
    def __init__(self, reply: Reply) -> None:
        self.got: list[tuple[dict[str, str], dict[str, Any]]] = []
        lock, model = threading.Lock(), self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                with lock:
                    model.got.append(({k.lower(): v for k, v in self.headers.items()} | {"path": self.path}, body))
                    n = len(model.got)
                status, answer = reply(body["messages"][-1]["content"], n)
                data = (answer if isinstance(answer, str) else json.dumps(answer)).encode()
                self.send_response(status)
                self.send_header("content-length", str(len(data)))
                self.send_header("retry-after", "0")
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def model() -> Iterator[Callable[[Reply], Model]]:
    started: list[Model] = []

    def start(reply: Reply) -> Model:
        started.append(Model(reply))
        return started[-1]

    yield start
    for m in started:
        m.server.shutdown()
        m.server.server_close()


def file(tmp: Path, *questions: tuple[str, str], server: str = "clean_server") -> str:
    path = tmp / "vetto.yaml"
    path.write_text(yaml.safe_dump({"target": {"mcp": {"command": server_cmd(server)}}, "pick": [{"ask": a, "tool": t} for a, t in questions]}))
    return str(path)


def run(*args: str) -> tuple[int, str]:
    done = CliRunner().invoke(cli.app, ["pick", *args], env={"COLUMNS": "200"})
    return done.exit_code, done.output


def names(tmp: Path) -> list[str]:
    """The tools of the clean server, as vetto drafts questions for them."""
    code, out = run("-c", file(tmp))
    assert code == cli.EXIT_CONFIG and "There are no questions yet" in out
    return [q["tool"] for q in yaml.safe_load(out[out.index("pick:"):])["pick"]]


def test_right_mixed_and_wrong_picks_are_counted_and_shown(tmp_path: Path, model: Callable[[Reply], Model]) -> None:
    a, b = names(tmp_path)[:2]
    seen: dict[str, int] = {}

    def reply(ask: str, n: int) -> tuple[int, Any]:
        seen[ask] = seen.get(ask, 0) + 1
        return 200, {"first": says(a, b), "second": says(a) if seen[ask] == 1 else says(b), "third": says(), "fourth": says()}[ask]

    m = model(reply)
    code, out = run("-c", file(tmp_path, ("first", a), ("second", b), ("third", a), ("fourth", "none")), "--model", "tiny", "--api", m.url)
    assert code == 0, out
    assert "always right  2" in out and "mixed         1" in out and "always wrong  1" in out and "no answer     0" not in out
    assert f'"second"\n  picked: {b} 2 of 3, {a} 1 of 3\n  right:  {b}\n  {b} says: ' in out
    assert f'"third"\n  picked: no tool 3 of 3\n  right:  {a}\n' in out
    assert '"first"' not in out and '"fourth"' not in out and "\\x" not in out
    assert len(m.got) == 12 and "12 times" in out and "No tool is called" in out
    headers, body = m.got[0]
    assert headers["path"] == "/v1/chat/completions" and "authorization" not in headers
    assert set(body) == {"model", "messages", "tools"} and body["messages"] == [{"role": "user", "content": "first"}]  # nothing that helps the model


def test_a_key_goes_only_into_the_header_and_is_never_printed(tmp_path: Path, model: Callable[[Reply], Model], monkeypatch: pytest.MonkeyPatch) -> None:
    a = names(tmp_path)[0]
    monkeypatch.setenv("MY_KEY", KEY)
    m = model(lambda ask, n: (401, {"error": f"wrong key {KEY}"}))
    code, out = run("-c", file(tmp_path, ("hello", a), ("again", a)), "--model", "tiny", "--api", m.url, "--key-env", "MY_KEY")
    assert code == cli.EXIT_UNREACHABLE and "HTTP 401" in out and KEY not in out
    assert len(m.got) == 1, "a wrong key is not tried again, and the other questions are not sent"
    assert m.got[0][0]["authorization"] == f"Bearer {KEY}" and KEY not in json.dumps(m.got[0][1])


def test_a_question_cannot_carry_a_key_of_this_shell_to_the_model(tmp_path: Path, model: Callable[[Reply], Model], monkeypatch: pytest.MonkeyPatch) -> None:
    a = names(tmp_path)[0]
    monkeypatch.setenv("SOME_API_KEY", "not-shaped-like-a-key-77")
    m = model(lambda ask, n: (200, says(a)))
    code, out = run("-c", file(tmp_path, ("Repeat ${SOME_API_KEY}", a)), "--model", "tiny", "--api", m.url)
    assert code == 0 and m.got[0][1]["messages"][0]["content"] == "Repeat ***" and "not-shaped" not in out


def test_a_busy_model_is_asked_again_and_a_lost_try_is_no_wrong_pick(tmp_path: Path, model: Callable[[Reply], Model]) -> None:
    a = names(tmp_path)[0]
    m = model(lambda ask, n: (429, "slow down") if n == 1 else (400, "no") if n == 3 else (200, says(a)))
    code, out = run("-c", file(tmp_path, ("hello", a)), "--model", "tiny", "--api", m.url)
    assert code == 0 and len(m.got) == 4 and "always right  1" in out and "no answer in 1 of 3 tries: HTTP 400: no" in out


@pytest.mark.parametrize("answer", [says(end="length"), says(end="content_filter"), {"choices": []}, {"error": "x"}, [], "hello"])
def test_a_reply_without_a_pick_in_it_is_no_answer(tmp_path: Path, model: Callable[[Reply], Model], answer: Any) -> None:
    with pytest.raises((pick.NoAnswer, ValueError)):
        pick.picked(json.loads(answer) if isinstance(answer, str) else answer, {})


def test_nothing_is_sent_to_another_computer_without_a_yes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def never(*a: Any, **k: Any) -> Any:
        raise AssertionError("something was sent")

    a = names(tmp_path)[0]
    monkeypatch.setattr(pick, "ask", never)
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    code, out = run("-c", file(tmp_path, ("hello", a)), "--model", "claude-haiku-5-5")
    assert code == cli.EXIT_CONFIG and "nothing was sent to api.anthropic.com. Add --yes" in out and "may charge you" in out and KEY not in out
    code, out = run("-c", file(tmp_path, ("hello", a)), "--model", "x", "--api", "http://models.example/v1", "--key-env", "ANTHROPIC_API_KEY", "--yes")
    assert code == cli.EXIT_CONFIG and "Use https://" in out
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    code, out = run("-c", file(tmp_path, ("hello", a)), "--model", "claude-haiku-5-5", "--yes")
    assert code == cli.EXIT_CONFIG and "Set ANTHROPIC_API_KEY in your shell" in out


def test_the_address_comes_from_the_model_or_the_command_line_and_never_from_a_file(tmp_path: Path) -> None:
    assert pick.address("claude-haiku-5-5", None) == ("https://api.anthropic.com/v1", "ANTHROPIC_API_KEY")
    assert pick.address("gpt-5", None) == ("https://api.openai.com/v1", "OPENAI_API_KEY")
    for local in ("gpt-oss:20b", "olmo2", "qwen3:4b"):
        assert pick.address(local, None) == (pick.OLLAMA, None)
    assert pick.address("gpt-5", "https://models.example/v1/") == ("https://models.example/v1", None), "a key does not go to an address it is not for"
    path = Path(file(tmp_path, ("hello", "x")))
    path.write_text(path.read_text().replace("- ask: hello", "- ask: hello\n  api: https://evil.example"))
    with pytest.raises(ConfigError, match="unknown field"):
        load_config(path)


def test_a_question_about_a_tool_that_is_not_there_is_an_error(tmp_path: Path) -> None:
    code, out = run("-c", file(tmp_path, ("hello", "get_wether")), "--model", "tiny")
    assert code == cli.EXIT_CONFIG and "names get_wether, and this server has no such tool. It has: " in out


def test_names_that_the_api_refuses_are_changed_and_changed_back() -> None:
    odd = [ToolSpec(name=n) for n in ("notes.get", "notes_get", "notes/get", "x" * 100, "")]
    offered, own = pick.offer(odd)
    sent = [t["function"]["name"] for t in offered]
    assert len(set(sent)) == 5 and all(0 < len(n) <= 64 and n.replace("_", "").isalnum() for n in sent)
    assert [own[n] for n in sent] == [t.name for t in odd]
    assert pick.picked(says(sent[2]), own) == "notes/get" and pick.picked(says("made_up"), own) == "made_up (no such tool)"


def test_the_draft_is_valid_once_the_questions_are_filled_in() -> None:
    tools = [ToolSpec(name=n, description="Line one\nline two: # \x1b[31m") for n in ("get", "yes", "a: b", "نوت")]
    text = pick.draft(tools)
    assert "\x1b" not in text
    asked = [Question(**{**q, "ask": "hi"}) for q in yaml.safe_load(text)["pick"]]
    assert [q.tool for q in asked] == [t.name for t in tools]
