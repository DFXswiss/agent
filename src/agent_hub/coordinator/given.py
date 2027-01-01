"""The hub ends a review subagent that gave its verdict (ADR-4700; `agent_hub.coordinator.store.step`).

A finished subagent rests as `idle` until its main session stops it, and most never are. Each still counts for the live
sessions of its task (`agent_hub.operations.placement`), so a task with many reviews reaches that limit and its next
review is refused, although nothing of it runs.

Ended is a subagent of the profile `review` that gave a review verdict in its newest turn, rests since at least
`DELIVERY_BOUND` - its main session is woken with the answer at once and has read it by then -, has no subagent of its
own that lives and no operation that has not ended, and whose device is online. None is ended while its parent has a
`subagent.instruct` that has not ended, or ended less than `DELIVERY_BOUND` ago: which subagent it is for lies in its
sealed parameters, so each may be the one, and its next turn may not have begun yet. It is stopped as a person or its
main session stops one (`session.control`): its answer, its history and its verdict stay. An instruction after that
needs a new subagent, which the texts of the session say (`texts.SAME_HEAD`, the topic `subagents`)."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.sessions.derive import STOPPING
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, lock_task
from agent_hub.sessions.transitions import hub_transition, lock_session
from agent_hub.supervision.rules import DELIVERY_BOUND

Connection = psycopg.Connection[Any]
RESTS = ("idle", "suspended")
KEY = "reviews"
"""The key of a failure of this part in the driver state (`agent_hub.coordinator.failing`); no key of a pull request."""
LIMIT = 5
"""How many reviews one pass of a task ends at most; the next pass goes on."""
_FINISHED = (
    "SELECT s.id FROM hub.session s JOIN hub.device_presence p ON p.device_id = s.device_id"
    " WHERE s.task_id = %(task)s AND s.depth > 0 AND s.agent_profile ->> 'name' = 'review' AND s.state = ANY(%(rests)s)"
    " AND s.active_at <= %(rested)s AND p.disconnected_at IS NULL AND p.last_heartbeat_at > %(rested)s"
    " AND EXISTS (SELECT 1 FROM hub.operation o WHERE o.task_id = s.task_id AND o.session_id = s.id"
    " AND o.type = 'review.verdict' AND o.state = 'succeeded' AND o.created_at >= COALESCE((SELECT max(t.received_at)"
    " FROM hub.session_transition t WHERE t.session_id = s.id AND t.state = 'working'), s.created_at))"
    " AND NOT EXISTS (SELECT 1 FROM hub.operation o WHERE o.task_id = s.task_id AND o.session_id = s.id"
    " AND o.state IN ('accepted', 'executing'))"
    " AND NOT EXISTS (SELECT 1 FROM hub.operation o WHERE o.task_id = s.task_id AND o.session_id = s.parent_session_id"
    " AND o.type = 'subagent.instruct' AND (o.state IN ('accepted', 'executing') OR o.finished_at > %(rested)s))"
    " AND NOT EXISTS (SELECT 1 FROM hub.session c WHERE c.task_id = s.task_id AND c.parent_session_id = s.id"
    " AND c.state NOT IN ('stopped', 'failed'))"
    " ORDER BY s.id LIMIT %(limit)s"
)
"""The reviews to end (module docstring), through the indexes `session_task`, `operation_task` and
`session_transition_working`."""


def finished(connection: Connection, task_id: UUID, now: datetime) -> list[UUID]:
    """The review subagents of the task the hub ends now (module docstring), read without a lock."""
    of = {"task": task_id, "rests": list(RESTS), "rested": now - DELIVERY_BOUND, "limit": LIMIT}
    return [row[0] for row in connection.execute(_FINISHED, of).fetchall()]


def end(connection: Connection, task_id: UUID, reviews: list[UUID], now: datetime, effects: Effects) -> None:
    """Stop the `reviews` (`finished`) that still rest. The task's row is only tried, as for a wake (`store.wake`), and
    so is each review's own (as `sweep._live`): the pass holds the global audit lock here, so it waits for no writer. A
    pass that does not get a row leaves it to the next one."""
    from agent_hub.contexts import watch  # noqa: PLC0415 - the contexts area imports the pull request areas
    from agent_hub.operations.remote import CONTROL_HINT  # noqa: PLC0415 - as above

    if not reviews or not watch._task_free(connection, task_id, write=True):
        return
    task = lock_task(connection, task_id)
    for review in reviews:
        free = connection.execute(
            "SELECT id FROM hub.session WHERE id = %s FOR NO KEY UPDATE SKIP LOCKED", (review,)
        ).fetchone()
        if free is None:
            continue
        child = lock_session(connection, review)  # this transaction holds the row, so it waits for nobody
        if task is None or child is None or child.device_id is None or child.state not in RESTS:
            continue  # it works again, or ended meanwhile
        if hub_transition(connection, task, child, STOPPING, now, actor=HUB, effects=effects):
            effects.hint(child.device_id, CONTROL_HINT, {"session_id": str(child.id), "action": "stop"})
