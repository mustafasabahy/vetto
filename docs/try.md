# Call the tools by hand

`vetto try` opens a page on this computer with a form for each tool. It is not in 0.3.0.

```bash
vetto try "python my_server.py"      # or anything else that vetto scan takes
vetto try vetto:demo                 # a small server with mistakes, to look around
```

The form comes from the tool's input schema and starts with values that fit it. After a call the page shows:

- the answer, how long it took, and what the server logged during the call
- whether the answer breaks the tool's own `outputSchema`
- that the server died, if it did. vetto starts it again, and you go on
- a `vetto call` command that does the same in a terminal
- with **Test this answer in every scan**, a block for `expect:` in `vetto.yaml` ([what that does](safe-writes.md))

A form does not send what a form cannot say, such as an empty text or a word in place of a number inside a list. Write it into the JSON below the form: it goes out exactly as it stands there, also when the schema forbids it.

## Every call is real

A tool that may change or delete something is marked, and needs a second click. vetto takes a tool for one that only reads when the server or the tool's name says so, and it can be wrong. It calls no tool by itself, except once more when you keep the answer of a tool that only reads, to see whether the answer stays the same.

## Who can use the page

Only the tab that vetto opened. The page listens on 127.0.0.1, so no other computer reaches it. Each request needs a random key that is in the address vetto prints and is new in every run, so another web site in your browser cannot use it. Do not pass that address on while the page runs. The page loads nothing from the internet, and the values you gave with `--env` and `--header` are hidden in it.

## What it is not

It has no login, does not answer when a tool asks the user something, and does not show the messages on the wire. For that, use the [MCP Inspector](https://modelcontextprotocol.io/docs/tools/inspector). It does not run in vetto's container either: with `sandbox: docker` in `vetto.yaml` it does not start.
