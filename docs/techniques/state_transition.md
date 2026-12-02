# State Transition Testing

**The idea.** Systems with state fail on sequences, not single calls. You model the states (does not exist, exists, deleted) and the transitions, then test both valid paths and paths that should be refused.

**How agentexam builds the model.** From tool names and schemas: `create_order`, `get_order`, `update_order`, `delete_order` share the entity `order`; the id returned by `create_*` is captured and fed into the next calls.

**Sequences.**

| Sequence | Expected |
|---|---|
| create → read | read succeeds |
| create → delete → read | read fails (the thing is gone) |
| create → delete → delete | second delete fails |
| create → delete → update | update fails |
| create → update with min-1 / max+1 | the update validates like create does |

The last row combines techniques: boundary values *inside* a state. Validation is often present in `create` and forgotten in `update`.

These sequences need tools that write data, so they only run with `--allow-side-effects --allow-destructive`, against a sandbox.

**Example finding.**
```
HIGH  order · create → delete → read
Actual: Invalid input was accepted silently by 'get_order'. Response: {"id": "ord-1020", ...}
```
