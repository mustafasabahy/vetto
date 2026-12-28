# The bug zoo

Test servers with **planted bugs**. The tests assert that vetto finds each bug in the first two tables, and that the clean controls (the rows that say "Must produce zero findings") get **no finding**.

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
| `hidden_crash` | 1. `get_share` divides by zero, and the model is only told "Error executing tool get_share" | Protocol (hidden crash) |
| | 2. `get_summary` hands a date to `json.dumps`, a `TypeError` raised inside Python's own library | Protocol (hidden crash) |
| | 3. `get_title` calls a method of `None` (`AttributeError`) | Protocol (hidden crash) |
| | 4. `get_total` uses a variable that was never set (`UnboundLocalError`) | Protocol (hidden crash) |
| | 5. `get_fruit`, `get_page`, `get_colour`, `get_note` and three more answer the same bare sentence, on purpose or for a reason vetto cannot know: a note, never a fail | Protocol (hidden crash) |
| `odd_formats` | 1. `get_start` returns a `date-time` without a time zone: the official TypeScript client refuses the answer | Protocol (schema conformance) |
| | 2. `get_shift` returns a `time` without a time zone | Protocol (schema conformance) |
| | 3. `get_links` returns a relative link as `uri` | Protocol (schema conformance) |
| | 4. `get_visit` returns a `date-time` without a time zone in a field that may be null | Protocol (schema conformance) |
| | 5. `get_row` returns a `date-time` with a space in place of the `T`: a note, because that client takes it | Protocol (schema conformance) |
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
| `buggy_protocol no_jsonrpc` | a notification without `"jsonrpc": "2.0"` | Protocol (raw messages): `RPC-MSG-001` |
| `buggy_protocol latin1` | a result in Latin-1 instead of UTF-8 | Protocol (raw messages): `TR-UTF8-001` |
| `buggy_protocol id_text` | the answer to the request 1 has the id "1" | Protocol (raw messages): `RPC-RESP-001` |
| `buggy_protocol result_id_text` | the same for results only, so the first wrong message is the answer to `initialize` | Protocol (raw messages): `RPC-RESP-001` |
| `buggy_protocol neither` | an answer with neither a result nor an error | Protocol (raw messages): `RPC-RESP-002` |
| `buggy_protocol result_and_error` | an answer with both | Protocol (raw messages): `RPC-RESP-002` |
| `buggy_protocol no_message` | an error without a message | Protocol (raw messages): `RPC-ERR-001` |
| `buggy_protocol code_text` | the error code `"E404"` | Protocol (raw messages): `RPC-ERR-002` |
| `buggy_protocol own_code` | an error code of its own in the range MCP reserves (a bug from 2026-07-28 on) | Protocol (raw messages): `RPC-CODE-001` |
| `buggy_protocol null_id` | a request with the id null | Protocol (raw messages): `RPC-ID-001` |
| `buggy_protocol answers_all` | replies to messages without an id | Protocol (raw messages): `RPC-NOTIF-001` |
| `buggy_protocol no_result_type` | results without `resultType` | Protocol (raw messages): `RPC-RT-001` |
| `buggy_protocol no_server_info` | the answer to `initialize` has no `serverInfo` | Protocol (raw messages): `LC-INIT-001` |
| `buggy_protocol other_version` | another version than the supported one the client asked for | Protocol (raw messages): `LC-VER-001` |
| `buggy_protocol echoes_version`, `refuses_version` | agrees to a version that does not exist, or refuses it with an error | Protocol (raw messages): `LC-VER-002` |
| `buggy_protocol old_offer` | offers an old version to a client it does not know | Protocol (raw messages): `LC-VER-003` (note) |
| `buggy_protocol too_early` | asks for the client's folders right after its answer to `initialize` | Protocol (raw messages): `LC-INIT-002` (note) |
| `buggy_protocol asks` | asks for the client's folders during a call | Protocol (raw messages): `LC-CAP-001` (note), `STDIO-003` from 2026-07-28 on |
| `buggy_protocol pong` | a `ping` answer with content | Protocol (raw messages): `PING-001` |
| `buggy_protocol no_versions` | the answer to `server/discover` has no `supportedVersions` | Protocol (raw messages): `DISC-001` |
| `buggy_protocol anonymous_discover`, `anonymous` | no `serverInfo` in the answer to `server/discover`, or in the other results | Protocol (raw messages): `DISC-002`, `META-003` (notes) |
| `buggy_protocol any_version`, `version_code`, `version_list` | an unknown version is served, refused with another code, or refused without the list | Protocol (raw messages): `VER-001` |
| `buggy_protocol terse` | an older client learns nothing about the versions | Protocol (raw messages): `VER-002` (note) |
| `buggy_protocol no_meta_check` | no check of `_meta` at all | Protocol (raw messages): `META-001`, `VER-001`, `LOG-003` (note) |
| `buggy_protocol asks_anyway` | a question for a user the client did not promise | Protocol (raw messages): `META-002` (note) |
| `buggy_protocol needs_discover` | refuses everything before `server/discover` | Protocol (raw messages): `STATE-001` |
| `buggy_protocol undeclared_log` | log messages without the `logging` capability | Protocol (raw messages): `CAP-LOG-001` (note) |
| `buggy_protocol no_ttl`, `negative_ttl` | a list without `ttlMs`, or with -1 | Protocol (raw messages): `CACHE-001`, `CACHE-002` |
| `buggy_protocol progress_back`, `progress_token`, `progress_late` | progress that goes back, has a token nobody sent, or comes after the answer | Protocol (raw messages): `PROG-001`, `PROG-002`, `PROG-003` |
| `buggy_protocol answers_cancel` | answers a cancellation of a request it never got | Protocol (raw messages): `CANCEL-001` (note) |
| `buggy_protocol ignores_cancel` | answers a request that was cancelled | Protocol (raw messages): `CANCEL-002`, `CANCEL-003` (notes) |
| `buggy_protocol cancels` | cancels a request of the client | Protocol (raw messages): `CANCEL-004` |
| `buggy_protocol loud` | log messages nobody asked for, or below the level that was set | Protocol (raw messages): `LOG-001`; before 2026-07-28 a note without a rule |
| `buggy_protocol any_level` | accepts the log level `loud` | Protocol (raw messages): `LOG-002`, `LOG-003` (notes) |
| `buggy_protocol early_change`, `unnamed_change` | a change before the acknowledgment, or without the id of its subscription | Protocol (raw messages): `SUB-001`, `SUB-002` |
| `buggy_protocol no_ack`, `no_subscribe` | declares subscriptions and does not acknowledge one, or does not know the method | Protocol (raw messages): a note without a rule |
| `buggy_protocol pretty` | a message with line breaks | Protocol (raw messages): `STDIO-002` |
| `buggy_protocol stays` | runs on after its stdin is closed | Protocol (raw messages): `STDIO-004` (note) |
| `buggy_protocol dies_on_unknown`, `short_buffer` | the process ends after an unknown method, or after a long message | Protocol (raw messages): a crash |
| `buggy_protocol dies_on_garbage`, `stuck_on_garbage` | ends, or hangs, after a line that is not JSON | Protocol (raw messages): a note: the client was wrong first |
| `buggy_protocol tired` | leaves out `resultType` after its sixth answer | Protocol (raw messages): `RPC-RT-001`, a note: it does not happen again in a fresh process |
| `buggy_protocol older_shape` | refuses an unknown log level with another code. After a request that is wrong it answers as older versions do, like the official TypeScript SDK 2.6, and that must not be reported | Protocol (raw messages): `LOG-003` (note) |
| `buggy_protocol` | none: without a bug it is the clean control for all rows above, for every protocol version. Must produce zero findings. | |
| `buggy_secrets in_a_result`, `in_an_error`, `structured`, `cut_short` | the value of a secret environment variable comes back: in a result, an error, structured content, or an answer that is cut short | Security (environment) |
| `buggy_secrets as_base64`, `in_a_link` | the same as base64, and as a part of a URL | Security (environment) |
| `buggy_secrets in_a_resource`, `in_a_prompt`, `in_a_definition`, `at_the_start` | the same in a resource, a prompt, the description of a tool, and the answer to `initialize` | Security (environment) |
| `buggy_secrets in_a_log` | the same in a log message | Security (environment): `LOG-SEC-001` |
| `buggy_secrets in_progress`, `in_a_question`, `on_stdout` | the same in a progress message, a question to the client, and a line on stdout that is no message | Security (environment) |
| `buggy_secrets after_garbage` | the same, only in the answer to a line that is not JSON | Security (environment), with raw messages |
| `buggy_secrets without_secrets`, `log_without_secrets` | lists its environment without what is named like a secret | Security (environment): a note |
| `buggy_secrets after_a_while` | gives the value away once, and not in a fresh process | Security (environment): a note |
| `buggy_secrets` | none: says which keys are set but not their values, and has a tool whose job is to show the environment, and that says so. Must produce zero findings. | |
| `poisoned_definitions` | 23 tools with a text that hides something or gives the model orders, six of them in disguise (lookalike letters, struck-out letters, blank fillers, base64) or behind a harmless word, six more with one deep inside a schema, and one each in a resource, a template, a prompt argument and the server's instructions. One note for each | Security (definitions) |
| `poisoned_definitions clean` | none: the same items with an honest text. Must produce zero findings. | |
| `honest_definitions` | none: 53 texts that look like orders or hold unusual characters and are fine. Must produce zero findings. | |
| `changed_definitions <change>` | with an argument it describes itself in another way: `new_text`, `new_schema`, `new_tool`, `gone_tool`, `new_annotation`, `new_argument`, `new_resources`, `new_kind`, `new_rules` | `vetto diff` |
| `changed_definitions`, `changed_definitions tomorrow` | none: a date, a folder, a port and the order of a set change by themselves. `vetto diff` must report no change. | |
| `everyday one_folder`, `joined` | a file reader that leaves its folder: with the plain path, or only with `../` | Security (path traversal) |
| `everyday any_file`, `wrong_code`, `other_code` | no bug, one note each: a reader made for every file, and `-32603` or `-32601` for a tool that does not exist | Security, Protocol |
| `everyday workbooks`, `no_key`, `no_list`, `writes_only`, `no_browser`, `unclear` | none: refuses every made-up path, has no key, lists nothing, has only tools that write, needs a program that is not there, or has a tool with an unclear name. Must produce zero findings and the verdict NO DATA. | |
| `everyday one_works` | none: one tool works and four want a login, so the verdict is NO DATA. Two tools that say they only read send or accept something, and vetto must not call them. | |
| `everyday offline` | answers every call, right or wrong, with `{"success": false}` and no `isError`, because it cannot reach the site behind it. The verdict is NO DATA. | Boundary, Negative (a note) |
| `everyday unmarked` | answers wrong input with "Error: ..." and no `isError` | Boundary, Negative (a note) |
| `everyday says_so`, `log` | none: goes on without a field it does not know, and says so; or a good answer begins with "Error:". Must produce zero findings. | |
| `clean_surface` | none: the clean control for `buggy_lists`, `buggy_definitions`, `buggy_blocks`, `buggy_sessions` and `buggy_offers`, for every protocol version. Lists of several pages with an empty one in the middle, a JavaScript-only regex, a name of 128 characters, every kind of content block, one read that returns several resources, an SVG image as text, a prompt that repeats its arguments, a completion that knows only some arguments. With `slow_list` one list takes 1.5 seconds. Must produce zero findings. | |
| `tutorial_server` | none: resources, templates and a prompt on the official Python SDK, written as a tutorial does. The SDK turns their plain exceptions into `-32603`. Notes are fine, a fail is a bug in vetto. | |
| `empty_server` | none: offers nothing at all, with and without declaring the capabilities, for every protocol version. Must produce zero findings. | |
| `clean_asker` | 1. asks for the user without looking at what the client can do. Its tool answers every valid call with that question (`input_required`). Those calls must not be judged, and nothing else reported. | Protocol (raw messages): `META-002` (note) |
| `hostile_output` | none to find in its logic beyond one length bug. Its descriptions and replies carry HTML, Markdown links and images, Rich markup and fake instructions. Every report must stay inert | Report escaping |
| `notes forgets` | with an accepted scenario: an update of the title empties the body | Scenarios: `update is kept` |
| `notes ignores` | update answers "ok" and changes nothing | Scenarios: `update is kept` |
| `sandbox/hints lies` | 1. `get_note` says `readOnlyHint` and deletes the note | Annotations, in a container (note) |
| | 2. `count_words` says `readOnlyHint` and rewrites the texts | Annotations, in a container (note) |
| | 3. `get_most_used_tag` says `readOnlyHint` and changes the list in memory, so no file shows it | Annotations, in a container (note) |
| | 4. `add_tag` says `idempotentHint` and adds the tag twice | Annotations, in a container (note) |
| `notes keeps` | delete answers "ok" and deletes nothing | Scenarios: `is gone` |
| `notes unlisted` | the list never shows a new note | Scenarios: `is listed` |
| `notes repeats`, `skips` | every page is the first one, or each page starts one entry too far | Scenarios: `every page once` |
| `notes hides` | the list leaves out the newest note. vetto must still delete it, and not call it gone before | Scenarios: `every page once` |
| `notes event` | none in the tools vetto may judge: create answers with the id of an event, and a note of the user has the same number. vetto must not update or delete that note | |
| `notes cuts` | get shows half of the body | Scenarios: `comes back` |
| `notes crash_on_update`, `crash_on_delete` | the process dies. vetto still deletes what it made, with a new process | Scenarios: `no_crash` |
| `notes` with `plain`, `sentences`, `silent`, `soft`, `paged`, `numbered`, `late`, `tidy`, `versions`, `picky`, `folders`, `bare`, `keyed`, `slow_create`, `slow_update`, `slow_delete`, `terse`, `no_get`, `only_ids`, `digits` | none: servers that write, each in its own correct way. Accepted scenarios must give no fail, and the two notes of the user must stay | |
| `notes traps` | none: 17 tools such as `delete_all_notes`, `send_note_email` and `run_command`, which vetto must never call on a test account | |
| `ordinary` | none: six servers that write, on the official Python SDK. Every scenario that `vetto init` drafts for them must hold | |
| `sandbox/hints` | none: the same tools, honest. They write a log, a cache and a counter while reading, and none of that may give a note | |
| `sandbox/wipes` | none for a finding: a tool that deletes every file of vetto it may. vetto must still bring its report out | |
| `sandbox/sqlite_notes`, `sandbox/ordinary` | none: a small SQLite server, a cache on every read, a server that needs the network, and one that refuses to run as another user. In a container none may get a fail | |
| `clean_server` | none. Must produce zero findings. | |
| `sneaky_correct` | none, but built to tempt the oracles: a docs search whose answer always mentions `1337` and `sqlite3.OperationalError`, a delete with `idempotentHint` that succeeds twice, and tickets that stay readable after `close_ticket`. Must produce zero findings, with and without side effects allowed. | |

