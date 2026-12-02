"""Technique base class and registry.

A technique knows nothing about how a target executes a test. It receives a
``GenerationContext`` (tool specs, config, seeded RNG) and returns abstract ``TestCase``
objects. This separation is what lets one QA engine test both MCP servers and agents.
"""

from __future__ import annotations

import random
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, ClassVar

from agentexam.core.models import TargetKind, TestCase, ToolSpec

if TYPE_CHECKING:
    from agentexam.config import Config
    from agentexam.generation.base import UtteranceWriter


@dataclass
class GenerationContext:
    tools: list[ToolSpec]
    config: Config
    rng: random.Random
    target_kind: TargetKind
    writer: UtteranceWriter | None = None  # agent targets: turns probes into user messages
    notes: list[str] = field(default_factory=list)

    def callable_tools(self) -> list[ToolSpec]:
        """Tools the safety policy allows agentexam to call directly."""
        from agentexam.safety import is_allowed

        return [t for t in self.tools if is_allowed(t, self.config.safety)[0]]


class Technique(ABC):
    name: ClassVar[str]
    title: ClassVar[str]
    summary: ClassVar[str]  # one line, QA language
    applies_to: ClassVar[frozenset[TargetKind]]
    order: ClassVar[int] = 100

    @abstractmethod
    def generate(self, ctx: GenerationContext) -> list[TestCase]: ...


_REGISTRY: dict[str, type[Technique]] = {}


def register(cls: type[Technique]) -> type[Technique]:
    _REGISTRY[cls.name] = cls
    return cls


def all_techniques() -> list[type[Technique]]:
    _load_builtin()
    _load_entry_points()
    return sorted(_REGISTRY.values(), key=lambda c: (c.order, c.name))


def get_technique(name: str) -> type[Technique]:
    _load_builtin()
    _load_entry_points()
    if name not in _REGISTRY:
        raise KeyError(f"Unknown technique {name!r}. Known: {', '.join(sorted(_REGISTRY))}")
    return _REGISTRY[name]


def technique_title(name: str) -> str:
    try:
        return get_technique(name).title
    except KeyError:
        return name


_loaded = False
_eps_loaded = False


def _load_builtin() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    from agentexam import techniques  # noqa: F401  (registers on import)


def _load_entry_points() -> None:
    """Third parties can ship techniques via the ``agentexam.techniques`` entry point group."""
    global _eps_loaded
    if _eps_loaded:
        return
    _eps_loaded = True
    from importlib.metadata import entry_points

    for ep in entry_points(group="agentexam.techniques"):
        cls = ep.load()
        if isinstance(cls, type) and issubclass(cls, Technique):
            register(cls)
