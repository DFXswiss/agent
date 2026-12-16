"""The job of the working mode `coordinator` (ADR-1417 section 2): `coordinator.sweep`, every `SWEEP_INTERVAL_SECONDS`,
decides every task with the mode on (`store.candidates`, at most `SWEEP_LIMIT` per pass, the one decided longest ago
first), each in a transaction of its own (`store.step`), so it holds no row a request needs longer than one decision
(ADR-1191 section 3). A new job is told to the device of the task's newest main session after the commit (the hint
`notice_now`, ADR-1316 P4); the device fetches it with `GET /v1/device/notices`.
"""

from __future__ import annotations

from typing import Any

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.sessions.effects import Effects

from . import store

SWEEP_INTERVAL_SECONDS = 60.0
SWEEP_LIMIT = 500


def sweep(context: Any) -> int:
    """One pass (module docstring); the number of devices told of a new job."""
    now = context.clock()
    with transaction(context.pool) as connection:
        tasks = store.candidates(connection, SWEEP_LIMIT)
    told = 0
    for task_id in tasks:
        with transaction(context.pool) as connection:
            stepped = store.step(connection, task_id, now, context.config.features)
        if stepped is not None and stepped.device is not None:
            effects = Effects()
            effects.hint(stepped.device, NOTICE_HINT, {})
            effects.flush()
            told += 1
    return told


JOBS = (Job("coordinator.sweep", SWEEP_INTERVAL_SECONDS, sweep),)
