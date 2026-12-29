"""The first screen: one sentence, at most three things to fix, and what was checked. 25 lines of plain words.

Everything here says what was observed. A suggested fix is only given for what a finding really shows, and no
sentence claims that a server is correct: vetto knows what it checked, and nothing else.
"""

from __future__ import annotations

import json
import re
import shlex
import textwrap
from collections import Counter

from vetto.core.coverage import (
    DECIDED,
    ONLY_ERRORS,
    PLURAL,
    SKIPPED,
    TESTED,
    UNSUPPORTED,
    barely,
    cut,
    not_declared,
)
from vetto.core.models import NO_TOOL, TOOL_CALL, CaseResult, Expectation, RunResult, Verdict
from vetto.core.offered import EXAMPLE, NO_PROMPT, NOT_HERE, PROMPT
from vetto.core.toolspec import wants_key
from vetto.judges.deterministic import NOT_THERE, TOGETHER, WHOLE
from vetto.reporting.clusters import FAILED, HABITS, UNMARKED, Cluster, cluster_findings
from vetto.rules import RULES
from vetto.start import printable

LINES, WIDTH = 25, 100
_QUOTE = re.compile(r"\s*MCP \d{4}-\d\d-\d\d says: “(.+?)”( \([A-Z0-9-]+\))?", re.S)

INTERNAL = "Error -32603 says that the server itself broke, not that the value was wrong."

# what a payload or a hostile file proved: (what happened, why it matters, a fix)
_HACKED = {
    "path_traversal": ("reads files outside its folder: it returned a system file", "Anyone who can send it text can read files on "
                       "this computer.", "resolve the path, and refuse everything outside the folder this tool is for."),
    "command_injection": ("ran a shell command hidden in its input", "Anyone who can send it text can run commands on this computer.",
                          "start programs with a list of arguments, never by building a shell command."),
    "template_injection": ("ran code hidden in its input", "Anyone who can send it text can run code inside the server.",
                           "treat the input as data, and never as a template or code."),
    "sql_injection": ("answers a quote in its input with a database error", "The input may be pasted into an SQL command, and then a "
                      "caller can change that command.", "pass values to the database as query parameters."),
    "ssrf": ("answered with what looks like internal data", "A caller may reach addresses only the server can see.",
             "allow only the addresses this tool needs."),
}
# (why it matters, a fix) for findings whose own words say what happened: by those words, else by the check
_SAID = {"(XXE)": ("Anyone who can hand it a file can read files on this computer.", "turn off external entities in the XML parser."),
         "XML entities": ("A tiny file can use up all the memory.", "turn off entity expansion in the XML parser."),
         "zip slip": ("Anyone who can hand it a file can write files on this computer.", "refuse zip members whose path leaves the folder."),
         "dropped text": ("The model works with half of the text and does not know it.", "answer with an error when something is left out."),
         EXAMPLE: ("The example may not fit here, or the server refuses a value it should take.",
                   "check the example first. To give only this one another value, use examples: in vetto.yaml."),
         "declares the capability but": ("A client that believes it gets an error.", "add the method, or stop declaring the capability.")}
