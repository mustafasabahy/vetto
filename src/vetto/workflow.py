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

from vetto.config import ConfigError, MCPTargetConfig, secrets_in
from vetto.targets.http import is_local

PATH = Path(".github/workflows/vetto.yml")
LOCK = Path("vetto.lock.json")
ACTION = "mustafasabahy/vetto@v0"


TEMPLATE = """\
# Written by `vetto ci`. It scans {what}.
# vetto only calls tools that read. It never calls one that may write or delete unless you add a flag for that.
name: vetto
on:
{when}permissions:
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
ON_CHANGE = """\
  pull_request:
  push:
    branches: [main]
"""
WEEKLY = """\
  schedule:
    - cron: "17 5 * * 1"  # Mondays, 05:17 UTC
  workflow_dispatch:  # and whenever you press the button
"""
SETUP_NODE = """\
      - uses: actions/setup-node@v4
        with:
          node-version: lts/*
"""
SCHEMES = ("bearer", "basic", "token", "apikey", "bot")  # any other first word may be a part of the secret itself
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

    alone: dict[str, str] = {}  # secret -> the word that the workflow writes in front of it

    def header(value: str) -> str:
        """What a person has is the token, not "Bearer <token>", so only the token becomes the secret."""
        scheme, _, token = value.partition(" ")
        if value not in names or scheme.lower() not in SCHEMES or not token.strip() or " " in token.strip():
            return hide(value)
        name = (token.strip() in mcp._secrets and names.get(token.strip())) or names[value]
        alone[name] = scheme
        return f"{scheme} ${{{name}}}"

    here = str(Path.cwd())
    argv = [("." + a[len(here):] if a.startswith(here + "/") else a) for a in mcp.argv()] if mcp.command else []
    if argv and re.fullmatch(r"(\./)?\.venv/bin/python[\d.]*", argv[0]):
        argv[0] = "python"  # the environment of this computer is not in the repository
    if mcp._ref == "vetto:demo":
        raise ConfigError("the demo server is only for a first look. Name your own server.")
    if away := next((a for a in argv if re.match(r"/(Users|home|private|tmp|var)/|[A-Za-z]:\\", a)), None):
        raise ConfigError(f"the command uses {away}, which exists only on this computer. Use a path inside the repository.")
    if hide(mcp.url or "") != (mcp.url or ""):
        raise ConfigError("the URL holds a secret, and an address ends up in logs and reports. Send it as a header.")
    if mcp.transport == "http" and is_local(mcp.url):
        raise ConfigError("this address exists only on this computer, and GitHub cannot reach it. Name the command that starts the server.")
    env, command = {k: hide(v) for k, v in mcp.env.items()}, shlex.join(argv)
    if any(s in a for s in names for a in argv):
        # 0.2.0 also writes the command into its report, so a shell fills these in from the server's environment
        parts = re.compile("(" + "|".join(map(re.escape, sorted(names, key=len, reverse=True))) + ")")
        words = ["".join(f'"$VETTO_{names[x]}"' if x in names else shlex.quote(x) for x in parts.split(a) if x) or "''" for a in argv]
        env |= {f"VETTO_{names[x]}": f"${{{names[x]}}}" for a in argv for x in parts.findall(a)}
        command = f"sh -c {shlex.quote('exec ' + ' '.join(words))}"
    server: dict[str, Any] = {"transport": mcp.transport, **({"command": command} if argv else {"url": mcp.url})}
    server |= {k: v for k, v in (("env", env), ("headers", {k: header(v) for k, v in mcp.headers.items()}), ("cwd", mcp.cwd)) if v}
    # JSON is YAML, and it keeps every value on one line whatever is in it
    config = json.dumps({"target": {"mcp": server}}, indent=2)
    if "${{" in config:
        raise ConfigError("the server's settings contain ${{, which GitHub would run as an expression.")
    wanted = list(dict.fromkeys(re.findall(r"\$\{([A-Za-z_]\w*)\}", config)))
    given = "".join(f"      {n}: ${{{{ secrets.{secret_name(n)} }}}}" + (f'  # without "{alone[n]} " in front' if n in alone else "") + "\n" for n in wanted)
    text = TEMPLATE.format(
        what="the MCP server of this repository on every pull request" if argv else "an MCP server at an address, once a week",
        when=ON_CHANGE if argv else WEEKLY,
        env=f"    env:  # a pull request from a fork gets no secrets\n{given}" if given else "", setup=_setup(argv), action=ACTION,
        config="\n".join(" " * 10 + line for line in config.splitlines()),
        baseline=f"          baseline: {LOCK}" if LOCK.exists() else
        f"          # baseline: {LOCK}  # remove the # after you ran vetto lock: then only new findings fail the job")
    steps = []
    if wanted:
        steps.append(f"Add these repository secrets (Settings > Secrets and variables > Actions): {', '.join(map(secret_name, wanted))}")
    steps += [f"{secret_name(n)} is the token alone, without \"{word} \" in front: the workflow adds that word." for n, word in alone.items()]
    if not LOCK.exists():
        steps.append(f"If there are findings you accept for now: vetto lock {mcp.cli()}, then remove the # before baseline: in the workflow.")
    if argv and argv[0] in ("npx", "uvx"):
        steps.append("This scans the published package. To test the code of a pull request, name the command that starts it from the source.")
    return text, [*steps, f"Look at {PATH}, then commit it."]
