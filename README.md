# vetto

**vetto tests an MCP server.** It reads what each tool says it accepts, calls the tools with good and bad input, and shows you what broke, with one command that shows it again. You write no tests, and a scan never asks an AI model anything.

You need only [uv](https://docs.astral.sh/uv/getting-started/installation/). Try it on a small server that comes with vetto and has three mistakes in it:

```bash
uvx vetto demo
```

```
vetto found 3 problems in this server.

Fix these first
1. check_room kills the server when nights is 0
   Why:  Everyone connected to the server loses it, not only this caller.
   Try:  vetto call vetto:demo check_room '{"nights": 0}'
   Fix:  check the input first, and answer with an error (isError: true).
2. convert_price breaks with an internal error when currency is missing
   Why:  The AI model cannot see what was wrong, so it cannot try again better.
   Try:  vetto call vetto:demo convert_price '{"amount": 0.5}'
   Fix:  check the input first, and answer with an error (isError: true).
3. list_rooms returns data that breaks its own outputSchema: '120' is not of type 'number'.
   Why:  Clients check the result against that schema, and may refuse it.
   Try:  vetto call vetto:demo list_rooms '{"guests": 4}'
   Fix:  correct the result or the outputSchema.

What was checked (MCP 2026-07-28)
  tools                4 of 5   may delete data (1)
  resources            1 of 1
  lists                3 of 3
  not offered          prompts
  tips for AI models   2, about names and descriptions: vetto show lists them
  not possible yet     sampling, multi round-trip requests (MRTR), tasks, OAuth login
```

**What a scan does not test:** whether an AI model picks the right tool (that is [`vetto pick`](#more-than-a-scan)), the login itself (OAuth), sampling, tasks, and what a tool does with the answer when it asks the user something. The [full list](https://github.com/mustafasabahy/vetto/blob/main/docs/limits.md) is short and worth reading before you trust a clean result.

## Quick start

```bash
uvx vetto demo                        # the small server from above
uvx vetto scan pypi:mcp-server-time   # an official server, as an example of a package
uvx vetto scan                        # yours: type it in the folder that has your .mcp.json
```

vetto calls only tools that read. It shows you a package, or a command that comes from a file, and asks before it runs it.

`uvx` runs vetto without installing it. To type only `vetto`, as on the rest of this page, install it once with `uv tool install vetto` or `pip install vetto` (Python 3.12 or newer).

| What you have | What you type |
|---|---|
| the command that starts the server | `vetto scan "python server.py"` |
| its address | `vetto scan http://localhost:8000/mcp` |
| an npm or PyPI package | `vetto scan npm:your-mcp`, `vetto scan pypi:your-mcp` |
| a project folder | `vetto scan ./my-server` |
| the config of an MCP client | `vetto scan .mcp.json` (also those of Cursor, VS Code and Claude Desktop) |
| a server in an app on your computer | `vetto scan --from claude-desktop` |

What vetto asks, how long it takes, and what to do when the server does not start: [first steps](https://github.com/mustafasabahy/vetto/blob/main/docs/first-steps.md).

## Fail or note

| | What it means | In CI |
|---|---|---|
| **fail** | vetto saw it happen, and then again in a fresh start of the server: a crash, a hang, an internal error, output that breaks the tool's own `outputSchema`, a broken MUST of the MCP specification, an injection that ran, a secret that came back | the job fails |
| **note** | worth knowing. For example, the tool accepted input that its own schema forbids (a fail with `--strict`) | the job passes |

When something happened once and not again, the report says so. Every finding has the reason, what was expected, what came back, a command that shows it again, and an id (`vf-...`) that stays the same. [All the rules](https://github.com/mustafasabahy/vetto/blob/main/docs/oracles.md).

## What it tests

| Area | What vetto does |
|---|---|
| Tools | the smallest and largest allowed value and one step beyond, each kind of valid and invalid value, wrong types, missing and unknown fields, very long text |
| Resources and prompts | reads each resource, fills in each template, gets each prompt, and asks for things that do not exist |
| Security | path traversal, command, template and SQL injection and SSRF with harmless payloads; hostile files; whether a random secret in the server's environment comes back; hidden text and orders to the model in descriptions |
| The protocol | every raw message against JSON-RPC and the MCP version the server speaks (2025-06-18, 2025-11-25 or 2026-07-28), and broken messages that an SDK refuses to send |
| Tools that write | only when you ask: on a copy in a throwaway container, or on a test account with items that vetto made itself ([how](https://github.com/mustafasabahy/vetto/blob/main/docs/safe-writes.md)) |
| Changes | `vetto diff` shows which tools are new, gone or described in another way since you looked |

One page per technique is in [docs/techniques](https://github.com/mustafasabahy/vetto/blob/main/docs/techniques/). Servers at an address have [their own limits](https://github.com/mustafasabahy/vetto/blob/main/docs/limits.md#a-server-at-an-address).

### From A to Z, with the gaps named

Every report ends with a table that has a row for each thing your server offers: TESTED, SKIPPED (with the reason and the flag that changes it) or NOT SUPPORTED YET. This is a part of it, shortened, for the official `everything` server:

```
 tools               TESTED            13   echo, get-annotated-message, get-env, …
 tools               SKIPPED            9   gzip-file-as-resource, …   may change data → --allow-side-effects (throwaway data only)
 resources           TESTED             8   demo://resource/static/document/architecture.md, …
 prompts             TESTED             4   simple-prompt, args-prompt, completable-prompt, …
 features            NOT SUPPORTED YET  2   sampling, OAuth login
```

A tool such as `get_order` is skipped by default, because "order" is also a verb. If it only reads, add `--allow-tool get_order`. More on [what is not tested yet](https://github.com/mustafasabahy/vetto/blob/main/docs/limits.md) and on [the table](https://github.com/mustafasabahy/vetto/blob/main/docs/coverage.md).

## More than a scan

For what a scan leaves out. Nothing here happens unless you ask for it.

| Command | What it does |
|---|---|
| `vetto try "python my_server.py"` | opens a page on your computer with a form for each tool, to call them by hand ([how](https://github.com/mustafasabahy/vetto/blob/main/docs/try.md)) |
| `vetto pick --model qwen3:4b` | asks an AI model your own questions, and shows which tool it picks. The model is one on your computer, or a company's with your key ([how](https://github.com/mustafasabahy/vetto/blob/main/docs/pick.md)) |
| `vetto load "python my_server.py"` | many calls at the same time: how fast the answers come, and whether they stay right. Only for a server on your computer ([how](https://github.com/mustafasabahy/vetto/blob/main/docs/load.md)) |
| `vetto packages ./my-server` | known problems in the packages that your server brings along, from pip-audit and npm audit ([how](https://github.com/mustafasabahy/vetto/blob/main/docs/packages.md)) |
| `vetto scan https://host/mcp` | when the server wants a login (OAuth), vetto offers to open its login page in your browser ([how](https://github.com/mustafasabahy/vetto/blob/main/docs/login.md)) |

## Which tool for which job

| Job | Tool |
|---|---|
| Find crashes, broken output and protocol mistakes, on every commit | **vetto** |
| Look at each message on the wire, answer a tool that asks something, test the login step by step | [MCP Inspector](https://modelcontextprotocol.io/docs/tools/inspector) |
| Known bad packages in a project that is no MCP server | [pip-audit](https://pypi.org/project/pip-audit/), [npm audit](https://docs.npmjs.com/cli/commands/npm-audit) |
| Does an AI model finish a task of several steps with the tools? | [promptfoo](https://www.promptfoo.dev/docs/configuration/expected-outputs/deterministic/) or [MCPJam](https://github.com/MCPJam/inspector). `vetto pick` looks only at the first tool |

They work well next to each other.

## In CI

`vetto ci .mcp.json` writes `.github/workflows/vetto.yml` for your server and names the repository secrets to add. It commits nothing. By hand it is:

```yaml
- uses: mustafasabahy/vetto@v0
  with:
    target: python my_server.py
    baseline: vetto.lock.json   # optional: from now on only new findings fail the job
    upload-sarif: true          # optional: findings show up in GitHub code scanning
```

`vetto lock` writes `vetto.lock.json` with today's findings. To accept one finding for good, add a [waiver](https://github.com/mustafasabahy/vetto/blob/main/docs/config.md#baselines-and-waivers) with its id and a reason.

| Exit code | Meaning |
|---|---|
| 0 | no fail that counts. Also when nothing could be tested (verdict NO DATA) |
| 1 | a fail at or above `--fail-on` (default `low`) |
| 2 | an error in vetto itself |
| 3 | a wrong option or config, or a question that nobody was there to answer |
| 4 | the server did not start or answer |

## Options you may need

```bash
vetto scan "python my_server.py" --quick                      # one minute at most; the default is about three
vetto scan "python my_server.py" --full                       # every check, however long it takes (the default in CI)
vetto scan "npx -y my-server" --env API_KEY                   # pass on one variable of your shell
vetto scan "python my_server.py" --example path=/data/a.csv   # one real value, when every call is refused
vetto scan https://host/mcp --header "Authorization: Bearer $TOKEN"
vetto scan "python my_server.py" --sandbox docker             # test every tool, on a copy in a throwaway container
vetto call "python my_server.py"                              # list the tools, with a line that calls each one
vetto show                                                    # every finding of the last scan in full
vetto doctor                                                  # is everything there that vetto may need?
```

Reports are in `vetto-report/`: `summary.md` to read, `run.json` for programs. `--formats` adds `junit`, `sarif` and `badge`. Everything else is in the [config reference](https://github.com/mustafasabahy/vetto/blob/main/docs/config.md).

vetto starts the server with the command you give it, so name the Python that has the server's packages: `.venv/bin/python server.py`, or `uv run server.py`.

## Safety

- Tools that may write or delete are never called unless you allow it.
- Security payloads are harmless: a multiplication, or reading `/etc/passwd`. They go only to tools you allowed.
- The server gets only the variables you pass on, not your whole shell. Secrets are masked in every report.
- The config of an app in your home folder is read only when you name the app with `--from`.
- Test only servers that are yours or that you may test. Found a hole in someone else's? Read [responsible disclosure](https://github.com/mustafasabahy/vetto/blob/main/docs/responsible-disclosure.md) first. Found one in vetto? See [SECURITY.md](https://github.com/mustafasabahy/vetto/blob/main/SECURITY.md).

## How vetto checks itself

On every change, vetto has to find the bugs planted in [its own test servers](https://github.com/mustafasabahy/vetto/blob/main/BUGS.md), and has to report no fail on six official servers. The numbers, and what they do not show, are in [docs/precision.md](https://github.com/mustafasabahy/vetto/blob/main/docs/precision.md). If a fail is wrong, please [open an issue](https://github.com/mustafasabahy/vetto/issues): it becomes a test.

New checks are plugins: [CONTRIBUTING.md](https://github.com/mustafasabahy/vetto/blob/main/CONTRIBUTING.md) has an example. What changed: [CHANGELOG.md](https://github.com/mustafasabahy/vetto/blob/main/CHANGELOG.md). Website: [vetto.testbot.online](https://vetto.testbot.online). License: Apache-2.0.
