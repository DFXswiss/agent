"""The events of the watched tasks that wake a user's hosted orchestrator (`hub.orchestrator_watch.event`).

A watched task goes idle, asks, fails or stops when its attention record starts a new occasion, so the one writer of
that record tells it (`agent_hub.attention.store.refresh_all`, in the same transaction): no job looks for it, and none
is missed. A row keeps the newest event no pass has named yet: several of one task become one, and one that comes while
a pass is open or runs stays for the next (`passes`). Only the kind is kept, never a title, a text or a reason.

An event is recorded only for a user with a hosted orchestrator, and never for that orchestrator's own task.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents.hosted_rows import ROWS
from agent_hub.attention.derive import WORKING, agent_state

Connection = psycopg.Connection[Any]
IDLE, QUESTION, FAILED, STOPPED = "idle", "question", "failed", "stopped"
_OF_STATE: Mapping[str, str] = {
    "result": IDLE,
    "merge": IDLE,
    "pull": IDLE,
    "question": QUESTION,
    "assigned": QUESTION,
    "failed": FAILED,
    "paused": STOPPED,
    "closed": STOPPED,
}
"""The event of the state word of a record (`attention.derive.AGENT_STATES`); a task that starts, works or was never
started has none."""
EVENTS_MAX = 100
"""The events one pass names; the rest stay for the next one."""
SCAN_MAX = 500
"""The open events one look at a user reads at most."""


def kind_of(category: str, reason: str) -> str | None:
    """The event a new occasion of a record is, None for none. A pause inside `working` ends by itself soon."""
    return None if category == WORKING else _OF_STATE.get(agent_state(category, reason))


_RECORD = (
    "UPDATE hub.orchestrator_watch w SET event = k.event, event_at = %s"
    " FROM unnest(%b::uuid[], %b::text[]) AS k(task_id, event)"
    " WHERE w.task_id = k.task_id AND w.ended_at IS NULL"
    f" AND EXISTS (SELECT 1 FROM {ROWS} h WHERE h.user_id = w.user_id AND h.task_id <> w.task_id)"
)


def record(connection: Connection, found: Sequence[tuple[UUID, str]], now: datetime) -> None:
    """Keep the events `(task, kind)` for every user whose passes watch the task. The caller holds the audit lock."""
    if found:
        connection.execute(_RECORD, (now, [task for task, _kind in found], [kind for _task, kind in found]))


def led_by_other(task: str, user: str) -> str:
    """The SQL whether another orchestrator than the hosted one leads the task (`task`, `user`: SQL). `OFFSET 0`
    keeps it one lookup by the primary key per task: as a join it compared each task with every lead of the user."""
    return (
        f"EXISTS (SELECT 1 FROM hub.orchestrator_lead l WHERE l.user_id = {user} AND l.target = {task}::text"
        " AND l.ended_at IS NULL AND l.until > %(now)s AND l.holder_name <> 'hosted' OFFSET 0)"
    )


def watching(user: str) -> str:
    """The SQL whether the user (`user`: SQL) watches a task: without one there is no pass at all."""
    return f"EXISTS (SELECT 1 FROM hub.orchestrator_watch w WHERE w.user_id = {user} AND w.ended_at IS NULL)"


def waking(user: str) -> str:
    """The SQL whether the user (`user`: SQL) has an open event of a task no other orchestrator leads."""
    return (
        "EXISTS (SELECT 1 FROM (SELECT w.task_id FROM hub.orchestrator_watch w"
        f" WHERE w.user_id = {user} AND w.ended_at IS NULL AND w.event_at IS NOT NULL"
        f" ORDER BY w.event_at, w.task_id LIMIT {SCAN_MAX}) e WHERE NOT {led_by_other('e.task_id', user)})"
    )


_WORKS = "t.state IN ('scheduling', 'starting', 'working')"


def working(user: str) -> str:
    """The SQL whether one of the user's watched tasks works or is about to, for one user."""
    return (
        "EXISTS (SELECT 1 FROM hub.task t JOIN hub.orchestrator_watch w ON w.task_id = t.id"
        f" WHERE w.ended_at IS NULL AND {_WORKS} AND w.user_id = {user})"
    )


def among_working(user: str) -> str:
    """The same for each of a page of users. It reads the tasks that work (index `task_working`) once per statement and
    looks up who watches each (`OFFSET 0` keeps that a lookup by the index `orchestrator_watch_task`): as a join the
    planner read every watched task of every user, and to read those of the page took 66 ms with all in memory."""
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
    wg: UUID | None
    led: bool
    """Another orchestrator leads the task: the pass only reports it."""


_OPEN = (
    "SELECT w.task_id, w.event, w.event_at, t.wg_id, w.led FROM (SELECT e.task_id, e.event, e.event_at,"
    f" {led_by_other('e.task_id', '%(user)s')} AS led FROM (SELECT task_id, event, event_at FROM hub.orchestrator_watch"
    " WHERE user_id = %(user)s AND ended_at IS NULL AND event_at IS NOT NULL ORDER BY event_at, task_id"
    f" LIMIT {SCAN_MAX}) e ORDER BY led, e.event_at, e.task_id LIMIT %(limit)s) w"
    " LEFT JOIN hub.task t ON t.id = w.task_id ORDER BY w.event_at, w.task_id"
)
_COUNT = (
    "SELECT count(*) FROM (SELECT 1 FROM hub.orchestrator_watch WHERE user_id = %s AND ended_at IS NULL"
    " AND event_at IS NOT NULL ORDER BY event_at, task_id LIMIT %s) e"
)
_TAKE = (
    "UPDATE hub.orchestrator_watch SET event = NULL, event_at = NULL"
    " WHERE user_id = %s AND task_id = ANY(%b::uuid[]) AND event_at IS NOT NULL"
)
_RESTORE = (
    "UPDATE hub.orchestrator_watch w SET event = k.event, event_at = %s"
    " FROM unnest(%b::uuid[], %b::text[]) AS k(task_id, event)"
    " WHERE w.user_id = %s AND w.task_id = k.task_id AND w.ended_at IS NULL AND w.event_at IS NULL"
)


def opened(connection: Connection, user: UUID, now: datetime) -> list[Event]:
    """The user's open events, the oldest first, at most `EVENTS_MAX`; when there are more, those of tasks another
    orchestrator leads are left for later, so they never delay the event that wakes (`waking` reads the same ones)."""
    rows = connection.execute(_OPEN, {"user": user, "now": now, "limit": EVENTS_MAX}).fetchall()
    return [Event(*row) for row in rows]


def count(connection: Connection, user: UUID) -> int:
    """How many open events the user has, counted up to `SCAN_MAX`."""
    return int(cast(tuple[Any, ...], connection.execute(_COUNT, (user, SCAN_MAX)).fetchone())[0])


def take(connection: Connection, user: UUID, tasks: Sequence[UUID]) -> None:
    """The events of these tasks go with a pass, or name a task the user reads no more."""
    if tasks:
        connection.execute(_TAKE, (user, list(tasks)))


def restore(connection: Connection, user: UUID, tasks: Sequence[UUID], kinds: Sequence[str], at: datetime) -> None:
    """The events of a pass that was never handed over are open again; a newer one of the same task stays."""
    if tasks:
        connection.execute(_RESTORE, (at, list(tasks), list(kinds), user))
