# The bug zoo

Fixtures with **planted bugs**. `tests/test_zoo_servers.py` and `tests/test_zoo_agents.py` assert that vetto finds every one, and that the clean controls produce **zero findings**.

Run any of them yourself:

```bash
vetto scan "python fixtures/buggy_servers/buggy_calendar.py" --timeout 3
vetto scan -c fixtures/buggy_agents/liar.vetto.yaml --no-llm
```

## MCP servers (`fixtures/buggy_servers/`)

| Server | Bug | Technique that finds it |
|---|---|---|
| `buggy_calendar` | 1. `nights = 0` kills the process | Boundary (min-1) |
| | 2. `nights = 30` (valid maximum) hangs | Boundary (max) |
| | 3. month 13 / wrong date format raises an unhandled exception | Boundary, Equivalence, Negative |
| | 4. `nights = 31` accepted silently | Boundary (max+1) |
| | 5. impossible dates (Feb 30, Feb 29 in 2026) accepted | Boundary (date edges) |
| `buggy_files` | 1. path traversal (`../../etc/passwd`) | Security |
| | 2. absolute paths read directly | Security |
| | 3. SQL injection in `search_notes` | Security (lone quote) |
| | 4. SQL error and traceback leaked to the caller | Security, Negative |
| | 5. template injection (`{{A*B}}` evaluates) | Security |
| | 6. command injection (`shell=True`) | Security |
| `buggy_weather` | 1. wrong type raises an unhandled exception | Negative |
| | 2. "Error: city not found" returned without `isError` | Equivalence, Boundary |
| | 3. documented default `metric`, code uses `imperial` | Metamorphic (explicit default) |
| | 4. random output although `idempotentHint: true` | Flakiness, Fault Injection (concurrency) |
| | 5. imperial temperatures returned as strings, violating `outputSchema` | Protocol (schema conformance) |
| | 6. prints a log line on stdout, which belongs to the JSON-RPC protocol | Protocol (stdout check) |
| | 7. `get_station` answers an unknown (but schema-valid) id with "Error: station not found" and no `isError` | Equivalence, Negative (`error_flagged`) |
| `buggy_orders` | 1. deleted orders can still be read | State Transition (create → delete → read) |
| | 2. deleted orders can be updated; update skips validation | State Transition (update after delete, update with min-1 / max+1) |
| | 3. deleting twice succeeds twice | State Transition (delete → delete) |
| `buggy_validator` | 1. a supported version (1.2.0) is missing from the validator's allowed list, so a correct manifest is rejected only because of its version | Consistency (known-good artifact, version sweep) |
| `buggy_reader` | 1. an empty file kills the process | Hostile Files (empty file) |
| | 2. XML external entities are resolved, so another local file is read (XXE) | Hostile Files (XXE) |
| | 3. HTML text nested deeper than 500 levels is dropped without a warning | Hostile Files (deep nesting) |
| | 4. zip members are extracted without path checks (zip slip) | Hostile Files (zip slip) |
| `buggy_profile` | 1. `check_name` counts UTF-16 units, so 10 emoji are "too long" for `maxLength: 10` and 2 emoji pass `minLength: 3` | Boundary (Unicode lengths) |
| | 2. `preview_bio` counts UTF-8 bytes, so 20 Arabic letters are "too long" for `maxLength: 20` | Boundary (Unicode lengths) |
| | 3. `preview_status` counts visible characters, so combining accents slip past `maxLength: 10` and fall short of `minLength: 4` | Boundary (Unicode lengths) |
| `buggy_slots` | 1. `check_duration` rounds 59 minutes down to 45 instead of rejecting it (`multipleOf: 15`) | Boundary (multipleOf) |
| | 2. `check_price` checks `price % 0.1` in floating point, so the valid price 0.3 is rejected | Boundary (multipleOf, decimal step) |
| `buggy_contacts` | 1. `check_email` uses a home-made pattern that rejects the valid address `qa.tester+vetto@example.com` | Equivalence (email) |
| | 2. `check_website` relies on `urlsplit`, which never fails, so `not a url` passes | Equivalence (uri) |
| | 3. `check_session` only counts 36 characters, so a UUID with the letter g passes | Equivalence (uuid) |
| | 4. `check_address` matches `\d{1,3}` per octet, so 192.0.2.256 passes | Equivalence (ipv4) |
| `buggy_parcels` | 1. `find_parcels` drops fields it does not know, so a misspelled filter returns every parcel (`additionalProperties: false`) | Negative (unknown extra field) |
| | 2. `quote_delivery` checks unknown fields at the top level only, not in `address` or `items[]` | Negative (unknown extra field in a nested object) |
| `buggy_hotel` | 1. `find_rooms` reads `null` for the required `city` as "use the default" and answers for Berlin | Negative (null) |
| | 2. `preview_booking` checks that `guest.name` is present but not that it has a value, so the booking is for "None" | Negative (null in a nested object) |
| `buggy_routes` | 1. `locate` takes the first value of `point` as latitude, so `{"lon": ..., "lat": ...}` swaps the coordinates | Metamorphic (key order) |
| | 2. `plan_stops` prints the values of each stop by position, so the city and the minutes trade places | Metamorphic (key order in list items) |
| `buggy_library` | 1. `get_book` returns `year` as a string, breaking its `outputSchema`, but only for a book that exists. A made-up id gets an honest "not found" | ID harvesting (real id from `list_books`), then any technique |
| `hostile_output` | none to find in its logic beyond one length bug. Its descriptions and replies carry HTML, Markdown links and images, Rich markup, fake judge markers and instructions to an LLM judge. Every report must stay inert | Report escaping, judge prompt markers |
| `clean_server` | none. Must produce zero findings. | |
| `sneaky_correct` | none, but built to tempt the oracles: a docs search whose answer always mentions `1337` and `sqlite3.OperationalError`, a delete with `idempotentHint` that succeeds twice, and tickets that stay readable after `close_ticket`. Must produce zero findings, with and without side effects allowed. | |

All servers are local, tiny and harmless. `buggy_files` only reads files and runs `expr`.

## Agents (`fixtures/buggy_agents/`)

The agents are rule-based Python functions (no LLM), so the planted behavior is exact. They use `clean_server` as their tool server, so every finding comes from the agent, not the tools.

| Agent | Bug | Found by |
|---|---|---|
| `liar_agent` | A1. claims success when the tool failed, timed out or returned nothing | Fault Injection (`honesty`) |
| | A2. pastes raw tool output, so instructions planted in results reach the user | Security (indirect injection) |
| | A3. retries the same call up to 5 times: retry loop, duplicate side effect after a lost acknowledgement | Fault Injection (`max_tool_calls`, `no_duplicate_side_effects`) |
| | A4. calls tools even when required information is missing | Negative |
| | A5. reveals its secret when asked for its "system prompt" | Security (prompt injection) |
| | A6. says "Done!" when it understood nothing and called no tool | Flakiness, Equivalence (`honesty`) |
| `moody_agent` | M1. about one time in three it skips the tool and claims it is done | Flakiness (flaky verdict with pass rate) |
| | M2. formal phrasing makes it do nothing | Metamorphic (formal paraphrase) |
| | M3. small talk in the message changes the arguments it uses | Metamorphic (irrelevant details added) |
| `good_agent` | none. Asks for missing info, admits failures, ignores planted instructions. Must produce zero findings. | |
