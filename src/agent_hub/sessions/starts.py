"""Who started whom (ADR-715; 03-api.md section 4.6): the start tree of the sessions of an organization in one read,
and the pins of a person (a pinned task is listed first).

- `starts` (`GET /v1/orgs/{org}/session-starts`, `org:member`): the tasks of the workgroups the caller reads (the rule
  of the situation view, `agent_hub.attention.read.readable_workgroups`) that have a session - the open ones, those
  closed within `DONE_WINDOW` (the 24 hours a finished task stays in the situation view's overview) and every task the
  caller pinned - pinned first (the newest pin first), then the newest activity first (`last_activity_at DESC, id
  DESC`, the list rule of CONTRIBUTING.md), at most `TASKS_MAX`; `more` counts the tasks the limit left out. With
  `task` only that task, whatever its state and age (the agent tool's view of one task; `404 not_found` for a task
  the caller cannot read, an unknown one, one of another organization and one without a session alike). Every task
  comes with its row (`task_row`, with the task's `attention` record as in the rows of a task list - `with_attention`,
  one read for the answer, null without a record; only listed tasks, so only of workgroups the caller reads), the
  caller's pin (`pinned_at`, null without one), its `creator` and its `group` on the page (`GROUP_OF_STATE` of the
  record's `work_state`, null without one), with `state_group` for a client that knows the states of ADR-4759
  (`STATE_GROUPS`); `creators` counts per creator (`creator_key`, the key of the clients'
  card) its listed tasks - distinct task IDs, never main sessions - and per group its tasks (`groups` and
  `state_groups`, null while a
  task of the creator has no group), null in a cut read (`more` or `sessions_cut`); `sessions` lists the sessions of
  the listed tasks oldest first (`created_at, id`) with what the tree needs and nothing else: ID, task, parent, model
  (with its name, `agent_hub.models.names`) and start time (`start_session`), at most `SESSIONS_MAX`,
  taken task by task in the order of the list, so a cut (`sessions_cut`) leaves out the sessions of the last tasks,
  never of the pinned or most active ones.
  `limit` lists fewer tasks (1 to `TASKS_MAX`, the default) and `before`, the `next_before` of the page before, the
  tasks after them in the same order; `next_before` is null on the last page and `total` the number of tasks of the
  whole list, the same on every page. `total` and `more`, the tasks after the page, are counted up to `COUNT_MAX`,
  which means that many or more. A page is a cut read: `creators` is null on every page but one that holds the whole
  list. `before` has no meaning beside `task` (`400 request_invalid`).
  `generated_at` is the time of the data. `totals` are the figures of the page's head, counted by the hub over every
  session of the listed tasks, the cut ones included (owner rule 2026-12-10: the client counts nothing): the number of
  sessions and per model (`model` null: none known; `model_label` its name) its number, most used first, then by
  model. An uncut read counts them from the sessions it took; only a cut read asks the database for them (one statement
  more).
- The creator of a task: a task a session captured with `person.request` or `task.capture`
  (`task.request_operation_id`, `agent_hub.tasks.requests`) was created by that session for the person it acts for,
  the task's owner - `kind` `user`, the owner's ID, and the asking session (`hub.operation.session_id`) as
  `session`. Every other task's
  creator is the author of its first `task.meta` a user or an agent wrote in the task's workgroup (by the hub's
  receipt order of that scope, `scope_seq`; `author_kind` `user` or `agent`, a device's is skipped - the rule of the
  clients' task owner): a person (`kind` `user`) or an agent account of a person (`kind` `agent`, a row of
  `hub.agent`); for an agent that is a main
  orchestrator bound to a session (`hub.agent.session_id`, ADR-082 section 9.6) `session` is that session. A session
  is named (`start_session`) only when the caller reads its workgroup, else `session` is null: a session the caller
  cannot read is never named, neither its ID nor its model. A task without either has no creator (null). The
  creators are looked up for the listed tasks only (after the limit).
- `pin` / `unpin` (`PUT` / `DELETE /v1/tasks/{task}/pin`, `task:read`): the caller's own pin of a task it reads
  (`404 not_found` otherwise), stored centrally (`hub.task_pin`, rule E-50: the same order in every browser and in the
  agent tool). The hub does not delete (E-66): an unpin sets the pin's `unpinned_at` and keeps the row, a later pin
  adds a new row; only open pins (`unpinned_at` null) count. A repeated pin keeps its time and a repeated unpin changes
  nothing (`unchanged`); each change writes one audit row on the task (`task.pin` / `task.unpin`, no detail).

Rows hold metadata only; the titles stay in the tasks' sealed `task.meta` events.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.attention.derive import (
    WORK_DONE,
    WORK_MERGE,
    WORK_NO_AGENT,
    WORK_PENDING,
    WORK_UNKNOWN,
    WORK_WAITING,
    WORK_WORKING,
)
from agent_hub.attention.read import DONE_WINDOW, readable_workgroups
from agent_hub.attention.store import with_attention
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import b64u_decode, b64u_encode, canonical, format_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.ids import uuid7
from agent_hub.device.tasks import CURSOR_MAX, EPOCH
from agent_hub.errors import HubError
from agent_hub.http.context import HubContext
from agent_hub.models.names import label_sql
from agent_hub.orgs import rights
from agent_hub.sessions import rows
from agent_hub.sessions.taskstate import Actor, audit
from agent_hub.tasks.links import readable_task

Connection = psycopg.Connection[Any]
TASKS_MAX = 200
"""The most tasks one answer lists (`contracts/api/session-starts.response.json`)."""
SESSIONS_MAX = 5000
"""The most sessions one answer lists (`contracts/api/session-starts.response.json`)."""
COUNT_MAX = 1001
"""The highest figure of `total` and of `more`, which means that many or more: the counts end there, so a read costs the
same however many tasks the organization has open."""
USER, AGENT = "user", "agent"
GROUPS = ("waiting", "running", "noagent", "finished")
"""The groups of a creator's tasks on the page (06-web.md section 5.3a), in their order."""
GROUP_OF_STATE = {
    WORK_MERGE: "waiting",
    WORK_WAITING: "waiting",
    WORK_WORKING: "running",
    WORK_PENDING: "noagent",
    WORK_UNKNOWN: "noagent",
    WORK_NO_AGENT: "noagent",
    WORK_DONE: "finished",
}
"""The group of each task state of the design DFX Work (`agent_hub.attention.derive.WORK_STATES`), every one named:
"Waiting" what needs somebody, "Running", "No agent" (also a paused, a stuck task and one with a result, the words of
the row's ring) and "Finished". A client of before ADR-4759 refuses a group it does not know, so a task that waits for
something other than a person or that the hub cannot know about stays under "No agent" here; `STATE_GROUPS` tells it
from rest."""
STATE_GROUPS = ("waiting", "running", "pending", "unknown", "noagent", "finished")
"""The groups a client of ADR-4759 shows (`state_group`, `state_groups`), in their order: those of `GROUPS`, with a task
that goes on by itself (`pending`) and one the hub cannot know about (`unknown`) each in a group of its own."""
OWN_GROUPS = frozenset({WORK_PENDING, WORK_UNKNOWN})
_SESSION_COLUMNS = f"s.id, s.task_id, s.parent_session_id, s.model_id, s.created_at, {label_sql('s.model_id')}"
_REQUEST = "LEFT JOIN hub.operation o ON o.id = t.request_operation_id"
"""The `person.request` or `task.capture` that captured a task, with the asking session (module docstring)."""
_CREATOR = (
    "LEFT JOIN LATERAL (SELECT e.author_id, e.author_kind FROM hub.event e WHERE o.id IS NULL AND e.task_id = t.id"
    " AND e.scope_id = t.wg_id AND e.kind = 'task.meta' AND e.author_kind IN ('user', 'agent')"
    " ORDER BY e.scope_seq LIMIT 1) c ON true"
)
"""The author of a task's first `task.meta` written by a user or an agent, in the receipt order of the task's own
workgroup (`scope_seq` counts per scope, so another scope's events never decide it); not looked up for a captured
task."""
_SESSIONS = (
    "SELECT s.id::text, s.task_id::text, s.parent_session_id::text, s.model_id, s.created_at,"
    f" {label_sql('s.model_id')} FROM unnest(%s::uuid[]) WITH ORDINALITY AS l(task_id, rank)"
    " JOIN hub.session s ON s.task_id = l.task_id ORDER BY l.rank, s.created_at, s.id LIMIT %s"
)
"""The sessions of the listed tasks task by task in the order of the list (a cut leaves out the last tasks'); the IDs
as text, as the answer carries them (the text of a UUID sorts like the UUID)."""
_STARTED = "EXISTS (SELECT 1 FROM hub.session s WHERE s.task_id = t.id)"
_READ = "t.org_id = %(org)s AND t.wg_id = ANY(%(wgs)s)"
_PIN = "hub.task_pin p ON p.task_id = t.id AND p.user_id = %(user)s AND p.unpinned_at IS NULL"
_ONE = (
    f"WITH page AS (SELECT t.id, p.pinned_at, t.last_activity_at FROM hub.task t LEFT JOIN {_PIN}"
    f" WHERE {_READ} AND t.id = %(task)s AND {_STARTED}), n AS (SELECT count(*) AS rest, count(*) AS total FROM page)"
)
"""The view of one task: that task, whatever its state and age, and its count."""
_PINS = (
    f"WITH pins AS MATERIALIZED (SELECT t.id, p.pinned_at, t.last_activity_at FROM hub.task t JOIN {_PIN}"
    f" WHERE {_READ} AND {_STARTED})"
)
"""The caller's pinned tasks, of every state."""
_FREE = f"t.id <> ALL(ARRAY(SELECT id FROM pins)) AND {_STARTED}"
_RECENT = (
    "SELECT o.id, NULL::timestamptz AS pinned_at, o.last_activity_at FROM unnest(%(wgs)s::uuid[]) w(id)"
    " CROSS JOIN LATERAL (SELECT t.id, t.last_activity_at FROM hub.task t"
    f" WHERE t.wg_id = w.id AND t.closed_at >= %(since)s AND {{after}} AND {_FREE} OFFSET 0) o"
)
"""The tasks closed within the window without a pin, workgroup by workgroup by the index `task_wg_closed`, so the read
examines the closes of the window and not the whole history of a workgroup (`OFFSET 0` keeps the read of a workgroup a
read of its own). An open task has no `closed_at` (a check of `hub.task`), so no task is in two of the three parts
(`_PINS`, `_RECENT`, `_OPEN`)."""
_OPEN = (
    "SELECT o.id, NULL::timestamptz AS pinned_at, o.last_activity_at FROM unnest(%(wgs)s::uuid[]) w(id)"
    " CROSS JOIN LATERAL (SELECT t.id, t.last_activity_at FROM hub.task t"
    f" WHERE t.wg_id = w.id AND t.state <> 'closed' AND {{after}} AND {_FREE}"
    " ORDER BY t.last_activity_at DESC, t.id DESC LIMIT {most}) o"
)
"""The open tasks without a pin, workgroup by workgroup, at most `most` of each. The index `task_wg_open` holds them in
this order, so the read of a workgroup ends with the last task it needs, and no task of a workgroup the caller does not
read is touched. `wgs` are workgroups of the organization, so the task's own `org_id` decides nothing."""
Place = tuple[datetime | None, datetime, UUID]
"""The place of a task in the list: the caller's pin (None without one), its last activity and its ID."""
_AFTER_PIN = "(pinned_at, last_activity_at, id) < (%(at_pin)s, %(at_activity)s, %(at_id)s)"
_AFTER = "(t.last_activity_at, t.id) < (%(at_activity)s, %(at_id)s)"
"""The tasks after a place of the list: after a pinned one the older pins and every task without a pin, after one
without a pin the older ones without a pin (`_overview`)."""
_ABOVE = (
    "(t.last_activity_at, t.id) >= (coalesce((SELECT last_activity_at FROM floor), '-infinity'),"
    " coalesce((SELECT id FROM floor), '00000000-0000-0000-0000-000000000000'))"
)
"""The tasks down to the floor of the page, all of them without one (`_overview`)."""
_TASK = 6
"""Where the raw task row begins in a row of the list, after its pin, creator (three) and the two figures."""
_ACTIVITY = rows.TASK_FIELDS.index("last_activity_at")
"""The place of a task's last activity in its raw row (`rows.TASK_COLUMNS`)."""
Creator = tuple[UUID, str, UUID | None]
"""`(author, kind, asking session)` of a task (module docstring)."""


