"""The hub's own start of the light checks a CI controller owes a head (ADR-3419): the job `cistart.owed`; and the end
of every open start no controller can take any more: the job `cistart.ended`.

Where the platform runs the light checks of a repository itself (`light.PLATFORM`), the CI controller of a device starts
them on the clean Review 1 record of the head, and the hub plans no GitHub workflow (`agent_hub.prflow.plan`). When the
controller does not start them, nothing else would: so every `INTERVAL_SECONDS` one pass orders the start of every head
that is owed one (`OWED`), as an open start without an actor (`store.order`, `hub.ci_start`), which the controller takes
on its next poll when it follows the head already, else (after its restart or a failed read) one poll after it does.
That holds while the start stands on the page the controller reads; when more wait than fit, it waits for its turn
there (`store.TURN_S`). The order says "the light checks": which these are the controller reads from the definition on
the base, so it never starts a heavy check (`store.open_starts`). A head is owed one when

- its pull request is open in a listed, coordinated repository of `light.PLATFORM`, has a responsible task, whose
  workgroup the start belongs to, and no conflict with its base;
- its Review 1 found no defect, for exactly this head and from the source that counts (`review_source.row`), whether
  recorded for the head or carried to it, and is older than `OWED_AFTER_S`, so the controller's own start comes first;
- its light checks have not begun: the aggregate `light.STATUS`, a commit status or a check run of the platform's App,
  is missing, was last posted before the Review 1 (a final one only until a controller took one order made since), is a
  check run that is still queued, or is a status that has been pending without a change for longer than any check runs
  (`light_begun`; the job asks GitHub nothing);
- no start of the head is under way, but for one the hub refused before ADR-4463 (`store`, "A start of a member beside
  them"), which may wait for an hour and starts what it orders beside this one: none open, and
  in the task's workgroup none that ended `refused` within `store.OPEN_FOR_S` or `taken` within `AGAIN_AFTER_S`, both
  counted from the end. An unanswered start is over after `store.OPEN_FOR_S` (`expired`), so the start is ordered again
  for as long as the checks have not begun and the head stays the same.

Each start is a transaction of its own, which asks the whole condition again for its head once it holds the lock of the
pull request's starts, in the statement that stores the start (`order`, `STILL`): a member's start, a push or a
withdrawn review since the pass began leaves no second and no stale start.

The job `cistart.ended` ends the open starts whose pull request closed (`not_open`), whose head was pushed over
(`not_the_head`) or that no controller took within `store.OPEN_FOR_S` (`expired`), a member's as well as the hub's own,
each in a transaction of its own (`store.end_outdated`). Such an end is no `refused` and no `taken`, so it holds back no
new order of the head.

Both jobs run where the starts themselves exist (`ci_start_action`, without which no controller reads one) and have no
switch of their own."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from agent_hub.coordinator import light, light_begun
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
"""The most starts one pass of either job orders or ends; the next pass goes on."""


def _owed(records: bool, only: str = "") -> str:
    """The heads owed a start (module docstring), with the further condition `only`; `records` is the switch
    `records_decide`."""
    return (
        "SELECT p.org_id, t.wg_id, r.full_name, p.number, p.head_sha"
        " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.state = 'open'"
        " JOIN hub.task t ON t.id = p.responsible_task AND t.org_id = p.org_id"
        f" WHERE r.full_name = ANY(%(repos)s::text[]) AND r.unlisted_at IS NULL AND r.coordinated{only}"
        " AND p.review1_result = 'no_defect' AND p.review1_head_sha = p.head_sha"
        f" AND (SELECT max(v.at) {review_source.HEAD_ROWS} AND v.run = 1 AND v.result = p.review1_result"
        f"   AND {review_source.row(records)}) <= %(reviewed)s"
        " AND (p.mergeable = 'conflict' AND p.mergeable_current AND p.mergeable_head_sha = p.head_sha) IS NOT TRUE"
        f" AND {light_begun.begun(records)} IS NULL"
        " AND (SELECT 1 FROM hub.ci_start o WHERE o.org_id = p.org_id AND o.repo = r.full_name"
        "   AND o.number = p.number AND o.head_sha = p.head_sha AND o.state = 'open' AND o.created_at > %(open)s"
        "   AND NOT (o.past_review OR o.by_admin) LIMIT 1) IS NULL"
        " AND (SELECT 1 FROM hub.ci_start s WHERE s.wg_id = t.wg_id AND s.repo = r.full_name"
        "   AND s.number = p.number AND s.created_at > %(created)s AND s.head_sha = p.head_sha"
        "   AND ((s.state = 'refused' AND s.ended_at > %(open)s) OR (s.state = 'taken' AND s.ended_at > %(taken)s))"
        "   AND NOT (s.past_review OR s.by_admin) LIMIT 1) IS NULL"
        " ORDER BY p.repo_id, p.number LIMIT %(limit)s"
    )


OWED = {records: _owed(records) for records in (False, True)}
"""The heads owed a start, by whether the switch `records_decide` is on: the open pull requests of the few repositories
of `light.PLATFORM` (`core_pull_open_number`), each with one lookup of its reviews (`core_review_number`), its status
(the unique index of `core_check`), its check runs where the status says nothing (`gh_check_run_head`) and its starts
(`ci_start_open_head`, `ci_start_newest`). Each lookup is a scalar
subquery and no `EXISTS`, which the planner may turn into a join that reads the workgroup's whole history of starts
(ADR-1191). The review is that of `review_source.held`, with its time. A start ends at most `store.OPEN_FOR_S` after it
was created, so one that ended within `store.OPEN_FOR_S` was created within twice that time: this bound (`created`)
keeps the lookup of the ended starts on the newest entries of its index and leaves none out."""
STILL = {
    records: _owed(
        records,
        " AND r.org_id = %(org)s AND r.full_name = %(repo)s AND p.number = %(number)s AND p.head_sha = %(head)s"
        " AND t.wg_id = %(wg)s",
    )
    for records in (False, True)
}
"""`OWED` for one head and the workgroup its start would belong to."""
ORDER = {records: store.insert_owed(STILL[records]) for records in (False, True)}
"""The start of that head, stored only while it is owed one."""


def params(now: Any) -> dict[str, Any]:
    """The parameters of `OWED` at `now`."""
    return light_begun.params(now) | {
        "repos": list(light.PLATFORM),
        "reviewed": now - timedelta(seconds=OWED_AFTER_S),
        "open": now - timedelta(seconds=store.OPEN_FOR_S),
        "created": now - timedelta(seconds=2 * store.OPEN_FOR_S),
        "taken": now - timedelta(seconds=AGAIN_AFTER_S),
        "limit": PASS_LIMIT,
    }


def order(connection: Any, head: tuple[Any, ...], now: Any, *, records: bool) -> bool:
    """Order the start of `head`, a row of `OWED`; False when it is owed none any more (module docstring)."""
    org, wg, repo, number, sha = head
    asked = params(now) | {"org": org, "wg": wg, "repo": repo, "number": number, "head": sha}
    names = light.PLATFORM[repo]
    return store.order(
        connection, ORDER[records], asked, org=org, wg=wg, repo=repo, number=number, checks=names, now=now
    )


def sweep(context: Any) -> int:
    """One pass (module docstring); the number of starts ordered."""
    switches = context.config.features
    if not switches.enabled(CI_START_ACTION):
        return 0
    now, records = context.clock(), switches.enabled(RECORDS_DECIDE)
    with transaction(context.pool) as connection:
        owed = connection.execute(OWED[records], params(now)).fetchall()
    ordered = 0
    for head in owed:
        _org, _wg, repo, number, sha = head
        try:
            with transaction(context.pool) as connection:
                made = order(connection, head, now, records=records)
        except Exception:  # one head's failure is logged and never stops the others' starts
            LOG.exception("cistart.owed repo=%s number=%d failed", repo, number)
            continue
        if made:
            ordered += 1
            LOG.warning("cistart.owed repo=%s number=%d head=%s: light checks not started", repo, number, sha)
    return ordered


def end_outdated(context: Any) -> int:
    """One pass of `cistart.ended` (module docstring); the number of starts ended."""
    if not context.config.features.enabled(CI_START_ACTION):
        return 0
    now = context.clock()
    with transaction(context.pool) as connection:
        found = store.outdated(connection, now, PASS_LIMIT)
    ended = 0
    for start in found:
        try:
            with transaction(context.pool) as connection:
                state = store.end_outdated(connection, start, now)
        except Exception:  # one start's failure is logged and never stops the others' ends
            LOG.exception("cistart.ended start=%s failed", start)
            continue
        if state is not None:
            ended += 1
            LOG.info("cistart.ended start=%s state=%s", start, state)
    return ended


JOBS = (Job("cistart.owed", INTERVAL_SECONDS, sweep), Job("cistart.ended", INTERVAL_SECONDS, end_outdated))
"""The hub discovers jobs only here."""