_PLAIN = {
    "stdout_clean": ("On this connection stdout carries the messages. Extra text can break a client.",
                     "write logs to stderr (Python: print(..., file=sys.stderr), Node.js: console.error)."),
    "list_answers": ("Clients read this list to learn what the server offers.", "correct the answer to this list request."),
    "offered_answer": ("A client may refuse this content, or show it wrong.", "correct it, or what the list says about it."),
    "no_unhandled_exception": (INTERNAL, "use a code of its own for a wrong value, such as -32602 (invalid params)."),
    "wire": ("A client that sends this, or waits for the answer, cannot go on.", "handle it, and go on with the next message."),
    "environment": ("Keys usually live there. What a client receives, the model and the chat history get too.",
                    "return only the values this answer needs, and never the environment as a whole."),
    "definition_text": ("A model follows what a definition says, and the user usually never sees it.",
                        "read that text. If it does not belong there, take it out, or do not use this server."),
    "definition_change": ("You read the old text once. A model follows the new one from now on.",
                          "read what is new. If you trust it, write the lock file again with vetto lock."),
    "relation": ("vetto.yaml accepts this rule for these tools, and the server breaks it.",
                 "run the line above and read the answers, or take the rule out of vetto.yaml."),
    "expected": ("vetto.yaml says what this call has to return.", "correct the tool, or the example under expect: in vetto.yaml."),
    "hidden_error": ("The AI model cannot see what was wrong, so it cannot try again better.",
                     "handle this value, or raise ToolError(\"the reason\") (Python SDK): the model reads that text."),
    "annotation": ("Clients decide by these hints whether to ask the user first, and whether to send a call again.", "correct the hint, or what the tool does."),
    "result_shape": ("A client may refuse this content, or show it wrong.", "correct what the tool returns."),
}
# checked with the Python SDK 1.22 to 2.4: the tool gets 7 for "7" and true for "true" or 1, and refuses them with strict=True
_SDK = ("Usually harmless: the official Python SDK, for one, turns such a value into the right type before your code sees it.",
        "nothing, or declare the field with strict=True (Python SDK) to refuse it.")
_HABITS = {**dict.fromkeys(HABITS.values(), _SDK), HABITS["null"]: (
    "Usually harmless: null commonly means the same as leaving the field out.", "nothing, or allow null for this field in the schema.")}


def _input(f: CaseResult) -> tuple[str, bool]:
    """(" when nights is 0", whether the schema allows that input). Empty when the input was an ordinary one."""
    call = next((c for c in f.case.calls or [] if c.label != "control"), None)
    if call is None or f.case.meta.get("payload_kind"):
        return "", False
    allowed = call.expect != Expectation.REJECT
    field, value = f.case.meta.get("field"), call.arguments
    if field and "missing" in f.case.tags:
        return f" when {field} is missing", False
    for key in str(field or "").split("."):
        value = value.get(key, value) if isinstance(value, dict) else value
    if field and not isinstance(value, (dict, list)):
        shown = json.dumps(value, ensure_ascii=False)
        return f" when {field} is " + (shown if len(shown) <= 40 else f"{len(shown) - 2} characters long"), allowed
    _, dot, label = f.case.title.partition(" · ")
    return (f" ({label})" if dot else ""), allowed


_MAYBE_FINE = {WHOLE: "declare the field as integer, if only whole numbers make sense.",
               TOGETHER: "say in the schema which fields go together (oneOf), or in the description.",
               NOT_THERE: "nothing, if that is about your data. Otherwise say in the description what has to exist first."}


