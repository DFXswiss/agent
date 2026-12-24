"""The job of the urgency area (ADR-027 section 4; ADR-1148 sections 6 point 3 and 7): `urgency.sweep` every 60 seconds
ends the open holds of the sessions that ended (cause `ended`), one task per short transaction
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

from agent_hub.features import ADMIN_PRIVATE_ACCESSES, URGENCY_QUOTA_PAUSE
from agent_hub.jobs import Job
from agent_hub.notifications.rules import Notification, publish_rows
from agent_hub.orgs.logs import platform_state
from agent_hub.scheduler import settings as bound
from agent_hub.sessions.effects import Effects
from agent_hub.urgency import rule, store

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
            if context.config.features.enabled(ADMIN_PRIVATE_ACCESSES):  # ADR-1907; off, the former call
                computed = store.live_figures(connection, now, platform, admin=True)
            else:
                computed = store.live_figures(connection, now, platform)
        with connection.transaction():
            return store.keep_figures(connection, computed, now)


def switched_off(context: Any) -> int:
    """While the switch is off, end the open holds of live sessions (cause `switch_off`) and decide again for their
    sessions, one task per short transaction of its own, as the periodic review decides per session
    (`agent_hub.models.occasions.review`): the holds are read without a lock (`store.holds_by_task`), then each task's
    holds end (`store.end_task`, the task row locked once, then the audit) and `access.decide_again` decides for their
    sessions in the same transaction - the decision finds no hold, gives the walk's order, clears the session's wait and
    derives the task again. The job so holds a task row, the lock of the audit chain and the access lock only for the
    holds of one task at a time (ADR-1191 section 3); the frames and notifications of a task go out after its commit,
    and a task that fails is logged and stops no other. A decision no longer meets such a hold, so it reads nothing of
    the rule while the switch is off (ADR-1148 section 9 point 2). How many holds ended; none while the switch is on."""
    if context.config.features.enabled(URGENCY_QUOTA_PAUSE):
        return 0
    from agent_hub.models import access  # noqa: PLC0415 - the decision of the access imports this area

    bound.bind(context.config)
    ended = 0
    with context.pool.connection() as connection:
        for found in store.holds_by_task(connection, live=True):
            effects, notices = Effects(), list[Notification]()
            try:
                with connection.transaction():
                    now = context.clock()
                    done = store.end_task(connection, found, cause=rule.SWITCH_OFF, now=now)
                    if done:
                        sessions = [opened.session_id for opened in done]
                        access.decide_again(
                            connection,
                            sessions,
                            now,
                            trigger=access.TIMER,
                            effects=effects,
                            notices=notices,
                            after_answer=True,
                        )
            except Exception as error:
                failed = type(error).__name__
                LOG.warning("urgency.end_failed task=%s cause=%s error=%s", found[0].task_id, rule.SWITCH_OFF, failed)
                continue
            effects.flush()
            publish_rows(notices, context.pool)
            ended += len(done)
    return ended


def sweep(context: Any) -> int:
    """One pass; the number of holds it ended (logged when there were some)."""
    with context.pool.connection() as connection:
        ended = store.end_ended(connection, context.clock())
    ended += switched_off(context)
    if ended:
        LOG.info("urgency.sweep ended=%d", ended)
    figures(context)
    return ended


JOBS = (Job("urgency.sweep", INTERVAL_SECONDS, sweep),)
