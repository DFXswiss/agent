"""The job of the urgency area (ADR-027 section 4; ADR-1148 section 6 point 3): `urgency.sweep` every 60 seconds ends
the open holds of the sessions that ended (cause `ended`), in one transaction (`agent_hub.urgency.store.end_ended`).
It runs whatever the feature switch says: a hold kept while the feature was on still ends with its session."""

from __future__ import annotations

import logging
from typing import Any

from agent_hub.jobs import Job
from agent_hub.urgency import store

LOG = logging.getLogger("agent_hub.scheduler")
INTERVAL_SECONDS = 60.0


def sweep(context: Any) -> int:
    """One pass; the number of holds it ended (logged when there were some)."""
    with context.pool.connection() as connection, connection.transaction():
        ended = store.end_ended(connection, context.clock())
    if ended:
        LOG.info("urgency.sweep ended=%d", ended)
    return ended


JOBS = (Job("urgency.sweep", INTERVAL_SECONDS, sweep),)