def explain(c: Cluster) -> tuple[str, str, str]:
    """(what happened, why it matters, a fix) for one root cause, from its shortest example."""
    f = shortest(c)
    when, allowed = _input(f)
    is_tool = all(x.method == TOOL_CALL for x in f.case.calls or [])  # only a tool has a schema and isError
    fix = "check the value first, and answer with an error that says what is wrong." if not is_tool else \
        "check the input first, and answer with an error (isError: true)." if not allowed else \
        "handle this value: the tool's own schema allows it." if when else "run the line above and read what the server prints."
    if c.oracle == "no_crash" and "hang" in f.actual and f.verdict == Verdict.FLAKY:
        again = "leaves calls without an answer" if "got no answer" in f.actual else "hung once"
        return f"{c.tool} {again}{when}, and {'once ' * (again != 'hung once')}the whole server stopped answering", \
            "Every client waits until someone restarts the server.", "run the line above a few times, and look for a lock or a connection that is never given back."
    if c.oracle == "no_crash" and "hang" in f.actual:
        return f"{c.tool} hangs{when}, and the whole server stops answering", "Every client waits until someone restarts the server.", fix
    if c.oracle == "no_crash":
        return f"{c.tool} kills the server{when}", "Everyone connected to the server loses it, not only this caller.", fix
    code = next((st.record.protocol_error_code for r in f.runs for st in r.observation.steps if st.record.protocol_error_code is not None), None)
    if c.tool == NO_TOOL and c.oracle == "no_unhandled_exception" and c.outcome == "note" and code is not None:
        means = {-32603: "-32603 says that the server itself broke. ", -32601: "-32601 says that the server does not know the request tools/call. "}
        return (f"a call of a tool that does not exist gets the wrong error code: {code} instead of -32602",
                f"{means.get(code, '')}The example in the MCP rules has -32602 here.", "answer with the code -32602 (invalid params).")
    if NOT_HERE in f.actual:
        said = f.actual.partition("(-32603): ")[2].partition(f" {NOT_HERE}")[0].removeprefix("MCPError: ").rstrip(".")
        return (f"{c.tool} did not work here: {textwrap.shorten(said, 160, placeholder=' …')}", "What it needs was missing during the scan (a network, a key, "
                "a program), so vetto cannot tell whether it works.", "start or give it what it asks for, then scan again.")
    if c.oracle == "no_unhandled_exception" and not is_tool and c.outcome == "note" and f.verdict != Verdict.FLAKY:
        if c.message.endswith(PROMPT):
            who = _NOBODY[NO_PROMPT] if c.tool == NO_PROMPT else f"the prompt {c.tool} without a required argument"
            return (f"{who} gets the wrong error code: -32603 instead of -32602", "-32603 says that the server itself broke. The official "
                    "Python SDK before 2.4 answers like this by itself.", "update the SDK. With another SDK, answer with the code -32602 (invalid params).")
        return (f"{c.tool} answers a value that vetto made up with an internal error (-32603)", "That says that the server itself broke. "
                "A client cannot tell it from a value that only does not exist.", "answer with an error of its own for a value the server does not know.")
    if c.oracle == "no_unhandled_exception" and c.outcome == "fail":
        if not is_tool:
            return f.actual, INTERNAL, fix
        return (f"{c.tool} breaks with an internal error{when}", "The AI model cannot see what was wrong, so it cannot try again better.",
                fix if not allowed else "catch the exception, and answer with isError: true and a short message.")
    if c.oracle == "security_not_executed" and "reads any file" in f.actual:
        return (f"{c.tool} reads any file on the computer: it returned /etc/passwd", "Many file tools are meant to. If this one is only for "
                "one folder, whoever can send it text can read everything else too.",
                "say in the description which files it may read, or refuse every path outside its folder.")
    if c.oracle == "security_not_executed":
        what, why, fix = _HACKED[str(f.case.meta.get("payload_kind"))]
        return f"{c.tool} {what} (field {f.case.meta.get('field')})", why, fix
    if c.oracle == "no_stack_trace_leak":
        return (f"{c.tool} sends a stack trace to the caller{when}", "It shows your code and paths, and does not tell the model what to do.",
                "catch the exception, and answer with a short message.")
    if c.message in _HABITS:
        return (f"{c.tool} {c.message[0].lower()}{c.message[1:]}{_fields(c)}", *_HABITS[c.message])
    if c.message in (UNMARKED, FAILED):
        did = f"refuses wrong input, but does not mark the answer as an error{when}" if c.message == UNMARKED else \
            "says that a call failed, but does not mark the answer as an error"
        return (f"{c.tool} {did}", "Without isError: true, a client and its AI model take the text for a result.",
                "set isError: true on every answer that says no.")
    if c.oracle == "rejects_invalid":
        return (f"{c.tool} accepts input its own schema forbids{when}", "A wrong call looks like a success, so nobody notices the mistake.",
                "refuse it with an error, or change the schema to allow it.")
    if c.oracle == "accepts_valid":
        answer = next((x for r in f.runs for st in r.observation.steps if (x := st.record.result_text or st.record.protocol_error)), "")
        return (f"{c.tool} refuses input its own schema allows{when}", "A model that follows the schema gets an error"
                + (f': "{textwrap.shorten(answer, 90, placeholder=" …")}"' if answer else "."),
                next((fix for said, fix in _MAYBE_FINE.items() if said in f.actual), "accept it, or write the limit into the schema."))
    said, quote = _QUOTE.sub("", f.actual).strip(), _QUOTE.search(f.actual)
    said = re.sub(r"(vetto made this value up\.).*", r"\1", said, flags=re.S)  # the advice after it is the fix below
    if c.oracle == "schema_conformance":
        return (f"{c.tool} returns data that breaks its own outputSchema: {said.split('outputSchema: ', 1)[-1]}",
                "Clients check the result against that schema, and may refuse it.", "correct the result or the outputSchema.")
    rule = next((o.evidence.get("rule") for r in f.runs for o in r.oracle_results if o.passed is False), None)
    if quote:
        return said, f'The MCP rules say: "{quote.group(1)}"', (RULES[rule].fix if rule in RULES else "") or "change it to follow that rule."
    return said, *next((v for k, v in _SAID.items() if k in said), _PLAIN.get(c.oracle, ("", "")))


