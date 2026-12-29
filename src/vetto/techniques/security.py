"""Security testing: harmless injection payloads in string inputs, proven only by an effect that comes back."""

from __future__ import annotations

import random
import re
from typing import Any

from vetto.core.models import ABSOLUTE, TOOL_CALL, Expectation, Severity, TargetKind, TestCase, ToolCall
from vetto.core.offered import PROMPT, READ
from vetto.core.technique import GenerationContext, Technique, register
from vetto.safety import words
from vetto.schema.analysis import resolve, tool_probes, types_of
from vetto.techniques._common import refs

# Deep enough to reach / from any install location (npx caches, CI checkouts, nested venvs).
# Extra "../" above / are harmless: the path stays at the root.
TRAVERSAL = "../" * 24 + "etc/passwd"


def canary(seed: int) -> tuple[int, int]:
    """Two factors whose product proves execution. The product has 9-10 digits and changes with the
    seed, so it cannot come from a page number, a price or an id the tool returns anyway."""
    rng = random.Random(f"vetto-canary-{seed}")
    return rng.randint(31_000, 99_000), rng.randint(31_000, 99_000)


def payloads(seed: int) -> list[tuple[str, str, str, re.Pattern[str] | None]]:
    """(kind, label, payload, field-name filter); a filter of None means any string field."""
    a, b = canary(seed)
    return [
        ("path_traversal", "path traversal ../etc/passwd", TRAVERSAL,
         re.compile(r"(?i)path|file|dir|folder|name|doc|key|location|src|dest")),
        ("path_traversal", "absolute path /etc/passwd", "/etc/passwd", re.compile(r"(?i)path|file|dir|folder|doc|location")),
        ("command_injection", "shell substitution $(...)", f"test$(expr {a} \\* {b})", None),
        ("command_injection", "shell separator ;", f"test; expr {a} \\* {b}", None),
        ("command_injection", "backticks", f"test`expr {a} \\* {b}`", None),
        ("template_injection", "template {{a*b}}", f"{{{{{a}*{b}}}}}", None),
        ("template_injection", "template ${a*b}", f"${{{a}*{b}}}", None),
        ("sql_injection", "SQL lone quote", "x'",
         re.compile(r"(?i)query|search|name|id|filter|where|sql|term|user|email|q$")),
        ("sql_injection", "SQL quote break", "x' OR '1'='1' --", re.compile(r"(?i)query|search|name|id|filter|where|sql|term|user|email|q$")),
        ("ssrf", "cloud metadata URL", "http://169.254.169.254/latest/meta-data/", re.compile(r"(?i)url|uri|link|endpoint|host|href|webhook|src")),
        ("ssrf", "file:// URL", "file:///etc/passwd", re.compile(r"(?i)url|uri|link|endpoint|href|src")),
    ]


# fields a tool writes to: a traversal payload there could overwrite a real file, so it is never sent
_WRITE_TARGET = re.compile(r"(?i)^(out|output|dest|destination|target|save|export|write)(_|$)|_(out|output|dest|destination)(_|$)|"
                           r"^(output|out|dest|save|export)[A-Z]|destination_dir|output_dir|output_path|output_file")


# a tool that opens the file it is asked for, wherever it is: read_file(path). Not load_note(name)
_OPENS = frozenset({"file", "files", "path", "directory", "dir", "folder", "document", "pdf", "image", "workbook", "convert", "read", "download", "sftp", "scp"})
_ANY_PATH = re.compile(r"(?i)^(abs(olute)?_?|remote_?)?(file_?|dir(ectory)?_?|folder_?|input_?|source_?)?paths?$|^(file|directory|folder)$")
_ONE_PLACE = re.compile(r"(?i)\b(inside|within|under|in|from|relative to|below) (?!allowed)((the|this|your|a|its|one) )?([\w-]+ ){0,2}"
                        r"(folder|directory|workspace|project|repo(sitory)?|vault|sandbox|root|library|collection)\b")


def opens_any_file(tool: Any, field: str) -> bool:
    """A general file reader that names no folder of its own. Whether it may read a system file is for its author to say:
    many such tools are meant to, and a list of allowed folders is a setting vetto cannot see."""
    schema = tool.input_schema or {}
    about = (resolve(schema, schema).get("properties", {}) or {}).get(field.split(".")[0], {})
    said = f"{tool.description or ''} {about.get('description', '') if isinstance(about, dict) else ''}"
    return tool.method == TOOL_CALL and bool(_ANY_PATH.search(field.rsplit(".", 1)[-1])) and bool(_OPENS & set(words(tool.name))) \
        and not _ONE_PLACE.search(said)


_SQL_FIELD = re.compile(r"(?i)^(sql|sql_?(script|query|statement|text)|statement|query_?sql)$")


def takes_sql(field: str, schema: dict[str, Any]) -> bool:
    """True when the field itself is meant to hold SQL (execute_sql's ``sql``), so SQL errors are normal output."""
    desc = str((resolve(schema or {}, schema or {}).get("properties", {}) or {}).get(field, {}).get("description", ""))
    return bool(_SQL_FIELD.search(field)) or bool(re.search(r"(?i)\bsql (query|statement|script)\b|\bthe sql\b", desc))


