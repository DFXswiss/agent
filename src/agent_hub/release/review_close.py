"""Closing the task of a replaced review apart from the request that replaced it (`agent_hub.release.review_page`,
ADR-1191 section 4, "accept and return").

A person's start that replaces an unfinished review ends that review and marks its row `closing` in its own transaction.
From that commit on the ended review takes no result (`agent_hub.operations.release_records`) and no words from outside
(`review_runs.require_none`). What is left - the task's state, the stop of its sessions, their audit rows and frames,
which grow with the sessions of the task - is no part of the request: the job `release.review_close`
(`agent_hub.release.jobs`) runs `drain` every 30 seconds, after a restart of the hub first one interval (plus the job's
start offset, `agent_hub.jobs.runner`) after the start.

Not right after the answer: the closing holds the global audit lock, which the next request of the same person needs as
well, so it made exactly that request slower.

`drain` closes every marked review, each in a transaction of its own that also takes the mark away, so a task is closed
once. A failure is logged with the task's ID, keeps the mark for the next pass and stops no other closing.

Lock order as everywhere: the global audit lock, the task's row (`lock_task`), the review's row."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.db.pool import transaction
from agent_hub.sessions.effects import Effects

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.release")
BATCH = 100
"""The most tasks one drain closes; the job's next pass takes the rest."""

_CLOSING = "SELECT task_id FROM hub.release_review_run WHERE closing ORDER BY updated_at, task_id LIMIT %s"
"""The ended reviews whose task is still to be closed (`release_review_run_closing`)."""
_CLOSED = "UPDATE hub.release_review_run SET closing = false WHERE task_id = %s AND closing"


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
