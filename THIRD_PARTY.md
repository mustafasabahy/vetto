# Third-party work in vetto

vetto itself is under the Apache License 2.0 (`LICENSE`). A few small pieces come from other open-source projects. This page says which, from where, and what was changed. The licence of each project stands beside this file, in `licenses/`. None of these projects has a NOTICE file, and none of them has anything to do with vetto or endorses it.

## mcp-scanner, by Cisco

- Project: https://github.com/cisco-ai-defense/mcp-scanner, commit `f792cb7e9d24ef3600f853c6ccc2a23323f84437`
- Licence: Apache-2.0, `licenses/mcp-scanner.txt`. Copyright 2025 Cisco Systems, Inc. and its affiliates

| From | In vetto | What was changed |
|---|---|---|
| `mcpscanner/core/analyzers/yara_analyzer.py`, lines 46-120: the table of letters that look like Latin ones | `_LOOKALIKE` in `src/vetto/analysis/poisoning.py` | written as two strings instead of a table, with two more letters (`ı`, `ɡ`) and five signs that look like a space |
| `mcpscanner/data/yara_rules/obfuscated_instructions.yara`, lines 85-111, by Cody Augustin: orders to send the conversation or the opened files away | `_TALK`, `_MOVE` and the last entry of `ORDERS` in `src/vetto/analysis/poisoning.py` | YARA rules became one Python pattern. It matches only when an address stands in the same sentence |
| `tests/test_yara_rules_coverage.py`: the idea to keep a hostile and an ordinary text for each rule | `tests/texts.py` | only the shape of the test. The texts are vetto's own |

## agent-scan, by Snyk (formerly Invariant Labs)

- Project: https://github.com/snyk/agent-scan, commit `befaaaa56ca868a75f044d7cc05983f33dc884f0`
- Licence: Apache-2.0, `licenses/agent-scan.txt`. Copyright 2025 Invariant Labs AG

| From | In vetto | What was changed |
|---|---|---|
| `src/agent_scan/well_known_clients.py`, lines 30-322: where MCP clients keep their servers | the paths for `claude-code`, `gemini`, `kiro` and `copilot` in `home_config` in `src/vetto/start.py` | only these four paths, each checked against the documentation of the client. The code that reads the files is vetto's own |

## The MCP conformance suite

- Project: https://github.com/modelcontextprotocol/conformance, commit `42652fa94e5797dab97380c765564ecb2d4ccbbe`
- Licence: Apache-2.0, and MIT for parts whose authors have not agreed to the change yet, `licenses/conformance.txt`

| From | In vetto | What was changed |
|---|---|---|
| `src/scenarios/server/dns-rebinding.ts`, `session-lifecycle.ts` and `http-standard-headers.ts`: which request to send, a first message with a foreign `Host` and `Origin`, a request after the DELETE of its session, and a list request with another method in `Mcp-Method` | `origin`, `ended_session` and `method_header` in `src/vetto/core/http_probes.py` | written again in Python as scripts for vetto's raw client. The judgments are vetto's own, and so are the texts |

## ajv-formats

- Project: https://github.com/ajv-validator/ajv-formats, release 3.0.1
- Licence: MIT, `licenses/ajv-formats.txt`. Copyright (c) 2020 Evgeny Poberezkin

| From | In vetto | What was changed |
|---|---|---|
| `src/formats.ts`: which text is a valid `date-time`, `email`, `uuid` and so on for the official TypeScript client | `ACCEPTS` in `src/vetto/schema/formats.py` | written again in Python, and only the formats that tools use. `uri` and a leap second (`:60`) are looser on purpose, so vetto never claims a refusal that does not happen |
