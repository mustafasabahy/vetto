<p align="center">
<picture>
<source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/mustafasabahy/vetto/main/docs/images/cover-dark.svg">
<img src="https://raw.githubusercontent.com/mustafasabahy/vetto/main/docs/images/cover-light.svg" width="520" alt="vetto">
</picture>
</p>

<h1 align="center">Catch MCP bugs before your users do</h1>

<video src="https://github.com/user-attachments/assets/db9610b5-e3d3-4ddb-bd47-7fe7a3e0c546" controls></video>

<p align="center">
vetto tests your MCP server and tells you what is broken, why it matters, and how to fix it.
</p>

<p align="center">
<a href="https://pypi.org/project/vetto/"><img src="https://img.shields.io/pypi/v/vetto?color=2a4be0&label=PyPI" alt="Version on PyPI"></a>
<a href="https://pypi.org/project/vetto/"><img src="https://img.shields.io/pypi/pyversions/vetto?color=2a4be0" alt="Python versions"></a>
<a href="https://github.com/mustafasabahy/vetto/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-2a4be0" alt="License: Apache-2.0"></a>
</p>

<p align="center">
<a href="https://vetto.testbot.online">Website</a> ·
<a href="https://vetto.testbot.online/#watch">Video with captions</a> ·
<a href="https://github.com/mustafasabahy/vetto/blob/main/docs/first-steps.md">First steps</a> ·
<a href="https://github.com/mustafasabahy/vetto/blob/main/CHANGELOG.md">What is new</a> ·
<a href="https://medium.com/@mustafaelsabahy/i-reported-bugs-in-30-mcp-servers-with-vetto-google-meta-microsoft-and-sap-were-on-my-list-ad8607b7a201">The story on Medium</a>
</p>

- **You write no tests.** vetto reads what each tool says it accepts, and calls it with good and bad input.
- **Free and open source.** No account, no tracking. It runs on your computer and talks to your server.
- **No AI tokens.** A scan follows fixed rules and never asks an AI model anything.

## Quick start

```bash
uvx vetto demo                        # a server that we broke on purpose
uvx vetto scan pypi:mcp-server-time   # an official server, as an example
uvx vetto scan                        # yours, in the folder of your .mcp.json
```

