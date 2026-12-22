"""The job `subscriptions.prepare_courses` (ADR-1191 section 4; `agent_hub.subscriptions.courses`): each user's course
of "net free" for the four steps of the web, computed outside any request and stored, so `GET
/v1/me/subscriptions/summary` only reads it.

A pass (every `PASS_SECONDS`, the step of the samples) prepares every active user, one after the other; per user and
step one transaction of `REPEATABLE READ` reads the rows and the samples of the course as the request read them
(`agent_hub.subscriptions.summary.course_rows`, `history.operator_rows`), the samples one record at a time
(`history.own_rows_by_record`, `history.shared_rows_by_record`), so every statement stays within 100 ms at 200
subscriptions over 90 days. The course is computed after that transaction with the request's former code
(`agent_hub.subscriptions.summary.course_for`) and stored in a short transaction of its own (`courses.store`). The
sealed names of the records (`names` of the request) never reach the hub's storage, so the course is computed without
them: a record takes the samples of a token file named like it in the request's other figures, not in its course. A
user whose course fails is logged and skipped; the pass goes on with the next one.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.features import MULTI_AGENT
from agent_hub.orgs.logs import platform_state
from agent_hub.subscriptions import courses, history, summary

LOG = logging.getLogger("agent_hub.subscriptions")

USERS = "SELECT id FROM hub.principal WHERE kind = 'user' AND disabled_at IS NULL ORDER BY id"
"""The users whose course a pass prepares: every active user (one row each, through the primary key's order)."""


def prepare_user(context: Any, user: UUID, now: datetime) -> None:
    """Prepare and store the course of `user` at `now` for every step of `courses.STEPS`."""
    programs = context.config.features.enabled(MULTI_AGENT)
    for step in courses.STEPS:
        span = courses.window(step, now)
        with transaction(context.pool) as connection:
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            platform = platform_state(connection, context.config.platform_root_key)
            found = summary.course_rows(connection, user, summary.Query({}, None), platform, now, programs=programs)
            files = [history.operator_rows(connection, org, span) for org in found.orgs]
            own = history.own_rows_by_record(connection, user, span, families=programs)
            if found.usable:
                own += history.shared_rows_by_record(connection, [shared.id for shared in found.usable], span)
        charts = summary.course_for(summary.Inputs(found.rows, own, files), span, now)
        with transaction(context.pool) as connection:
            courses.store(connection, user, span, now, charts)


def prepare_courses(context: Any) -> int:
    """One pass on the hub clock (module docstring); the number of users prepared."""
    now = context.clock()
    with transaction(context.pool) as connection:
        users = [row[0] for row in connection.execute(USERS).fetchall()]
    done = 0
    for user in users:
        try:
            prepare_user(context, user, now)
        except Exception as failure:  # one user's failure never stops the others' courses
            LOG.warning("subscriptions.prepare_courses user_id=%s failed: %s", user, type(failure).__name__)
            continue
        done += 1
    return done
