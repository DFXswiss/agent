"""The job of the urgency area (ADR-027 section 4; ADR-1148 sections 6 point 3 and 7): `urgency.sweep` every 60 seconds
ends the open holds of the sessions that ended (cause `ended`), in one transaction
(`agent_hub.urgency.store.end_ended`), and then, while the feature switch is on, keeps the figures of every
organization with a live main session on its subscriptions (`figures`, `store.live_figures`, `store.keep_figures`):
computed in a transaction that locks nothing, stored in one short upsert of its own. The decisions of the rule
(`agent_hub.urgency.rule.Kept`), `GET /v1/tasks/{task}` and `GET /v1/me/subscriptions/summary` read that figure, at most
about a minute old, and compute none (ADR-1191 section 4). The end runs whatever the feature switch says: a hold kept
while the feature was on still ends with its session. While the switch is off the job also ends the open holds of live
sessions (cause `switch_off`) and decides again for their sessions (`switched_off`), so no decision reads anything of
the rule while the switch is off."""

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
    """Keep the figures of the organizations with a live main session on their subscriptions (module docstring); how
    many organizations - none while the switch is off, when nothing is computed."""
    if not context.config.features.enabled(URGENCY_QUOTA_PAUSE):
        return 0
    now = context.clock()
    with context.pool.connection() as connection:
        # compute first, locking nothing; then one short upsert, so a request that begins a hold meanwhile never waits
        # for the rest of the pass (ADR-1191 section 3)
        with connection.transaction():
            platform = platform_state(connection, context.config.platform_root_key)
            computed = store.live_figures(connection, now, platform)
        with connection.transaction():
            return store.keep_figures(connection, computed, now)


def switched_off(context: Any) -> int:
    """While the switch is off, end the open holds of live sessions (cause `switch_off`, `store.end_switched_off`) and
    then decide again for those sessions through the path of every reported fact (`occasions.reported`, a transaction
    of its own that locks the task rows first): the decision finds no hold, gives the walk's order, clears the
    session's wait and derives the task again. A decision no longer meets such a hold, so it reads nothing of the rule
    while the switch is off (ADR-1148 section 9 point 2). How many holds ended; none while the switch is on."""
    if context.config.features.enabled(URGENCY_QUOTA_PAUSE):
        return 0
    from agent_hub.models import access, occasions  # noqa: PLC0415 - the decision of the access imports this area

    now = context.clock()
    with context.pool.connection() as connection, connection.transaction():
        sessions = store.end_switched_off(connection, now)
    if sessions:
        occasions.reported(context, sorted(set(sessions)), now, trigger=access.TIMER)
    return len(sessions)


def sweep(context: Any) -> int:
    """One pass; the number of holds it ended (logged when there were some)."""
    with context.pool.connection() as connection, connection.transaction():
        ended = store.end_ended(connection, context.clock())
    ended += switched_off(context)
    if ended:
        LOG.info("urgency.sweep ended=%d", ended)
    figures(context)
    return ended


JOBS = (Job("urgency.sweep", INTERVAL_SECONDS, sweep),)
