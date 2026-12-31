"""The closed catalogs of a rule (ADR-906 section 8; work package WM-14): its trigger, its condition and its actions,
in codes and IDs, and the three rules the order names, ready to save (`TEMPLATES`).

A rule as a request and an answer carry it (`contracts/api/objects.json`, `automation_rule_spec`):

    {"topic_id": <topic> | null,
     "trigger": {"kind": <trigger>[, "field": <task field>]},
     "condition": {["where": <query node>][, "actor": "person" | "nobody" | <user>]},
     "actions": [<action>, ...],
     "enabled": true | false}

**Triggers** (`TRIGGERS`), each read from the audit row the change wrote (`agent_hub.automation.engine`):

- `task_created` - a task was created (`task.create`);
- `status_changed` - its status changed: its category or its own status (`task.fields` naming `status` or
  `status_id`, not a move under the container rule), or it was closed (`task.close`);
- `field_changed` with `field` - a field of the registry of task fields changed (`task.fields` naming it;
  `trigger_fields`);
- `children_done` - the last open child of a task was completed: the task's direct children are all in a category
  `completed`;
- `pull_opened` - a session of the task opened a pull request (`session.pr_linked`);
- `pull_merged` - a pull request of the task was merged (`pr.outcome` `merged`);
- `due_reached` - the task's due day was reached (the UTC day, invariant 15; the row of `hub.task_due_day` the
  job `dates.due` recorded with its audit row `task.due`).

**The condition** is the hub part of a query (`agent_hub.tasks.query`, a `query_node` as `where`), judged on the task
of the run, and the actor of the trigger. A rule has no reader: a function that resolves against a reader
(`QueryFunction.reader`) is refused, and so is everything that names a task - a field of kind `task`, a function with
an argument of kind `task`, and the fields whose values are tasks (`TASK_VALUED`: `parent`, `epic`, and the numbers
of a handle or a key) except asked for a missing value (`empty`, `not_empty`), which names none (invariant 4).
`actor` asks who caused the change: `person` (a person did, or their agent with full access), `nobody` (the hub, a
session or its agent, a device or a rule did) or one person by ID.

**Actions** (`ACTIONS`), 1 to `ACTIONS_MAX` per rule, run in their order:

- `{"kind": "status", "status": <category>}` or `{"kind": "status", "status_id": <status>}` - move the task through
  its workflow (a status that the topic's workflow does not have skips the run);
- `{"kind": "assign", "to": <user> | "actor" | "nobody"}` - assign it (`actor`: the person of the trigger; nothing
  when no person caused it);
- `{"kind": "field", "field": <field>, "value": <value>}` - set one field of `SET_FIELDS`, the value in the form of
  `PUT /v1/tasks/{task}/fields`;
- `{"kind": "watch", "who": <user> | "actor"}` - add a watcher;
- `{"kind": "notify", "to": "assignee" | "reporter" | "watchers" | "actor" | <user>}` - tell them
  (`automation.notice`);
- `{"kind": "offer"}` - offer to start an agent (`task.agent_offer`): the hub starts nothing.

Every refusal is `400 request_invalid` with the pointer of its place.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast
from uuid import UUID

from agent_hub.errors import HubError
from agent_hub.tasks import fields, query

TASK_CREATED, STATUS_CHANGED, FIELD_CHANGED, CHILDREN_DONE = (
    "task_created",
    "status_changed",
    "field_changed",
    "children_done",
)
PULL_OPENED, PULL_MERGED, DUE_REACHED = "pull_opened", "pull_merged", "due_reached"
TRIGGERS = (TASK_CREATED, STATUS_CHANGED, FIELD_CHANGED, CHILDREN_DONE, PULL_OPENED, PULL_MERGED, DUE_REACHED)
STATUS, ASSIGN, FIELD, WATCH, NOTIFY, OFFER = "status", "assign", "field", "watch", "notify", "offer"
ACTIONS = (STATUS, ASSIGN, FIELD, WATCH, NOTIFY, OFFER)
ACTIONS_MAX = 10
"""The actions of one rule at most."""
PERSON, NOBODY, ACTOR = "person", "nobody", "actor"
NOTIFY_TO = ("assignee", "reporter", "watchers", ACTOR)
SET_FIELDS = (
    "urgency",
    "topic_id",
    "resolution_id",
    "sprint_id",
    "points",
    "start_date",
    "due_date",
    "estimate_seconds",
    "remaining_seconds",
)
"""The fields an action `field` sets: values of a task that name no task (the person is `assign`, the status
`status`; a parent, a type and the rank are left to people)."""
UNTRIGGERED = frozenset({"rank"})
"""Task fields no trigger names: the rank is hub-internal (ADR-906 section 3)."""
TASK_VALUED = frozenset({"parent", "epic", "number", "key"})
"""Query fields whose values name a task: a rule asks them only for a missing value."""
WHERE_MAX = query.MAX_TEXT
"""The JSON text of a condition's `where` at most, as a query's."""


def _invalid(pointer: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [pointer]})


def trigger_fields() -> list[str]:
    """The fields a trigger `field_changed` names: the registered task fields but the rank, sorted."""
    return sorted(name for name in fields.registered() if name not in UNTRIGGERED)


@dataclass(frozen=True)
class Spec:
    """A checked rule: its trigger, the field of `field_changed`, its condition and its actions as they are stored."""

    trigger: str
    field: str | None
    condition: dict[str, Any]
    actions: list[dict[str, Any]]


def _uuid(raw: object, pointer: str) -> UUID:
    try:
        found = UUID(raw) if isinstance(raw, str) else None
    except ValueError:
        found = None
    if found is None or str(found) != raw:
        raise _invalid(pointer)
    return found


def _object(
    raw: object, pointer: str, required: frozenset[str], optional: frozenset[str] = frozenset()
) -> dict[str, Any]:
    if not isinstance(raw, dict) or not required <= set(raw) <= required | optional:
        raise _invalid(pointer)
    return raw


def _trigger(raw: object) -> tuple[str, str | None]:
    given = _object(raw, "/trigger", frozenset({"kind"}), frozenset({"field"}))
    kind = given["kind"]
    if not isinstance(kind, str) or kind not in TRIGGERS:
        raise _invalid("/trigger/kind")
    if (kind == FIELD_CHANGED) != ("field" in given):
        raise _invalid("/trigger")
    if kind != FIELD_CHANGED:
        return kind, None
    field = given["field"]
    if not isinstance(field, str) or field not in trigger_fields():
        raise _invalid("/trigger/field")
    return kind, field


def _names_task(leaf: query.Leaf) -> bool:
    """A clause that names a task: over a field of kind `task`, or over a field whose values are tasks other than for
    a missing value."""
    return leaf.field.kind == query.TASK or (leaf.name in TASK_VALUED and leaf.op not in (query.EMPTY, query.NOT_EMPTY))


def _calls_task(call: query.Call) -> bool:
    return query.TASK in call.function.args or call.function.result == query.TASK


def _where(raw: object) -> query.Query:
    """The `where` of a condition: a query node the hub evaluates, without a reader and without a task."""
    try:
        text = json.dumps({"where": raw}, ensure_ascii=True, allow_nan=False)
    except (ValueError, TypeError, RecursionError):
        raise _invalid("/condition/where") from None
    if len(text) > WHERE_MAX:
        raise _invalid("/condition/where")
    parsed = query.parse(text, "/condition")
    if parsed.reads_reader:
        raise _invalid("/condition/where")
    leaves = query._leaves(parsed.where) if parsed.where is not None else []
    # a function of tasks stands only on a field of tasks, so the second test guards a function a later package adds
    if any(_names_task(leaf) for leaf in leaves) or any(_calls_task(call) for call in query._calls(parsed.where)):
        raise _invalid("/condition/where")
    return parsed


def _condition(raw: object) -> dict[str, Any]:
    given = _object(raw, "/condition", frozenset(), frozenset({"where", "actor"}))
    kept: dict[str, Any] = {}
    if "where" in given:
        _where(given["where"])
        kept["where"] = given["where"]
    if "actor" in given:
        actor = given["actor"]
        if actor not in (PERSON, NOBODY):
            _uuid(actor, "/condition/actor")
        kept["actor"] = actor
    return kept


def _person(raw: object, pointer: str, *words: str) -> str:
    if isinstance(raw, str) and raw in words:
        return raw
    return str(_uuid(raw, pointer))


def _status(raw: dict[str, Any], pointer: str) -> dict[str, Any]:
    if set(raw) == {"kind", "status"}:
        return {"kind": STATUS, "status": fields.check_code(raw["status"], fields.STATUSES, f"{pointer}/status")}
    given = _object(raw, pointer, frozenset({"kind", "status_id"}))
    return {"kind": STATUS, "status_id": str(_uuid(given["status_id"], f"{pointer}/status_id"))}


def _field(raw: dict[str, Any], pointer: str) -> dict[str, Any]:
    given = _object(raw, pointer, frozenset({"kind", "field", "value"}))
    name = given["field"]
    if not isinstance(name, str) or name not in SET_FIELDS or name not in fields.registered():
        raise _invalid(f"{pointer}/field")
    entry = fields.registered()[name]
    value = given["value"]
    if value is not None and type(value) not in entry.types:
        raise _invalid(f"{pointer}/value")
    entry.parse(value, f"{pointer}/value")
    return {"kind": FIELD, "field": name, "value": value}


def _named(key: str, *words: str) -> Any:
    """The check of an action of one person (`key`): an ID or one of `words`."""

    def check(raw: dict[str, Any], pointer: str) -> dict[str, Any]:
        given = _object(raw, pointer, frozenset({"kind", key}))
        return {"kind": given["kind"], key: _person(given[key], f"{pointer}/{key}", *words)}

    return check


def _offer(raw: dict[str, Any], pointer: str) -> dict[str, Any]:
    _object(raw, pointer, frozenset({"kind"}))
    return {"kind": OFFER}


_ACTION_CHECKS = {
    STATUS: _status,
    ASSIGN: _named("to", ACTOR, NOBODY),
    FIELD: _field,
    WATCH: _named("who", ACTOR),
    NOTIFY: _named("to", *NOTIFY_TO),
    OFFER: _offer,
}


def _action(raw: object, pointer: str) -> dict[str, Any]:
    if not isinstance(raw, dict) or not isinstance(raw.get("kind"), str) or raw["kind"] not in ACTIONS:
        raise _invalid(pointer)
    return cast(dict[str, Any], _ACTION_CHECKS[raw["kind"]](raw, pointer))


def parse(body: Mapping[str, Any]) -> Spec:
    """The rule of a request body (module docstring), every refusal with its pointer."""
    trigger, field = _trigger(body.get("trigger"))
    condition = _condition(body.get("condition", {}))
    actions = body.get("actions")
    if not isinstance(actions, list) or not 1 <= len(actions) <= ACTIONS_MAX:
        raise _invalid("/actions")
    checked = [_action(item, f"/actions/{index}") for index, item in enumerate(actions)]
    seen: set[str] = set()
    for index, action in enumerate(checked):
        # an action twice is the same action done twice: refused, so a rule's work is bounded by its distinct actions
        text = json.dumps(action, sort_keys=True)
        if text in seen:
            raise _invalid(f"/actions/{index}")
        seen.add(text)
    return Spec(trigger, field, condition, checked)


def where_of(condition: Mapping[str, Any]) -> query.Query | None:
    """The parsed `where` of a stored condition, None without one."""
    if "where" not in condition:
        return None
    return _where(condition["where"])


def people(spec: Spec) -> list[tuple[str, UUID]]:
    """The people a rule names by ID, with the pointer of each: the actor of its condition and the people of its
    actions (each is checked as an active member of the organization when the rule is saved)."""
    named: list[tuple[str, UUID]] = []
    actor = spec.condition.get("actor")
    if actor not in (None, PERSON, NOBODY):
        named.append(("/condition/actor", UUID(str(actor))))
    for index, action in enumerate(spec.actions):
        for key in ("to", "who"):
            value = action.get(key)
            if isinstance(value, str) and value not in (ACTOR, NOBODY, *NOTIFY_TO):
                named.append((f"/actions/{index}/{key}", UUID(value)))
    return named


TEMPLATES = (
    {
        "template": "children_done_parent_done",
        "rule": {
            "topic_id": None,
            "trigger": {"kind": CHILDREN_DONE},
            "condition": {},
            "actions": [{"kind": STATUS, "status": fields.COMPLETED}],
            "enabled": True,
        },
    },
    {
        "template": "pull_merged_task_done",
        "rule": {
            "topic_id": None,
            "trigger": {"kind": PULL_MERGED},
            "condition": {},
            "actions": [{"kind": STATUS, "status": fields.COMPLETED}],
            "enabled": True,
        },
    },
    {
        "template": "in_progress_without_agent_offer",
        "rule": {
            "topic_id": None,
            "trigger": {"kind": STATUS_CHANGED},
            "condition": {
                "where": {
                    "and": [
                        {"field": "status", "op": "=", "value": fields.IN_PROGRESS},
                        {"field": "state", "op": "in", "values": ["idle", "failed"]},
                    ]
                }
            },
            "actions": [{"kind": OFFER}],
            "enabled": True,
        },
    },
)
"""The three rules the order names, ready to save (ADR-906 section 8): all sub-tasks done moves the parent to done, a
merged pull request moves its task to done, a task in progress without an agent (no session works on it: `idle` or
`failed`) gets the offer."""


def described() -> dict[str, Any]:
    """The catalogs as `GET /v1/orgs/{org}/rule-catalog` answers them."""
    return {
        "triggers": list(TRIGGERS),
        "trigger_fields": trigger_fields(),
        "actions": list(ACTIONS),
        "set_fields": [name for name in SET_FIELDS if name in fields.registered()],
        "notify_to": list(NOTIFY_TO),
        "actor": [PERSON, NOBODY],
        "actions_max": ACTIONS_MAX,
        "templates": [dict(item) for item in TEMPLATES],
    }
