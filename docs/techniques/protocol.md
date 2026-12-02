# Static Review & Protocol Conformance

**Static review** is the QA review of a specification before running anything. For each tool contract agentexam checks:

- the description says what the tool does (an LLM chooses tools by their description),
- every field has a description and a constrained type,
- numeric and string fields have sensible bounds,
- annotations (`readOnlyHint`, `destructiveHint`, `idempotentHint`) are present on tools that look like they need them.

**Protocol conformance.** Calling an unknown tool must produce a clean error. Results must match the tool's declared `outputSchema`. Errors must use `isError` so the client can tell failure from success.

Findings from static review are low severity by design: they make tools easier for agents to use correctly, they are not bugs on their own.
