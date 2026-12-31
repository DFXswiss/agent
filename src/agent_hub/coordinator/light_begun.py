"""Whether the light checks of a head the platform runs itself (`light.PLATFORM`) have begun (ADR-3419), as far as the
hub's records can tell: what the hub orders again (`agent_hub.cistart.jobs`) and what it names late
(`agent_hub.coordinator.store`) read the same answer here.

The CI controller reports the aggregate `light.STATUS` as a commit status, as a check run of the platform's App, or as
both (ADR-871 section 10, the setting `reports` of a repository). The checks have begun when either says so.

The hub keeps of the status its state and the time GitHub took its newest post (`hub.core_check`), never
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

Of the check runs of that name the newest of the head decides, by GitHub's ID, and only one the platform's own App
wrote: the mirror names the App (`hub.gh_check_run`), `hub.core_check` does not. One that is `queued` has not begun,
whenever it was made. One that ended counts like a final status, at the time GitHub names for its end (`as_of`). An
older run that was left unfinished says nothing beside a newer one.

One that is `in_progress` has begun, whenever it started. The two rules of time a `pending` status needs would be wrong
for it: a check run keeps its start while its words change, so an aggregate that began before the review, by an admin's
start, or that takes longer than `PENDING_FOR_S` over several checks would read as not begun. What the rules are for
holds without them:

- a `pending` status from before the review may only say that the head waits. A check run says that itself: the
  aggregate of a head that waits for its review is `queued`. One that runs from an admin's start is `queued` again, or
  ended, once the checks that start named are over, and is judged by that then;
- a `pending` status may be the last word of a controller that stopped. An unfinished check run of such a one is ended
  or replaced, never left as the newest: a device's controller ends what no head of its own reports at its first poll
  after a restart (`agent_runner.ci.controller`, `_tidy_runs`); where none asks any more, the hub leads after
  `lead.SILENT` and checks the head itself, so its own newer check run decides, which it keeps true in every pass, and
  it ends the one that was left (`agent_hub.cicontrol.checkruns`). A check that hangs is ended by the time limit of its
  CI VM.

A controller starts no check again that passed or failed on the head, so where all of them ended before the review, an
order brings no new report. A final one older than the review therefore counts as well once a controller took a start
the hub ordered after that review: it has judged the head by then, and the wait ends after one order. A refused or
expired order and a member's start, which may name other checks, end no wait.

Within `PENDING_FOR_S` a queued check cannot be told from a running one by a status. The job asks GitHub nothing."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.dfx_app import display
from agent_hub.pulls import review_source

from . import light

PENDING_FOR_S = 7200
"""How long an unchanged `pending` status after the Review 1 counts as begun; a check run needs no such bound (module
docstring). A running check is silent from its start to its end, at most the 90 minutes a CI VM works
(`agent_runner.ci.definition.TIMEOUT_MAX`, ADR-1849), and a wait the hub's retry schedule sets lasts at most an hour
(`agent_runner.ci.area.BACKOFF_MAX_S`); a check that waits 15 minutes for room already raises the alert
`ci-platform-checks-wait`. So the status of neither a running check nor a normally queued one stays unchanged for two
hours: the controller posts it again on every change."""


def begun(records: bool) -> str:
    """The scalar subquery that is not NULL exactly when the light checks of the head of `p` have begun (module
    docstring), with the parameters of `params`; `records` is the switch `records_decide` (`review_source.row`). It
    reads one row of the unique index of `hub.core_check`, where that says nothing the newest own check run of the name
    among the head's (`gh_check_run_head`), the head's reviews by `core_review_number` and, for a final report older
    than the review, the pull request's starts since that review by `ci_start_newest`, each as a scalar subquery and no
    `EXISTS` (ADR-1191)."""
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
    posted, final = "coalesce(c.started_at, c.read_at)", "c.status <> 'pending'"
    of_status = f"(({posted} > {review} AND ({final} OR {posted} > %(pending)s)) OR ({final} AND {judged} IS NOT NULL))"
    of_run = f"(g.status = 'in_progress' OR (g.status = 'completed' AND (g.as_of > {review} OR {judged} IS NOT NULL)))"
    status = (
        "(SELECT 1 FROM hub.core_check c WHERE c.repo_id = p.repo_id AND c.head_sha = p.head_sha"
        " AND c.kind = 'status' AND c.name = %(status)s"
        f" AND {of_status} LIMIT 1)"
    )
    run = (
        "(SELECT 1 FROM (SELECT g.status, g.as_of FROM hub.gh_check_run g"
        " WHERE g.repository_id = (SELECT m.github_id FROM hub.core_repo m WHERE m.id = p.repo_id)"
        " AND g.head_sha = p.head_sha"
        " AND g.owner = (SELECT lower(split_part(m.full_name, '/', 1)) FROM hub.core_repo m WHERE m.id = p.repo_id)"
        " AND g.app_id = %(app)s AND g.name = %(status)s ORDER BY g.id DESC LIMIT 1) g"
        f" WHERE {of_run})"
    )
    return f"coalesce({status}, {run})"


def params(now: datetime) -> dict[str, Any]:
    """The parameters of `begun` at `now`."""
    return {"status": light.STATUS, "app": display.app()[0], "pending": now - timedelta(seconds=PENDING_FOR_S)}


ONE = {
    records: "SELECT 1 FROM hub.core_pull p WHERE p.repo_id = %(repo)s AND p.number = %(number)s"
    f" AND {begun(records)} IS NOT NULL"
    for records in (False, True)
}


def has_begun(connection: psycopg.Connection[Any], repo_id: UUID, number: int, now: datetime, *, records: bool) -> bool:
    """Whether the light checks of the head of one pull request have begun (module docstring)."""
    found = connection.execute(ONE[records], {**params(now), "repo": repo_id, "number": number}).fetchone()
    return found is not None
