# vetto

**Contract tests for MCP servers.** vetto checks that your tools do what their own schema promises, and gives you a command that reproduces every failure.

Website: [vetto.testbot.online](https://vetto.testbot.online)

## Quick start

Give vetto the one thing you already have. No config file, nothing to install first except [uv](https://docs.astral.sh/uv/):

```bash
uvx --from git+https://github.com/mustafasabahy/vetto vetto scan .mcp.json
```

> This needs vetto 0.3, which is **not released yet**, so the command above runs it from this repository. The version on PyPI is 0.2.0, and it takes only a command or a URL.

`uvx` runs vetto once and installs no `vetto` command. To type only `vetto`, as in the rest of this page, install it once: `uv tool install git+https://github.com/mustafasabahy/vetto`. (`pip install vetto` gives you 0.2.0.)

In place of `.mcp.json` you can give:

| What you have | What you type |
|---|---|
| the command that starts the server | `vetto scan "python server.py"` |
| its URL | `vetto scan http://localhost:8000/mcp` |
| an npm package | `vetto scan @your-org/your-mcp` (or `npm:your-mcp`) |
| a PyPI package | `vetto scan pypi:your-mcp` |
| a project folder | `vetto scan ./my-server` (package.json `bin`, pyproject `[project.scripts]`, or `server.py`) |
| the config of an MCP client | `vetto scan .mcp.json`, `.cursor/mcp.json`, `.vscode/mcp.json` or `claude_desktop_config.json` |
| a server in an app on your computer | `vetto scan --from claude-desktop` (or `cursor`, `windsurf`, `vscode`, `claude-code`, `gemini`, `kiro`, `copilot`) |
| nothing yet | `vetto demo` scans a small server that comes with vetto |

A command you typed runs at once. A package, or a command that comes from a file (also from a `vetto.yaml` that vetto finds in the folder), is shown first, and vetto asks before it runs it. vetto only calls tools that read. More in [docs/first-steps.md](https://github.com/mustafasabahy/vetto/blob/main/docs/first-steps.md).

This is what you see, from one of the servers in the [bug zoo](https://github.com/mustafasabahy/vetto/blob/main/BUGS.md) that vetto's own tests scan on every commit:

```
$ vetto scan "python buggy_calendar.py"

vetto found 3 problems in this server, and 1 smaller thing to look at.

Fix these first
1. check_availability hangs when nights is 30, and the whole server stops answering
   Why:  Every client waits until someone restarts the server.
   Try:  vetto call 'python buggy_calendar.py' check_availability '{"start_date": "2026-03-15", "nights": 30}'
   Fix:  handle this value: the tool's own schema allows it.
2. check_availability kills the server when nights is 0
   Why:  Everyone connected to the server loses it, not only this caller.
   Try:  vetto call 'python buggy_calendar.py' check_availability '{"start_date": "2026-03-15", "nights": 0}'
   Fix:  check the input first, and answer with an error (isError: true).
3. check_availability breaks with an internal error (empty arguments {})
   Why:  The AI model cannot see what was wrong, so it cannot try again better.
   Try:  vetto call 'python buggy_calendar.py' check_availability '{}'
   Fix:  check the input first, and answer with an error (isError: true).

What was checked (MCP 2026-07-28)
  tools                2 of 2
  lists                1 of 1
  not offered          resources, prompts
  not possible yet     subscriptions, sampling, multi round-trip requests (MRTR), tasks, OAuth login
```

`vetto show` prints every finding in full, and the whole coverage table.

## How it works

vetto reads your tools' own contract (their JSON Schemas and annotations) and turns it into tests: boundary values, equivalence classes, negative inputs, harmless injection payloads, hostile files and concurrent calls. It runs them and reports only what it can show: the server crashed, hung, answered with a raw exception, broke the protocol or its own `outputSchema`, or ran a payload. Each finding comes with a one-line command that reproduces it. There are no letter grades: a grade averages away the one crash that matters.

You don't write test cases. The techniques write them, and ID harvesting feeds `get_*` tools real identifiers from your own `list_*` tools, so they are tested with things that exist.

Every finding is a **fail** or a **note**. A fail is an observed fact: a crash, a hang that a health check confirms, a raw exception, a broken `outputSchema`, an executed payload. Before it is reported, the call runs again in a fresh server process, and the report says whether it happened again. Only a fail fails your CI. How vetto checks itself: [docs/precision.md](https://github.com/mustafasabahy/vetto/blob/main/docs/precision.md).

vetto never calls a model. Every verdict is a rule applied to what the server returned.

<!-- demo GIF: record with `vhs demo/demo.tape` -->

A finding that needs several steps gets one `vetto replay` line instead. It runs every step in a single session, so the server keeps its state, which separate `vetto call` lines would lose. Concurrent findings replay with `--concurrent`, and raw messages with `--raw`:

```bash
vetto replay "python server.py" '[{"id": 1, "method": "vetto/unknown"}, "not json", {"id": 2, "method": "ping"}]' --raw
```

## What it tests

MCP tools publish what these techniques need: a JSON Schema with `minimum`, `maximum`, `maxLength`, `enum`, `format`, `required`, plus annotations like `readOnlyHint`. vetto turns that contract into a test suite.

| Technique | What it sends |
|---|---|
| **Boundary Value Analysis** | min-1, min, min+1, max-1, max, max+1 of every numeric range, string length, array size and date |
| **Equivalence Partitioning** | One value per valid and invalid class: each enum value, formats, empty, whitespace, RTL text, emoji |
| **Negative & Robustness** | Wrong types, nulls, missing fields, unknown fields, 10,000-char input |
| **Security** | Path traversal, command, template and SQL injection, SSRF, with harmless proof payloads; a random value in the server's environment that must never come back; hidden text and orders for the model in descriptions |
| **Hostile Files** | Tools that read files get XXE, billion laughs, zip slip, a zip bomb, empty, truncated and deeply nested files, built locally |
| **Concurrency** | The same read-only call several times at once |
| **Resources** | Every listed resource is read, every template filled in with usable, unusual and hostile values, and a uri that does not exist asked for |
| **Prompts** | Every prompt with its arguments, without a required one, with unknown and wrongly typed ones, and with the harmless payloads |
| **Completion** | Every prompt argument and template variable with an empty, a short and a very long prefix, when the server declares completions |
| **Protocol** | Every list is followed to its last page; capabilities, tool names, schemas and content blocks are checked against the MCP version the server speaks (2025-06-18, 2025-11-25, 2026-07-28); a call to a tool that does not exist; every raw message is checked against JSON-RPC and that version, stdout must carry nothing else, and a raw client sends what an SDK refuses to send: broken JSON, unknown versions and methods, a cancellation, a 3 MB message. Over HTTP also status codes, headers, sessions, a foreign web page (DNS rebinding) and where to log in, all as notes for now |

Each technique has a page in [docs/techniques](https://github.com/mustafasabahy/vetto/blob/main/docs/techniques/) written the way a QA engineer would explain it.

### What it does not test yet

vetto has no checks for change notifications, sampling, tasks or OAuth login. When a tool asks the user a question or asks for a folder, vetto only declines, so what the tool does with a real answer is not tested. Every report says so: it ends with a coverage table that has one row for each thing your server declares, marked TESTED, SKIPPED (with the flag or config line that changes it) or NOT SUPPORTED YET. The first screen shows it in a few lines, `vetto show` in full:

```
Coverage: what this run tested and what it did not · MCP 2026-07-28
 lists               TESTED             4   tools/list, resources/list, resources/templates/list, prompts/list
 tools               TESTED            13   echo, get-annotated-message, get-env, …
 tools               SKIPPED            9   gzip-file-as-resource, …   may change data → --allow-side-effects (throwaway data only)
 resources           TESTED             8   demo://resource/static/document/architecture.md, …
 resource templates  TESTED             4   demo://resource/dynamic/text/{resourceId}, …
 prompts             TESTED             4   simple-prompt, args-prompt, completable-prompt, resource-prompt
 completion          TESTED             1   completion/complete
 features            TESTED             7   raw messages, cancellation, logging, subscriptions, …
 features            SKIPPED            2   progress, elicitation   no tool that was called sent progress, …
 features            NOT SUPPORTED YET  4   sampling, tasks, …
```

See [docs/coverage.md](https://github.com/mustafasabahy/vetto/blob/main/docs/coverage.md). That one is from the official `everything` server, shortened.

## How it decides pass or fail (the oracles)

A test without a trustworthy oracle is noise, so every check is a rule about something observed:

- the process died, or stopped answering both the call and a health check;
- the answer was a JSON-RPC internal error (`-32603`) or a raw stack trace;
- structured output broke the tool's own `outputSchema`;
- the server broke a MUST of the MCP version it negotiated, and the finding quotes the sentence;
- a payload ran: the product of two random numbers, `/etc/passwd` or `uid=` came back;
- the random value that vetto put into the server's environment came back;
- input the tool's own schema forbids was accepted (the JSON Schema itself, via `jsonschema` with format checking, decides what is valid).

A tool that answers bad input with `isError: true` is doing its job, and that is a pass. Slowness on its own is never a finding, and tools whose name says they wait on purpose (`sleep`, `long_running_*`) are skipped.

Accepting input the schema forbids is a **note**: many servers coerce `"5"` to `5` on purpose. Run with `--strict` (Action: `strict: true`) to make clear violations (out of range, wrong type, a missing required field) fail.

You can add rules of your own in `vetto.yaml`: what has to hold between create, get, update, delete and list (`scenarios:`, which `vetto init` drafts for you), and calls with a known answer (`expect:`). Only rules you accepted can fail.

Every finding comes with what was expected, what actually happened, a reproduce command and a stable id (`vf-...`) for baselines and waivers. Findings that share a tool, a failing check and a message are grouped into **root causes**, because nineteen symptoms are often four bugs.

## Options you may need

```bash
vetto scan "python my_server.py" --quick              # one minute at most; the default is about three
vetto scan "python my_server.py" --full               # every check, however long it takes (the default in CI)
vetto scan "npx -y my-server" --env API_KEY           # pass on one variable of your shell
vetto scan "python my_server.py" --example path=/data/a.csv   # one real value, when every call is refused
vetto scan https://host/mcp --header "Authorization: Bearer $TOKEN"
vetto scan "python my_server.py" --allow-tool add     # also call one tool that vetto took for a write
vetto scan "python my_server.py" --sandbox docker     # test every tool, also those that delete, on a copy in a throwaway container
vetto plan "python my_server.py" --sandbox account    # show every call first, and call nothing
vetto scan "python my_server.py" --sandbox account    # on a test account: test the tools that write, with items of vetto's own
vetto doctor                                          # is everything there that vetto may need?
```

Reports land in `vetto-report/`: `run.json` and `summary.md` by default; add `junit`, `sarif` or `badge` with `--formats`.

vetto starts a stdio server with the command you give it. Use the interpreter that has the server's dependencies (`path/to/server/.venv/bin/python server.py`, or `uv run --directory path/to/server server.py`). When vetto runs from `uvx`, `uv tool` or `pipx`, a bare `python` would be vetto's own isolated environment, so vetto takes the next `python` on your PATH instead and says so in the run notes.

Full reference: [docs/config.md](https://github.com/mustafasabahy/vetto/blob/main/docs/config.md).

## In CI

`vetto ci .mcp.json` (new in 0.3) writes `.github/workflows/vetto.yml` for your server, with `${{ secrets.NAME }}` wherever a value belongs, and tells you which repository secrets to add. It commits nothing. By hand it is:

```yaml
- uses: mustafasabahy/vetto@v0
  with:
    target: python my_server.py
    fail-on: low           # any fail fails the job (the default); notes never do
    upload-sarif: true     # findings show up in GitHub code scanning
```

The Action writes the report to the job summary and uploads the report folder.

A fail makes the run NOT READY and fails the job; notes only make it READY WITH NOTES. `--fail-on high` (Action: `fail-on: high`) fails the job only on fails of that severity or worse. See [docs/oracles.md](https://github.com/mustafasabahy/vetto/blob/main/docs/oracles.md#fail-and-note).

**Only new findings, once you have looked at the old ones.** `vetto lock` scans and writes today's findings to `vetto.lock.json`. Commit it, then run `vetto scan --baseline vetto.lock.json` (Action: `baseline: vetto.lock.json`): findings listed there are still reported, marked as known, but only new ones fail the job. To accept one finding for good, add a waiver with its id (shown as `vf-...` on every finding) and a reason:

```yaml
waivers:
  - id: vf-d93a105c9dc7
    reason: nights=30 is slow by design, tracked in #42
    expires: 2027-03-01   # optional: after this date it counts again
```

A waiver that no longer matches anything is reported, so stale ones get cleaned up.

**What changed since you looked.** The lock file also keeps a hash of everything the server says about itself. `vetto diff .mcp.json` calls no tool and shows which tools, resources and prompts are new, gone or described in another way. That is a note; with `--fail-on-change` it fails the job. See [what a server says about itself](https://github.com/mustafasabahy/vetto/blob/main/docs/techniques/definitions.md).

Badge: the `badge` format writes a [shields.io endpoint](https://shields.io/badges/endpoint-badge) file that reads `contract: passing`, or how many fails there are.

Exit codes: `0` passed, `1` a fail at or above `fail-on` (default `low`), `2` internal error, `3` config error, `4` the server did not start or answer (vetto prints one cause and one fix), or it speaks no protocol version vetto supports.

## Safety

vetto is built to be pointed at real systems, so it is careful by default:

- Tools that may write or delete are **never called** unless you allow it. Risk comes from MCP annotations first, then from the tool name.
- With `--sandbox docker` vetto calls every tool, on a copy of your project in a throwaway container without a network. The variables of your shell and files that usually hold keys (`.env` and the like) stay out. This is for your own server: it protects your computer from your own write tools, and it does not contain malware.
- With `--sandbox account` vetto updates and deletes **only items it made itself in the same run**. Tools whose name or description says that they act on many items, reach people or cost money stay out. At the end it deletes its items and names what is left. See [testing tools that write](https://github.com/mustafasabahy/vetto/blob/main/docs/safe-writes.md).
- Security payloads are harmless proofs (`expr A \* B` with random numbers, reading `/etc/passwd`), never destructive commands, and only go to tools you allowed.
- A package, or a command from a config file, is shown and confirmed before it runs. Without a terminal it needs `--yes`.
- The configs in your home folder are read only when you name the app with `--from`.
- Secrets in `env`, headers, arguments and URLs are kept out of every report, repro line and error message.
- A stdio server gets only the environment variables from its config and those you pass with `--env`, not your whole shell, and two random values from vetto to see whether they come back (`safety.env_canary: false` leaves them out).
- Hidden and control characters in a server's texts are shown as codes such as `\u202e`, in the terminal and in every report.

Found a security issue in someone else's server with vetto? Please read [responsible disclosure](https://github.com/mustafasabahy/vetto/blob/main/docs/responsible-disclosure.md) first.
Found a security issue in vetto itself? See [SECURITY.md](https://github.com/mustafasabahy/vetto/blob/main/SECURITY.md).

## How it compares

- **MCP Inspector** is the official interactive debugger: great for clicking through a server by hand. vetto is the automated, repeatable test suite you run in CI.
- **Eval frameworks** (DeepEval, promptfoo) score model outputs against test cases you write. vetto generates the test cases from the contract and never asks a model for a verdict.
- **MCP security scanners** mostly analyze tool descriptions for poisoning and risky configuration. vetto executes the tools and observes behavior. It also reads the descriptions, but only for hidden characters and known phrases, and only as notes. The two are complementary.

## The bug zoo

`fixtures/` holds MCP servers with **planted bugs**, documented in [BUGS.md](https://github.com/mustafasabahy/vetto/blob/main/BUGS.md), plus clean controls. The test suite asserts that the planted bugs are found and that the clean servers produce **zero findings**. A QA tool that cries wolf is worse than none.

```bash
uv run pytest
```

## Contributing

New techniques and oracles are plugins (Python entry points). See [CONTRIBUTING.md](https://github.com/mustafasabahy/vetto/blob/main/CONTRIBUTING.md) for a 30-line example. Design decisions are recorded in [docs/decisions.md](https://github.com/mustafasabahy/vetto/blob/main/docs/decisions.md).

## License

Apache-2.0
