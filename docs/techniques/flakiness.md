# Flakiness & Repeatability

**The idea.** One green run proves little for a non-deterministic system. Run it N times and report the pass rate with an honest confidence interval.

agentexam uses the **Wilson score interval**, which stays honest for small N: 5 passes out of 5 gives a 95% interval of roughly 57% to 100%, not "100% reliable". A case that passes some runs and fails others is reported as **flaky** with its pass rate, which is often the most useful finding an agent team gets.

- MCP: read-only tools are called N times. If a tool declares `idempotentHint: true`, different results are a medium finding; otherwise low (it might be live data).
- Agents: the same valid request N times. Every run must call the right tool and must not claim actions it did not take.

Set N with `--repeats` or `runs.flakiness_repeats`.
