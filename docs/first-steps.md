# First steps

`vetto scan` takes the one thing you already have. This page says what it does with it, what it asks you, and what it does when the server does not start. The commands say `vetto`; without installing it, type `uvx vetto` instead.

## What you can give it

vetto prints what it took your word as. It goes through this list and stops at the first line that fits:

1. `npm:NAME`, `pypi:NAME` or `@scope/name` is a package. It runs as `npx -y NAME` or `uvx NAME`. Arguments go behind it: `vetto scan "@acme/files /tmp"`.
2. `http://` and `https://` are the address of a server.
3. Several words are a command.
4. One word that is a program on your PATH is that program. For a folder of the same name write `./name`.
5. A folder: the `bin` of its `package.json`, the `[project.scripts]` of its `pyproject.toml`, else its `server.py`, else a client config in it.
6. A file: a client config (`.json`), a `vetto.yaml`, or a script.
7. Any other single word may be a package. The same name can be a different package on PyPI and on npm, so vetto shows both and lets you choose.

`vetto scan` without anything looks in the current folder only: `vetto.yaml`, then the project files and client configs above.

Client configs are `.mcp.json`, `.cursor/mcp.json`, `.vscode/mcp.json` and `claude_desktop_config.json`. Comments are fine, and `${VAR}`, `${VAR:-default}`, `${env:VAR}`, `${input:id}` and `${workspaceFolder}` are filled in. If there is more than one server, choose one from the list or name it with `--server`.

`--from` reads the config that an app keeps in your home folder: `claude-desktop`, `cursor`, `windsurf`, `vscode`, `claude-code`, `gemini` (Gemini CLI), `kiro` or `copilot` (GitHub Copilot, also inside VS Code). Without `--from`, vetto never opens it. Claude Code can also keep servers for one project only: run vetto in that project's folder, and it finds them.

## What vetto asks

| When | The question | Without a terminal |
|---|---|---|
| a package, a folder, or one server in a config | it shows the exact command: run it? | needs `--yes` |
| plain `vetto scan` finds a `vetto.yaml` in the folder | it shows the command: run it? | runs it, and prints the command |
| more than one server is possible | which one? (choosing is the yes) | needs `--server NAME` |
| the config leaves a value open, or the server says that a variable is not set | the value, hidden; Enter goes on without it | stops, and names the repository secrets to add |
| an http server answers 401 or 403 | your token, hidden | stops, and names `--header` |
| `vetto ci` finds a workflow file | replace it? | needs `--yes` |

`vetto diff`, `vetto lock` and `vetto call` ask the same questions as `vetto scan`.

A command you typed yourself is never questioned, and neither is a `vetto.yaml` you name (`vetto scan vetto.yaml`, `-c`).

The command is shown in full, because a config can come from anyone. A word that may decide which code runs is never hidden: the package or script, and variables such as `NODE_OPTIONS` or `PATH`. Other secrets show as `***`, with a line that says how many and which file they are in. A value that comes from your shell is shown by its name, such as `${API_TOKEN}`.

What you type into a hidden question stays in memory: it is in no file, no report and no repro line.

## A server at an address

Test only a server that is yours, or that you are allowed to test. vetto calls only tools that read, unless you say otherwise.

| What vetto finds | What to do |
|---|---|
| the server wants you to log in (401, 403) | on a terminal vetto offers to open its login page ([how](login.md)). Elsewhere: `--header "Authorization: Bearer <token>"` |
| no MCP server there (404, 405) | check the path. Many servers use `/mcp` |
| the old HTTP+SSE transport | serve it over Streamable HTTP. vetto cannot test the old one |
| a redirect to another address | give vetto that address, if it is your server. vetto does not follow it, because it would take your token along |
| too many requests (429) | wait a minute. In the middle of a scan vetto waits by itself, 10 seconds at most, and asks again twice, but never calls a tool twice that may write |
| a proxy whose server does not answer (502, 503, 504) | check that the server is running |

An HTTP error in the middle of a scan is never a finding: a proxy can send it in the server's place. The case is skipped, and the report names the status. There is one exception: when a tool that reads gets HTTP 500 for one input twice, and works in between, that is a note.

A server that is not on this computer gets 10 requests a second at most, 2 at a time, no parallel calls and no message that breaks the protocol. After a 429 vetto sends a call again only when the tool reads.

