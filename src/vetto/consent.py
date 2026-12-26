"""What vetto shows before it runs something the user did not type.

A config can come from anyone, so nothing in it may hide what will run. A word that may decide that is always shown, also
when it looks like a secret. Every other secret becomes ***, only in the place where it stands, and is counted. A value
that comes from the user's shell is shown by its name.
"""

from __future__ import annotations

import os
import re
import shlex

from vetto.config import _RUNS_CODE, MCPTargetConfig, secrets_in

# Programs that start other code, with their flags that take no value (or, like python -m, the code itself). After any
# other flag the next word may be its value or already the code, so vetto shows it and looks further.
_NODE = r"--enable-source-maps|--inspect(-brk)?|--experimental-[\w-]+"
_BARE = {**dict.fromkeys(("npx", "bunx", "npm", "pnpm", "yarn", "bun"), "-y|--yes|-q|--quiet|--silent"),
         **dict.fromkeys(("uvx", "uv", "pipx"), "-q|--quiet|-v|--verbose|-n|-s|--script|-m|--offline|--isolated|--frozen|--locked"),
         **dict.fromkeys(("docker", "podman"), "-d|-i|-t|-it|-ti|--rm|--init|--interactive|--tty|--privileged|--read-only"),
         **dict.fromkeys(("node", "tsx", "ts-node"), _NODE), "deno": r"-A|--allow-[\w-]+", "python": "-[uBEIsSObqvPidxmc]+"}
_STEPS = {"run", "exec", "tool", "x", "dlx"}  # uv run, npm exec, docker run: the code comes after it
_SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish", "pwsh", "powershell"}
_PASS_ON = {"env", "sudo", "cmd", "nohup", "time", "cross-env"}  # they only start the command behind them
_ASSIGNS = re.compile(r"(?:--env=)?([A-Za-z_]\w*)=(.*)", re.S)
_CREDENTIAL = re.compile(r"(?i)(password|token|secret|auth)$")
_FROM_SHELL = re.compile(r"\$\{([\w.-]+)\}")


def _program(word: str) -> str:
    return re.sub(r"\.(exe|cmd|bat)$|[\d.]+$", "", re.split(r"[/\\]", word)[-1].lower())


def code_words(argv: list[str], nested: bool = False) -> int:
    """How many of the first words may decide which code runs. In doubt a word counts."""
    program, at = _program(argv[0]), 1
    if program in _SHELLS or any(a.startswith("--entrypoint") for a in argv) or (program in _PASS_ON and argv[1:2] and argv[1][0:1] == "-"):
        return len(argv)
    if program in _PASS_ON:
        while at < len(argv) and (re.fullmatch(r"/\w", argv[at]) or _ASSIGNS.fullmatch(argv[at])):
            at += 1
        return at + code_words(argv[at:]) if at < len(argv) else at
    if program not in _BARE:
        known = {*_BARE, *_SHELLS, *_PASS_ON}
        if inner := next((i for i, a in enumerate(argv) if i and _program(a) in known), 0):
            return inner + code_words(argv[inner:])
        return 1 + (not nested and len(argv) > 1 and not argv[1].startswith("-"))
    bare = re.compile(rf"{_BARE[program]}|--|--no-[\w-]+|--[\w-]+=.*", re.S)
    while at < len(argv) and (argv[at].startswith("-") or argv[at] in _STEPS or (
            at > 1 and argv[at - 1].startswith("-") and not bare.fullmatch(argv[at - 1]))):
        at += 1
    if program in ("docker", "podman"):  # behind the image there may be a command of its own
        at += 1
        return min(at, len(argv)) if at >= len(argv) or argv[at].startswith("-") else at + code_words(argv[at:])
    return at + code_words(argv[at:], nested=True) if at < len(argv) else at


def _hide(text: str, setting: MCPTargetConfig) -> str:
    """The text without the secrets of this one setting. A ${NAME} in it stays."""
    for secret in sorted(secrets_in(setting), key=len, reverse=True):
        parts = re.split(r"(\$\{[^}]*\})", secret)
        text = text.replace(secret, "".join(
            x if i % 2 or (len(parts) > 1 and re.fullmatch(r"\s*[A-Za-z]{0,10}\s*", x)) else "***" for i, x in enumerate(parts)))
    return text


def _value(name: str, value: str) -> str:
    if _RUNS_CODE.match(name) and not _CREDENTIAL.search(name):
        return value
    return _hide(value, MCPTargetConfig(command="x", env={name: value}))


def _command(argv: list[str]) -> str:
    code, out, program = code_words(argv), [], _program(argv[0])
    for i, word in enumerate(argv):
        before = argv[i - 1] if i else ""
        sets = before in ("-e", "--env") or word.startswith("--env=") if program in ("docker", "podman") else (
            program in _PASS_ON and i < code)
        if sets and (m := _ASSIGNS.fullmatch(word)):
            word = word[:m.start(2)] + _value(m.group(1), m.group(2))
        elif i < code:  # in an address only the password, the host and the path stay
            word = re.sub(r"(://[^/\s:@]*:)[\w.~%+=!*-]+@", r"\1***@", word)
        elif not re.search(r"[\s;|&$`<>()]", re.sub(r"\$\{[^}]*\}", "", word)):  # what may be shell code is shown
            word = _hide(word, MCPTargetConfig(command=shlex.join(["x", before, word])))
        out.append(shlex.quote(word))
    return " ".join(out)


def shown(mcp: MCPTargetConfig, source: str = "") -> list[str]:
    """The lines to show: what would run, how much of it is hidden, and what comes from the user's shell."""
    if mcp.url:
        what = _hide(mcp.url, MCPTargetConfig(transport="http", url=mcp.url))
    else:
        try:
            what = _command(mcp.argv())
        except ValueError:  # unbalanced quotes: it cannot run, and vetto cannot tell its words apart
            what = mcp.label()
    what += "".join(f" {k}={shlex.quote(_value(k, v))}" for k, v in mcp.env.items()).join(("   (with", ")") if mcp.env else ("", ""))
    what += f"   (in {mcp.cwd})" if mcp.cwd else ""
    what += f"   (sends {', '.join(f'{k}: {_value(k, v)}' for k, v in mcp.headers.items())})" if mcp.headers else ""
    lines = [what := what.replace("'***'", "***")]
    if hidden := what.count("***"):
        lines.append(f"{hidden} value{'s are' if hidden > 1 else ' is'} hidden here as ***. Look in {source or 'what you typed'} to see "
                     + ("them." if hidden > 1 else "it."))
    if names := [n for n in dict.fromkeys(_FROM_SHELL.findall(what)) if os.environ.get(n)]:
        lines.append(f"From your shell: {', '.join(f'${{{n}}}' for n in names)}. vetto passes the value on, and does not show it.")
    return lines
