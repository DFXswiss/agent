"""Groups of the task lists in the agent tool (ADR-455 section 5a; twin of the web's grouped dashboard): `--group-by` of
`task list` and `task overview`, and the `group_by`/`collapsed` of a saved view.

- **What groups**: `topic`, `labels` (`label` on the command line; a task with several labels is in each of their
  groups), `status`, `urgency`, `assignee` (the person), or `field:<field>` - a single choice field of the topic the
  list filters by (`--topic`; its name or ID; anything else is `invalid_argument`, reason `group_invalid`).
- **The answer**: `groups: [{key, name, count, rows}]`. Status and urgency groups come in code order (todo, inProgress,
  completed; urgent, high, normal, low), topic, label, person and option groups by name; the group without a value
  (`key` `none`: "No topic", "No label", "No person", "No value") comes after them, and the rows whose labels and
  values this user cannot open (`key` `locked`, "Locked", as the web's group of locked rows) last. Inside a group the
  rows keep the list's order. Every other key is a code, a UUID or `none` (`view_group_key`), so a view's `collapsed`
  names groups the same way; `locked` is never stored there (`checked_collapsed`), so that group always opens
  expanded.
- Labels and field values come from the opened `task.fields` of the rows (`customfields.Values`, read only for them).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from agent_platform import customfields, labels, tickets
from agent_platform.account import Account
from agent_platform.customfields import folded, invalid
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import is_uuid7

KINDS = ("topic", "labels", "status", "urgency", "assignee")
FIELD = "field:"
NONE = "none"
LOCKED, LOCKED_NAME = "locked", "Locked"
"""The group of the rows whose `task.fields` this user cannot open (labels and field values), as the web."""
NO_VALUE = {
    "topic": "No topic",
    "labels": "No label",
    "assignee": "No person",
    "field": "No value",
}
ORDER = {"status": tickets.STATUSES, "urgency": tuple(reversed(tickets.URGENCIES))}
COLLAPSED_MAX = 200


@dataclass(frozen=True)
class Grouping:
    """What the rows are grouped by: one of `KINDS` or `field` (with its definition)."""

    kind: str
    field: Mapping[str, Any] | None = None

    def stored(self) -> str:
        """The `view_group_by` of the view's body."""
        return self.kind if self.field is None else f"{FIELD}{self.field['id']}"


def grouping(account: Account, orgs: Iterable[str], text: str | None, topic: str | None) -> Grouping | None:
    """The grouping of `--group-by` (or a view's `group_by`): `label` is `labels`; `field:<name or ID>` is a single
    choice field of `topic` in one of `orgs` (module docstring)."""
    if text is None:
        return None
    kind = "labels" if text == "label" else text
    if kind in KINDS:
        return Grouping(kind)
    if not kind.startswith(FIELD) or not is_uuid7(topic):
        raise invalid("group_invalid")
    name = kind.removeprefix(FIELD)
    for org in dict.fromkeys(orgs):
        fields = customfields.definitions(account, org, topic).get(str(topic), [])
        found = [field for field in fields if field["id"] == name or folded(field["name"]) == folded(name)]
        if found and found[0]["type"] == "single":
            return Grouping("field", found[0])
    raise invalid("group_invalid")


def fitting(account: Account, orgs: Iterable[str], text: str | None, topic: str | None) -> Grouping | None:
    """The stored grouping of a view as it is applied: one that no longer fits (a field removed or of another type,
    the topic filter gone) is ignored, as the web does, instead of failing the view."""
    try:
        return grouping(account, orgs, text, topic)
    except PlatformError as error:
        if error.fields.get("reason") != "group_invalid":
            raise
        return None


def checked_collapsed(keys: Sequence[str]) -> list[str]:
    """The `collapsed` keys of a view: codes, UUIDs or `none`, each once, at most `COLLAPSED_MAX`."""
    codes = (*tickets.STATUSES, *tickets.URGENCIES, NONE)
    found = list(dict.fromkeys(keys))
    if len(found) > COLLAPSED_MAX or not all(key in codes or is_uuid7(key) for key in found):
        raise invalid("collapsed_invalid")
    return found


