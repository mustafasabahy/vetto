# Launch checklist (founder)

Everything here needs an account, a credential or a decision in your name. The code,
workflows and site are ready for it.

## Accounts and names

1. Create a PyPI account with 2FA.
2. On pypi.org, under "Publishing", add a **pending publisher**: project `vetto`, owner `mustafasabahy`,
   repository `vetto`, workflow `release.yml`, environment `pypi`.

   A pending publisher does not reserve the name. The name is taken only by the first successful upload.
3. Publish the draft GitHub Release `v0.2.0` of vetto, after the work on `main` is merged. Publishing creates
   the tag on `main` and runs `release.yml`: tests, build, a clean-install scan, then the upload to PyPI.
   Do not publish `v0.1.0`: that tag holds the code from before the cut (agent testing, LLM judge).
   Before publishing, change "## [0.2.0] - not released yet" in CHANGELOG.md to the date, and check that the
   `official-servers` workflow is green on `main`: `release.yml` does not wait for it.
4. GitHub Marketplace: open `action.yml` on GitHub, choose "Draft a release", tick "Publish this Action to
   the GitHub Marketplace" (it asks you to accept the Marketplace terms once), and use the same `v0.2.0`
   release. Then move the `v0` tag to it, so `uses: mustafasabahy/vetto@v0` gets the new version.
5. Optional: reserve the names on npm and run a trademark search.

## Domain

The site is at **https://vetto.testbot.online** (`site/CNAME`). testbot.online is registered at Namecheap
(account `nadaraapp`) and its DNS is on Cloudflare. The record is a `CNAME` named `vetto` pointing to
`mustafasabahy.github.io`, with the proxy **off** (DNS only), so GitHub can issue the certificate.
The domain expires on Oct 26, 2027: keep auto-renew on.

## Before you post

1. Check that the `official-servers` workflow and the bug zoo are green on `main` (see `docs/precision.md`).
   No human labeling is needed: those two gates are how vetto checks itself.
2. Report any real bug vetto finds in someone else's server privately to its maintainer first. See
   `docs/responsible-disclosure.md`.

## Posts

Drafts are in `~/Developer/launch-drafts/`, outside both repositories. Post them yourself, from your own
accounts, once the numbers in them are real. Do not run star campaigns or star exchanges.
