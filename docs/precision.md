# How vetto keeps itself honest

**Status: no measured precision.** vetto does not claim a precision number. It keeps two automatic
checks instead, and both run in CI on every change.

## The two gates

1. **Well-behaved servers get zero fails.** `.github/workflows/official-servers.yml` scans six official
   reference MCP servers at pinned versions (everything, filesystem, memory, sequential-thinking, git,
   time). A single fail there is treated as a vetto bug until shown otherwise. Each server must also
   decide a minimum number of cases, so a scan that tested nothing cannot pass. No `examples` are given,
   so many calls to filesystem and git are refused paths: those count as decided, but they test error
   handling more than the tools' real work.
2. **Planted bugs are still found.** The bug zoo (`fixtures/`, see [BUGS.md](../BUGS.md)) asserts that
   each planted bug is found, and that servers built to tempt the rules (`clean_server`,
   `sneaky_correct`) get nothing.

## Why a fail can be trusted

A fail is only one of these, observed, never inferred: the process died; a call and a health check
both got no answer; JSON-RPC `-32603`; an exact stack trace signature in an error; output that breaks
the tool's own `outputSchema`; non-protocol bytes on stdout; a payload that came back executed. Before
it is reported, the case runs again in a fresh server process (the first 40 fails of a scan), and a fail
that does not happen again becomes a note, unless the process died or hung: that stays a fail, marked as
possibly depending on earlier calls.

## What this does not show

- Both gates are written by vetto's author. The official servers are a fixed, small set, and the zoo
  checks that the rules do what they were built for.
- On those six servers, the previous version of vetto (with interpretation checks) reported 23 findings,
  most of them wrong when reviewed. The current rules report none there across 1,427 decided cases.
  That shows fewer false alarms on these servers, not how often vetto is right elsewhere.
- Notes are not checked by either gate beyond the zoo.

Found a fail that is wrong? Open an issue with the `vetto call` line: it becomes a test.
