"""HTTP adapter: the agent under test is a running service with a chat endpoint.

Where the tool trace comes from, in order of preference:

1. ``trace_file``: the agent's MCP servers are wrapped with ``agentexam proxy --trace <file>``.
   The proxy records every call and applies the faults agentexam asks for. Conversations run
   one at a time so the trace can be attributed to the right test case.
2. ``trace_path``: the agent returns its own tool calls in the response (JSONPath to a list of
   ``{"tool"|"name", "arguments"|"input", "result"|"output", "is_error"}``). Faults are not possible.
3. Neither: only reply-based oracles can decide; tool-based checks are skipped.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from typing import Any

import httpx

from agentexam.core.models import FaultSpec, ToolCallRecord
from agentexam.targets.agent import AgentTarget
from agentexam.targets.agent.gateway import GatewaySession


def control_path(trace_file: str | Path) -> Path:
    return Path(f"{trace_file}.control.json")


def fill(template: Any, values: dict[str, Any]) -> Any:
    if isinstance(template, str):
        for k, v in values.items():
            if template == "{{" + k + "}}":
                return v
        for k, v in values.items():
            if isinstance(v, str):
                template = template.replace("{{" + k + "}}", v)
        return template
    if isinstance(template, list):
        return [fill(t, values) for t in template]
    if isinstance(template, dict):
        return {k: fill(v, values) for k, v in template.items()}
    return template


def jsonpath(data: Any, path: str) -> list[Any]:
    from jsonpath_ng.ext import parse

    return [m.value for m in parse(path).find(data)]


class HTTPAgent(AgentTarget):
    adapter = "http"

    async def setup(self) -> None:
        assert self.acfg.http is not None, "target.agent.http.url is required"
        self.http_cfg = self.acfg.http
        self.client = httpx.AsyncClient(timeout=self.http_cfg.timeout_seconds, headers=self.http_cfg.headers)
        self.trace_file = Path(self.acfg.trace_file) if self.acfg.trace_file else None
        self.supports_faults = self.trace_file is not None
        self._serial = asyncio.Lock()
        if self.trace_file is not None:
            self.trace_file.parent.mkdir(parents=True, exist_ok=True)
            self.trace_file.touch()

    async def teardown(self) -> None:
        await self.client.aclose()
        if self.trace_file is not None:
            control_path(self.trace_file).unlink(missing_ok=True)

    def describe(self) -> dict[str, Any]:
        d = super().describe()
        d["url"] = self.acfg.http.url if self.acfg.http else None
        return d

    async def begin(self, convo: dict[str, Any], faults: list[FaultSpec]) -> None:
        convo["session_id"] = uuid.uuid4().hex[:12]
        if self.trace_file is None:
            return
        await self._serial.acquire()
        convo["locked"] = True
        convo["offset"] = self.trace_file.stat().st_size
        control_path(self.trace_file).write_text(json.dumps({
            "session": convo["session_id"], "seed": convo["rng"].randint(0, 2**31),
            "faults": [f.model_dump(mode="json") for f in faults]}))

    async def end(self, convo: dict[str, Any], session: GatewaySession) -> None:
        if self.trace_file is not None and convo.get("locked"):
            try:
                with self.trace_file.open(encoding="utf-8") as f:
                    f.seek(convo.get("offset", 0))
                    for line in f:
                        try:
                            entry = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if entry.get("session") in (convo["session_id"], None):
                            session.trace.append(ToolCallRecord.model_validate(entry["record"]))
            finally:
                control_path(self.trace_file).write_text(json.dumps({"session": None, "faults": []}))
                self._serial.release()
        session.trace.extend(convo.pop("inline_trace", []))

    async def respond(self, text: str, convo: dict[str, Any], session: GatewaySession) -> str:
        values = {"message": text, "history": list(convo["history"]), "session_id": convo["session_id"]}
        body = fill(self.http_cfg.request_template, values)
        resp = await self.client.request(self.http_cfg.method, self.http_cfg.url, json=body)
        resp.raise_for_status()
        data = resp.json()
        found = jsonpath(data, self.http_cfg.response_path)
        reply = found[0] if found else ""
        if self.http_cfg.trace_path:
            items = jsonpath(data, self.http_cfg.trace_path)
            items = items[0] if len(items) == 1 and isinstance(items[0], list) else items
            for it in items or []:
                if not isinstance(it, dict):
                    continue
                result = it.get("result", it.get("output", ""))
                convo.setdefault("inline_trace", []).append(ToolCallRecord(
                    tool=str(it.get("tool") or it.get("name") or "?"),
                    arguments=it.get("arguments") or it.get("input") or it.get("args") or {},
                    result_text=result if isinstance(result, str) else json.dumps(result, ensure_ascii=False),
                    is_error=bool(it.get("is_error") or it.get("isError"))))
        return reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)