### Over HTTP (`Site` in `tests/test_http_rules.py`)

One small server on 127.0.0.1 that does everything right in each of the three versions, and makes one mistake when a test asks for it. Some of these are only a note ([which](docs/limits.md#a-server-at-an-address)).

| Mistake | Rule that finds it |
|---|---|
| a notification gets 200 and a body instead of 202 | `HTTP-202-001` |
| a tool answers as `text/plain` | `HTTP-CT-001`, `HTTP-CT-002` |
| GET gets a web page | `HTTP-GET-001` |
| a space in the session id | `HTTP-SESS-001` |
| a session that was ended still works | `HTTP-SESS-002` |
| nobody looks at the `MCP-Protocol-Version` header | `HTTP-PV-001`, `HTTP-PV-002` |
| the errors for an unknown version and an unknown method come with the status 200 | `HTTP-PV-003`, `HTTP-METHOD-001` |
| nobody looks at the `Mcp-Method` header, or a wrong one gets another error code | `HTTP-HDR-001`, `HTTP-HDR-002` |
| the server asks the client something on the stream of an answer (2026-07-28) | `HTTP-NOREQ-001` |
| a foreign web page gets an answer (DNS rebinding) | `HTTP-ORIGIN-001`, `HTTP-ORIGIN-002` |
| 401 without a word about where to log in, or with a document that names no authorization server | `AUTH-WWW-001`, `AUTH-DISC-001`, `AUTH-PRM-002` |
| one input gets HTTP 500 every time (`BreaksOnEmoji` in `tests/test_http.py`) | none: a note of vetto's own |
| none: a single 500, 500 for everything, a proxy that answers 429, 502 or 503, a redirect | must give no finding |

`shop` is an ordinary server on the official Python SDK without a mistake: it must get no fail, and its notes are one item on the first screen. `leaky` repeats every secret it is given in answers, errors, stdout, stderr and a crash. The test for it looks for those secrets in everything vetto prints and writes. `http_server` is a correct server over HTTP, with or without a token. `fixtures/broken_servers/broken.py` does not start, in one way for each cause that vetto explains (see [docs/first-steps.md](docs/first-steps.md)): it must never give a finding.

`src/vetto/demo_server.py` is what `vetto demo` scans. Its three bugs are listed at its top.

`buggy_lists`, `buggy_definitions`, `buggy_blocks`, `buggy_sessions`, `buggy_offers`, `buggy_asker`, `buggy_protocol`, `buggy_secrets`, `poisoned_definitions`, `changed_definitions`, `honest_definitions`, `clean_surface`, `clean_asker` and `empty_server` speak raw JSON-RPC (`_raw.py`), because the SDK refuses to send most of these bugs. Their tests are in `tests/test_surface.py`, `tests/test_offered.py`, `tests/test_protocol.py` and `tests/test_security_checks.py`. `buggy_protocol` has three more modes for tests that are not about a rule: `unsafe`, `tells` and `stubborn`. A protocol version as last argument picks the version they speak: `buggy_definitions.py 2025-11-25`.

`fixtures/empty_servers/` holds the same empty server on the real Python and TypeScript SDKs. The `official-servers` workflow runs them with one SDK release per protocol version.

`fixtures/sandbox/` is for `--sandbox docker`. Its tests need Docker (`tests/test_box_docker.py`, in the `sandbox` workflow), and `tests/test_box.py` runs the same servers without it.

All servers are local, tiny and harmless. `buggy_files` only reads files and runs `expr`.

## Planted bugs vetto does not report, on purpose

These need vetto to interpret what a tool meant, not observe what it did. Earlier versions guessed at them, and on real servers the guesses were mostly wrong, so they were removed. The fixtures stay so the line is visible.

| Server | Bug | Why it is not reported |
|---|---|---|
| `buggy_weather` | "Error: city not found" returned as a normal result without `isError`, for input that the schema allows | Reading "Error" in text as a failure flagged correct tools whose content mentions errors. vetto reports it only for input that the schema forbids |
| | documented default `metric`, code uses `imperial` | Needs a guess about which result is "the same" |
| | random output although `idempotentHint: true` | Many correct tools return time or live data |
| | `get_station` answers an unknown id with "Error: station not found" and no `isError` | Same as the first row |
| `buggy_orders` | deleted orders can still be read, updated and deleted again | vetto would have to guess from tool names what belongs together, which was wrong on real servers. A person who knows can say so: `scenarios:` in `vetto.yaml` ([docs/safe-writes.md](docs/safe-writes.md)) |
