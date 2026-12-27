# Design decisions

**Name: vetto.** The working name was `agentqa`, which is already taken on PyPI.

**Facts only.** A finding is something observed: a crash, a hang, a raw exception, a broken `outputSchema`, an executed payload, input the schema forbids that was accepted. Earlier versions also tested agents with an LLM judge, inferred state machines from tool names, and read "Error" in result text as a failure. On real servers most of those findings were wrong, so they were removed (the last version with them is tagged `archive/pre-cut`). Tools in the same space that people trust work the same way: `isError: true` is a healthy answer, and timing alone is never a failure.

**The schema is the specification.** "Valid" means valid per the tool's own JSON Schema, checked by `jsonschema` with format checking. vetto does not guess what a tool should accept. When the schema cannot tell (an id that must exist, a file that must be real), the expectation is `any` and only robustness oracles apply, unless real values are given under `examples:` in the config.

**Baseline calls.** Before testing a read-only tool, vetto calls it once with its base input. If the server rejects that (a made-up city or file), "must accept" checks for the tool are skipped and the report says how to provide real test data. This removed most false positives during development.

**The MCP client runs in its own task.** A server under test will crash and hang; that is the point. The SDK client lives in a worker task the runner talks to through a queue, so cancellation and cleanup after a crash stay contained and a fresh worker is started.

**Safe by default.** Tools that may write or delete are not called unless allowed, risk comes from annotations first, payloads are harmless proofs.

**Findings are grouped into root causes.** Many failing cases usually share one bug. Grouping by tool, failing oracle and normalized message keeps the report readable.

**A specification rule needs a quote and a version.** vetto fails a server for the MCP specification only when a MUST of the version it negotiated is broken, and the finding prints the sentence. The catalog is [spec-rules.md](spec-rules.md), the active rules are in `src/vetto/rules.py`, and a test compares the two. A SHOULD is a note. When vetto is looser than the text (structured data that is in the text in other words), the catalog says so.

**Show what was not tested.** Every declared item has one row in the [coverage table](coverage.md): tested, skipped with the way to change it, or not supported yet. No percentage, for the same reason as no grade.

**Resources, prompts and completion go through the same path as tools.** A request for one of them is a tool call with another method, so confirming, replaying, grouping and coverage work without a second version of each. The case id leaves the method out for `tools/call`, so ids from 0.2 did not change.

**`-32603` is a fail only where the server could have done better.** The official SDKs turn any exception into `-32603`, and answer some wrong inputs with it before the server's own code runs. So for a prompt argument of the wrong type only a crash or a hang counts. A missing prompt argument, an unknown prompt and any value vetto made up give a note. A uri that cannot exist is a fail from 2026-07-28 on, because the specification says which code it must get. An ordinary server on the official SDK (`tutorial_server` in the bug zoo) must get no fail.

**The client declares nothing it does not need.** A client that declares roots or elicitation may be shown other tools. So the scan declares neither, and only at the end calls the tools that asked for one, with a client that declines. It never offers a real folder, an invented answer or user data.

**Messages are read before the SDK reads them.** An SDK repairs, drops or refuses what is wrong, so a check on its objects cannot see it. vetto looks at the bytes in both directions of every connection, and holds one result per rule for the whole scan, not one per message.

**The raw client plays scripts.** Each message the SDK refuses to send is a small JSON list that `vetto replay --raw` takes too, so a finding can be repeated by hand. The server starts with the same command, environment and folder as the scan, after the same question, and never while another copy of it runs. Scripts that should do no harm share one server process, because starting a server costs more than the script. Whatever does not go well there is played again alone, and only that counts.

**The client's mistake is not the server's bug.** What a server says after a message that breaks the protocol is not a sample of how it speaks: the TypeScript SDK 2.6 answers in the older shape after a request for an unknown version. So those messages get a server process apart, and only the rule they are about is judged.

**What an SDK does is not the author's bug.** Before a rule could fail a server, it ran against ordinary servers on the official Python, TypeScript and Go SDKs, for each version they speak. Where an SDK breaks a rule by itself, or lets a server break it without a word, the rule is a note that names the SDK, also when the specification says MUST (`CAP-LOG-001`, `LC-CAP-001`, `META-002`). SDKs for other languages were not tried.

**No letter grades.** Earlier versions graded A to F, with a critical finding capping the grade at D. A grade still averages: 49 passing boundary cases make one crash look like a C. The verdict and the count of proven findings say what matters, so the grade, the grade column and the grade badge are gone. The badge says `contract: passing` or how many proven findings there are.

