# Decision Table Testing

**The idea.** Some inputs follow rules: "if `format` is `csv`, then `delimiter` is required, else `indent` is". A decision table lists each combination of conditions and the outcome it must lead to. You then test one row per rule, and the rows that break a rule. Bugs hide in the rules that only fire sometimes: the server forgets the `else`, or accepts an input that matches two choices at once.

**Where vetto gets the rules.** From the tool's own JSON Schema, at the top level and in each part of a top-level `allOf`:

| Schema | Rows tested |
|---|---|
| `if` / `then` / `else` | condition holds and `then` is met; condition holds and `then` is broken; condition fails and `else` is met; condition fails and `else` is broken |
| `oneOf` | each branch on its own; the first two branches at once; no branch at all |

A rule is broken by leaving out a field it requires, or by giving one of its fields another allowed value. A row that cannot be built (a condition that can never be false, for example) is left out. Conditions nested inside a property are not covered yet.

**Expected result.** Decided by the schema: a row the schema allows must be accepted, a row it forbids must be rejected cleanly. A crash, a stack trace or an error without `isError` is a finding. The number of calls is capped by `runs.max_cases_per_tool`.

**Example finding.**
```
HIGH  lookup_user · oneOf branches 1 and 2 at once
Expected: reject ({'id': 5, 'email': 'qa.tester@example.com'} is valid under each of {'required': ['id']}, {'required': ['email']})
Actual:   accepted, returned the user found by id and ignored email
```
