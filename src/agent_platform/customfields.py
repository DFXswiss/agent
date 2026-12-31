"""Custom fields of captured tasks in the agent tool (ADR-455 section 2; twin of the web client's ticket fields): the
definitions of a topic's fields (`topic field list|add|edit`), the values and labels of a task (`task.fields`), their
typed parsing from the command line (`task edit|capture --field`) and their view in `task show`.

- **Definitions** are the sealed org-scope `topic.fields` events with the topic ID as `ref`; the newest verified one of
  a topic wins and carries the full set `{fields: [{id, name, type, min?, max?, options?, unique?, archived?}]}`. A
  field or option is never removed, only archived (`archived: true`); renaming keeps every value, because values are
  keyed by IDs. Names are 1-60 characters on one line and unique in the topic (case-insensitive, archived ones
  included); option labels 1-60 characters and unique in their field; at most `FIELDS_MAX` fields, `OPTIONS_MAX`
  options per field and `TOPIC_OPTIONS_MAX` options in the topic.
- **Values** are the sealed workgroup-scope `task.fields` events of a task, `{values: {<field id>: value}, labels:
  [<label id>]}`; the newest verified one wins and every writer sends the full set. A task whose newest `task.fields`
  this user cannot open is `locked`: its values are shown as locked and never overwritten from here.
- **Parsing** `--field "<name>=<value>"` (the name or ID of a field of the task's topic): an integer within the field's
  range, an option's label (or ID) for a single choice, labels separated by `;` for a multiple choice, a text of one
  line (at most `TEXT_MAX` characters), a date `YYYY-MM-DD`, or yes/no (also ja/nein, true/false); an empty value
  clears the field. A new value of an archived field or option, or one that does not fit, is refused; a stored value
  that no longer fits its definition is kept and shown with `fits: false`.
- **Unique text** (`unique: true`) is checked here before writing, because the hub cannot compare sealed values: every
  task of the topic in the workgroups the user reads (hub filter `topic`, the bounded scan of ADR-086) is compared,
  case-insensitive and trimmed (`unique_taken`).
- **An older hub** refuses the new kinds with `kind_not_allowed`: `hub_refused` with `reason` `hub_outdated`.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from agent_platform import refusals
from agent_platform.account import Account
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import open_item, post_event, seal, uuid_argument
from agent_platform.reader import Tail, newest_events, scope_events
from agent_runner.crypto.ids import is_uuid7, uuid7
from agent_runner.crypto.log.state import ORG, WG

FIELDS_KIND = "topic.fields"
VALUES_KIND = "task.fields"
TYPES = ("integer", "single", "multi", "text", "date", "bool")
CHOICES = ("single", "multi")
NAME_RE = re.compile("[^\r\n]{1,60}")
TEXT_MAX = 500
TEXT_RE = re.compile(f"[^\r\n]{{1,{TEXT_MAX}}}")
DATE_RE = re.compile("[0-9]{4}-[0-9]{2}-[0-9]{2}")
# The bounds keep the largest body below the 256 KiB ciphertext limit of the event kinds (`contracts/events/kinds.json`
# `max_ct_bytes`), with a character escaped as `\u0001` (6 bytes) the worst case: a `topic.fields` of 50 fields and
# 400 options about 197 000 bytes, a `task.fields` of 50 texts of 500 characters about 153 000 bytes (TICKETS
# decision 2, `tests/platform/contracts/test_ticket_sizes.py`).
FIELDS_MAX = 50
OPTIONS_MAX = 50
TOPIC_OPTIONS_MAX = 400
"""At most this many options in all fields of a topic together (a rule of the clients, `options_too_many`)."""
LABELS_MAX = 20
VALUES_MAX = 50
"""At most this many values in one `task.fields` (a task keeps the values of the topics it moved through)."""
PER_TASK = 10
"""Up to this many tasks the values are read task by task (`Values`)."""
VALUES_PAGE = 200
READ_MAX = 20_000
"""The most `task.fields` events one scan reads in pages before it reads the tasks still needed one by one."""
INTEGER_MAX = 2**53 - 1
YES = ("yes", "ja", "true")
NO = ("no", "nein", "false")
MULTI_SEPARATOR = ";"
LOCKED = "locked"


def invalid(reason: str) -> PlatformError:
    return PlatformError("invalid_argument", reason=reason)


def outdated() -> PlatformError:
    """The hub does not know the kinds or routes of ADR-455 yet."""
    return PlatformError("hub_refused", reason="hub_outdated")


def posted(account: Account, event: Mapping[str, Any]) -> int:
    """`post_event`; an older hub's `kind_not_allowed` becomes `hub_outdated`."""
    try:
        return post_event(account, event)
    except PlatformError as error:
        if error.fields.get("hub_error") == "kind_not_allowed":
            raise outdated() from None
        raise


def new_kind_events(account: Account, scope: str, query: dict[str, str]) -> list[Any]:
    """`scope_events` of a kind of ADR-455: an older hub refuses to read it (`request_invalid`), which means none on a
    read alone; on the re-read right before a write (`Account.fresh_reads`) it is `hub_outdated` instead."""
    try:
        return scope_events(account, scope, query)
    except PlatformError as error:
        empty: list[Any] = []
        return _no_kind(account, error, empty)


def _no_kind[T](account: Account, error: PlatformError, empty: T) -> T:
    """`empty` for an older hub's `request_invalid` on a read alone; `hub_outdated` before a write; else `error`."""
    if error.fields.get("hub_error") != "request_invalid":
        raise error
    if account.before_write:
        raise outdated() from None
    return empty


def folded(text: str) -> str:
    """The form names, labels and unique texts are compared in: trimmed, case-insensitive by the locale-independent
    `lower()` - the rule of the web client (`trim()` and `toLowerCase()`), so `STRASSE` and `straße` stay different in
    both (ADR-455 section 2)."""
    return text.strip().lower()


