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


_VARY = ("This set MAY be empty and MAY change over time (see List Changed Notification), but MUST NOT vary "
         "per-connection or as a side effect of other requests on the connection.")

_RULES = [
    Rule("CAP-TOOLS-001", "MUST", ALL,
         "Servers that support tools MUST declare the `tools` capability", "server/tools#capabilities"),
    # a list may also change over time, and two snapshots cannot tell that from a per-connection difference
    Rule("TOOLS-LIST-001", "MUST NOT", (V2026_07,), _VARY, "server/tools#capabilities", note_only=True),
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
    Rule("RPC-CODE-002", "MUST NOT", (V2026_07,),
         "Implementations of this protocol version MUST NOT emit these codes: … -32002 — resource not found "
         "(2025-11-25 and earlier; replaced by -32602).", "basic#error-codes"),
    Rule("CAP-RES-001", "MUST", ALL,
         "Servers that support resources MUST declare the `resources` capability", "server/resources#capabilities"),
    Rule("CAP-PRM-001", "MUST", ALL,
         "Servers that support prompts MUST declare the `prompts` capability", "server/prompts#capabilities"),
    Rule("CAP-CMP-001", "MUST", ALL,
         "Servers that support completions MUST declare the `completions` capability",
         "server/utilities/completion#capabilities"),
    # as TOOLS-LIST-001
    Rule("RES-LIST-001", "MUST NOT", (V2026_07,), _VARY, "server/resources#capabilities", note_only=True),
    Rule("PRM-LIST-001", "MUST NOT", (V2026_07,), _VARY, "server/prompts#capabilities", note_only=True),
    Rule("RES-ERR-001", "SHOULD", (V2025_06, V2025_11),
         "Servers SHOULD return standard JSON-RPC errors for common failure cases: … Resource not found: `-32002`",
         "server/resources#error-handling"),
    Rule("RES-ERR-002", "MUST", (V2026_07,),
         "If the requested resource does not exist, servers MUST return a JSON-RPC error with code `-32602` "
         "(Invalid Params).", "server/resources#error-handling"),
    Rule("RES-ERR-003", "MUST NOT", (V2026_07,),
         "Servers MUST NOT return an empty `contents` array for a non-existent resource.",
         "server/resources#error-handling"),
    Rule("RES-URI-001", "MUST", ALL,
         "Custom URI schemes MUST be in accordance with RFC3986", "server/resources#custom-uri-schemes"),
    Rule("RES-SEC-002", "MUST", ALL, "Binary data MUST be properly encoded", "server/resources#security-considerations"),
    Rule("PRM-ERR-001", "SHOULD", ALL,
         "Servers SHOULD return standard JSON-RPC errors for common failure cases: … Invalid prompt name: `-32602` "
         "(Invalid params)", "server/prompts#error-handling"),
    Rule("PRM-ERR-002", "SHOULD", ALL,
         "Missing required arguments: `-32602` (Invalid params)", "server/prompts#error-handling"),
    Rule("PRM-IMG-001", "MUST", ALL,
         "The image data MUST be base64-encoded and include a valid MIME type.", "server/prompts#image-content"),
    Rule("PRM-AUD-001", "MUST", ALL,
         "The audio data MUST be base64-encoded and include a valid MIME type.", "server/prompts#audio-content"),
    # lowercase in the schema page, so not an RFC 2119 keyword
    Rule("CMP-MAX-001", "MUST (lowercase)", ALL,
         "An array of completion values. Must not exceed 100 items.", "schema#completeresult", note_only=True),
    Rule("CMP-ERR-001", "SHOULD", ALL,
         "Servers SHOULD return standard JSON-RPC errors for common failure cases: … Method not found: `-32601` "
         "(Capability not supported)", "server/utilities/completion#error-handling"),
    Rule("PAG-ERR-001", "SHOULD", ALL,
         "Invalid cursors SHOULD result in an error with code -32602 (Invalid params).",
         "server/utilities/pagination#error-handling"),
    Rule("PAG-CUR-001", "SHOULD", ALL,
         "Servers SHOULD: … Provide stable cursors", "server/utilities/pagination#implementation-guidelines"),
    Rule("CACHE-003", "MUST", (V2026_07,),
         "Servers MUST apply the same `cacheScope` to all response pages for a given list request.",
         "server/utilities/caching#interaction-with-pagination"),
]
RULES = {r.id: r for r in _RULES}


def applies(rule_id: str, version: str) -> bool:
    return version in RULES[rule_id].versions


def cite(rule_id: str, version: str) -> str:
    """The quote a finding shows, or '' when the rule is not in the negotiated version."""
    r = RULES[rule_id]
    return f"MCP {version} says: “{r.quote}” ({r.id})" if version in r.versions else ""
