"""vetto: contract tests for MCP servers, generated from each tool's own JSON Schema."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("vetto")
except PackageNotFoundError:  # running from a source tree that was never installed
    __version__ = "0.0.0+unknown"
