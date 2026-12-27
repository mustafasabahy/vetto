## What this changes

<!-- One or two sentences. Link the issue if there is one. -->

## How it was tested

<!-- New or changed tests, and anything you ran by hand. -->

## Checklist

- [ ] `uv run ruff check .` and `uv run pytest` pass
- [ ] A new detection has a planted bug in `fixtures/`, a row in `BUGS.md` and a test in `tests/test_zoo_*.py`
- [ ] `clean_server` and `sneaky_correct` still have zero findings
- [ ] Docs updated if behavior changed, and a line under `## [Unreleased]` in `CHANGELOG.md`
