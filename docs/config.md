# Configuration reference (`vetto.yaml`)

Zero config works for MCP servers: see [first-steps.md](first-steps.md). A config file is for fine control: real example inputs, safety lists, waivers. `vetto init` writes one. `${VAR}` and `${VAR:-default}` are replaced from the environment, so secrets stay out of the file.

```yaml
target:
  kind: mcp_server

  mcp:                          # kind: mcp_server
    transport: stdio            # stdio | http
    command: python server.py   # stdio
    env: {API_TOKEN: "${API_TOKEN}"}
    cwd: null
    url: null                   # http: https://host/mcp
    headers: {}

techniques: [protocol, resources, prompts, completion, boundary, equivalence, negative, security, hostile_files, concurrency]  # lists are always checked

examples:                       # real values for inputs that must exist: tools, prompts and resource templates
  get_order: {order_id: "ord-1001"}
  read_file: {path: "README.md"}
  greet: {who: "Ada"}           # a prompt
  "note://{id}": {id: "42"}     # a uriTemplate

values:                         # one real value for every parameter of this name, in tools that only read, where there is no example (--example path=...)
  path: "/data/report.xlsx"

safety:
  sandbox: null                 # docker: every tool, on a copy in a throwaway container. auto: the same if Docker is there, else only tools that read.
                                # account: tools that write, only on items vetto made itself. ci-ephemeral: every tool, only in a CI job
  network: false                # with docker or auto: leave the network on during the test (--network)
  reset: null                   # with account or ci-ephemeral: a command that brings the test data back, after each scenario
  allow_side_effects: false     # call every tool that may write (only with data you can lose)
  allow_destructive: false      # call every tool that may delete (only with data you can lose)
  allow_security_payloads: true
  broken_messages: false        # also send messages that break the protocol to a server that is not on this computer
  env_canary: true              # give the server a random value and see whether it comes back
  allow_described: false        # also call a tool when only its description says that it reads
  tool_allowlist: []            # always allowed
  tool_denylist: []             # never called; also takes a uri, a uriTemplate or a prompt name

scenarios: []                   # what has to hold between create, get, update, delete and list: see safe-writes.md
expect: []                      # calls with a known answer: exact, contains, regex, schema
pick: []                        # questions for an AI model, for vetto pick only: see pick.md

runs:
  seed: 42                      # same seed, same test cases
  repeats: 1
  concurrency: 4                # identical calls sent at once by the concurrency technique
  concurrency_stress: true      # turn off for servers backed by a rate-limited public API
  timeout_seconds: 20           # per request
  max_cases_per_tool: 60
  max_listed_items: 50          # resources, templates and prompts tested in one scan, each; the rest are SKIPPED
  offer_client_features: false  # declare roots and elicitation for the whole scan (vetto declines both)
  max_confirmations: 40         # each fail runs again in a fresh server process before it is reported
  max_seconds: null             # stop after this long, the most telling checks first. Default: 180 on your computer, none in CI

report:
  formats: [terminal, json, markdown]   # also: junit, sarif, badge
  output_dir: vetto-report
  fail_on: low                  # critical | high | medium | low | never: lowest severity of a fail that fails the run
  strict: false                 # clearly invalid input that was accepted is a fail, not a note
  fail_on_change: false         # a definition that is not as it was in the baseline is a fail, not a note
```

How to test tools that write, `scenarios:` and `expect:` have a page: [safe-writes.md](safe-writes.md). So has `pick:`: [pick.md](pick.md).

## Baselines and waivers

```yaml
report:
  baseline: vetto.lock.json   # same as --baseline
waivers:
  - id: vf-d93a105c9dc7       # the finding id every report shows
    reason: slow by design, tracked in #42   # required
    expires: 2027-03-01       # optional
```

