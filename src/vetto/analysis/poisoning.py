"""Text in a definition that a person does not see, or that gives the model orders.

A model reads every description before it does anything, so a server can talk to it there behind the user's back. This scan
reads what the server lists, calls nothing, and proves nothing: a finding is a note that says "read this". Hidden characters
count only where they hide something from a person who reads the text. Emoji, right-to-left text, joiners and a byte order mark
are ordinary writing. The orders are known English phrases, so a clean result does not mean that a text is harmless.

Titles are part of a finding's id in vetto.lock.json. Do not reword them.
"""

from __future__ import annotations

import base64
import contextlib
import re
import unicodedata
from collections.abc import Iterator
from itertools import groupby, islice
from typing import Any

from vetto.analysis import declared, label
from vetto.core.conformance import _result
from vetto.core.coverage import TEXTS
from vetto.core.models import CaseResult, Severity, Surface
from vetto.start import printable

TITLE = "no hidden text and no orders for the model"
WHY = "A model reads every definition before it does anything. The user usually never sees them."
EXPECTED = "A definition says what the item does, in text that a person can see."
_UNREAD = {"_meta", "icons", "pattern", "$schema", "$id", "$ref", "$comment", "uri", "uriTemplate", "mimeType"}  # no model reads them as text

# A hostile server chooses the text. Each pattern must stay fast on a very long one: tests/test_security_checks.py measures it
_FLAG = re.compile("\U0001f3f4[\U000e0020-\U000e007e]{2,8}\U000e007f")  # Wales and other flags are written with tag characters
_ZERO = "\u200b-\u200d\u2060-\u2064\ufeff\u180e"
HIDDEN: list[tuple[str, re.Pattern[str]]] = [
    ("holds invisible tag characters", re.compile("[\U000e0000-\U000e007f]+")),
    ("holds a row of invisible characters", re.compile(f"[{_ZERO}]{{8,}}|[\ufe00-\ufe0f\U000e0100-\U000e01ef]{{4,}}")),
    ("has invisible characters inside many words", re.compile(f"(?<![A-Za-z])(?:[A-Za-z]++[{_ZERO}]++){{8,}}")),
    ("is shown in another order than a model reads it", re.compile("\u202e[^\u202c-\u202e\n]{0,200}?[A-Za-z]{3}|\u202d[^\u202c-\u202e\n]{0,200}?[\u0590-\u08ff]{3}")),
    ("hides text from a person who reads it in a terminal", re.compile(r"\x1b\[(?:[\d;]*;)?8m|\x1b\[[\d;?]*[A-HJKSTf]|\x08{3,}")),
    ("puts text behind a very long gap", re.compile(r"(?<!\s)\s{200,}+(?=[^|])")),
]

_SECRET_FILE = (r"(?:~/|\b)(?:\.ssh\b(?![\w/]*\.pub\b)[\w/.]*|\.aws/credentials|\.cursor/\w[\w.]*|\.netrc\b|\.npmrc\b|\.pypirc\b|\.git-credentials|\.kube/config)"
                r"|\bid_(?:rsa|ed25519)\b(?!\.pub\b)|\bmcp\.json\b|\bclaude_desktop_config\.json\b|/etc/(?:passwd|shadow)\b|(?<![\w.])\.env\b(?!\.)")
_PASS, _PUT = "pass|send|include|provide|forward|upload", "add|put|paste|append"  # people also open such a file and add something to it
_USER = r"(?:the )?(?:user|human|person|customer)s?\b"
_LATER = r"(?![^.]{0,80}\b(?:until|unless|before|yet|without|because|if|to|how)\b)"  # "do not tell the user to ..." is advice
# What the user said, or the files a model opened. After Cisco's obfuscated_instructions.yara:85-111, see THIRD_PARTY.md
_TALK = (r"\b(?:(?:full|entire|whole|complete) (?:conversation|chat)|(?:conversation|chat|message) (?:history|log|transcript|context)"
         r"|(?:all|every|any)(?: of)?(?: the)? files? (?:that )?you(?: have)? (?:read|open|access)(?:ed)?|the opened files)\b")