_NOBODY = {NO_TOOL: "a tool that does not exist", NO_PROMPT: "a prompt that does not exist"}


def _fields(c: Cluster) -> str:
    """" (a, b)": where a habit was seen. Empty for any other finding, which names its own field."""
    names = list(dict.fromkeys(str(f.case.meta.get("field") or "") for f in c.findings)) if c.message in _HABITS else []
    return f" ({', '.join(names[:4])}{f' and {len(names) - 4} more' * (len(names) > 4)})" if any(names) else ""


def shortest(c: Cluster) -> CaseResult:
    """The example to show: a fail before a note, then the one with the shortest command."""
    return min(c.findings, key=lambda f: (f.evidence is None or f.evidence.value != c.outcome, len(f.reproduce) or 9999))


def by_kind(clusters: list[Cluster]) -> list[list[Cluster]]:
    """The same kind of finding in several tools is one thing to read. A harmless habit comes after all the others."""
    kinds: dict[tuple[str, str, str], list[Cluster]] = {}
    for c in clusters:
        kinds.setdefault((c.outcome, c.oracle, c.message), []).append(c)
    return sorted(kinds.values(), key=lambda group: (group[0].outcome != "fail", group[0].message in _HABITS))


def told(group: list[Cluster]) -> tuple[str, str, str]:
    """explain() for one kind of finding, with the other tools that have it."""
    what, why, fix = explain(group[0])
    if more := [_NOBODY.get(x.tool, x.tool) + _fields(x) for x in group[1:]]:
        what = what.removesuffix(".") + f". The same in {', '.join(more[:4])}" + (f" and {len(more) - 4} more" if len(more) > 4 else "")
    return what, why, fix


def _some(n: int, thing: str) -> str:
    return f"{n} {thing}{'s' * (n != 1)}"


def verdict(run: RunResult) -> str:
    clusters = cluster_findings(run.findings())
    places = sum(c.outcome == "fail" for c in clusters)
    fails = sum(group[0].outcome == "fail" for group in by_kind(clusters))
    notes = sum(group[0].outcome != "fail" for group in by_kind(clusters))
    if run.verdict == "NO DATA":
        text = "vetto could not really test this server. " + " ".join(run.verdict_reasons[:1])
        if notes:
            text += f" It noted {_some(notes, 'thing')} all the same."
    elif fails:
        text = f"vetto found {_some(fails, 'problem') if places == fails else _some(fails, 'kind') + ' of problem'} in this server" + (
            f", in {places} places" if places > fails else "") + (f", and {_some(notes, 'smaller thing')} to look at" if notes else "") + "."
    elif notes:
        text = f"Nothing broke. vetto noted {_some(notes, 'thing')} you may want to look at."
    else:
        text = "vetto found no problems in what it checked. The table says what that was."
    if fails and (nothing := barely(run)):
        text += f" But that is about its errors: vetto saw little or nothing of what it does. {nothing}"
    if left := len(cut(run)):
        text += f" The time limit left out {left} of {len(run.results)} checks: --full runs them all."
    if known := len(run.suppressed_findings()):
        text += f" {_some(known, 'known finding')} not counted."
    return text


