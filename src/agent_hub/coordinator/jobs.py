"""The job of the working mode `coordinator` (ADR-1417 section 2): `coordinator.sweep`, every `SWEEP_INTERVAL_SECONDS`,
decides every task with the mode on (`store.candidates`, at most `SWEEP_LIMIT` per pass, going on after the last task
of the pass before), each in a transaction of its own (`store.step`), so it holds no row a request needs longer than
one decision (ADR-1191 section 3). A new job is told to the device of the task's newest main session after the
commit (the hint `notice_now`, ADR-1316 P4); the device fetches it with `GET /v1/device/notices`. A job no session can
take starts a main session (`store.wake`), whose placement hints go out after the same commit. A task whose
decision fails is logged with its ID and its transaction rolled back; the pass goes on with the next task. A decision
that writes only tries the global audit lock and is tried again while another transaction holds it, at the latest by the
next pass (`agent_hub.audit.steps`), so the job waits for no other writer; one that changes nothing never takes it.
While the hub leads every pull request (switch `hub_leads_pulls`), a pass first switches the mode on for the tasks whose
open pull requests nobody leads (`enrol`), so the same pass decides them.
"""

from __future__ import annotations

import logging
from functools import partial
from typing import Any
from uuid import UUID

from agent_hub.audit.steps import Connection, Steps
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.sessions.effects import Effects

from . import enrol, store, writes

LOG = logging.getLogger("agent_hub.coordinator")
SWEEP_INTERVAL_SECONDS = 60.0
SWEEP_LIMIT = 500
_after: list[UUID] = [store.FIRST]
"""The last task of the pass before: the next pass goes on after it (`store.candidates`), so with more than
`SWEEP_LIMIT` tasks every task is decided in turn. A position of this process only, never a fact: a new process starts
at the first task."""


def sweep(context: Any) -> int:
    """One pass (module docstring); the number of devices told of a new job."""
    now = context.clock()
    if store.leads(context.config.features):
        enrol.enrol(context)
    with transaction(context.pool) as connection:
        tasks = store.candidates(connection, SWEEP_LIMIT, _after[0])
    _after[0] = tasks[-1] if tasks else store.FIRST
    told = 0
    steps = Steps(context.pool, "coordinator.sweep")

    def decide(connection: Connection, task_id: UUID) -> tuple[store.Stepped | None, Effects]:
        effects = Effects()  # the hints of a session the wake started (`store.wake`), sent after the commit
        stepped = store.step(
            connection,
            task_id,
            now,
            context.config.features,
            online_seconds=context.config.device_online_seconds,
            effects=effects,
        )
        return stepped, effects

    left: tuple[store.Stepped | None, Effects] = (None, Effects())  # a decision left to the next pass
    for task_id in tasks:
        try:
            stepped, effects = steps.run(partial(decide, task_id=task_id), left)
        except Exception:  # one task's failure is logged with its ID and never stops the others' decisions
            LOG.exception("coordinator.sweep task=%s failed", task_id)
            continue
        if stepped is not None and stepped.device is not None:
            effects.hint(stepped.device, NOTICE_HINT, {})
            told += 1
        effects.flush()
    return told


JOBS = (Job("coordinator.sweep", SWEEP_INTERVAL_SECONDS, sweep), *writes.JOBS)
"""The decisions of the machine, and the hub's own GitHub writes of the mode (`writes`, owner decision of
2026-12-21); the hub discovers jobs only here."""
