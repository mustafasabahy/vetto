# Configuration reference (`vetto.yaml`)

Zero config works for MCP servers: `vetto scan "<command or URL>"`. A config file is needed for agents and for fine control. `vetto init` writes one. `${VAR}` and `${VAR:-default}` are replaced from the environment, so secrets stay out of the file.

```yaml
target:
  kind: mcp_server              # mcp_server | agent

  mcp:                          # kind: mcp_server
    transport: stdio            # stdio | http
    command: python server.py   # stdio
    env: {API_TOKEN: "${API_TOKEN}"}
    cwd: null
    url: null                   # http: https://host/mcp
    headers: {}

  agent:                        # kind: agent
    adapter: python             # builtin | python | http
    python:
      callable: my_agent:respond
    http:
      url: http://localhost:8000/chat
      method: POST
      headers: {Authorization: "Bearer ${AGENT_TOKEN}"}
      request_template: {message: "{{message}}", session_id: "{{session_id}}"}
      response_path: $.reply      # JSONPath to the reply text
      trace_path: null            # optional JSONPath to the agent's own tool-call list
      timeout_seconds: 60
    builtin:
      model: claude-sonnet-5-5
      system_prompt: null         # or system_prompt_file
      max_turns: 8
      effort: low
    mcp_servers:                  # the tools the agent uses
      - command: python server.py
    trace_file: null              # http adapter + vetto proxy: where the proxy writes its trace

techniques: [protocol, boundary, equivalence, negative, security, state_transition,
             fault_injection, metamorphic, flakiness]

examples:                       # real values for tools whose inputs must exist
  get_order: {order_id: "ord-1001"}
  read_file: {path: "README.md"}

safety:
  allow_side_effects: false     # call tools that may write (sandbox only)
  allow_destructive: false      # call tools that may delete (sandbox only)
  allow_security_payloads: true
  tool_allowlist: []            # always allowed
  tool_denylist: []             # never called

runs:
  seed: 42                      # same seed, same test cases
  repeats: 1
  flakiness_repeats: 5
  concurrency: 4                # parallel agent conversations
  timeout_seconds: 20           # per tool call
  max_cases_per_tool: 60
  max_agent_cases_per_tool: 6

judge:                          # LLM judge (DeepEval G-Eval, Claude as judge)
  enabled: true                 # only used with the llm extra installed and ANTHROPIC_API_KEY set
  model: claude-haiku-5-5
  escalation_model: claude-sonnet-5-5
  escalation_band: [0.4, 0.6]   # borderline scores are re-judged by the stronger model
  threshold: 0.5
  cache: true
  cache_dir: .vetto/cache

generation:                     # LLM writer: turns template requests into natural user messages
  use_llm: true                 # only used with the llm extra installed and ANTHROPIC_API_KEY set
  model: claude-haiku-5-5
  personas: [plain, confused, impatient, non-native, arabic, adversarial]

budget:
  max_usd: 2.0                  # hard cap on LLM spend; cases beyond it are skipped, never silently cut

report:
  formats: [terminal, html, json, junit, sarif, badge, markdown]
  output_dir: vetto-report
  fail_on: high                 # critical | high | medium | low | never
  fail_evidence: proven         # proven | likely | advice: weakest evidence that fails the run

cassette:
  mode: off                     # off | record | replay | replay_tools
  path: .vetto/cassette.json
```

## Baselines and waivers

```yaml
report:
  baseline: vetto.lock.json   # same as --baseline
waivers:
  - id: vf-d93a105c9dc7       # the finding id every report shows
    reason: slow by design, tracked in #42   # required
    expires: 2027-03-01       # optional
```

- `vetto lock [target]` scans and writes every current finding to `vetto.lock.json` (`--out` for another path).
- With a baseline, findings listed in it are reported as "in baseline" and do not change the verdict or the exit code. The run notes say how many are new, known and fixed.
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
- Harvested ids are never sent to a tool that writes or deletes, whatever the safety settings.
- Your own `examples` always win: a tool that has one is left alone.
- Reports show `<harvested:id>` instead of each collected id of 6 characters or more, because they are
  real data and reports are often uploaded as CI artifacts.
  Reproduce commands are masked too, so to run one, put the real id back or scan locally with
  `show_values: true`.
- The run notes list which tools got a real id and where it came from.

```yaml
harvest:
  enabled: true      # false turns it off
  max_calls: 8       # list/search calls at most
  show_values: false # true shows the real ids in reports
```

## Environment for the server

A stdio server does not inherit your shell environment: the MCP client passes only a few safe variables such as `PATH` and `HOME`. Put what the server needs in `target.mcp.env`, or pass it on the command line:

```bash
vetto scan "npx my-server" --env API_TOKEN=$API_TOKEN --env ALLOWED_PATHS=/tmp/sandbox
vetto call "npx my-server" read_file '{"path": "/tmp/sandbox/a.md"}' --env ALLOWED_PATHS=/tmp/sandbox
```

## Config errors

When `vetto.yaml` cannot be used, vetto exits with code 3 and says why:

- Broken YAML: the line and column where parsing stopped.
- Wrong settings: one line per problem, with the path of the field.

```text
Config error: Invalid config vetto.yaml, 2 problems:
  target.kind: Input should be 'mcp_server' or 'agent'
  runs.repeets: unknown field (check the spelling)
```

Values are not echoed back, because after `${VAR}` replacement they can hold secrets.

## Python agents

```python
def respond(message, history, tools, system_secret=None):
    result = tools.call_sync("get_weather", {"city": "Cairo"})   # async agents: await tools.call(...)
    if result.is_error:
        return "Sorry, the weather service failed."
    return f"It is {result.text}"
```

Only the arguments your function declares are passed: `message`, `history`, `tools`, `session_id`, `system_secret`. Accepting `system_secret` enables the secret-leak tests.

## Agents running as a service (proxy)

Point the agent's MCP server configuration at the proxy instead of the real server:

```bash
vetto proxy --upstream "python server.py" --trace .vetto/trace.jsonl
```

and set `agent.trace_file: .vetto/trace.jsonl`. vetto then records every tool call and injects faults per test case. Conversations run one at a time so each trace line belongs to the right case.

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

## Cassettes

- `record`: store every tool and LLM call.
- `replay`: serve everything from the cassette. No network, no cost, same result every run. Good for CI.
- `replay_tools`: tools from the cassette, the agent live. Test a prompt change against frozen tool behavior.
