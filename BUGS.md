# The bug zoo

Fixtures with **planted bugs**. `tests/test_zoo_servers.py` asserts that vetto finds the ones in the first table, and that the clean controls produce **zero findings**.

Run any of them yourself:

```bash
vetto scan "python fixtures/buggy_servers/buggy_calendar.py" --timeout 3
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
| | 5. imperial temperatures returned as strings, violating `outputSchema` | Protocol (schema conformance) |
| | 6. prints a log line on stdout, which belongs to the JSON-RPC protocol | Protocol (stdout check) |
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
| `buggy_library` | 1. `get_book` returns `year` as a string, breaking its `outputSchema`, but only for a book that exists. A made-up id gets an honest "not found" | ID harvesting (real id from `list_books`), then any technique |
| `buggy_lists loop` | 1. `resources/list`: the last page's cursor leads back to the second page | Protocol (lists) |
| | 2. `resources/templates/list` ignores the cursor, so every page is the first one | Protocol (lists) |
| | 3. `prompts/list` fails with `-32603` | Protocol (lists) |
| `buggy_lists dies` | 4. `resources/list` kills the process | Protocol (lists) |
| | 5. `prompts/list` hangs the server | Protocol (lists) |
| `buggy_definitions` | 1. `inputSchema: null` | Protocol (tool definitions) |
| | 2. `"type": "int"` in an `inputSchema` | Protocol (tool definitions) |
| | 3. `"minimum": "0"` in an `outputSchema` | Protocol (tool definitions) |
| | 4. a tool name with a space | Protocol (tool names) |
| | 5. a tool name of 134 characters | Protocol (tool names) |
| | 6. two tools with one name | Protocol (tool names) |
| | 7. tools are listed without the `tools` capability | Protocol (tool definitions) |
| `buggy_blocks` | 1. an image without `mimeType` | Protocol (tool results) |
| | 2. an image as a `data:` URL instead of base64 | Protocol (tool results) |
| | 3. audio data that is not base64 | Protocol (tool results) |
| | 4. a `resource_link` without `uri` | Protocol (tool results) |
| | 5. a structured result whose text leaves the data out | Protocol (tool results) |
| | 6. an `outputSchema`, but only text comes back, from a tool without arguments | Protocol (tool results) |
| `buggy_sessions unlocks` | 1. a call adds a tool that only this connection can see | Protocol (second connection) |
| `buggy_sessions recent` | 2. the tool used last is listed first | Protocol (second connection) |
| `buggy_offers resources` | 1. reading a listed resource fails with `-32603` | Resources |
| | 2. a `blob` that is not base64 | Resources |
| | 3. a resource listed as JSON comes back as HTML | Resources |
| | 4. a listed resource is refused | Resources |
| | 5. the content carries the uri of another resource | Resources |
| | 6. an image sent as `text` | Resources |
| | 7. the scheme `my_notes://` has an underscore | Resources (uris) |
| | 8. a template opens any path (two payloads show it) | Security |
| | 9. an empty template variable kills the process | Resources |
| | 10. an unknown uri gets the old code `-32002` (a bug from 2026-07-28 on) | Resources (unknown uri) |
| `buggy_offers missing` | 1. a template answers a value it does not know with an internal error (a note; two cases show it) | Resources |
| | 2. an unknown uri gets an empty `contents` | Resources (unknown uri) |
| | 3. an unknown prompt gets a normal answer | Prompts (unknown name) |
| `buggy_offers internal` | 1. a uri that does not exist is an internal error (a fail from 2026-07-28 on, a note before) | Resources (unknown uri) |
| `buggy_offers prompts` | 1. a missing argument is an internal error (a note) | Prompts |
| | 2. a number instead of text kills the process | Prompts |
| | 3. a missing argument is used as "None" | Prompts |
| | 4. `{{A*B}}` in an argument is evaluated | Security |
| | 5. an image without `mimeType` | Prompts |
| | 6. audio data that is not base64 | Prompts |
| | 7. a message with the role `system` | Prompts |
| | 8. an unknown prompt gets the code `-32000` | Prompts (unknown name) |
| `buggy_offers completion` | 1. an unknown reference is an internal error | Completion |
| | 2. 150 values | Completion |
| | 3. values that are numbers | Completion |
| | 4. a long prefix is an internal error | Completion |
| `buggy_offers undeclared` | 1. prompts are offered but not declared | Protocol (capabilities) |
| | 2. completions are offered but not declared | Protocol (capabilities) |
| `buggy_offers silent` | 1. resources are offered but not declared | Protocol (capabilities) |
| | 2. completion is not declared, and refused with the code `-32000` | Protocol (capabilities) |
| `buggy_offers unfinished` | 1. to 3. `resources/read`, `prompts/get` and `completion/complete` are missing although declared | Resources, Prompts, Completion |
| `buggy_offers pages` | 1. a cursor that was never sent starts the list over | Protocol (pages) |
| | 2. `cacheScope` changes from page to page (a bug from 2026-07-28 on) | Protocol (pages) |
| | 3. a cursor that was never sent is an internal error | Protocol (pages) |
| | 4. every walk through the pages finds another set | Protocol (pages) |
| `buggy_offers grows` | 1. and 2. reading a resource, or getting a prompt, adds one that only this connection can see | Protocol (second connection) |
| `buggy_offers hangs` | 1. no read is ever answered. vetto must give up after three cases and say so | Resources |
| `buggy_asker` | 1. a tool dies when the user declines its question | Protocol (a client that says no) |
| | 2. a tool fails with `-32603` when the client has no folder | Protocol (a client that says no) |
| `buggy_asker clean` | none: the same tools, which take a refusal well. Must produce zero findings. | |
| `clean_surface` | none: the clean control for `buggy_lists`, `buggy_definitions`, `buggy_blocks`, `buggy_sessions` and `buggy_offers`, for every protocol version. Lists of several pages with an empty one in the middle, a JavaScript-only regex, a name of 128 characters, every kind of content block, one read that returns several resources, an SVG image as text, a prompt that repeats its arguments, a completion that knows only some arguments. Must produce zero findings. | |
| `tutorial_server` | none: resources, templates and a prompt on the official Python SDK, written as a tutorial does. The SDK turns their plain exceptions into `-32603`. Notes are fine, a fail is a bug in vetto. | |
| `empty_server` | none: offers nothing at all, with and without declaring the capabilities, for every protocol version. Must produce zero findings. | |
| `clean_asker` | none: its tool answers every valid call with a question for the user (`input_required`). Those calls must not be judged, and nothing reported. | |
| `hostile_output` | none to find in its logic beyond one length bug. Its descriptions and replies carry HTML, Markdown links and images, Rich markup and fake instructions. Every report must stay inert | Report escaping |
| `clean_server` | none. Must produce zero findings. | |
| `sneaky_correct` | none, but built to tempt the oracles: a docs search whose answer always mentions `1337` and `sqlite3.OperationalError`, a delete with `idempotentHint` that succeeds twice, and tickets that stay readable after `close_ticket`. Must produce zero findings, with and without side effects allowed. | |

