# Concurrency

A real client may send the same call twice at once (a retry, two tabs, two agents). vetto sends the same read-only call several times at the same moment, in one session, and checks that the server stays alive and does not answer with a raw exception.

- Only read-only tools are used, so nothing is written twice.
- `runs.concurrency` sets how many identical calls go out at once (default 4).
- `runs.concurrency_stress: false` turns the technique off, for servers backed by a rate-limited public API.

A failure replays with `vetto replay '<server>' '<steps>' --concurrent`.
