"""Jobs of the workflows area (ADR-027 section 4; ADR-906 section 1, work package WM-02): `workflows.moves` moves the
tasks a change of configuration left to it; `workflows.topic_repair` repairs, once, what the previous hub code wrote
across organizations after the repair of migration `20261223193552_topic_per_org` (`agent_hub.workflows.topic_repair`).

A status that goes hands its tasks over (the container rule of ADR-906 section 12, invariant 1). The request that
archives a status, or gives a topic another workflow, records the move of the tasks concerned in its own transaction
and moves none (inventory V-PR2190-b); this job carries the moves out in small steps, each with its audit rows and
frames (`agent_hub.workflows.moves`). What is left to do is read from the stored rows (`hub.topic_move`, an archived
status with `move_to`, a topic's `mapping`), so a restart of the hub loses nothing. The job is integrity of stored data:
it runs whatever the feature switch says (ADR-906 section 12, invariant 10). Its moves tell no watcher and run no rule,
by design (ADR-906 sections 8 and 9): an administrative repoint, not a status change a person made.
"""

from __future__ import annotations

from agent_hub.jobs import Job
from agent_hub.workflows import moves, topic_repair

JOBS = (
    Job("workflows.moves", moves.INTERVAL_SECONDS, moves.run),
    # the repair after the handover of migration `20261223193552_topic_per_org` (`agent_hub.workflows.topic_repair`)
    Job("workflows.topic_repair", topic_repair.INTERVAL_SECONDS, topic_repair.run),
)
