"""The job of the urgency area (ADR-027 section 4; ADR-1148 sections 6 point 3 and 7): `urgency.sweep` every 60 seconds
ends the open holds of the sessions that ended (cause `ended`), in one transaction
(`agent_hub.urgency.store.end_ended`), and then, while the feature switch is on, stores the figures of every
organization with an open hold of a live session (`figures`, `store.keep_figures`) in a transaction of its own, so
`GET /v1/tasks/{task}` and `GET /v1/me/subscriptions/summary` read a figure at most about a minute old and compute none
(ADR-1191 section 4). The end runs whatever the feature switch says: a hold kept while the feature was on still ends
with its session."""

from __future__ import annotations

import logging
from typing import Any

from agent_hub.features import URGENCY_QUOTA_PAUSE
from agent_hub.jobs import Job
from agent_hub.orgs.logs import platform_state
from agent_hub.urgency import store

LOG = logging.getLogger("agent_hub.scheduler")
INTERVAL_SECONDS = 60.0


def figures(context: Any) -> int:
    """Store the figures of the organizations with an open hold (module docstring); how many organizations - none
    while the switch is off, when nothing is computed."""
    if not context.config.features.enabled(URGENCY_QUOTA_PAUSE):
        return 0
    now = context.clock()
    with context.pool.connection() as connection:
        # compute first, locking nothing; then one short upsert, so a request that begins a hold meanwhile never waits
        # for the rest of the pass (ADR-1191 section 3)
        with connection.transaction():
            platform = platform_state(connection, context.config.platform_root_key)
            computed = store.held_figures(connection, now, platform)
        with connection.transaction():
            return store.keep_figures(connection, computed, now)


def sweep(context: Any) -> int:
    """One pass; the number of holds it ended (logged when there were some)."""
    with context.pool.connection() as connection, connection.transaction():
        ended = store.end_ended(connection, context.clock())
    if ended:
        LOG.info("urgency.sweep ended=%d", ended)
    figures(context)
    return ended


JOBS = (Job("urgency.sweep", INTERVAL_SECONDS, sweep),)
