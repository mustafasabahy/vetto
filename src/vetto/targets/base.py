from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Collection
from typing import Any

from vetto.core.frames import Watch
from vetto.core.models import Observation, Surface, TargetKind, TestCase, ToolCallRecord, ToolSpec
from vetto.core.toolspec import Seen


class Target(ABC):
    kind: TargetKind
    needs_client: Collection[str] = ()  # tools that asked for something only a client can offer
    refuse: Callable[[str, dict[str, Any]], str] | None = None  # why a tool call must not go out, or "". None: nothing is watched

    async def call(self, tool: str, args: dict[str, Any]) -> tuple[ToolCallRecord, bool]:
        """(the answer, whether the server is alive after it)"""
        raise NotImplementedError

    @abstractmethod
    async def start(self) -> None: ...

    @abstractmethod
    async def stop(self) -> None: ...

    @abstractmethod
    async def tools(self) -> list[ToolSpec]: ...

    @abstractmethod
    async def execute(self, case: TestCase) -> Observation: ...

    @abstractmethod
    def describe(self) -> dict[str, Any]: ...

    def reproduce(self, case: TestCase) -> str:
        return ""

    @abstractmethod
    async def fresh(self) -> None:
        """Start over with a new server process (stdio) or a new session (http)."""

    @property
    def watch(self) -> Watch | None:
        """Has seen every raw message so far. None: this target has none."""
        return None

    async def rehearse(self, cases: list[TestCase]) -> list[TestCase]:
        """Play cases of the raw client together. Returns those that went well, for ``execute`` to pick up."""
        return []

    async def surface(self) -> Surface | None:
        """Everything the server declares, as the current connection lists it. None: this target has none."""
        return None

    async def list_ids(self, method: str) -> list[str] | None:
        """What a list holds on the current connection right now, in order. None: not known."""
        return None

    def offer_client(self, on: bool) -> None:
        """From the next connection on, declare roots and elicitation, and decline whatever is asked."""
        return None

    def asked_client(self) -> list[str]:
        """The client features the server used so far."""
        return []

    def answers(self) -> dict[str, Seen]:
        """What each tool's results looked like over all calls so far."""
        return {}

    async def __aenter__(self) -> Target:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.stop()


class CaseSkipped(Exception):
    """Raised by a target when a case cannot be executed in this setup (not the target's fault)."""