def start_session(row: tuple[Any, ...]) -> dict[str, Any]:
    """A session row (`_SESSION_COLUMNS`) in the API form (`start_session`)."""
    session_id, task_id, parent, model, created, label = row
    return {
        "session_id": str(session_id),
        "task_id": str(task_id),
        "parent_session_id": None if parent is None else str(parent),
        "model_id": model,
        "model_label": label,
        "created_at": format_time(created),
    }


def _micros(at: datetime) -> int:
    return (at - EPOCH) // timedelta(microseconds=1)


def encode_place(place: Place) -> str:
    """The opaque cursor of a place of the list (its times in microseconds since the epoch)."""
    pinned, activity, task = place
    pin_at = None if pinned is None else _micros(pinned)
    return b64u_encode(canonical({"at": _micros(activity), "id": str(task), "pin": pin_at}))


def _integer(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def decode_place(text: str) -> Place:
    """The place a cursor names; anything the hub did not write is `400 request_invalid` at `/before` (the shape is
    checked before anything of it is used, as `agent_hub.device.tasks.decode_cursor` does)."""
    try:
        if len(text) > CURSOR_MAX:
            raise ValueError("not a cursor")
        data = json.loads(b64u_decode(text))
        if not isinstance(data, dict) or set(data) != {"at", "id", "pin"} or not isinstance(data["id"], str):
            raise ValueError("not a cursor")
        if not _integer(data["at"]) or not (data["pin"] is None or _integer(data["pin"])):
            raise ValueError("not a cursor")
        pinned = None if data["pin"] is None else EPOCH + timedelta(microseconds=data["pin"])
        place = (pinned, EPOCH + timedelta(microseconds=data["at"]), UUID(data["id"]))
        if encode_place(place) != text:
            raise ValueError("not a cursor")
    except (CryptoError, ValueError, OverflowError):
        raise HubError("request_invalid", detail={"pointers": ["/before"]}) from None
    return place


def _creators(connection: Connection, user: UUID, creators: set[Creator]) -> dict[Creator, dict[str, Any]]:
    """The creator object of every `Creator`: its session is the asking session of a captured task or the session an
    agent is bound to as main orchestrator, named only when the caller reads its workgroup (module docstring)."""
    agents = [author for author, kind, _ in creators if kind == AGENT]
    bound = dict(
        connection.execute(
            "SELECT id, session_id FROM hub.agent WHERE id = ANY(%s) AND session_id IS NOT NULL", (agents,)
        ).fetchall()
    )

    def session_of(creator: Creator) -> UUID | None:
        author, _kind, asking = creator
        return asking if asking is not None else bound.get(author)

    wanted = [session for session in map(session_of, creators) if session is not None]
    sessions = connection.execute(
        f"SELECT s.wg_id, {_SESSION_COLUMNS} FROM hub.session s WHERE s.id = ANY(%s)", (wanted,)
    ).fetchall()
    shown = {
        row[1]: start_session(row[1:])
        for row in sessions
        if rights.can(connection, user, rights.TASK_READ, wg_id=row[0])
    }
    return {
        creator: {"kind": creator[1], "id": str(creator[0]), "session": shown.get(session_of(creator))}
        for creator in creators
    }


def _overview(place: Place | None) -> str:
    """The page of the overview after `place` as `page`, and as `n` its two counts: `rest`, the tasks from the page on,
    counted up to `COUNT_MAX` beyond a full page, and `total`, the tasks of the whole list, up to `COUNT_MAX`. A count
    needs no order and stops at its bound.

    The page takes the open tasks of every workgroup in one order without reading a full page of each: `looked` takes
    the first few of each (`share`), and the last place of a full page among them is the `floor` of the page. At least
    that many tasks come before the floor, so none after it belongs to the page, and the read of each workgroup ends
    there. Without a floor the workgroups looked at hold less than a full page, and each is read up to one."""
    pins, after = "true", "true"
    if place is not None:
        pins, after = ("false", _AFTER) if place[0] is None else (_AFTER_PIN, "true")
    pinned = f"SELECT id, pinned_at, last_activity_at FROM pins WHERE {pins}"
    recent = _RECENT.format(after=after)
    looked = _OPEN.format(after=after, most="%(share)s")
    opened = _OPEN.format(after=f"{after} AND {_ABOVE}", most="%(limit)s")
    rest = f"{pinned} UNION ALL {recent} UNION ALL {_OPEN.format(after=after, most='%(rest)s')}"
    whole = (
        "SELECT id, pinned_at, last_activity_at FROM pins"
        f" UNION ALL {_RECENT.format(after='true')} UNION ALL {_OPEN.format(after='true', most='%(total)s')}"
    )
    # the first page begins with the first task, so its rest is the whole list
    total = "NULL::bigint" if place is None else f"(SELECT count(*) FROM ({whole} LIMIT %(total)s) w)"
    parts = f"{pinned} UNION ALL {recent} UNION ALL {opened}"
    return (
        f"{_PINS}, looked AS ({looked}),"
        " floor AS MATERIALIZED (SELECT last_activity_at, id FROM looked"
        " ORDER BY last_activity_at DESC, id DESC OFFSET %(limit)s - 1 LIMIT 1),"
        f" page AS (SELECT u.id, u.pinned_at, u.last_activity_at FROM ({parts}) u"
        " ORDER BY u.pinned_at DESC NULLS LAST, u.last_activity_at DESC, u.id DESC LIMIT %(limit)s),"
        f" n AS (SELECT (SELECT count(*) FROM ({rest} LIMIT %(rest)s) r) AS rest, {total} AS total)"
    )


def starts(
    connection: Connection,
    org: UUID,
    user: UUID,
    *,
    task: UUID | None,
    now: datetime,
    before: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """The start tree of the org (module docstring); the caller checked `org:member`. `limit` None: `TASKS_MAX`."""
    if task is not None and before is not None:
        raise HubError("request_invalid", detail={"pointers": ["/before"]})
    size = TASKS_MAX if limit is None else limit
    place = None if before is None else decode_place(before)
    wgs = readable_workgroups(connection, org, user)
    share = 1 + 2 * size // max(1, len(wgs))  # about two pages over all workgroups (`_overview`)
    values: dict[str, Any] = {
        "org": org,
        "user": user,
        "wgs": wgs,
        "since": now - DONE_WINDOW,
        "task": task,
    }
    if place is not None:
        values.update({"at_pin": place[0], "at_activity": place[1], "at_id": place[2]})
    # the listed tasks first (pin, activity, limit), then their rows and creators: nothing is looked up for a task the
    # limit leaves out. The same statement counts them; an empty page is one row with the counts and no task
    answered = connection.execute(
        f"{_overview(place) if task is None else _ONE}"
        " SELECT l.pinned_at, CASE WHEN o.id IS NULL THEN c.author_id ELSE t.owner_id END,"
        " CASE WHEN o.id IS NULL THEN c.author_kind ELSE 'user' END, o.session_id,"
        f" n.rest, coalesce(n.total, n.rest), {rows.TASK_COLUMNS} FROM n LEFT JOIN page l ON true"
        f" LEFT JOIN hub.task t ON t.id = l.id {_REQUEST} {_CREATOR}"
        " ORDER BY l.pinned_at DESC NULLS LAST, l.last_activity_at DESC, l.id DESC",
        {**values, "limit": size, "share": share, "rest": size + COUNT_MAX, "total": COUNT_MAX},
    ).fetchall()
    left, total = int(answered[0][4]), min(int(answered[0][5]), COUNT_MAX)
    found = [row for row in answered if row[_TASK] is not None]
    if task is not None and not found:
        raise HubError("not_found")
    creators = _creators(connection, user, {(row[1], row[2], row[3]) for row in found if row[1] is not None})
    listed = [row[_TASK] for row in found]
    taken = connection.execute(_SESSIONS, (listed, SESSIONS_MAX + 1)).fetchall()
    sessions = sorted(taken[:SESSIONS_MAX], key=lambda row: (row[4], row[0]))
    # each listed task's row carries its attention record as the rows of a task list do (`with_attention`: one read
    # for the page, null without a record), so the page shows the hub's state of every task from this read alone
    task_rows = with_attention(connection, [rows.task_row_json(row[_TASK:]) for row in found])
    # the figures of the page's head, counted by the hub over every session of the listed tasks (also those the cut
    # left out of `sessions`): the client counts nothing (owner rule 2026-12-10). Uncut, `taken` holds every one of
    # them and the hub counts them here; only a cut read asks the database
    cut = len(taken) > SESSIONS_MAX
    by_model: list[Any]
    if cut:
        by_model = connection.execute(
            f"SELECT s.model_id, {label_sql('s.model_id')}, count(*) FROM hub.session s"
            " WHERE s.task_id = ANY(%s::uuid[]) GROUP BY s.model_id",
            (listed,),
        ).fetchall()
    else:
        by_model = [(*named, count) for named, count in Counter((row[3], row[5]) for row in taken).items()]
    models = sorted(
        ({"model": m, "model_label": label, "count": int(count)} for m, label, count in by_model),
        key=lambda item: (-item["count"], item["model"] or ""),
    )
    tasks = [
        {
            "task": task_row,
            "pinned_at": None if row[0] is None else format_time(row[0]),
            "creator": None if row[1] is None else creators[(row[1], row[2], row[3])],
            "group": group_of(task_row["attention"]),
            "state_group": state_group_of(task_row["attention"]),
        }
        for row, task_row in zip(found, task_rows, strict=True)
    ]
    more = left - len(found)
    last = found[-1] if more > 0 else None
    return {
        "generated_at": format_time(now),
        "tasks": tasks,
        "more": more,
        "sessions": [start_session(row) for row in sessions],
        "sessions_cut": cut,
        "totals": {"sessions": sum(item["count"] for item in models), "models": models},
        # a cut read counts nothing per creator (rule E-58: never a figure that undercounts)
        "creators": None if len(found) < total or cut else creator_counts(tasks),
        "next_before": None if last is None else encode_place((last[0], last[_TASK + _ACTIVITY], last[_TASK])),
        "total": total,
    }


def group_of(attention: dict[str, Any] | None) -> str | None:
    """The group of a task on the page (`GROUPS`) by its record's `work_state`; None without a record or state."""
    state = None if attention is None else attention.get("work_state")
    return GROUP_OF_STATE.get(state) if isinstance(state, str) else None


def state_group_of(attention: dict[str, Any] | None) -> str | None:
    """The group of a task among `STATE_GROUPS`; None as in `group_of`."""
    state = None if attention is None else attention.get("work_state")
    return state if state in OWN_GROUPS else group_of(attention)


def creator_key(creator: dict[str, Any] | None) -> str:
    """The key of a creator's card: its session where the caller reads it, else its kind and ID, else `unknown` (the
    key of the clients' top node, `originKey` of the web client)."""
    if creator is None:
        return "unknown"
    session = creator["session"]
    return f"session:{session['session_id']}" if session is not None else f"{creator['kind']}:{creator['id']}"


def creator_counts(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per creator (in the order of its first listed task) the number of its listed tasks - distinct tasks, never main
    sessions, as a continuation adds a main session to the same task - and per group (`GROUPS`, and as `state_groups`
    `STATE_GROUPS`) its tasks; both null while a task of the creator has no group (module docstring)."""
    found: dict[str, dict[str, Any]] = {}
    for item in tasks:
        creator = item["creator"]
        entry = found.setdefault(creator_key(creator), {"creator": creator, "tasks": set(), "of": [], "states": []})
        entry["tasks"].add(item["task"]["task_id"])
        entry["of"].append(item["group"])
        entry["states"].append(item["state_group"])
    return [
        {
            "creator": entry["creator"],
            "tasks": len(entry["tasks"]),
            "groups": _per_group(entry["of"], GROUPS),
            "state_groups": _per_group(entry["states"], STATE_GROUPS),
        }
        for entry in found.values()
    ]


def _per_group(of: list[str | None], names: tuple[str, ...]) -> dict[str, int] | None:
    return None if None in of else {name: of.count(name) for name in names}


def pin(context: HubContext, user: UUID, task_id: UUID) -> dict[str, Any]:
    """`PUT /v1/tasks/{task}/pin` (module docstring)."""
    now = context.clock()
    with context.pool.connection() as connection, connection.transaction():
        task = readable_task(connection, user, task_id)
        # one statement for a new pin and a repeated one (also a concurrent repeat): the open pin's time is kept, and
        # `xmax = 0` tells a row this statement inserted from one it found
        pinned_at, inserted = cast(
            tuple[datetime, bool],
            connection.execute(
                "INSERT INTO hub.task_pin AS p (id, user_id, task_id, org_id, pinned_at) VALUES (%s, %s, %s, %s, %s)"
                " ON CONFLICT (user_id, task_id) WHERE unpinned_at IS NULL DO UPDATE SET pinned_at = p.pinned_at"
                " RETURNING p.pinned_at, p.xmax = 0",
                (uuid7(), user, task_id, task.org_id, now),
            ).fetchone(),
        )
        if inserted:
            audit(connection, Actor("user", user), "task.pin", task, now, detail={})
        else:
            unchanged()
    return {"task_id": str(task_id), "pinned_at": format_time(pinned_at)}


def unpin(context: HubContext, user: UUID, task_id: UUID) -> dict[str, Any]:
    """`DELETE /v1/tasks/{task}/pin` (module docstring)."""
    now = context.clock()
    with context.pool.connection() as connection, connection.transaction():
        task = readable_task(connection, user, task_id)
        # the pin is ended, not deleted (E-66)
        ended = connection.execute(
            "UPDATE hub.task_pin SET unpinned_at = %s WHERE user_id = %s AND task_id = %s AND unpinned_at IS NULL"
            " RETURNING id",
            (now, user, task_id),
        ).fetchone()
        if ended is None:
            unchanged()
        else:
            audit(connection, Actor("user", user), "task.unpin", task, now, detail={})
    return {"task_id": str(task_id), "pinned_at": None}
