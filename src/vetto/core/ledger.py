"""What vetto may write: on a test account, only what it made itself in this run.

Every text it writes starts with ``vetto-test-<run>``. An item belongs to vetto when the answer of a create call names it by
an id, never by a guess: ``note_id``, an id inside ``note``, or an id that vetto saw next to its own text. ``refuse`` stands
in front of every tool call of a scan. Without a sandbox it lets through what the safety settings allow, and nothing else. On
a test account a tool that writes gets through only when every argument that points at something points at an item of vetto's
own.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import secrets
import time
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from vetto.config import Config, Scenario
from vetto.core.models import NO_TOOL, Risk, StepOutcome, ToolCall, ToolCallRecord, ToolSpec
from vetto.harvest import singular
from vetto.safety import _DESTRUCTIVE_FORMS, _SIDE_EFFECT_FORMS, is_allowed, slow_by_design, words
from vetto.schema.analysis import is_valid, resolve, types_of, valid_value

PATIENCE = 5.0  # seconds a change may take to show up in a get or a list
MAX_PAGES = 25
CREATE, UPDATE, DELETE, READ = "create", "update", "delete", "read"


def _set(text: str) -> frozenset[str]:
    return frozenset(text.split())


_VERBS = {w: what for what, ws in ((CREATE, "create add insert new make save store"), (UPDATE, "update edit modify rename patch change"),
                                   (DELETE, "delete remove del destroy trash"), (READ, "get list read fetch show view describe")) for w in ws.split()}
# in the name of a tool: never called on an account, whatever vetto owns
_BROAD = _set("all everything every any bulk batch many multiple mass purge wipe clear truncate reset empty flush nuke drop erase prune cleanup")
_REACHES = _set("send post message mail email sms notify notification invite invitation member user account pay payment payout charge refund invoice "
                "order checkout purchase buy book booking reservation subscription subscribe transfer withdraw publish release deploy deployment run "
                "exec execute shell command script code sql job workflow automation schedule cron trigger start stop restart webhook call request "
                "tweet share approve submit merge push commit permission role grant token secret password credential instance server vm cluster "
                "machine domain campaign ad")
_SAYS = re.compile(r"(?i)\b(sends?|emails?|e-mails?|notif(y|ies)|invites?|charges?|publish(es)?|deploys?|executes?|purchases?|pays?|"
                   r"(deletes?|removes?|updates?) (all|every|everything))\b")
_TO_PEOPLE = _set("to cc bcc recipient attendee invitee phone sms webhook channel")
_IDS = {w: kind for kind in ("id", "uuid", "key", "slug", "path", "number", "ref", "handle") for w in (kind, kind + "s")}
_PLACES = _set("parent target source src dest destination from to into folder directory dir container project workspace board owner assignee "
               "collection database table repo repository group team org organization channel thread list column section space bucket")
_VERSION = _set("version etag rev revision sha checksum")
_WIDER = _set("all everything filter where query pattern glob recursive cascade force")  # makes a delete reach further
_TEXTS = _set("title name text body content description summary note notes subject")  # sent also when a tool can do without
_STOP, _PREPOSITION = _set("a an the one single by id ids my existing"), _set("in to from for with by on at of and")
_NOT_ONE = _set("all any none null undefined true false root default me self 0") | {""}
PAGING = (("limit", "pagesize", "perpage", "maxresults", "count", "size"), ("cursor", "pagetoken", "nexttoken", "nextcursor", "after"),
           ("page", "pagenumber"), ("offset", "skip"))
_NEXT = ("nextcursor", "nextpagetoken", "nexttoken", "endcursor", "next", "cursor")
_DELETED = _set("deleted isdeleted deletedat archived isarchived archivedat trashed intrash removed")
# a refusal that does not say that the item is gone
_NOT_GONE = re.compile(r"(?i)rate.?limit|too many requests|busy|try again|timed? ?out|unavailable|unauthori[sz]ed|forbidden|permission|denied|"
                       r"expired|credential|token|connection|session|internal|\b(401|403|429|50[0-4])\b")
OURS = re.compile(r"vetto[-_]?test[-_]?[0-9a-f]{6}[-_]?\d{2,}")  # a text that vetto wrote
NO_ID = "without an id it may act on more than one item"
GONE = {"gone": "deleted and gone", "marked as deleted": "deleted, and the server keeps it marked as deleted"}
STATES = {**GONE, "there": "still there", "unknown": "not checked"}


def plain(text: Any) -> str:
    """Only letters and digits, in lower case: servers trim, change the case and turn a dash into something else."""
    return re.sub(r"[\W_]+", "", str(text)).casefold()


def thing_of(text: str) -> str:
    """"Meeting notes" -> "meeting_note"."""
    ws = words(text)
    return "_".join([*ws[:-1], singular(ws[-1])]) if ws else text


def purpose(tool: ToolSpec) -> tuple[str, str]:
    """("create", "note") for create_note and notes_create. ("", "") when the name does not say it."""
    ws = words(tool.name)
    at = next((i for i, w in enumerate(ws) if w in _VERBS), None)
    if at is None or (_VERBS[ws[at]] != READ and len({_VERBS.get(w, READ) for w in ws} - {READ}) > 1):
        return "", ""
    after = [w for w in ws[at + 1:] if w not in _VERBS]
    end = next((i for i, w in enumerate(after) if i and w in _PREPOSITION), len(after))
    return _VERBS[ws[at]], thing_of(" ".join([w for w in after[:end] if w not in _STOP] or [w for w in ws[:at] if w not in _STOP]))


def why_never(tool: ToolSpec, named: bool = False) -> str:
    """Why this tool is not called on a test account, or "". ``named``: the user wrote it into a scenario, so what its name and
    description leave open is decided. What acts broadly or reaches people stays out all the same."""
    ws, (what, thing) = words(tool.name), purpose(tool)
    if _BROAD & set(ws):
        return "it may act on more than one item"
    if _REACHES & {singular(w) for w in ws} or _TO_PEOPLE & {singular(w) for n in fields_of(tool)[1] for w in words(n)[-1:]}:
        return "it may reach people, cost money or start something"
    if slow_by_design(tool):
        return "it says that it waits on purpose"
    if not named and (m := _SAYS.search(tool.description or "")):
        return f"its description says '{m.group()}', so it may do more than write one item"
    unclear = what in ("", READ) or not thing or any(w in _DESTRUCTIVE_FORMS | _SIDE_EFFECT_FORMS and _VERBS.get(w) != what for w in ws)
    return "its name does not say that it creates, updates or deletes one item" if unclear and not named else ""


def fields_of(tool: ToolSpec) -> tuple[dict[str, Any], list[str]]:
    """(its parameters, the required ones)"""
    root = tool.input_schema or {}
    whole = resolve(root, root)
    fields = {n: resolve(s, root) for n, s in (whole.get("properties") or {}).items()}
    return fields, [r for r in whole.get("required") or [] if r in fields]


def _points_at(name: str) -> tuple[str, str] | None:
    """(kind, thing) of an argument that names something that exists: ("id", "folder") for folder_id. None: it is content."""
    ws = words(name)
    if not ws or _VERSION & set(ws):
        return None
    if ws[-1] in _IDS:
        return _IDS[ws[-1]], "_".join(ws[:-1])
    return ("id", "_".join(w for w in ws if w != "name")) if _PLACES & set(ws[-2:] if ws[-1] == "name" else ws[-1:]) else None


def _called(tool: ToolSpec, thing: str) -> list[str]:
    """What this tool may call the thing: meeting_note, note, and what its own name says."""
    return [x for t in dict.fromkeys((thing, purpose(tool)[1])) if t for x in dict.fromkeys((t, t.rsplit("_", 1)[-1]))]


def own_fields(tool: ToolSpec, thing: str) -> dict[str, str]:
    """The arguments that name the item itself -> their kind."""
    mine = ("", *_called(tool, thing))
    return {n: p[0] for n in fields_of(tool)[0] if (p := _points_at(n)) and p[1] in mine}


def answer_of(rec: ToolCallRecord) -> Any:
    """The answer as data when it is JSON, else as text."""
    data = rec.structured["result"] if isinstance(rec.structured, dict) and set(rec.structured) == {"result"} else rec.structured  # Python SDK
    if data is not None and not isinstance(data, str):
        return data
    text = (data if data is not None else (rec.result_text or "").split("[server stderr]")[0]).strip()
    for one in (text, "[" + re.sub(r"\}\s*\n\s*\{", "},{", text) + "]") if text[:1] in ("{", "[") else ():  # older SDKs: one JSON text for each entry
        with contextlib.suppress(ValueError):
            return json.loads(one)
    return text


def failed(rec: ToolCallRecord) -> bool:
    return bool(rec.is_error or rec.protocol_error or rec.timed_out)


def refused(rec: ToolCallRecord) -> bool:
    """The server itself said no. A server that died or did not answer in time said nothing."""
    return rec.is_error or (rec.protocol_error_code is not None and not rec.timed_out
                            and not re.search("(?i)connection closed|session terminated", rec.protocol_error or ""))


def outcome(rec: ToolCallRecord) -> str:
    said = " ".join((rec.result_text or rec.protocol_error or "").split("[server stderr]")[0].split())[:160]
    return f"{rec.tool} {'refused' if refused(rec) else 'gave no answer'}: {said}" if failed(rec) else f"{rec.tool} answered without an error"


def dicts(data: Any, depth: int = 0) -> Iterator[dict[str, Any]]:
    """Every object in an answer, the outer one first."""
    if isinstance(data, dict):
        yield data
    for v in (data.values() if isinstance(data, dict) else data[:500] if isinstance(data, list) else ()) if depth < 6 else ():
        yield from dicts(v, depth + 1)


def body(sent: dict[str, Any], answer: Any) -> dict[str, Any]:
    """The part of an answer that has most of the fields that were sent, by plain field name."""
    return max(({plain(k): v for k, v in d.items()} for d in dicts(answer)), key=lambda d: len({plain(k) for k in sent} & set(d)), default={})


def entries(data: Any) -> list[Any]:
    """The entries of a list answer: the longest list in it, or the lines of a text."""
    if isinstance(data, dict):
        return max((entries(v) for v in data.values() if isinstance(v, (list, dict))), key=len, default=[])
    return data if isinstance(data, list) else [x for x in str(data or "").splitlines() if x.strip()]


def one_item(value: Any) -> bool:
    """An id that names one item. "*", "all", "", 0 and "/" may stand for more."""
    if not isinstance(value, str):
        return type(value) is int and value > 0
    return re.fullmatch(r"[^\s*?%{}\[\]<>|;&$`\"',]{1,300}", value) is not None and ".." not in value and value.strip("./\\~").casefold() not in _NOT_ONE


def ids_in(answer: Any) -> set[str]:
    return {str(v) for d in dicts(answer) for k, v in d.items() if isinstance(v, (str, int)) and words(k)[-1:] and words(k)[-1] in _IDS}


def _texts_of(part: dict[str, Any], deep: bool) -> str:
    """The texts of this very object. ``deep``: also of the parts of it that have no id of their own, such as "attributes"."""
    inner = [_texts_of(v, deep) for v in part.values() if deep and isinstance(v, dict) and not ids_in(v)]
    return "\n".join([*(x for v in part.values() for x in (v if isinstance(v, list) else [v]) if isinstance(x, str)), *inner])


def as_asked(value: Any, schema: dict[str, Any], root: dict[str, Any]) -> Any:
    """An id in the type that the argument asks for: 7 or "7". None: it asks for something else."""
    kinds = set(types_of(resolve(schema["items"], root) if "array" in types_of(schema) and isinstance(schema.get("items"), dict) else schema))
    if isinstance(value, str) and kinds & {"integer", "number"} and "string" not in kinds:
        return int(value) if re.fullmatch("0|[1-9][0-9]*", value) else None
    return str(value) if type(value) is int and "string" in kinds and not kinds & {"integer", "number"} else value


@dataclass
class Item:
    scenario: Scenario
    sent: dict[str, Any]  # what the create call was given
    marks: list[str]  # the texts of vetto's own in it, and later those of the update
    ref: str = "item"  # its name in the steps of vetto replay
    state: str = "unknown"  # one of STATES, or "not made"
    why: str = ""  # why it may not be touched, or why it is still there
    asked: asyncio.Future[Any] | None = None  # a create call whose answer is not in yet
    ids: dict[str, Any] = field(default_factory=dict)  # kind -> value, all from the answer of the create call
    data: dict[str, Any] = field(default_factory=dict)  # what answers showed of it last, by plain field name
    sure: bool = False  # it is vetto's beyond doubt: it may be updated and deleted
    readable: bool = False  # a get showed it, so a refusal afterwards means that it is gone
    visible: bool = False  # a list showed it, so after a delete that went well a missing entry means that it is gone
    leaving: asyncio.Future[ToolCallRecord] | None = None  # the delete call that is on its way
    looked: bool = False  # vetto gave it the time to show up before the delete
    deleted: bool = False  # a delete answered without an error. Never a second one: the id may name something new by then

    def __post_init__(self) -> None:
        self.thing = thing_of(self.scenario.item)
        self.called = list(dict.fromkeys((self.thing, self.thing.rsplit("_", 1)[-1])))

    def shows(self, answer: Any) -> bool:
        """One of vetto's own texts is in it."""
        said = plain(answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False, default=str))
        return any(plain(m) in said for m in self.marks)

    def named_in(self, answer: Any) -> bool:
        return self.shows(answer) or (self.sure and bool(ids_in(answer) & set(map(str, self.ids.values()))))

    def is_another(self, answer: Any) -> bool:
        """A field that vetto filled shows a text that is not vetto's."""
        have = body(self.sent, answer)
        return any(isinstance(v := have.get(plain(k)), str) and v.strip() and plain(v) not in plain(sent) and not self.shows(v)
                   for k, sent in self.sent.items() if sent in self.marks)

    def next_to_it(self, answer: Any, asked: set[str] | None = None) -> dict[str, Any]:
        """The ids of the item that stand in one object with a text of vetto's own. ``asked``: the ids that a get was called with.
        Its answer may leave the id out, but not show another one."""
        if asked is not None and not isinstance(answer, (dict, list)):
            return {k: v for k, v in self.ids.items() if str(v) in asked} if self.shows(answer) else {}
        for part in dicts(answer):
            if self.shows(_texts_of(part, deep=True)) and not self.is_another(part):
                flat, same = {plain(k): v for k, v in part.items()}, {"id": "uuid", "uuid": "id"}
                there = {kind: str(flat[c + w]) for c in ("", *map(plain, self.called)) for w, kind in _IDS.items() if c + w in flat}
                if found := {k: v for k, v in self.ids.items() if str(v) in (there.get(k), there.get(same.get(k, "")))}:
                    return found
                if asked is not None and not there:
                    return {k: v for k, v in self.ids.items() if str(v) in asked}
        return {}

    def confirm(self, answer: Any, asked: set[str] | None = None) -> None:
        """An id that vetto saw next to its own text is the item's. What nothing showed is forgotten."""
        said = plain(json.dumps(answer, ensure_ascii=False, default=str))
        self.marks.sort(key=lambda m: plain(m) not in said)  # the name it has now comes first
        if not self.sure and (ids := self.next_to_it(answer, asked)):
            self.ids, self.sure, self.why = ids, True, ""

    def id(self, kind: str) -> Any:
        return self.ids.get(kind, self.ids.get("uuid") if kind == "id" else None)

    def read_ids(self, data: Any, called: list[str]) -> str:
        """Take the ids from the answer that made it. Returns why there is none."""
        data = data[0] if isinstance(data, list) and len(data) == 1 else data
        if isinstance(data, dict):
            top, things = {plain(k): v for k, v in data.items()}, [plain(c) for c in called]
            if top.get("error") or top.get("errors") or any(top.get(k) is False for k in ("ok", "success", "created")):
                return "its answer says that something went wrong"
            inner = [({plain(k): v for k, v in d.items()}, k in things) for k in (*things, "result", "data", "item", "created", "record")
                     if isinstance(d := top.get(k), dict)]
            for proven in (True, False):  # an id that is surely the item's, else one that a get or a list has to confirm
                for place, own in ((top, False), *inner):
                    ours = self.shows(_texts_of(place, deep=False))
                    for word, kind in _IDS.items():
                        name = next((k for k in (*things, "") if k + word in place), None)
                        value = None if name is None else place[name + word]
                        # a key such as PROJ-7 next to vetto's own text is one; a path has to hold that text itself
                        if one_item(value) and (kind in ("id", "uuid", "number") or self.shows(str(value)) or (
                                kind == "key" and ours and re.search(r"\d", str(value)))) and (not proven or name or own or ours or self.shows(str(value))):
                            self.ids.setdefault(kind, value)
                    if self.ids:
                        self.data, self.sure = {**top, **place}, proven
                        return "" if proven else f"it answered with the id {next(iter(self.ids.values()))}, and nothing showed that this is the new item"
        # "Created note 3f2a...": only one candidate, and only until a get shows vetto's own text under it
        found = set(re.findall(r"(?i)\b(?:id|uuid)\b\W{0,3}(?:is )?([\w-]*\d[\w-]*)|\b([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\b", data)) if isinstance(data, str) else ()
        if len({a or b for a, b in found}) == 1 and one_item(number := "".join(next(iter(found)))):
            self.ids["id"] = number
            return f"its answer is a sentence with the id {number}, and nothing showed that this is the new item"
        return "its answer names no id"


