# Security policy

This page is about security problems in vetto itself.
If vetto found a security problem in someone else's server, read [responsible disclosure](docs/responsible-disclosure.md) instead.

## Supported versions

vetto is young. Only the latest commit on `main` and the latest release get security fixes.

## Reporting a vulnerability

Please report privately. Do not open a public issue.

Use GitHub private vulnerability reporting:
[Report a vulnerability](https://github.com/mustafasabahy/vetto/security/advisories/new).

Include:

- the vetto version (`vetto --version`) or commit
- what you ran, ideally a minimal `vetto.yaml` or command
- what happened and what you expected
- the impact as you see it

You will get a reply within 7 days. Once the problem is confirmed, a fix and an advisory follow,
and you are credited unless you prefer not to be.

## What counts

Examples of issues in scope:

- vetto calls a tool the safety policy should have blocked (side effects or destructive tools without the flags)
- a secret (API key, token, environment variable) appears unredacted in a report or log
- a crafted MCP server or tool result makes vetto run code or write files outside the report directory
- a report (Markdown summary, SARIF, JUnit) renders target output as active content (HTML, links, markup)

Out of scope: findings vetto reports about the server you are testing. Those belong to that project.
