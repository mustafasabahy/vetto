# Design decisions

**Name: vetto.** The working name was `agentqa`, which is already taken on PyPI. "Exam" also says what the tool does: it grades.

**Deterministic oracles first.** An LLM judge is slower, costs money and can be wrong. Everything that can be decided from the schema, the process or the trace is decided there. The LLM judge is an optional layer for meaning.

**The schema is the specification.** "Valid" means valid per the tool's own JSON Schema, checked by `jsonschema` with format checking. vetto does not guess what a tool should accept. When the schema cannot tell (an id that must exist, a file that must be real), the expectation is `any` and only robustness oracles apply, unless real values are given under `examples:` in the config.

**Baseline calls.** Before testing a read-only tool, vetto calls it once with its base input. If the server rejects that (a made-up city or file), "must accept" checks for the tool are skipped and the report says how to provide real test data. This removed most false positives during development.

**Control calls for metamorphic relations.** The source input is sent twice. If it does not agree with itself, the tool is non-deterministic and the relation is skipped instead of reported.

**The MCP client runs in its own task.** A server under test will crash and hang; that is the point. The SDK client lives in a worker task the runner talks to through a queue, so cancellation and cleanup after a crash stay contained and a fresh worker is started.

**Safe by default.** Tools that may write or delete are not called unless allowed, risk comes from annotations first, payloads are harmless proofs.

**Findings are grouped into root causes.** Many failing cases usually share one bug. Grouping by tool, failing oracle and normalized message keeps the report readable.

**No letter grades.** Earlier versions graded A to F, with a critical finding capping the grade at D. A grade still averages: 49 passing boundary cases make one crash look like a C. The verdict and the count of proven findings say what matters, so the grade, the grade column and the grade badge are gone. The badge says `contract: passing` or how many proven findings there are.
