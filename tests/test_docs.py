"""Checks that the docs only tell users what is true today: commands, output, links and numbers."""

from __future__ import annotations

import html
import re
import shlex
from pathlib import Path

import pytest
from typer.main import get_command
from typer.testing import CliRunner

from vetto.cli import app

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"
SITE = ROOT / "site" / "index.html"
DOCS = [README, ROOT / "BUGS.md", ROOT / "CONTRIBUTING.md", ROOT / "SECURITY.md", *sorted((ROOT / "docs").rglob("*.md"))]


def text_of(path: Path) -> str:
    """The site as Markdown, as far as code goes."""
    text = path.read_text(encoding="utf-8")
    if path.suffix != ".html":
        return text
    text = re.sub(r"<pre[^>]*>", "```\n", text.replace("</pre>", "\n```\n"))
    return html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"</?code[^>]*>", "`", text)))


def commands() -> list[tuple[str, str]]:
    """(file, command) for each vetto command in a code block, in a code span, or on the site."""
    root = get_command(app)
    names = "|".join(root.commands)  # type: ignore[attr-defined]
    found = set()
    for path in [*DOCS, SITE, ROOT / "demo" / "demo.tape"]:
        text = re.sub(r'^Type "(.*)"$', r"\1", text_of(path), flags=re.M)
        spans = re.findall(rf"`((?:uvx )?vetto (?:{names})\b[^`\n]*)`", text)
        blocks = "\n".join(re.findall(r"```\w*\n(.*?)```", text, re.S)) if path.suffix != ".tape" else text
        lines = re.findall(rf"^\s*(?:\$ |Try: +|Reproduce: +)?((?:uvx )?vetto (?:{names})\b.*)$", blocks, re.M)
        found |= {(path.name, c.strip()) for c in [*spans, *lines]}
    return sorted(found)


def test_every_command_in_the_docs_exists_with_its_options() -> None:
    root, wrong = get_command(app), []
    all_of_them = commands()
    assert len(all_of_them) > 60, "the search for commands no longer finds them"
    for name, command in all_of_them:
        words = shlex.split(command.removeprefix("uvx "), comments=True)
        if words[1] in ("call", "replay") and (len(words) == 2 or "..." in words or words[2:] == ["--raw"]):
            continue  # the name of the command, not a line to type
        try:
            root.commands[words[1]].make_context(words[1], words[2:])  # type: ignore[attr-defined]
        except Exception as e:  # noqa: BLE001 - typer brings its own copy of click, so its errors have no public name
            wrong.append(f"{name}: {command}: {e}")
    assert not wrong, "\n".join(wrong)


def demo() -> list[str]:
    out = CliRunner().invoke(app, ["demo"]).output.splitlines()
    start = next(i for i, line in enumerate(out) if line.startswith("vetto found"))
    end = next(i for i, line in enumerate(out) if line.startswith("  not possible yet"))
    return [line.rstrip() for line in out[start:end + 1]]


