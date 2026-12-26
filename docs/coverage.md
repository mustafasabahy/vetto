# The coverage table

A report that only lists findings hides what was never tried. So every report ends with one row for each thing the server declares, and what vetto did with it.

| Status | Meaning |
|---|---|
| **TESTED** | At least one request was sent for this item in this run, and a rule judged the answer. |
| **SKIPPED** | Not tested in this run. The row says why, and the one flag or `vetto.yaml` line that changes it. |
| **NOT SUPPORTED YET** | vetto has no check for it. |

It is in the terminal, in `summary.md` (so also in the GitHub job summary) and in `run.json` under `coverage`, where each item has its own row. The terminal and `summary.md` put items with the same status and reason on one line. There is no percentage and no grade: "80% covered" would hide which 20% was not.

## What gets a row

- **Lists**: `tools/list`, `resources/list`, `resources/templates/list` and `prompts/list`, when the server declares the capability. `tools/list` is always asked for. TESTED means that vetto followed the list to its last page, or reported why it could not.
- **Tools**: one row each. A tool is TESTED only if a call to it was judged. If it refused every call, the row says so: only its error handling was tested, and real arguments under `examples:` change that.
- **Resources, resource templates, prompts**: one row each. vetto lists them, and does not read or get them yet, so they are NOT SUPPORTED YET.
- **Features**: subscriptions, elicitation, sampling, multi round-trip requests, tasks, roots and OAuth login always have a row, whether or not the server declares them, plus every other capability it declares (logging, completions, extensions).
- **Protocol versions**: a scan uses one version, the newest that both sides speak. Other versions the server names in `server/discover` get a row. If there is no version in common, that row is all there is, the verdict is NO DATA and the exit code is 4.

Capabilities a server does not declare have no row. The line under the table names them.

## Why a tool was skipped

| Reason | What changes it |
|---|---|
| may change data | `--allow-side-effects`, against a sandbox |
| may delete data | `--allow-destructive`, against a sandbox |
| slow by design | `safety.tool_allowlist: ["name"]` |
| listed in `safety.tool_denylist` | remove it from the list |
| no answer in time | `--timeout <seconds>` |
| no case for it in the selected techniques | drop `--techniques` |

## In run.json

```json
"surface": {"protocol_version": "2026-07-28", "handshake": "server/discover", "capabilities": {"tools": {}}, "...": "..."},
"coverage": [
  {"kind": "tool", "name": "delete_note", "status": "SKIPPED", "reason": "may delete data",
   "unlock": "--allow-destructive (sandbox only)", "detail": "annotation destructiveHint=true"}
]
```
