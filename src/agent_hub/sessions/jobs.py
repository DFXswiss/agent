"""Background jobs of the sessions area (ADR-027 section 4).

`sessions.first_start` runs at start, before the hub serves its first request (`at_start`), and every five seconds: it
starts the placed children whose start is missing (`agent_hub.sessions.first_start`).

`prompts.route_starts` stores the starts of the routing
(`agent_hub.sessions.prompts`, module docstring "Starts") of the main sessions that ended before the hub stored them
(ADR-1191, KONZEPT E-87).

The hub stores a start in the transaction that creates the next main session or ends its predecessor; a task whose
sessions ended before that (the history of a hub before migration `20261215234412_prompt_route_start`, which stored
only the starts after a failed session) gets them here, so `GET /v1/device/state` reads only the prompts from the
newest start on. Each pass takes the next `BATCH` tasks that have a main session that has not ended, in the order of
their IDs, from where the pass before stopped (the cursor lives in the process; after the last task it begins again),
and runs `record_starts` for each in a transaction of its own. A task already done costs a routing of its sessions
from its newest start on, so a repeated pass changes nothing and costs little. Several hub processes may run passes at
the same time: a start found twice is stored once.

`sessions.end_finished` ends the subagents whose job is done (`agent_hub.sessions.finished`, ADR-4700 point 5). The
events that can finish one wake it (`agent_hub.sessions.signals`); its interval is their safety net (KONZEPT E-105).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from agent_hub.jobs import Job
from agent_hub.sessions import finished, first_start, prompts

BATCH = 20
"""Tasks per pass."""
INTERVAL_SECONDS = 30.0
TASKS_SQL = (
    "SELECT DISTINCT task_id FROM hub.session WHERE depth = 0 AND state NOT IN ('stopped', 'failed') AND task_id > %s"
    " ORDER BY task_id LIMIT %s"
)
"""The next tasks with a main session that has not ended, after the cursor."""
_FIRST = UUID(int=0)


class _Cursor:
    """The last task of the newest pass of this process."""

    last: UUID = _FIRST


def route_starts_pass(context: Any) -> int:
    """One pass (module docstring); the number of rows of `hub.prompt_route_start` it really inserted."""
    with context.pool.connection() as connection:
        tasks = [row[0] for row in connection.execute(TASKS_SQL, (_Cursor.last, BATCH)).fetchall()]
    _Cursor.last = tasks[-1] if len(tasks) == BATCH else _FIRST
    stored = 0
    for task in tasks:
        with context.pool.connection() as connection, connection.transaction():
            stored += prompts.record_starts(connection, [task], context.clock())
    return stored


JOBS = [
    Job(
        first_start.JOB,
        first_start.JOB_SECONDS,
        first_start.run,
        initial_delay_seconds=first_start.JOB_SECONDS,
        at_start=True,
    ),
    Job("prompts.route_starts", INTERVAL_SECONDS, route_starts_pass, initial_delay_seconds=INTERVAL_SECONDS),
    Job(
        finished.JOB,
        finished.INTERVAL_SECONDS,
        finished.run,
        initial_delay_seconds=finished.INTERVAL_SECONDS,
        wakeable=True,
        spacing_seconds=finished.SPACING_SECONDS,
    ),
]