def test_the_output_in_the_readme_is_what_the_demo_prints_and_the_site_tells_the_same_story(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    real = demo()
    shown = README.read_text(encoding="utf-8").split("```\n")
    assert "\n".join(real) + "\n" in shown, "README.md shows another output than vetto demo:\n" + "\n".join(real)
    page = text_of(SITE)
    for printed, told in {
        "vetto found 3 problems in this server.": "vetto found 3 problems",
        "1. check_room kills the server when nights is 0": "Asking for 0 nights shuts the server down",
        "2. convert_price breaks with an internal error when currency is missing": "A price without a currency breaks the tool",
        "3. list_rooms returns data that breaks its own outputSchema: '120' is not of type 'number'.": "Room prices come back in the wrong format",
    }.items():
        assert printed in real and told in page, printed


def test_the_picture_in_the_readme_shows_what_the_demo_prints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert "/main/docs/images/demo.svg" in README.read_text(encoding="utf-8")
    picture = (ROOT / "docs" / "images" / "demo.svg").read_text(encoding="utf-8")
    command, *shown = [" ".join(html.unescape(re.sub(r"<[^>]+>", "", t)).split()) for t in re.findall(r"<text.*?</text>", picture)]
    real = [" ".join(line.split()) for line in demo()]
    assert command == "$ uvx vetto demo" and len(shown) == 7
    assert [line for line in real if line in shown] == shown, "the picture shows something else than vetto demo prints"


def test_quick_start_needs_nothing_but_uv() -> None:
    """CI runs these three lines in an empty container (.github/stranger/run.sh)."""
    block = README.read_text(encoding="utf-8").split("## Quick start\n\n```bash\n")[1].split("```")[0]
    assert [shlex.split(line, comments=True) for line in block.splitlines()] == [
        ["uvx", "vetto", "demo"], ["uvx", "vetto", "scan", "pypi:mcp-server-time"], ["uvx", "vetto", "scan"]]


def anchors(path: Path) -> set[str]:
    heads = re.findall(r"^#+ (.+)$", re.sub(r"```.*?```", "", path.read_text(encoding="utf-8"), flags=re.S), re.M)
    return {re.sub(r"[^\w\- ]", "", h.lower()).strip().replace(" ", "-") for h in heads}


def test_links_inside_the_repository_work() -> None:
    wrong, here = [], "https://github.com/mustafasabahy/vetto/blob/main/"
    for path in [*DOCS, ROOT / "CHANGELOG.md", SITE]:
        text = path.read_text(encoding="utf-8")
        for link in re.findall(r"\]\(([^)\s]+)\)|href=\"([^\"]+)\"", text):
            url = "".join(link)
            base = ROOT if url.startswith(here) else path.parent
            target, _, anchor = url.removeprefix(here).partition("#")
            if "://" in target:
                continue
            file = (base / target).resolve() if target else path
            if not file.exists() or (anchor and file.suffix == ".md" and anchor not in anchors(file)):
                wrong.append(f"{path.name}: {url}")
    assert not wrong, "\n".join(wrong)


@pytest.mark.parametrize("path", [README, SITE, ROOT / "docs" / "precision.md", ROOT / "docs" / "limits.md"], ids=lambda p: p.name)
def test_no_big_words(path: Path) -> None:
    found = re.findall(r"(?i)battle.tested|validated|\bproven\b|\d ?% (?:precis|accura)|(?:precision|accuracy) of \d|trusted by|\d+ users", text_of(path))
    assert not found, found


def test_what_is_said_about_http_is_true() -> None:
    from vetto.core.models import Evidence
    from vetto.rules import RULES

    rows = [line for line in text_of(ROOT / "docs" / "techniques" / "protocol.md").split("**Over HTTP**")[1].splitlines() if line.startswith("| ")]
    for rule in RULES.values():
        if rule.id.startswith(("HTTP-", "AUTH-")):
            [row] = [r for r in rows if f"`{rule.id}`" in r.rsplit(" | ", 1)[0]]
            outcome = row.rsplit(" | ", 1)[1]
            is_note = outcome.startswith("note") or f"a note for `{rule.id}`" in outcome
            assert is_note == (rule.level == Evidence.NOTE), (rule.id, row)
    everywhere = " ".join(" ".join(text_of(p).split()) for p in [*DOCS, ROOT / "CHANGELOG.md", SITE])
    assert "for now ([why]" not in everywhere and "HTTP_IS_CHECKED" not in everywhere


def test_the_site_loads_nothing_from_elsewhere() -> None:
    folder = SITE.parent
    page, css, js = (path.read_text(encoding="utf-8") for path in (SITE, folder / "style.css", folder / "page.js"))
    loaded = re.findall(r"<(?!a |meta |link rel=\"canonical\")[^>]*?\b(?:src|poster|href)=\"([^\"]*)\"", page) + re.findall(r"<video[^>]*? src=\"([^\"]*)\"", page)
    assert {"style.css", "page.js", "vetto-demo.mp4", "vetto-demo.jpg", "vetto-demo.vtt"} == set(loaded)
    assert all((folder / name).is_file() for name in loaded)
    assert not re.findall(r"@import|url\(", page + css)
    assert not re.findall(r"fetch\(|XMLHttpRequest|sendBeacon|WebSocket|EventSource|\bimport\b|\.src\b", js), "the page promises that nothing typed there leaves it"


def test_install_lines_name_the_package_on_pypi() -> None:
    for path in [*DOCS, SITE]:
        assert "git+https://github.com/mustafasabahy/vetto" not in path.read_text(encoding="utf-8"), path.name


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
