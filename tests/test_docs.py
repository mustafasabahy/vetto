"""Checks that the docs only tell users to run commands that work today."""

from __future__ import annotations

from pathlib import Path

README = Path(__file__).resolve().parent.parent / "README.md"


def test_readme_install_command_works_before_pypi_release() -> None:
    text = README.read_text(encoding="utf-8")
    assert "uv tool install git+https://github.com/mustafasabahy/vetto" in text
    for line in text.splitlines():
        if "pip install vetto" in line:
            assert "0.2.0" in line, f"README advertises a PyPI install without saying from which version: {line}"


CHANGELOG = README.parent / "CHANGELOG.md"


def test_changelog_has_unreleased_section_and_current_version() -> None:
    from importlib.metadata import version

    text = CHANGELOG.read_text(encoding="utf-8")
    assert "## [Unreleased]" in text
    assert f"## [{version('vetto')}]" in text, "CHANGELOG.md has no entry for the package version"


def test_readme_links_to_security_policy() -> None:
    assert (README.parent / "SECURITY.md").is_file()
    assert "/SECURITY.md)" in README.read_text(encoding="utf-8")


def test_issue_templates_are_valid_yaml_forms() -> None:
    import yaml

    folder = README.parent / ".github" / "ISSUE_TEMPLATE"
    for name in ("bug_report.yml", "feature_request.yml"):
        form = yaml.safe_load((folder / name).read_text(encoding="utf-8"))
        assert form["name"] and form["description"], name
        ids = [item["id"] for item in form["body"] if "id" in item]
        assert len(ids) == len(set(ids)), f"{name} has duplicate field ids"
    assert yaml.safe_load((folder / "config.yml").read_text(encoding="utf-8"))["blank_issues_enabled"] is False


def test_ci_reports_coverage() -> None:
    import yaml

    ci = yaml.safe_load((README.parent / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    commands = [step.get("run", "") for step in ci["jobs"]["test"]["steps"]]
    assert any("pytest" in c and "--cov" in c for c in commands), "CI no longer measures coverage"


def test_ci_type_checks_src() -> None:
    import yaml

    ci = yaml.safe_load((README.parent / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    commands = [step.get("run", "") for step in ci["jobs"]["typecheck"]["steps"]]
    assert "uv run mypy src/" in commands
