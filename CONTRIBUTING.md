# Contributing

Thanks for helping. The bar for every change: **no new false positives**. A QA tool that cries wolf gets uninstalled.

## Setup

```bash
git clone https://github.com/mustafasabahy/vetto && cd vetto
uv sync
uv run pytest -n 5     # about three minutes, no network, no API key
uv run ruff check .
uv run pytest -n 5 --cov   # same as above, with a coverage summary
uv run mypy src/       # type check, also runs in CI
```

## Adding a technique

A technique turns tool specs into `TestCase` objects. It never calls the target itself. Ship it in this repo under `src/vetto/techniques/`, or as your own package with an entry point:

```python
# my_pkg/pairwise.py
from vetto.core.models import Expectation, Severity, TargetKind, TestCase, ToolCall
from vetto.core.technique import GenerationContext, Technique, register
from vetto.schema.analysis import tool_probes
from vetto.techniques._common import MCP_ORACLES, refs


@register
class EnumPairs(Technique):
    name = "enum_pairs"
    title = "Pairwise Enum Combinations"
    summary = "Every pair of enum values across two fields."
    applies_to = frozenset({TargetKind.MCP_SERVER})
    order = 25

    def generate(self, ctx: GenerationContext) -> list[TestCase]:
        cases = []
        for tool in ctx.callable_tools():  # respects the safety policy
            props = tool.input_schema.get("properties", {})
            enums = [(k, v["enum"]) for k, v in props.items() if "enum" in v][:2]
            if len(enums) < 2:
                continue
            base = tool_probes(tool.input_schema, tool.name).base_args
            (a, av), (b, bv) = enums
            for x in av:
                for y in bv:
                    cases.append(TestCase(
                        technique=self.name, title=f"{tool.name} · {a}={x}, {b}={y}",
                        rationale="Each enum pair is a valid combination.", target_kind=TargetKind.MCP_SERVER,
                        calls=[ToolCall(tool=tool.name, arguments={**base, a: x, b: y}, expect=Expectation.ACCEPT)],
                        oracles=refs(*MCP_ORACLES[Expectation.ACCEPT]), severity=Severity.MEDIUM,
                        meta={"tool": tool.name}))
        return cases
```

```toml
# my_pkg/pyproject.toml
[project.entry-points."vetto.techniques"]
enum_pairs = "my_pkg.pairwise"
```

Then `vetto scan "..." -t boundary,enum_pairs`.

## Adding an oracle

Subclass `vetto.core.oracle.Oracle`, decorate with `@register`, return `self.ok(...)`, `self.fail(reason, severity)` or `self.skip(reason)`. Return `skip` whenever the oracle cannot decide. An undecided oracle is fine; a wrong one is not.

## Adding to the bug zoo

Every new detection needs a planted bug in `fixtures/`, a row in `BUGS.md` and an assertion in `tests/test_zoo_*.py`. Every new technique must also keep `clean_server` and `sneaky_correct` at zero findings.

## Style

Plain language in reports and docs: a QA engineer and a developer should both understand a finding without knowing vetto. Keep messages factual: what was expected, what happened, how to reproduce it.