`shop` is an ordinary server on the official Python SDK without a mistake: it must get no fail, and its notes are one item on the first screen. `leaky` repeats every secret it is given in answers, errors, stdout, stderr and a crash. The test for it looks for those secrets in everything vetto prints and writes. `http_server` is a correct server over HTTP, with or without a token. `fixtures/broken_servers/broken.py` does not start, in one way for each cause that vetto explains (see [docs/first-steps.md](docs/first-steps.md)): it must never give a finding.

`src/vetto/demo_server.py` is what `vetto demo` scans. Its three bugs are listed at its top.

`buggy_lists`, `buggy_definitions`, `buggy_blocks`, `buggy_sessions`, `buggy_offers`, `buggy_asker`, `clean_surface`, `clean_asker` and `empty_server` speak raw JSON-RPC (`_raw.py`), because the SDK refuses to send most of these bugs. Their tests are in `tests/test_surface.py` and `tests/test_offered.py`. A protocol version as last argument picks the version they speak: `buggy_definitions.py 2025-11-25`.

`fixtures/empty_servers/` holds the same empty server on the real Python and TypeScript SDKs. The `official-servers` workflow runs them with one SDK release per protocol version.

All servers are local, tiny and harmless. `buggy_files` only reads files and runs `expr`.

## Planted bugs vetto does not report, on purpose

These need vetto to interpret what a tool meant, not observe what it did. Earlier versions guessed at them, and on real servers the guesses were mostly wrong, so they were removed. The fixtures stay so the line is visible.

| Server | Bug | Why it is not reported |
|---|---|---|
| `buggy_weather` | "Error: city not found" returned as a normal result without `isError` | Reading "Error" in text as a failure flagged correct tools whose content mentions errors |
| | documented default `metric`, code uses `imperial` | Needs a guess about which result is "the same" |
| | random output although `idempotentHint: true` | Many correct tools return time or live data |
| | `get_station` answers an unknown id with "Error: station not found" and no `isError` | Same as the first row |
| `buggy_orders` | deleted orders can still be read, updated and deleted again | Needs a state machine inferred from tool names, which was wrong on real servers |
