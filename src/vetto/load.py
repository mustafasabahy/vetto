"""Many calls at the same time for some seconds: how fast do the answers come, and are they still the right ones?

Every tool is called alone first. That is what the crowded answers are held against. Slow is a number here and never a fault."""

from __future__ import annotations

import asyncio
import math
import time
from collections import Counter
from dataclasses import dataclass, field
from itertools import count
from typing import Any

from vetto.config import MCPTargetConfig, SafetyConfig
from vetto.core.models import Risk, ToolCallRecord
from vetto.core.toolspec import says_failed
from vetto.safety import is_allowed
from vetto.schema.analysis import tool_probes
from vetto.targets.mcp_conn import MCPConnection
from vetto.targets.mcp_server import MCPServerTarget


@dataclass
class Pace:
    at_once: int
    seconds: float = 0
    ms: list[float] = field(default_factory=list)  # how long each good answer took
    wrong: Counter[str] = field(default_factory=Counter)
    died: bool = False

    def under(self, share: float) -> float:
        """This share of the answers came within so many milliseconds."""
        return sorted(self.ms)[max(0, math.ceil(share * len(self.ms)) - 1)] if self.ms else 0


@dataclass
class Result:
    paces: list[Pace] = field(default_factory=list)
    tools: dict[str, dict[str, Any]] = field(default_factory=dict)  # those that were called, and with what
    left: dict[str, str] = field(default_factory=dict)  # the others, and why


def _bad(rec: ToolCallRecord) -> str:
    return f"{rec.tool}: {rec.protocol_error or rec.result_text or 'an error without a text'}" \
        if rec.protocol_error or rec.is_error or says_failed(rec.result_text or "") else ""


async def run(mcp: MCPTargetConfig, given: dict[str, dict[str, Any]], only: str | None, safety: SafetyConfig, at_once: int, seconds: float,
              timeout: float) -> Result:
    target, out = MCPServerTarget(mcp, timeout=timeout), Result()
    lines: list[MCPConnection] = [target.conn]
    alone: dict[str, tuple[str, Any] | None] = {}
    try:
        await target.start()
        for t in target._tools:
            allowed, why = is_allowed(t, safety)
            if only and t.name != only:
                continue
            if t.risk != Risk.SAFE or not allowed:
                out.left[t.name] = "it may change something, and this would do that hundreds of times" if t.risk != Risk.SAFE else why
                continue
            args = given.get(t.name) or tool_probes(t.input_schema, t.name).base_args
            one, two = [(await target.conn.call(t.name, args))[0] for _ in range(2)]
            if bad := _bad(one) or _bad(two):
                out.left[t.name] = f"alone it answers with an error already. {bad}"
                continue
            out.tools[t.name] = args
            same = (one.result_text, one.structured) == (two.result_text, two.structured)
            alone[t.name] = (one.result_text, one.structured) if same else None  # a clock, say: nothing to compare with
        if not out.tools:
            return out
        if mcp.transport == "http":  # there each user has a session of their own; a server on stdio has one user, who may ask much at once
            lines += [MCPConnection(mcp, timeout=timeout) for _ in range(at_once - 1)]
            await asyncio.gather(*(c.connect() for c in lines[1:]))
        for n, limit in ((1, min(3.0, seconds / 3)), (at_once, seconds)):
            out.paces.append(await _crowd(lines, out.tools, alone, n, limit))
            if out.paces[-1].died:
                break
        return out
    finally:
        await asyncio.gather(*(c.dispose() for c in lines[1:]), return_exceptions=True)
        await target.stop()


async def _crowd(lines: list[MCPConnection], tools: dict[str, dict[str, Any]], alone: dict[str, tuple[str, Any] | None], n: int, limit: float) -> Pace:
    pace, turn, names, t0 = Pace(n), count(), list(tools), time.monotonic()

    async def user(i: int) -> None:
        conn = lines[i % len(lines)]
        while not pace.died and time.monotonic() - t0 < limit:
            if not conn.up:  # a call would start the server again, and hide that it died
                pace.died = True
                break
            name = names[next(turn) % len(names)]
            rec, _ = await conn.call(name, tools[name])
            if bad := _bad(rec):
                pace.wrong[bad[:200]] += 1
                if rec.protocol_error and not rec.timed_out and not await conn.responds():
                    pace.died = True
            elif (was := alone[name]) and was != (rec.result_text, rec.structured):
                pace.wrong[f"{name}: another answer than the one it gives alone"] += 1
            else:
                pace.ms.append(rec.latency_ms)

    await asyncio.gather(*(user(i) for i in range(n)))
    pace.seconds = time.monotonic() - t0
    return pace