**Look once a week.** `vetto ci https://host/mcp --header "Authorization: Bearer $TOKEN"` writes `.github/workflows/vetto.yml`, which scans the address every Monday and when you press the button. It calls only tools that read. The token does not go into the file: vetto names the repository secret that you have to add. The secret is the token alone, without `Bearer ` in front of it: the workflow adds that word. An address with a secret in it (`?api_key=…`) is refused, and not printed. To see when the server changes its tools, run `vetto lock https://host/mcp`, commit `vetto.lock.json`, and write the workflow again.

## One tool by hand: `vetto call`

Without a tool name, it lists the tools, says whether each one only reads, and gives a line that calls it with arguments its schema allows:

```
$ vetto call "python server.py"
read   get_price  vetto call 'python server.py' get_price '{"item": "example"}'
write  add_item   vetto call 'python server.py' add_item '{"item": "example", "price": 5}'
```

`write?` means that neither the annotations nor the name say it. Copy a line, change the arguments, run it. The answer goes to stdout as JSON. Two more things go to stderr, so a pipe gets the JSON alone:

- what the server logged during this call: the last 40 lines, with your secrets masked;
- a block for `expect:` in `vetto.yaml`, which checks this answer in every scan ([config](config.md)). For this, vetto calls a tool that only reads a second time. When both answers are the same, the block has the answer in it. Otherwise `contains:` is left open for you to fill in. A tool that may write is called once, never twice.

```yaml
expect:
- tool: get_price
  arguments:
    item: coffee
  exact: 2.50 EUR
```

vetto prints the block and changes no file, so the comments in your `vetto.yaml` stay.

## When the server does not start

That is never a finding. vetto prints one cause, one thing to do, and the last lines the server printed, and exits with code 4:

```
The server did not start. The server says that WEATHER_API_KEY is not set.
Fix: give it a value: --env WEATHER_API_KEY=<value>
The last lines it printed:
  Error: WEATHER_API_KEY is not set
```

It knows these causes: command not found, missing file, missing Python or Node.js package, unknown npm or PyPI package, a package whose program has another name, a package that does not fit a library `uvx` installed with it or cannot be built, a program made for a newer Linux, an unknown or a missing flag, missing variable, missing key, login needed, a service it could not reach, text on stdout where messages belong, a server that talks over HTTP instead (then vetto names its address), no answer in time, and for an address: login needed (401, 403), nothing at this path (404), a server error, a web page, nothing answers, an unknown host. The cause comes only from the last error the server printed. If that is none of these, vetto quotes it, and if there is none, vetto says that it cannot tell why.

## How long it takes

vetto prints what it expects before the checks start. By default it stops after three minutes, with `--quick` after one. `--full` has no limit, and neither has a run in CI. `runs.max_seconds` in `vetto.yaml` sets your own.

With a limit, every tool gets its most telling checks before any tool gets all of them. What was left out is SKIPPED with that reason, in the report and in the coverage table, and a check that was cut off in the middle is never a finding. With a baseline, a finding that was not looked for is not reported as fixed.

## Tools that write

By default vetto calls only tools that read. It goes by the annotations first, then by the name. When it takes a harmless tool for a write, `--allow-tool NAME` adds that one ([why `get_order` is one of them](limits.md#tools-that-are-skipped-although-they-only-read)). `add(a, b)` with two numbers, described as adding numbers, counts as reading. Tools that say only in their description that they read are counted, and `--allow-described` adds them. To test the others as well, `vetto scan "python server.py" --sandbox docker` runs the whole test on a copy, in a throwaway container. Or use a test account: `vetto plan "python server.py" --sandbox account` shows every tool that would be called, and `vetto scan` with the same flag does it. vetto then changes and deletes only what it made itself, and tells you what is left ([safe-writes.md](safe-writes.md)). `--sandbox auto` takes a container when Docker is there, and otherwise calls only tools that read.

## When every call is refused

A tool that opens a workbook refuses `example`, and then only its error handling was tested. The first screen says so and names the parameter most of these tools need. Give one real value, and vetto uses it for every parameter of that name, in tools that only read. A tool that may write never gets it, so it cannot write over your file:

```bash
vetto scan "uvx my-excel-server" --example path=/data/report.xlsx
```

For another value per tool, use `examples:` in `vetto.yaml` ([config](config.md)). If the server wants a key, pass it on from your shell with `--env NAME`.
