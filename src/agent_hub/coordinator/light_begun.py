"""Whether the light checks of a head the platform runs itself (`light.PLATFORM`) have begun (ADR-3419), as far as the
hub's records can tell: what the hub orders again (`agent_hub.cistart.jobs`) and what it names late
(`agent_hub.coordinator.store`) read the same answer here.

The hub keeps of the status `light.STATUS` its state and the time GitHub took its newest post (`hub.core_check`), never
its text: "waiting for Review 1", "queued" and "running" are all `pending`. The CI controller posts it again on every
change: when it takes the head, when the Review 1 releases it, when a check starts and when one ends. So the status
says that the checks have begun only when it was posted after the head's first clean Review 1, recorded for the head or
carried to it (then the time it was carried counts): before it, no light check is released but the ones an admin's start
past the review rule orders (`agent_hub.cistart.store`, ADR-4463), each once and never as the head's own. So an older
status, `pending` or final, says nothing about the checks the review releases. After it

- a final status says the checks ran, or that the controller gave the head up: it posts `error` for a head whose checks
  it ends because a newer head or a changed definition of the base superseded them (`agent_runner.ci.controller`,
  `_end_head`). A head that is no longer the pull request's is owed nothing. One that is checked again, as after a
  changed definition, gets a new `pending`, which then counts; until then, also if the controller stops in between, the
  `error` counts as begun;
- a `pending` one says so while it is younger than `PENDING_FOR_S`.

A controller starts no check again that passed or failed on the head, so where all of them ended before the review, an
order brings no new status. A final status older than the review therefore counts as well once a controller took a start
the hub ordered after that review: it has judged the head by then, and the wait ends after one order. A refused or
expired order and a member's start, which may name other checks, end no wait.

Within `PENDING_FOR_S` a queued check cannot be told from a running one. The job asks GitHub nothing."""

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
    reads one row of the unique index of `hub.core_check`, the head's reviews by `core_review_number` and, for a final
    status older than the review, the pull request's starts since that review by `ci_start_newest`, each as a scalar
    subquery and no `EXISTS` (ADR-1191)."""
    posted = "coalesce(c.started_at, c.read_at)"
    review = (
        f"(SELECT min(v.at) {review_source.HEAD_ROWS} AND v.run = 1 AND v.result = 'no_defect'"
        f" AND {review_source.row(records)})"
    )
    judged = (
        "(SELECT 1 FROM hub.ci_start j WHERE j.wg_id = (SELECT k.wg_id FROM hub.task k WHERE k.id = p.responsible_task)"
        " AND j.repo = (SELECT n.full_name FROM hub.core_repo n WHERE n.id = p.repo_id) AND j.number = p.number"
        f" AND j.created_at > {review} AND j.head_sha = p.head_sha AND j.state = 'taken' AND j.actor_id IS NULL"
        " LIMIT 1)"
    )
    # `<> 'pending'` is every final state, also the `error` of a head the controller gave up (module docstring)
    return (
        "(SELECT 1 FROM hub.core_check c WHERE c.repo_id = p.repo_id AND c.head_sha = p.head_sha"
        " AND c.kind = 'status' AND c.name = %(status)s"
        f" AND (({posted} > {review} AND (c.status <> 'pending' OR {posted} > %(pending)s))"
        f" OR (c.status <> 'pending' AND {judged} IS NOT NULL)) LIMIT 1)"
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
