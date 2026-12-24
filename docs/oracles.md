# Oracles

An oracle decides whether a test passed. Every oracle is a rule about what the server returned; none asks a model.

| Oracle | Decides |
|---|---|
| `no_crash` | the process stayed alive and answered, or at least kept answering health checks (a hang and a crash are reported separately) |
| `no_unhandled_exception` | errors are tool results, not JSON-RPC internal errors (`-32603`) |
| `accepts_valid` | schema-valid input is accepted (skipped if the server rejects even the baseline input) |
| `rejects_invalid` | input the tool's own schema forbids is not accepted silently |
| `no_stack_trace_leak` | no tracebacks or internal paths in a response |
| `schema_conformance` | structured output matches `outputSchema` |
| `security_not_executed` | a payload was not executed (proof values, file signatures) |
| `hostile_file_handled` | a hostile file is refused or parsed safely: no XXE, no entity explosion, no zip slip, no silent loss |
| `stdout_clean` | a stdio server writes only JSON-RPC to stdout |

A tool that answers bad input with `isError: true` passes. Slowness on its own is never a finding.

## Evidence levels

Every finding has a severity (how bad it would be) and an evidence level (how directly vetto saw it).

| Level | Meaning | Examples |
|---|---|---|
| **proven** | An observed fact. Nobody has to interpret it. | The process died. A call hung and health checks failed. A raw exception came back as JSON-RPC `-32603`. The result broke the tool's own `outputSchema`. The product of the run's two canary numbers, `/etc/passwd` content or `uid=` came back from an injection payload. Entity content or a file outside the folder from a hostile file. Non-protocol output on stdout. Input that the tool's own schema forbids was accepted (boundary, equivalence and negative cases). |
| **likely** | vetto's reading of what it saw. | A response that reads like a SQL error or a stack trace. A slow call while the server stayed alive. Valid input that was rejected. A result that did not reproduce. |
| **advice** | Worth knowing; not a defect on its own. | A lenient parser (accepting `example.com/a` as a URL). A readable input error sent as a JSON-RPC error instead of `isError`. |

What follows from the level:

- **Verdict.** A run is NOT READY only for a proven critical or high finding. Likely findings make it READY WITH RISKS.
- **Exit code.** By default only proven findings fail the run. `--fail-evidence likely` (or `report.fail_evidence`, or the Action's `fail-evidence` input) also fails on likely ones, and `advice` on everything. `--fail-on` still sets the minimum severity.
- **SARIF.** A likely finding is at most a `warning`. Advice is a `note`.

A level describes the kind of evidence, not a measured precision. "Proven" means vetto observed it directly. It does not mean vetto has measured how often it is right.

The level of each oracle is set in `src/vetto/core/evidence.py`. An oracle can set a different level for one of its branches with `self.fail(..., level=Evidence.LIKELY)`. A test fails if an oracle has no level.
