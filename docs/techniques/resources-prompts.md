# Resources, prompts and completion

Tools are not all a server offers. These three techniques read the rest: `resources` (with resource templates), `prompts` and `completion`. Everything they send is a read, so they need no `--allow` flag.

A value vetto makes up (`example` for a file name) may be refused, and that is not a finding. A crash or a hang is. A JSON-RPC internal error (`-32603`) for such a value is only a note: vetto cannot know whether the value does not exist or something else went wrong, such as a missing API key.

The same code for something that is listed is a fail, except when the error says that something around the server is missing: no network, a service or a program that does not run, a key that is not set. That is a note, because vetto cannot tell whether it works where these things are there.

## Resources

| What vetto sends | Fail | Note |
|---|---|---|
| `resources/read` of every listed resource | crash, hang, `-32603`; a `blob` that is not base64 (`RES-SEC-002`) | it is refused although it is listed; the uri that comes back is not the one asked for; another `mimeType` than the list says; an image sent as `text` |
| every template, filled with usable values | the same, but `-32603` only for values that come from `examples` or from a listed resource | the same; `-32603` for made-up values |
| each template variable: empty, `0`, `-1` | crash, hang | `-32603` |
| each template variable: a path traversal, and the [payloads](security.md) that fit its name | the payload ran, and its proof came back | |
| a uri that does not exist | crash, hang; on 2026-07-28 also a code other than `-32602` (`RES-ERR-002`), the old code `-32002` (`RPC-CODE-002`), an empty `contents` (`RES-ERR-003`) | on older versions: an answer or an odd code (`RES-ERR-001`) |
| nothing, the list is enough | a uri whose scheme breaks RFC 3986, such as `my_notes://` (`RES-URI-001`) | |

"Not found" changed in 2026-07-28: before, the code was `-32002` and only a SHOULD; now it is `-32602` and a MUST. vetto follows the version the server negotiated. On older versions it accepts both codes, and also the code `0` that version 1 of the official Python SDK sends for every such server.

The official SDKs turn any exception in a resource function into `-32603`. So "no such note" needs an error of its own: `ResourceNotFoundError` in the Python SDK, a `-32602` error in the TypeScript SDK.

## Prompts

| What vetto sends | Fail | Note |
|---|---|---|
| `prompts/get` with the required arguments, then with all of them | crash, hang; an image or audio block that is not base64 or has no valid `mimeType` (`PRM-IMG-001`, `PRM-AUD-001`); `-32603` when vetto did not make the values up | a message without a usable role or content; `-32603` for made-up values |
| one required argument left out | crash, hang | a normal answer, or another code than `-32602` (`PRM-ERR-002`) |
| each argument: empty, `0`, `-1` | crash, hang | `-32603` |
| an unknown argument; a number, `null` or a list instead of text | crash, hang | nothing: official SDKs answer `-32603` here before the server's own code runs |
| each argument: the [payloads](security.md) that fit its name | the payload ran, and its proof came back | |
| a prompt that does not exist | crash, hang | a normal answer, or another code than `-32602` (`PRM-ERR-001`) |

A payload that is only repeated in the prompt's text is not a finding. Prompts repeat their arguments; that is what they are for.

The official Python SDK 2.0 to 2.3 answers `-32603` for an unknown prompt and for a missing argument, whatever the server does. 2.4 fixed it. So this is a note, which says that an update fixes it: a fail would blame a correct server for its SDK.

## Completion

Only when the server declares the `completions` capability. For each prompt argument and template variable, vetto asks with an empty prefix, one letter, and 4,000 characters. It also asks for a prompt and a template that do not exist.

- Fail: crash, hang, `-32603`.
- Note: more than 100 values (`CMP-MAX-001`), or values that are not text.
- No values is a correct answer.

vetto also uses the first value a server suggests as a usable argument for its prompts and templates. That is why some are tested with real data without any configuration. Reports show such a value as `<harvested:value>` when it has 6 characters or more, unless `harvest.show_values` is true.

## Real values

A template like `note://{id}` is only tested in depth with an id that exists. Put one under `examples`, by prompt name or uriTemplate:

```yaml
examples:
  greet: {who: "Ada"}
  "note://{id}": {id: "42"}
```

Until then the coverage table may say "error handling only: the server refused every request".

`--example id=42` goes to every tool, prompt and template that takes an `id`, and one value need not fit them all: a tool may take the path `notes/a.md`, while the template `file://{+path}` needs a whole one. When the server refuses your example, the note says so and shows the value. Check that first. When only some of the values come from you and vetto made up the others, a refusal is no finding.

## Limits

- One scan tests at most 50 resources, 50 templates and 50 prompts. The rest are SKIPPED in the [coverage table](../coverage.md). `runs.max_listed_items` changes the number.
- After three cases in a row without an answer, vetto stops sending that method, because each one costs a full timeout.
- `safety.tool_denylist` also takes a uri, a uriTemplate or a prompt name.
- A template that is not valid RFC 6570 is SKIPPED with the reason.

Not tested: resource subscriptions and change notifications, whether the text of a resource or prompt is correct, `annotations` and `size` of a resource, and whether a completion fits what was typed.