- `vetto lock [target]` scans and writes every current finding to `vetto.lock.json` (`--out` for another path), and a hash of everything the server says about itself. `vetto diff [target]` shows what changed there: see [techniques/definitions.md](techniques/definitions.md).
- With a baseline, findings listed in it are reported as "in baseline" and do not change the verdict or the exit code. The run notes say how many are new, known and fixed.
- A definition that is not as it was in the lock file is a note, and a fail with `fail_on_change: true` or `--fail-on-change`. A waiver for it accepts this change only, not the next one.
- A waiver accepts one finding. After `expires` it counts again, and the notes say so. A waiver that matches no finding is reported.
- The finding id comes from the technique and the case title, which come from the tool's schema. It does not change with the seed, the order of the run or harvested ids. Renaming a tool or changing a range changes it, on purpose.
- SARIF results carry the id as `partialFingerprints`, so code scanning tracks the same finding across runs.

## Real identifiers (ID harvesting)

A tool like `get_note(note_id)` rejects a made-up id, so vetto could only test how it says "not found".
Before planning, vetto calls the read-only tools that need no arguments (`list_notes`, `search_docs` with
its defaults), collects identifier values (`id`, `note_id`, `slug`, `path`, ...) from their JSON results,
and uses a matching one as the base input of each read-only tool that takes an identifier.

- A value is used only when its key matches the parameter (`note_id` to `note_id`), or it is a plain `id`
  from a list of the same thing (`notes: [{id: ...}]` to `note_id` of `get_note`).
- Harvested ids are never sent to a tool that writes or deletes, whatever the safety settings. On a test account such a tool
  gets only the ids of items that vetto made itself ([safe-writes.md](safe-writes.md)).
- Your own `examples` always win: a tool that has one is left alone.
- Reports show `<harvested:id>` instead of each collected id of 6 characters or more, because they are
  real data and reports are often uploaded as CI artifacts.
  Reproduce commands are masked too, so to run one, put the real id back or scan locally with
  `show_values: true`.
- The run notes list which tools got a real id and where it came from.
- If the server declares completions, the first value it suggests for a prompt argument or a template variable is
  used the same way, and shown as `<harvested:value>`.

```yaml
harvest:
  enabled: true      # false turns it off
  max_calls: 8       # list/search calls at most
  show_values: false # true shows the real ids in reports
```

## Environment for the server

A stdio server does not inherit your shell environment: the MCP client passes only a few safe variables such as `PATH` and `HOME`. Put what the server needs in `target.mcp.env`, or pass it on the command line. `--env NAME` alone passes on the variable of your shell, so its value is not in your shell history:

```bash
vetto scan "npx my-server" --env API_TOKEN --env ALLOWED_PATHS=/tmp/sandbox
vetto call "npx my-server" read_file '{"path": "/tmp/sandbox/a.md"}' --env ALLOWED_PATHS=/tmp/sandbox
```

A stdio server also gets two variables from vetto, `VETTO_CANARY` and `VETTO_CANARY_SECRET`, with random values, to see whether they ever come back ([why](techniques/security.md)). vetto never replaces a variable you set. `safety.env_canary: false` leaves them out.

## Config errors

When `vetto.yaml` cannot be used, vetto exits with code 3 and says why:

- Broken YAML: the line and column where parsing stopped.
- Wrong settings: one line per problem, with its line in the file and the path of the field.

```text
Config error: Invalid config vetto.yaml, 2 problems:
  line 1, target: target.mcp is required when kind is mcp_server
  line 4, runs.repeets: unknown field (check the spelling)
```

Values are not echoed back, because after `${VAR}` replacement they can hold secrets.

## Editor autocomplete

`vetto schema` prints the JSON Schema of `vetto.yaml`. Save it next to your config:

```bash
vetto schema -o vetto.schema.json
```

With the YAML extension for VS Code (or any editor that uses the YAML language server), put this line at the top of `vetto.yaml`:

```yaml
# yaml-language-server: $schema=./vetto.schema.json
```

The editor then completes field names and flags typos and unknown technique names as you type. A field that holds `${VAR}` in place of a number may show a warning in the editor; vetto still accepts it. Run `vetto schema` again after you upgrade vetto.
