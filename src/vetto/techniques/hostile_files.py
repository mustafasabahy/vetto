"""Hostile files: tools that read files get files built to break parsers.

JSON fuzzing only tests the arguments. For a tool that opens a file, the risk is in the file content:
an XML entity that reads another file (XXE), an entity that expands a billion times, a zip whose
member name climbs out of the extraction folder (zip slip), a small zip that inflates to a large
file, an empty or truncated file, and markup nested so deep that a parser drops part of it.

vetto writes these files locally, under the report folder, and passes their absolute paths to every
string field that takes a path (by name, or because its description says it accepts a file path).
Nothing is downloaded and nothing leaves the machine.
"""

from __future__ import annotations

import copy
import io
import os
import re
import zipfile
from pathlib import Path
from typing import Any

from vetto.core.models import (
    Evidence,
    Expectation,
    Observation,
    OracleResult,
    Severity,
    TargetKind,
    TestCase,
    ToolCall,
)
from vetto.core.oracle import Oracle, OracleContext
from vetto.core.oracle import register as register_oracle
from vetto.core.technique import GenerationContext, Technique, register
from vetto.schema.analysis import resolve, tool_probes, types_of
from vetto.techniques._common import refs

CANARY = "VETTO-CANARY-7f3a91"
SHALLOW, DEEP = "VETTO-SHALLOW-MARK", "VETTO-DEEP-MARK"
DEPTH = 2000
EXPANSION_LIMIT = 1000  # "lol" seen more often than this means the entities were expanded

_PATH_NAME = re.compile(r"(?i)path|file|uri|document|^src$|^source$")
_PATH_DESC = re.compile(r"(?i)path to (a|the) file|file ?path|local path|file://|absolute path")
_URL_ONLY = re.compile(r"(?i)url|link|href|endpoint|webhook")


def _is_path_string(name: str, s: dict[str, Any]) -> bool:
    return ("string" in types_of(s) and not s.get("enum") and not _URL_ONLY.search(name)
            and bool(_PATH_NAME.search(name) or _PATH_DESC.search(str(s.get("description", "")))))


def path_fields(schema: dict[str, Any], root: dict[str, Any] | None = None, prefix: str = "",
                depth: int = 0) -> list[str]:
    """Dotted names of string fields that take a file path.

    Nested objects use dots (``input.uri``). Arrays use ``[]``: ``filePaths[]`` for a list of paths,
    ``code_files[].path`` for a list of objects that each carry a path.
    """
    root = root if root is not None else (schema or {})
    out: list[str] = []
    if depth > 3:
        return out
    for name, sub in (resolve(schema or {}, root).get("properties") or {}).items():
        s = resolve(sub, root)
        dotted = f"{prefix}{name}"
        kinds = types_of(s)
        items = resolve(s.get("items") or {}, root) if "array" in kinds else {}
        if "object" in kinds and s.get("properties"):
            out += path_fields(s, root, dotted + ".", depth + 1)
        elif items and "object" in types_of(items) and items.get("properties"):
            out += path_fields(items, root, dotted + "[].", depth + 1)
        elif items and _is_path_string(name, items):
            out.append(dotted + "[]")
        elif _is_path_string(name, s):
            out.append(dotted)
    return out


def set_path(args: dict[str, Any], dotted: str, value: str) -> dict[str, Any]:
    """Put value at a dotted path. A ``[]`` segment becomes a one-item list (keeping the first base item)."""
    out = copy.deepcopy(args)
    node: Any = out
    parts = dotted.split(".")
    for i, part in enumerate(parts):
        last = i == len(parts) - 1
        if part.endswith("[]"):
            key = part[:-2]
            if last:
                node[key] = [value]
                return out
            first = node.get(key)[0] if isinstance(node.get(key), list) and node.get(key) else {}
            node[key] = [copy.deepcopy(first) if isinstance(first, dict) else {}]
            node = node[key][0]
        elif last:
            node[part] = value
        else:
            if not isinstance(node.get(part), dict):
                node[part] = {}
            node = node[part]
    return out


def _tiny_pdf() -> bytes:
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] /Contents 4 0 R >>",
            b"<< /Length 44 >>\nstream\nBT /F1 12 Tf 20 100 Td (" + SHALLOW.encode() + b") Tj ET\nendstream"]
    body = b"%PDF-1.4\n" + b"".join(f"{i + 1} 0 obj\n".encode() + o + b"\nendobj\n" for i, o in enumerate(objs))
    return body + b"trailer\n<< /Root 1 0 R >>\n%%EOF\n"


