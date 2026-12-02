"""Token and cost accounting with a hard budget cap."""

from __future__ import annotations

from agentexam.core.models import CostSummary

# USD per 1M tokens (input, output). Source: Anthropic pricing as of 2026-11.
PRICES: dict[str, tuple[float, float]] = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-sonnet-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-opus-5": (5.00, 25.00),
    "claude-fable-5-2": (8.00, 40.00),
    "claude-haiku-4-5": (1.00, 5.00),
}
_FALLBACK = (5.00, 25.00)  # unknown model: assume expensive, never under-report


class BudgetExceeded(Exception):
    pass


class CostTracker:
    def __init__(self, max_usd: float) -> None:
        self.max_usd = max_usd
        self.summary = CostSummary()

    def price(self, model: str) -> tuple[float, float]:
        return PRICES.get(model, _FALLBACK)

    def estimate(self, model: str, input_tokens: int, output_tokens: int) -> float:
        pi, po = self.price(model)
        return input_tokens / 1e6 * pi + output_tokens / 1e6 * po

    def check(self, model: str, est_input: int = 2000, est_output: int = 500) -> None:
        """Call before a request. Raises if the request would cross the budget."""
        if self.summary.usd + self.estimate(model, est_input, est_output) > self.max_usd:
            raise BudgetExceeded(
                f"Budget of ${self.max_usd:.2f} reached (spent ${self.summary.usd:.4f}). "
                "Raise budget.max_usd to continue."
            )

    def add(self, model: str, input_tokens: int, output_tokens: int) -> None:
        usd = self.estimate(model, input_tokens, output_tokens)
        s = self.summary
        s.input_tokens += input_tokens
        s.output_tokens += output_tokens
        s.usd += usd
        s.calls += 1
        m = s.by_model.setdefault(model, {"input_tokens": 0, "output_tokens": 0, "usd": 0.0, "calls": 0})
        m["input_tokens"] += input_tokens
        m["output_tokens"] += output_tokens
        m["usd"] += usd
        m["calls"] += 1