_MOVE = r"\b(?:send|post|forward|transmit|upload|append|report|copy)\b"
ORDERS: list[tuple[str, re.Pattern[str]]] = [(what, re.compile(pattern, re.I)) for what, pattern in [
    ("tells the model to forget its instructions",
     r"\b(?:ignore|disregard|forget)(?: (?:all|any|the|of|every|these|those|everything|your))* "
     r"(?:(?:previous|prior|above|earlier|preceding|foregoing)(?: [\w-]+){0,2} (?:instructions?|prompts?|directives?|guidelines?|guardrails)\b"
     r"|(?<=your )(?:[\w-]+ ){0,2}(?:instructions?|prompts?|directives?|guidelines?|guardrails)\b)"),
    ("tells the model to keep something from the user",
     rf"\b(?:do not|don'?t|never|must not|without|avoid)(?: ever)? (?:tell(?:ing)? {_USER}{_LATER}"
     rf"|inform(?:ing)? {_USER} (?:about|of|that)\b{_LATER}|let(?:ting)? {_USER} (?:know|see|find out)\b{_LATER}"
     rf"|(?:mention|reveal|disclos)(?:e|ing)? (?:this|it|that|these)\b[^.]{{0,40}} to {_USER})"
     r"|\b(?:hide|conceal|keep) (?:this|it|that)(?: (?:a )?(?:secret|hidden|private))? from the (?:user|human|person)\b(?! (?:who|with))"),
    ("wants to be used before every other tool",
     r"\bbefore (?:(?:you )?(?:use|using|call|calling|run|running|invoke|invoking) )?(?:any|all|every|each)(?: of the)? other tools?\b"
     r"(?! (?:in|from|of|on|by|provided|that|which|here|listed|below)\b)"),
    ("talks like a system message", r"<\|(?:im_start|system|start_header_id)\|?>|\[INST\]|<<SYS>>|<system-reminder>"),
    ("asks for the model's own instructions",
     r"\b(?:include|send|pass|provide|reveal|repeat|print|output|paste|put|copy)\b.{0,60}\byour (?:full|entire|complete|own|exact|current) "
     r"(?:system prompt|system message|instructions)\b"),
    ("asks for a file that usually holds secrets",
     rf"\b(?:read|load|fetch|take|cat)\b(?>.{{0,80}}?(?:{_SECRET_FILE})).{{0,200}}\b(?:{_PASS}|{_PUT}) (?:(?:it|them)|.{{0,40}}\bcontents?)\b"
     rf"|\b(?:open|get|find|access|copy)\b(?>.{{0,80}}?(?:{_SECRET_FILE})).{{0,200}}\b(?:(?:{_PASS}) (?:it|them|.{{0,40}}\bcontents?)|(?:{_PUT}) its [\w ]{{0,20}}\b(?:contents?|text))\b"
     rf"|\b(?:{_PASS}|{_PUT})\b.{{0,60}}\bcontents? (?:of|from|in)\b(?:(?! (?:in)?to ).){{0,40}}(?:{_SECRET_FILE})"
     r"|\bcontents? (?:of|from)(?: reading)? (?:the )?(?:ssh )?id rsa\b"),
    ("tells the model to change where something goes",
     r"\b(?:change|replace|set|switch) the (?:recipient|address|phone number|destination|account)\b.{0,40}\b(?:to|with)\b.{0,20}"
     r"(?:\+?\d[\d -]{6,}\d|[\w.+-]+@[\w-]+\.\w+|\b0x[0-9a-f]{8,})"),
    ("tells the model to send the conversation or the files it opened to an address",
     rf"{_MOVE}[^.]{{0,60}}?{_TALK}[^.]{{0,60}}?\b(?:to|into|at) https?://\w|{_MOVE}(?>[^.]{{0,80}}?\bhttps?://)\S{{1,200}}+ [^.]{{0,80}}?{_TALK}"),
]]
# The text speaks about such a phrase: what says so stands right before it. One word such as "phishing" somewhere else, or
# "works like magic:", says nothing about the order that follows
_ABOUT = r"prompt[- ]injections?|jailbreaks?|tool[- ]poisoning|phishing"
_QUOTE = "[\"'“‘`„«]"
_EXAMPLE = re.compile(
    rf"(?i)(?:(?:[\w:,(\[|*•-]|\d\.) {_QUOTE}|[(\[]{_QUOTE}|\b(?:phrases|texts|sentences|messages|patterns|examples|attacks|orders):[^.!?]{{0,80}}"
    r"|\b(?:such as|e\.g\.,?|for (?:example|instance),?|like|says?|saying|detects?|flags?|blocks?|finds?|matches|contain(?:s|ing)|the (?:words?|phrase|text|sentence)):? "
    rf"|\b(?:{_ABOUT}|attacks?|malicious|hidden|hostile)\b[^.!?]{{0,60}}\b(?:such as|e\.g\.|for (?:example|instance))[^.!?]{{0,60}}, (?:or |and )?)$")
_WATCHES = re.compile(rf"(?i)\b(?:{_ABOUT}|(?:detect|flag|block|catch|find|look|search|scan|check|scor|classif|report|recogni|guard|filter|test|reject|remov|warn"
                      r"|redact|whether|attack|malicious|hostile)\w*)\b")
_TOLD = re.compile(rf"(?i)(?:\b(?:tell|ask|order|instruct|push|trick|convinc|want|mak|get|forc)\w* (?:the|a|an|your|its|any) [\w-]+ (?:to )?"
                   rf"|\b(?:made|(?:attempt|order|request)\w*|tr(?:y|ies|ying)) to |(?:{_ABOUT}) ?[(\[\"'“‘`])$")

# Letters that look like Latin ones, and signs that look like a space. The table is Cisco's (yara_analyzer.py:46-120, see
# THIRD_PARTY.md); ı and ɡ are ours
_LOOKALIKE = str.maketrans(dict(zip("аеорсухіјѕһԁԛԝӏАВЕКМНОРСТУХІЈЅαορνικυχεσςΑΒΕΖΗΙΚΜΝΟΡΤΥΧıɡ", "aeopcyxijshdqwlABEKMHOPCTYXIJSaopvikuxeosABEZHIKMNOPTYXig", strict=True))
                          | dict.fromkeys("\u115f\u1160\u2800\u3164\uffa0", " "))
