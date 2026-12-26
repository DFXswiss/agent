"""The `session` frames of a push's `usage` items, built and sent after its answer (ADR-1191).

`agent_hub.usage.outbox.frame_later` collects the sessions of a push; after the commit `queue` hands them to the
notification worker (`agent_hub.notifications.signals.queue`), which builds one frame per session - its row, its newest
transition, its counters as `usage` and the task's totals as `task_usage` - and sends it to the org's browsers that may
read the workgroup. The device's answer never waits for these reads.

What a reader sees meanwhile: the counters are committed before the answer, so every read of the API (`usage` of
`GET /v1/tasks/{task}`) shows them from then on; an open browser shows the older figures until the frame arrives. The
frame is read when it is built, so it carries the figures of that moment, never those of an older push. It is not
durable: one lost with its process, or that could not be built (logged by the worker), is made up for by the next
`usage` item of the session, whose frame carries the totals and not a delta, or by the next read.

A module of its own: the worker's module reads sessions, whose model access imports `agent_hub.usage.outbox`.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from agent_hub.consumption.totals import usage_totals_of
from agent_hub.notifications import signals as worker
from agent_hub.sessions import rows
from agent_hub.sessions.effects import Effects

Wanted = dict[UUID, tuple[UUID, UUID]]
"""The sessions whose frame is wanted, each with its org and task."""


def queue(pending: Wanted) -> None:
    """Queue the frames of `pending` on the notification worker and forget them; a later call of the same push finds
    nothing left to queue. It runs no statement."""
    if not pending:
        return
    wanted = dict(pending)
    pending.clear()
    worker.queue(lambda context: publish(context.pool, wanted))


def publish(pool: Any, wanted: Wanted) -> None:
    """Build and send the `session` frames of `wanted` (module docstring) in one transaction of five statements for any
    number of sessions and tasks."""
    sessions = list(wanted)
    with pool.connection() as connection:
        frames = rows.session_frames(connection, sessions)
        usages = rows.usage_jsons(connection, sessions)
        totals = usage_totals_of(connection, sorted({task for _org, task in wanted.values()}, key=str))
    effects = Effects()
    for session, (org, task) in wanted.items():
        if frames[session]["session"] is None:
            continue  # a session removed since the commit has no frame
        data = {**frames[session], "usage": usages.get(session), "task_usage": totals[task]}
        effects.org_frame(org, "session", data)
    effects.flush()
