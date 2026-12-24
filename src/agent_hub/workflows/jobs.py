"""Jobs of the workflows area (ADR-027 section 4; ADR-906 section 1, work package WM-02): `workflows.moves` finishes
the moves a change of configuration left to do; `workflows.topic_repair` repairs, once, what the previous hub code wrote
across organizations after the repair of migration `20261223193552_topic_per_org` (`agent_hub.workflows.topic_repair`).

A status that goes hands its tasks over (the container rule of ADR-906 section 12, invariant 1). The request that
archives a status, or gives a topic another workflow, moves at most `store.MOVE_MAX` tasks in its own transaction;
this job moves the rest, `store.MOVE_MAX` per transaction and `PASS_STEPS` transactions per pass, each with its audit
rows and frames, so no transaction holds task rows longer than one step takes. What is left to do is read from the
stored rows (an archived status with `move_to`, a topic's `mapping`), so a restart of the hub loses nothing. The job
is integrity of stored data: it runs whatever the feature switch says (ADR-906 section 12, invariant 10). Its moves
tell no watcher, by design (ADR-906 section 9): an administrative repoint of up to `store.MOVE_MAX` tasks per step, not
a status change a person made (`store._move_tasks`).
"""

from __future__ import annotations

import logging
from typing import Any

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.sessions.effects import Effects
from agent_hub.workflows import store, topic_repair

LOG = logging.getLogger("agent_hub.workflows")
MOVES_INTERVAL_SECONDS = 5.0
PASS_STEPS = 5
"""The steps of one pass: with `store.MOVE_MAX` tasks each, a pass moves at most 10 000 tasks."""


def moves(context: Any) -> int:
    """One pass; the number of tasks moved (logged when there were some)."""
    total = 0
    for _ in range(PASS_STEPS):
        effects = Effects()
        with transaction(context.pool) as connection:
            moved = store.continue_moves(connection, context.clock(), effects)
        effects.flush()
        if not moved:
            break
        total += moved
    if total:
        LOG.info("workflows.moves moved=%d", total)
    return total


JOBS = (
    Job("workflows.moves", MOVES_INTERVAL_SECONDS, moves),
    # the repair after the handover of migration `20261223193552_topic_per_org` (`agent_hub.workflows.topic_repair`)
    Job("workflows.topic_repair", topic_repair.INTERVAL_SECONDS, topic_repair.run),
)
