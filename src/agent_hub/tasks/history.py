"""The history of a task, one page newest first (`GET /v1/tasks/{task}/history`, contracts/changes/LISTS-HUB-PARTS.md).

An entry is one stored record of a change, of one of two sources the client used to join itself:

- **audit** (`a<seq>`): an audit row of the task with one of the actions `ACTIONS`; a `task.fields` row only when it
  names one of `FIELDS`. `row` is the row as `GET /v1/orgs/{org}/audit` answers it, `old` the values before it. A
  `task.link` or `task.unlink` row stands only for who reads the other task, as `GET /v1/tasks/{task}/links` lists the
  links: the rows of every other one, a deleted task included, are neither listed nor counted (`_hidden`).
- **event** (`e<scope_seq>`): a stored event of the kinds `KINDS`, which the hub cannot open. `previous` is the event of
  the same kind before it, null for the first: the client opens both and names what changed.

**Order.** By time, then the event before the audit row, then the number, all descending. The cursor names the place of
the last entry; a new entry never moves another. A page has at most `limit` entries and at most `PAGE_BYTES` stored
bytes of events beyond its first entry, so it may end early; `next_before` then goes on behind it.

**Total.** Both sources are counted from the partial indexes `audit_task_history` and `event_task_history`, whose
conditions are exactly these, up to `TOTAL_MAX` + 1, which says "more than `TOTAL_MAX`"; the hidden link rows are taken
off, and the audit rows are counted that much further for it.

**Old values.** The audit row of a change names only the new value, so `old` is what the rows before it (by `seq`) last
said, by the rules of the reports' projection (`agent_hub.reports.projection.changed`): `task.create` starts a captured
task as `todo` and every other one as `inProgress`, `task.close` completes it, and a change of the category or the topic
that names no `status_id` leaves the task in the default status of its category (null). `old` holds the fields the row
changes, `status` and `status_id` both when it changes one of them; a `status_id` the row only repeats (`status_kept`)
is no change. A row that names the status it left (`from_status_id`) is believed. The `task.fields` row a close writes
right after `task.close` says `completed` again: its old status is `completed`, the change stands in the close. A field
no earlier row names is absent: an older hub did not record it. At most `OLDER_MAX` rows before the page are read for
it, so a value set further back is absent as well.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit import query as audit
from agent_hub.crypto.encoding import format_time
from agent_hub.events import paging
from agent_hub.events.read import stored_json
from agent_hub.events.totals import TOTAL_MAX
from agent_hub.orgs import rights

Connection = psycopg.Connection[Any]
KINDS = ("task.meta", "task.fields")
ACTIONS = ("task.create", "task.close", "task.fields", "task.link", "task.unlink")
STATUS, STATUS_ID, URGENCY, ASSIGNEE, TOPIC = FIELDS = ("status", "status_id", "urgency", "assignee_id", "topic_id")
PAGE_BYTES = 1024 * 1024
OLDER_FIRST, OLDER_MAX = 100, 2000
"""The rows before the page that are read for the old values: most values changed lately, so the second read is rare."""
SKEW = timedelta(minutes=1)
"""How much later than a row a row before it (by `seq`) may be timed: a request takes its time before it waits for the
task's lock."""
_KEY = re.compile(r"([ae])([1-9][0-9]{0,15})")
_NUMBER_MAX = 10**16

