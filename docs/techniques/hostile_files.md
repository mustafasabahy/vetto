# Hostile Files

JSON fuzzing tests the arguments of a tool. For a tool that opens a file, the bigger risk is the file itself. Document parsers have a long history of bugs that only a crafted file triggers.

**Which tools.** Every string field that takes a path: by name (`path`, `file`, `uri`, `document`, `source`), or because its description says it accepts a file path. Fields inside nested objects count too, such as `input.uri`. Fields named like a web address (`url`, `link`) are skipped.

**The files.** vetto writes them under `<report folder>/hostile-files/` and passes their absolute paths. Nothing is downloaded.

| File | What a safe tool does | Finding if not |
|---|---|---|
| XXE in XML and SVG (an entity that points to a local canary file) | ignores the external entity | critical: the canary text comes back |
| Billion laughs (entities nested 10 deep, 10 copies each) | refuses or does not expand | high: more than 1,000 copies of `lol` |
| Zip slip (a member named `../../file`) | keeps every member inside its folder | critical: the file appears outside |
| Zip bomb (about 100 KB that inflates to 100 MB) | refuses or stays within limits | caught by `no_crash` (crash or hang) |
| HTML nested 2,000 levels deep, with a marker at the top and one at the bottom | keeps the deep text, or says it cut it | medium: top marker present, deep marker gone, no error |
| Empty file, truncated PDF, random bytes named `.docx` | a clear error | caught by `no_crash` and `no_stack_trace_leak` |

**Why the deep marker.** A parser with a depth limit is fine. A parser that drops content and still reports success gives an agent half a document that looks whole. That is the bug vetto looks for. It found this exact problem in a real document parser; the maintainers had fixed it a few days earlier.

**Oracle:** `hostile_file_handled`, plus `no_crash` and `no_stack_trace_leak`.