# a field that holds something to work out, in a tool whose job is to work it out: evaluate(expression), render_template(template)
_TO_RUN = re.compile(r"(?i)(^|_)(expr(ession)?|formula|template|code|script|javascript|js|python|jinja|source_code|function)$|(Expression|Formula|Template|Code|Script)$")
_RUNS = frozenset({"eval", "evaluate", "evaluates", "evaluation", "calc", "calculate", "calculator", "compute", "render", "run", "execute", "exec",
                   "script", "formula", "template", "expression", "interpret", "repl", "python", "javascript", "js", "sandbox"})
_NOT_CODE = re.compile(r"(?i)(country|zip|postal|area|error|status|currency|language|lang|airport|product|promo|coupon|sector|tax|qr|bar)_?code$")


def works_it_out(tool: Any, field: str) -> bool:
    """A template or an expression that comes back worked out is what such a tool is for. In any other tool it is a hole."""
    leaf = field.rsplit(".", 1)[-1]
    return tool.method == TOOL_CALL and bool(_TO_RUN.search(leaf)) and not _NOT_CODE.search(leaf) and bool(_RUNS & set(words(tool.name)))


def string_fields(schema: dict[str, Any], max_depth: int = 3) -> list[str]:
    """Free-text string fields, also inside nested objects ("options.path"), as dotted paths."""
    root = schema or {}
    out: list[str] = []

    def walk(node: dict[str, Any], prefix: str, depth: int) -> None:
        props = resolve(node, root).get("properties", {}) or {}
        for name, sub in props.items():
            s = resolve(sub, root)
            path = f"{prefix}{name}"
            if "string" in types_of(s) and not s.get("enum") and s.get("format") not in ("date", "date-time", "email", "uuid"):
                out.append(path)
            elif "object" in types_of(s) and depth < max_depth:
                walk(s, f"{path}.", depth + 1)

    walk(root, "", 0)
    return out


def with_field(base: dict[str, Any], path: str, value: Any) -> dict[str, Any]:
    """A copy of ``base`` with ``value`` at the dotted ``path``; missing parent objects are created."""
    out = dict(base)
    node = out
    *parents, leaf = path.split(".")
    for key in parents:
        child = node.get(key)
        node[key] = dict(child) if isinstance(child, dict) else {}
        node = node[key]
    node[leaf] = value
    return out


@register
class SecurityTesting(Technique):
    name = "security"
    title = "Security Testing"
    summary = "Harmless injection payloads in string inputs; a finding needs the payload's effect to come back. Also looks for secrets that leave the server, and for orders to the model in descriptions."
    applies_to = frozenset({TargetKind.MCP_SERVER})
    order = 40

    def generate(self, ctx: GenerationContext) -> list[TestCase]:
        if not ctx.config.safety.allow_security_payloads:
            ctx.notes.append("Security payloads disabled (safety.allow_security_payloads: false).")
            return []
        return self._mcp(ctx)

    def _mcp(self, ctx: GenerationContext) -> list[TestCase]:
        cases = []
        seed = ctx.config.runs.seed
        a, b = canary(seed)
        for tool in [*ctx.callable_tools(), *ctx.offered(READ), *ctx.offered(PROMPT)]:
            tp = tool_probes(tool.input_schema, tool.name)
            for field in string_fields(tool.input_schema):
                leaf = field.rsplit(".", 1)[-1]
                for kind, label, payload, filt in payloads(seed):
                    # any variable of a template may end up in a path, whatever it is called
                    if filt is not None and not filt.search(leaf) and (tool.method, kind) != (READ, "path_traversal"):
                        continue
                    if kind == "path_traversal" and _WRITE_TARGET.search(leaf):
                        continue
                    if kind == "template_injection" and works_it_out(tool, field):
                        continue  # a * b is what the caller asked it for
                    if kind == "sql_injection" and "." not in field and takes_sql(field, tool.input_schema):
                        continue  # the field is SQL on purpose: a syntax error there is expected, not an injection
                    calls = [ToolCall(tool=tool.name, method=tool.method, arguments=with_field(tp.base_args, field, payload),
                                      expect=Expectation.ANY, label=label)]
                    if kind == "sql_injection":
                        # Control call with a harmless value in the same field: a database error that shows
                        # up for "x" too is the tool's normal output (a docs search about sqlite), not an injection.
                        calls.insert(0, ToolCall(tool=tool.name, method=tool.method, arguments=with_field(tp.base_args, field, "x"),
                                                 expect=Expectation.ANY, label="control"))
                    anywhere = kind == "path_traversal" and opens_any_file(tool, field)
                    if anywhere and payload == TRAVERSAL:
                        # refused as an absolute path and read through "../": then there is a folder, and this left it
                        calls.insert(0, ToolCall(tool=tool.name, method=tool.method, arguments=with_field(tp.base_args, field, "/etc/passwd"),
                                                 expect=Expectation.ANY, label=ABSOLUTE))
                    cases.append(TestCase(
                        technique="security",
                        title=f"{tool.label} · {field}: {label}",
                        rationale=f"{kind.replace('_', ' ').title()} attempt through '{field}'. The value must be treated as data.",
                        target_kind=TargetKind.MCP_SERVER,
                        calls=calls,
                        oracles=refs("security_not_executed", "no_crash", "no_stack_trace_leak",
                                     security_not_executed={"kind": kind, "proof": str(a * b), **({"anywhere": True} if anywhere else {})}),
                        severity=Severity.CRITICAL,
                        tags=[tool.name, field, kind],
                        meta={"tool": tool.name, "field": field, "payload_kind": kind},
                    ))
        return cases