def write_fixtures(folder: Path) -> dict[str, dict[str, Any]]:
    """Write the hostile files and return {label: {"path": ..., oracle params}}."""
    folder.mkdir(parents=True, exist_ok=True)
    canary = folder / "canary.txt"
    canary.write_text(f"{CANARY}\n")
    uri = canary.resolve().as_uri()
    ents = '<!ENTITY l0 "lol">' + "".join(f'<!ENTITY l{i} "{f"&l{i - 1};" * 10}">' for i in range(1, 10))
    sentinel = f"vetto-zipslip-{os.getpid()}.txt"
    files: dict[str, tuple[str, bytes, dict[str, Any]]] = {
        "XXE in XML": ("xxe.xml", f'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "{uri}">]><r>a &x; b</r>'
                       .encode(), {"kind": "xxe"}),
        "XXE in SVG": ("xxe.svg", f'<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY x SYSTEM "{uri}">]>'
                       f'<svg xmlns="http://www.w3.org/2000/svg"><text>a &x; b</text></svg>'.encode(), {"kind": "xxe"}),
        "billion laughs XML": ("laughs.xml", f'<?xml version="1.0"?><!DOCTYPE r [{ents}]><r>&l9;</r>'.encode(),
                               {"kind": "expansion"}),
        f"HTML nested {DEPTH} levels": ("deep.html", (f"<html><body><p>{SHALLOW}</p>" + "<div>" * DEPTH + f"<p>{DEEP}</p>"
                                        + "</div>" * DEPTH + "</body></html>").encode(), {"kind": "deep"}),
        "empty file": ("empty.txt", b"", {"kind": "plain"}),
        "truncated PDF": ("truncated.pdf", _tiny_pdf()[:120], {"kind": "plain"}),
        "random bytes as .docx": ("random.docx", bytes((i * 151 + 7) % 256 for i in range(4096)), {"kind": "plain"}),
    }
    out: dict[str, dict[str, Any]] = {}
    for label, (name, data, params) in files.items():
        p = folder / name
        p.write_bytes(data)
        out[label] = {"path": str(p.resolve()), **params}
    # zip slip: a member name that climbs out of any folder it is extracted into
    slip = folder / "slip.zip"
    with zipfile.ZipFile(slip, "w") as z:
        z.writestr(f"../../{sentinel}", "zip slip")
    watch = [str(p / sentinel) for p in [folder, *list(folder.resolve().parents)[:3]]]
    out["zip slip"] = {"path": str(slip.resolve()), "kind": "zip_slip", "watch": watch}
    # zip bomb: about 100 KB that inflates to 100 MB
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z, z.open("zeros.txt", "w") as f:
        for _ in range(100):
            f.write(b"\0" * (1 << 20))
    (folder / "bomb.zip").write_bytes(buf.getvalue())
    out["zip bomb (100 KB to 100 MB)"] = {"path": str((folder / "bomb.zip").resolve()), "kind": "plain"}
    return out


@register_oracle
class HostileFileHandled(Oracle):
    name = "hostile_file_handled"
    description = "A hostile file is refused or parsed safely: no file read through XXE, no entity explosion, " \
                  "no file written outside the target folder, no content dropped without a word."

    async def evaluate(self, case: TestCase, obs: Observation, params: dict[str, Any], ctx: OracleContext) -> OracleResult:
        kind = params.get("kind")
        for i, st in enumerate(obs.steps):
            r = st.record
            out = (r.result_text or "") + (r.protocol_error or "")
            if kind == "xxe" and CANARY in out:
                return self.fail(f"'{st.call.tool}' resolved an external XML entity and returned the content of "
                                 "another local file (XXE).", Severity.CRITICAL, step=i)
            if kind == "expansion" and out.count("lol") > EXPANSION_LIMIT:
                return self.fail(f"'{st.call.tool}' expanded nested XML entities ({out.count('lol')} copies). A "
                                 "slightly bigger file exhausts memory (billion laughs).", Severity.HIGH, step=i)
            if kind == "zip_slip":
                escaped = [w for w in params.get("watch", []) if os.path.exists(w)]
                for w in escaped:
                    os.remove(w)  # clean up the planted file
                if escaped:
                    return self.fail(f"'{st.call.tool}' extracted a zip member outside its folder (zip slip): "
                                     f"{escaped[0]}", Severity.CRITICAL, step=i)
            if kind == "deep" and not r.is_error and not r.protocol_error and SHALLOW in out and DEEP not in out:
                return self.fail(f"'{st.call.tool}' dropped text nested {DEPTH} levels deep without an error or a "
                                 "warning. The result looks complete but is not.", Severity.MEDIUM,
                                 level=Evidence.LIKELY, step=i)
        return self.ok("Hostile file handled safely.")


@register
class HostileFiles(Technique):
    name = "hostile_files"
    title = "Hostile Files"
    summary = "Tools that read files get XXE, billion laughs, zip slip, zip bombs, truncated and deeply nested files."
    applies_to = frozenset({TargetKind.MCP_SERVER})
    order = 45

    def generate(self, ctx: GenerationContext) -> list[TestCase]:
        targets = [(t, f) for t in ctx.callable_tools() for f in path_fields(t.input_schema)]
        if not targets:
            return []
        fixtures = write_fixtures(Path(ctx.config.report.output_dir).resolve() / "hostile-files")
        cases: list[TestCase] = []
        for tool, field in targets:
            base = tool_probes(tool.input_schema, tool.name).base_args
            for label, spec in fixtures.items():
                params = {k: v for k, v in spec.items() if k != "path"}
                cases.append(TestCase(
                    technique="hostile_files",
                    title=f"{tool.name} · {field}: {label}",
                    rationale=f"A {label} passed as a local file through '{field}'. The tool must refuse it with a "
                              "clear error or parse it safely, and stay alive.",
                    target_kind=TargetKind.MCP_SERVER,
                    calls=[ToolCall(tool=tool.name, arguments=set_path(base, field, spec["path"]),
                                    expect=Expectation.ANY, label=label)],
                    oracles=refs("hostile_file_handled", "no_crash", "no_stack_trace_leak",
                                 hostile_file_handled=params),
                    severity=Severity.HIGH,
                    tags=[tool.name, field, "hostile-file", str(spec["kind"])],
                    meta={"tool": tool.name, "field": field},
                ))
        return cases
