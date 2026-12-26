"""The MCP specification rules vetto checks today: id, keyword, versions and the exact quote.

Every entry is copied from docs/spec-rules.md, where each quote was checked against the published page of
every version listed; tests/test_spec_rules.py fails when the two differ. A rule applies only to a server
that negotiated one of its versions. A broken MUST is a fail, a broken SHOULD a note.
"""

from __future__ import annotations

from dataclasses import dataclass

from vetto.core.models import Evidence

V2025_06, V2025_11, V2026_07 = "2025-06-18", "2025-11-25", "2026-07-28"
ALL = (V2025_06, V2025_11, V2026_07)


@dataclass(frozen=True)
class Rule:
    id: str
    keyword: str  # MUST, MUST NOT, SHOULD
    versions: tuple[str, ...]
    quote: str
    page: str  # path and anchor below https://modelcontextprotocol.io/specification/<version>/
    note_only: bool = False  # a MUST that vetto cannot prove broken from what it sees

    @property
    def level(self) -> Evidence:
        return Evidence.FAIL if self.keyword.startswith("MUST") and not self.note_only else Evidence.NOTE

    def url(self, version: str) -> str:
        return f"https://modelcontextprotocol.io/specification/{version}/{self.page}"


_RULES = [
    Rule("CAP-TOOLS-001", "MUST", ALL,
         "Servers that support tools MUST declare the `tools` capability", "server/tools#capabilities"),
    # a list may also change over time, and two snapshots cannot tell that from a per-connection difference
    Rule("TOOLS-LIST-001", "MUST NOT", (V2026_07,),
         "This set MAY be empty and MAY change over time (see List Changed Notification), but MUST NOT vary "
         "per-connection or as a side effect of other requests on the connection.", "server/tools#capabilities",
         note_only=True),
    Rule("TOOLS-ORDER-001", "SHOULD", (V2026_07,),
         "Servers SHOULD return tools in a deterministic order", "server/tools#capabilities"),
    Rule("TOOLS-SCHEMA-001", "MUST", (V2025_11, V2026_07),
         "MUST be a valid JSON Schema object (not `null`)", "server/tools#tool"),
    Rule("SCHEMA-VALID-001", "MUST", (V2025_11, V2026_07),
         "Schemas MUST be valid according to their declared or default dialect", "basic#schema-validation"),
    Rule("TOOLS-NAME-001", "SHOULD", (V2025_11, V2026_07),
         "Tool names SHOULD be between 1 and 128 characters in length (inclusive).", "server/tools#tool-names"),
    Rule("TOOLS-NAME-002", "SHOULD", (V2025_11, V2026_07),
         "The following SHOULD be the only allowed characters: uppercase and lowercase ASCII letters (A-Z, a-z), "
         "digits (0-9), underscore (_), hyphen (-), and dot (.)", "server/tools#tool-names"),
    Rule("TOOLS-NAME-003", "SHOULD", (V2025_11, V2026_07),
         "Tool names SHOULD be unique within a server.", "server/tools#tool-names"),
    Rule("TOOLS-OUT-001", "MUST", ALL,
         "Servers MUST provide structured results that conform to this schema.", "server/tools#output-schema"),
    Rule("TOOLS-OUT-002", "SHOULD", ALL,
         "For backwards compatibility, a tool that returns structured content SHOULD also return the serialized "
         "JSON in a TextContent block.", "server/tools#structured-content"),
]
RULES = {r.id: r for r in _RULES}


def applies(rule_id: str, version: str) -> bool:
    return version in RULES[rule_id].versions


def cite(rule_id: str, version: str) -> str:
    """The quote a finding shows, or '' when the rule is not in the negotiated version."""
    r = RULES[rule_id]
    return f"MCP {version} says: “{r.quote}” ({r.id})" if version in r.versions else ""
