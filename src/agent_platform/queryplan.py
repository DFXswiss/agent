"""Resolver, splitter and client evaluator of the query language (ADR-906 section 6; work package WM-10).

`agent_platform.taskquery` reads the text of a query; this module turns its tree into what is asked where:

1. **Resolve** (`resolve`): every field is looked up in the field lists, every operator and value checked against
   the field's kind, and every name - a workgroup, a topic, a person, a label, a custom field with its options -
   replaced by its ID through the sealed profiles the client opened (`Names`). After this step a clause over a
   hub field holds IDs, codes, numbers and dates only, so the hub part goes to the hub without a name or the text.
2. **Split** (`split`): the top-level `AND` parts whose clauses are all over hub fields form the hub part, the others
   the client part - also a part that mixes both kinds under `OR` or `NOT`, which the client evaluates whole.
   **The client can evaluate a predicate over a hub field only when the rows the hub answers carry its value**
   (`Field.row`): a client part that holds a predicate over a field the rows do not carry - today the list functions
   `linkedTasks` and `watchedBy` - is refused with `not_evaluable`. The order goes to the hub when the query has no
   client part and every order field is one the hub orders by; otherwise the client orders the rows it scanned, which
   needs every order field in the rows.
3. **Evaluate** (`matches`, `sort_rows`): the client part over the rows of the bounded scan, with the hub's rules -
   a comparison with a missing value is false, also `!=` and `NOT IN`; `NOT` is the plain negation - and, for a time
   compared with a day or a function of the reader's day, the same time zone the client sends to the hub
   (`agent_platform.querydays`; invariant 15 of ADR-906 section 12). A sealed value is read by the type of its
   field through one step (`usable`): one that is not of that type is no value, like a missing one. A field the
   reader cannot open is locked: it passes no clause, not even `IS EMPTY` (`_sealed_value`).

The field lists are `HUB_FIELDS` - the twin of the hub's registry (`agent_hub.tasks.query`), kept equal through
`contracts/query/fields.json` - and `CLIENT_FIELDS`, the sealed values only a client opens: `title`, `description`,
`text` (both), `label`, `repository`, `github_org` and the custom fields `cf["<name>"]` (ADR-455). A package that adds
a field to tasks adds it here, to the contract file and to the hub's registry in the same change.

A row the evaluator reads is `{"row": <task_row of the hub>, "sealed": {title, description, labels, repository,
github_org, values, locked, meta_locked}}` (`locked`: the labels and the values could not be opened;
`meta_locked`: the keys among title, description, repository and github_org that are locked); the shared vectors
`contracts/vectors/query/split.json` and `evaluate.json` are in the forms of this module; the web client's twin
reads them as well (work package WM-11).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Any, cast

from agent_platform import querydays

ID, USER, TASK, CODE, NUMBER, TIME, DAY = "id", "user", "task", "code", "number", "time", "day"
TEXT, LABELS, CUSTOM = "text", "labels", "custom"
DURATION = "duration"
HUB, CLIENT = "hub", "client"
EQ, NE, LT, LE, GT, GE, LIKE, UNLIKE = "=", "!=", "<", "<=", ">", ">=", "~", "!~"
IN, NOT_IN, EMPTY, NOT_EMPTY = "in", "not_in", "empty", "not_empty"
ORDERED = (LT, LE, GT, GE)
NUMBER_MAX = 2**53 - 1
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
STATUSES = ("todo", "inProgress", "completed")
URGENCIES = ("low", "normal", "high", "urgent")
STATES = ("scheduling", "starting", "working", "pending", "unknown", "idle", "failed", "closed")
OVERVIEWS = ("working", "pending", "unknown", "waiting", "no_agent")
SITUATIONS = (
    "answer",
    "person",
    "merge",
    "decision",
    "stuck",
    "paused",
    "pull",
    "result",
    "todo",
    "unknown",
    "pending",
    "working",
)
LINK_KINDS = ("relates", "blocks", "duplicates")
ISSUE_TYPES = ("epic", "story", "task", "bug", "subtask", "custom")
CODES = (
    "field_unknown",
    "field_ambiguous",
    "operator",
    "value",
    "value_unknown",
    "value_ambiguous",
    "function_unknown",
    "function_form",
    "function_args",
    "order",
    "not_evaluable",
)
"""The refusals of resolving and splitting, each with the field of its clause unless said: no such field (the name
as written); a custom field name that several topics have; an operator the field does not take; a value of another
form than the field's; a name that resolves to nothing; a name that several things have; `function_unknown` - a
name that is no function of the language, with that name as written; `function_form` - a function that stands
where its form or kind is not taken (a list one for one value, a value one after `IN`, one of another kind than
the place takes, any function where a name, a code, a text, a number or a task stands), with the field of the
clause, never the function; `function_args` - arguments the function does not take, also a function among them,
with the function; a field no side orders by, or one named twice in an order; and `not_evaluable` (module
docstring, point 2). For a function the three are asked in that order (`_function`)."""


class PlanError(ValueError):
    """A query that cannot be resolved or split: a code of `CODES` and the field (or function) it concerns."""

    def __init__(self, code: str, name: str) -> None:
        super().__init__(code)
        self.code = code
        self.name = name


@dataclass(frozen=True)
class Field:
    """One field of the language as a client reads it (the hub's entries: `agent_hub.tasks.query.QueryField`)."""

    kind: str
    evaluator: str = HUB
    codes: tuple[str, ...] = ()
    ranked: bool = False
    nullable: bool = False
    row: str | None = None
    """Where the rows carry the value: a dotted path of the hub's task row, or the key of `sealed` for a client
    field; None: the rows do not carry it."""
    group: bool = False
    order: bool = False
    """The hub orders the list by it."""
    aliases: tuple[str, ...] = ()
    names: str | None = None
    """The table of `Names` that resolves a name of it to an ID."""
    sort: bool = False
    """A client field the client can order its scanned rows by."""


HUB_FIELDS: Mapping[str, Field] = {
    # the start and the due date of a task (ADR-906 section 5, WM-09): calendar days without a time zone; a duration
    # and a function of the reader's day name the day of their instant in the zone the client sends. First, as the
    # hub's registry discovers its areas in sorted order (`agent_hub.dates.query_fields`)
    "start": Field(DAY, nullable=True, row="start_date", order=True, aliases=("startdate",)),
    "due": Field(DAY, nullable=True, row="due_date", order=True, aliases=("duedate",)),
    "task": Field(TASK, row="task_id"),
    "number": Field(NUMBER, row="number", order=True),
    "workgroup": Field(ID, row="wg_id", group=True, names="workgroups"),
    "topic": Field(ID, nullable=True, row="topic_id", group=True, aliases=("project",), names="topics"),
    "status": Field(CODE, codes=STATUSES, row="status", group=True),
    "priority": Field(CODE, codes=URGENCIES, ranked=True, row="urgency", group=True, order=True, aliases=("urgency",)),
    "assignee": Field(USER, nullable=True, row="assignee_id", group=True, names="people"),
    "reporter": Field(USER, row="owner_id", group=True, aliases=("owner",), names="people"),
    "created": Field(TIME, row="created_at", order=True),
    "updated": Field(TIME, row="last_activity_at", order=True, aliases=("activity",)),
    "closed": Field(TIME, nullable=True, row="closed_at", order=True),
    "state": Field(CODE, codes=STATES, row="state", group=True),
    "overview": Field(CODE, codes=OVERVIEWS, nullable=True, row="attention.overview"),
    "situation": Field(CODE, codes=SITUATIONS, nullable=True, row="attention.situation"),
    # the three task columns of workflows (ADR-906 section 1, WM-02): the own status - empty in the default status
    # of a category, its one stored form -, the resolution and the time of the last status change
    "workflow_status": Field(ID, nullable=True, row="status_id", group=True, names="statuses"),
    "resolution": Field(ID, nullable=True, row="resolution_id", group=True, names="resolutions"),
    "status_changed": Field(TIME, row="status_at", order=True),
    # the type, the own type, the parent, the epic and the number of the current key of a task (ADR-906 section 2,
    # WM-03): a parent and an epic are tasks, named by their ID or their key (`names` table `tasks`, which the command
    # fills with the tasks the hub resolves the query's keys to); a key written for `key` names its task
    "type": Field(CODE, codes=ISSUE_TYPES, row="issue_type", group=True),
    "own_type": Field(ID, nullable=True, row="type_id", group=True, names="types"),
    "parent": Field(ID, nullable=True, row="parent_id", group=True, names="tasks"),
    "epic": Field(ID, nullable=True, row="epic_id", names="tasks"),
    "key": Field(NUMBER, nullable=True, row="key.number"),
    # the two estimates and the time spent of a task, in seconds (ADR-906 section 9, WM-16b): the time spent is the
    # sum of the live work logs, derived when it is asked, so the hub orders by the estimates only
    "original_estimate": Field(NUMBER, nullable=True, row="time.original", order=True, aliases=("originalestimate",)),
    "remaining_estimate": Field(
        NUMBER, nullable=True, row="time.remaining", order=True, aliases=("remainingestimate",)
    ),
    "time_spent": Field(NUMBER, row="time.spent", aliases=("timespent",)),
    # the sprint and the story points of a task (ADR-906 section 4, WM-07): a sprint is named by its ID or by one of
    # the list functions of the sprints below
    "sprint": Field(ID, nullable=True, row="sprint_id", group=True),
    "points": Field(NUMBER, nullable=True, row="points", order=True, aliases=("storypoints",)),
}
CLIENT_FIELDS: Mapping[str, Field] = {
    "title": Field(TEXT, CLIENT, nullable=True, row="title", aliases=("summary",), sort=True),
    "description": Field(TEXT, CLIENT, nullable=True, row="description"),
    "text": Field(TEXT, CLIENT, nullable=True, row="text"),
    "label": Field(LABELS, CLIENT, nullable=True, row="labels", aliases=("labels",), names="labels"),
    "repository": Field(TEXT, CLIENT, nullable=True, row="repository", aliases=("repo",)),
    "github_org": Field(TEXT, CLIENT, nullable=True, row="github_org"),
}
FIELDS: Mapping[str, Field] = {**HUB_FIELDS, **CLIENT_FIELDS}
_BY_NAME: Mapping[str, str] = {
    **{name: name for name in FIELDS},
    **{alias: name for name, entry in FIELDS.items() for alias in entry.aliases},
}


def field_name(text: str) -> str | None:
    """The field a text names - its name or an alias, in any case -, None for no field: the one table of names of
    the query text and of every option that names a field (`--group-by`)."""
    return _BY_NAME.get(text.strip().lower())


TEXT_OPERATORS = (LIKE, UNLIKE, EQ, NE, IN, NOT_IN, EMPTY, NOT_EMPTY)
SET_OPERATORS = (EQ, NE, IN, NOT_IN, EMPTY, NOT_EMPTY)
CUSTOM_OPERATORS: Mapping[str, tuple[str, ...]] = {
    "integer": (EQ, NE, *ORDERED, IN, NOT_IN, EMPTY, NOT_EMPTY),
    "date": (EQ, NE, *ORDERED, EMPTY, NOT_EMPTY),
    "text": TEXT_OPERATORS,
    "single": SET_OPERATORS,
    "multi": SET_OPERATORS,
    "bool": (EQ, NE, EMPTY, NOT_EMPTY),
}
"""The operators of a custom field by its type (ADR-455 section 2)."""
CUSTOM_SORTS = ("integer", "date", "text")
"""The types of a custom field the client can order its scanned rows by."""
YES, NO = ("yes", "ja", "true"), ("no", "nein", "false")


def operators(entry: Field) -> tuple[str, ...]:
    """The operators a field takes (a custom field: `CUSTOM_OPERATORS`); the hub's rule for its own fields."""
    if entry.kind == TEXT:
        return TEXT_OPERATORS
    if entry.kind == LABELS:
        return SET_OPERATORS
    found = [EQ, NE]
    if entry.kind in (NUMBER, TIME, DAY) or entry.ranked:
        found += ORDERED
    if entry.kind not in (TIME, DAY):
        found += [IN, NOT_IN]
    return (*found, EMPTY, NOT_EMPTY)


@dataclass(frozen=True)
class Function:
    """One function of the language (the hub's entries: `agent_hub.tasks.query.QueryFunction`)."""

    result: str
    args: tuple[str, ...] = ()
    optional: int = 0
    codes: tuple[str, ...] = ()
    is_list: bool = False
    reader: bool = False


_DAY = Function(TIME, args=(DURATION,), optional=1, reader=True)
FUNCTIONS: Mapping[str, Function] = {
    "currentUser": Function(USER, reader=True),
    "now": Function(TIME, reader=True),
    "startOfDay": _DAY,
    "endOfDay": _DAY,
    "startOfWeek": _DAY,
    "endOfWeek": _DAY,
    "linkedTasks": Function(TASK, args=(TASK, CODE), optional=1, codes=LINK_KINDS, is_list=True),
    # the tasks a person watches (work package WM-16a, `agent_hub.watchers.query_fields`)
    "watchedBy": Function(TASK, args=(USER,), is_list=True),
    # the children of a task (work package WM-03, `agent_hub.workitems.query_fields`)
    "childrenOf": Function(TASK, args=(TASK,), is_list=True),
    # the sprints that are planned or active, planned, closed (work package WM-07, `agent_hub.workplan.query_fields`)
    "openSprints": Function(ID, is_list=True),
    "futureSprints": Function(ID, is_list=True),
    "closedSprints": Function(ID, is_list=True),
}
_FUNCTION_NAMES = {name.lower(): name for name in FUNCTIONS}


def folded(text: str) -> str:
    """`agent_platform.customfields.folded` (trimmed, lower case; ADR-455 section 2) in the normal form NFC."""
    return unicodedata.normalize("NFC", text).strip().lower()


def searched(text: str) -> str:
    """The form a text search compares in (`agent_platform.customfields.searched`, the web's `searchText`)."""
    return unicodedata.normalize("NFKC", text).lower().strip()


@dataclass(frozen=True)
class Names:
    """The names a client resolved from the sealed profiles of one organization: per table ID -> name
    (`workgroups`, `topics`, `people`, `labels`), and the custom field definitions per topic ID."""

    tables: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    fields: Mapping[str, Sequence[Mapping[str, Any]]] = field(default_factory=dict)

    def id_of(self, table: str, text: str, name: str) -> str:
        """The ID a text names in a table: an ID as it is, else the one thing of that name in any case
        (`value_unknown`, `value_ambiguous`)."""
        if UUID_RE.fullmatch(text):
            return text
        found = [key for key, value in self.tables.get(table, {}).items() if folded(value) == folded(text)]
        if len(found) != 1:
            raise PlanError("value_ambiguous" if found else "value_unknown", name)
        return found[0]

    def custom(self, text: str) -> Mapping[str, Any]:
        """The one custom field named `text` (its ID or its name in any case) among every topic's fields."""
        every = [item for items in self.fields.values() for item in items]
        found = [item for item in every if item["id"] == text or folded(str(item["name"])) == folded(text)]
        if len(found) != 1:
            raise PlanError("field_ambiguous" if found else "field_unknown", text)
        return found[0]


# --- resolve ---


def _known(value: Mapping[str, Any]) -> str:
    """The name of a function of the tree in the tables (`function_unknown` with the name as it was written)."""
    written = str(value["fn"])
    name = _FUNCTION_NAMES.get(written)
    if name is None:
        raise PlanError("function_unknown", written)
    return name


def _no_function(value: Mapping[str, Any], place: str) -> PlanError:
    """The refusal of a function where the place takes none, by the one rule of functions (`_function`): an
    unknown one is `function_unknown`, a known one `function_form` with the field of the clause."""
    _known(value)
    return PlanError("function_form", place)


def _text_of(value: Mapping[str, Any], name: str) -> str:
    """A value as the text it was written as (a function is no text)."""
    if "handle" in value:
        return f"#{value['handle']}"
    for key in ("string", "number", "date", "duration", "key"):
        if key in value:
            return str(value[key])
    raise _no_function(value, name)


def _code(text: str, codes: Sequence[str], name: str) -> str:
    found = [code for code in codes if code.lower() == text.strip().lower()]
    if not found:
        raise PlanError("value_unknown", name)
    return found[0]


def _integer(value: Mapping[str, Any], name: str) -> int:
    if "fn" in value:
        raise _no_function(value, name)
    text = value.get("number")
    if not isinstance(text, str) or "." in text or abs(int(text)) > NUMBER_MAX:
        raise PlanError("value", name)
    return int(text)


def _duration(value: Mapping[str, Any], name: str) -> dict[str, Any]:
    text = value.get("duration")
    if not isinstance(text, str) or querydays.parse_duration(text) is None:
        raise PlanError("value", name)
    return {"duration": text}


def _task(value: Mapping[str, Any], name: str, names: Names | None = None) -> Any:
    if "handle" in value and 1 <= value["handle"] <= NUMBER_MAX:
        return {"number": value["handle"]}
    if "key" in value and names is not None:
        # a key (`SEC-12`): the task the hub resolved it to for this query (ADR-906 section 2)
        return names.id_of("tasks", str(value["key"]), name)
    text = value.get("string")
    if isinstance(text, str) and UUID_RE.fullmatch(text):
        return text
    if "fn" in value:
        raise _no_function(value, name)
    raise PlanError("value", name)


def _function(value: Mapping[str, Any], *, as_list: bool, kind: str, names: Names, place: str) -> dict[str, Any]:
    """A function of the tree in its resolved form, by the one rule of functions, in this order: a name that is no
    function of the language is `function_unknown` with the name as written; a function that stands where its form
    or kind is not taken - a list one for one value, a value one after `IN`, one of another kind than the place
    takes (`kind`: no function answers a text, a set or a custom value, so such a place takes none) - is
    `function_form` with `place`, the field of the clause; arguments the function does not take are
    `function_args` with the function. A place that reads no function at all refuses one by the same rule
    (`_no_function`)."""
    name = _known(value)
    entry = FUNCTIONS[name]
    if entry.is_list != as_list or entry.result != kind:
        raise PlanError("function_form", place)
    given = value["args"]
    if not len(entry.args) - entry.optional <= len(given) <= len(entry.args):
        raise PlanError("function_args", name)
    args: list[Any] = []
    for item, wanted in zip(given, entry.args, strict=False):
        try:
            if wanted == DURATION:
                args.append(_duration(item, name))
            elif wanted == TASK:
                args.append(_task(item, name, names))
            elif wanted == USER:
                args.append(_person(item, name, names))
            else:
                args.append(_code(_text_of(item, name), entry.codes, name))
        except PlanError:
            raise PlanError("function_args", name) from None
    return {"fn": name, "args": args}


def _person(value: Mapping[str, Any], name: str, names: Names) -> Any:
    """A person where a function takes one: a function without arguments that answers a person (`currentUser()`),
    else a user ID or the one member of that name - the hub's form of the argument kind `user`."""
    if "fn" in value:
        if value["args"]:
            # the hub takes a function without arguments here: nothing nests deeper than this one step
            raise PlanError("function_args", name)
        return _function(value, as_list=False, kind=USER, names=names, place=name)
    return names.id_of("people", _text_of(value, name), name)


def _moment(value: Mapping[str, Any], name: str, names: Names) -> Any:
    """A value where a time or a day stands: a day, an instant, now moved by a duration, a function of the day. A
    day and an instant are accepted only when they are a day and an instant of the calendar inside the bounds the
    hub accepts (`querydays.parse_day`, `parse_instant`): whatever is computed from an accepted value exists."""
    if "fn" in value:
        return _function(value, as_list=False, kind=TIME, names=names, place=name)
    if "duration" in value:
        return _duration(value, name)
    text = value.get("date", value.get("string"))
    if isinstance(text, str) and (querydays.parse_day(text) is not None or querydays.parse_instant(text) is not None):
        return text
    raise PlanError("value", name)


def _day_value(value: Mapping[str, Any], name: str, names: Names) -> Any:
    """A value where a day stands - a day field of the hub or a custom field of type date: a time value that is no
    instant (a date field holds days)."""
    found = _moment(value, name, names)
    if isinstance(found, str) and querydays.parse_day(found) is None:
        raise PlanError("value", name)
    return found


def _hub_value(value: Mapping[str, Any], entry: Field, name: str, names: Names) -> Any:
    if entry.kind in (TIME, DAY):
        return _moment(value, name, names) if entry.kind == TIME else _day_value(value, name, names)
    if entry.kind == TASK:
        return _task(value, name, names)
    if entry.kind == NUMBER:
        # the number of a task is also written as its handle (`number = #12`)
        return _task(value, name)["number"] if "handle" in value and name == "number" else _integer(value, name)
    if entry.kind == USER and "fn" in value:
        return _function(value, as_list=False, kind=USER, names=names, place=name)
    text = _text_of(value, name)
    if entry.kind == CODE:
        return _code(text, entry.codes, name)
    return names.id_of(str(entry.names), text, name)


def _yes_no(text: str, name: str) -> bool:
    if folded(text) not in (*YES, *NO):
        raise PlanError("value", name)
    return folded(text) in YES


def _option(definition: Mapping[str, Any], text: str, name: str) -> str:
    found = [
        str(option["id"])
        for option in definition.get("options", [])
        if option["id"] == text or folded(str(option["label"])) == folded(text)
    ]
    if len(found) != 1:
        raise PlanError("value_ambiguous" if found else "value_unknown", name)
    return found[0]


def _custom_value(value: Mapping[str, Any], definition: Mapping[str, Any], name: str, names: Names) -> Any:
    kind = definition["type"]
    if kind == "integer":
        return _integer(value, name)
    if kind == "date":
        return _day_value(value, name, names)
    text = _text_of(value, name)
    if kind == "bool":
        return _yes_no(text, name)
    return _option(definition, text, name) if kind in ("single", "multi") else text


def _leaf(node: Mapping[str, Any], names: Names) -> dict[str, Any]:
    written = node["field"]
    definition: Mapping[str, Any] | None = None
    if "cf" in written:
        definition = names.custom(str(written["cf"]))
        name, allowed = str(definition["name"]), CUSTOM_OPERATORS[definition["type"]]
        entry = Field(CUSTOM, CLIENT)
        resolved_field: Any = {"cf": definition["id"], "type": definition["type"]}
    else:
        name = _BY_NAME.get(written["name"], "")
        if not name:
            raise PlanError("field_unknown", written["name"])
        if name == "key" and _keyed(node):
            # `key = SEC-12`: a key names its task, also by a key the task had before it left the topic
            return _leaf({**node, "field": {"name": "task"}}, names)
        entry = FIELDS[name]
        allowed, resolved_field = operators(entry), name
    op = node["op"]
    if op not in allowed:
        raise PlanError("operator", name)

    def one(value: Mapping[str, Any]) -> Any:
        if definition is not None:
            return _custom_value(value, definition, name, names)
        if entry.kind == TEXT:
            return _text_of(value, name)
        if entry.kind == LABELS:
            return names.id_of("labels", _text_of(value, name), name)
        return _hub_value(value, entry, name, names)

    if "list" in node:
        # only a hub field takes a list function: no function answers the kind of a sealed field
        called = _function(node["list"], as_list=True, kind=entry.kind, names=names, place=name)
        return {"field": resolved_field, "op": op, "list": called}
    if "values" in node:
        return {"field": resolved_field, "op": op, "values": [one(value) for value in node["values"]]}
    if "value" in node:
        return {"field": resolved_field, "op": op, "value": one(node["value"])}
    return {"field": resolved_field, "op": op}


def _keyed(node: Mapping[str, Any]) -> bool:
    """Whether a clause names a value written as a key (`SEC-12`)."""
    values = node.get("values") or ([node["value"]] if "value" in node else [])
    return any(isinstance(value, Mapping) and "key" in value for value in values)


def _resolved(node: Mapping[str, Any], names: Names) -> dict[str, Any]:
    for op in ("and", "or"):
        if op in node:
            return {op: [_resolved(child, names) for child in node[op]]}
    if "not" in node:
        return {"not": _resolved(node["not"], names)}
    return _leaf(node, names)


def _order_field(written: Mapping[str, Any], names: Names) -> Any:
    if "cf" in written:
        definition = names.custom(str(written["cf"]))
        if definition["type"] not in CUSTOM_SORTS:
            raise PlanError("order", str(definition["name"]))
        return {"cf": definition["id"], "type": definition["type"]}
    name = _BY_NAME.get(written["name"], "")
    if not name:
        raise PlanError("field_unknown", written["name"])
    if not (FIELDS[name].order or FIELDS[name].sort):
        raise PlanError("order", name)
    return name


def resolve(tree: Mapping[str, Any], names: Names) -> dict[str, Any]:
    """The resolved form of a parsed tree (module docstring, point 1): `{"where": <node> | None, "order": [...]}`
    with a field as its name, or `{"cf": <field ID>, "type": <its type>}` for a custom field, and every value of a
    hub field in the form the hub's tree takes."""
    where = None if tree["where"] is None else _resolved(tree["where"], names)
    order = [{"field": _order_field(item["field"], names), "dir": item["dir"]} for item in tree["order"]]
    seen: list[Any] = []
    for item in order:
        if item["field"] in seen:
            named = item["field"]
            raise PlanError("order", named if isinstance(named, str) else str(names.custom(named["cf"])["name"]))
        seen.append(item["field"])
    return {"where": where, "order": order}


# --- split ---


def _leaves(node: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    children = node.get("and") or node.get("or") or ([node["not"]] if "not" in node else None)
    return [node] if children is None else [leaf for child in children for leaf in _leaves(child)]


def _is_hub(leaf: Mapping[str, Any]) -> bool:
    return isinstance(leaf["field"], str) and FIELDS[leaf["field"]].evaluator == HUB


def _carried(leaf: Mapping[str, Any]) -> bool:
    """Whether the client can evaluate the clause over its rows: a list function reads rows the client has not."""
    return "list" not in leaf and (not _is_hub(leaf) or FIELDS[leaf["field"]].row is not None)


def _joined(parts: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not parts:
        return None
    return parts[0] if len(parts) == 1 else {"and": parts}


@dataclass(frozen=True)
class Plan:
    """A split query: the hub's tree (its condition and, when the hub orders, its order), the client's condition
    over the scanned rows and the order the client applies to them."""

    hub: dict[str, Any]
    client: dict[str, Any] | None
    client_order: list[dict[str, Any]]

    @property
    def scans(self) -> bool:
        """Whether the client evaluates anything itself: the answer is then that of a bounded scan."""
        return self.client is not None or bool(self.client_order)


def split(resolved: Mapping[str, Any]) -> Plan:
    """The hub part and the client part of a resolved query (module docstring, point 2)."""
    where, order = resolved["where"], resolved["order"]
    parts = [] if where is None else (list(where["and"]) if "and" in where else [where])
    hub: list[dict[str, Any]] = []
    client: list[dict[str, Any]] = []
    for part in parts:
        leaves = _leaves(part)
        if all(_is_hub(leaf) for leaf in leaves):
            hub.append(part)
            continue
        for leaf in leaves:
            if not _carried(leaf):
                raise PlanError("not_evaluable", str(leaf["field"]))
        client.append(part)
    tree: dict[str, Any] = {} if not hub else {"where": _joined(hub)}
    by_hub = all(isinstance(item["field"], str) and FIELDS[item["field"]].order for item in order)
    if order and by_hub and not client:
        return Plan({**tree, "order": order}, None, [])
    # every field a query can be ordered by is in the rows (`_order_field`), so the client can order what it scanned
    return Plan(tree, _joined(client), list(order))


# --- evaluate ---


@dataclass(frozen=True)
class Reader:
    """Who reads and for which day: the current user, the time of the request and the time zone the client sends to
    the hub with the same query."""

    user: str
    now: datetime
    zone: tzinfo = UTC


def _instant(value: Any, reader: Reader) -> datetime:
    """The instant of a resolved time value that is no day, in the resolution of the API and of the rows: its
    millisecond. The hub compares a stored time with the range of that millisecond (`agent_hub.tasks.query`), which
    for the millisecond times of the rows is the plain comparison with this value."""
    found = _moment_of(value, reader)
    return found.replace(microsecond=found.microsecond // 1000 * 1000)


MOMENTS: Mapping[str, Callable[[datetime, tzinfo], datetime]] = {
    "now": lambda moved, _zone: moved,
    "startOfDay": lambda moved, zone: querydays.start_of(querydays.DAY, moved, zone),
    "endOfDay": lambda moved, zone: querydays.end_of(querydays.DAY, moved, zone),
    "startOfWeek": lambda moved, zone: querydays.start_of(querydays.WEEK, moved, zone),
    "endOfWeek": lambda moved, zone: querydays.end_of(querydays.WEEK, moved, zone),
}
"""How the client computes each function of `FUNCTIONS` that answers one time, from now moved by the function's
optional duration and the reader's zone. Every such function has its own row - none is computed by the form of its
name -, a test keeps the rows equal to the functions of the table, and a function without a row is a `KeyError`: the
package that adds a function of a time to `FUNCTIONS` adds its row here."""

ENDS = frozenset({"endOfDay", "endOfWeek"})
"""The functions of `MOMENTS` whose time is the end of a day or week, the first instant after it (exclusive): a day
of the calendar takes the last day of that day or week (`_day_of`), as the hub does (`QueryFunction.ends` of
`agent_hub.tasks.query`); a test keeps both equal."""


def _moment_of(value: Any, reader: Reader) -> datetime:
    if isinstance(value, str):
        return datetime.fromisoformat(value)
    if "duration" in value:
        return querydays.shifted(reader.now, reader.zone, _parsed_duration(value))
    moved = (
        querydays.shifted(reader.now, reader.zone, _parsed_duration(value["args"][0])) if value["args"] else reader.now
    )
    return MOMENTS[value["fn"]](moved, reader.zone)


def _parsed_duration(value: Mapping[str, Any]) -> tuple[int, str]:
    """The duration of a resolved value (its form was checked when the tree was resolved)."""
    return cast(tuple[int, str], querydays.parse_duration(value["duration"]))


def _is_day(value: Any) -> bool:
    return isinstance(value, str) and querydays.parse_day(value) is not None


_COMPARE: Mapping[str, Callable[[Any, Any], bool]] = {
    EQ: lambda held, wanted: held == wanted,
    NE: lambda held, wanted: held != wanted,
    LT: lambda held, wanted: held < wanted,
    LE: lambda held, wanted: held <= wanted,
    GT: lambda held, wanted: held > wanted,
    GE: lambda held, wanted: held >= wanted,
}


def _time_matches(held: datetime, op: str, value: Any, reader: Reader) -> bool:
    """A time against a day of the reader (a range of instants) or against an instant - the hub's rule."""
    day = querydays.parse_day(value) if isinstance(value, str) else None
    if day is None:
        return _COMPARE[op](held, _instant(value, reader))
    first = querydays.day_start(day, reader.zone)
    after = querydays.day_start(day + timedelta(days=1), reader.zone)
    inside = first <= held < after
    return {EQ: inside, NE: not inside, LT: held < first, LE: held < after, GT: held >= after, GE: held >= first}[op]


def accepted_codes(codes: Sequence[str], op: str, named: Sequence[str]) -> list[str]:
    """The codes a clause accepts: the named ones, the others, or those on one side of the named one."""
    if op in (EQ, IN):
        return [code for code in codes if code in named]
    if op in (NE, NOT_IN):
        return [code for code in codes if code not in named]
    at = codes.index(named[0])
    return [code for index, code in enumerate(codes) if _COMPARE[op](index, at)]


def _held(row: Mapping[str, Any], path: str) -> Any:
    found: Any = row
    for key in path.split("."):
        found = found.get(key) if isinstance(found, dict) else None
    return found


def row_problem(row: Mapping[str, Any]) -> str | None:
    """The first hub field whose value in a task row is not of the field's kind, None for a row the evaluator can
    read: a number is an integer, a time an instant in the API's form, a day a calendar day `YYYY-MM-DD`, every other
    value a text; a field the row
    does not hold (a hub from before the field) has no value and is no problem. The evaluator compares and orders
    only rows this accepted, so a row of another shape - a hub of another version - is refused where the rows are
    read (`agent_platform.tasksearch`: `response_invalid`), never compared."""
    for name, entry in HUB_FIELDS.items():
        held = _held(row, str(entry.row))
        if held is None:
            continue
        if entry.kind == NUMBER:
            fits = type(held) is int
        elif entry.kind == TIME:
            fits = isinstance(held, str) and _row_time(held) is not None
        elif entry.kind == DAY:
            fits = _a_day(held) is not None
        else:
            fits = isinstance(held, str)
        if not fits:
            return name
    return None


def _row_time(text: str) -> datetime | None:
    """The time of a task row: a text of the API's time form that names an instant of the calendar, else None. A row
    holds whatever time the hub stored - it is not bound to the years of a query's values."""
    if querydays.INSTANT_RE.fullmatch(text) is None:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


DAY_FORM = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
"""The form a date field stores a day in (`agent_platform.customfields.DATE_RE`)."""


def _a_text(held: Any) -> str | None:
    return held if isinstance(held, str) and held else None


def _texts_of(held: Any) -> list[str] | None:
    if not isinstance(held, list):
        return None
    return [item for item in held if isinstance(item, str) and item] or None


def _an_integer(held: Any) -> int | None:
    return held if type(held) is int and abs(held) <= NUMBER_MAX else None


def _a_day(held: Any) -> str | None:
    if not isinstance(held, str) or DAY_FORM.fullmatch(held) is None:
        return None
    try:
        date.fromisoformat(held)
    except ValueError:
        return None
    return held


def _a_flag(held: Any) -> bool | None:
    return held if type(held) is bool else None


TYPED: Mapping[str, Callable[[Any], Any]] = {
    TEXT: _a_text,
    LABELS: _texts_of,
    "integer": _an_integer,
    "date": _a_day,
    "single": _a_text,
    "multi": _texts_of,
    "bool": _a_flag,
}
"""What a sealed value is by the type of its field - the kind of a sealed field of `CLIENT_FIELDS`, or the type of a
custom field; the custom type `text` is the kind `TEXT`. A text (a title, a description, a repository, a text field,
the option of a single choice): a text of at least one character. A set (labels, a multiple choice): a list, of which
the texts of at least one character count and everything else is left out. An integer: an integer of at most
2^53 - 1 in either direction, never a boolean and never a number the JSON reader took as one with a fraction. A
date: a calendar day `YYYY-MM-DD` of the years 0001 to 9999. A boolean: true or false."""


def usable(kind: str, held: Any) -> Any:
    """The one step every sealed value passes before a clause or an order reads it: the value as the type of its
    field reads it (`TYPED`), None for no value. A sealed value is what a member wrote and nobody checked; one that
    is not of the type of its field - a number where a text stands, a text where a list stands, a list without one
    text, a text that names no day - is no value, exactly like a missing one: every comparison with it is false,
    also `!=`, `NOT IN` and `!~`, `IS EMPTY` is true and `IS NOT EMPTY` false, and an order puts it last."""
    return TYPED[kind](held)


def _values(leaf: Mapping[str, Any]) -> list[Any]:
    return list(leaf["values"]) if "values" in leaf else [leaf["value"]]


def _hub_matches(leaf: Mapping[str, Any], row: Mapping[str, Any], reader: Reader) -> bool:
    entry, op = FIELDS[leaf["field"]], str(leaf["op"])
    held = _held(row, str(entry.row))
    if op in (EMPTY, NOT_EMPTY):
        return (held is None) == (op == EMPTY)
    return bool(held is not None and _held_matches(entry, held, leaf, row, reader))


def _held_matches(entry: Field, held: Any, leaf: Mapping[str, Any], row: Mapping[str, Any], reader: Reader) -> bool:
    """A clause of a hub field against the value the row holds."""
    op, wanted = str(leaf["op"]), _values(leaf)
    if entry.kind == CODE:
        return held in accepted_codes(entry.codes, op, wanted)
    if entry.kind == TIME:
        return _time_matches(cast(datetime, _row_time(held)), op, wanted[0], reader)
    if entry.kind == DAY:
        # two days of the calendar in the one form YYYY-MM-DD compare as their texts
        return bool(_COMPARE[_day_op(op, wanted[0])](held, _day_of(wanted[0], reader)))
    if entry.kind == TASK:
        named = any(row.get("number") == ref["number"] if isinstance(ref, dict) else held == ref for ref in wanted)
        return named == (op in (EQ, IN))
    plain = [reader.user if isinstance(value, dict) else value for value in wanted]
    if op in (IN, NOT_IN):
        return (held in plain) == (op == IN)
    return bool(_COMPARE[op](held, plain[0]))


def _text_matches(held: Sequence[str], op: str, wanted: Sequence[str]) -> bool:
    """Texts against a clause: `~` contains (the search form), `=` equals in any case; several held texts (the
    field `text`: title and description) match when one of them does."""
    if op in (LIKE, UNLIKE):
        found = any(searched(wanted[0]) in searched(text) for text in held)
        return found == (op == LIKE)
    found = any(folded(text) == folded(item) for text in held for item in wanted)
    return found == (op in (EQ, IN))


def _set_matches(held: Sequence[Any], op: str, wanted: Sequence[Any]) -> bool:
    """A set of IDs (labels, options) against a clause: `=` and `IN` one of the named is held, `!=` and `NOT IN`
    none of them is."""
    return bool(set(held) & set(wanted)) == (op in (EQ, IN))


def _day_of(value: Any, reader: Reader) -> str:
    """The calendar day a resolved date value names for the reader; an end (`ENDS`) the last day before its instant,
    the last day of the day or week it ends."""
    if _is_day(value):
        return str(value)
    found = _instant(value, reader)
    if isinstance(value, Mapping) and value.get("fn") in ENDS:
        found -= timedelta(milliseconds=1)
    return found.astimezone(reader.zone).date().isoformat()


def _day_op(op: str, value: Any) -> str:
    """The operator a day is compared by with the day `_day_of` names for `value`: an end (`ENDS`) is the first instant
    after that day, so the days before it are those up to it (`<` is `<=`) and the days from it those after it (`>=`
    is `>`), as for a time and as the hub compares (`agent_hub.tasks.query._day_sql`)."""
    if op in (LT, GE) and isinstance(value, Mapping) and value.get("fn") in ENDS:
        return LE if op == LT else GT
    return op


def _kind(written: Any) -> str:
    """The type a sealed field reads its value by (`TYPED`): of a custom field or of a field of `CLIENT_FIELDS`."""
    return str(written["type"]) if isinstance(written, dict) else FIELDS[written].kind


class _Locked:
    """The third answer of `_sealed_value` beside a value and no value (None)."""

    def __repr__(self) -> str:
        return "LOCKED"


LOCKED = _Locked()
"""What a task holds of a sealed field that the reader cannot open: unknown - neither a value nor no value
(ADR-455: shown as locked, never as empty)."""
TICKET_FIELDS = ("title", "description", "repository", "github_org")
"""The keys of `sealed` that the ticket of a task holds (`task.meta`); each is locked on its own
(`sealed.meta_locked` lists the locked ones), while the labels and the custom field values of a task (`task.fields`)
are locked together (`sealed.locked`)."""


@dataclass(frozen=True)
class Partly:
    """What a task holds of the field `text` when one of title and description is a text and the other is locked:
    the readable texts. Only what is certain passes: a match of a readable text."""

    texts: tuple[str, ...]


def _ticket_field(key: str, sealed: Mapping[str, Any]) -> Any:
    """One field of the ticket: `LOCKED` when `sealed.meta_locked` names it, else its text or None."""
    locked = sealed.get("meta_locked")
    return LOCKED if isinstance(locked, list) and key in locked else usable(TEXT, sealed.get(key))


def _sealed_value(written: Any, sealed: Mapping[str, Any]) -> Any:
    """What a task holds of a sealed field - the one place every clause and every order reads it, with three
    answers: `LOCKED` when the reader could not open what holds the field (a label or a custom field: the fields of
    the task, `sealed.locked`; a field of the ticket: that field, `sealed.meta_locked`), else the value as the type
    of the field reads it (`usable`), None for no value. The field `text` holds the title and the description:
    those of the two that are a text, None when neither is; `LOCKED` when one is locked and the other no text, and
    `Partly` when one is locked and the other a text."""
    if isinstance(written, dict) or FIELDS[written].kind == LABELS:
        if sealed.get("locked"):
            return LOCKED
        if not isinstance(written, dict):
            return usable(LABELS, sealed.get("labels"))
        values = sealed.get("values")
        return usable(_kind(written), values.get(written["cf"]) if isinstance(values, dict) else None)
    key = str(FIELDS[written].row)
    if key != "text":
        return _ticket_field(key, sealed)
    both = [_ticket_field(part, sealed) for part in ("title", "description")]
    texts = tuple(part for part in both if isinstance(part, str))
    if any(part is LOCKED for part in both):
        return Partly(texts) if texts else LOCKED
    return list(texts) or None


def _sealed_matches(kind: str, held: Any, leaf: Mapping[str, Any], reader: Reader) -> bool:
    """A comparison of a sealed field against the value the task holds, which is of the field's type (`usable`)."""
    op, wanted = str(leaf["op"]), _values(leaf)
    if kind in (LABELS, "multi"):
        return _set_matches(held, op, wanted)
    if kind == "single":
        return _set_matches([held], op, wanted)
    if kind == TEXT:
        return _text_matches(held if isinstance(held, list) else [held], op, wanted)
    if kind == "date":
        op = _day_op(op, wanted[0]) if op in ORDERED else op
        wanted = [_day_of(value, reader) for value in wanted]
    if op in (IN, NOT_IN):
        return (held in wanted) == (op == IN)
    return bool(_COMPARE[op](held, wanted[0]))


def _client_matches(leaf: Mapping[str, Any], sealed: Mapping[str, Any], reader: Reader) -> bool:
    """A clause over a sealed field. Every operator reads the field through `_sealed_value`: a locked one passes no
    clause, not even the question for an empty value - what it holds is unknown -, and no operator can read a value
    that is not of the field's type. Of `text` with one part locked (`Partly`) only what is certain passes: `~`,
    `=` and `IN` when a readable part matches, and `IS NOT EMPTY`; `!~`, `!=`, `NOT IN` and `IS EMPTY` would need
    the locked part and are not passed."""
    written, op = leaf["field"], str(leaf["op"])
    held = _sealed_value(written, sealed)
    if held is LOCKED:
        return False
    if isinstance(held, Partly):
        if op in (LIKE, EQ, IN):
            return _sealed_matches(TEXT, list(held.texts), leaf, reader)
        return op == NOT_EMPTY
    if op in (EMPTY, NOT_EMPTY):
        return (held is None) == (op == EMPTY)
    return held is not None and _sealed_matches(_kind(written), held, leaf, reader)


def matches(node: Mapping[str, Any] | None, item: Mapping[str, Any], reader: Reader) -> bool:
    """Whether a row (`{"row", "sealed"}`, module docstring) passes a resolved condition; None passes every row."""
    if node is None:
        return True
    if "and" in node:
        return all(matches(child, item, reader) for child in node["and"])
    if "or" in node:
        return any(matches(child, item, reader) for child in node["or"])
    if "not" in node:
        return not matches(node["not"], item, reader)
    if _is_hub(node):
        return _hub_matches(node, item["row"], reader)
    return _client_matches(node, item["sealed"], reader)


def _known_answer(node: Mapping[str, Any], item: Mapping[str, Any], reader: Reader) -> bool | None:
    """The answer of a condition for a row as far as the readable fields fix it: true or false, or None when it
    hangs on a locked field. A clause over a locked field is unknown; of `text` with one part locked (`Partly`) a
    match of the readable part is known - `~`, `=`, `IN` and `IS NOT EMPTY` then hold, `!~`, `!=`, `NOT IN` and
    `IS EMPTY` then do not - and everything else is unknown. `AND` is false with one false part and `OR` true with
    one true part, whatever the unknown ones hold."""
    if "not" in node:
        inner = _known_answer(node["not"], item, reader)
        return None if inner is None else not inner
    if "and" in node or "or" in node:
        word = "and" if "and" in node else "or"
        answers = [_known_answer(child, item, reader) for child in node[word]]
        if (word == "or") in answers:
            return word == "or"
        return None if None in answers else word == "and"
    return _hub_matches(node, item["row"], reader) if _is_hub(node) else _known_clause(node, item["sealed"], reader)


def _known_clause(leaf: Mapping[str, Any], sealed: Mapping[str, Any], reader: Reader) -> bool | None:
    """`_known_answer` of one clause over a sealed field."""
    held, op = _sealed_value(leaf["field"], sealed), str(leaf["op"])
    if held is LOCKED:
        return None
    if not isinstance(held, Partly):
        return _client_matches(leaf, sealed, reader)
    if op in (EMPTY, NOT_EMPTY):
        return op == NOT_EMPTY
    passed = _sealed_matches(TEXT, list(held.texts), leaf, reader)
    return (True if passed else None) if op in (LIKE, EQ, IN) else (None if passed else False)


def passed_over(node: Mapping[str, Any] | None, item: Mapping[str, Any], reader: Reader) -> bool:
    """Whether a row that a condition does not select (`matches`) was passed over because of a lock: what the
    reader can open does not fix the answer, so the row might be one of the result. `task search` counts these rows
    (`count.locked`); a row the readable fields rule out is not one of them, whatever else of it is locked."""
    return node is not None and not matches(node, item, reader) and _known_answer(node, item, reader) is None


def _sort_value(written: Any, item: Mapping[str, Any]) -> Any:
    """The value a row is ordered by: a number, a time text of the API form, the position of a ranked code, a day,
    or a text in its name form; None when it has none or when its sealed object is locked (a sealed field:
    `_sealed_value`, as a clause reads it) - both are ordered after every value, among themselves by the task ID."""
    if isinstance(written, dict) or FIELDS[written].evaluator == CLIENT:
        held = _sealed_value(written, item["sealed"])
        if held is None or held is LOCKED:
            return None
        return folded(held) if _kind(written) == TEXT else held
    entry = FIELDS[written]
    held = _held(item["row"], str(entry.row))
    if entry.kind == CODE:
        # a code this client does not know (a newer hub) has no place in the order of the codes: no value
        return entry.codes.index(held) if held in entry.codes else None
    return held


def sort_rows(items: Sequence[Mapping[str, Any]], order: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The rows in the order of a query, as the hub orders: each field ascending or descending, a row without a
    value after those with one in either direction, then the task ID descending."""
    found = sorted(items, key=lambda item: str(item["row"].get("task_id")), reverse=True)
    for entry in reversed(order):
        keyed = [(_sort_value(entry["field"], item), item) for item in found]
        present = [pair for pair in keyed if pair[0] is not None]
        present.sort(key=lambda pair: pair[0], reverse=entry["dir"] == "desc")
        found = [item for _value, item in present] + [item for value, item in keyed if value is None]
    return found
