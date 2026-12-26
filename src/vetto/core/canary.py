"""A random value in the server's environment, to see whether it ever comes back.

A server keeps its keys in environment variables. vetto adds two of its own for one scan, one of them named like a secret,
and the Watch of vetto.core.frames looks for their values in every line the server sends. Only a value that came back is
proof, so nothing here guesses from the way a tool is written.
"""

from __future__ import annotations

import base64
import re
import secrets
from dataclasses import dataclass
from pathlib import PurePath
from typing import Any

from vetto.config import Config, MCPTargetConfig

PLAIN, SECRET = "VETTO_CANARY", "VETTO_CANARY_SECRET"
FEATURE = "secrets in the environment"  # the row of the coverage table
_START = 21  # characters of a value that are enough to know it: a server may cut its answer short
# other names from the environment, or the name of the secret without its value: this is a list of variables
_LIST = re.compile(rb"\b(PATH|HOME|USER|LOGNAME|USERPROFILE|VETTO_CANARY_SECRET)\b")
# programs that start the server somewhere else, or with an environment of their own
_ELSEWHERE = re.compile(r"(?i)(docker|podman|nerdctl|kubectl|ssh|sudo|env|wsl|vagrant|flatpak|firejail|bwrap|nsenter|systemd-run|"
                        r"(ba|da|z|k|fi)?sh|cmd|powershell|pwsh|make|just|.*\.(sh|bash|bat|cmd|ps1))")
_ADDRESS, _PROXY = re.compile(r"(?i)(https?|wss?)://"), re.compile(r"(?i)mcp-(remote|proxy)|supergateway")


@dataclass
class Leak:
    """A message that held one of the values."""

    where: str  # the method of the message, or of the request it answers. "stdout": it was no message
    request: dict[str, Any] | None  # what was asked, to ask it again
    secret: bool  # the value of VETTO_CANARY_SECRET was in it
    listing: bool  # only VETTO_CANARY was in it, among other variables: secrets seem to be left out
    encoded: bool = False
    script: list[Any] | None = None  # everything that was sent, when the raw client sent it
    greet: bool = True


def plant() -> dict[str, str]:
    """The secret first: a server that cuts a list of variables short shows it before the other one."""
    return {name: "vetto" + secrets.token_hex(16) for name in (SECRET, PLAIN)}


def needles(value: str) -> list[bytes]:
    """The value as it is, then as base64 writes it, which depends on what stands before it. JSON and URLs do not change it."""
    start = value[:_START].encode()
    out = [start]
    for before in range(3):
        coded = base64.b64encode(b"\0" * before + start)
        out.append(coded[(0, 2, 3)[before]:(before + len(start)) * 8 // 6])
    return out


def look(line: bytes, canary: dict[str, list[bytes]]) -> tuple[bool, bool, bool] | None:
    """(the secret came back, only a list without it, encoded), or None."""
    texts = [line, line.replace(b"\\n", b"")] if b"\\n" in line else [line]  # base64 is often broken into lines
    seen = {name: at for name, forms in canary.items() if (at := next((i for i, n in enumerate(forms) if any(n in t for t in texts)), None))
            is not None}
    if not seen:
        return None
    return SECRET in seen, SECRET not in seen and bool(_LIST.search(line)), seen.get(SECRET, seen.get(PLAIN, 0)) > 0


def why_not(cfg: Config) -> tuple[str, str]:
    """(why this scan gives the server no such variable, what changes that). Two empty texts: it does."""
    mcp = cfg.target.mcp
    if mcp is None or mcp.transport != "stdio":
        return "vetto did not start this server, so it cannot add a variable to it", ""
    if not cfg.safety.env_canary:
        return "turned off in the config", "safety.env_canary: true in vetto.yaml"
    if mine := [n for n in (SECRET, PLAIN) if n in mcp.env]:
        return f"your own settings use the name {mine[0]}", f"another name for {mine[0]}"
    return "", ""


def lost(mcp: MCPTargetConfig) -> tuple[str, str]:
    """(why the variables may never have reached the server, what changes that). Two empty texts: they did."""
    program, *rest = mcp.argv()
    if SECRET in str(mcp.command):  # docker run -e VETTO_CANARY_SECRET
        return "", ""
    name = PurePath(program.replace("\\", "/")).name.removesuffix(".exe")
    if name == "docker":
        return "docker passes no variable on by itself, so it did not reach the server", f"-e {SECRET} after docker run, in the command"
    if _ELSEWHERE.fullmatch(name) and not name.startswith(("npx", "npm", "pnpm", "yarn", "bunx", "uv")):
        return f"{name} may start the server with another environment, so vetto cannot know that it got the value", \
            "the command that starts the server itself"
    if any(_ADDRESS.match(word) and not before.startswith("-") or _PROXY.search(word) for before, word in zip(mcp.argv(), rest, strict=False)):
        return "the command seems to pass the messages on to a server somewhere else, and vetto cannot know what that one gets", ""
    return "", ""
