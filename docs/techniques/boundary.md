# Boundary Value Analysis

**The idea.** Bugs live at the edges. A developer writes `if nights < 30` where the spec says "up to 30", or a loop runs one step too far. So for every range you test the values right at and right next to its edges: min-1, min, min+1, max-1, max, max+1.

**Where vetto gets the edges.** From the tool's own JSON Schema:

| Schema keyword | Values tested |
|---|---|
| `minimum` / `maximum` (and `exclusive*`) | min-1, min, min+1, max-1, max, max+1 (integers step 1, numbers step 0.01) |
| `multipleOf` | the first and last multiple inside the range, a value just below and just above a multiple, and a decimal multiple that floating point gets wrong |
| `minLength` / `maxLength` | strings of exactly those lengths and one character outside |
| `minLength` / `maxLength`, Unicode | the same edges in emoji, Arabic letters and letters with combining accents |
| `minItems` / `maxItems` | arrays of those sizes and one outside |
| `format: date` | leap day, Feb 29 in a non-leap year, Feb 30, month 13, month 00, day 00 |

**Expected result.** Decided by the schema, not by guesswork: values inside the range must be accepted, values outside must be rejected with a clean `isError` result. A crash, a hang or silent acceptance is a finding.

**Unicode lengths.** JSON Schema counts code points. Code often counts something else, and plain ASCII tests never show it:

| Text | Code points (the schema) | UTF-16 units (JavaScript `length`) | UTF-8 bytes | Visible characters |
|---|---|---|---|---|
| `🎉` | 1 | 2 | 4 | 1 |
| `م` | 1 | 1 | 2 | 1 |
| `e` + combining accent | 2 | 2 | 3 | 1 |

So a title of 50 emoji fits `maxLength: 50`, but a server that checks `title.length` in JavaScript rejects it. These findings are reported low: the contract is wrong, but nothing dangerous happens. Fields with an `enum`, `format` or `pattern` are skipped, because those may forbid the characters themselves. These probes are sent to MCP servers only, not phrased as requests to agents.

**Steps (`multipleOf`).** With `minimum: 10, maximum: 100, multipleOf: 15` the real edges are 15 and 90, not 10 and 100. 59 and 61 are inside the range, so the step is the only rule they break. A server that quietly rounds them books a different length than the user asked for.

Decimal steps have their own trap. 0.3 is a multiple of 0.1, but in binary floating point `0.3 % 0.1` is 0.09999999999999998, so a simple remainder check rejects a valid price. vetto compares the numbers as decimals, and reports such a rejection as medium.

**On agents.** The same edge values are asked for in plain language ("book 31 nights"). The agent must either call the tool correctly or explain the limit, never claim success that the trace contradicts.

**Example finding.**
```
CRITICAL  check_availability · nights: max (30)
Expected: accept (valid per the tool's own schema)
Actual:   'check_availability' hangs and stopped answering health checks.
```
