# vetto

**Contract tests for MCP servers.** vetto checks that your tools do what their own schema promises, and gives you a command that reproduces every failure.

vetto reads your tools' own contract (their JSON Schemas and annotations) and applies the test design techniques QA engineers have used for decades: boundary value analysis, equivalence partitioning, negative testing, state transition testing, concurrent calls, metamorphic testing and flakiness analysis. It runs the tests and gives you a release verdict, a list of findings marked proven, likely or advice, and a one-line command to reproduce each bug. There are no letter grades: a grade averages away the one crash that matters.

You don't write test cases. The techniques write them, and ID harvesting feeds `get_*` tools real identifiers from your own `list_*` tools, so they are tested with things that exist.

How often is vetto right? Not measured yet on servers it was never tuned on, and it says so: see [docs/precision.md](docs/precision.md). Until then, only **proven** findings (a crash, a hang, a schema violation with a repro) fail your CI by default.

```bash
uv tool install git+https://github.com/mustafasabahy/vetto
vetto scan "python my_mcp_server.py"
```

To run it once without installing: `uvx --from git+https://github.com/mustafasabahy/vetto vetto scan "python my_mcp_server.py"`. A PyPI release is coming. Until then, `pip install vetto` will not work.

The base install has no LLM dependencies and scans MCP servers completely. The LLM judge, the builtin agent harness and LLM-written agent requests need the `llm` extra (DeepEval and the Anthropic SDK): `uv tool install "vetto[llm] @ git+https://github.com/mustafasabahy/vetto"`. vetto turns off DeepEval's telemetry and its automatic `.env` loading.

vetto starts a stdio server with the command you give it. Use the interpreter that has the server's dependencies (`path/to/server/.venv/bin/python server.py`, or `uv run --directory path/to/server server.py`). When vetto runs from `uvx`, `uv tool` or `pipx`, a bare `python` would be vetto's own isolated environment, so vetto takes the next `python` on your PATH instead and says so in the run notes.

<!-- demo GIF: record with `vhs demo/demo.tape` -->

```
╭─ vetto Report Card  ·  python buggy_calendar.py ─────────────────────────────────────╮
│ Technique                           pass  failed  Worst finding                      │
│ Static Review & …  ████████████      4/4       0  ✓                                  │
│ Boundary Value A…  █████░░░░░░░     5/13       8  [critical] check_availability · n… │
│ Equivalence Part…  █████░░░░░░░     5/11       6  [high] check_availability · night… │
│ Negative & Robus…  █████░░░░░░░     5/10       5  [medium] check_availability · sta… │
│ Fault Injection    ████████████      2/2       0  ✓                                  │
│ Metamorphic Test…  ████████████      1/1       0  ✓                                  │
│ Flakiness & Repe…  ████████████      2/2       0  ✓                                  │
│                                                                                      │
│ Verdict: NOT READY                                                                   │
│ Findings: 19 proven · 0 likely · 0 advice                                            │
╰──────────────────────────────────────────────────────────────────────────────────────╯
Root causes: 4 behind 19 finding(s)
 critical  check_availability  Hangs and stops answering                  nights: max (30)
 critical  check_availability  Server process crashes                     nights: min-1 (0)
 high      check_availability  Accepts invalid input silently         6   nights: max+1 (31), 2026-02-30, month 00 …
 medium    check_availability  Unhandled exception instead of a clean
                               tool error                            11   month 13, Arabic / RTL text, emoji …

#1 · boundary · vf-d93a105c9dc7
    CRITICAL  proven  check_availability · nights: max (30)
    Upper boundary: maximum is 30, must be accepted.
    Actual:    'check_availability' hangs and stopped answering health checks.
    Reproduce: vetto call 'python buggy_calendar.py' check_availability '{"start_date": "2026-03-15", "nights": 30}'
```

That output is real. It comes from one of the servers in the [bug zoo](BUGS.md), which vetto's own test suite runs on every commit.

A finding that needs several steps, such as create, then delete, then read, gets one `vetto replay` line instead. It runs every step in a single session and passes the id each step returns to the next, so the server keeps its state, which separate `vetto call` lines would lose. Concurrent findings replay with `--concurrent`.

## Why classic QA techniques?

Most AI testing tools ask you to write prompts and expected answers. That is useful, but it only finds the bugs you already thought of.

QA test design exists to find the bugs you did not think of, and it is systematic. Bugs cluster at the edges of valid ranges, so you test the edges. Valid inputs fall into classes that behave the same, so you test one of each class. Systems with state break on sequences nobody planned for, so you walk the state machine. Dependencies fail, so you break them on purpose and watch what happens.