Keys = Callable[[Mapping[str, Any]], list[tuple[str, str]]]


def _keys(account: Account, rows: Sequence[Mapping[str, Any]], how: Grouping) -> Keys:
    """The `(key, name)` pairs of a row's groups (empty: the group without a value)."""
    if how.kind in ORDER:
        return lambda row: [(str(row.get(how.kind)), str(row.get(how.kind)))]
    if how.kind == "topic":
        return _topic
    orgs = {str(row.get("org_id")) for row in rows}
    if how.kind == "assignee":
        people = {org: tickets.person_names(account, org) for org in orgs}

        def person(row: Mapping[str, Any]) -> list[tuple[str, str]]:
            user = row.get("assignee_id")
            return [(str(user), people[str(row.get("org_id"))].get(str(user), str(user)))] if user else []

        return person
    stored = _stored(account, rows)
    if how.kind == "labels":
        names = {org: labels.labels(account, org) for org in orgs}

        def labelled(row: Mapping[str, Any]) -> list[tuple[str, str]]:
            held = stored[_id(row)]
            if held.locked:
                return [(LOCKED, LOCKED_NAME)]
            named = labels.named(names[str(row.get("org_id"))], held.labels)
            return [(item["label_id"], item["name"] or item["label_id"]) for item in named]

        return labelled
    field = dict(how.field or {})

    def option(row: Mapping[str, Any]) -> list[tuple[str, str]]:
        held = stored[_id(row)]
        if held.locked:
            return [(LOCKED, LOCKED_NAME)]
        value = held.values.get(field["id"])
        return [(str(value), str(customfields.display(field, value)))] if isinstance(value, str) else []

    return option


def _topic(row: Mapping[str, Any]) -> list[tuple[str, str]]:
    topic = row.get("topic_id")
    return [(str(topic), str(row.get("topic") or topic))] if topic else []


def _id(row: Mapping[str, Any]) -> str:
    return str(row.get("task_id"))


def _stored(account: Account, rows: Sequence[Mapping[str, Any]]) -> dict[str, customfields.Stored]:
    """The opened `task.fields` of the rows (`labels`, `values` of a row already carry them: a view's rows)."""
    found: dict[str, customfields.Stored] = {}
    places: dict[tuple[str, str], list[str]] = {}
    for row in rows:
        if "labels" in row and "values" in row:
            locked = row.get("fields_locked") is True
            found[_id(row)] = customfields.Stored(dict(row["values"]), list(row["labels"]), locked=locked)
        else:
            places.setdefault((str(row.get("org_id")), str(row.get("wg_id"))), []).append(_id(row))
    for (org, wg), tasks in places.items():
        found.update(customfields.task_values(account, org, wg, tasks, bulk=True))
    return found


def groups(account: Account, rows: Sequence[Mapping[str, Any]], how: Grouping) -> list[dict[str, Any]]:
    """The rows in their groups (module docstring); `rows` in the list's order."""
    keys_of = _keys(account, rows, how)
    found: dict[str, dict[str, Any]] = {}
    for row in rows:
        for key, name in keys_of(row) or [(NONE, NO_VALUE[how.kind])]:
            found.setdefault(key, {"key": key, "name": name, "rows": []})["rows"].append(row)
    order = ORDER.get(how.kind)

    def rank(group: dict[str, Any]) -> tuple[Any, ...]:
        if order is not None:
            return (order.index(group["key"]) if group["key"] in order else len(order), group["key"])
        return (group["key"] in (NONE, LOCKED), group["key"] == LOCKED, folded(group["name"]), group["key"])

    return [{**group, "count": len(group["rows"])} for group in sorted(found.values(), key=rank)]


def grouped(account: Account, result: dict[str, Any], how: Grouping | None, rows_key: str = "tasks") -> dict[str, Any]:
    """`result` with its `groups` when the list is grouped (unchanged otherwise)."""
    if how is None:
        return result
    return {**result, "group_by": how.stored(), "groups": groups(account, result[rows_key], how)}
