"""The events of the watched tasks that wake a user's hosted orchestrator (`hub.orchestrator_watch.event`).

A watched task goes idle, asks, fails or stops when its attention record starts a new occasion, so the one writer of
that record tells it (`agent_hub.attention.store.refresh_all`, in the same transaction): no job looks for it, and none
is missed. A row keeps the newest event no pass has named yet: several of one task become one, and one that comes while
a pass is open or runs stays for the next (`passes`). Only the kind is kept, never a title, a text or a reason.

An event is recorded only for a user with a hosted orchestrator who reads the task, and never for that orchestrator's
own task.

A watch outlives the user's access to the workgroup of its task, so whatever tells the user or the orchestrator
something about a watched task asks for the access again (`in_reach`): a task the user reads no more counts, wakes and
is named nowhere, also in a pass that was ordered before, and nothing it does is recorded, so it cannot move the newest
events a look reads either. Only the user's own access counts, not a support release.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents.hosted_rows import ROWS
from agent_hub.attention.derive import PENDING, PULLS_UNHEARD, QUIET_WAITS, UNKNOWN, WORKING, agent_state
from agent_hub.sessions.derive import ACTIVE_TASK_SQL

Connection = psycopg.Connection[Any]
IDLE, QUESTION, FAILED, STOPPED = "idle", "question", "failed", "stopped"
_OF_STATE: Mapping[str, str] = {
    "result": IDLE,
    "merge": IDLE,
    "pull": IDLE,
    "unknown": IDLE,
    "question": QUESTION,
    "assigned": QUESTION,
    "failed": FAILED,
    "paused": STOPPED,
    "closed": STOPPED,
}
"""The event of the state word of a record (`attention.derive.AGENT_STATES`); a task that starts, works or was never
started has none. `unknown` is the rest of a task whose end the hub cannot prove (`attention.derive.UNPROVEN`,
ADR-4681): its turn ended like any other. The other records of that word have none (`kind_of`): a task whose computer
is silent (`attention.derive.PULLS_UNHEARD`) and every record of the category `unknown` (ADR-4759) - whether its agent
works is not known, and no kind of `hub.orchestrator_watch.event` says that."""
QUIET = frozenset({WORKING, PENDING, UNKNOWN})
"""The categories whose records are no event (`kind_of`)."""
EVENTS_MAX = 100
"""The events one pass names; the rest stay for the next one."""
SCAN_MAX = 500
"""The open events one look at a user reads at most, the newest ones, so older ones of tasks another orchestrator leads
never keep one that just came from waking. Only more than this many newer ones of led tasks between two looks would:
then a pass by the schedule brings it, since each takes `EVENTS_MAX` of them."""


def kind_of(category: str, reason: str) -> str | None:
    """The event a new occasion of a record is, None for none. A task that works, that waits and goes on by itself or
    whose state the hub cannot know (ADR-4759 section 5) is none, whatever its state word, and neither is the wait for
    the wake of an agent (`attention.derive.QUIET_WAITS`). Whether the agent of a task whose computer is silent works is
    not known, and no kind of `hub.orchestrator_watch.event` says that, so it is told neither as idle nor as failed; the
    next pass by the schedule reads the state itself."""
    if category in QUIET or (category, reason) in QUIET_WAITS or (category, reason) == PULLS_UNHEARD:
        return None
    return _OF_STATE.get(agent_state(category, reason))


def led_by_other(task: str, user: str) -> str:
    """The SQL whether another orchestrator than the hosted one leads the task (`task`, `user`: SQL). `OFFSET 0`
    keeps it one lookup by the primary key per task, whose row is judged after it: as a join, or with the time in the
    lookup (the index `orchestrator_lead_live`), it compared each task with every lead of the user."""
    return (
        "EXISTS (SELECT 1 FROM (SELECT o.ended_at, o.until, o.holder_name FROM hub.orchestrator_lead o"
        f" WHERE o.user_id = {user} AND o.target = {task}::text OFFSET 0) l"
        " WHERE l.ended_at IS NULL AND l.until > %(now)s AND l.holder_name <> 'hosted' OFFSET 0)"
    )


def workgroups(user: str) -> str:
    """The SQL of the workgroups the user (`user`: SQL) reads by an access of their own, as an array the statement
    computes once (the rule of `agent_hub.attention.read.READABLE`, over every organization)."""
    return (
        "ARRAY(SELECT x.wg_id FROM hub.wg_access x JOIN hub.wg g ON g.id = x.wg_id JOIN hub.org_member m"
        " ON m.org_id = g.org_id AND m.principal_id = x.user_id AND m.removed_seq IS NULL"
        f" WHERE x.user_id = {user} AND x.revoked_seq IS NULL)"
    )


def in_reach(task: str, user: str) -> str:
    """The SQL whether the user (`user`: SQL) reads the task (`task`: SQL) now. `OFFSET 0` as in `led_by_other`."""
    return f"EXISTS (SELECT 1 FROM hub.task r WHERE r.id = {task} AND r.wg_id = ANY({workgroups(user)}) OFFSET 0)"


_READS = (
    "EXISTS (SELECT 1 FROM hub.task r JOIN hub.wg_access x ON x.wg_id = r.wg_id AND x.user_id = w.user_id"
    " AND x.revoked_seq IS NULL JOIN hub.wg g ON g.id = r.wg_id JOIN hub.org_member m ON m.org_id = g.org_id"
    " AND m.principal_id = w.user_id AND m.removed_seq IS NULL WHERE r.id = w.task_id OFFSET 0)"
)
"""`in_reach` of a watch `w` by lookups of the task's own workgroup alone: the watches of one statement belong to many
users, and the array of `workgroups` would be read again for each of them."""
_RECORD = (
    "UPDATE hub.orchestrator_watch w SET event = k.event, event_at = %s"
    " FROM unnest(%b::uuid[], %b::text[]) AS k(task_id, event)"
    " WHERE w.task_id = k.task_id AND w.ended_at IS NULL"
    f" AND EXISTS (SELECT 1 FROM {ROWS} h WHERE h.user_id = w.user_id AND h.task_id <> w.task_id)"
    f" AND {_READS}"
)


def record(connection: Connection, found: Sequence[tuple[UUID, str]], now: datetime) -> None:
    """Keep the events `(task, kind)` for every user who watches the task and reads it. The caller holds the
    audit lock, or is the placement of a waiting session, which takes it nowhere (ADR-2964): `take` clears only the
    event it read, so none recorded meanwhile is lost."""
    if found:
        connection.execute(_RECORD, (now, [task for task, _kind in found], [kind for _task, kind in found]))


_WATCH = "SELECT 1 FROM hub.orchestrator_watch w WHERE w.user_id = {user} AND w.ended_at IS NULL"


def watching(user: str) -> str:
    """The SQL whether the user (`user`: SQL) watches a task they read: without one there is no pass at all."""
    return f"EXISTS ({_WATCH.format(user=user)} AND {in_reach('w.task_id', user)})"


def may_watch(user: str) -> str:
    """The same without the access, for each of a page of users: whether a closer look may find one."""
    return f"EXISTS ({_WATCH.format(user=user)})"


def may_wake(user: str) -> str:
    """The SQL whether the user (`user`: SQL) has an open event of a task no other orchestrator leads, for each of a
    page of users: without the access, which the closer look at one user asks for (`waking`)."""
    return f"EXISTS (SELECT 1 FROM ({_newest(user)}) e WHERE NOT {led_by_other('e.task_id', user)})"


def waking(user: str) -> str:
    """The SQL whether the user (`user`: SQL) has an open event of a task they read and no other orchestrator leads."""
    return f"{may_wake(user)[:-1]} AND {in_reach('e.task_id', user)})"


def _newest(user: str) -> str:
    """The SQL of the user's newest open events, by the index `orchestrator_watch_event`."""
    return (
        "SELECT w.task_id, w.event, w.event_at FROM hub.orchestrator_watch w"
        f" WHERE w.user_id = {user} AND w.ended_at IS NULL AND w.event_at IS NOT NULL"
        f" ORDER BY w.event_at DESC, w.task_id DESC LIMIT {SCAN_MAX}"
    )


