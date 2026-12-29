# What vetto does not test yet

vetto calls your tools and reports what it saw. This page is about the rest: what it has no check for, what it leaves out on purpose, and what "no problems" does not mean.

## No check yet

| What | What happens today |
|---|---|
| **Does an AI model pick the right tool?** | Not part of a scan, which never asks a model. [`vetto pick`](pick.md) asks one your own questions. For tasks of several steps, use promptfoo or MCPJam |
| Login pages (OAuth) | On a terminal, vetto opens the login page in your browser and goes on with the token it gets ([how](login.md)). In CI give it a token with `--header`. The login itself is not tested: vetto only reads where a client could log in |
| The old HTTP+SSE transport | vetto cannot connect to it. Serve the server over Streamable HTTP |
| Sampling and tasks | no check. The coverage table says NOT SUPPORTED YET |
| A tool that asks the user a question, or asks for a folder | vetto declines. What the tool does with a real answer is not tested |
| Change notifications | vetto opens a subscription and closes it, but changes nothing, so no notification comes |
| Many users at once | vetto sends the same call a few times at the same moment. That is no load test. For a server on your computer there is `vetto load` ([how](load.md)) |
| Speed | a slow answer is never a finding. A call without an answer in time is SKIPPED |
| Known bad packages | A scan does not look at them. `vetto packages` asks `pip-audit` and `npm audit` ([how](packages.md)) |

## A server at an address

The rules for raw messages over HTTP were compared with servers on the official Python and TypeScript SDKs, on one computer ([the numbers](precision.md#servers-at-an-address)). They were not compared with servers in other languages, on other frameworks, or at a hosting company. If one of them fails such a server without a reason, [open an issue](https://github.com/mustafasabahy/vetto/issues).

Four things stay a note there, even when the server breaks a MUST: no look at the `Origin` header, another status than 404 for a session that ended, another error for a wrong `Mcp-Method` header, and how a client finds the login. An official SDK or its example does the first two by itself, the official tests call the third a SHOULD, and a login is optional.

Three more things are different at an address:

- vetto cannot restart the server, so the second look at a fail goes to the same server.
- A server that is not on this computer gets 10 requests a second at most, and no message that breaks the protocol.
- When the server answers HTTP 500 without an MCP message, the check is SKIPPED: a proxy in front of it can send that too. So a server that stops working in the middle of a scan can end with many checks SKIPPED, and no fail.

## Tools that are skipped although they only read

vetto calls only tools that read. It goes by what the server says about the tool (`readOnlyHint`) and then by the name. Some names can be read in two ways: in `get_order` the word "order" is a thing, but "order" is also something you do. When in doubt, vetto does not call the tool. `find_order`, `order_status`, `get_post` and `show_book` are skipped for the same reason.

When only the description says that a tool reads or works something out ("Validate a form", "Returns the version"), vetto leaves it out and counts it. A sentence can say more than vetto understands: "Verify a user, giving them the blue badge". If these tools do only read, `--allow-described` adds all of them (`safety.allow_described` in `vetto.yaml`). vetto then names each one before the checks start, and `safety.tool_denylist` leaves one out. A tool with a word about a change in its name, its description or its parameters is never one of them.

`readOnlyHint: true` is believed, except where the name says the opposite: a name that deletes (`delete_note`), and a name that sends something or agrees to something (`send_feedback`, `submit_form`, `accept_terms`). Such a call may change nothing on the server and still reach somebody.

The coverage table lists every such tool. If it only reads, say so:

```bash
vetto scan "python my_server.py" --allow-tool get_order
```

Repeat the flag for more tools, or list them under `safety.tool_allowlist` in `vetto.yaml`. If the server is yours, `readOnlyHint: true` on the tool is better: then every client knows it.

## What "no problems" does not mean

- **It is no promise that the server is free of bugs.** vetto knows what your schema says and what the MCP specification says. It does not know that a price should be 12 and not 21. For that, write down calls with a known answer (`expect:`, see [safe-writes.md](safe-writes.md)).
- **It covers only what is TESTED in the [coverage table](coverage.md).** A tool that refused every call was tested only for how it refuses.
- **Hidden orders in descriptions are found by known English phrases and hidden characters.** A new wording is not seen.
- **`--sandbox docker` protects your computer from the mistakes of your own server.** It does not hold back malware.

How often vetto itself is wrong, and how it looks for that, is on [another page](precision.md).