_ROW = (
    "a.task_id = %(task)s AND (a.action IN ('task.create', 'task.close', 'task.link', 'task.unlink')"
    " OR (a.action = 'task.fields' AND (a.detail -> 'status' IS NOT NULL OR a.detail -> 'status_id' IS NOT NULL"
    " OR a.detail -> 'urgency' IS NOT NULL OR a.detail -> 'assignee_id' IS NOT NULL"
    " OR a.detail -> 'topic_id' IS NOT NULL)))"
)
"""The condition of the index `audit_task_history`: a field changed to none is there with the value null of JSON."""
_EVENT = "e.task_id = %(task)s AND e.scope_id = %(scope)s AND e.kind IN ('task.meta', 'task.fields')"
_TOTAL = (
    f"SELECT (SELECT count(*) FROM (SELECT 1 FROM hub.audit a WHERE {_ROW} LIMIT %(audit_bound)s) c)"
    f" + (SELECT count(*) FROM (SELECT 1 FROM hub.event e WHERE {_EVENT} LIMIT %(bound)s) c)"
)
_AUDIT_PAGE = (
    f"SELECT {audit.COLUMNS} FROM hub.audit a WHERE {_ROW} AND (a.at, a.seq) < (%(at)s, %(audit_below)s)"
    " AND coalesce(a.detail ->> 'other_task_id', '') <> ALL(%(hidden)s::text[])"
    " ORDER BY a.at DESC, a.seq DESC LIMIT %(limit)s"
)
_LINKED = (
    "SELECT a.detail ->> 'other_task_id', t.wg_id, count(*) FROM hub.audit a"
    " LEFT JOIN hub.task t ON t.id = (a.detail ->> 'other_task_id')::uuid"
    " WHERE a.task_id = %(task)s AND a.action IN ('task.link', 'task.unlink') GROUP BY 1, 2"
)
"""The other tasks the link rows of the task name, each with its workgroup (null when it is gone) and its rows."""
_BYTES = "{0}.size + octet_length({0}.header_text) + 64"
_EVENT_PAGE = (
    f"SELECT e.received_at, e.scope_seq, {_BYTES.format('e')} AS bytes, p.scope_seq, coalesce(p.bytes, 0)"
    f" FROM (SELECT e.received_at, e.scope_seq, e.kind, e.size, e.header_text FROM hub.event e WHERE {_EVENT}"
    " AND (e.received_at, e.scope_seq) < (%(at)s, %(event_below)s)"
    " ORDER BY e.received_at DESC, e.scope_seq DESC LIMIT %(limit)s) e"
    f" LEFT JOIN LATERAL (SELECT q.scope_seq, {_BYTES.format('q')} AS bytes FROM hub.event q"
    " WHERE q.task_id = %(task)s AND q.scope_id = %(scope)s AND q.kind = e.kind AND q.scope_seq < e.scope_seq"
    " ORDER BY q.scope_seq DESC LIMIT 1) p ON true"
)
_EVENTS = (
    "SELECT scope_seq, received_at, header_text, ct, sig FROM hub.event"
    " WHERE scope_id = %(scope)s AND scope_seq = ANY(%(events)s)"
)
_AROUND = (
    f"(SELECT a.seq, a.action, a.detail, false FROM hub.audit a WHERE {_ROW} AND a.at > %(first)s AND a.at <= %(last)s"
    " ORDER BY a.at, a.seq LIMIT %(around)s)"
    f" UNION ALL (SELECT a.seq, a.action, a.detail, true FROM hub.audit a WHERE {_ROW} AND a.at <= %(first)s"
    " ORDER BY a.at DESC, a.seq DESC LIMIT %(older)s)"
)
"""The rows the old values of a page come from: those from the time of its oldest row on, and the ones before it."""

Place = tuple[datetime, int, int]
"""The place of an entry in the order: its time, its source (1 an event, 0 an audit row) and its number."""


def entry_key(text: str) -> tuple[int, int]:
    """The key of a cursor: the ID of an entry as its source and number."""
    found = _KEY.fullmatch(text)
    if found is None:
        raise ValueError("not an entry")
    return int(found[1] == "e"), int(found[2])


def named(detail: Mapping[str, Any]) -> list[str]:
    """The fields of `FIELDS` a `task.fields` row changes; the status the task kept through a move is no change."""
    return [name for name in FIELDS if name in detail and not (name == STATUS_ID and detail.get("status_kept") is True)]


def before(state: Mapping[str, Any], action: str, detail: Mapping[str, Any]) -> dict[str, Any]:
    """`old` of a row, given what the rows before it said (module docstring)."""
    if action == "task.close":
        return {STATUS: state[STATUS]} if STATUS in state else {}
    if action != "task.fields":
        return {}
    wanted = named(detail)
    if STATUS in wanted or STATUS_ID in wanted:
        wanted = [name for name in FIELDS if name in (STATUS, STATUS_ID) or name in wanted]
    old = {name: state[name] for name in wanted if name in state}
    if STATUS_ID in wanted and detail.get("from_status_id") is not None:
        old[STATUS_ID] = detail["from_status_id"]
    return old


def after(state: Mapping[str, Any], action: str, detail: Mapping[str, Any]) -> dict[str, Any]:
    """What is known of the task after a row: a field no row named yet is absent."""
    new = dict(state)
    if action == "task.create":
        new[STATUS], new[STATUS_ID] = "todo" if detail.get("captured") is True else "inProgress", None
        new.update({name: detail[name] for name in (URGENCY, ASSIGNEE, TOPIC) if name in detail})
    elif action == "task.close":
        new[STATUS], new[STATUS_ID] = "completed", None
    elif action == "task.fields":
        new.update({name: detail[name] for name in FIELDS if name in detail})
        if STATUS_ID not in detail and (STATUS in detail or TOPIC in detail):
            new[STATUS_ID] = None
    return new


