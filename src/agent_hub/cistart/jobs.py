"""The hub's own start of the light checks a CI controller owes a head (ADR-3419): the job `cistart.owed`.

Where the platform runs the light checks of a repository itself (`light.PLATFORM`), the CI controller of a device starts
them on the clean Review 1 record of the head, and the hub plans no GitHub workflow (`agent_hub.prflow.plan`). When the
controller does not start them, nothing else would: so every `INTERVAL_SECONDS` one pass orders the start of every head
that is owed one (`OWED`), as a member's start of those checks by name (`store.order`, `hub.ci_start`), which the
controller takes on its next poll. A head is owed one when

- its pull request is open in a listed, coordinated repository of `light.PLATFORM`, has a responsible task, whose
  workgroup the start belongs to, and no conflict with its base;
- its Review 1 found no defect, for exactly this head and from the source that counts (`review_source.row`), whether
  recorded for the head or carried to it, and is older than `OWED_AFTER_S`, so the controller's own start comes first;
- the aggregate status `light.STATUS`, which the controller posts once it took the head, is not among the statuses
  GitHub delivered for it (`hub.core_check`; the job asks GitHub nothing);
- no start of the head is under way: none open, none refused within `store.OPEN_FOR_S`, none taken within
  `AGAIN_AFTER_S`. An unanswered start is over after `store.OPEN_FOR_S` (`expired`), so the start is ordered again
  for as long as the checks are missing and the head stays the same.

Each start is a transaction of its own. The job runs where the starts themselves exist (`ci_start_action`, without which
no controller reads one) and has no switch of its own."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from agent_hub.coordinator import light
from agent_hub.db.pool import transaction
from agent_hub.features import CI_START_ACTION, RECORDS_DECIDE
from agent_hub.jobs import Job
from agent_hub.pulls import review_source

from . import store

LOG = logging.getLogger("agent_hub.cistart")
INTERVAL_SECONDS = 60.0
OWED_AFTER_S = 120
"""How long after the clean Review 1 the controller has for its own start (`prflow.start.START_SECONDS` for the
repositories whose light checks run on GitHub)."""
AGAIN_AFTER_S = 600
"""How long after a start was taken the controller has to post `light.STATUS`."""
PASS_LIMIT = 100
OWED = {
    records: "SELECT p.org_id, t.wg_id, r.full_name, p.number, p.head_sha"
    " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.state = 'open'"
    " JOIN hub.task t ON t.id = p.responsible_task AND t.org_id = p.org_id"
    " WHERE r.full_name = ANY(%(repos)s::text[]) AND r.unlisted_at IS NULL AND r.coordinated"
    " AND p.review1_result = 'no_defect' AND p.review1_head_sha = p.head_sha"
    f" AND (SELECT max(v.at) {review_source.HEAD_ROWS} AND v.run = 1 AND v.result = p.review1_result"
    f"   AND {review_source.row(records)}) <= %(reviewed)s"
    " AND (p.mergeable = 'conflict' AND p.mergeable_current AND p.mergeable_head_sha = p.head_sha) IS NOT TRUE"
    " AND (SELECT 1 FROM hub.core_check c WHERE c.repo_id = p.repo_id AND c.head_sha = p.head_sha"
    "   AND c.kind = 'status' AND c.name = %(status)s LIMIT 1) IS NULL"
    " AND (SELECT 1 FROM hub.ci_start o WHERE o.org_id = p.org_id AND o.repo = r.full_name"
    "   AND o.number = p.number AND o.head_sha = p.head_sha AND o.state = 'open' AND o.created_at > %(open)s"
    "   LIMIT 1) IS NULL"
    " AND (SELECT 1 FROM hub.ci_start s WHERE s.wg_id = t.wg_id AND s.repo = r.full_name"
    "   AND s.number = p.number AND s.created_at > %(open)s AND s.head_sha = p.head_sha"
    "   AND (s.state = 'refused' OR s.ended_at > %(taken)s) LIMIT 1) IS NULL"
    " ORDER BY p.repo_id, p.number LIMIT %(limit)s"
    for records in (False, True)
}
"""The heads owed a start (module docstring), by whether the switch `records_decide` is on: the open pull requests of
the few repositories of `light.PLATFORM` (`core_pull_open_number`), each with one lookup of its reviews
(`core_review_number`), its status (the unique index of `core_check`) and its starts (`ci_start_open_head`,
`ci_start_newest`). Each lookup is a scalar subquery and no `EXISTS`, which the planner may turn into a join that reads
the workgroup's whole history of starts (ADR-1191). The review is that of `review_source.held`, with its time."""


def params(now: Any) -> dict[str, Any]:
    """The parameters of `OWED` at `now`."""
    return {
        "repos": list(light.PLATFORM),
        "reviewed": now - timedelta(seconds=OWED_AFTER_S),
        "status": light.STATUS,
        "open": now - timedelta(seconds=store.OPEN_FOR_S),
        "taken": now - timedelta(seconds=AGAIN_AFTER_S),
        "limit": PASS_LIMIT,
    }


def sweep(context: Any) -> int:
    """One pass (module docstring); the number of starts ordered."""
    switches = context.config.features
    if not switches.enabled(CI_START_ACTION):
        return 0
    now = context.clock()
    with transaction(context.pool) as connection:
        owed = connection.execute(OWED[switches.enabled(RECORDS_DECIDE)], params(now)).fetchall()
    ordered = 0
    for org, wg, repo, number, head in owed:
        try:
            with transaction(context.pool) as connection:
                made = store.order(
                    connection,
                    org=org,
                    wg=wg,
                    repo=repo,
                    number=number,
                    head_sha=head,
                    checks=light.PLATFORM[repo],
                    now=now,
                )
        except Exception:  # one head's failure is logged and never stops the others' starts
            LOG.exception("cistart.owed repo=%s number=%d failed", repo, number)
            continue
        if made:
            ordered += 1
            LOG.warning("cistart.owed repo=%s number=%d head=%s: light checks not started", repo, number, head)
    return ordered


JOBS = (Job("cistart.owed", INTERVAL_SECONDS, sweep),)
"""The hub discovers jobs only here."""
