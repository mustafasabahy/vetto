# Release checklist (founder)

Everything here needs an account or a decision in your name. The code, the workflows and the site are ready for it.

PyPI already has `vetto` 0.2.0, uploaded by `release.yml` with trusted publishing, so no token has to be set up.

## Release 0.3.0

Do these steps on one day: from step 2 on, the README and the site show commands that need 0.3.0.

1. Merge the open pull requests in their order, and check that every workflow is green on `main`. Look at `official-servers`
   and `stranger` yourself: `release.yml` does not wait for them.
2. In CHANGELOG.md, check the date after `## [0.3.0]`. Merging to `main` also puts the new site online (`pages.yml`).
3. On GitHub, draft a release with the new tag `v0.3.0` on `main` and publish it. That runs `release.yml`: the tests, the build,
   a scan with the installed wheel, and then the upload to PyPI. A version on PyPI can never be uploaded a second time.
4. On a computer without vetto, run `uvx vetto demo`. If it says that there is no command `demo`, wait a few minutes: PyPI and
   `uvx` keep the old version for a while (`uvx --refresh vetto demo`).
5. Move the tag `v0` to the same commit. Until then `uses: mustafasabahy/vetto@v0` stays on 0.2.0. From then on every workflow
   with `@v0` gets 0.3.0, so read "What will look different" in CHANGELOG.md first: a server that passed can fail now.
6. GitHub Marketplace, once: open `action.yml` on GitHub, choose "Draft a release" and tick "Publish this Action to the GitHub
   Marketplace". It asks you to accept the terms.

Leave the draft release `v0.1.0` unpublished: that tag holds code from before the first release.

If something is wrong after the upload: "yank" 0.3.0 on pypi.org, and move `v0` back to `v0.2.0`. Then fix it in 0.3.1.

## Domain

The site is at **https://vetto.testbot.online** (`site/CNAME`): a `CNAME` record named `vetto` that points to
`mustafasabahy.github.io`, with the proxy off, so GitHub can issue the certificate. The domain expires on Oct 26, 2027: keep
auto-renew on.

## Before you post

1. Read [precision.md](precision.md): every number in a post has to be one from there, with its limits.
2. A real bug in someone else's server goes to its maintainer first, privately. See [responsible-disclosure.md](responsible-disclosure.md).
3. Post from your own accounts. No star campaigns and no star exchanges.
