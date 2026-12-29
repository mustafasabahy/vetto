"""Why a server did not start: one plain sentence and one thing to do about it.

A server that does not start is never a finding. The cause comes from what was observed: the exit code, the HTTP
status, what the server printed. When that does not say why, neither does vetto.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import sys
from pathlib import Path
from urllib.parse import urlsplit

from vetto.config import MCPTargetConfig


class TargetUnreachable(Exception):
    pass


class StartFailure(TargetUnreachable):
    def __init__(self, cause: str, fix: str, stderr: str = "", *, missing: list[str] | None = None,
                 login: bool = False) -> None:
        super().__init__(f"{cause} Fix: {fix}")
        self.cause, self.fix, self.stderr = cause, fix, shorten(stderr)
        self.missing = missing or []  # variables the server itself says it lacks
        self.login = login  # an http server that answered 401 or 403


class EndsAlone(StartFailure):
    """It answered the first message, and then ended without being asked for anything."""


_INSTALL = {**dict.fromkeys(("npx", "npm", "node"), "install Node.js: https://nodejs.org/"),
            **dict.fromkeys(("uvx", "uv"), "install uv: https://docs.astral.sh/uv/"),
            "docker": "install Docker: https://docs.docker.com/get-docker/"}
_VARIABLE = r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+"
_KEY_ERROR = re.compile(rf"KeyError: ['\"]({_VARIABLE})['\"]")
_UNSET = re.compile(r"(?i)\b(not (been )?(set|found|provided|defined|configured|specified)|required|requires|missing|undefined|"
                    r"must (be|set|provide)|please (set|provide|export|define|specify)|no [\w ]{1,40} (set|provided|given|specified|configured)|"
                    r"unset|is empty)\b")
# a name of one word is a variable only where the text calls it one: "The environment variable SERVER is not set"
_ONE_WORD = re.compile(r"environment variables? ['\"`]?([A-Z][A-Z0-9]{2,})\b(?!_)|(?<![A-Z] )(?<![\w-])['\"`]?([A-Z][A-Z0-9]{2,})['\"`]? environment variable")
_NO_VALUE = re.compile(r"\"path\": \[\s*\"([A-Z][A-Z0-9_]+)\"\s*\],\s*\"message\": \"(?:[^\"]*undefined|Required)\"")  # zod, the checker of many Node.js servers
_OPTIONAL = re.compile(r"(?i)\b(default|optional|falling back|using)\b")
_KEY_WANTED = re.compile(r"(?i)\b(missing|no|requires?( an?)?|provide( an?)?|set( an?)?|need(s|ed)?( an?)?) (valid )?(api[ _-]?key|"
                         r"access token|api[ _-]?token|credentials)\b|\b(api[ _-]?key|access token|api[ _-]?token|credentials)\b"
                         r".{0,30}\b(required|missing|not (set|found|provided|configured))\b")
_LOGIN = re.compile(r"(?i)\b(not (logged|signed) in|(please|must|need to) (log|sign) ?in|log ?in required|not authenticated|"
                    r"authentication required|unauthori[sz]ed|no (valid )?(authori[sz]ation|auth|session|login) token)\b")
_BAD_WORD = re.compile(r"(?im)^[^\w\n]{0,12}(?:[\w.-]{1,60}: )?(?:error: ?)?((?:unknown|unrecogni[sz]ed|unexpected|no such) (?:flag|option|argument|command)s?\b.{0,80})$"
                       r"(?=\s*(?:\Z|(?:usage|options|commands|flags|try|run|see|for|did you)\b))")
_MISFIT = re.compile(r"cannot import name '\w+' from '(\w+)[\w.]*' \([^)\n]*[/\\]site-packages[/\\]")
# mcp 2.x: the decorators of the low-level Server are gone
_OLD_MCP = re.compile(r"'Server' object has no attribute '(?:list|call|get|read|complet|set|subscribe|unsubscribe)\w*'")
_LACKS = re.compile(r"(?i)\bmissing (required )?(argument|option|flag|parameter)s?\b|\bfollowing (required )?arguments (are required|were not provided)\b|"
                    r"(?<![\w-])--?[a-z][\w-]* ((flag|option|argument) )?(is|are) required\b|\brequired (option|argument|flag)s? .{1,80}\bnot (specified|provided|given|set)\b")
_GLIBC = re.compile(r"version [`'\"](GLIBC(?:XX)?_[\d.]+)[`'\"] not found")
_BUILD = re.compile(r"(?i)\bFailed to (?:download and )?build [`'\"]([^`'\"\n]{1,100})[`'\"]")
_OTHER_NAME = re.compile(r"(?i)executable named .{0,80} is not provided by package [`'\"]([^`'\"\n]+)[`'\"].*\n(?:.*available:?.*\n)((?:\s*- .+\n?)+)")
_UNREACHED = re.compile(r"(?i)\bgetaddrinfo \w+(?: (?P<a>[\w.-]+))?|\bECONNREFUSED (?P<b>[\w.:\[\]-]+)|\bcould not resolve host:? (?P<c>[\w.-]+)|"
                        r"\btemporary failure in name resolution|\bname or service not known|\bnodename nor servname|\bnetwork is unreachable|\bconnection refused\b|\bfetch failed\b")
# a server that talks over HTTP and says where: only a line about MCP counts, many servers have a web page of their own as well
_ADDRESS = re.compile(r"(?i)\bhttps?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1?\]):(\d{2,5})(/[\w./-]*)?")
_PORT = re.compile(r"(?i)\b(?:start\w*|listen\w*|running|serving)\b.{0,40}\bport:? (\d{2,5})\b")
_FAILS = re.compile(r"(?i)\b(\w*error|\w*exception|fatal|fail\w*|cannot|can't|could not|unable|not found|no such|missing|require[sd]?|must|invalid|refused|denied)\b")
_WENT_ON = re.compile(r"\b(INFO|DEBUG|TRACE|NOTICE)\b|(?i:\busing (the |a )?default|\bfall(ing|s)? ?back\b)")
_LOGGED = re.compile(r"^(?:\W*\d{4}-\d\d-\d\d|\W*\d\d:\d\d).*?\b(?:ERROR|FATAL|CRITICAL)\b[\]:\s-]*|^\[?(?:ERROR|FATAL|CRITICAL)\]?:?\s+")
_OLD_PACKAGE = re.compile(r"(?m)^npm warn deprecated .*\n?")  # one line for each of them, and none says why a server did not start
_COLOR = re.compile(r"\x1b\[[\d;]*m")
_MODULE = re.compile(r"(?m)(?:^|: )No module named '?([\w.]+)'?")
_NODE_MODULE = re.compile(r"Cannot find (?:module|package) '([^'\n]+)'")
_NO_FILE = re.compile(r"can't open file '([^'\n]+)'")
_NO_PACKAGE = re.compile(r"(?i)\bE404\b|not found in the package registry|no matching version|could not determine executable|"
                         r"executable named .{0,80} is not provided")
_TRACEBACK = re.compile(r"^[ |+]*(?:Exception Group )?Traceback \(most recent call last\):\n((?:[ \t|+].*\n)*)", re.M)


# what may stand below the error that ended a server: the rest of its message, stack frames, advice, a farewell
_BELOW = re.compile(r"(?i)\s|\W+$|at |- |\d+[.)] |[\w ]{3,40}:$|[\w ]{2,30}: https?://\S+$|invalid (configuration|config|options)\W*$|[)}\]]|require stack|node\.js v|npm (error|err!|notice|warn)|\W*(please|see|set|get|visit|for|run|"
                    r"read|export|usage|use|try|add|create|hint|example|install)\b(?!.*\b(error|failed|refused|denied|timed out)\b)|.*\b(exiting|shutting down|stopping|stopped|goodbye)\b")
_NOT_THE_END = re.compile(r"\b(INFO|DEBUG|TRACE|NOTICE|WARN(ING)?)\b|(?i:^\W*(info|debug|trace|notice|warn(ing)?)\b|\"level\": ?\"(info|debug|"
                          r"warn)|fall(ing|s)? ?back|continuing|skipp(ed|ing)|ignor(ed|ing)|disabled)")


def _plain(stderr: str) -> str:
    """The same lines without what a logger puts around them: a line of JSON becomes its level and its message. When the program
    ended itself (SystemExit), the stack trace of that says nothing, and what it wrote before does."""
    out = []
    for line in stderr.splitlines():
        if line.startswith("{") and line.endswith("}"):
            try:
                d = json.loads(line)
            except (ValueError, RecursionError):
                d = {}
            more = d.get("data") if isinstance(d.get("data"), dict) else {}
            thrown = next((x for x in (d.get("err"), d.get("error")) if isinstance(x, dict)), {})
            said = next((x for x in (more.get("message"), d.get("message"), d.get("msg"), d.get("text"), thrown.get("message")) if isinstance(x, str)), "")
            if isinstance(reason := thrown.get("message"), str) and reason not in said:
                said = f"{said}: {reason}"
            level = d.get("level")
            if isinstance(level, int):  # pino: 30 is info, 50 an error
                level = "error" if level >= 50 else "info"
            line = f"{level.upper()} {said.strip()}" if said and isinstance(level, str) else said.strip() or line
        out.append(re.sub(r"^\[(ERROR|WARN(?:ING)?|INFO|DEBUG)[:\]][\w-]*\]? ", r"\1 ", line))
    if re.search(r"^[ |+]*SystemExit\b.*\n?[ |+-]*\Z", "\n".join(out), re.M):
        at = next((i for i, x in enumerate(out) if re.match(r"[ |+]*(Exception Group )?Traceback \(most recent call last\)", x)), 0)
        out = out[:at] or out
    return "\n".join(out)


def last_error(stderr: str) -> str:
    """The message a program ended with, or nothing when its last words report no failure. An error further up may have
    been handled long before the end, so vetto draws no conclusion from it."""
    block: list[str] = []
    lines = [re.sub(r"^[ |+-]*[|+][ |+-]*", "", x).rstrip() for x in stderr.splitlines()]  # without the frame around the errors of a task group
    for i in range(len(lines) - 1, -1, -1):
        line = lines[i]
        # "Not found in these folders:" goes on in the next line, and "The file has to hold:" explains the line above it
        below = _BELOW.match(re.sub(r"^ERROR ", "", line)) or (line.endswith(":") and not _FAILS.search(line)) or (
            i and lines[i - 1].endswith(":") and _FAILS.search(lines[i - 1]) and not _FAILS.search(line))
        if line and not below and _NOT_THE_END.search(line):
            return ""
        block += [line] if line else []
        if line and not below:
            break
    return "\n".join(reversed(block))


def _start(lines: list[str]) -> str:
    """An error with a long explanation below it: its first lines say what is wrong, the last ones do not."""
    at = next((i for i in range(len(lines) - 1, -1, -1) if re.match(r"\s*(ERROR|FATAL|Error|Fatal)\b", lines[i])), None)
    usage = next((i for i, x in enumerate(lines) if re.match(r"(?i)\s*usage:", x)), 0)
    if at is None and usage and len(lines) - usage > 15:  # a wrong command: what is wrong, and then all of the help
        return "\n".join([*[x for x in lines[:usage] if x.strip()][-4:], "…"])
    if at is None or len(lines) - at <= 15 or any(_NOT_THE_END.search(x) for x in lines[at + 1:]):
        return ""
    return "\n".join([*lines[at:at + 14], "…"])


def _named(stderr: str) -> str:
    """For a server whose very last lines are advice or a farewell of its logger: the last line it logged as an error."""
    for line in reversed(stderr.splitlines()[-6:]):
        if re.search(r"\b(ERROR|FATAL|CRITICAL)\b", line):
            return line if not _OPTIONAL.search(line) else ""
        if not re.search(r"\bINFO\b", line):
            return ""
    return ""


def missing_variables(text: str, given: dict[str, str] | None = None) -> list[str]:
    """Environment variables a program says it lacks: only names it wrote itself, next to words that say so."""
    names = _KEY_ERROR.findall(text) + _NO_VALUE.findall(text)
    for line in text.splitlines():
        rest = re.sub(_VARIABLE, "", line)
        if (_UNSET.search(rest) or _KEY_WANTED.search(rest)) and not _OPTIONAL.search(line):
            names += [a or b for a, b in _ONE_WORD.findall(line)]
            names += re.findall(rf"(?<![\w./-]){_VARIABLE}(?![\w/-]|\.\d)", line)  # GLIBC_2.38 is a version
    names = [n for n in names if not (n.endswith("_FILE") and n.removesuffix("_FILE") in names)]  # another way to give the same value
    return [n for n in dict.fromkeys(names) if not (given or {}).get(n) and not n.startswith(("ERR_", "NODE_", "MODULE_"))][:5]


def shorten(stderr: str, limit: int = 15) -> str:
    """The last lines a server printed. A stack trace becomes the place and the error."""
    def place(m: re.Match[str]) -> str:
        # in the frame around the errors of a task group, the errors themselves stand between the lines of the trace
        inside = [x for x in re.findall(r"^[ ]*\| (?=\S)(?!Traceback|File ).*\n", m.group(1), re.M) if "unhandled errors in a TaskGroup" not in x]
        return "".join([*re.findall(r'^.*File ".*", line \d+.*\n', m.group(1), re.M)[-1:], *inside])

    lines = [x[:200] for x in _TRACEBACK.sub(place, stderr + "\n").splitlines()
             if x.strip(" ^~|+-") and not re.match(r"\s+at ", x)]
    return "\n".join(lines[-limit:])


def _quote(said: str) -> str:
    """The line of the last error that says most, without the date and the level of a logger. Not one about something it went on without."""
    lines = [y for x in said.splitlines() if re.search(r"\w", y := _LOGGED.sub("", x.strip()).strip(" …")) and not _WENT_ON.search(x)]
    return next((x for x in lines if _FAILS.search(x)), lines[0] if lines else "")[:200]


def _web_address(text: str) -> str:
    """Where a server says that it takes MCP messages over HTTP, or nothing."""
    for line in text.splitlines():
        if (m := _ADDRESS.search(line)) and (re.match(r"/(mcp|sse)\b", m.group(2) or "") or re.search(r"(?i)\bmcp\b", line[:m.start()])):
            return f"http://localhost:{m.group(1)}{(m.group(2) or '').rstrip('/.') or '/mcp'}"
    m = next((m for x in text.splitlines() if re.search(r"(?i)\bmcp\b", x) and (m := _PORT.search(x))), None)
    return f"http://localhost:{m.group(1)}/mcp" if m else ""


def describe(e: BaseException) -> str:
    if isinstance(e, BaseExceptionGroup):
        return "; ".join(describe(x) for x in e.exceptions)
    msg = str(e) or type(e).__name__
    return msg if type(e).__name__ in msg else f"{type(e).__name__}: {msg}"


def _os_error(e: BaseException) -> OSError | None:
    if isinstance(e, BaseExceptionGroup):
        return next((found for x in e.exceptions if (found := _os_error(x))), None)
    return e if isinstance(e, OSError) and not isinstance(e, TimeoutError) else None


def diagnose(e: BaseException, cfg: MCPTargetConfig, *, stderr: str = "", printed: list[str] | None = None,
             code: int | None = None, refused: str = "", broke: str = "", status: int | None = None, web_page: bool = False,
             moved: str = "", waited: float | None = None) -> StartFailure:
    """refused: the error the server answered with. broke: what is wrong with its answer. waited: how long vetto waited, when it was vetto that gave up."""
    if cfg.transport == "http":
        return _http(e, cfg, status, web_page, moved, waited)
    stderr = _OLD_PACKAGE.sub("", _COLOR.sub("", stderr))
    argv, plain = cfg.argv(), _plain(stderr)
    said = last_error(plain)
    if code and not said:
        said = _named(plain)
    if len(said.splitlines()) > 5 and (start := _start(stderr.splitlines())):
        stderr = start
        said = said if _FAILS.search(_quote(said)) else start
    program = Path(argv[0]).name.removesuffix(".exe").removesuffix(".cmd")
    if gone := _os_error(e):
        if cfg.cwd and not Path(cfg.cwd).is_dir():
            return StartFailure(f"The folder to start it in does not exist: {cfg.cwd}", "correct that path.")
        if isinstance(gone, FileNotFoundError):
            return StartFailure(f"The command '{argv[0]}' was not found on this computer.", _INSTALL.get(
                program, "check the spelling, or give the full path of the program") + ".")
        return StartFailure(f"'{argv[0]}' is not a program this computer can run ({gone.strerror or gone}).",
                            "start it with its interpreter, for example: python server.py, or node server.js.")
    if m := max(_GLIBC.finditer(stderr), key=lambda m: [int(x) for x in re.findall(r"\d+", m.group(1))], default=None):
        return StartFailure(f"The server has a program that was made for a newer Linux than this one: it needs {m.group(1)}.",
                            "run it on a newer system or a newer container image, or ask its author for a build that runs on older ones.", stderr)
    if m := _NO_FILE.search(said):
        return StartFailure(f"Python did not find the file {m.group(1)}.", "check the path of the script.", stderr)
    if program == "uvx" and (failure := _uvx(argv, said, stderr)):
        return failure
    if m := _MODULE.search(said):
        exe = os.path.abspath(shutil.which(argv[0]) or argv[0])
        whose = "vetto's own Python" if exe.startswith(os.path.abspath(sys.prefix) + os.sep) else "the Python that started it"
        return StartFailure(f"The server needs the Python package '{m.group(1)}', and {whose} does not have it.",
                            _right_python(argv, program), stderr)
    if m := _NODE_MODULE.search(said):
        if os.path.isabs(m.group(1)):
            return StartFailure(f"Node.js did not find the file {m.group(1)}.",
                                "check the path. If the server has to be built first, run: npm run build", stderr)
        return StartFailure(f"The server needs the Node.js package '{m.group(1)}', which is not installed.",
                            "run this in the server's folder: npm install", stderr)
    if program == "uvx" and (m := _OTHER_NAME.search(stderr + "\n")):
        there = re.findall(r"- (.+)", m.group(2))
        given = next((a for a in argv[1:] if re.split(r"[@=<>\[]", a)[0] == m.group(1)), m.group(1))
        rest = argv[argv.index(given) + 1:] if given in argv else []
        return StartFailure(f"The package '{m.group(1)}' has no program with that name. It has: {', '.join(there[:5])}.",
                            f"name the program too: {shlex.join(['uvx', '--from', given.replace('@', '==', 1), there[0].strip(), *rest])}", stderr)
    if program in ("npx", "uvx") and _NO_PACKAGE.search(said):
        where = "npm" if program == "npx" else "PyPI"
        return StartFailure(f"{where} has no package that can be run as '{next(a for a in [*argv[1:], '?'] if not a.startswith('-'))}'.",
                            f"check the name on {'https://www.npmjs.com' if program == 'npx' else 'https://pypi.org'}.", stderr)
    if code and (m := _BAD_WORD.search(stderr)):
        return StartFailure(f"The server does not know a part of the command: {m.group(1).strip()}",
                            "correct the command. The same command with --help lists what it takes.", stderr)
    if missing := missing_variables(said, cfg.env):
        return StartFailure(f"The server says that {' and '.join(missing)} {'is' if len(missing) == 1 else 'are'} not set.",
                            "give it a value: " + " ".join(f"--env {n}=<value>" for n in missing), stderr, missing=missing)
    if code and _LACKS.search(said):
        return StartFailure(f"The command lacks something that the server needs: {_quote(said)}",
                            "add it to the command. The same command with --help lists what it takes.", stderr)
    if tried := list(_UNREACHED.finditer(said)):
        what = next((w for m in tried if (w := m["a"] or m["b"] or m["c"])), None)
        return StartFailure(f"The server could not reach {what or 'something it needs'}, and {f'gave no answer within {waited:.0f} s' if waited else 'ended'}.",
                            "check the network, and that what it wants to reach is running. Then run vetto again.", stderr)
    if _KEY_WANTED.search(said):
        return StartFailure("The server says it needs a key or a token, but not which variable holds it.",
                            "look up the variable in the server's README, then add: --env NAME=<value>", stderr)
    if _LOGIN.search(said):
        return StartFailure("The server wants you to log in first.", "log in the way its last lines below say, then run vetto again.",
                            stderr)
    if broke:
        return StartFailure(broke, "correct that answer. No client can go on without it.", stderr)
    if refused:
        return StartFailure(f"It answered the first MCP message with an error: {refused[:200]}",
                            "that text comes from the server, so look for it in the server's code or README.", stderr)
    if waited and (address := _web_address("\n".join([*(printed or []), stderr]))):
        return StartFailure(f"It started a web server for MCP, and gave no answer over stdin and stdout within {waited:.0f} s.",
                            f"start it yourself, and give vetto its address: vetto scan {address}  Or look in its README for the option that makes it use stdio.", stderr)
    if printed:
        end = f"and gave no answer within {waited:.0f} s" if waited else "and ended"
        return StartFailure(f"It printed text where MCP messages belong (stdout), {end}: {printed[0][:120]!r}",
                            "check that this command starts an MCP server. If it does, send that text to stderr.", stderr)
    if waited:
        return StartFailure(f"It started, but did not answer the first MCP message within {waited:.0f} s.",
                            "check that this command starts an MCP server that talks over stdin and stdout.", stderr)
    # SIGTERM and SIGKILL are what vetto itself sends to a server that does not go away, and asyncio says 255 when it missed the code
    how = "It ended" + ("" if code in (None, -15, -9, 255) else f" with exit code {code}")
    if code and (words := _quote(said)):
        return StartFailure(f'{how} before it answered. Its last words: "{words}"',
                            "that text comes from the server. If it names something that is missing (a file, a program, a setting), add that, "
                            "then run vetto again.", stderr)
    return StartFailure(f"{how} before it answered, and vetto cannot tell why.",
                        "read its last lines below." if stderr.strip() else f"run it yourself and look at what it does: {cfg.label()}", stderr)


def _uvx(argv: list[str], said: str, stderr: str) -> StartFailure | None:
    """uvx installs what the package asks for, so another Python is no help: the package asks for too little or for the wrong version."""
    module, misfit = _MODULE.search(said), _MISFIT.search(said)
    top, _, inner = (module.group(1) if module else "").partition(".")
    own = {re.sub(r"[-.]", "_", re.split(r"[@=<>\[]", a)[0]).lower() for a in argv[1:] if not a.startswith("-")}
    if misfit and misfit.group(1).lower() in own:
        return None  # a mistake of its own
    if built := _BUILD.search(stderr):
        return StartFailure(f"uvx could not build '{built.group(1)}', a package that the server needs.",
                            "its last lines below may name what is missing on this computer, such as a compiler or a library.", stderr)
    old = _OLD_MCP.search(said)
    if misfit or old or (inner and top.lower() not in own):
        name = misfit.group(1) if misfit else "mcp" if old else top
        older = f"{name}<2" if name == "mcp" else f"{name}<VERSION"
        return StartFailure(f"This package does not work with the version of '{name}' that uvx installed with it.",
                            f"try an older one: {shlex.join(['uvx', '--with', older, *argv[1:]])}  The author can limit the version in the package.", stderr)
    if module and not inner:
        return StartFailure(f"This package needs the Python package '{top}', and does not bring it along.",
                            f"add the package that has it: uvx --with <package> {shlex.join(argv[1:])}", stderr)
    if module:
        return StartFailure(f"This package is not complete: its own module '{module.group(1)}' is missing.", "try another version, and tell its author.", stderr)
    return None


def _right_python(argv: list[str], program: str) -> str:
    script = next((Path(a) for a in argv[1:] if a.endswith(".py")), None)
    if program == "uv":
        return "add it to the dependencies of the project."
    if script and (own := script.parent / ".venv" / "bin" / "python").exists():
        return f'use the server\'s own Python: "{own} {script}"'
    if script and (script.parent / "pyproject.toml").exists():
        return f'let uv start it in its project: "uv run --directory {script.parent} {script.name}"'
    return 'start it with the Python that has its packages, for example "path/to/server/.venv/bin/python server.py".'


def _http(e: BaseException, cfg: MCPTargetConfig, status: int | None, web_page: bool, moved: str, waited: float | None) -> StartFailure:
    url = urlsplit(cfg.url or "")
    host, said = url.netloc.rpartition("@")[2], describe(e)
    if status in (401, 403):
        return StartFailure(f"The server wants you to log in (HTTP {status}).",
                            'pass your token: --header "Authorization: Bearer <token>"', login=True)
    if status in (404, 405):
        path = "" if url.path.strip("/") else f" Many servers use /mcp: {url.scheme}://{host}/mcp"
        return StartFailure(f"There is no MCP server at this address (HTTP {status}).", f"check the path of the URL.{path}")
    if status == 429:
        return StartFailure("The server gets too many requests just now (HTTP 429).", "wait a minute, then run vetto again.")
    if status in (502, 503, 504):
        return StartFailure(f"A proxy answered, and the server behind it did not (HTTP {status}).",
                            "check that the server is running. One that sleeps when nobody uses it may need a second try.")
    if status and status >= 400:
        return StartFailure(f"The server answered with an error (HTTP {status}).", "look at the server's own log.")
    if status and status >= 300:
        to = urlsplit(moved)
        return StartFailure(f"This address sends vetto on to {f'{to.scheme}://{to.netloc.rpartition("@")[2]}{to.path}' if to.hostname else 'another one'} (HTTP {status}).",
                            "if that is your server, give vetto that address. vetto does not go there by itself, because it would take your token along.")
    if web_page:
        return StartFailure("This address is a web page, not an MCP server.", "use the address of the MCP endpoint.")
    if waited:
        return StartFailure(f"{host} did not answer within {waited:.0f} s.", "check the address, and that the server is running.")
    if re.search(r"(?i)nodename nor servname|name or service not known|getaddrinfo|name resolution|no address associated", said):
        return StartFailure(f"There is no computer called {url.hostname}.", "check the spelling of the address.")
    if re.search(r"(?i)\b(ssl|tls|certificate)", said):
        return StartFailure(f"No secure connection to {host} was possible: {said[:150]}",
                            "use http:// if the server has no certificate, or repair the certificate.")
    if status is None:
        return StartFailure(f"Nothing answers at {host}.", "start the server first, or check the address and the port.")
    return StartFailure(f"It answered, but not as an MCP server: {said[:150]}", "use the address of the MCP endpoint.")