**A command vetto did not get from the user needs a yes.** A package name runs code from a registry, and a config file is a text that anyone may have sent. So both are shown first, with control characters made visible. A word that may decide which code runs is never masked, even when it looks like a key: a package can be named like one. What is masked is counted, and a value from the user's shell is shown by its name. A command the user typed runs without a question.

**vetto goes into the container with the server.** With `--sandbox docker` the part on your computer only makes the container, copies the report out and removes it. The scan runs inside, with the server as an ordinary child process, so the raw messages, the log, the confirmation of a fail and the random value for secrets work as they do outside. The price: a hostile server could change the report. So the docs say that this is for your own server and does not contain malware.

**Two signs open the container mode.** Every tool may be called only when a variable that vetto sets names the container it runs in, and the container marks itself as one. A variable that somebody left in a shell opens nothing, and neither does a development container with a real project in it.

**An error that the container caused is not the server's.** The kernel counts what the container refused: a connection without a network, a process over the limit, a program killed for memory. When such a count moved during a call, or the answer names a program or a file that only the container lacks, the call is not judged and the coverage table says why.

**A broken `readOnlyHint` is a note.** That a file changed is a fact. That the change matters is not: caches, logs, counters and dates change while reading, and vetto recognises them by their shape only.

**In doubt a value is a secret.** Everything in a server's `env`, headers, arguments and URLs is masked unless it is plainly a path, an address or one short word. A masked region name costs nothing, a leaked key does. The verdict never depends on the masking: it happens when the report is written.

**A time limit never makes a finding.** A check that was cut off is SKIPPED, not a hang. Per-call timeouts stay the same, because a shorter one would call slow servers broken.

**A cause comes from the last error.** An error further up in the output may have been handled. When the last words of a server that did not start report no failure vetto knows, it says so and shows them.

**A number sent as text is said to be harmless.** The Python SDK turns `"7"` into 7 for every server, so the note is true but tells the author nothing about their code. It stays a note in every report, and comes last on the first screen.

**The first screen says what was seen.** A suggested fix is only given for what a finding shows, and a clean result says "no problems in what it checked", because vetto cannot know more than that.

**On a test account only the answer of a create call says what is vetto's.** Not a name that looks right, not the newest entry of a list. A bare `id` in that answer may be the number of something else, so it counts only after vetto saw it next to its own text. When there is no id, or nothing confirms it, vetto leaves the item and names it. One item too many is a nuisance, a deleted item of a user is damage.

**Missing is not the same as gone.** A list may leave something out for many reasons. Before the delete vetto takes only the get tool's word that an item is gone, and only when the same tool showed it before.

**The same gate stands before every tool call.** The scan, the raw messages, the confirmation and the cleanup all pass `Ledger.refuse`. A mistake in the code that builds a call then leads to a skipped check, not to a write.

**The plan runs the code of the scan.** `vetto plan` puts a stand-in in place of the server and lets the ordinary steps run. A list written by hand would be wrong after the next change.

**An error without a reason proves nothing, a log can.** A server on the Python SDK gives the same bare sentence for a crash and for a deliberate `raise ValueError("no such fruit")`. So the answer alone is a note. The log makes it a fail only when Python itself stopped the tool at a line of the server's own code that is no `raise`, with a type nobody uses to say "not found", and only when it happens again in a new process. What went wrong inside a library stays a note: the author may not be able to fix it.

**What a client refuses is a fact.** JSON Schema leaves it open whether a `format` counts. The official TypeScript client checks it and throws the whole answer away, the Python client does not. So the finding is a fail only for what that client refuses, and names it with its version. A test compares vetto's rules with the real client.

**`vetto call` writes no file.** It prints a block to paste. Writing YAML back would drop the comments that `vetto init` put there.

**A guess from tool names is a draft.** Earlier versions judged create, read, update and delete by their names, and were often wrong. Now vetto writes its guess into `vetto.yaml` as comments, and only a line that a person accepted can fail.

**The first three lines are for somebody in a hurry.** `summary.md` starts with what was found, what to fix first and how much was tested. Notes of one kind are one item, because 40 notes about text in place of a number are one habit of a server and not 40 things to do. Every single finding and its id is in the table below.

**The documents are tested too.** A test compares the output in the README and on the site with what `vetto demo` prints, reads every command in the docs with the real program, and follows every link inside the repository. A job in CI follows the quick start in an empty container.
