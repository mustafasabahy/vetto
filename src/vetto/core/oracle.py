"""Oracle base class and registry.

An oracle decides pass/fail for one aspect of one observation. Deterministic oracles are
always preferred. LLM-judged oracles live in ``vetto.judges.llm`` and register here too.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar

from vetto.core.models import Evidence, Observation, OracleResult, Severity, TestCase

if TYPE_CHECKING:
    from vetto.config import Config
    from vetto.core.cost import CostTracker


@dataclass
class OracleContext:
    config: Config
    cost: CostTracker | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class Oracle(ABC):
    name: ClassVar[str]
    description: ClassVar[str]
    uses_llm: ClassVar[bool] = False

    @abstractmethod
    async def evaluate(
        self,
        case: TestCase,
        obs: Observation,
        params: dict[str, Any],
        ctx: OracleContext,
    ) -> OracleResult: ...

    # helpers
    def ok(self, reason: str, **evidence: Any) -> OracleResult:
        return OracleResult(oracle=self.name, passed=True, reason=reason, evidence=evidence)

    def fail(self, reason: str, severity: Severity | None = None, *, level: Evidence | None = None,
             **evidence: Any) -> OracleResult:
        """level overrides this oracle's default evidence level (vetto.core.evidence) for this one failure."""
        return OracleResult(oracle=self.name, passed=False, reason=reason, severity=severity, evidence=evidence,
                            level=level)

    def skip(self, reason: str) -> OracleResult:
        return OracleResult(oracle=self.name, passed=None, reason=reason)


_REGISTRY: dict[str, Oracle] = {}


def register(cls: type[Oracle]) -> type[Oracle]:
    _REGISTRY[cls.name] = cls()
    return cls


def get_oracle(name: str) -> Oracle:
    _load()
    if name not in _REGISTRY:
        raise KeyError(f"Unknown oracle {name!r}. Known: {', '.join(sorted(_REGISTRY))}")
    return _REGISTRY[name]


def all_oracles() -> dict[str, Oracle]:
    _load()
    return dict(_REGISTRY)


_loaded = False


def _load() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    # techniques may define their own oracles (e.g. static_review), including plugin techniques
    from vetto.core.technique import all_techniques
    from vetto.judges import deterministic, llm  # noqa: F401

    all_techniques()