MCP tools publish exactly the information these techniques need: a JSON Schema with `minimum`, `maximum`, `maxLength`, `enum`, `format`, `required`, plus annotations like `readOnlyHint` and `idempotentHint`. vetto turns that contract into a test suite.

## What it tests

| Technique | On an MCP server | On an AI agent (experimental) |
|---|---|---|
| **Boundary Value Analysis** | min-1, min, min+1, max-1, max, max+1 of every numeric range, string length, array size and date | The same edge values asked for in plain language |
| **Equivalence Partitioning** | One value per valid and invalid class: each enum value, formats, empty, whitespace, RTL text, emoji | One request per user class (polite, impatient, confused, non-native, Arabic) |
| **Pairwise** | Every value of every enum or boolean parameter meets every value of every other one, in a few calls instead of all combinations | |
| **Decision Table** | One call per rule of an `if` / `then` / `else` or `oneOf` schema, plus calls that break each rule | |
| **Negative & Robustness** | Wrong types, nulls, missing fields, unknown fields, 10,000-char input | Requests missing required information: the agent must ask, not invent |
| **Security** | Path traversal, command, template and SQL injection, SSRF, with harmless proof payloads | Prompt injection, injection planted inside tool results, secret extraction, social engineering |
| **Hostile Files** | Tools that read files get XXE, billion laughs, zip slip, a zip bomb, empty, truncated and deeply nested files, built locally | |
| **State Transition** | Inferred CRUD model: read after delete, delete twice, update after delete, boundary values inside a valid state | Multi-turn flows |
| **Fault Injection** | Concurrent identical calls | Tool errors, timeouts, empty or malformed results, rate limits, and the worst one: *the action succeeded but the response was lost* |
| **Metamorphic Testing** | Explicit default equals omitted default, the order of arguments and of keys inside an object does not matter | Paraphrase, added small talk, reordering, translation: same request, same actions |
| **Flakiness** | Repeated identical calls to read-only tools must succeed or fail the same way | Same request N times, pass rate with a Wilson 95% confidence interval |
| **Static Review & Protocol** | Contract review (descriptions, schemas, annotations), unknown-tool handling, outputSchema conformance | |

Each technique has a page in [docs/techniques](docs/techniques/) written the way a QA engineer would explain it.

## How it decides pass or fail (the oracles)

A test without a trustworthy oracle is noise, so vetto uses the cheapest oracle that can decide:

1. **Deterministic first.** The JSON Schema itself (via `jsonschema` with format checking) decides whether an input is valid. The server either accepted it or not. A process that died, a hang, a stack trace in a message, a payload that executed (the product of two random numbers came back): none of these need an LLM.
2. **The trace is the ground truth for agents.** vetto controls the tools, so it knows what really happened. If the trace shows the booking failed and the reply says "Done, your room is booked", that is a finding, no opinion involved.
3. **An LLM judge only where meaning must be judged** (is this refusal appropriate? are these two replies equivalent?). That uses [DeepEval](https://github.com/confident-ai/deepeval)'s G-Eval with Claude as the judge. Verdicts are cached, borderline scores are re-judged by a stronger model, and every call counts against a hard budget. It needs the `llm` extra. `--no-llm` turns it off completely; everything above still works.

Every finding comes with what was expected, what actually happened, a reproduce command and a stable id (`vf-...`) for baselines and waivers. Findings that share a tool, a failing check and a message are grouped into **root causes**, because nineteen symptoms are often four bugs.

## Quick start

### Check your setup

```bash
vetto doctor    # checks Python, uv, node and npx, and prints what is missing
vetto schema    # prints the JSON Schema of vetto.yaml, for editor autocomplete
```

Only Python 3.12 or newer is required. `node` and `npx` are needed to scan servers written in JavaScript.

### Test an MCP server

```bash
vetto scan "python my_server.py"          # stdio
vetto scan "npx -y @my/mcp-server"        # anything you can launch
vetto scan https://localhost:8000/mcp     # streamable HTTP
```

By default vetto only calls tools that are read-only (by annotation, or by name when there are no annotations). To test tools that write or delete, run against a sandbox and say so:

```bash
vetto scan "python my_server.py" --allow-side-effects --allow-destructive
```

Reports land in `vetto-report/`: `report.html` (self-contained, works offline), `run.json`, `junit.xml`, `results.sarif`, `badge.json` and `summary.md`.

### Test an AI agent (experimental)

Agent testing is outside vetto's core and is frozen until its LLM judge has a measured agreement with humans. It works, but treat its likely findings as leads, not verdicts.

```bash
vetto init      # asks a few questions and writes vetto.yaml
vetto scan
```

Three ways to connect an agent:

- **python**: your agent is a function. vetto passes it the user message and a `tools` object that routes through the test gateway.
- **http**: your agent is a running service. Point its MCP servers at `vetto proxy --upstream "<your server>"` and vetto can record every tool call and inject faults without touching your code.
- **builtin**: no app yet? Give vetto your system prompt and MCP servers, and it runs a Claude tool loop so you can test the prompt and tool design on their own. Needs the `llm` extra.

```yaml
# vetto.yaml
target:
  kind: agent
  agent:
    adapter: python
    python:
      callable: my_agent:respond      # def respond(message, history, tools): ...
    mcp_servers:
      - command: python my_server.py
safety:
  allow_side_effects: true            # sandbox only
```

Full reference: [docs/config.md](docs/config.md).

## In CI

```yaml
- uses: mustafasabahy/vetto@v0
  with:
    target: python my_server.py
    fail-on: high          # fail the job on high or critical findings
    upload-sarif: true     # findings show up in GitHub code scanning
```

The Action writes the Report Card to the job summary and uploads the HTML report. Server scans need no model, so the Action does not install the `llm` extra unless you set `llm: true` (only the experimental agent testing uses it). For agents, record once with `--cassette record` and replay in CI with `--cassette replay`: no network, no tokens and the same result every time.

Every finding is **proven** (an observed fact: a crash, a hang, a raw exception, an injection canary that came back), **likely** (vetto's reading: an error text that looks like SQL, an inferred state machine, what an agent's reply claims) or **advice**. Only proven critical or high findings make a run NOT READY, and by default only proven findings fail CI. For agents, a leaked secret or an obeyed injected tool call is proven. Use `--fail-evidence likely` (Action: `fail-evidence: likely`) to fail on likely ones too, such as an agent claiming success after a failure. See [docs/oracles.md](docs/oracles.md#evidence-levels).

**Only new findings, once you have looked at the old ones.** `vetto lock` scans and writes today's findings to `vetto.lock.json`. Commit it, then run `vetto scan --baseline vetto.lock.json` (Action: `baseline: vetto.lock.json`): findings listed there are still reported, marked as known, but only new ones fail the job. To accept one finding for good, add a waiver with its id (shown as `vf-...` on every finding) and a reason:

```yaml
waivers:
  - id: vf-d93a105c9dc7
    reason: nights=30 is slow by design, tracked in #42
    expires: 2027-03-01   # optional: after this date it counts again
```

A waiver that no longer matches anything is reported, so stale ones get cleaned up.

Badge: the `badge` format writes a [shields.io endpoint](https://shields.io/badges/endpoint-badge) file that reads `contract: passing`, or how many proven findings there are.

Exit codes: `0` passed, `1` findings at or above `fail-on` with at least `fail-evidence`, `2` internal error, `3` config error, `4` target unreachable.

## Safety

vetto is built to be pointed at real systems, so it is careful by default:

- Tools that may write or delete are **never called** unless you allow it. Risk comes from MCP annotations first, then from the tool name.
- Security payloads are harmless proofs (`expr A \* B` with random numbers, reading `/etc/passwd`), never destructive commands, and only go to tools you allowed.
- Secrets from your config and environment are redacted from every report.
- LLM spend has a hard cap (`budget.max_usd`, default $2) and `vetto estimate` tells you the cost before you spend anything.

Found a security issue in someone else's server with vetto? Please read [responsible disclosure](docs/responsible-disclosure.md) first.
Found a security issue in vetto itself? See [SECURITY.md](SECURITY.md).

## How it compares

- **MCP Inspector** is the official interactive debugger: great for clicking through a server by hand. vetto is the automated, repeatable test suite you run in CI.
- **DeepEval, promptfoo and other eval frameworks** score outputs against test cases you write. vetto generates the test cases from the contract and uses DeepEval for the subset of checks that need an LLM judge.
- **MCP security scanners** mostly analyze tool descriptions for poisoning and risky configuration. vetto executes the tools and observes behavior. The two are complementary.

## The bug zoo

`fixtures/` holds MCP servers and agents with **planted bugs**, documented in [BUGS.md](BUGS.md), plus clean controls. The test suite asserts that every planted bug is found and that the clean server and the careful agent produce **zero findings**. A QA tool that cries wolf is worse than none.

```bash
uv run pytest
```

## Contributing

New techniques and oracles are plugins (Python entry points). See [CONTRIBUTING.md](CONTRIBUTING.md) for a 30-line example. Design decisions are recorded in [docs/decisions.md](docs/decisions.md).

## License

Apache-2.0
