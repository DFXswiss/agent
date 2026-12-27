"""Whether the light checks of a head the platform runs itself (`light.PLATFORM`) have begun (ADR-3419), as far as the
hub's records can tell: what the hub orders again (`agent_hub.cistart.jobs`) and what it names late
(`agent_hub.coordinator.store`) read the same answer here.

The hub keeps of the status `light.STATUS` its state and the time GitHub took its newest post (`hub.core_check`), never
its text: "waiting for Review 1", "queued" and "running" are all `pending`. The CI controller posts it again on every
change: when it takes the head, when the Review 1 releases it, when a check starts and when one ends. So

- a final status says the checks ran;
- a `pending` one says so only when it was posted after the head's first clean Review 1 - before it, no check may start
  and the status only says that the controller had seen the head - and while it is younger than `PENDING_FOR_S`.

Within that time a queued check cannot be told from a running one. The job asks GitHub nothing."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.pulls import review_source

from . import light

PENDING_FOR_S = 7200
"""How long an unchanged `pending` status after the Review 1 counts as begun. A running check is silent from its start
to its end, at most the 90 minutes a CI VM works (`agent_runner.ci.definition.TIMEOUT_MAX`, ADR-1849), and a wait the
hub's retry schedule sets lasts at most an hour (`agent_runner.ci.area.BACKOFF_MAX_S`); a check that waits 15 minutes
for room already raises the alert `ci-platform-checks-wait`. So neither a running check nor a normally queued one stays
unchanged for two hours."""


def begun(records: bool) -> str:
    """The scalar subquery that is not NULL exactly when the light checks of the head of `p` have begun (module
    docstring), with the parameters of `params`; `records` is the switch `records_decide` (`review_source.row`). It
    reads one row of the unique index of `hub.core_check` and the head's reviews by `core_review_number`."""
    posted = "coalesce(c.started_at, c.read_at)"
    return (
        "(SELECT 1 FROM hub.core_check c WHERE c.repo_id = p.repo_id AND c.head_sha = p.head_sha"
        " AND c.kind = 'status' AND c.name = %(status)s AND (c.status <> 'pending'"
        f" OR ({posted} > %(pending)s AND {posted} > (SELECT min(v.at) {review_source.HEAD_ROWS} AND v.run = 1"
        f" AND v.result = 'no_defect' AND {review_source.row(records)}))) LIMIT 1)"
    )


def params(now: datetime) -> dict[str, Any]:
    """The parameters of `begun` at `now`."""
    return {"status": light.STATUS, "pending": now - timedelta(seconds=PENDING_FOR_S)}


ONE = {
    records: "SELECT 1 FROM hub.core_pull p WHERE p.repo_id = %(repo)s AND p.number = %(number)s"
    f" AND {begun(records)} IS NOT NULL"
    for records in (False, True)
}


def has_begun(connection: psycopg.Connection[Any], repo_id: UUID, number: int, now: datetime, *, records: bool) -> bool:
    """Whether the light checks of the head of one pull request have begun (module docstring)."""
    found = connection.execute(ONE[records], {**params(now), "repo": repo_id, "number": number}).fetchone()
    return found is not None
