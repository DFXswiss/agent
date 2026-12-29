"""Auto-merge decides a refusal for the missing permission `workflows` again once the installation grants it (ADR-1759
section 3, ADR-1660 amendment of 2026-12-28).

GitHub refuses a merge whose head changes a workflow file while the App's installation lacks the permission `workflows`;
the hub's merge executor ends that request `refused` with `workflows_permission_missing`
(`agent_hub.merging.policy.WORKFLOWS_REFUSED`), and auto-merge keeps the facts of the refused attempt, as with every
refusal of the head (`store.HEAD_REFUSALS`), so it orders again only on new facts. A grant of the permission is no new
fact of the pull request: without this module such a link would wait with the same head and facts until a person acts.

The job `dfx_app.verify` reads the grant of every installation it verifies from memory (`DfxAppProvider.granted_levels`,
no call to GitHub) and calls `decide_again` once for each account whose level became `write`, with the time of the
verification that found the grant (`jobs.verify`). That clears the facts key of exactly the states that wait with the
facts of their own last attempt (`State.ordered`) whose request the executor refused with `workflows_permission_missing`
before the grant, in a repository of that account - whatever reason a report shows meanwhile (a check that runs, an
unread report): a waiting state keeps its facts key only after a refusal (`store._against_head`), and the same facts
coming back would otherwise put it back to `refused` for good (`store._facts`). It is the effect an `outdated` attempt
has (`store._outcome`): the next decision of the link orders again on the same facts. A link still `merging` on such a
request (the hub's decision has not taken the refusal over yet) is reported (`Run.transit`), so the job keeps the grant
for its next pass. Nothing else is touched: no other refusal, no attempt that is open or handed over (its request stays
in the queue), no stopped link, no facts key of any other state, no request a person made (origin `api`) and no request
of the merge coordinator (origin `coordinator`).
The refusals stay counted (`State.refusals`): a new refusal of the ordered attempt counts towards `store.MAX_REFUSALS`.

Exactly once per grant: a refusal after the grant ended after it and is not decided again, and a cleared state no longer
matches. A start of the hub knows no grant before its first verification; a grant that verification finds counts as new,
since the hub cannot tell whether it came while the hub was down, so each start may decide such a refusal once more,
bounded by `MAX_REFUSALS` per head.

`_REFUSED` starts from the hub's requests refused for the missing permission (the partial index
`merge_request_workflows_refused`, migration `20261228225500_auto_merge_state_refused`) and reads the link of each
one's attempt by the key of the hub's request (`auto_merge_state_ordered`, one probe per request, `LIMIT 1` keeps the
plan to it). No index names a column the decisions change on their links except `ordered`, so the writes of a report
stay updates within their page (HOT). It reads at most `PER_STATEMENT` rows of that partial index per statement and
filters them only afterwards, so neither a long history of refusals decided before nor the refusals of other accounts
ever make one statement read more; it locks the
states it changes in the order of their keys, as a report does (`store._LOCKED_MANY`), so the two never wait for each
other in a cycle; a link whose row changed meanwhile is checked again under its lock and left alone. The next statement
goes on after the last request the one before probed (`_REFUSED_AFTER`), so neither a link left alone nor a page of
refusals without a link ends a run early, and none is probed twice. It runs in the job, never in a request path
(ADR-1191).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

PER_STATEMENT = 100
"""The rows of the partial index `merge_request_workflows_refused` one statement reads at most, and so the states it
changes at most (`decide_again` repeats it after the last request it read until one reads fewer): the bound holds
however few of them belong to the accounts or still match a link."""
_AFTER = " AND (m.wg_id, m.idempotency_key) > (%(after_wg)s::uuid, %(after_key)s::text)"
"""Only the requests after the last one the statement before probed (`decide_again`), in the order of the index."""
_STATEMENT = (
    "WITH probed AS MATERIALIZED ("
    "SELECT m.wg_id, m.idempotency_key, m.origin, m.ended_at, m.repo FROM hub.merge_request m"
    " WHERE m.actor_kind = 'hub' AND m.state = 'refused' AND m.reason = 'workflows_permission_missing'<after>"
    " ORDER BY m.wg_id, m.idempotency_key LIMIT %(limit)s),"
    " matching AS (SELECT p.wg_id, p.idempotency_key FROM probed p"
    " WHERE p.origin IN ('auto_merge', 'merge_order') AND p.ended_at < %(granted)s"
    " AND split_part(p.repo, '/', 1) = ANY(%(accounts)s::text[])),"
    " found AS (SELECT a.wg_id, a.epoch, a.tag, a.ordered, a.state FROM matching p"
    " CROSS JOIN LATERAL (SELECT s.wg_id, s.epoch, s.tag, s.ordered, s.state FROM hub.auto_merge_state s"
    " WHERE s.wg_id = p.wg_id AND s.ordered IS NOT NULL AND textcat('auto-', s.ordered::text) = p.idempotency_key"
    " AND (s.state = 'merging' OR (s.state = 'waiting' AND s.facts_key IS NOT NULL)) LIMIT 1) a),"
    " locked AS (SELECT s.wg_id, s.epoch, s.tag FROM hub.auto_merge_state s"
    " JOIN found ON s.wg_id = found.wg_id AND s.epoch = found.epoch AND s.tag = found.tag"
    " WHERE found.state = 'waiting' AND s.ordered = found.ordered AND s.state = 'waiting' AND s.facts_key IS NOT NULL"
    ' ORDER BY s.wg_id, s.epoch, s.tag COLLATE "C" FOR UPDATE OF s),'
    " changed AS (UPDATE hub.auto_merge_state s SET facts_key = NULL, updated_at = GREATEST(s.updated_at, %(granted)s)"
    " FROM locked"
    " WHERE s.wg_id = locked.wg_id AND s.epoch = locked.epoch AND s.tag = locked.tag"
    " RETURNING s.wg_id)"
    " SELECT (SELECT count(*) FROM probed), (SELECT count(*) FROM changed),"
    " EXISTS (SELECT 1 FROM found WHERE found.state = 'merging'),"
    " (SELECT p.wg_id FROM probed p ORDER BY p.wg_id DESC, p.idempotency_key DESC LIMIT 1),"
    " (SELECT p.idempotency_key FROM probed p ORDER BY p.wg_id DESC, p.idempotency_key DESC LIMIT 1)"
)
"""The statement of `decide_again` (`<after>`: where `_AFTER` goes): the next `PER_STATEMENT` of the hub's requests
refused for the missing permission, exactly the rows of the partial index (`probed`, so no filter makes it read more);
of those of the accounts' repositories and auto-merge's origins that ended before the grant (`matching`) the link
whose last attempt each was, when that link waits with the facts of the refusal (whatever reason a later report shows)
or is still `merging`; the facts key of the waiting ones cleared under their lock. One row: how many requests it
probed, how many states it changed, whether a link is still `merging` on such a request, and the key of the last
request it probed (`Step`)."""
_REFUSED = _STATEMENT.replace("<after>", "")
"""The run's first statement: from the first refusal for the missing permission `workflows`
(`merging.policy.WORKFLOWS_REFUSED`, the literal of the partial index) of the accounts' repositories that ended before
the grant (module docstring)."""
_REFUSED_AFTER = _STATEMENT.replace("<after>", _AFTER)
"""Each further statement of the run: as `_REFUSED`, after the last request the statement before probed."""


@dataclass(frozen=True)
class Step:
    """One statement of `decide_again`: the requests it probed, the states it changed, whether a link is still
    `merging` on one of them (`transit`), and the key of the last request it probed (`after_wg`, `after_key`; None when
    it probed none)."""

    probed: int
    changed: int
    transit: bool
    after: dict[str, Any] | None


@dataclass(frozen=True)
class Run:
    """The run of `decide_again`: the states it changed, and whether a link of a refusal before the grant is still
    `merging` (`transit`): the hub's decision has not taken that refusal over yet, so the job keeps the grant for its
    next pass (`jobs._granted`)."""

    changed: int
    transit: bool


def step(connection: Any, values: dict[str, Any], after: dict[str, Any] | None) -> Step:
    """Run one statement of `decide_again` on `connection` with `values`, after the request `after` names (None: the
    first statement of the run)."""
    statement, asked = (_REFUSED, values) if after is None else (_REFUSED_AFTER, {**values, **after})
    row = connection.execute(statement, asked).fetchone()
    probed, changed, transit, wg, key = row if row is not None else (0, 0, False, None, None)
    last = None if wg is None else {"after_wg": wg, "after_key": key}
    return Step(int(probed), int(changed), bool(transit), last)


def decide_again(pool: Any, accounts: Sequence[str], granted: datetime) -> Run:
    """Clear the facts key of every state that waits with the facts of its last attempt, refused for the missing
    permission `workflows` in a repository of `accounts` (logins in lower case) before `granted` (module docstring),
    probing at most `PER_STATEMENT` refused requests per statement, each in a transaction of its own; the states
    changed and whether a link of such a refusal is still `merging` (`Run`).

    Each statement goes on after the last request the statement before probed, in the order of the partial index, and
    the run ends when a statement probed fewer than `PER_STATEMENT`: nothing more is left. So neither a link left alone
    under its lock nor a long history of refusals decided before or of other accounts ends a run early or makes one
    statement read more than `PER_STATEMENT` requests, and the run never probes the same request twice: it ends after
    one statement per `PER_STATEMENT` rows of the partial index and one more."""
    values = {
        "granted": granted,
        "accounts": sorted({account.lower() for account in accounts}),
        "limit": PER_STATEMENT,
    }
    changed, transit = 0, False
    after: dict[str, Any] | None = None
    while True:
        with pool.connection() as connection:
            done = step(connection, values, after)
        changed += done.changed
        transit = transit or done.transit
        if done.probed < PER_STATEMENT or done.after is None:
            return Run(changed, transit)
        after = done.after