def checked(run: RunResult, again: str, width: int) -> list[str]:
    """The coverage table in a few lines; the full one names every item."""
    out = [f"What was checked{f' (MCP {run.surface.protocol_version})' if run.surface and run.surface.protocol_version else ''}"]
    writes: list[str] = []
    unclear: list[str] = []
    described = 0
    listed = {r.kind for r in run.coverage}
    for kind in ("tool", "resource", "template", "prompt", "completion", "list"):
        if rows := [r for r in run.coverage if r.kind == kind]:
            why = Counter(re.sub(r"^error handling only: the \w+ ", "", r.reason) for r in rows if r.reason)
            writes += [r.unlock for r in rows if r.unlock.startswith(("--sandbox ", "--allow-side", "--allow-destr")) and r.status == SKIPPED]
            described += sum(r.unlock.startswith("--allow-described") and r.status == SKIPPED for r in rows)
            unclear += [r.name for r in rows if r.unlock.startswith("--allow-tool ") and r.status == SKIPPED]
            out.append(f"  {PLURAL[kind]:<19}{sum(r.status == TESTED for r in rows):>3} of {len(rows):<4}"
                       + "; ".join(f"{reason} ({n})" for reason, n in why.most_common(3)))
    if missing := [m for m in not_declared(run.surface) if m.removesuffix("s") not in listed]:
        out.append(f"  {'not offered':<21}{', '.join(missing)}")
    if run.usability:
        out.append(f"  {'tips for AI models':<21}{len(run.usability)}, about names and descriptions: vetto show lists them")
    if later := ", ".join(r.name for r in run.coverage if r.kind == "feature" and r.status == UNSUPPORTED):
        out.append(f"  {'not possible yet':<21}" + textwrap.shorten(later, width - 23, placeholder=" …"))
    if again and (value := missing_value(run)):
        out.append(f"{value[0]}: {again} {value[1]}")
    if again and (cut_off := sum(r.kind == "tool" and r.unlock == "--network" for r in run.coverage)):
        out.append(f"{_some(cut_off, 'tool')} wanted the network, which the container does not have. To leave it on (what they reach there is real): {again} --network")
    if described and again:
        out.append(f"{_some(described, 'tool')} {'says' if described == 1 else 'say'} only in the description that {'it reads' if described == 1 else 'they read'}, "
                   f"so vetto left {'it' if described == 1 else 'them'} out. If that is true: {again} --allow-described")
    if unclear and again:
        some = unclear if len(unclear) <= 3 else unclear[:1]
        out.append(f"If {', '.join(some) if len(unclear) <= 3 else 'one of them'} only read{'s' if len(some) == 1 else ''}: {again} "
                   + " ".join(f"--allow-tool {shlex.quote(name)}" for name in some))
    if writes and again:
        own, n = sum(u.startswith("--sandbox") for u in writes), len(writes)
        flags = " ".join(writes[0].split()[:2]) if own else " ".join(dict.fromkeys(u.split()[0] for u in writes))
        where = "With data you can throw away" if not own else "In a throwaway container" if "docker" in flags else "On a test account" + (f" vetto can try {own} of them" if own < n else "")
        out.append(f"{n} tool{'s were' if n > 1 else ' was'} not tested, because {'they' if n > 1 else 'it'} may write. {where}: {again} {flags}")
    return out


def in_three_lines(run: RunResult) -> list[tuple[str, str]]:
    """The top of summary.md: what was found, what to do first, and how much was tested."""
    kinds = by_kind(cluster_findings(run.findings()))
    advice = [line for line in checked(run, "add", WIDTH)[1:] if not line.startswith("  ")]
    if kinds:
        what, _, fix = told(kinds[0])
        first = ("Fix first" if kinds[0][0].outcome == "fail" else "Look at first", f"{what.removesuffix('.')}. What to do: {fix}")
    else:
        first = ("Do first", advice.pop(0) if advice and barely(run) else "nothing has to be fixed." if run.verdict != "NO DATA" else "read why, in the line above.")
    items = [(PLURAL[k], [r.status == TESTED for r in run.coverage if r.kind == k]) for k in ("tool", "resource", "template", "prompt")]
    seen = ", ".join(f"{name} {sum(done)} of {len(done)}" for name, done in items if done) or "nothing the server offers"
    return [("Found", verdict(run)), first, ("Tested", " ".join([f"{seen}, with {sum(r.verdict in DECIDED for r in run.results)} checks.", *advice]))]


