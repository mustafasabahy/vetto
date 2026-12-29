# How often is vetto wrong?

**Nobody has measured it.** There is no number here that says "vetto is right in so many cases out of 100". That would need many servers chosen at random, and people who do not know vetto to judge every finding. What follows is smaller: what ran, what came out, and what it does not show.

Where a part names no other version, its numbers about servers are for vetto 0.3.0, from 27 December 2026. 0.4.0 has the same checks and rules, and 0.4.1 only words one finding differently. 0.5.0 adds no check, judges some answers more mildly, and calls fewer tools. 0.6.0 adds no check either, and judges some more answers mildly. With 0.6.0 the first two rows were run again, on 29 December 2026: the same numbers. The first two rows below can be run again from the repository.

## Servers that are right: does vetto leave them alone?

| Servers | Checks decided | Fails | Notes | Command |
|---|---|---|---|---|
| six official reference servers: everything, filesystem, memory, sequential-thinking, git, time | 2,353 | 0 | 8 | the workflow [official-servers](../.github/workflows/official-servers.yml), with the versions it names |
| twelve servers that offer nothing, on six releases of the official Python and TypeScript SDKs | 349 | 0 | 0 | `bash .github/official-servers/empty.sh DIR OUT` |
| sixteen small ordinary servers with a few tools, on twelve releases of the official Python, TypeScript and Go SDKs | 1,254 | 0 | 29 | by hand, not in the repository |

The 8 notes on the official servers: six times a tool of `git` takes `"7"` for 7, or `"true"` or 1 for true. Once `git` refuses a value that its own schema lists. Once `edit_file` of `filesystem` refuses to replace a text that is not in the file. That is right, and vetto could not know it. The 29 on the ordinary servers: habits of the SDKs, such as `"7"` for 7, an internal error for an unknown prompt, or, with the Go SDK, a process that ends after a line that is not JSON.

A fail on one of the first two rows stops the release. It counts as a mistake of vetto until somebody shows that it is not.

## Servers with mistakes: does vetto find them?

[BUGS.md](../BUGS.md) lists 181 mistakes that were built into small test servers, one in each row. The tests assert that each one is found. 13 more rows are servers without a mistake that must get no finding at all, and some of these were built to lead vetto astray. All 1,939 tests of the repository pass (`uv run pytest`). 23 of them need Docker or a TypeScript package and run in the workflows, the other 1,916 on any computer.

These servers were written by the author of vetto, for the rules of vetto. So this shows that the rules do what they were made for, not that they find the mistakes of others.

## Twenty servers of other people

In December 2026, vetto scanned 20 widely used servers that other people wrote. Each one ran in a throwaway container, without a key, and only its tools that read were called. We publish totals only, and no names.

| | |
|---|---|
| scanned | 20 |
| started without a key or another setting | 14 |
| fails on those 14, first version we tried | 3 servers with a fail. We read all three, found the rule wrong or too harsh each time, and changed the rule |
| fails on those 14, last run (commit `e940a19`, just before 0.3.0) | 0 |

What this does not show:

- The servers were chosen because many people use them, not at random. Servers that are used a lot are in better shape.
- Without a key, a server in front of an account answers little. Several of them were hardly tested.
- We judged the findings ourselves. The authors of the servers did not.
- **Two checks had nothing to find there.** None of the 20 gave the bare answer "Error executing tool", and none broke a `format`. So the check for a [hidden crash](oracles.md#an-error-that-hides-a-crash) and the check for a [broken format](oracles.md#output-that-breaks-only-a-format) were seen at work only on servers made for the purpose.
- No server at an address was among them. See the next part.

## A hundred servers of companies

On 28 December 2026, vetto scanned 100 MCP servers that companies publish: two lists of 50 that we put together. Each one ran in a throwaway container, without a key, and with the code between 0.4.1 and 0.5.0 (commit `7427737`). Totals only here, and no names.

| | |
|---|---|
| scanned | 100 |
| started | 83, one of them only with an older library. The other 17 want a key or a login |
| tools that vetto called | 809 of 1,406 |
| tools that gave a good answer at least once | 457 |
| servers with a fail | 12. At 9 we found the cause in their code. At 2 we saw it happen and did not find the cause. At 1 it was a detail that is not worth a report |
| servers with a real problem, with its cause in the code | 13: these 9, 2 where vetto only had a note, and 2 that did not start |
| looked at, and not a fault of the server | 2: once our own setup was wrong, and once the server was right to refuse |
| mistakes of vetto that came out | 7 kinds, all corrected in 0.5.0. The worst two: it believed a tool that said it only reads and that sends something, and it said READY to 8 servers where fewer than one in four of the called tools did their work |

Of the 13, somebody else had reported one before, and the authors of another had already corrected it in code that was not published yet. We reported 7 in public on the same day. One day later, the team of one server had a fix in review, a volunteer had sent one for another, and none was out yet.

What this does not show:

- We chose the servers. They are no random sample, so "13 of 100" says nothing about MCP servers in general.
- Without a key, most of what these servers do was not tested. A server without a finding is fine only in what was tried.
- We judged the findings ourselves, with the help of an AI model. The authors have not.
- We did not read every note. How many of them are wrong is not known.

## Servers at an address

On 27 December 2026 vetto scanned 29 setups of small ordinary servers over HTTP, by hand and on one computer. 13 were on the official Python SDK (1.10 to 2.4.1), 13 on the official TypeScript SDK (1.13 to 2.6), 10 of them examples that come with it. The others were the official server "everything", and two servers behind a small proxy. They ran with sessions and without, and answered with JSON or with event streams.

| | |
|---|---|
| checks decided | 2,752 |
| fails with the first rules | 1: an example of the TypeScript SDK 1.17 answers 400 and not 404 for a session that ended. We made that rule a note. The same example of 1.13 and 1.24, scanned after that, does it too |
| fails with the rules of 0.3.0 | 0 |
| notes | 42, all of them habits of the SDKs |

vetto also had a wrong note for each server on the Python SDK 1.30. That is fixed. Servers in other languages were not compared, and no server on the internet was.

## Why a fail can be believed

A fail is something vetto saw, never something it concluded: the process ended, a call and a health check both got no answer, an internal error came back, the output broke the schema of the tool, a sentence of the MCP specification with MUST in it was broken, a harmless payload was carried out. The whole list is in [oracles.md](oracles.md#fail-and-note). Before a fail is reported, the same thing has to happen again in a fresh start of the server (for the first 40 fails of a scan). If it does not, it becomes a note. A crash is the exception: it stays a fail, and the report says that it may depend on earlier calls.

Notes are checked far less. Read them as hints.

Found a fail that is wrong? [Open an issue](https://github.com/mustafasabahy/vetto/issues) with the `vetto call` line from the report. It becomes a test.
