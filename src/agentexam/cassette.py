"""Record/replay ("cassettes") for deterministic CI.

- ``record``: every tool call and every LLM call is stored with a content hash key.
- ``replay``: tool calls and LLM calls are served from the cassette; nothing goes over the network.
- ``replay_tools``: tool calls are replayed, the agent/LLM runs live (test agent changes
  against frozen tool behavior).

Keys are sha256 over canonical JSON, so the same request always maps to the same entry.
Repeated identical requests are stored as a list and served in order (needed for flakiness runs).
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from agentexam.core.models import ToolCallRecord, ToolSpec


def _key(kind: str, payload: Any) -> str:
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return f"{kind}:{hashlib.sha256(blob.encode()).hexdigest()[:24]}"


class Cassette:
    def __init__(self, path: str | Path, mode: str) -> None:
        self.path = Path(path)
        self.mode = mode
        self.data: dict[str, Any] = {"version": 1, "tools": None, "entries": {}}
        self._cursor: dict[str, int] = defaultdict(int)
        if mode in ("replay", "replay_tools"):
            if not self.path.exists():
                raise FileNotFoundError(f"Cassette not found: {self.path}. Run once with cassette.mode=record.")
            self.data = json.loads(self.path.read_text())
        self.misses: list[str] = []

    @property
    def recording(self) -> bool:
        return self.mode == "record"

    @property
    def replaying_tools(self) -> bool:
        return self.mode in ("replay", "replay_tools")

    @property
    def replaying_llm(self) -> bool:
        return self.mode == "replay"

    # tools listing
    def has_tools(self) -> bool:
        return self.data.get("tools") is not None

    def tools(self) -> list[ToolSpec]:
        return [ToolSpec.model_validate(t) for t in self.data.get("tools") or []]

    def save_tools(self, tools: list[ToolSpec]) -> None:
        self.data["tools"] = [t.model_dump(mode="json") for t in tools]

    # generic entries
    def _get(self, key: str) -> Any | None:
        seq = self.data["entries"].get(key)
        if not seq:
            self.misses.append(key)
            return None
        i = self._cursor[key]
        self._cursor[key] += 1
        return seq[min(i, len(seq) - 1)]

    def _put(self, key: str, value: Any) -> None:
        self.data["entries"].setdefault(key, []).append(value)

    # tool calls
    def get_tool(self, tool: str, args: dict[str, Any]) -> ToolCallRecord | None:
        v = self._get(_key("tool", [tool, args]))
        return ToolCallRecord.model_validate(v) if v is not None else None

    def put_tool(self, tool: str, args: dict[str, Any], rec: ToolCallRecord) -> None:
        self._put(_key("tool", [tool, args]), rec.model_dump(mode="json"))

    # llm calls
    def get_llm(self, request: dict[str, Any]) -> dict[str, Any] | None:
        return self._get(_key("llm", request))  # type: ignore[no-any-return]

    def put_llm(self, request: dict[str, Any], response: dict[str, Any]) -> None:
        self._put(_key("llm", request), response)

    def save(self) -> None:
        if self.recording:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data, indent=1, ensure_ascii=False, default=str))