def fold(rows: Iterable[tuple[int, str, Mapping[str, Any]]], wanted: set[int]) -> tuple[dict[int, Any], bool]:
    """`old` of each wanted row from the rows in the order of `seq`, and whether every value was found."""
    state: dict[str, Any] = {}
    found: dict[int, Any] = {}
    whole = True
    for seq, action, detail in rows:
        if seq in wanted:
            found[seq] = before(state, action, detail)
            expected = {STATUS} if action == "task.close" else set(named(detail)) if action == "task.fields" else set()
            whole = whole and expected <= set(found[seq])
        state = after(state, action, detail)
    return found, whole


def _old_values(connection: Connection, task: UUID, rows: Sequence[tuple[Any, ...]]) -> dict[int, dict[str, Any]]:
    """`old` of the listed audit rows (`audit.COLUMNS`) by their `seq`."""
    wanted = {int(row[0]) for row in rows}
    if not any(row[4] in ("task.fields", "task.close") for row in rows):
        return {seq: {} for seq in wanted}
    values = {"task": task, "first": min(row[1] for row in rows), "last": max(row[1] for row in rows) + SKEW}
    found: dict[int, dict[str, Any]] = {}
    for older in (OLDER_FIRST, OLDER_MAX):
        read = connection.execute(_AROUND, {**values, "around": OLDER_MAX, "older": older + 1}).fetchall()
        known = {int(row[0]): (int(row[0]), str(row[4]), row[13]) for row in rows}
        known.update({int(seq): (int(seq), str(action), detail) for seq, action, detail, _older in read})
        found, whole = fold((known[seq] for seq in sorted(known)), wanted)
        if whole or sum(1 for row in read if row[3]) <= older:
            break
    return found


def _hidden(connection: Connection, task: UUID, user: UUID) -> dict[str, int]:
    """The other tasks of the link rows that `user` does not read, each with the number of its rows."""
    linked = connection.execute(_LINKED, {"task": task}).fetchall()
    readable = {
        wg: rights.can(connection, user, rights.TASK_READ, wg_id=wg)
        for wg in {wg for _other, wg, _rows in linked if wg is not None}
    }
    return {other: int(rows) for other, wg, rows in linked if not readable.get(wg, False)}


def page(connection: Connection, task: UUID, scope: UUID, user: UUID, window: paging.Window) -> dict[str, Any]:
    """One page of the history of a task of the workgroup `scope` as `user`, who reads it, may see it (module
    docstring)."""
    hidden = _hidden(connection, task, user)
    unseen = sum(hidden.values())
    values: dict[str, Any] = {"task": task, "scope": scope, "hidden": list(hidden), "limit": window.limit + 1}
    values.update(bound=TOTAL_MAX + 1, audit_bound=TOTAL_MAX + 1 + unseen)
    # a statement without FROM always answers a row
    counted = cast(tuple[Any, ...], connection.execute(_TOTAL, values).fetchone())
    at: datetime | str = "infinity"
    audit_below = event_below = _NUMBER_MAX
    if window.before is not None:
        at, (source, number) = window.before
        audit_below, event_below = (_NUMBER_MAX, number) if source else (number, 0)
    values.update(at=at, audit_below=audit_below, event_below=event_below)
    rows = {(row[1], 0, int(row[0])): row for row in connection.execute(_AUDIT_PAGE, values).fetchall()}
    events = {(row[0], 1, int(row[1])): row for row in connection.execute(_EVENT_PAGE, values).fetchall()}
    places: list[Place] = sorted([*rows, *events], reverse=True)
    listed, more = paging.cut(places, window.limit)
    kept: list[Place] = []
    size = 0
    for place in listed:
        size += int(events[place][2]) + int(events[place][4]) if place[1] else 0
        if kept and size > PAGE_BYTES:
            more = True
            break
        kept.append(place)
    old = _old_values(connection, task, [rows[place] for place in kept if not place[1]])
    numbers = {int(number) for place in kept if place[1] for number in events[place][1:4:2] if number is not None}
    stored = {}
    if numbers:
        found = connection.execute(_EVENTS, {"scope": scope, "events": sorted(numbers)}).fetchall()
        stored = {int(row[0]): stored_json(row) for row in found}
    entries: list[dict[str, Any]] = []
    for place in kept:
        moment, source, number = place
        if source:
            previous = events[place][3]
            entries.append(
                {
                    "id": f"e{number}",
                    "at": format_time(moment),
                    "source": "event",
                    "event": stored[number],
                    "previous": None if previous is None else stored[int(previous)],
                }
            )
        else:
            row = audit.row(rows[place])
            entries.append(
                {"id": f"a{number}", "at": format_time(moment), "source": "audit", "row": row, "old": old[number]}
            )
    return {
        "entries": entries,
        "next_before": paging.encode_cursor(kept[-1][0], entries[-1]["id"]) if more else None,
        "total": min(int(counted[0]) - unseen, TOTAL_MAX + 1),
    }
