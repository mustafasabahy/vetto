# Launch checklist (founder)

Everything here needs an account, a credential, a decision in your name, or a human label. The code,
workflows and site are ready for it.

## Accounts and names

1. Create a PyPI account with 2FA.
2. On pypi.org, under "Publishing", add a **pending publisher** for each project:
   - project `vetto`: owner `mustafasabahy`, repository `vetto`, workflow `release.yml`, environment `pypi`;
   - project `errorbar`: owner `mustafasabahy`, repository `errorbar`, workflow `release.yml`, environment `pypi`.

   A pending publisher does not reserve the name. The name is taken only by the first successful upload.
3. Publish the draft GitHub Release `v0.1.0` of vetto. That runs `release.yml`: tests, build, a clean-install
   scan, then the upload to PyPI.
4. Optional: reserve the names on npm and run a trademark search.

## Domain

1. In the repository settings, under Pages, set the custom domain. Or add `site/CNAME` containing only the
   domain and push it.
2. At your DNS provider:
   - an apex domain gets `A` records for 185.199.108.153, 185.199.109.153, 185.199.110.153 and
     185.199.111.153;
   - a subdomain gets a `CNAME` to `mustafasabahy.github.io`.
3. Once the certificate is issued, turn on "Enforce HTTPS".

## errorbar

1. Review the private repository, then make it public.
2. Publish its `v0.1.0a1` release.
3. Find a statistician to review `src/errorbar/stats.py` and `tests/test_coverage.py` by name before any
   public post about it.

## Evidence before Show HN (the launch gate in the vision)

1. Label the pilot (`~/Developer/vetto-pilot/labels`, 75 cases) and get a second labeller for the same cases.
2. Choose 50 or more servers that vetto was never tuned on, write the list down first, and scan them in a
   container or the sandbox profile from the pilot.
3. Label 100 or more findings. Publish the precision of proven findings, with its interval, in
   `docs/precision.md`.
4. Report any real bug privately to its maintainer first. See `docs/responsible-disclosure.md`.

## Posts

Drafts are in `~/Developer/launch-drafts/`, outside both repositories. Post them yourself, from your own
accounts, once the numbers in them are real. Do not run star campaigns or star exchanges.
