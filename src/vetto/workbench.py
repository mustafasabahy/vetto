"""What ``vetto call`` shows around an answer: the lines the server logged during the call, and a block for vetto.yaml."""

from __future__ import annotations

import json
import re
import shlex
from typing import Any

import yaml

from vetto.config import Redactor
from vetto.core.ledger import answer_of, failed
from vetto.core.models import Risk, Surface, ToolCallRecord
from vetto.schema.analysis import tool_probes
from vetto.start import printable

LINES, WIDTH = 40, 300  # what is shown of a log
_WRAPPER = re.compile(r"\n\s*The above exception was the direct\s+cause of the following\s+exception:(?=(?:(?!cause of the).)*UnexpectedToolError)", re.S)


def log_lines(log: str, hide: Redactor) -> list[str]:
    """The end of a log without secrets, and without the SDK's second traceback: it only says that the tool failed."""
    for secret in hide.literals:  # rich breaks a long word in two to make it fit into its box
        log = re.sub(r"[\s│]*".join(map(re.escape, secret)), "***", log)
    log = hide.text(log)
    end = m.start() if (m := _WRAPPER.search(log)) else len(log)
    lines = [x.rstrip()[:WIDTH] for x in log[:end].rstrip().splitlines()]
    return ([f"({len(lines) - LINES} lines before these)"] if len(lines) > LINES else []) + lines[-LINES:]


def ready(seen: Surface, server: str) -> list[str]:
    """One line for each tool: does it only read, and a command that calls it with arguments its schema allows."""
    wide, got = max((len(t.name) for t in seen.tools), default=0), seen.lists["tools/list"]
    end = f"vetto could not read the whole tool list: {why}" if (why := got.declared and (got.error or got.refused)) else "" if seen.tools else "This server lists no tools."
    return [f"{'read' if t.risk == Risk.SAFE else 'write' if t.risk != Risk.UNKNOWN else 'write?':<7}{t.name:<{wide}}  vetto call {server} {shlex.quote(t.name)} "
            + shlex.quote(json.dumps(tool_probes(t.input_schema, t.name).base_args, ensure_ascii=False)) for t in seen.tools] + [end] * bool(end)


def expect_block(rec: ToolCallRecord, again: ToolCallRecord | None, hide: Redactor) -> str:
    """The call as an entry for ``expect:``. With the answer only when a second call gave the same one."""
    def dump(entry: dict[str, Any]) -> str:
        text, plain = (yaml.safe_dump({"expect": [entry]}, sort_keys=False, allow_unicode=u, width=10**6) for u in (True, False))
        return text if printable(text, "\n") == text else plain

    call, answer = {"tool": rec.tool, "arguments": rec.arguments}, answer_of(rec)
    whole = dump({**call, "exact": answer})
    # a secret has no place in the file, and vetto.yaml reads ${NAME} as a variable
    if again is not None and not failed(again) and answer_of(again) == answer and hide.text(whole) == whole and "${" not in whole:
        return whole
    return hide.text(dump(call)) + "  contains:  # fill in: what every answer to this call has in it\n"
