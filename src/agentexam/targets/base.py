from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from agentexam.core.models import Observation, TargetKind, TestCase, ToolSpec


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

    async def __aenter__(self) -> Target:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.stop()


class CaseSkipped(Exception):
    """Raised by a target when a case cannot be executed in this setup (not the target's fault)."""
