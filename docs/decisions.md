# Design decisions

**Name: vetto.** The working name was `agentqa`, which is already taken on PyPI. "Exam" also says what the tool does: it grades.

**Facts only.** A finding is something observed: a crash, a hang, a raw exception, a broken `outputSchema`, an executed payload, input the schema forbids that was accepted. Earlier versions also tested agents with an LLM judge, inferred state machines from tool names, and read "Error" in result text as a failure. On real servers most of those findings were wrong, so they were removed (the last version with them is tagged `archive/pre-cut`). Tools in the same space that people trust work the same way: `isError: true` is a healthy answer, and timing alone is never a failure.

**The schema is the specification.** "Valid" means valid per the tool's own JSON Schema, checked by `jsonschema` with format checking. vetto does not guess what a tool should accept. When the schema cannot tell (an id that must exist, a file that must be real), the expectation is `any` and only robustness oracles apply, unless real values are given under `examples:` in the config.

**Baseline calls.** Before testing a read-only tool, vetto calls it once with its base input. If the server rejects that (a made-up city or file), "must accept" checks for the tool are skipped and the report says how to provide real test data. This removed most false positives during development.

**The MCP client runs in its own task.** A server under test will crash and hang; that is the point. The SDK client lives in a worker task the runner talks to through a queue, so cancellation and cleanup after a crash stay contained and a fresh worker is started.

**Safe by default.** Tools that may write or delete are not called unless allowed, risk comes from annotations first, payloads are harmless proofs.

**Findings are grouped into root causes.** Many failing cases usually share one bug. Grouping by tool, failing oracle and normalized message keeps the report readable.

**A specification rule needs a quote and a version.** vetto fails a server for the MCP specification only when a MUST of the version it negotiated is broken, and the finding prints the sentence. The catalog is [spec-rules.md](spec-rules.md), the active rules are in `src/vetto/rules.py`, and a test compares the two. A SHOULD is a note. When vetto is looser than the text (structured data that is in the text in other words), the catalog says so.

**Show what was not tested.** Every declared item has one row in the [coverage table](coverage.md): tested, skipped with the way to change it, or not supported yet. No percentage, for the same reason as no grade.

**No letter grades.** Earlier versions graded A to F, with a critical finding capping the grade at D. A grade still averages: 49 passing boundary cases make one crash look like a C. The verdict and the count of proven findings say what matters, so the grade, the grade column and the grade badge are gone. The badge says `contract: passing` or how many proven findings there are.