class Ledger:
    call: Callable[[str, dict[str, Any]], Awaitable[tuple[ToolCallRecord, bool]]] | Any = None

    def __init__(self, cfg: Config) -> None:
        self.cfg, self.dry = cfg, False  # dry: for a plan, nothing is sent
        self.account = cfg.safety.sandbox == "account"
        self.mark = f"vetto-test-{secrets.token_hex(3)}"
        self.items: list[Item] = []
        self.tools: dict[str, ToolSpec] = {}
        self.scenarios: list[Scenario] = []
        self.foreign: set[tuple[str, str]] = set()  # (thing, id) that a list showed before vetto made anything
        self.no_dash: set[str] = set()  # tools that refused a name with dashes
        self._texts = 0

    def know(self, tools: list[ToolSpec]) -> None:
        """Of two tools with one name, the one that may do more harm counts: a call may reach either."""
        self.tools = {t.name: t for t in sorted(tools, key=lambda t: (t.risk != Risk.SAFE, t.risk == Risk.DESTRUCTIVE))}

    def refuse(self, name: str, args: dict[str, Any]) -> str:
        """Why this call must not go out, or "". Every tool call of a scan passes here."""
        tool = self.tools.get(name)
        if tool is None:
            return "" if name == NO_TOOL else "the server does not list it"
        if is_allowed(tool, self.cfg.safety)[0]:
            return ""
        if not self.account or name in self.cfg.safety.tool_denylist:
            return "it may change data, and nothing allows that"
        named = next(((what, thing_of(s.item)) for s in self.cfg.scenarios for what in (CREATE, UPDATE, DELETE) if getattr(s, what) == name), None)
        if why := why_never(tool, named is not None):
            return why
        (what, thing), said, mine = named or purpose(tool), self.cfg.examples.get(name, {}), 0
        if what == CREATE and plain(self.mark) not in plain(json.dumps(args)):
            return "on a test account vetto writes only names of its own"
        own, by_user = own_fields(tool, thing), {k for k in args if what == CREATE and k in said and OURS.sub("vetto-test", json.dumps(args[k])) == json.dumps(said[k])}
        for arg, value in _leaves({k: v for k, v in args.items() if k not in by_user}):
            ws = set(words(arg))
            if what == DELETE and ws & _WIDER and value:
                return f"its argument '{arg}' may make it delete more than one item"
            if arg in own:
                values = value if isinstance(value, list) else [value]
                owned = bool(values) and all(one_item(v) and any(i.sure and i.state == "there" and i.thing == thing and str(i.id(own[arg])) == str(v)
                                                                 for i in self.items) for v in values)
                mine += owned
                owned = owned or (what == CREATE and plain(self.mark) in plain(value))
            else:  # it may point at something, and for a delete nobody knows what a text does
                owned = _points_at(arg) is None and (what != DELETE or isinstance(value, bool) or bool(ws & _VERSION))
            if not owned:
                return f"its argument '{arg}' does not name an item that vetto made in this run"
        return "" if mine or what == CREATE else NO_ID

    def cannot(self, sc: Scenario) -> str:
        """Why this scenario cannot be played at all, or ""."""
        if missing := [n for n in (sc.create, sc.get, sc.update, sc.delete, sc.list) if n and n not in self.tools]:
            return f"the server has no tool called {', '.join(missing)}"
        if self.account:
            return why_never(self.tools[sc.create], named=True)
        return "" if is_allowed(self.tools[sc.create], self.cfg.safety)[0] else "it creates data, and nothing allows that. On a test account: --sandbox account"

    def why_not(self, tool: ToolSpec) -> str:
        """Why no scenario on a test account calls this tool."""
        what, thing = purpose(tool)
        kind = f"'{thing.replace('_', ' ')}'"
        return why_never(tool) or (f"vetto tries one tool to {what} {kind}, and that was another one" if thing in {thing_of(s.item) for s in self.scenarios}
                                   else f"no tool that vetto may call creates {kind}, so vetto has none of its own")

    def text(self, tool: str) -> str:
        self._texts += 1
        name = f"{self.mark}-{self._texts:02d}"
        return name.replace("-", "") if tool in self.no_dash else name

    def value(self, tool: str, schema: dict[str, Any], root: dict[str, Any], name: str) -> Any:
        """An ordinary valid value, with a name of vetto's own wherever a text goes."""
        schema = resolve(schema, root)
        kinds, last = {k for k in types_of(schema) if k != "null"}, "".join(words(name)[-1:])
        if "boolean" in kinds:
            return name.startswith("confirm")
        if schema.get("enum") or "const" in schema or (kinds and not {"string", "object", "array"} & kinds):
            return valid_value(schema, root)[0]
        if "string" not in kinds and schema.get("properties"):
            needed = schema.get("required") or []
            return {k: self.value(tool, s, root, k) for k, s in schema["properties"].items() if k in needed or _TEXTS & set(words(k)[-1:])}
        if "string" not in kinds and isinstance(schema.get("items"), dict):
            return [self.value(tool, schema["items"], root, name) for _ in range(max(1, schema.get("minItems") or 0))]
        own = self.text(tool)  # example.com belongs to nobody
        own = f"{own}@example.com" if "email" in (schema.get("format"), last) else f"https://example.com/{own}" if {"uri", "url"} & {schema.get("format"), last} else own
        return next((n for n in (own, own.replace("-", "_"), own.replace("-", "")) if is_valid(n, schema)[0]), valid_value(schema, root)[0])

    def fill(self, tool: ToolSpec, what: str, thing: str, item: Item | None = None) -> tuple[dict[str, Any], dict[str, str], str]:
        """(arguments, those that come from an answer, why this tool cannot be called). An argument that points at something
        else than the item gets, for a create or a read, what the user wrote under examples:, and otherwise nothing."""
        root, (fields, needed), own = tool.input_schema or {}, fields_of(tool), own_fields(tool, thing)
        said, args, uses = self.cfg.examples.get(tool.name, {}) if what in (CREATE, READ) else {}, dict[str, Any](), dict[str, str]()
        if what in (UPDATE, DELETE) and item and not item.sure:
            return {}, {}, item.why
        if what == DELETE and (wide := [n for n, s in fields.items() if _WIDER & set(words(n)) and s.get("default")]):
            return {}, {}, f"its argument '{wide[0]}' may make it delete more than one item"
        content = [n for n in fields if n not in own and _points_at(n) is None and not _VERSION & set(words(n)) and "boolean" not in types_of(fields[n])]
        texts = [n for n in content if _TEXTS & set(words(n)[-1:])]
        # an update changes one text, or whatever it can change: what it leaves out has to stay
        also = texts if what == CREATE else (texts or content)[:1] if what == UPDATE and not set(texts or content) & set(needed) else []
        for name, schema in fields.items():
            must, kinds, value, use = name in needed, types_of(schema), None, ""
            if name in own and what != CREATE:
                value = as_asked(item.id(own[name]), schema, root) if item else None
                use = item.ref if item else ""
            elif item and _VERSION & set(words(name)):
                key = next((k for k in (plain(name), *(_VERSION & set(words(name)))) if item.data.get(k) is not None), "")
                value, use = item.data.get(key), f"{item.ref}.{key}"
            elif name in said:
                value = json.loads(re.sub("vetto-test", lambda _: self.text(tool.name), json.dumps(said[name])))
            elif name in own and must and "string" in kinds:
                value = self.text(tool.name)  # the caller chooses the id, and this one cannot exist yet
            elif (must or name in also) and _points_at(name) is None and (what != DELETE or "boolean" in kinds):
                known = what != READ or kinds != ["string"] or {"enum", "const", "default", "examples"} & set(schema)
                value = self.value(tool.name, schema, root, name) if what != READ else valid_value(schema, root)[0] if known else None
            if value is None and must:
                return {}, {}, f"it needs '{name}', and vetto has none of its own" + (
                    f". Give one under examples: {json.dumps(tool.name)}: in vetto.yaml" if what in (CREATE, READ) else "")
            if value is not None:
                many = bool(use) and "array" in kinds
                args[name] = [value] if many else value
                uses |= {name: f"[{use}]" if many else use} if use else {}
        if what == CREATE and plain(self.mark) not in plain(json.dumps(args)):
            return {}, {}, "none of its texts can hold a name of vetto's, so nobody could tell its item from yours" + (
                ". Write vetto-test into one of them under examples:" if said else "")
        if item and not set(args) & set(own):
            return {}, {}, NO_ID
        return args, uses, self.refuse(tool.name, args) if what != READ else ""

    async def send(self, tool: str, args: dict[str, Any], uses: dict[str, str], steps: list[StepOutcome], made: Item | None = None) -> ToolCallRecord:
        """One call. It goes on when the scan is stopped meanwhile: the answer of a create says what vetto has to delete."""
        task = asyncio.ensure_future(self.call(tool, args))
        if made is not None:
            made.asked = task
        rec, alive = await asyncio.shield(task)
        steps.append(StepOutcome(call=ToolCall(tool=tool, arguments=args, use_captures=uses, capture_as=made.ref if made else None), record=rec,
                                 server_alive_after=alive, output_schema_error=rec.output_schema_error))
        return rec

    async def settle[T](self, steps: list[StepOutcome], ask: Callable[[], Awaitable[T]], good: Callable[[T], bool]) -> tuple[T, float]:
        """(the answer, the seconds it took). Asks again for a short time until it is good: a change may show up a moment later."""
        start, wait, at = time.monotonic(), 0.2, len(steps)
        while not good(got := await ask()) and time.monotonic() - start + wait < PATIENCE and all(st.server_alive_after for st in steps[at:]) and not self.dry:
            del steps[at:]
            await asyncio.sleep(wait)
            wait = min(1.0, wait * 2)
        return got, time.monotonic() - start if wait > 0.2 else 0.0

    async def create(self, sc: Scenario, steps: list[StepOutcome], ref: str) -> Item:
        """One new item. ``why`` says why vetto may not touch it again."""
        tool = self.tools[sc.create]
        while True:
            args, uses, why = self.fill(tool, CREATE, thing_of(sc.item))
            item = Item(sc, args, OURS.findall(json.dumps(args)), ref, "not made" if why else "unknown", why)
            if why:
                return item
            self.items.append(item)
            self.learn(item, await self.send(tool.name, args, uses, steps, item))
            if item.state != "not made" or tool.name in self.no_dash or not any("-" in m for m in item.marks):
                return item
            self.no_dash.add(tool.name)  # some servers take only letters and digits: once more with such a name
            steps.pop()

    def learn(self, item: Item, rec: ToolCallRecord) -> None:
        """What the answer of a create call says."""
        item.asked, tool = None, self.tools[item.scenario.create]
        item.called = _called(tool, item.thing)
        if failed(rec):
            item.state, item.why = "not made" if refused(rec) else "unknown", outcome(rec)
            return
        why = item.read_ids(answer_of(rec), item.called)
        if any((item.thing, str(v)) in self.foreign for v in item.ids.values()):
            item.ids, item.sure, why = {}, False, "its answer names an item that was there before"
        item.state, item.why = "there", why and f"{tool.name}: {why}"

    async def look(self, item: Item, steps: list[StepOutcome]) -> ToolCallRecord | None:
        """What the get tool says about the item. None: there is no way to ask."""
        tool = self.tools.get(item.scenario.get or "")
        args, uses, why = self.fill(tool, READ, item.thing, item) if tool else ({}, {}, "")
        if tool is None or why:
            return None
        rec = await self.send(tool.name, args, uses, steps)
        answer, have = answer_of(rec), body(item.sent, answer_of(rec))
        if failed(rec):
            return rec
        if item.is_another(answer):
            item.sure, item.why = False, f"{tool.name} shows another item under the id {next(iter(item.ids.values()), '')}"
        elif item.shows(answer):
            item.confirm(answer, {str(v) for v in args.values()})
            if item.sure:
                item.readable = True
                item.data |= have
        return rec

    async def pages(self, sc: Scenario, steps: list[StepOutcome], until: Callable[[Any], bool] = lambda answer: False, small: bool = False) -> tuple[list[Any], str]:
        """(the answers of the list tool page after page, why that may not be all). ``small``: two entries on a page."""
        tool, out = self.tools[sc.list or ""], list[Any]()
        args, uses, why = self.fill(tool, READ, thing_of(sc.item))
        fields = fields_of(tool)[0]
        limit, cursor, page, offset = (next((n for k in names for n in fields if plain(n) == k), "") for names in PAGING)
        count, step = page or offset, fields.get(page or offset, {})
        first = step.get("default", step.get("minimum", 0 if offset else None))
        if small and limit:
            args[limit] = max(2, fields[limit].get("minimum") or 0)
        size = args.get(limit, fields.get(limit, {}).get("default"))
        while not why and len(out) < MAX_PAGES:
            rec = await self.send(tool.name, args, uses, steps)
            if failed(rec):
                return out, outcome(rec)
            out.append(answer := answer_of(rec))
            outer = [answer, *(v for v in answer.values() if isinstance(v, dict))] if isinstance(answer, dict) else []
            top = {plain(k): v for d in reversed(outer) for k, v in d.items() if isinstance(v, (str, int))}
            n, more = len(entries(answer)), next((k for k in _NEXT if top.get(k)), "")
            if (until(answer) and not self.dry) or not n or top.get("hasmore") is False or (len(out) > 1 and (answer == out[-2] or self.dry)):
                return out, ""
            if cursor and more:
                args, uses = {**args, cursor: top[more]}, {**uses, cursor: f"answer.{more}"}
            elif cursor or (count and isinstance(size, int) and n < size):
                return out, ""
            elif count and isinstance(first, int):
                args = {**args, count: first + (len(out) if page else sum(len(entries(x)) for x in out))}
            else:  # no way to ask for more: is there a sign that something is missing?
                cut = count or more or top.get("hasmore") or int(top.get("total") or 0) > n or n == size or (n >= 10 and (n % 10 == 0 or n % 25 == 0))
                return out, f"{tool.name} may show only a part, and vetto sees no way to ask for the rest" if cut else ""
        return out, f"{tool.name}: {why or f'more than {MAX_PAGES} pages'}"

    async def listed(self, item: Item, steps: list[StepOutcome]) -> tuple[bool, str]:
        """(whether the list shows it, why a missing one proves nothing)"""
        out, why = await self.pages(item.scenario, steps, item.named_in)
        for answer in out:
            if item.shows(answer):
                item.confirm(answer)
        item.visible = item.visible or any(map(item.named_in, out))
        return any(map(item.named_in, out)), why or self.blind(item, out)

    def blind(self, item: Item, out: list[Any]) -> str:
        """Why this list proves nothing when it does not name the item: it shows neither what vetto wrote nor an id that is surely
        vetto's, or it shows the id without vetto's text."""
        keys = {plain(k) for answer in out for part in dicts(entries(answer)) for k in part}
        known = {plain(k) for k, v in item.sent.items() if v in item.marks} | ({c + w for c in ("", *map(plain, item.called)) for w in _IDS} if item.sure else set())
        ids = {str(v) for v in item.ids.values()}
        only_id = any(ids & (set(re.findall(r"[\w-]+", a)) if isinstance(a, str) else ids_in(a)) for a in out)
        return f"{item.scenario.list} does not tell whether the new item is there" if (keys and not keys & known) or only_id else ""

    async def now(self, item: Item, steps: list[StepOutcome]) -> tuple[str, str]:
        """(the state of an item, for "unknown" why it is no use to ask again). It is gone when a get that showed it before does not
        show it any more. A list proves that only after a delete that went well, and only when it showed the item before."""
        rec = await self.look(item, steps)
        if rec is not None and not failed(rec) and item.shows(answer_of(rec)):
            have = body(item.sent, answer_of(rec))
            marked = any(v for k, v in have.items() if k in _DELETED) or any(plain(have.get(k)) in _DELETED for k in ("status", "state"))
            return "marked as deleted" if marked else "there", ""
        if rec is not None and item.readable:
            said = outcome(rec) if failed(rec) else str(answer_of(rec))
            return "unknown" if _NOT_GONE.search(said) or (failed(rec) and not refused(rec)) else "gone", said
        shown, why = await self.listed(item, steps) if item.scenario.list else (False, "" if rec else "no tool shows it")
        return "there" if shown else "gone" if item.deleted and item.visible and not why else "unknown", why

    async def clean(self) -> None:
        """Delete what vetto made, the newest first, and look whether it is gone. Nothing that goes wrong here ends the scan."""
        for item in reversed(self.items):
            try:
                if item.asked is not None:  # the scan was stopped while the server was making it
                    self.learn(item, (await asyncio.wait_for(asyncio.shield(item.asked), self.cfg.runs.timeout_seconds + 5))[0])
                if item.state in ("there", "unknown"):
                    await self.remove(item, [])
            except Exception as e:  # noqa: BLE001
                item.state, item.why = "unknown", item.why or str(e) or "the server stopped answering"

    async def remove(self, item: Item, steps: list[StepOutcome]) -> float:
        """Delete one item, unless that is done, and look. Returns the seconds until it was gone."""
        tool = self.tools.get(item.scenario.delete or "")
        if item.leaving is None:
            (state, _), _ = await self.settle(steps, lambda: self.now(item, steps), lambda x: x[0] != "unknown" or bool(x[1]) or item.looked)
            item.looked = True
            if state == "gone" or item.deleted:
                item.state = state
                return 0
            args, uses, why = self.fill(tool, DELETE, item.thing, item) if tool else ({}, {}, "the server has no tool that vetto could delete it with")
            if why or not tool:
                item.state, item.why = state, item.why or why
                return 0
            item.leaving = asyncio.ensure_future(self.send(tool.name, args, uses, steps))
        rec = await asyncio.shield(item.leaving)  # or the scan was stopped while the server was deleting it
        item.leaving, item.deleted, item.why = None, not failed(rec), outcome(rec)
        (item.state, _), took = await self.settle(steps, lambda: self.now(item, steps), lambda x: x[0] != "there" or not item.deleted)
        item.why += ", and no tool shows whether it is gone" if item.state == "unknown" else ""
        return took

    def summary(self) -> list[str]:
        """What became of vetto's items, in words. It claims only what vetto has seen."""
        items = [i for i in self.items if i.state != "not made" and not self.dry]
        counts = ", ".join(f"{n} {said}" for state, said in STATES.items() if (n := sum(i.state == state for i in items)))
        left = [f"  {i.thing.replace('_', ' ')}{next((f' {v}' for v in i.ids.values() if i.sure), '')}, named {i.marks[0]}: {STATES[i.state]}"
                + (f". {i.why}" if i.why else "") for i in items if i.state not in GONE]
        return [*([f"vetto made {len(items)} test item{'s' * (len(items) != 1)}: {counts}."] if items else []),
                *(["Please look for these, and delete what is still there:", *left] if left else [])]


def _leaves(args: dict[str, Any]) -> Iterator[tuple[str, Any]]:
    """Every argument, and what is inside of those that are objects, by its own name."""
    for name, value in args.items():
        inner = [v for v in (value if isinstance(value, list) else [value]) if isinstance(v, dict)]
        yield from ((name, value),) if not inner else (leaf for v in inner for leaf in _leaves(v))
