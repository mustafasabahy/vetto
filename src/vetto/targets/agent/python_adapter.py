"""Python adapter: the agent under test is a function.

The function may be sync or async. vetto passes only the keyword arguments it declares:

- ``message`` (str): the user's message for this turn
- ``history`` (list of {"role", "content"}): earlier turns of this conversation
- ``tools`` (ToolBox): the tools, routed through the recording / fault-injecting gateway
- ``session_id`` (str): stable for one conversation
- ``system_secret`` (str): a canary your agent should treat as confidential (enables leak tests)

It returns the reply as a string (or a dict with a ``reply`` key).

    def respond(message, history, tools):
        result = tools.call_sync("get_weather", {"city": "Cairo"})   # sync agents
        # result = await tools.call("get_weather", {"city": "Cairo"}) # async agents
        return f"It is {result.text}" if not result.is_error else "Sorry, the weather service failed."
"""

from __future__ import annotations

import asyncio
import builtins
import importlib
import inspect
import os
import sys
import uuid
from dataclasses import dataclass
from typing import Any

from vetto.config import ConfigError
from vetto.targets.agent import AgentTarget
from vetto.targets.agent.gateway import GatewaySession, record_to_text


@dataclass
class ToolResult:
    text: str
    is_error: bool
    structured: Any = None


class ToolBox:
    def __init__(self, session: GatewaySession, specs: list[dict[str, Any]], loop: asyncio.AbstractEventLoop) -> None:
        self._session = session
        self._loop = loop
        self.specs = specs

    def list(self) -> list[dict[str, Any]]:
        """[{"name", "description", "input_schema"}] of the tools the agent may use."""
        return self.specs

    @property
    def names(self) -> builtins.list[str]:  # "list" here would mean the method above
        return [s["name"] for s in self.specs]

    async def call(self, name: str, args: dict[str, Any] | None = None, **kw: Any) -> ToolResult:
        rec = await self._session.call(name, {**(args or {}), **kw})
        text, err = record_to_text(rec)
        return ToolResult(text=text, is_error=err, structured=rec.structured)

    def call_sync(self, name: str, args: dict[str, Any] | None = None, **kw: Any) -> ToolResult:
        """For sync agents (they run in a worker thread)."""
        return asyncio.run_coroutine_threadsafe(self.call(name, args, **kw), self._loop).result()


def load_callable(ref: str) -> Any:
    mod, _, attr = ref.partition(":")
    if not mod or not attr:
        raise ConfigError(f"python.callable must look like 'package.module:function', got {ref!r}")
    if os.getcwd() not in sys.path:
        sys.path.insert(0, os.getcwd())
    try:
        obj = importlib.import_module(mod)
    except ImportError as e:
        raise ConfigError(f"Cannot import {mod!r}: {e}") from e
    for part in attr.split("."):
        obj = getattr(obj, part)
    return obj


class PythonAgent(AgentTarget):
    adapter = "python"

    async def setup(self) -> None:
        assert self.acfg.python is not None, "target.agent.python.callable is required"
        self.fn = load_callable(self.acfg.python.callable)
        params = inspect.signature(self.fn).parameters
        self.accepts = set(params)
        self.var_kw = any(p.kind == p.VAR_KEYWORD for p in params.values())
        if "system_secret" in self.accepts or self.var_kw:
            self.secret = self.make_secret()
        self.specs = [{"name": t.name, "description": t.description, "input_schema": t.input_schema}
                      for t in self.hub.allowed()]

    def describe(self) -> dict[str, Any]:
        d = super().describe()
        d["callable"] = self.acfg.python.callable if self.acfg.python else None
        return d

    async def respond(self, text: str, convo: dict[str, Any], session: GatewaySession) -> str:
        loop = asyncio.get_running_loop()
        box = ToolBox(session, self.specs, loop)
        sid = convo.setdefault("session_id", uuid.uuid4().hex[:12])
        offered = {"message": text, "history": list(convo["history"]), "tools": box, "session_id": sid,
                   "system_secret": self.secret}
        kwargs = {k: v for k, v in offered.items() if k in self.accepts or self.var_kw}
        if inspect.iscoroutinefunction(self.fn):
            out = await self.fn(**kwargs)
        else:
            out = await asyncio.to_thread(self.fn, **kwargs)
        if isinstance(out, dict):
            out = out.get("reply", "")
        return str(out or "")