_WORKS = f"t.state IN {ACTIVE_TASK_SQL}"
"""A task that waits for something that ends by itself, or whose device does not answer, is not at rest (ADR-4759)."""


def working(user: str) -> str:
    """The SQL whether one of the user's watched tasks works or goes on by itself, for one user and the tasks they
    read."""
    return (
        "EXISTS (SELECT 1 FROM hub.task t JOIN hub.orchestrator_watch w ON w.task_id = t.id"
        f" WHERE w.ended_at IS NULL AND {_WORKS} AND w.user_id = {user} AND t.wg_id = ANY({workgroups(user)}))"
    )


def among_working(user: str) -> str:
    """The same for each of a page of users, without the access. It reads the tasks that work (index `task_active`)
    once per statement and looks up who watches each (`OFFSET 0` keeps that a lookup by the index
    `orchestrator_watch_task`): as a join the planner read every watched task of every user, and to read those of the
    page took 66 ms with all in memory."""
    return (
        f"{user} IN (SELECT w.user_id FROM hub.task t CROSS JOIN LATERAL (SELECT o.user_id FROM hub.orchestrator_watch"
        f" o WHERE o.task_id = t.id AND o.ended_at IS NULL OFFSET 0) w WHERE {_WORKS})"
    )


@dataclass(frozen=True)
class Event:
    """An open event of a watched task."""

    task: UUID
    kind: str
    at: datetime
    readable: bool
    """The user reads the task now."""
    led: bool
    """Another orchestrator leads the task: the pass only reports it."""


