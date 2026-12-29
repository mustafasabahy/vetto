# The coverage table

A report that only lists findings hides what was never tried. So every report ends with one row for each thing the server declares, and what vetto did with it.

| Status | Meaning |
|---|---|
| **TESTED** | At least one request was sent for this item in this run, and a rule judged the answer. |
| **SKIPPED** | Not tested in this run. The row says why, and the one flag or `vetto.yaml` line that changes it. |
| **NOT SUPPORTED YET** | vetto has no check for it. |

The first screen of a scan shows it in a few lines: how many of each kind were tested, and why the others were not. The full table is in the terminal with `--details` or `vetto show`, in `summary.md` (so also in the GitHub job summary) and in `run.json` under `coverage`, where each item has its own row. The terminal and `summary.md` put items with the same status and reason on one line. There is no percentage and no grade: "80% covered" would hide which 20% was not. What vetto has no check for at all is on [one page](limits.md).

When no tool, resource or prompt was seen at work, vetto does not call the server fine. The first screen says that it could not really test it, with the reason and the next step (a real value, or a key), and without a fail the verdict is NO DATA. The same holds when vetto called tools and fewer than one in four did its work: one good answer, or a resource that can be read, says little about the others. What vetto noted is still listed, and the exit code stays 0, because nothing broke.

## What gets a row

- **Lists**: `tools/list`, `resources/list`, `resources/templates/list` and `prompts/list`, when the server declares the capability. `tools/list` is always asked for. TESTED means that vetto followed the list to its last page, or reported why it could not.
- **Tools**: one row each. A tool is TESTED only if a call to it was judged. If it refused every call, the row says so: only its error handling was tested, and a real value changes that: `--example path=/data/a.csv`, or `examples:` in `vetto.yaml`. An answer that only says that a key is missing counts as refused, even when the server does not mark it as an error. So does a JSON object that says that the call failed, such as `{"success": false}`, `{"status": "error"}` or `{"error": "..."}`, when a tool gives nothing else.
  On a test account a tool that writes is TESTED only on items that vetto made itself, with valid input, and the row says so.
- **Resources, resource templates, prompts**: one row each, TESTED when at least one read or get of it was judged. As with tools, the row says so when the server refused every request. One scan tests at most 50 of each kind; the others are SKIPPED.
- **Completion**: one row, `completion/complete`, only when the server declares the capability.
- **Roots, elicitation, multi round-trip requests**: TESTED only when a tool really asked for a folder or for the user in this run. vetto then declines, so what the tool does with a real answer is not tested, and the row says so.
- **Raw messages, progress, logging, cancellation, subscriptions**: always a row each. TESTED means that a rule judged at least one raw message about it. Progress needs a tool that sends some, and cancellation a read-only tool that takes half a second or longer; without one the row is SKIPPED. A subscription is opened and closed, but vetto causes no change, so change notifications are not tested. Over HTTP a subscription is not opened, and a call that is still running is not cancelled: those rows say so.
- **HTTP transport rules, DNS rebinding, login metadata**: a row each, only for a server at an address. The first one is about status codes, headers and sessions. DNS rebinding is SKIPPED when the server is not on this computer. Login metadata is about what a client can find out before it logs in, and SKIPPED when the server let vetto in without a header. vetto itself cannot log in: that is the row OAuth login.
  A server that is not on this computer gets no messages that break the protocol, and the row for raw messages says so. `--broken-messages` sends them all the same.
- **Secrets in the environment**: always a row. TESTED means that the server got vetto's random value and vetto looked for it in every message. When a tool says that it returns environment variables, the row names it. SKIPPED when vetto cannot know that the value arrived: over HTTP, or behind `docker run`, a script or a proxy ([why](techniques/security.md)).
- **`readOnlyHint` and `idempotentHint`**: a row only in a container of vetto (`--sandbox docker`), where vetto can look at what a call left behind ([more](safe-writes.md)).
- **Hidden text and orders in definitions**, **definitions compared with the lock file**: a row each. The second one needs `--baseline`, and names the items that change by themselves, because a change there cannot be seen ([more](techniques/definitions.md)).
- **Other features**: sampling, tasks and OAuth login always have a row, whether or not the server declares them, plus every other capability it declares (extensions).
- **Protocol versions**: a scan uses one version, the newest that both sides speak. Other versions the server names in `server/discover` get a row. If there is no version in common, that row is all there is, the verdict is NO DATA and the exit code is 4.

Capabilities a server does not declare have no row. The line under the table names them.

## Why something was skipped

| Reason | What changes it |
|---|---|
| vetto cannot tell whether it only reads (no annotation, and a name such as `convert`) | `--allow-tool <name>` if it does |
| only its description says that it reads | `--allow-described` if that is true ([why](limits.md#tools-that-are-skipped-although-they-only-read)) |
| may change data | `--sandbox docker` for a server that vetto starts, `--sandbox account` with a test account ([how](safe-writes.md)), `--allow-side-effects` with data you can lose, or `--allow-tool <name>` if it only reads, as `get_order` may do ([why](limits.md#tools-that-are-skipped-although-they-only-read)) |
| may delete data | `--sandbox docker` for a server that vetto starts, `--sandbox account` with a test account, or `--allow-destructive` with data you can lose |
| on a test account: may act on more than one item, may reach people, or its name does not say what it does | the row says which. For an unclear name: a scenario that names the tool |
| on a test account: vetto has no item of its own for it | a create tool whose answer has an id that [vetto can tell is its own](safe-writes.md), or `examples:` for what the create tool needs |
| in a container: it needs the network, or a program, file or permission that the container does not have | `--network` for the first. For the others, a test account |
| `--sandbox docker` was asked for and there was no container | the row says why: no Docker, a `docker run` command, an address, only a Dockerfile |
| slow by design | `safety.tool_allowlist: ["name"]` |
| listed in `safety.tool_denylist` | remove it from the list |
| no answer in time | `--timeout <seconds>` |
| the time limit ended first, or left out some checks | `--full` |
| no case for it in the selected techniques | drop `--techniques` |
| one scan tests 50 resources, templates or prompts at most | `runs.max_listed_items: <number>` |
| no read-only tool took 0.5 s or longer (cancellation), or none sent progress | arguments under `examples:` that make one do so |
| the server may not have got the value (secrets in the environment) | a command that starts the server itself; for Docker `-e VETTO_CANARY_SECRET` after `docker run` |
| there is no lock file to compare with, or it is from vetto 0.2 | `vetto lock`, then `--baseline vetto.lock.json` |
| no tool that was called asked for it (roots, elicitation) | before 2026-07-28: `runs.offer_client_features: true` |

## In run.json

```json
"surface": {"protocol_version": "2026-07-28", "handshake": "server/discover", "capabilities": {"tools": {}}, "...": "..."},
"coverage": [
  {"kind": "tool", "name": "delete_note", "status": "SKIPPED", "reason": "may delete data",
   "unlock": "--sandbox account (a test account), or --allow-destructive (throwaway data only)", "detail": "annotation destructiveHint=true"}
]
```
