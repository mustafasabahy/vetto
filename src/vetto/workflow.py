"""``vetto ci``: a GitHub workflow that scans one server with the published Action. Read-only, and no secret in it.

The server's settings go into the workflow as a small vetto.yaml, with ${NAME} where a value belongs. The Action
fills them in from the job's environment, which gets them from the repository secrets.
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from typing import Any

from vetto.config import MCPTargetConfig, secrets_in

PATH = Path(".github/workflows/vetto.yml")
LOCK = Path("vetto.lock.json")
ACTION = "mustafasabahy/vetto@v0"


class Unsuitable(Exception):
    pass


TEMPLATE = """\
# Written by `vetto ci`. It scans the MCP server of this repository on every pull request.
# vetto only calls tools that read. It never calls one that may write or delete unless you add a flag for that.
name: vetto
on:
  pull_request:
  push:
    branches: [main]
permissions:
  contents: read
  security-events: write  # for upload-sarif
jobs:
  vetto:
    runs-on: ubuntu-latest
    timeout-minutes: 20
{env}    steps:
      - uses: actions/checkout@v4
{setup}      - name: Describe the server to vetto
        run: |
          cat > "$RUNNER_TEMP/vetto.yaml" <<'VETTO'
{config}
          VETTO
      - uses: {action}
        with:
          config: ${{{{ runner.temp }}}}/vetto.yaml
{baseline}
          upload-sarif: true  # findings under Security > Code scanning; a private repository needs GitHub Code Security
"""
SETUP_NODE = """\
      - uses: actions/setup-node@v4
        with:
          node-version: lts/*
"""
SETUP_UV = "      - uses: astral-sh/setup-uv@v5\n"
SETUP_PYTHON = """\
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
"""


def secret_name(name: str) -> str:
    """GitHub allows no secret whose name starts with GITHUB_."""
    return f"MCP_{name}" if name.upper().startswith("GITHUB_") else name


def _setup(argv: list[str]) -> str:
    """What the runner needs before it can start this command, from the files that are here."""
    program = Path(argv[0]).name if argv else ""
    if program in ("npx", "npm", "node"):
        install = "      - run: npm ci && npm run build --if-present\n" if program == "node" and Path("package-lock.json").exists() else ""
        return SETUP_NODE + install
    if program in ("uvx", "uv"):
        return SETUP_UV
    if program.startswith("python"):
        needs = "-r requirements.txt" if Path("requirements.txt").exists() else "." if Path("pyproject.toml").exists() else ""
        return SETUP_PYTHON + (f"      - run: python -m pip install {needs}\n" if needs else
                               "      # install what your server needs here, for example: - run: python -m pip install mcp\n")
    return ""


def build(mcp: MCPTargetConfig) -> tuple[str, list[str]]:
    """(the workflow, what the user has to do next)."""
    names = secrets_in(mcp)

    def hide(value: str) -> str:
        for secret in sorted(names, key=len, reverse=True):
            value = value.replace(secret, f"${{{names[secret]}}}")
        return value

    here = str(Path.cwd())
    argv = [("." + a[len(here):] if a.startswith(here + "/") else a) for a in mcp.argv()] if mcp.command else []
    if argv and re.fullmatch(r"(\./)?\.venv/bin/python[\d.]*", argv[0]):
        argv[0] = "python"  # the environment of this computer is not in the repository
    if mcp._ref == "vetto:demo":
        raise Unsuitable("the demo server is only for a first look. Name your own server.")
    if away := next((a for a in argv if re.match(r"/(Users|home|private|tmp|var)/|[A-Za-z]:\\", a)), None):
        raise Unsuitable(f"the command uses {away}, which exists only on this computer. Use a path inside the repository.")
    if hide(mcp.url or "") != (mcp.url or ""):
        raise Unsuitable("the URL holds a secret, and the released Action (0.2.0) writes the URL into its report. Send it as a header.")
    env, command = {k: hide(v) for k, v in mcp.env.items()}, shlex.join(argv)
    if any(s in a for s in names for a in argv):
        # 0.2.0 also writes the command into its report, so a shell fills these in from the server's environment
        parts = re.compile("(" + "|".join(map(re.escape, sorted(names, key=len, reverse=True))) + ")")
        words = ["".join(f'"$VETTO_{names[x]}"' if x in names else shlex.quote(x) for x in parts.split(a) if x) or "''" for a in argv]
        env |= {f"VETTO_{names[x]}": f"${{{names[x]}}}" for a in argv for x in parts.findall(a)}
        command = f"sh -c {shlex.quote('exec ' + ' '.join(words))}"
    server: dict[str, Any] = {"transport": mcp.transport, **({"command": command} if argv else {"url": mcp.url})}
    server |= {k: v for k, v in (("env", env), ("headers", {k: hide(v) for k, v in mcp.headers.items()}), ("cwd", mcp.cwd)) if v}
    # JSON is YAML, and it keeps every value on one line whatever is in it
    config = json.dumps({"target": {"mcp": server}}, indent=2)
    if "${{" in config:
        raise Unsuitable("the server's settings contain ${{, which GitHub would run as an expression.")
    wanted = list(dict.fromkeys(re.findall(r"\$\{([A-Za-z_]\w*)\}", config)))
    given = "".join(f"      {n}: ${{{{ secrets.{secret_name(n)} }}}}\n" for n in wanted)
    text = TEMPLATE.format(
        env=f"    env:  # a pull request from a fork gets no secrets\n{given}" if given else "", setup=_setup(argv), action=ACTION,
        config="\n".join(" " * 10 + line for line in config.splitlines()),
        baseline=f"          baseline: {LOCK}" if LOCK.exists() else
        f"          # baseline: {LOCK}  # remove the # after you ran vetto lock: then only new findings fail the job")
    steps = []
    if wanted:
        steps.append(f"Add these repository secrets (Settings > Secrets and variables > Actions): {', '.join(map(secret_name, wanted))}")
    if not LOCK.exists():
        steps.append(f"If there are findings you accept for now: vetto lock {mcp.cli()}, then remove the # before baseline: in the workflow.")
    if argv and argv[0] in ("npx", "uvx"):
        steps.append("This scans the published package. To test the code of a pull request, name the command that starts it from the source.")
    return text, [*steps, f"Look at {PATH}, then commit it."]