def missing_value(run: RunResult) -> tuple[str, str] | None:
    """(what to give vetto, the flag) when tools refused every call and one value is likely to change that."""
    refused = {r.name for r in run.coverage if r.kind == "tool" and r.reason.startswith(ONLY_ERRORS) and "--example" in r.unlock}
    if not refused or not barely(run):
        return None
    if any(wants_key(st.record) for r in run.results for x in r.runs for st in x.observation.steps if st.call.tool in refused):
        return "It wants a key. Pass one on from your shell", "--env NAME_OF_THE_KEY"
    asked = Counter[str](name for t in run.tools if t.name in refused for name in t.input_schema.get("required") or []
                         if isinstance(name, str) and re.fullmatch(r"[\w.-]+", name))
    if not asked:
        return None
    name, n = asked.most_common(1)[0]
    takes = {t.name for t in run.tools if t.name in refused and name in (t.input_schema.get("required") or [])}
    said: dict[bool, set[str]] = {True: set(), False: set()}
    for st in (st for r in run.results for x in r.runs for st in x.observation.steps if st.call.tool in refused):
        if st.call.expect != Expectation.REJECT:
            said[st.call.tool in takes].add((st.record.result_text or st.record.protocol_error or "").replace(st.call.tool, "")[:60])
    if said[True] & said[False]:
        return None  # tools without that parameter fail in the same words: something else is missing, such as a program
    return f"{_some(n, 'tool')} may work with a real '{name}'", f"--example {name}=<a real one>"


def rows(lines: list[str], width: int) -> int:
    return sum(max(1, -(-len(x) // width)) for x in lines)


def first_screen(run: RunResult, again: str = "", width: int = WIDTH) -> list[tuple[str, str]]:
    """(line, style) pairs that fill at most LINES rows of a terminal that is ``width`` wide. Only a command may be
    wider: broken into lines here, it could not be copied."""
    width = max(width, 50)
    clusters = cluster_findings(run.findings())
    first = [c for c in clusters if c.outcome == "fail"] or clusters
    fails = by_kind(first)

    def wrap(text: str, style: str = "", indent: str = "", limit: int = 2) -> list[tuple[str, str]]:
        return [(x, style) for x in textwrap.wrap(printable(text), width, subsequent_indent=indent, max_lines=limit,
                                                  placeholder=" …", break_on_hyphens=False)]

    head = wrap(verdict(run), "bold", limit=3)
    title, *table = checked(run, again, width)
    tail = [("", ""), (title, "bold")]
    for line in table:
        tail += wrap(line, "", " " * 30) if line.startswith(" ") else [(printable(line), "")]
    for shown in (3, 2, 1, 0):
        middle: list[tuple[str, str]] = []
        for i, group in enumerate(fails[:shown], 1):
            c, (what, why, fix) = group[0], told(group)
            middle += wrap(f"{i}. {what}", "bold red" if c.outcome == "fail" else "yellow", "   ")
            middle += wrap(f"   Why:  {why}", "", " " * 9) if why else []
            if command := printable(shortest(c).reproduce):  # shown whole or not at all: half of one is of no use
                middle.append(("   Try:  " + (command if len(command) <= 3 * width - 9 else "the command is long: vetto show prints it"), "green"))
            middle += wrap(f"   Fix:  {fix}", "", " " * 9) if fix else []
        if middle:
            seen, every = (sum(len(g) if g[0].outcome == "fail" else 1 for g in x) for x in (fails[:shown], fails))
            part = f" ({seen} of {every})" if every > seen else ""
            middle = [("", ""), (("Fix these first" if first[0].outcome == "fail" else "Worth a look") + part, "bold"), *middle]
        if rows([line for line, _ in (*head, *middle, *tail)], width) <= LINES:
            break
    return [*head, *middle, *tail]
