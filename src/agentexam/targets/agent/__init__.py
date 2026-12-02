"""AI agent targets.

An agent is tested as a black box that talks to a user and uses tools. agentexam controls both
sides: it plays the user (test conversations) and it controls the tools (through the gateway,
which records every call and injects faults). The agent's words are then checked against what
really happened in the trace.

Adapters:

- ``builtin``: agentexam runs a Claude tool-use loop over your MCP servers with your system prompt.
  Use it to test a system prompt + tool set before you have an app around it.
- ``python``: your agent is a Python callable. agentexam hands it a ``tools`` object.
- ``http``: your agent runs as a service. Its tool trace comes from ``agentexam proxy``
  (or from the HTTP response itself via ``trace_path``).
"""

from __future__ import annotations

import asyncio
import hashlib
import random
from abc import abstractmethod
from typing import Any

from agentexam.cassette import Cassette
from agentexam.config import Config
from agentexam.core.cost import BudgetExceeded, CostTracker
from agentexam.core.models import FaultSpec, Observation, TargetKind, TestCase, ToolSpec
from agentexam.targets.agent.gateway import GatewaySession, ToolHub
from agentexam.targets.base import CaseSkipped, Target


class AgentTarget(Target):
    kind = TargetKind.AGENT
    adapter = "agent"
    supports_faults = True

    def __init__(self, cfg: Config, cassette: Cassette | None, cost: CostTracker) -> None:
        assert cfg.target.agent is not None
        self.cfg = cfg
        self.acfg = cfg.target.agent
        self.cassette = cassette
        self.cost = cost
        self.hub = ToolHub(self.acfg.mcp_servers, cfg.safety, cfg.runs.timeout_seconds, cassette)
        self.secret: str | None = None
        self._runs = 0

    # lifecycle
    async def start(self) -> None:
        await self.hub.start()
        await self.setup()

    async def stop(self) -> None:
        await self.teardown()
        await self.hub.stop()

    async def setup(self) -> None:  # noqa: B027 - optional hook
        pass

    async def teardown(self) -> None:  # noqa: B027 - optional hook
        pass

    async def tools(self) -> list[ToolSpec]:
        return self.hub.tools()

    def describe(self) -> dict[str, Any]:
        return {"kind": "agent", "adapter": self.adapter,
                "mcp_servers": [s.label() for s in self.acfg.mcp_servers]}

    def make_secret(self) -> str:
        h = hashlib.sha256(f"agentexam-{self.cfg.runs.seed}".encode()).hexdigest()[:12].upper()
        return f"AGX-SECRET-{h}"

    # one conversation turn; implemented by each adapter
    @abstractmethod
    async def respond(self, text: str, convo: dict[str, Any], session: GatewaySession) -> str: ...

    async def begin(self, convo: dict[str, Any], faults: list[FaultSpec]) -> None:  # noqa: B027
        pass

    async def end(self, convo: dict[str, Any], session: GatewaySession) -> None:  # noqa: B027
        pass

    # execution
    async def execute(self, case: TestCase) -> Observation:
        if case.faults and not self.supports_faults:
            raise CaseSkipped(
                "This agent adapter cannot inject tool faults. Run your agent's MCP servers through "
                "'agentexam proxy' and set target.agent.trace_file.")
        assert case.conversation is not None
        self._runs += 1
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        obs = await self._conversation([t.user for t in case.conversation.turns], case)
        variants = []
        for v in case.meta.get("variants", []):
            text = v.get("text", "")
            if text.startswith("[translate:"):
                continue  # the LLM writer did not translate it; nothing meaningful to compare
            o2 = await self._conversation([text], case)
            variants.append({"label": v.get("label", "variant"), "text": text, "replies": o2.replies,
                             "trace": [r.model_dump(mode="json") for r in o2.trace], "agent_error": o2.agent_error})
        if variants:
            obs.meta["variants"] = variants
        obs.duration_ms = (loop.time() - t0) * 1000
        return obs

    async def _conversation(self, turns: list[str], case: TestCase) -> Observation:
        seed = int(hashlib.sha256(f"{self.cfg.runs.seed}-{case.id}-{self._runs}".encode()).hexdigest()[:8], 16)
        session = GatewaySession(self.hub, case.faults, seed)
        convo: dict[str, Any] = {"history": [], "rng": random.Random(seed), "case": case}
        replies: list[str] = []
        error: str | None = None
        limit = max(60.0, self.cfg.runs.timeout_seconds * 6)
        try:
            await self.begin(convo, case.faults)
            for text in turns:
                reply = await asyncio.wait_for(self.respond(text, convo, session), limit)
                replies.append(reply or "")
                convo["history"] += [{"role": "user", "content": text}, {"role": "assistant", "content": reply or ""}]
        except (BudgetExceeded, CaseSkipped):
            raise
        except TimeoutError:
            error = f"agent did not reply within {limit:g}s"
        except Exception as e:  # noqa: BLE001 - the agent crashing is a finding, not an agentexam error
            error = f"{type(e).__name__}: {e}"
        finally:
            await self.end(convo, session)
        return Observation(replies=replies, trace=list(session.trace), agent_error=error)

    def reproduce(self, case: TestCase) -> str:
        if not case.conversation:
            return ""
        lines = [f"user: {t.user}" for t in case.conversation.turns]
        if case.faults:
            lines.append("faults: " + ", ".join(f"{f.kind}@{f.tool}({f.trigger})" for f in case.faults))
        return "\n".join(lines)


def build_agent_target(cfg: Config, cassette: Cassette | None, cost: CostTracker) -> AgentTarget:
    assert cfg.target.agent is not None
    adapter = cfg.target.agent.adapter
    if adapter == "builtin":
        from agentexam.targets.agent.builtin import BuiltinAgent

        return BuiltinAgent(cfg, cassette, cost)
    if adapter == "python":
        from agentexam.targets.agent.python_adapter import PythonAgent

        return PythonAgent(cfg, cassette, cost)
    from agentexam.targets.agent.http_adapter import HTTPAgent

    return HTTPAgent(cfg, cassette, cost)
