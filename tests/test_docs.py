"""Checks that the docs only tell users to run commands that work today."""

from __future__ import annotations

from pathlib import Path

README = Path(__file__).resolve().parent.parent / "README.md"


def test_readme_install_command_works_before_pypi_release() -> None:
    text = README.read_text(encoding="utf-8")
    assert "uv tool install git+https://github.com/mustafasabahy/vetto" in text
    for line in text.splitlines():
        if "pip install vetto" in line:
            assert "will not work" in line, f"README advertises a PyPI install that does not exist yet: {line}"


CHANGELOG = README.parent / "CHANGELOG.md"


def test_changelog_has_unreleased_section_and_current_version() -> None:
    from importlib.metadata import version

    text = CHANGELOG.read_text(encoding="utf-8")
    assert "## [Unreleased]" in text
    assert f"## [{version('vetto')}]" in text, "CHANGELOG.md has no entry for the package version"


def test_readme_links_to_security_policy() -> None:
    assert (README.parent / "SECURITY.md").is_file()
    assert "(SECURITY.md)" in README.read_text(encoding="utf-8")
