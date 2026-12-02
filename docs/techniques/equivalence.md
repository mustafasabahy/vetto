# Equivalence Partitioning

**The idea.** Inputs fall into classes that the system should treat the same way. Testing ten values from one class tells you little more than testing one. So you pick one representative per class, valid and invalid.

**Classes agentexam derives.**

- Each `enum` value is its own valid class; a value outside the enum and a case variant (`METRIC` for `metric`) are invalid classes.
- String classes: empty, whitespace only, Arabic / RTL text, emoji, very long.
- Formats: a correct `date`, `email`, `uri`, `uuid`, and a wrongly formatted one (`15/03/2026`).
- Ranges: a value well inside, far below and far above.
- Optional fields present and absent.

**On agents: classes of users.** The same valid request is written as different kinds of users would write it: polite, impatient, confused, non-native English and (with the LLM writer enabled) Arabic. Every class of user deserves the same correct action.

**Example finding.**
```
HIGH  get_forecast · units: enum case variant 'METRIC'
Actual: Invalid input was accepted silently by 'get_forecast'.
```