def searched(text: str) -> str:
    """The form a text search compares in (ADR-455 section 2, the web's `searchText`, `sessions.search_text`): NFKC,
    lower case, trimmed - so a ligature finds its letters and full-width letters find their plain ones."""
    return unicodedata.normalize("NFKC", text).lower().strip()


def _body(opened: Mapping[str, Any] | None) -> dict[str, Any]:
    body = opened.get("body") if opened is not None else None
    return body if isinstance(body, dict) else {}


# --- definitions ---


def _integer(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and abs(value) <= INTEGER_MAX


OPTION_KEYS = frozenset(("id", "label", "archived"))
"""The keys of `ticket_field_option` (`additionalProperties: false`)."""
FIELD_KEYS = {
    "integer": frozenset(("id", "name", "type", "min", "max", "archived")),
    "single": frozenset(("id", "name", "type", "options", "archived")),
    "multi": frozenset(("id", "name", "type", "options", "archived")),
    "text": frozenset(("id", "name", "type", "unique", "archived")),
    "date": frozenset(("id", "name", "type", "archived")),
    "bool": frozenset(("id", "name", "type", "archived")),
}
"""The keys of a field definition by its type (`ticket_field_*`, each `additionalProperties: false`)."""


def _flag(item: Mapping[str, Any], key: str, reason: str) -> bool:
    """An optional boolean of a definition (`archived`, `unique`): absent is False, anything but a boolean `reason`."""
    value = item.get(key, False)
    if not isinstance(value, bool):
        raise invalid(reason)
    return value


def _checked_option(option: object, strict: bool) -> dict[str, Any]:
    if not isinstance(option, dict) or not is_uuid7(option.get("id")) or not OPTION_KEYS.issuperset(option):
        raise invalid("option_invalid")
    label = option.get("label")
    if not isinstance(label, str) or NAME_RE.fullmatch(label) is None or (strict and not label.strip()):
        raise invalid("option_invalid")
    found: dict[str, Any] = {"id": option["id"], "label": label}
    if _flag(option, "archived", "option_invalid"):
        found["archived"] = True
    return found


def _checked_range(field: Mapping[str, Any], kind: object, strict: bool) -> dict[str, int]:
    """`min` and `max` of an integer field (none for another type; `min <= max` is a rule of the clients)."""
    given = {name: field.get(name) for name in ("min", "max") if field.get(name) is not None}
    if given and kind != "integer":
        raise invalid("field_range_invalid")
    bounds = {name: bound for name, bound in given.items() if _integer(bound) and isinstance(bound, int)}
    if len(bounds) != len(given) or (strict and len(bounds) == 2 and bounds["min"] > bounds["max"]):
        raise invalid("field_range_invalid")
    return bounds


def _checked_options(field: Mapping[str, Any], kind: object, strict: bool) -> dict[str, list[dict[str, Any]]]:
    """`options` of a choice field (at most `OPTIONS_MAX`; labels and IDs unique is a rule of the clients; none for
    another type)."""
    options = field.get("options")
    if kind not in CHOICES:
        if options is not None:
            raise invalid("options_invalid")
        return {}
    if not isinstance(options, list) or len(options) > OPTIONS_MAX:
        raise invalid("options_invalid")
    found = [_checked_option(option, strict) for option in options]
    labels = [folded(option["label"]) for option in found]
    ids = [option["id"] for option in found]
    if strict and (len(set(labels)) != len(labels) or len(set(ids)) != len(ids)):
        raise invalid("option_duplicate")
    return {"options": found}


def checked_field(field: object, strict: bool = True) -> dict[str, Any]:
    """One definition in its stored form (`invalid_argument` with a reason). `strict` adds the rules of the clients a
    writer keeps (a name that is not blank, `min <= max`, unique option labels); without it exactly the contract
    (`body_topic_fields`), as a reader takes what another client wrote."""
    if not isinstance(field, dict) or not is_uuid7(field.get("id")):
        raise invalid("field_invalid")
    name, kind = field.get("name"), field.get("type")
    if not isinstance(name, str) or NAME_RE.fullmatch(name) is None or (strict and not name.strip()):
        raise invalid("field_name_invalid")
    if kind not in TYPES:
        raise invalid("field_type_invalid")
    if not FIELD_KEYS[kind].issuperset(set(field) - {"min", "max", "options", "unique"}):
        raise invalid("field_invalid")  # a key outside the contract (the type's own keys are checked below)
    found: dict[str, Any] = {"id": field["id"], "name": name, "type": kind}
    found.update(_checked_range(field, kind, strict))
    found.update(_checked_options(field, kind, strict))
    if "unique" in field:
        if kind != "text":
            raise invalid("unique_invalid")
        if _flag(field, "unique", "unique_invalid"):
            found["unique"] = True
    if _flag(field, "archived", "field_invalid"):
        found["archived"] = True
    return found


def checked_definitions(fields: Sequence[object], strict: bool = True) -> list[dict[str, Any]]:
    """The full set of a topic's definitions: each field checked, at most `FIELDS_MAX`; `strict` (a writer) also
    unique names and IDs."""
    if len(fields) > FIELDS_MAX:
        raise invalid("fields_too_many")
    found = [checked_field(field, strict) for field in fields]
    if strict and sum(len(field.get("options", [])) for field in found) > TOPIC_OPTIONS_MAX:
        raise invalid("options_too_many")
    names = [folded(field["name"]) for field in found]
    if strict and len(set(names)) != len(names):
        raise invalid("field_name_taken")
    if strict and len({field["id"] for field in found}) != len(found):
        raise invalid("field_invalid")
    return found


def stored_definitions(body: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    """The definitions of an opened `topic.fields` body as the contract allows them, None when it does not fit (also a
    key outside the contract: a writer building on it would drop it)."""
    fields = body.get("fields")
    if not isinstance(fields, list) or set(body) != {"fields"}:
        return None
    try:
        return checked_definitions(fields, strict=False)
    except PlatformError:
        return None


def newest_definitions(events: Iterable[Mapping[str, Any] | None]) -> dict[str, list[dict[str, Any]]]:
    """Topic ID -> its fields from opened `topic.fields` events in scope order: the last fitting one of a `ref`
    wins; an event that did not verify, is locked or does not fit is skipped."""
    found: dict[str, list[dict[str, Any]]] = {}
    for opened in events:
        fields = stored_definitions(_body(opened))
        if opened is not None and fields is not None:
            found[str(opened["ref"])] = fields
    return found


def latest_definitions(events: Iterable[Mapping[str, Any] | None]) -> dict[str, list[dict[str, Any]] | None]:
    """Topic ID -> the fields of its newest verified `topic.fields`, None when that one is locked or does not fit
    (a writer must not build on an older one)."""
    found: dict[str, list[dict[str, Any]] | None] = {}
    for opened in events:
        if opened is not None:
            found[str(opened["ref"])] = None if opened.get("locked") else stored_definitions(_body(opened))
    return found


def _opened_definitions(account: Account, org: str, topic: str | None) -> list[dict[str, Any] | None]:
    ring = account.keys(org)
    query = {"kinds": FIELDS_KIND, **({"ref": topic} if topic is not None else {})}
    items = new_kind_events(account, org, query)
    return [open_item(account, org, (ORG, org), item, ring=ring) for item in items]


def definitions(account: Account, org: str, topic: str | None = None) -> dict[str, list[dict[str, Any]]]:
    """The field definitions of the organization's topics (of `topic` alone when given)."""
    return newest_definitions(_opened_definitions(account, org, topic))


def writable_definitions(account: Account, org: str, topic: str) -> list[dict[str, Any]]:
    """The fields of the topic a change builds on: those of its newest verified `topic.fields`; `definitions_locked`
    when that one cannot be opened or does not fit (a change on an older one would drop what it holds)."""
    latest = latest_definitions(_opened_definitions(account, org, topic))
    if topic in latest and latest[topic] is None:
        raise invalid("definitions_locked")
    return latest.get(topic) or []


def find_field(fields: Sequence[Mapping[str, Any]], ref: str) -> dict[str, Any]:
    """The field named `ref` (its ID, or its name case-insensitive); `field_unknown` otherwise."""
    for field in fields:
        if field["id"] == ref or folded(field["name"]) == folded(ref):
            return dict(field)
    raise invalid("field_unknown")


def find_option(field: Mapping[str, Any], ref: str) -> dict[str, Any]:
    """The option named `ref` (its ID, or its label case-insensitive); `option_unknown` otherwise."""
    for option in field.get("options", []):
        if option["id"] == ref or folded(option["label"]) == folded(ref):
            return dict(option)
    raise invalid("option_unknown")


def _topic_name(account: Account, org: str, topic: str) -> str:
    """The name of an existing topic (`topic_unknown` otherwise)."""
    from agent_platform.tickets import topics  # noqa: PLC0415 - tickets imports this module

    found = topics(account, org).get(topic)
    if found is None:
        raise PlatformError("not_found", reason="topic_unknown")
    return found


def field_list(account: Account, org: str, topic: str) -> dict[str, Any]:
    """`topic field list`: the topic's fields, archived ones marked."""
    uuid_argument(org)
    name = _topic_name(account, org, uuid_argument(topic))
    return {"org_id": org, "topic_id": topic, "topic": name, "fields": definitions(account, org, topic).get(topic, [])}


def _post_definitions(account: Account, org: str, topic: str, fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
    checked = checked_definitions(fields)
    posted(account, seal(account, org, (ORG, org), FIELDS_KIND, {"fields": checked}, ref=topic))
    return checked


@dataclass(frozen=True)
class FieldSpec:
    """What `topic field add` was given."""

    name: str
    type: str
    min: int | None = None
    max: int | None = None
    options: tuple[str, ...] = ()
    unique: bool = False


def new_field(spec: FieldSpec) -> dict[str, Any]:
    """A new definition from `spec` (not yet checked against the topic's other fields)."""
    field: dict[str, Any] = {"id": uuid7(), "name": spec.name.strip(), "type": spec.type}
    if spec.min is not None:
        field["min"] = spec.min
    if spec.max is not None:
        field["max"] = spec.max
    if spec.options or spec.type in CHOICES:
        field["options"] = [{"id": uuid7(), "label": label.strip()} for label in spec.options]
    if spec.unique:
        field["unique"] = True
    return checked_field(field)


def field_add(account: Account, org: str, topic: str, spec: FieldSpec) -> dict[str, Any]:
    """`topic field add`: a new field of the topic."""
    uuid_argument(org)
    name = _topic_name(account, org, uuid_argument(topic))
    field = new_field(spec)
    fields = _fresh_change(account, org, topic, lambda fresh: [*fresh, field])
    return {"org_id": org, "topic_id": topic, "topic": name, "field": field, "fields": fields}


UNSET = ""
"""`--min ''` / `--max ''`: the bound is removed."""


@dataclass(frozen=True)
class FieldChange:
    """What `topic field edit` was given (None: unchanged)."""

    name: str | None = None
    min: str | None = None
    max: str | None = None
    add_options: tuple[str, ...] = ()
    rename_options: tuple[str, ...] = ()
    archive_options: tuple[str, ...] = ()
    unarchive_options: tuple[str, ...] = ()
    archived: bool | None = None
    unique: bool | None = None
    """`--unique`/`--not-unique` of a text field (as the web's switch; another type is `unique_invalid`)."""

    def empty(self) -> bool:
        return self == FieldChange()


INTEGER_BOUND = re.compile(r"[+-]?[0-9]+")
"""The one form of an integer bound (`--min`/`--max`), in both clients (the web's `INTEGER_BOUND`): ASCII digits with an
optional sign - never ` 12 `, `1_000`, `1.0`, `1e3` or digits of another script, which `int()` alone would take."""


def _bound(text: str) -> int | None:
    if text == UNSET:
        return None
    if INTEGER_BOUND.fullmatch(text) is None:
        raise invalid("field_range_invalid")
    return int(text)


def new_bound(text: str | None) -> int | None:
    """A bound of `topic field add` (`--min`/`--max`, None when not given) in the one form of `INTEGER_BOUND`; there is
    nothing to remove yet, so `''` is refused like any other text (`field_range_invalid`)."""
    if text is None:
        return None
    if INTEGER_BOUND.fullmatch(text) is None:
        raise invalid("field_range_invalid")
    return int(text)


def _change_options(options: list[dict[str, Any]], change: FieldChange) -> None:
    """Adds, renames, archives and offers again options of `options` in place."""
    options += [{"id": uuid7(), "label": label.strip()} for label in change.add_options]

    def chosen(ref: str) -> dict[str, Any]:
        target = find_option({"options": options}, ref)
        return next(option for option in options if option["id"] == target["id"])

    for pair in change.rename_options:
        ref, sep, label = pair.partition("=")
        if not sep:
            raise invalid("option_invalid")
        chosen(ref)["label"] = label.strip()
    for refs, archived in ((change.archive_options, True), (change.unarchive_options, False)):
        for ref in refs:
            option = chosen(ref)
            option.pop("archived", None)
            option.update({"archived": True} if archived else {})


def changed_field(field: Mapping[str, Any], change: FieldChange) -> dict[str, Any]:
    """The definition with `change` applied (module docstring; checked by the caller)."""
    if change.empty():
        raise invalid("nothing_to_change")
    # a bound or the uniqueness of a field of another type is refused, also when it would clear one (never an
    # unchanged event posted)
    if (change.min is not None or change.max is not None) and field.get("type") != "integer":
        raise invalid("field_range_invalid")
    if change.unique is not None and field.get("type") != "text":
        raise invalid("unique_invalid")
    found = {key: value for key, value in field.items() if key != "options"}
    options = [dict(option) for option in field.get("options", [])]
    if change.name is not None:
        found["name"] = change.name.strip()
    for key, text in (("min", change.min), ("max", change.max)):
        if text is not None:
            bound = _bound(text)
            found.pop(key, None)
            if bound is not None:
                found[key] = bound
    _change_options(options, change)
    if options or field.get("type") in CHOICES:
        found["options"] = options
    for key, flag in (("archived", change.archived), ("unique", change.unique)):
        if flag is not None:
            found.pop(key, None)
            if flag:
                found[key] = True
    return found


def _fresh_change(
    account: Account, org: str, topic: str, change: Callable[[list[dict[str, Any]]], list[dict[str, Any]]]
) -> list[dict[str, Any]]:
    """Posts `change` applied to the topic's newest definitions read again right before writing: a field or option
    another writer added meanwhile is kept (everything goes by IDs), only the requested change is applied. The re-read
    reaches the hub past the command's read cache (`Account.fresh_reads`)."""
    with account.fresh_reads():
        fresh = writable_definitions(account, org, topic)
    return _post_definitions(account, org, topic, change(fresh))


def field_edit(account: Account, org: str, topic: str, ref: str, change: FieldChange) -> dict[str, Any]:
    """`topic field edit`: a changed field of the topic (renamed, other bounds, options added, renamed or archived,
    the field archived or back, unique or not); never removes anything. The change is checked on the definitions read
    first and applied to those read again right before writing (`_fresh_change`)."""
    uuid_argument(org)
    name = _topic_name(account, org, uuid_argument(topic))
    target = find_field(writable_definitions(account, org, topic), ref)
    checked_field(changed_field(target, change))  # refused early, before anything is read again

    def apply(fresh: list[dict[str, Any]]) -> list[dict[str, Any]]:
        current = next((field for field in fresh if field["id"] == target["id"]), None)
        if current is None:
            raise invalid("field_unknown")
        changed = changed_field(current, change)
        return [changed if field["id"] == target["id"] else field for field in fresh]

    fields = _fresh_change(account, org, topic, apply)
    field = next(found for found in fields if found["id"] == target["id"])
    return {"org_id": org, "topic_id": topic, "topic": name, "field": field, "fields": fields}


# --- values ---


@dataclass(frozen=True)
class Stored:
    """The newest `task.fields` of a task: its values and labels, or `locked` (None when it has none)."""

    values: dict[str, Any]
    labels: list[str]
    locked: bool = False
    invalid: bool = False
    """The newest one opened but does not fit the contract: treated like a locked one (shown as locked, never
    overwritten from an older one)."""


EMPTY = Stored({}, [])
INVALID = Stored({}, [], locked=True, invalid=True)


def stored_value(value: object) -> bool:
    """Whether a value has a form of `body_task_fields`: an integer within ±(2^53 - 1), a text of 1-`TEXT_MAX`
    characters on one line (an option ID, a text or a date), at most `OPTIONS_MAX` option IDs, or a boolean."""
    if isinstance(value, bool) or _integer(value):
        return True
    if isinstance(value, str):
        return TEXT_RE.fullmatch(value) is not None
    return isinstance(value, list) and len(value) <= OPTIONS_MAX and all(is_uuid7(item) for item in value)


def stored_values(body: Mapping[str, Any]) -> Stored | None:
    """The values and labels of an opened `task.fields` body, None when it does not fit the contract (keys, value
    types and bounds)."""
    values, labels = body.get("values"), body.get("labels")  # both required (`body_task_fields`), nothing else
    if not isinstance(values, dict) or not isinstance(labels, list) or set(body) != {"values", "labels"}:
        return None
    if len(values) > VALUES_MAX or len(labels) > LABELS_MAX:
        return None
    if not all(is_uuid7(key) and stored_value(value) for key, value in values.items()):
        return None
    if not all(is_uuid7(label) for label in labels):
        return None
    return Stored(dict(values), list(labels))


class Values:
    """The newest `task.fields` of tasks of one workgroup, read only as far as needed (the bounded scan of ADR-086).

    For at most `PER_TASK` tasks each task is read on its own (hub filter `task`, newest first, until one event opens;
    a newest one that does not fit makes the task locked-like, `INVALID`) - unless `bulk` (the lists, a view and the
    uniqueness scan: a few pages instead of a request per task, which the hub's rate limit would refuse). For more, or
    with `bulk`, the workgroup's `task.fields` are read newest first, a page of `VALUES_PAGE` at a time, until every
    asked task has its newest one or the start is reached; the first event of a task seen is its newest. Beyond
    `READ_MAX` events the tasks still needed are read one by one instead (no cut-off, ADR-455 section 2); only a hub
    error stops it. What was read is kept for the next question (`read` counts the events). An older hub that refuses
    the kind has none."""

    def __init__(self, account: Account, org: str, wg: str, bulk: bool = False) -> None:
        self.account, self.org, self.wg, self.bulk = account, org, wg, bulk
        self.ring = account.keys(org)
        self.found: dict[str, Stored] = {}
        self.before: int | None = None
        self.done = False
        self.read = 0

    def _open(self, item: object) -> tuple[str, Stored] | None:
        opened = open_item(self.account, self.org, (WG, self.wg), item, ring=self.ring)
        if opened is None:
            return None
        if opened.get("locked"):
            return str(opened["task"]), Stored({}, [], locked=True)
        stored = stored_values(_body(opened))
        # a newest one that does not fit is never passed over for an older one: the task is then locked-like
        return str(opened["task"]), INVALID if stored is None else stored

    def _page(self, query: dict[str, str], before: int | None) -> Tail:
        try:
            return newest_events(self.account, self.wg, query, VALUES_PAGE, before)
        except PlatformError as error:  # an older hub: no such kind (`hub_outdated` before a write)
            return _no_kind(self.account, error, Tail([], None))

    def _one(self, task: str, strict: bool = False) -> Stored:
        """The task's newest `task.fields` (hub filter `task`). With `strict` (a few tasks asked, not `bulk`: `task
        show`, `task edit` and the re-read before a write) a newest event that does not verify locks the task, as the
        web: what it holds is unknown, so a write never builds on an older set (`fields_locked`); the scans of many
        tasks stay lenient and skip it."""
        before: int | None = None
        newest = True
        while True:
            tail = self._page({"kinds": VALUES_KIND, "task": task}, before)
            self.read += len(tail.items)
            for item in reversed(tail.items):
                found = self._open(item)
                if found is None and newest and strict:
                    return Stored({}, [], locked=True)
                newest = False
                if found is not None and found[0] == task:
                    return found[1]
            if tail.next_before is None:
                return EMPTY
            before = tail.next_before

    def _scan(self, wanted: Sequence[str]) -> None:
        missing = [task for task in wanted if task not in self.found]
        while missing and not self.done:
            if self.read >= READ_MAX:
                # no cut-off (ADR-455 section 2): the tasks still needed are read one by one (hub filter `task`)
                self.found.update({task: self._one(task) for task in missing})
                return
            tail = self._page({"kinds": VALUES_KIND}, self.before)
            self.read += len(tail.items)
            for item in reversed(tail.items):
                found = self._open(item)
                if found is not None and found[0] not in self.found:
                    self.found[found[0]] = found[1]
            self.done = tail.next_before is None
            self.before = tail.next_before
            missing = [task for task in missing if task not in self.found]

    def of(self, tasks: Iterable[str]) -> dict[str, Stored]:
        """Task ID -> its newest `task.fields` (`EMPTY` without one) for `tasks`."""
        wanted = list(dict.fromkeys(tasks))
        if len(wanted) <= PER_TASK and not self.bulk:
            for task in wanted:
                if task not in self.found and not self.done:
                    self.found[task] = self._one(task, strict=True)
        else:
            self._scan(wanted)
        return {task: self.found.get(task, EMPTY) for task in wanted}


def task_values(account: Account, org: str, wg: str, tasks: Iterable[str], bulk: bool = False) -> dict[str, Stored]:
    """Task ID -> the newest `task.fields` of these tasks of the workgroup (`Values`)."""
    return Values(account, org, wg, bulk).of(tasks)


def fits(field: Mapping[str, Any], value: object) -> bool:
    """Whether a stored value fits its definition (a value that does not is kept and shown with `fits: false`)."""
    kind = field.get("type")
    options = {option["id"] for option in field.get("options", [])}
    if kind == "integer":
        low, high = field.get("min"), field.get("max")
        return _integer(value) and (low is None or value >= low) and (high is None or value <= high)
    if kind == "single":
        return isinstance(value, str) and value in options
    if kind == "multi":
        return isinstance(value, list) and all(isinstance(item, str) and item in options for item in value)
    if kind == "text":
        return isinstance(value, str) and TEXT_RE.fullmatch(value) is not None
    if kind == "date":
        return isinstance(value, str) and _date(value) is not None
    return isinstance(value, bool)


def _date(text: str) -> str | None:
    if DATE_RE.fullmatch(text) is None:
        return None
    try:
        date.fromisoformat(text)
    except ValueError:
        return None
    return text


def yes_no(text: str) -> bool | None:
    """yes/ja/true -> True, no/nein/false -> False (any case), None otherwise."""
    word = folded(text)
    return True if word in YES else False if word in NO else None


def _choice(field: Mapping[str, Any], ref: str, held: object = None) -> str:
    """The option ID of `ref`; an archived option only when the task holds it already (`held`, its current value):
    it stays a choice, as in the web's editor, but is never chosen anew."""
    option = find_option(field, ref)
    kept = option["id"] == held or (isinstance(held, list) and option["id"] in held)
    if option.get("archived") and not kept:
        raise invalid("option_archived")
    return str(option["id"])


INTEGER_TEXT = re.compile(r"[+-]?[0-9]+(?:\.0+)?")
"""The one form of an integer typed or imported, in both clients (the web's `inputValue`): ASCII digits with an optional
sign, also `5.0` as a spreadsheet writes it - never `1_000`, `1e3` or digits of another script."""


def integer_of(text: str) -> int:
    """An integer of a text (`INTEGER_TEXT`); `value_invalid` otherwise."""
    word = text.strip()
    if INTEGER_TEXT.fullmatch(word) is None:
        raise invalid("value_invalid")
    return int(word.partition(".")[0])


def parse_value(field: Mapping[str, Any], text: str, held: object = None) -> object | None:
    """The value of `text` for the field (module docstring); None clears it (also an archived field: only a new value is
    refused there; `;` alone clears a multiple choice); `held` is the task's current value (an archived option it holds
    may stay)."""
    parts = [part for part in text.split(MULTI_SEPARATOR) if part.strip()]
    if not text.strip() or (field["type"] == "multi" and not parts):
        return None
    if field.get("archived"):
        # the value the task holds already is no new value: it stays (a re-imported file), any other is refused
        if held is None:
            raise invalid("field_archived")
        try:
            again = parse_value({**field, "archived": False}, text, held)
        except PlatformError:
            raise invalid("field_archived") from None
        same = isinstance(again, list) and isinstance(held, list) and set(again) == set(held)
        if again != held and not same:
            raise invalid("field_archived")
        return held
    kind = field["type"]
    value: object
    if kind == "integer":
        value = integer_of(text)
    elif kind == "single":
        value = _choice(field, text, held)
    elif kind == "multi":
        value = list(dict.fromkeys(_choice(field, part, held) for part in parts))
    elif kind == "date":
        value = text.strip()
    elif kind == "bool":
        value = yes_no(text)
    else:
        value = text.strip()
    if not fits(field, value):
        raise invalid("value_invalid")
    return value


def display(field: Mapping[str, Any] | None, value: object) -> object:
    """The value as people read it: option labels for a choice, the value itself otherwise."""
    if field is None or field.get("type") not in CHOICES:
        return value
    labels = {option["id"]: option["label"] for option in field.get("options", [])}
    if isinstance(value, list):
        return [labels.get(item, item) if isinstance(item, str) else item for item in value]
    return labels.get(value, value) if isinstance(value, str) else value


def assignments(given: Iterable[str]) -> list[tuple[str, str]]:
    """`<name>=<value>` pairs of `--field` (split at the first `=`); `field_invalid` without one."""
    found = []
    for item in given:
        name, sep, value = item.partition("=")
        if not sep or not name.strip():
            raise invalid("field_invalid")
        found.append((name.strip(), value))
    return found


def assignment(
    fields: Sequence[Mapping[str, Any]], given: Iterable[str], held: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Field ID -> the new value of each `--field` assignment on the topic's fields (None clears; of one field named
    twice the last one counts); `held` the task's current values (an archived option it holds stays a choice)."""
    found: dict[str, Any] = {}
    for name, text in assignments(given):
        field = find_field(fields, name)
        found[field["id"]] = parse_value(field, text, (held or {}).get(field["id"]))
    return found


def applied(current: Mapping[str, Any], changes: Mapping[str, Any]) -> dict[str, Any]:
    """The full set of values `current` with `changes` (field ID -> new value, None removes it)."""
    values = dict(current)
    for key, value in changes.items():
        if value is None:
            values.pop(key, None)
        else:
            values[key] = value
    return values


def with_labels(current: Sequence[str], added: Iterable[str], removed: Iterable[str]) -> list[str]:
    """The label IDs after adding and removing (order kept, each once, at most `LABELS_MAX`)."""
    gone = set(removed)
    found = [label for label in dict.fromkeys([*current, *added]) if label not in gone]
    if len(found) > LABELS_MAX:
        raise invalid("labels_too_many")
    return found


def write(account: Account, place: tuple[str, str, str], values: Mapping[str, Any], labels: Sequence[str]) -> None:
    """A new `task.fields` with the full set for the task `place` = (org, wg, task)."""
    org, wg, task = place
    if len(values) > VALUES_MAX:
        raise invalid("values_too_many")
    body = {"values": dict(values), "labels": list(labels)}
    posted(account, seal(account, org, (WG, wg), VALUES_KIND, body, wg=wg, task=task))


def unique_values(fields: Sequence[Mapping[str, Any]], values: Mapping[str, Any]) -> dict[str, str]:
    """Field ID -> the folded text of every unique text field `values` sets."""
    return {
        field["id"]: folded(values[field["id"]])
        for field in fields
        if field.get("unique") and isinstance(values.get(field["id"]), str)
    }


def topic_tasks(account: Account, org: str, topic: str) -> list[tuple[str, dict[str, Any], Stored]]:
    """`(wg, task row, stored values)` of every task of the topic in the workgroups the user reads: the hub filter
    `topic`, paged to the end (no cut-off: a uniqueness check that stopped early would be wrong), the values read only
    for these tasks (`Values`; a task whose newest values are locked is kept with `locked`, so a uniqueness check
    refuses with `unique_unchecked` instead of passing over it)."""
    return [item for wg in _readable(account, org) for item in _topic_wg(account, org, wg, topic)]


def topic_scan(account: Account, org: str, topic: str) -> tuple[list[tuple[str, dict[str, Any], Stored]], bool]:
    """`topic_tasks` for "not unique" of the lists and views, which never fails on a read (as the web's scan): a
    workgroup whose list or values cannot be read is left out and makes the scan incomplete (the bool, false)."""
    found: list[tuple[str, dict[str, Any], Stored]] = []
    complete = True
    for wg in _readable(account, org):
        try:
            found += _topic_wg(account, org, wg, topic)
        except PlatformError as error:
            refusals.not_read("topic_tasks", error, wg_id=wg)
            complete = False
    return found, complete


def _readable(account: Account, org: str) -> list[str]:
    state = account.org_log(org).state
    return [wg for wg in sorted(state.workgroups) if state.can_read(account.user_id, WG, wg)]


def _topic_wg(account: Account, org: str, wg: str, topic: str) -> list[tuple[str, dict[str, Any], Stored]]:
    from agent_platform.sessions import wg_tasks  # noqa: PLC0415 - sessions imports tickets, which imports this

    rows = wg_tasks(account, wg, None, {"topic": topic}, pages=None)
    if not rows:
        return []
    stored = task_values(account, org, wg, [str(row.get("task_id")) for row in rows], bulk=True)
    return [(wg, row, stored[str(row.get("task_id"))]) for row in rows]


def taken(
    tasks: Iterable[tuple[str, Mapping[str, Any], Stored]],
    fields: Sequence[Mapping[str, Any]],
    place: tuple[str, Mapping[str, Any]],
) -> set[str]:
    """The unique fields whose text in `place` = (task, its values) another of `tasks` holds; `unique_unchecked` when
    another of them has values this user cannot open (it may hold the text, so the check cannot be made)."""
    task, values = place
    wanted = unique_values(fields, values)
    found: set[str] = set()
    for _wg, row, stored in tasks if wanted else ():
        if row.get("task_id") == task:
            continue
        if stored.locked:
            raise invalid("unique_unchecked")
        held = unique_values(fields, stored.values)
        found |= {field for field, text in wanted.items() if held.get(field) == text}
    return found


def check_unique(
    account: Account, org: str, topic: str, fields: Sequence[Mapping[str, Any]], place: tuple[str, Mapping[str, Any]]
) -> None:
    """Refuses (`unique_taken`) a unique text another task of the topic holds, and (`unique_unchecked`) any unique
    text while another task of the topic has values this user cannot open; `place` = (task, its new values)."""
    if unique_values(fields, place[1]) and taken(topic_tasks(account, org, topic), fields, place):
        raise invalid("unique_taken")


def duplicated(tasks: Iterable[tuple[str, Mapping[str, Any], Stored]], fields: Sequence[Mapping[str, Any]]) -> set[str]:
    """The tasks among `tasks` whose value of a unique field another of them holds too ("not unique")."""
    holders: dict[tuple[str, str], list[str]] = {}
    for _wg, row, stored in tasks:
        for field, text in unique_values(fields, stored.values).items():
            holders.setdefault((field, text), []).append(str(row.get("task_id")))
    return {task for found in holders.values() if len(found) > 1 for task in found}


# --- filters on custom field values (`view_field_filter`, and `--field` of the lists) ---

FILTER_RE = re.compile(r"(.+?)(>=|<=|=)(.*)", re.DOTALL)


def matches_rule(rule: Mapping[str, Any], value: object) -> bool:
    """Whether a value passes a filter on its field (every key of it): `min`/`max` (an integer), `from`/`to` (a date),
    `options` (any of them), `bool` (yes, no or empty), `text` (contained, any case); the lists' own `is` (equal, any
    case) and `absent` (no value)."""
    checks: list[bool] = []
    if "bool" in rule:
        checks.append(value is None if rule["bool"] == "empty" else value is (rule["bool"] == "yes"))
    if "min" in rule or "max" in rule:
        number = value if _integer(value) else None
        checks.append(number is not None and rule.get("min", number) <= number <= rule.get("max", number))
    if "from" in rule or "to" in rule:
        day = value if isinstance(value, str) and _date(value) is not None else None
        checks.append(day is not None and rule.get("from", day) <= day <= rule.get("to", day))
    if "options" in rule:
        held = {item for item in (value if isinstance(value, list) else [value]) if isinstance(item, str)}
        checks.append(bool(held & set(rule["options"])))
    if "text" in rule:
        checks.append(isinstance(value, str) and searched(rule["text"]) in searched(value))
    if "is" in rule:
        checks.append(isinstance(value, str) and folded(rule["is"]) == folded(value))
    if "absent" in rule:
        checks.append(value is None)
    return all(checks)


def field_named(fields: Sequence[Mapping[str, Any]], name: str) -> dict[str, Any]:
    """The one field named `name` (its ID or name, any case) among `fields`, which may come from several topics:
    `field_unknown`, or `field_ambiguous` when two of them share the name."""
    matches = [field for field in fields if field["id"] == name or folded(field["name"]) == folded(name)]
    if len(matches) > 1:
        raise invalid("field_ambiguous")
    if not matches:
        raise invalid("field_unknown")
    return dict(matches[0])


def list_rule(field: Mapping[str, Any], op: str, text: str) -> dict[str, Any]:
    """The filter of `--field "<name><op><value>"` of the lists: `=` an equal value (empty: no value), `>=`/`<=` a
    bound of an integer or date field."""
    kind = field["type"]
    if op != "=" and kind not in ("integer", "date"):
        raise invalid("field_filter_invalid")
    if not text.strip():
        if op != "=":
            raise invalid("field_filter_invalid")
        return {"absent": True}
    if kind == "integer":
        number = integer_of(text)
        return {"min": number} if op == ">=" else {"max": number} if op == "<=" else {"min": number, "max": number}
    if kind == "date":
        day = text.strip()
        if _date(day) is None:
            raise invalid("field_filter_invalid")
        return {"from": day} if op == ">=" else {"to": day} if op == "<=" else {"from": day, "to": day}
    if kind in CHOICES:
        return {"options": [find_option(field, text)["id"]]}
    if kind == "bool":
        flag = yes_no(text)
        if flag is None:
            raise invalid("field_filter_invalid")
        return {"bool": "yes" if flag else "no"}
    return {"is": text.strip()}


def list_rules(fields: Sequence[Mapping[str, Any]], given: Iterable[str]) -> dict[str, dict[str, Any]]:
    """Field ID -> filter of every `--field` of the lists (`list_rule`; the same field twice: both bounds)."""
    found: dict[str, dict[str, Any]] = {}
    for item in given:
        parsed = FILTER_RE.fullmatch(item)
        if parsed is None or not parsed.group(1).strip():
            raise invalid("field_filter_invalid")
        field = field_named(fields, parsed.group(1).strip())
        found.setdefault(field["id"], {}).update(list_rule(field, parsed.group(2), parsed.group(3)))
    return found


def view(
    defined: Mapping[str, list[dict[str, Any]]],
    topic: str | None,
    stored: Stored,
    not_unique: Iterable[str] | None = (),
) -> list[dict[str, Any]]:
    """The fields of a task for `task show`: every field of its topic (archived ones only with a value) with its value,
    then the values of fields of another topic (`other_topic`); `fits` false for a value that no longer fits,
    `not_unique` true for a unique field whose text another task of the topic holds too (`not_unique` None: it could
    not be checked, null for each unique field)."""
    doubled = set(not_unique or ())
    if stored.locked:
        return [{"field_id": None, "name": None, "value": LOCKED, "locked": True}]
    own = defined.get(topic, []) if topic is not None else []
    every = {field["id"]: field for fields in defined.values() for field in fields}
    shown: list[dict[str, Any]] = []

    def entry(field_id: str, field: Mapping[str, Any] | None, other: bool) -> dict[str, Any]:
        value = stored.values.get(field_id)
        return {
            "field_id": field_id,
            "name": None if field is None else field["name"],
            "type": None if field is None else field["type"],
            "value": None if value is None else display(field, value),
            "fits": value is None or (field is not None and fits(field, value)),
            "archived": bool(field and field.get("archived")),
            "other_topic": other,
            "not_unique": None if not_unique is None and field and field.get("unique") else field_id in doubled,
        }

    for field in own:
        if not field.get("archived") or field["id"] in stored.values:
            shown.append(entry(field["id"], field, False))
    own_ids = {field["id"] for field in own}
    for field_id in stored.values:
        if field_id not in own_ids:
            shown.append(entry(field_id, every.get(field_id), True))
    return shown


# --- commands ---


def _list(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return field_list(account, args.org, args.topic)


def _add(account: Account, args: Any, context: Context) -> dict[str, Any]:
    spec = FieldSpec(
        name=args.name,
        type=args.type,
        min=new_bound(args.min),
        max=new_bound(args.max),
        options=tuple(args.option or ()),
        unique=args.unique,
    )
    return field_add(account, args.org, args.topic, spec)


def _edit(account: Account, args: Any, context: Context) -> dict[str, Any]:
    change = FieldChange(
        name=args.name,
        min=args.min,
        max=args.max,
        add_options=tuple(args.add_option or ()),
        rename_options=tuple(args.rename_option or ()),
        archive_options=tuple(args.archive_option or ()),
        unarchive_options=tuple(args.unarchive_option or ()),
        archived=True if args.archive else False if args.unarchive else None,
        unique=True if args.unique else False if args.not_unique else None,
    )
    return field_edit(account, args.org, args.topic, args.field, change)


def register(tree: Tree) -> None:
    topics = tree.group("topic", "topics of captured tasks")
    group = tree.group("field", "custom fields of a topic (ADR-455)", topics)
    sub = tree.command(
        group,
        "list",
        Account.reading(_list),
        "the custom fields of a topic with their types, bounds and options (archived ones marked)",
        example="agent-platform topic field list --org <org_id> --topic <topic_id>",
        words="felder eigene feld thema spalten definition custom fields columns jira definitions",
        then="agent-platform task edit --task <task_id> --field <name>=<value>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--topic", required=True, help="a topic ID (`topic list`)")
    sub = tree.command(
        group,
        "add",
        Account.reading(_add),
        "a new custom field of a topic: integer, single or multi choice, text (optionally unique), date or yes/no",
        writes=True,
        example='agent-platform topic field add --org <org_id> --topic <topic_id> --name "Severity" --type integer'
        " --min 1 --max 10",
        words="feld anlegen hinzufügen spalte eindeutig auswahl zahl datum ja nein add field column unique choice",
        then="agent-platform task edit --task <task_id> --field <name>=<value>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--topic", required=True, help="a topic ID (`topic list`)")
    sub.add_argument("--name", required=True, help="one line, at most 60 characters, unique in the topic")
    sub.add_argument("--type", required=True, choices=TYPES)
    sub.add_argument("--min", help="integer: the smallest value")
    sub.add_argument("--max", help="integer: the largest value")
    sub.add_argument("--option", action="append", help="single/multi: an option's label (repeatable)")
    sub.add_argument("--unique", action="store_true", help="text: no two tasks of the topic hold the same value")
    sub = tree.command(
        group,
        "edit",
        Account.reading(_edit),
        "change a custom field: rename it, change its bounds, add, rename or archive options, archive it",
        writes=True,
        example='agent-platform topic field edit --org <org_id> --topic <topic_id> --field "Phase" --add-option Review',
        words="feld ändern umbenennen archivieren option edit rename archive field option bounds",
        then="agent-platform topic field list --org <org_id> --topic <topic_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--topic", required=True, help="a topic ID (`topic list`)")
    sub.add_argument("--field", required=True, help="the field's ID or name")
    sub.add_argument("--name", help="a new name")
    sub.add_argument("--min", help="integer: a new smallest value ('' removes it)")
    sub.add_argument("--max", help="integer: a new largest value ('' removes it)")
    sub.add_argument("--add-option", action="append", metavar="LABEL", help="a new option (repeatable)")
    sub.add_argument(
        "--rename-option", action="append", metavar="ID=LABEL", help="an option's new label (ID or label, repeatable)"
    )
    sub.add_argument("--archive-option", action="append", metavar="OPTION", help="archive an option (ID or label)")
    sub.add_argument("--unarchive-option", action="append", metavar="OPTION", help="offer an archived option again")
    state = sub.add_mutually_exclusive_group()
    state.add_argument("--archive", action="store_true", help="archive the field (its values stay)")
    state.add_argument("--unarchive", action="store_true", help="offer the archived field again")
    unique = sub.add_mutually_exclusive_group()
    unique.add_argument(
        "--unique", action="store_true", help="a text field whose value no two tasks of the topic share"
    )
    unique.add_argument("--not-unique", action="store_true", help="a text field whose value tasks may share again")
