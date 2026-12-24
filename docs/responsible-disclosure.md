# Responsible disclosure

vetto can find real security problems in real projects. If you run it against software you do not maintain:

1. **Report security findings privately first.** Use the project's `SECURITY.md`, GitHub private vulnerability reporting, or the maintainer's listed contact. Do not open a public issue for path traversal, injection, secret leaks or prompt injection.
2. **Give maintainers time.** 90 days is the common default, sooner if a fix ships. Do not name the project publicly for a security issue before they have had a fair chance to respond.
3. **Verify before reporting.** Reproduce the finding with the `vetto call ...` or `vetto replay ...` line from the report. Include only what is needed to reproduce it.
4. **Stay harmless.** vetto's payloads are proofs (`expr A \* B` with random numbers, reading `/etc/passwd`). Do not modify them into destructive ones, and never test systems you have no permission to test.
5. **Non-security findings** (crashes, validation gaps, flaky tools) can go to the public issue tracker, politely, with the reproduce line.

## Template

```
Subject: Security issue in <project>: <one-line summary>

Hi <maintainer>,

While testing <project> <version/commit> with vetto (an open-source QA tool for MCP servers),
I found what looks like <path traversal / command injection / ...> in the tool `<tool>`.

Reproduce:
  vetto call '<server command>' <tool> '<arguments>'

Observed: <short description, e.g. the response contains the first line of /etc/passwd>
Impact: <who could exploit it and how>
Suggested fix: <optional>

I have not shared this publicly and will wait for your reply before doing so.
Thanks for maintaining <project>.
```