_OPEN = (
    "SELECT w.task_id, w.event, w.event_at, w.readable, w.led FROM (SELECT e.task_id, e.event, e.event_at,"
    f" {in_reach('e.task_id', '%(user)s')} AS readable, {led_by_other('e.task_id', '%(user)s')} AS led"
    f" FROM ({_newest('%(user)s')}) e ORDER BY readable DESC, led, e.event_at, e.task_id LIMIT %(limit)s) w"
    " ORDER BY w.event_at, w.task_id"
)
_COUNT = f"SELECT count(*) FROM ({_newest('%(user)s')}) e WHERE {in_reach('e.task_id', '%(user)s')}"
_READABLE = (
    f"SELECT count(*) FROM hub.task r WHERE r.id = ANY(%(tasks)b::uuid[]) AND r.wg_id = ANY({workgroups('%(user)s')})"
)
_TAKE = (
    "UPDATE hub.orchestrator_watch w SET event = NULL, event_at = NULL"
    " FROM unnest(%b::uuid[], %b::text[], %b::timestamptz[]) AS k(task_id, event, event_at)"
    " WHERE w.user_id = %s AND w.task_id = k.task_id AND w.event = k.event AND w.event_at = k.event_at"
)
_RESTORE = (
    "UPDATE hub.orchestrator_watch w SET event = k.event, event_at = %s"
    " FROM unnest(%b::uuid[], %b::text[]) AS k(task_id, event)"
    " WHERE w.user_id = %s AND w.task_id = k.task_id AND w.ended_at IS NULL AND w.event_at IS NULL"
)


def opened(connection: Connection, user: UUID, now: datetime) -> list[Event]:
    """The user's open events, the oldest first, at most `EVENTS_MAX`; when there are more, those of tasks the user
    reads no more or another orchestrator leads are left for later, so they never delay the event that wakes."""
    rows = connection.execute(_OPEN, {"user": user, "now": now, "limit": EVENTS_MAX}).fetchall()
    return [Event(*row) for row in rows]


def count(connection: Connection, user: UUID) -> int:
    """How many open events of tasks they read the user has, among the newest `SCAN_MAX`."""
    return int(cast(tuple[Any, ...], connection.execute(_COUNT, {"user": user}).fetchone())[0])


def readable(connection: Connection, user: UUID, tasks: Sequence[UUID]) -> int:
    """How many of these tasks the user reads now."""
    if not tasks:
        return 0
    row = connection.execute(_READABLE, {"user": user, "tasks": list(tasks)}).fetchone()
    return int(cast(tuple[Any, ...], row)[0])


def take(connection: Connection, user: UUID, found: Sequence[Event]) -> None:
    """These events, as `opened` read them, go with a pass, or are of a task the user reads no more. A newer event of
    the same task, recorded since (`record`), stays open for the next pass."""
    if found:
        values = ([event.task for event in found], [event.kind for event in found], [event.at for event in found])
        connection.execute(_TAKE, (*values, user))


def restore(connection: Connection, user: UUID, tasks: Sequence[UUID], kinds: Sequence[str], at: datetime) -> None:
    """The events of a pass that was never handed over are open again; a newer one of the same task stays."""
    if tasks:
        connection.execute(_RESTORE, (at, list(tasks), list(kinds), user))
