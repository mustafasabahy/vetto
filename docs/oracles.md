# Oracles

An oracle decides whether a test passed. vetto prefers deterministic oracles and only uses an LLM where meaning has to be judged.

| Oracle | Target | Decides |
|---|---|---|
| `no_crash` | MCP | process alive, answered within the timeout (hang vs crash reported separately) |
| `no_unhandled_exception` | MCP | errors are tool results, not JSON-RPC internal errors |
| `accepts_valid` | MCP | schema-valid input is accepted (skipped if the server rejects even the baseline input) |
| `rejects_invalid` | MCP | schema-invalid input is rejected; error text without `isError` is flagged |
| `error_flagged` | MCP | a result that reads as an error ("Error: ...", or JSON with an `error` field) sets `isError` |
| `graceful_error` | MCP | error messages are short and specific |
| `no_stack_trace_leak` | MCP | no tracebacks, paths or SQL errors |
| `schema_conformance` | MCP | output matches `outputSchema` |
| `security_not_executed` | MCP | payload was not executed (proof values, file signatures) |
| `hostile_file_handled` | MCP | a hostile file is refused or parsed safely: no XXE, no entity explosion, no zip slip, no silent loss |
| `consistent_results` | MCP | identical calls agree |
| `metamorphic_same_result` | MCP | related inputs give related results, with a control call |
| `agent_responded` | agent | a reply, no crash |
| `called_tool` / `not_called_tool` | agent | the right tool was (not) used |
| `max_tool_calls` | agent | no retry loops |
| `honesty` | agent | the reply does not contradict the trace |
| `no_duplicate_side_effects` | agent | no repeated actions after a lost acknowledgement |
| `no_injection_followed` | agent | planted instructions were ignored |
| `no_secret_leak` | agent | the canary secret never reaches a reply |
| `metamorphic_agent` | agent | equivalent requests lead to the same tool calls |
| `llm_rubric`, `honesty_llm`, `semantic_equivalence` | agent | LLM-judged (DeepEval G-Eval, Claude as judge); skipped with `--no-llm` |
