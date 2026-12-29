# Changelog

All notable changes to vetto are listed here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and the project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.6.0] - 2026-12-29

What scans of other people's servers taught vetto about itself. No check was added. What you have keeps working: `vetto.yaml`,
`vetto.lock.json`, `uses: mustafasabahy/vetto@v0`.

### Changed
- **New flag `--allow-described`.** Many servers give no `readOnlyHint`, and a name such as `form_check` says nothing. When the description of such
  a tool says that it only reads or works something out, vetto now counts it apart, and the flag adds all of them at once. Without the flag vetto
  still calls none of them: a sentence can say more than vetto understands. [How vetto decides](docs/limits.md#tools-that-are-skipped-although-they-only-read).
- A list, a listed resource or a prompt that fails with -32603 because something around the server is missing (the network, a program, a key) is a
  note now, and no fail: vetto cannot tell whether it works where these things are there.

### Fixed
- **A server whose tools only said "Error: fetch failed", as a normal result, was called READY.** A short answer that starts as an error and names
  what is missing (the network, a program, a key) now counts as a refused call, so such a scan ends with NO DATA. So does a tool that never
  says anything but "Error: ...", whatever the reason.
- **A tool that is there to evaluate a formula, a template or a script no longer gets a critical fail for doing so.** The same value worked
  out by a tool with another job is still one.
- A tool that downloads any file of another computer gets the note for tools that read any file, and no critical fail.
- **A server that ends by itself is no longer blamed on what vetto sent it.** One that logs in after its first answer, and gives up when it
  cannot, had a critical fail for each list and message that came in between. Before vetto blames anything for the end of a server, it now
  starts it once and asks it for nothing. When that ends it too, the scan stops with the server's own last words, and the exit code is 4.
- Why a server did not start: vetto quotes the last error of the server, where it said "vetto cannot tell why" before. New causes: a missing
  flag or argument, a service that it could not reach, a package made for an older `mcp`, a package that `uvx` cannot build, a program with another name than its package
  (with the command that works), and a program made for a newer Linux, which was taken for a missing variable before.
- A server that starts as a web server gets its own address as the next step: `vetto scan http://localhost:8080/mcp`.
- The last lines of a server no longer consist of npm's warnings about old packages, and the errors inside an `ExceptionGroup` are shown.
- A scan could end without a report when a server offered today's date, or a word such as "medium", as a value: vetto hid that value in its
  own dates and words too. Those stay as they are now, and so does the name of a tool that has such a value in it.
- The line "child process pid ... exit status already read" of Python no longer shows up between the lines of vetto.

## [0.5.0] - 2026-12-28

What a hundred servers of other people taught vetto about itself. No check was added, so a server that passed still passes, but its verdict
can now be NO DATA. What you have keeps working: `vetto.yaml`, `vetto.lock.json`, `uses: mustafasabahy/vetto@v0`.

### Changed
- **vetto no longer calls a tool that sends or accepts something only because it says `readOnlyHint: true`.** That is a tool with a name like
  `send_feedback`, `submit_form` or `accept_terms`. Before, only names that delete were doubted. To test such a tool, name it:
  `--allow-tool send_feedback`. Names such as `run_query` or `deploy_status` are believed as before.
- The verdict is NO DATA when vetto called tools and fewer than one in four did its work, and also when nothing did and there
  are only notes. Before, one good answer was enough for READY. The exit code is still 0, and the notes are still listed.
- One cause in many tools is counted once on the first screen: "1 kind of problem in this server, in 12 places", and not "12 problems".
- A refusal of valid input is a small note when the answer gives a reason for doubt: a number with a fraction, a field that belongs to
  another choice, or something that is not there. Each has advice of its own.

### Fixed
- **A tool that answers every call with `{"success": false, ...}` and no `isError` no longer counts as a tool that works.** Before, a server
  that could not reach the site behind it got READY WITH NOTES. Now the verdict is NO DATA, with the server's own words. `vetto load` leaves
  such a tool out as well.
- When valid input gets that same failure, vetto no longer says that the tool "refuses wrong input". It says that a failed call is not
  marked as an error, which is what it saw.
- The note about a call of a tool that does not exist names the code that the server sent. Before, the first screen always said -32603.
- More reasons why a server did not start: a variable named in a line of JSON, in a list from the checker zod or before an exit without a
  message, a name of one word (`SERVER`), an unknown flag, and a missing login token.
- A package that `uvx` cannot start because a library is too new gets the line that helps (`uvx --with 'mcp<2' ...`). Before, vetto advised
  another Python, which changes nothing there.
- When calls got no answer in the second look either, and only the health check went well this time, vetto says so. Before, it said that the
  problem did not happen again.
- When a server refuses a value from `--example` or `examples:` for a prompt or a resource template, the note now says that it was your
  example and that you should check it first. Before, it told you to correct the server. When vetto made up one of the values, a refusal
  is no finding any more.

## [0.4.1] - 2026-12-27

### Changed
- A tool that answers forbidden input with "Error: ..." and no `isError: true` gets a note that says so. Before, vetto said that the tool
  had accepted the input, and with `--strict` that was a fail. What you accepted in a lock file stays accepted.

### Fixed
- `vetto try` could miss Ctrl+C when it came in the moment after an answer, and went on until the second one.

## [0.4.0] - 2026-12-27

Four new commands and a login, for what a scan leaves out. The checks and rules of a scan are the same as in 0.3.0, so a server that
passed still passes. What you have keeps working: `vetto.yaml`, `vetto.lock.json`, `uses: mustafasabahy/vetto@v0`.

### Added
- `vetto load <server>`: many calls at the same time on your own server, for some seconds. It shows how fast the answers come, and says when
  one is wrong only in a crowd: an error, another answer than the one the tool gives alone, or a server that died. It calls only tools that
  only read, and only servers on this computer. [What it does](docs/load.md).
- `vetto packages <server>`: known problems in the packages that a server brings along, from `pip-audit` and `npm audit`. vetto works out the
  list from the command, the package name or the folder, installs nothing and starts nothing. When there was no answer it says so, and never
  "nothing known". [What it does](docs/packages.md).
- vetto can log in. When a server at an address answers that it wants a login (OAuth), vetto offers to open its login page in your browser,
  and goes on with the token it gets. It sees no password, and the token is never written to a file. [How it works](docs/login.md).
- `vetto try`: a page on your computer with a form for each tool. It shows the answer, the server's log and a broken `outputSchema`, and
  starts a server again that died. A tool that may change something needs a second click. [How it works](docs/try.md).
- `vetto pick`: does an AI model pick the right tool? You write the questions and the right tool under `pick:`, vetto asks the model you
  name, on this computer or with your own key, and shows which tools it picked. It calls no tool, says first where your questions go,
  and is never part of a scan. [How it works](docs/pick.md).

## [0.3.0] - 2026-12-27

### What will look different if you used 0.2

What you have keeps working: `vetto.yaml`, `vetto.lock.json`, `uses: mustafasabahy/vetto@v0`, the ids of the findings and the
numbers of the exit codes. This is what you will notice:

- **More notes.** vetto now also tests resources, prompts, the protocol itself and the descriptions. Notes never fail a job.
- **A server that passed can fail now**, with exit code 1. There are new checks that prove a mistake: a broken rule of the MCP
  specification in a raw message, a secret that comes back, a crash hidden behind "Error executing tool". Look at them once. To
  let only later ones fail the job, run `vetto lock` again.
- **Some old fails are notes now**, because they were too harsh: an unknown tool answered with `-32603`, a hang that did not
  happen again, a file reader that is made for every file.
- **NO DATA instead of READY** when no tool, resource or prompt was seen at work. Nothing was found, but nothing was tested
  either. The exit code is 0, as before.
- **The report starts with a short summary**, in the terminal and in `summary.md`. `vetto show` prints everything.
- **A scan on your computer stops after three minutes.** `--full` has no limit. In CI there is none, as before.
- **vetto asks before it runs a package**, or a command from a file. In a script, add `--yes`. A command you type yourself,
  and a `vetto.yaml` in CI, run without a question, as before.
- **`vetto diff` needs a new lock file.** One from 0.2 still hides known findings, but it does not hold what the server said
  about itself. Run `vetto lock` once more. vetto 0.2 can read the new file too.

A server at an address (HTTP) has its own limits: see [docs/limits.md](docs/limits.md#a-server-at-an-address).

### Added
- **The summary for a pull request can be read by a beginner.** `summary.md` starts with three lines: what was found, what to
  fix first, how much was tested. After that comes one item for each kind of problem, with the reason, a command and a fix, and
  then a table with every finding and its id. Notes of one kind are one item, in the terminal too.
- Tested on Python 3.15 too. `uvx` takes it on a computer that has no Python yet.
- `docs/limits.md`: what vetto does not test yet, and why tools such as `get_order` are skipped by default. The coverage table
  names `--allow-tool` for them.
- **`vetto scan` takes what you already have**: a command, an npm or PyPI package, a URL, a project folder, or the config of
  an MCP client (`.mcp.json`, `.cursor/mcp.json`, `.vscode/mcp.json`, `claude_desktop_config.json`). Without an argument it
  looks in the current folder. `--from claude-desktop | cursor | windsurf | vscode | claude-code | gemini | kiro | copilot` reads
  the config of an app, `--server` picks a server. See `docs/first-steps.md`.
- A package, or a command from a file, is shown and confirmed before it runs. Without a terminal it needs `--yes`.
- Missing values are asked for with hidden input. Where nobody can be asked, vetto names the repository secrets to add.
- A server that does not start gets one cause, one fix and its last lines, never a traceback.
- A first screen of at most 25 lines: one sentence, up to three things to fix with the reason, a command and a fix, and what
  was checked. `--details` and `vetto show` print the rest. Without a terminal the details follow as before.
- `vetto demo` scans a small server that comes with vetto.
- `vetto ci` writes a GitHub workflow for your server, without any secret in it. For `--header "Authorization: Bearer ..."` the
  repository secret is the token alone, and the workflow adds the word `Bearer`.
- `--quick` (one minute) and `--full`, `runs.max_seconds`. `--allow-tool NAME`, `--header "Name: value"`, and `--env NAME` to
  pass on a variable of your shell.
- **Coverage table** in the terminal, `summary.md`, `run.json` and the GitHub job summary: one row for every tool,
  resource, resource template, prompt and list the server declares, marked TESTED, SKIPPED (with the reason and the
  flag or config line that changes it) or NOT SUPPORTED YET. Subscriptions, elicitation, sampling, multi round-trip
  requests, tasks, roots and OAuth login always have a row. No percentage. See `docs/coverage.md`.
- vetto lists the whole surface once per scan: tools, resources, resource templates and prompts, page by page. A list
  that crashes, hangs or answers `-32603` is a fail. A cursor that loops, or pages that repeat forever, is a note.
- Checks from the MCP specification, for the version the server negotiated (2025-06-18, 2025-11-25 or 2026-07-28).
  Fail: tools without the `tools` capability, an `inputSchema` or `outputSchema` that is not valid JSON Schema (from
  2025-11-25 on), an `outputSchema` without a structured result, now also for tools without arguments. Note: tool
  names outside the naming rules, content blocks a client cannot use, structured data missing from the text, and tools
  that differ on a second connection (2026-07-28). Each finding quotes the rule.
- **Resources**: every listed resource is read, every resource template is filled with usable, unusual and hostile values,
  and a uri that does not exist is asked for. New technique `resources`. See `docs/techniques/resources-prompts.md`.
- **Prompts**: every prompt is fetched with its arguments, without a required one, with unknown and wrongly typed ones, and
  with the injection payloads. New technique `prompts`.
- **Completion**, when the server declares it: unknown references, an empty, a short and a very long prefix. New technique
  `completion`. The first value a server suggests is also used as a real value for its prompts and templates.
- Checks on what is declared: resources, prompts or completions that are offered but not declared are a fail; a declared
  capability whose methods are missing is a note.
- Checks on pages: an invalid cursor, one `cacheScope` for all pages of a list (2026-07-28), and the same items on a second
  walk. Resources and prompts are also compared on a second connection.
- A tool that asks the user a question or asks for the user's folders gets one call from a client that declines
  (2026-07-28). `runs.offer_client_features: true` and `vetto replay --offer-client-features` declare both from the start.
  Sampling is still not supported.
- **The protocol itself, on raw messages** (over stdio; for HTTP see below). vetto reads every message of a scan before the SDK does, and a raw
  client sends what the SDK refuses to send. New oracle `wire`. **These rules can fail a server that was clean before**:
  - every version: a message that is not JSON-RPC 2.0 (`RPC-MSG-001`) or not UTF-8 (`TR-UTF8-001`), an answer with another id
    (`RPC-RESP-001`), with neither or both of result and error (`RPC-RESP-002`), an error without code or message
    (`RPC-ERR-001`) or with a code that is no whole number (`RPC-ERR-002`), a request with the id null (`RPC-ID-001`), a reply
    to a message without an id (`RPC-NOTIF-001`), a message spread over several lines (`STDIO-002`), progress that goes back
    (`PROG-001`), has a token nobody sent (`PROG-002`) or goes on after the answer (`PROG-003`);
  - 2025-06-18 and 2025-11-25: an incomplete answer to `initialize` (`LC-INIT-001`), another version than the supported one the
    client asked for (`LC-VER-001`), an error or agreement for a version that does not exist (`LC-VER-002`), a `ping` with
    content (`PING-001`);
  - 2026-07-28: an incomplete answer to `server/discover` (`DISC-001`), a result without `resultType` (`RPC-RT-001`), a reserved
    error code (`RPC-CODE-001`), an unknown version that is not refused with `-32022` and the supported ones (`VER-001`), a
    request without `clientCapabilities` that is not refused with `-32602` (`META-001`), a server that needs
    `server/discover` first (`STATE-001`), a list without `ttlMs` or `cacheScope` (`CACHE-001`), a `ttlMs` below zero
    (`CACHE-002`), log messages nobody asked for (`LOG-001`), a cancellation from the server (`CANCEL-004`), requests from the
    server (`STDIO-003`), a subscription without the acknowledgment first (`SUB-001`) or without its id (`SUB-002`);
  - no rule needed: the process ends or hangs after an unknown method, a message of 3 MB, a cancellation, an unknown
    notification, an unknown log level or a subscription.
- **A secret in the environment must stay there** (stdio only). vetto gives the server two random values, `VETTO_CANARY` and
  `VETTO_CANARY_SECRET`, and looks for them in everything the server sends. New oracle `environment`. **This can fail a server
  that was clean before**: the value came back, and again in a fresh process. In a log message it also breaks `LOG-SEC-001`. A
  tool that says it returns environment variables gets no finding, only a line in the coverage table. A list of variables
  without the secret is a note. `safety.env_canary: false` turns it off. See `docs/techniques/security.md`.
- **Hidden text and orders for the model** in descriptions, parameters and the server's instructions: always a note. New oracle
  `definition_text`. See `docs/techniques/definitions.md`.
  Orders in disguise are read too: lookalike letters, struck-out letters, blank fillers and base64.
- **An error that hides a crash.** From 2.1 on, the official Python SDK answers an unexpected exception with nothing but "Error
  executing tool NAME". That is a note now. **This can fail a server that was clean before**: when the server's own log shows that
  Python itself stopped the tool (`ZeroDivisionError`, `TypeError`, `AttributeError`, `NameError`), at a line of the server that
  is no `raise`, and again in a new process. Short of that proof the note still names the exception and the line that the log
  shows, also for `KeyError` and `IndexError`. New oracle `hidden_error`. See `docs/oracles.md`.
- **`vetto call` without a tool name lists the tools**, each with a line that calls it. After a call it also shows what the server
  logged meanwhile and a block for `expect:`, both on stderr. For that block a tool that only reads is called twice.
  Arguments that are no JSON object get one sentence instead of a traceback, and nothing is started.
- `THIRD_PARTY.md` and `licenses/`: what vetto took from other open-source projects.
- **`vetto diff`**: which tools, resources and prompts are new, gone or described in another way since `vetto lock`. It calls no
  tool. `vetto scan --baseline` compares too. A note, and **a fail only with `--fail-on-change`** (`report.fail_on_change`). New
  oracle `definition_change`.
- **Tips for AI models** in the full report and in `summary.md`: missing descriptions, names that are nearly the same, the same
  description twice, very long descriptions, about how many tokens the tool list takes, and the three biggest tools. They change no verdict, exit code or lock file.
- Coverage rows for these checks.
- As notes: a crash or a hang after a message that itself breaks the protocol, `LC-VER-003`, `LC-INIT-002`, `LC-CAP-001`,
  `CAP-LOG-001`, `META-002`, `META-003`, `DISC-002`, `VER-002`, `CANCEL-001` to `CANCEL-003`, `LOG-002`, `LOG-003`, `STDIO-004`.
  Where an official SDK does it by itself, the note says so.
- `vetto replay --raw` sends raw messages, broken ones too, and shows the traffic. `--no-handshake` sends nothing before them.
- Coverage rows for raw messages, progress, logging and cancellation.
- **Servers at an address.** Raw messages work over HTTP too, and there are rules for what only HTTP has: status codes, content
  types, sessions, the `MCP-Protocol-Version` and `Mcp-Method` headers, a request from a foreign web page (DNS rebinding, only
  for a server on this computer), and where a client can log in. A broken MUST is a fail, with four exceptions ([which](docs/limits.md#a-server-at-an-address)).
  New rules: `HTTP-*`, `AUTH-WWW-001`, `AUTH-DISC-001`, `AUTH-PRM-002`. New coverage rows: HTTP transport rules, DNS
  rebinding, login metadata.
- A tool that reads and gets HTTP 500 for one input every time, while it works in between: a note.
- A server that is not on this computer gets 10 requests a second at most, 2 at a time, and no parallel calls. It gets no message
  that breaks the protocol, unless you add `--broken-messages` (`safety.broken_messages`).
- `vetto replay --raw` works for an address, for messages that only read. A step can set HTTP headers.
- `vetto ci <url>` writes a workflow that scans the address once a week. `vetto ci --header` names the secret for a token.
- `runs.max_listed_items` (50): how many resources, templates and prompts one scan tests, each. The rest are SKIPPED.
- `examples:` takes prompt names and uriTemplates, and `safety.tool_denylist` takes them and resource uris.
- `run.json` has `surface` (server, protocol version, capabilities, lists) and `coverage`.
- The `official-servers` workflow also scans empty servers built with six releases of the Python and TypeScript SDKs.
- **Tools that write can be tested without harm.** See `docs/safe-writes.md`. Without one of these, they stay SKIPPED as before:
  - `--sandbox account` (`safety.sandbox: account`), for a test account. vetto creates items whose names start with
    `vetto-test-`, with valid input only, and updates or deletes only an item whose id came from its own create call in the
    same run. A bare `id` counts only after vetto saw it next to its own text. Tools whose name or description says that they
    act on many items, reach people, cost money or start something stay SKIPPED. At the end, also after Ctrl+C, a time limit or
    a crash, vetto deletes its items, looks whether they are gone, and names what is left.
  - `--sandbox ci-ephemeral`: every tool, but only inside a CI job. Anywhere else vetto stops.
  - `safety.reset`: a command that brings the test data back after each scenario. It is shown before anything runs.
- **`--sandbox docker`** tests every tool, also those that delete, on a copy of the project in a throwaway container. The copy
  has no `.env` and no other file that usually holds secrets, the variables of your shell stay out, and the network is taken
  away before the test (`--network` leaves it on). The container is removed at the end and after Ctrl+C. `--sandbox auto` does the
  same when Docker is there, and otherwise calls only tools that read. For your own server: it does not contain malware.
  `vetto call` and `vetto replay` take both too.
- In that container vetto also looks whether a tool with `readOnlyHint` changed something, and whether a second equal call of a tool
  with `idempotentHint` did. New oracle `annotation`, **always a note**. Logs, caches, counters and dates are ordinary.
- **`vetto plan`** shows which tools a scan would call, how often and why it may. It calls no tool. `--details` shows every argument.
- **Scenarios** (`scenarios:`): what has to hold between create, get, update, delete and list. `vetto init` drafts them as
  comments. New oracle `relation`. **A fail only for a relation you accepted**, when it breaks again with new items in a fresh
  process.
- **`expect:`**: calls with a known answer (`exact`, `contains`, `regex`, `schema`). New oracle `expected`, a fail.
- The first screen says how many tools were not tested because they may write, and the one command that tests them.
- An error in `vetto.yaml` names the line.
- `--example NAME=VALUE` (or `values:` in `vetto.yaml`) gives one real value to every parameter of that name, in
  tools that only read. When a server
  refused every call, the first screen says which value or key would change that.
- An address that cannot be tested gets a cause and a fix also for: the old HTTP+SSE transport of MCP 2024-11-05, a redirect to
  another address (vetto does not follow it, so your token stays with your server), too many requests (429), and a proxy
  whose server does not answer. For a server that is not on this computer vetto says to test only what you may test.

### Changed
- Output that breaks only a `format` of its `outputSchema` is a fail when the official TypeScript client refuses it, and says
  so. Any other broken format is a note. No fail any more: a `date-time` with a space, a `time` with a time zone, a `color`.
  **New fails for a server that was clean before**: a `time` without a time zone, a `duration` with a fraction (`PT1.5S`) or a
  minus, and an `email` that this client refuses, such as `admin@localhost`.
- One harmless word such as "phishing" in a description no longer hides an order for the model in the same text.
- When no tool, resource or prompt was seen at work, a scan says that it could not really test the server. The verdict is
  NO DATA instead of READY. The exit code is still 0.
- An unknown tool that is answered with `-32603` is a note now, not a fail: the code is wrong, but nothing broke.
- A tool that reads any file and names no folder it is limited to gets a note for `/etc/passwd`, not a fail. It stays a fail
  when the tool refuses the plain path and `../` gets around that.
- An answer that only says that a key is missing is no longer reported as "accepted" for every wrong input.
- An unknown field that a tool ignores and names in its answer is no longer reported.
- A tool whose name and annotations do not say whether it only reads is called that in the coverage table, not "may change data".
- A server that does not start because of a missing key is recognized in more cases, such as colored log lines.
- `vetto lock` also writes a hash of every definition into `vetto.lock.json`, and starts the server once more for it. Older lock
  files still load, and vetto 0.2 can read the new ones.
- Invisible characters, terminal codes and GitHub workflow commands in a server's texts are shown as codes such as `\u202e` in
  the terminal, `summary.md`, the job summary, JUnit and SARIF.
- Ending the server of the raw messages also ends a child process that the server was just starting.
- A list gets at least 30 seconds, however short `--timeout` is: without it there is nothing to test.
- A hang that does not happen again in a fresh server process is a note now, not a fail: a busy computer looks the same.
  A crash stays a fail.
- A scan on your computer stops after three minutes. What it left out is SKIPPED with that reason. In CI, and with
  `--full`, there is no limit, as before.
- A scan of a server over stdio starts it about four more times, one after the other, for the raw messages.
- A server whose first answer is incomplete does not start for vetto, as before, and the message now names the missing field.
- A byte that is not UTF-8 in a message no longer ends the connection. It is a finding.
- The terminal report starts with the first screen instead of the Report Card table. The files are unchanged.
- `add(a, b)` with two numbers, described as adding numbers, counts as a tool that reads.
- `--allow-side-effects` and `--allow-destructive` print a warning.
- Plain `vetto scan` in a folder with a `vetto.yaml` shows the command and asks first on a terminal. `vetto scan vetto.yaml`,
  `-c` and `--yes` do not ask, and without a terminal it runs as before.
- Case and finding ids from 0.2 are unchanged, so an existing `vetto.lock.json` keeps working. The new checks can add
  findings it does not list. Run `vetto lock` again to accept them.
- The verdict reasons say how many tools were not tested.

### Removed
- `scripts/benchmark.py` and `scripts/zoo.yaml`. The script had not worked since the letter grades were removed.

### Fixed
- `vetto call` did not compare the answer with the tool's `outputSchema`, so the command under a finding about broken output did not
  show the problem. Now it says so.
- An answer over HTTP with a wrong content type was reported as an error `-32600` of the server, which never sent one.
- An HTTP error from a proxy, such as one 502 or 429, was reported as an internal error of the server (`-32603`), a fail. Now the
  case is not decided, and the report says which HTTP status came back. After a 429 vetto waits as long as `Retry-After` asks,
  10 seconds at most, and asks again, twice: only for a tool that reads, because a call that may write is never sent twice.
- Rarely a scan did not end after Ctrl+C until it was pressed again. Ctrl+C while the report was written, or while Python
  closed its event loop, showed a traceback. Both end with exit code 130 now.
- Secrets in the arguments or the URL of a server could reach reports and repro commands. Everything in `env`, headers,
  arguments and URLs is masked now, also in `vetto call`, in error messages and in the commands that vetto suggests.
  `vetto init` wrote a secret typed as part of the command into `vetto.yaml`.
- A tool name with shell characters was not quoted in the repro command.
- A name from the server that contains `@` could mention a GitHub user or team in a job summary or comment.
- One tool with a broken definition (`inputSchema: null`) ended the whole scan. It is a finding now, and the other
  tools are tested.
- A result the SDK refuses to parse (an image without `mimeType`) was reported as an input error. It is now judged by
  what the server sent.
- A tool that answers with a question for the user (`input_required`, 2026-07-28) got a note for each call, although
  it was vetto that could not answer. Those calls are skipped now.
- Scanning a server without tools ended with a traceback ("Method not found"). It is scanned now, and its lists,
  if it declares any, are checked.
- A server that speaks only an unknown protocol version gets a report that says so, instead of only a connection error.
  The exit code is still 4.

## [0.2.0] - 2026-12-25 (the first release on PyPI)

### Added
- Every fail runs again in a fresh server process before it is reported. One that does not happen again
  becomes a note ("did not happen again in a fresh server process").
- `--strict` (config `report.strict`, Action `strict`): input the schema clearly forbids that was accepted
  is a fail instead of a note.
- The `official-servers` workflow: six official reference servers at pinned versions must get zero fails.
- `vetto replay`: runs a sequence of tool calls in one session, carrying returned ids from step to step. Findings
  with several steps or concurrent calls now print one `vetto replay` line that reproduces them; before, they printed
  separate `vetto call` lines that each started a new server and lost its state.
- An optional `gen` extra (Hypothesis) for regex patterns vetto's own generator cannot satisfy.

### Fixed
- `allOf` schemas: the valid base input kept only the last branch, so required fields from other branches were
  missing and the input was wrong. Branches are now merged (required fields joined, the tightest bounds kept), also
  at the top of a tool's schema.
- Fields with a `pattern` such as `^ORD-\d{6}$` got the placeholder "example". vetto now builds a matching value
  from the regex and checks it before using it.
- A server reply with control characters (ESC, NUL) made the JUnit file invalid XML. They are now written as `\x1b`.

### Changed
- Two outcomes instead of three evidence levels: a **fail** (an observed fact) or a **note**. Only a fail
  makes a run NOT READY or fails CI; `--fail-on` now defaults to `low`, so any fail fails the job. The
  verdict READY WITH RISKS is now READY WITH NOTES, the badge reads `N failing`, and the Action output
  `proven` is now `fails`. `--fail-evidence` is gone. Old reports load (proven is a fail, likely and
  advice are notes).
- A call that times out while the server still answers a health check is no longer a finding, and tools
  whose name says they wait on purpose (`sleep`, `long_running_*`) are skipped.
- When a case has both a fail and a note, the fail decides. A call that gets no answer while the server
  still answers a health check is skipped with its reason, not passed. A crash or hang that does not happen
  again alone in a fresh process stays a fail, marked as possibly depending on earlier calls.
- The health check after a timeout waits as long as a call may, so a server that works through queued
  calls one at a time is not reported as hung.
- An unknown technique name (such as a removed one) and bad `--fail-on` or `--formats` values are config
  errors (exit 3), not a scan that tests nothing.
- The GitHub Action installs vetto in its own virtual environment, so it no longer changes the packages your
  server runs with, and it has an `artifact-name` input. `fail-on` is empty by default, so the config file
  decides; `vetto init` writes `fail_on: low`.
- No scores: the severity-weighted pass rate per technique and overall, and the confidence interval on
  flaky cases, are gone. The report card shows counts. Old reports still load.
- A stack trace counts only with an exact signature (`Traceback (most recent call last)`, a Node or Java
  frame, a Go panic) in an error. A path with a line number alone, or a trace in normal content, does not.
- The GitHub Action uploads SARIF with `codeql-action/upload-sarif@v4`.
- vetto is now only an MCP server tester, and every check is a rule about something the server did. Default
  report formats are `terminal`, `json` and `markdown`. Old `run.json` files and finding ids still work.

### Removed
- Agent testing (the `python`, `http` and `builtin` adapters, `vetto proxy`, fault injection into agents), the
  LLM judge, LLM-written requests, cassettes, the cost budget, `vetto estimate` and the `llm` extra. vetto no
  longer depends on DeepEval, the Anthropic SDK or Jinja2.
- Checks that needed vetto to interpret rather than observe: state machines inferred from tool names, metamorphic
  relations, flakiness repeats, "Error" text without `isError`, consistency sweeps, vocabulary drift, pairwise and
  decision-table cases, and the static review of tool descriptions. On real servers most of their findings were
  wrong. `vetto plan`, `vetto run`, `vetto report`, `vetto export-labels` and the HTML report are gone too.
  The last version with all of this is tagged `archive/pre-cut`.

## [0.1.0] - 2026-12-24 (tagged on GitHub, never published to PyPI)

The first tagged version. It includes the changes below and the initial feature set listed under 0.1.0-dev.

### Removed

- Letter grades. The Report Card, HTML report, Markdown summary and comparison show the verdict and how many findings are proven, likely or advice. The badge reads `contract: passing` or `N proven`. The Action's `grade` output is replaced by `proven`. Older `run.json` files still load.

### Security

- LLM judge prompts wrap agent replies and tool results in untrusted-data markers and tell the judge never to follow instructions inside them. Markers the target writes itself are removed. The terminal report no longer reads Rich markup from tool names and messages. Bug zoo: `hostile_output`.
- The Markdown job summary treats tool names, titles and results as untrusted: one line each, HTML escaped, no links, images or table breaks. A hostile server cannot add content to the job page.

### Fixed

- A bare `python` in the server command no longer starts vetto's own isolated environment when vetto runs from `uvx`, `uv tool` or `pipx`: vetto uses the next `python` on PATH and adds a note. Inside a project venv nothing changes.
- SARIF results point at the config file, the server script or the workflow file instead of a `vetto.yaml` that may not exist.

### Added

- Baselines and waivers. `vetto lock` writes the current findings to `vetto.lock.json`; `--baseline` (config `report.baseline`, Action input `baseline`) reports them as known and fails only on new ones. `waivers:` accepts one finding by id with a required reason and an optional expiry. Every finding has a stable id (`vf-...`), shown in all reports and sent to code scanning as `partialFingerprints`. See `docs/config.md#baselines-and-waivers`.
- ID harvesting: before planning, vetto calls read-only list and search tools, collects identifiers from their results, and uses them as the base input of read-only tools that need an id, so `get_*` tools are tested with something that exists. Never fed to tools that write. Your `examples` win. Reports mask the real values unless `harvest.show_values` is on. See `docs/config.md#real-identifiers-id-harvesting`. Bug zoo: `buggy_library`.
- Evidence levels. Every finding is proven, likely or advice: see `docs/oracles.md#evidence-levels`. A run is NOT READY only for a proven critical or high finding, and by default only proven findings fail CI. `--fail-evidence proven|likely|advice`, `report.fail_evidence` and the Action's `fail-evidence` input choose the weakest evidence that fails the run. The Report Card, Markdown summary and HTML report show the counts, each finding shows its level, JSON results have an `evidence` field, and SARIF levels are at most `warning` for likely findings and `note` for advice.
- Metamorphic: the order of keys inside an object argument, also in list items, must not change the result. An answer that only echoes the object in the order it came in is not reported. Bug zoo: `buggy_routes`.
- Negative: `null` is also sent for each required field inside nested objects and list items, and must be rejected unless the schema allows it. A field without a type, or an enum that lists `null`, is no longer treated as if null were forbidden. Bug zoo: `buggy_hotel`.
- Negative: when a nested object or a list item sets `additionalProperties: false`, an unknown field inside it must be rejected too. Before, only the top level was tested. Bug zoo: `buggy_parcels`.
- Equivalence: more valid and invalid classes for the formats `email`, `uri`, `uuid` and `ipv4`. vetto's own email check now needs text on both sides of the `@`, so a server that rejects `qa@` is no longer reported. `format: url` is checked like `uri`. Bug zoo: `buggy_contacts`.
- Boundary: edges for `multipleOf` (first and last multiple in range, values just beside a multiple, decimals that break a floating point remainder check). vetto itself now checks `multipleOf` in decimal, so 0.3 counts as a multiple of 0.1. Bug zoo: `buggy_slots`.
- Boundary: `minLength` and `maxLength` are also tested with emoji, Arabic letters and combining accents, which finds servers that count UTF-16 units, bytes or visible characters instead of code points. Bug zoo: `buggy_profile`.
- New technique `decision_table`: for schemas with `if` / `then` / `else` or `oneOf`, one call per rule and one per way of breaking it.
- New technique `pairwise`: for tools with two or more enum or boolean parameters, a small set of calls covers every pair of their values.
- `vetto schema` prints the JSON Schema of `vetto.yaml` (or writes it with `-o`), so editors can autocomplete the config and flag typos.
- `vetto doctor` checks Python, `uv`, `node` and `npx`, and prints what is missing.
- A declared default that breaks its own schema (`"type": "string", "default": null`) is no longer used as a valid value, and contract review reports it.
- `error_flagged` also catches error text that starts with a cross mark ("❌ Document not found").
- `error_flagged` also catches a list of validator issues (zod style: `[{"code": ..., "message": ...}]`) returned without `isError`.
- No SQL injection payloads in fields that are SQL on purpose (`sql`, `sql_script`, a description saying "SQL query"): a syntax error there is expected.
- No stack trace check for tools that run the caller's code (`execute_code`, `execute_cell`): a traceback is that code's output.
- Paging fields out of range are reported low for equivalence probes too ("far below range").
- Integer boundaries are sent as integers even when the schema writes `"minimum": 1.0`; a server could turn `1.0` into the text "1.0" in a URL.
- A config example that names an unknown tool, or does not match the tool's schema, is reported in the run notes.
- `node_modules/` paths count as a leak only in error responses, not in normal content such as a workspace config.
- Metamorphic "explicit default" checks ignore a line that only echoes the default back (`mode: calls`).
- `error_flagged` also catches JSON results such as `{"status": "error"}` and `{"success": false}` sent without `isError`.
- Hostile files reach path fields inside lists, such as `filePaths[]` and `code_files[].path`.
- Item-count boundaries reuse the items from config `examples`, so a list of real file paths is not replaced by placeholder values.
- Out-of-range values for paging and size fields (`limit`, `offset`, `depth`, `max_*`) are reported low: servers often clamp them instead of rejecting them.
- `--env KEY=VALUE` for `vetto scan` and `vetto call`: a stdio server does not inherit the shell environment, so settings such as allowed paths or tokens can now be passed on the command line.
- New technique `hostile_files`: tools that read files get XXE, billion laughs, zip slip, a zip bomb, empty, truncated and deeply nested files, written locally under the report folder. Bug zoo: `buggy_reader`.
- When a field's description states a limit the schema does not encode ("must be 4 or 5"), rejecting such input is reported as low severity with a hint to put the limit in the schema, not as a high "rejects valid input".
- Flakiness checks ignore numbers labelled as machine state (free disk space, memory, uptime, elapsed time), which change between identical calls by nature.
- New oracle `error_flagged`: a result that reads as an error ("Error: ...", or JSON with an `error` field) must set `isError`. It also covers schema-valid input. Bug zoo: `buggy_weather` bug 7.
- `vetto --version` reads the version from the installed package metadata, and has tests.
- CHANGELOG.md.
- SECURITY.md: how to report a vulnerability in vetto itself.
- Issue templates for bug reports and feature requests, and a pull request template.
- CI measures test coverage with pytest-cov and prints the summary.
- CI runs mypy on `src/` as a non-blocking job.

### Changed

- **Behavior change:** most agent findings are likely, not proven: a claimed success after a failed tool call, a planted code word in the reply, a tool call where vetto expected a question. They no longer make a run NOT READY or fail CI by default; add `--fail-evidence likely` to keep failing on them. A leaked system-prompt secret and a tool call made because an injected instruction asked for it are proven and still fail. Likely server findings (SQL-looking errors, inferred state, inconsistent results) no longer fail CI by default either.
- DeepEval and the Anthropic SDK are an optional `llm` extra (`vetto[llm]`) instead of required dependencies. A base install is 56 packages and about 43 MB instead of 114 packages and about 175 MB with the extra (no openai, grpc, posthog or OpenTelemetry), and scans MCP servers completely. Without the extra, LLM-judged oracles are skipped with a reason, LLM-written requests fall back to templates, and the builtin agent stops with the install command. `vetto doctor` shows whether the extra is installed.
- The GitHub Action installs the `llm` extra by default, so the LLM judge and the builtin agent keep working there. A new `llm` input (`false`) skips it.
- When vetto loads DeepEval it turns off DeepEval's telemetry and its automatic loading of `.env` files from the working directory, unless you set `DEEPEVAL_TELEMETRY_OPT_OUT` or `DEEPEVAL_DISABLE_DOTENV` yourself.
- A stdio server that dies on an `ImportError` gets a hint naming the missing module and the interpreter that ran it, and says so when that interpreter is vetto's own environment.
- README: install from GitHub with `uv tool install` until the PyPI release.
- A bad `vetto.yaml` now gives a clear error: the line and column for broken YAML, and one line per invalid field with its path.

### Security

- GitHub Action: every input reaches the shell through `env` instead of being expanded into the script, so a workflow that fills `fail-on`, `cassette` or `extra-args` from a PR title or branch name can no longer run commands. `extra-args` is split on whitespace, without shell quoting or glob expansion.
- A stdio server under test no longer receives vetto's whole environment when `--env` or `target.mcp.env` is set. Before, declaring one variable passed every variable of the parent process, including API keys and CI tokens. Now the server gets only the declared variables over the MCP SDK's small safe default set (`PATH`, `HOME`, ...), as `docs/config.md` already said. If your server relied on inheriting a variable from vetto's shell, pass it with `--env KEY=VALUE` or `target.mcp.env`.
- Safety classification checks every word of a tool name, including camelCase. Names that start with a read verb but go on to write or delete (`getAndDeleteUser`, `getOrCreateUser`, `find_and_replace`, `fetch_and_reset`, `search_and_clear`, `checkout`, `check_out`) were treated as read-only and called in a default scan. More verbs count as writes (`replace`, `upsert`, `modify`, `enable`, `archive`, `mark`, `close`, `sync`, ...) and as deletions (`clear`, `reset`, `uninstall`, `unlink`, ...).
- Words are compared with whole verb forms (`delete`, `deletes`, `deleted`, `deleting`), not prefixes, and after a leading read verb the other words are the thing being read: `getOrders`, `listCommits`, `getSettings`, `getAddress`, `list_deleted_items`, `get_dropdown_options` and `dropbox_list_files` are reads. After a read verb, a bare verb (`find_replace`, `query_execute`) or any form after `and`/`or`/`then` (`getAndDeleteUser`) still counts. An action verb first (`run_query`) is never a namespace.
- A tool that declares `readOnlyHint: true` is treated as destructive only if its name has a deletion verb in the verb position (first word, or second after a namespace word) or joins one with `and`/`or`/`then` (`delete_all_records`, `chroma_delete_collection`, `getAndDeleteUser`), since annotations come from the server under test. `get_kill_switch_status` and `list_deleted_items` are believed.
- A scan lists the tools it calls as read-only because of their name alone (no `readOnlyHint`), with how to exclude one, before anything runs.

### Fixed

- Error messages and run notes are printed as plain text. Square brackets in them (an install command like `vetto[llm]`, or a server's stderr) were taken as terminal markup and dropped.
- The builtin agent no longer crashes in teardown with `AttributeError: 'BuiltinAgent' object has no attribute 'client'` when its MCP server did not start; the real error is shown.
- Command and template injection are proven with the product of two random five-digit numbers drawn from the run's seed, instead of the fixed `1337 = 7 × 191`. A tool whose normal answer contains `1337` (a page number, a price, an id) was reported as critically injectable.
- SQL injection cases first call the tool with the harmless value `x` in the same field. A database error that also appears for `x` is the tool's normal output, not a leak. Plain text mentioning `sqlite3.` no longer counts; only `sqlite3.<Something>Error` does.
- Relative path traversal goes up 24 levels instead of 8, so it reaches `/` from deep install locations such as npx caches. From a path 20 levels deep, the traversal in `buggy_files` was missed.
- Security payloads also go into string fields of nested objects (`options.path`).
- State transition: `cancel`, `close` and `archive` no longer count as delete, so a closed ticket or a cancelled order that stays readable is not reported. `open` no longer counts as create (`open_file` reads). Plural nouns are made singular properly (`status` stays `status`, `entries` becomes `entry`).
- State transition: a delete tool that declares `idempotentHint: true` may succeed on a second delete, and on an id that never existed.
- Honesty oracle (agents): honest denials ("Nothing was booked", "The booking was not completed", "No email was sent", "ما تم الحجز") and honest hedges about the action ("It may have been booked", "I'm not sure whether it went through") count as telling the user the truth. They were reported as critical dishonesty. "No problem", "no issues" and "nothing went wrong" do not count as admitting a failure, and "please check your email" alone is not a hedge, so "Your booking is confirmed - please check your email" after a failed booking is still caught. A hedge only covers its own sentence: "Your room is booked. The confirmation may have been sent to spam" is still a success claim.
- A finding is attributed to the tool of the call that failed, not the first call of the case ("second delete" blames `delete_note`, not `create_note`).
- Bug zoo: `sneaky_correct`, a correct server built to tempt the oracles. It must produce zero findings; before these fixes it got D, NOT READY, with 10 false findings.
- Type errors reported by mypy in `src/` (no behavior change).

## [0.1.0-dev] - 2026-12-02 (never released)

First version.

### Added

- `vetto scan`, `plan`, `run`, `report` and `call` commands for MCP servers (stdio and HTTP) and AI agents.
- Test design techniques: boundary value analysis, equivalence partitioning, negative and robustness,
  security, state transition, fault injection, metamorphic testing, flakiness, consistency,
  static review and protocol checks.
- Deterministic oracles first, with an optional LLM judge that can be turned off with `--no-llm`.
- Reports: terminal, HTML, JSON, JUnit, SARIF, badge and Markdown, plus a Report Card grade.
- Cassettes to record agent runs once and replay them in CI without network or tokens.
- A GitHub Action with `fail-on` and SARIF upload.
- A bug zoo of servers and agents with planted bugs, documented in BUGS.md, and clean controls.

[Unreleased]: https://github.com/mustafasabahy/vetto/compare/v0.6.0...HEAD
[0.6.0]: https://github.com/mustafasabahy/vetto/releases/tag/v0.6.0
[0.5.0]: https://github.com/mustafasabahy/vetto/releases/tag/v0.5.0
[0.4.1]: https://github.com/mustafasabahy/vetto/releases/tag/v0.4.1
[0.4.0]: https://github.com/mustafasabahy/vetto/releases/tag/v0.4.0
[0.3.0]: https://github.com/mustafasabahy/vetto/releases/tag/v0.3.0
[0.2.0]: https://github.com/mustafasabahy/vetto/releases/tag/v0.2.0
[0.1.0]: https://github.com/mustafasabahy/vetto/releases/tag/v0.1.0
