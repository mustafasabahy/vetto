# Equivalence Partitioning

**The idea.** Inputs fall into classes that the system should treat the same way. Testing ten values from one class tells you little more than testing one. So you pick one representative per class, valid and invalid.

**Classes vetto derives.**

- Each `enum` value is its own valid class; a value outside the enum and a case variant (`METRIC` for `metric`) are invalid classes.
- String classes: empty, whitespace only, Arabic / RTL text, emoji, very long.
- Formats: correct and wrongly formatted values for `date`, `email`, `uri`, `uuid` and `ipv4` (table below).
- Ranges: a value well inside, far below and far above.
- Optional fields present and absent.

**Format classes.**

| `format` | Valid | Invalid | Invalid, but often repaired (reported low) |
|---|---|---|---|
| `date` | an extreme past and an extreme future date | `15/03/2026` | |
| `email` | plain, with a plus tag | no `@`, no domain, nothing before the `@`, two `@`, a space | |
| `uri` (and `url`) | https URL, URL with query and fragment | `not a url` | no scheme, a raw space |
| `uuid` | lower case, upper case | malformed, one digit short, a non-hex digit | no hyphens |
| `ipv4` | a documentation address | octet 256, three octets, five octets, an IPv6 address | a leading zero (`192.0.2.010`) |

Each invalid value breaks one thing. `123e4567-e89b-42d3-a456-42661417400g` has the right length and the right hyphens, so a server that only counts characters accepts it. The plus tag, the upper case UUID and the query string are the opposite: they are valid, but home-made checks often reject them. Those rejections are reported as medium.

The email check is kept simple on purpose: text on both sides of one `@`, and no spaces. A quoted local part (`"two words"@example.com`) is also valid.

**On agents: classes of users.** The same valid request is written as different kinds of users would write it: polite, impatient, confused, non-native English and (with the LLM writer enabled) Arabic. Every class of user deserves the same correct action.

**Example finding.**
```
HIGH  get_forecast · units: enum case variant 'METRIC'
Actual: Invalid input was accepted silently by 'get_forecast'.
```
