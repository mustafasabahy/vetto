from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from vetto.core.models import Observation, Surface, TargetKind, TestCase, ToolSpec
from vetto.core.toolspec import Seen


class Target(ABC):
    kind: TargetKind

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

    async def surface(self) -> Surface | None:
        """Everything the server declares, as the current connection lists it. None: this target has none."""
        return None

    async def list_tool_names(self) -> list[str] | None:
        """The tools the current connection lists right now, in order. None: not known."""
        return None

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
