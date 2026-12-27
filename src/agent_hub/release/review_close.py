"""Closing the task of a replaced review right after the answer (`agent_hub.release.review_page`, ADR-1191 section 4,
"accept and return").

A person's start that replaces an unfinished review ends that review and marks its row `closing` in its own transaction
(`mark`). From that commit on the ended review takes no result (`agent_hub.operations.release_records`) and no words
from outside (`review_runs.require_none`). What is left - the task's state, the stop of its sessions, their audit rows
and frames, which grow with the sessions of the task - is no part of the request: the signal `SIGNAL` goes out after
the commit, and its subscriber queues `after_answer` on the notification worker (`agent_hub.notifications.signals`),
like `agent_hub.models.pending`.

`drain` closes every marked review, each in a transaction of its own that also takes the mark away, so a task is closed
once, whoever comes first. A failure is logged with the task's ID, keeps the mark and stops no other closing. The job
`release.review_close` (`agent_hub.release.jobs`) drains what a hub that stopped after the commit, or a failure, left.

Lock order as everywhere: the global audit lock, the task's row (`lock_task`), the review's row."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.db.pool import transaction
from agent_hub.notifications import signals as worker
from agent_hub.sessions.effects import Effects

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.release")
SIGNAL = "release.review_closing"
"""The signal (no IDs) of a committed start that replaced a review (`mark`)."""
BATCH = 100
"""The most tasks one drain closes; the job's next pass takes the rest."""

_CLOSING = "SELECT task_id FROM hub.release_review_run WHERE closing ORDER BY updated_at, task_id LIMIT %s"
"""The ended reviews whose task is still to be closed (`release_review_run_closing`)."""
_CLOSED = "UPDATE hub.release_review_run SET closing = false WHERE task_id = %s AND closing"


def mark(effects: Effects) -> None:
    """The caller's transaction set `closing` on a review: close its task after the commit."""
    effects.signal(SIGNAL)


def close(connection: Connection, review: UUID, now: datetime, effects: Effects) -> bool:
    """Close the task of one marked review and stop its sessions, in the caller's transaction; False, with nothing
    changed, when another pass did it meanwhile."""
    # the tasks area imports this package (`agent_hub.release.review_page`)
    from agent_hub.sessions import rows  # noqa: PLC0415
    from agent_hub.sessions.taskstate import HUB, audit, close_task, lock_task  # noqa: PLC0415
    from agent_hub.tasks.service import stop_sessions  # noqa: PLC0415

    task = lock_task(connection, review)
    if connection.execute(_CLOSED, (review,)).rowcount != 1:
        return False
    if task is not None and task.state != "closed":
        closed = close_task(connection, task, now, HUB, effects)
        stop_sessions(connection, closed, now, HUB, effects)
        audit(connection, HUB, "task.close", closed, now, detail={"by": "hub"})
        effects.org_frame(closed.org_id, "task", rows.task_json(connection, closed.id) or {})
    return True


def drain(context: Any) -> int:
    """Close the tasks of the marked reviews (module docstring); how many this pass closed."""
    with transaction(context.pool) as connection:
        found = [review for (review,) in connection.execute(_CLOSING, (BATCH,)).fetchall()]
    done = 0
    for review in found:
        effects = Effects()
        try:
            with transaction(context.pool) as connection:
                done += close(connection, review, context.clock(), effects)
        except Exception:  # one task's failure keeps its mark and never stops the others
            LOG.exception("release.review_close task=%s failed", review)
            continue
        effects.flush()
    return done


def after_answer(context: Any) -> None:
    """The work the notification worker runs for `SIGNAL`."""
    drain(context)


def on_closing(_name: str, _ids: Mapping[str, Any]) -> None:
    """`release.review_closing` (`agent_hub.release.signals`): drain on the notification worker, right after the
    answer."""
    worker.queue(after_answer)
