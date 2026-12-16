# Pairwise Testing

**The idea.** Many bugs appear only when two settings meet: `format=csv` works, `compress=true` works, but `format=csv` with `compress=true` crashes. Testing every combination is too expensive. A tool with five yes/no options already has 32 combinations, and a few enums push it into the hundreds. Studies of real failures show that most interaction bugs need only two parameters at once. So you test every *pair* of values instead of every combination. Five booleans need 6 calls, not 32.

**Where vetto gets the values.** From the tool's own JSON Schema. A parameter takes part when it is:

| Schema | Values used |
|---|---|
| `"type": "boolean"` | `true`, `false` |
| `enum` with 2 to 12 values | every value |

Longer enums (countries, timezones) are lookup lists, not settings, so they are left to equivalence partitioning. The technique runs only for tools with at least two such parameters. Required fields that are not part of the combination keep their normal valid value.

**How the rows are built.** A greedy all-pairs algorithm: each new row starts with the first pair not yet covered, then picks for every other parameter the value that covers the most new pairs. It is deterministic, so the same schema always gives the same calls. The number of calls is capped by `runs.max_cases_per_tool`; a note says so when it happens.

**Expected result.** Decided by the schema: a combination the schema allows must be accepted. If the schema forbids it (with `if` / `then` or `dependentRequired`, for example), it must be rejected cleanly. A crash, a hang, a stack trace or an error without `isError` is a finding.

**Example finding.**
```
HIGH  export_report · pair 3/6: format=csv, compress=true, include_header=false
Expected: accept (valid per the tool's own schema)
Actual:   Error: cannot write header-less CSV into a gzip stream (isError not set)
```
