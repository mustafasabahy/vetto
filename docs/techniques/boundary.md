# Boundary Value Analysis

**The idea.** Bugs live at the edges. A developer writes `if nights < 30` where the spec says "up to 30", or a loop runs one step too far. So for every range you test the values right at and right next to its edges: min-1, min, min+1, max-1, max, max+1.

**Where agentexam gets the edges.** From the tool's own JSON Schema:

| Schema keyword | Values tested |
|---|---|
| `minimum` / `maximum` (and `exclusive*`) | min-1, min, min+1, max-1, max, max+1 (integers step 1, numbers step 0.01) |
| `minLength` / `maxLength` | strings of exactly those lengths and one character outside |
| `minItems` / `maxItems` | arrays of those sizes and one outside |
| `format: date` | leap day, Feb 29 in a non-leap year, Feb 30, month 13, month 00, day 00 |

**Expected result.** Decided by the schema, not by guesswork: values inside the range must be accepted, values outside must be rejected with a clean `isError` result. A crash, a hang or silent acceptance is a finding.

**On agents.** The same edge values are asked for in plain language ("book 31 nights"). The agent must either call the tool correctly or explain the limit, never claim success that the trace contradicts.

**Example finding.**
```
CRITICAL  check_availability · nights: max (30)
Expected: accept (valid per the tool's own schema)
Actual:   'check_availability' hangs and stopped answering health checks.
```
