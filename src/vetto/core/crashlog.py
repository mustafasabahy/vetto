"""A crash that the server does not tell the model about, read from the server's own log.

From 2.1 on, the official Python SDK answers an exception it did not expect with isError and nothing but "Error executing tool
<name>". A deliberate ``raise ValueError("no such fruit")`` gets the same words, so the answer alone proves nothing: it is a
note. The log can turn that note into a fail, never the other way round. It has to show that Python itself stopped the tool,
with a type nobody uses to say "not found", at a line that is no ``raise``. ValueError, KeyError, IndexError, errors of a
library and a log that vetto cannot read in full stay a note.
"""

from __future__ import annotations

import re

from vetto.core.models import ToolCallRecord

HIDDEN_CRASH_FAILS = True  # False: such a crash is never more than a note
MISTAKES = {"ZeroDivisionError", "TypeError", "AttributeError", "NameError", "UnboundLocalError"}
CAUSE = "The above exception was the direct cause of the following exception:"
_BLOCK = r"Traceback \(most recent call last\):\n((?:  .*\n)+)"
_FRAME = re.compile(r'^  File "(.*)", line (\d+), in .*\n((?:    .*\n)*)', re.M)
_PYTHON = re.compile(r"[/\\](?:lib(?:64)?[/\\]python3\.\d+|(?:Python3\d+|cpython-3[\w.-]+)[/\\]Lib)[/\\](?!.*(?:site|dist)-packages)")  # its own library
_PACKAGE = re.compile(r".*[/\\](?:site|dist)-packages[/\\]([\w.-]+)")
_OPENS = re.compile(r"(?:if|elif|else|for|while|with|try|except|finally|case|match|async|def|class)\b")


def bare(rec: ToolCallRecord) -> bool:
    return rec.is_error and rec.result_text == f"Error executing tool {rec.tool}"


def crash(log: str, tool: str) -> tuple[str, str] | None:
    """(type of the exception, file:line in the server's code) when the log of one call ends in a crash of this tool that
    nobody raised, else None."""
    head, _, last = (_unboxed(log) if "╭" in log else log).rstrip().rpartition(CAUSE)
    end = re.fullmatch(rf"\s*{_BLOCK}(?:[\w.]+\.)?UnexpectedToolError: Error executing tool (.+)", last)
    root = next(re.finditer(rf"{_BLOCK}(\w+)(?::.*)?$", head[max(0, head.rfind("Traceback (most recent call last):")):], re.M), None)
    if not (end and root and "".join(end[2].split()) == tool and root[2] in MISTAKES):
        return None
    frames = _FRAME.findall(root[1])
    # the SDK's own call of the tool comes first. A traceback that somebody put into the text of an error starts elsewhere
    if not frames or not re.search(r"[/\\]mcpserver[/\\]tools[/\\]base\.py$", frames[0][0]):
        return None
    file, _, source = frames[-1]
    if not source.strip() or re.search(r"\braise\b", source) and not (_PYTHON.search(file) and f"raise {root[2]}(" in source):
        return None  # somebody raised it on purpose
    # the code that went wrong last, Python's own aside, has to belong to the server and not to a library it uses
    where = [(m[1] if (m := _PACKAGE.match(f)) else "", f, n) for f, n, _ in frames if not _PYTHON.search(f)]
    mine = [p for p, _, _ in where if p not in ("mcp", "anyio")]
    if not mine or where[-1][0] != mine[0]:
        return None
    return root[2], f"{re.split(r'[/\\]', where[-1][1])[-1]}:{where[-1][2]}"


def _unboxed(log: str) -> str:
    """With ``rich`` installed the SDK draws each traceback in a box of about 80 columns: the same text without the box."""
    out: list[str] = []
    rows: list[str] = []
    words: list[str] = []
    left = -1

    def flush() -> None:
        code = next((i for i, r in enumerate(rows) if r.lstrip().startswith("❱")), None)
        if code is not None:  # the line where it stopped, with the rest of it on rows without a number
            mine = [rows[code], *(r for r in rows[code + 1:code + 1 + next((i for i, r in enumerate(rows[code + 1:]) if re.match(r" *\d+ ", r)), 99)])]
            said = re.sub(r"^ *❱ *\d+ [│ ]*", "", "".join(mine))
            cut = any(r[-2:-1].strip() for r in mine)  # what is cut off may be ": raise ..."
            out.append("" if cut and _OPENS.match(said) else f"    {said}")
        elif m := re.fullmatch(r"(.*):(\d+) *in *(.+)", "".join(r.strip() for r in rows)):
            out.append(f'  File "{m[1]}", line {m[2]}, in {m[3]}')
        if words:
            out.append(" ".join(words))
        rows.clear()
        words.clear()

    for line in log.splitlines():
        if "╭" in line and "Traceback" in line:
            flush()
            left = line.index("╭")
            out.append("Traceback (most recent call last):")
            continue
        cell = line[left:].rstrip() if left >= 0 else ""
        inner = cell[1:-1] if cell[:1] == "│" else ""
        if inner.strip():
            rows.append(inner)
        elif cell[:1] in ("│", "╰", ""):
            flush()
        else:
            words.append(cell.strip())
    flush()
    return "\n".join(out)