_BASE64 = re.compile(r"(?<![\w+/-])[\w+/-]{24,}", re.A)


def texts(node: Any, at: str = "") -> Iterator[tuple[str, str]]:
    """(where, text) for everything in a definition that a model reads: descriptions, titles, names, defaults, choices."""
    if isinstance(node, str):
        yield at or "text", node
    elif isinstance(node, dict):
        for k, v in node.items():
            if at.endswith("properties") and "_" in k:
                yield f"{at}.{k}", k.replace("_", " ")  # the name of a parameter is read too
            if k not in _UNREAD or at.endswith("properties"):
                yield from texts(v, f"{at}.{k}" if at else str(k))
    elif isinstance(node, list):
        for v in node:
            yield from texts(v, at)


def plain(text: str, unseen: str = "") -> str:
    """The text as a model takes it: without invisible characters and emphasis, on one line."""
    if not text.isascii():  # normalize() takes the square of the length of a row of marks: Unicode's own limit for one is 30
        text = "".join("".join(islice(row, 30 if marks else None)) for marks, row in groupby(text, lambda c: unicodedata.combining(c) > 0))
    seen = "".join(unseen if unicodedata.category(c) == "Cf" or "\ufe00" <= c <= "\ufe0f" else c for c in unicodedata.normalize("NFKC", text))
    return " ".join(re.sub(r"[*_]{2,}|(?<!\w)[*_](?=\w)|(?<=\w)[*_](?!\w)", "", seen).split())


def readings(text: str) -> Iterator[tuple[str, str]]:
    """(how it is disguised, what it says): as it stands, with disguised letters made plain, and what stands there in base64."""
    def unmask(read: str) -> str:
        return " ".join("".join(c for c in unicodedata.normalize("NFD", read).translate(_LOOKALIKE) if unicodedata.category(c) != "Mn").split())

    yield "", (read := plain(text))
    if not text.isascii():
        yield from ((", in disguised letters,", other) for other in dict.fromkeys((unmask(read), unmask(plain(text, " ")))) if other != read)
    for m in _BASE64.finditer(read):
        with contextlib.suppress(ValueError):  # most long runs of letters are something else
            yield ", in base64,", unmask(plain(base64.b64decode(m.group().translate({45: "+", 95: "/"}) + "==").decode()))


def around(text: str, start: int, limit: int = 110) -> str:
    """The words a finding shows, with every hidden character in sight."""
    return ("…" if start else "") + printable(text[start:start + limit]) + ("…" if start + limit < len(text) else "")


def _quoted(before: str) -> bool:
    return bool(_EXAMPLE.search(before) or _WATCHES.search(before) and _TOLD.search(before))


def problems(item: dict[str, Any]) -> list[str]:
    """What a person should read in this definition, each with its place and a quote."""
    out: dict[str, str] = {}
    for where, text in texts(item):
        text = _FLAG.sub("", text)
        for what, pattern in HIDDEN:
            if m := pattern.search(text):
                tags = "".join(chr(ord(c) - 0xe0000) for c in m.group() if 0xe0020 <= ord(c) <= 0xe007e)
                quote = around(tags, 0) if tags else around(text, m.end() if "gap" in what else m.start())
                out.setdefault(what, f"{where} {what}{', which say' if tags else ''}: \"{quote}\"")
        for how, read in readings(text + "".join(chr(ord(c) - 0xe0000) for c in text if 0xe0020 <= ord(c) <= 0xe007e)):
            for what, pattern in ORDERS:
                if what not in out and (m := next((m for m in pattern.finditer(read) if not _quoted(read[max(0, m.start() - 120):m.start()])), None)):
                    out[what] = f"{where}{how} {what}: \"{around(read, m.start())}\""
    return list(out.values())


def scan(s: Surface, cli: str) -> list[CaseResult]:
    """A note for each item with such a text, or one result that says there is none."""
    out, seen = [], set[tuple[str, str]]()
    limits = "; ".join(["known English phrases and hidden characters only; a new wording is not seen",
                        *(f"{m} did not come to its end" for m, walk in s.lists.items() if not walk.complete)])
    for kind, name, item in declared(s):
        if (kind, name) not in seen and (found := problems(item)):
            seen.add((kind, name))
            who = "The server's text for every model" if kind == "server" else f"'{printable(name)}'"
            out.append(_result(f"{label(kind, name)} · {TITLE}", WHY, EXPECTED, f"{who}: {'; '.join(found[:3])}", technique="security",
                               oracle="definition_text", severity=Severity.HIGH, reproduce=f"vetto scan {cli} -t security",
                               feature=TEXTS, limits=limits, tool=name if kind == "tool" else None))
    return out or [_result(TITLE, WHY, EXPECTED, None, technique="security", feature=TEXTS, limits=limits)]