You need only [uv](https://docs.astral.sh/uv/getting-started/installation/), which brings the command `uvx`. vetto calls only tools that read, and asks before it starts a server it found in a file or in a package.

<details>
<summary><b>What the demo prints</b></summary>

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

</details>

### Your server is somewhere else?

| What you have | What you type |
|---|---|
| the command that starts it | `uvx vetto scan "python server.py"` |
| its address | `uvx vetto scan http://localhost:8000/mcp` |
| an npm or PyPI package | `uvx vetto scan npm:your-mcp` or `pypi:your-mcp` |
| a project folder | `uvx vetto scan ./my-server` |
| an app on your computer | `uvx vetto scan --from claude-desktop` (also Cursor, VS Code and others) |

Tired of typing `uvx`? Install it once with `uv tool install vetto` or `pip install vetto` (Python 3.12 or newer). The rest of this page does that. What vetto asks, how long it takes, and what to do when your server does not start: [first steps](https://github.com/mustafasabahy/vetto/blob/main/docs/first-steps.md).

## What it finds

| Kind | For example |
|---|---|
| **Crashes and hangs** | a tool that breaks, or takes the whole server down, on an empty, huge, missing or wrong value |
| **Wrong answers** | output that breaks the tool's own `outputSchema`, and errors that look like good answers |
| **Security holes** | path traversal, injection, SSRF, leaked secrets, and hidden orders to the AI model. The attacks are harmless |
| **Broken MCP rules** | every message of your server, checked against the official specification |
| **Problems in resources and prompts** | each one is read, filled in, and asked for in ways that should fail |

A **fail** is something vetto saw happen twice, the second time in a fresh start of your server. A **note** is worth knowing, and never fails your CI. Each finding comes with one line that shows it again. [All the rules](https://github.com/mustafasabahy/vetto/blob/main/docs/oracles.md), and [how vetto makes its tests](https://github.com/mustafasabahy/vetto/blob/main/docs/techniques/).

## It happens to big teams too

Bugs that vetto helped find in public MCP servers. Every report is public:

| Server | What went wrong | The report |
|---|---|---|
| Meta, memlab MCP | A folder or an empty file path shut the whole server down | [Fixed by the Meta team in under five hours](https://github.com/meta/memlab/issues/197) |
| Octane MCP | Started with `npx`, it stopped at once and said nothing | [Fixed the same day](https://github.com/octanejs/octane/issues/3984) |
| Vuetify MCP | On a new computer, its list of files failed | [Fixed by the founder of Vuetify](https://github.com/vuetifyjs/mcp/issues/55) |
| Microsoft, Azure MCP | One app was drawn as two in the diagram, with no warning | [Fix sent, waiting for review](https://github.com/microsoft/mcp/issues/4461) |
| Google, Firebase MCP | It offered three screens, and none of them opened | [Fix from the Firebase team, approved, not merged yet](https://github.com/firebase/firebase-tools/issues/11870) |
| SAP, UI5 MCP | Valid files were called invalid, for 14 of 42 versions | [Confirmed by the UI5 team](https://github.com/UI5/mcp-server/issues/489) |
| Google, Angular CLI MCP | With no project, an answer broke the format it had promised | [Fix from a volunteer, waiting for review](https://github.com/angular/angular-cli/issues/34983) |
| SAP, CAP MCP | Download messages got mixed into the answers | [Reported](https://github.com/cap-js/mcp-server/issues/250) |
| SAP, MDK MCP | Errors came back looking like normal answers | [Reported](https://github.com/SAP/mdk-mcp-server/issues/192) |
| Nx, Nx MCP | A search with no match came back as a server error | [Draft fix from the Nx team](https://github.com/nrwl/nx-console/issues/3432) |
| Ant Design MCP | A forgotten name got an error that did not say what was missing | [Reported](https://github.com/ant-design/ant-design-cli/issues/302) |
| AG Grid MCP | Suggestions failed for four of its own fields | [Reported](https://github.com/ag-grid/ag-mcp/issues/6) |
| Flightradar24 MCP | Without a key it stopped, and did not say why | [Reported](https://github.com/Flightradar24/fr24api-mcp/issues/8) |

The whole story, and what the teams wrote back: [read it on Medium](https://medium.com/@mustafaelsabahy/i-reported-bugs-in-30-mcp-servers-with-vetto-google-meta-microsoft-and-sap-were-on-my-list-ad8607b7a201).

<sub>Found in December 2026, and the last column is as of 2 January 2027. The Microsoft, Nx, SAP UI5 and SAP MDK bugs came from an early version. Two of those four checks are not in today's version, because on other servers they raised too many false alarms. A third is back in a narrower form.</sub>

## On every change, in GitHub

`vetto ci .mcp.json` writes the workflow for your server. By hand it is:

```yaml
- uses: mustafasabahy/vetto@v0
  with:
    target: python my_server.py
    baseline: vetto.lock.json   # optional: only new findings fail the job
    upload-sarif: true          # optional: show them in code scanning
```

`vetto lock` writes `vetto.lock.json` with today's findings. To accept one finding for good, add a [waiver](https://github.com/mustafasabahy/vetto/blob/main/docs/config.md#baselines-and-waivers) with a reason.

<details>
<summary><b>Exit codes</b></summary>

| Exit code | Meaning |
|---|---|
| 0 | no fail that counts. Also when little or nothing could be tested (verdict NO DATA) |
| 1 | a fail at or above `--fail-on` (default `low`) |
| 2 | an error in vetto itself |
| 3 | a wrong option or config, or a question that nobody was there to answer |
| 4 | the server did not start or answer |

</details>

<details>
<summary><b>Options you may need</b></summary>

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

</details>

## More than a scan

| Command | What it does |
|---|---|
| [`vetto try`](https://github.com/mustafasabahy/vetto/blob/main/docs/try.md) | opens a page with a form for each tool, to call them by hand |
| [`vetto pick`](https://github.com/mustafasabahy/vetto/blob/main/docs/pick.md) | asks an AI model your own questions, and shows which tool it picks. You choose the model |
| [`vetto load`](https://github.com/mustafasabahy/vetto/blob/main/docs/load.md) | many calls at once: how fast the answers come, and whether they stay right |
| [`vetto packages`](https://github.com/mustafasabahy/vetto/blob/main/docs/packages.md) | known problems in the packages that your server brings along |
| [`vetto diff`](https://github.com/mustafasabahy/vetto/blob/main/docs/techniques/definitions.md) | which tools are new, gone or described in another way since you looked |
| [a login page](https://github.com/mustafasabahy/vetto/blob/main/docs/login.md) | when a server wants a login (OAuth), vetto offers to open it in your browser |

## Safe to run

- Tools that may write or delete are skipped until you allow them. To test those too, use [a copy or a test account](https://github.com/mustafasabahy/vetto/blob/main/docs/safe-writes.md).
- Your server gets only the variables you pass on, and secrets are masked in every report.
- Test only servers that are yours or that you may test. Found a hole in someone else's? Read [responsible disclosure](https://github.com/mustafasabahy/vetto/blob/main/docs/responsible-disclosure.md) first.

## What it cannot tell you

A clean result is no promise that your server has no bugs. vetto does not know that a price should be 12 and not 21, unless you write it down. It does not test the login itself, sampling or tasks, and we have not tried vetto on Windows yet. Every report lists what was tested, what was skipped and why. Read [the full list](https://github.com/mustafasabahy/vetto/blob/main/docs/limits.md), and [how often vetto is wrong](https://github.com/mustafasabahy/vetto/blob/main/docs/precision.md).

It works well next to other tools: [MCP Inspector](https://modelcontextprotocol.io/docs/tools/inspector) to look at each message on the wire, and [promptfoo](https://www.promptfoo.dev/docs/configuration/expected-outputs/deterministic/) or [MCPJam](https://github.com/MCPJam/inspector) to see whether an AI model finishes a task of several steps.

## Help and contribute

Is a fail wrong? Please [open an issue](https://github.com/mustafasabahy/vetto/issues): it becomes a test. New checks are plugins, and [CONTRIBUTING.md](https://github.com/mustafasabahy/vetto/blob/main/CONTRIBUTING.md) has an example. Found a hole in vetto itself? See [SECURITY.md](https://github.com/mustafasabahy/vetto/blob/main/SECURITY.md).

[Apache-2.0](https://github.com/mustafasabahy/vetto/blob/main/LICENSE)
