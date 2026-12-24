"""Optional dependencies.

The LLM features (the G-Eval judge, the builtin agent harness, LLM-written agent requests) need the
``llm`` extra. Everything else, including the whole MCP server scan, works without it.
"""

from __future__ import annotations

import importlib.util
import os

INSTALL_LLM = 'uv tool install "vetto[llm] @ git+https://github.com/mustafasabahy/vetto"'


def missing(*modules: str) -> list[str]:
    return [m for m in modules if importlib.util.find_spec(m) is None]


def llm_extra_hint(*modules: str) -> str | None:
    """None when the modules are installed, otherwise a one-line explanation with the install command."""
    gone = missing(*modules)
    if not gone:
        return None
    return f"{' and '.join(gone)} not installed. Install the LLM extra: {INSTALL_LLM}"


def quiet_deepeval() -> None:
    """Before deepeval is imported: no telemetry, and no reading of .env files from the working directory.

    vetto runs next to the code under test; DeepEval must not phone home or pick up that project's
    secrets on its own. A user who wants either can still set the variables explicitly.
    """
    os.environ.setdefault("DEEPEVAL_TELEMETRY_OPT_OUT", "YES")
    os.environ.setdefault("DEEPEVAL_DISABLE_DOTENV", "1")
