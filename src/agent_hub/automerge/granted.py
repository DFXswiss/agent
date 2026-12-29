"""Auto-merge decides a refusal for the missing permission `workflows` again once the installation grants it (ADR-1759
section 3, ADR-1660 amendment of 2026-12-28).

GitHub refuses a merge whose head changes a workflow file while the App's installation lacks the permission `workflows`;
the hub's merge executor ends that request `refused` with `workflows_permission_missing`
(`agent_hub.merging.policy.WORKFLOWS_REFUSED`), and auto-merge keeps the facts of the refused attempt, as with every
refusal of the head (`store.HEAD_REFUSALS`), so it orders again only on new facts. A grant of the permission is no new
fact of the pull request: without this module such a link would wait with the same head and facts until a person acts.

The job `dfx_app.verify` reads the grant of every installation it verifies from memory (`DfxAppProvider.granted_levels`,
no call to GitHub) and calls `decide_again` once for each account whose level became `write`. That clears the facts key
of exactly the states that wait `refused` after their own last attempt (`State.ordered`) whose request the executor
refused with `workflows_permission_missing` before the grant, in a repository of that account - the effect an
`outdated` attempt has (`store._outcome`): the next decision of the link orders again on the same facts. Nothing else is
touched: no other refusal, no attempt that is open or handed over (its request stays in the queue), no stopped link, no
facts key of any other state, no request a person made (origin `api`) and no request of the merge coordinator (origin
`coordinator`).
The refusals stay counted (`State.refusals`): a new refusal of the ordered attempt counts towards `store.MAX_REFUSALS`.

Exactly once per grant: a refusal after the grant ended after it and is not decided again, and a cleared state no longer
matches. A start of the hub knows no grant before its first verification; a grant that verification finds counts as new,
since the hub cannot tell whether it came while the hub was down, so each start may decide such a refusal once more,
bounded by `MAX_REFUSALS` per head.

`_REFUSED` starts from the hub's requests refused for the missing permission (the partial index
`merge_request_workflows_refused`, migration `20261228225500_auto_merge_state_refused`) and reads the link of each
one's attempt by the key of the hub's request (`auto_merge_state_ordered`, one probe per request, `LIMIT 1` keeps the
plan to it). No index names a column the decisions change on their links except `ordered`, so the writes of a report
stay updates within their page (HOT). It changes at most `PER_STATEMENT` states per statement and locks them in the
order of their keys, as a report does (`store._LOCKED_MANY`), so the two never wait for each other in a cycle; a link
whose row changed meanwhile is checked again under its lock and left alone. The next statement goes on after the last
request the one before found (`_REFUSED_AFTER`), so a link left alone ends no run early and none is found twice. It
runs in the job, never in a request path (ADR-1191).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

PER_STATEMENT = 100
"""The states one statement finds and changes at most (`decide_again` repeats it after the last request it found until
one finds fewer)."""
_AFTER = " AND (m.wg_id, m.idempotency_key) > (%(after_wg)s::uuid, %(after_key)s::text)"
"""Only the requests after the last one the statement before found (`decide_again`), in the order of the index."""
_STATEMENT = (
    "WITH found AS ("
    "SELECT a.wg_id, a.epoch, a.tag, a.ordered, m.idempotency_key AS request_key FROM hub.merge_request m"
    " CROSS JOIN LATERAL (SELECT s.wg_id, s.epoch, s.tag, s.ordered FROM hub.auto_merge_state s"
    " WHERE s.wg_id = m.wg_id AND s.ordered IS NOT NULL AND textcat('auto-', s.ordered::text) = m.idempotency_key"
    " AND s.state = 'waiting' AND s.reason = 'refused' AND s.facts_key IS NOT NULL LIMIT 1) a"
    " WHERE m.actor_kind = 'hub' AND m.state = 'refused' AND m.reason = 'workflows_permission_missing'"
    " AND m.origin IN ('auto_merge', 'merge_order') AND m.ended_at < %(granted)s"
    " AND split_part(m.repo, '/', 1) = ANY(%(accounts)s::text[])<after>"
    " ORDER BY m.wg_id, m.idempotency_key LIMIT %(limit)s),"
    " locked AS (SELECT s.wg_id, s.epoch, s.tag FROM hub.auto_merge_state s"
    " JOIN found ON s.wg_id = found.wg_id AND s.epoch = found.epoch AND s.tag = found.tag"
    " WHERE s.ordered = found.ordered AND s.state = 'waiting' AND s.reason = 'refused' AND s.facts_key IS NOT NULL"
    ' ORDER BY s.wg_id, s.epoch, s.tag COLLATE "C" FOR UPDATE OF s),'
    " changed AS (UPDATE hub.auto_merge_state s SET facts_key = NULL, updated_at = GREATEST(s.updated_at, %(granted)s)"
    " FROM locked"
    " WHERE s.wg_id = locked.wg_id AND s.epoch = locked.epoch AND s.tag = locked.tag"
    " RETURNING s.wg_id)"
    " SELECT count(*), (SELECT count(*) FROM changed),"
    " (array_agg(found.wg_id ORDER BY found.wg_id DESC, found.request_key DESC))[1],"
    " (array_agg(found.request_key ORDER BY found.wg_id DESC, found.request_key DESC))[1] FROM found"
)
"""The statement of `decide_again` (`<after>`: where `_AFTER` goes): the waiting refusals of the accounts' repositories
that ended before the grant, at most `PER_STATEMENT`, their facts key cleared under their lock; one row with how many it
found and changed and the key of the last request it found (`Step`)."""
_REFUSED = _STATEMENT.replace("<after>", "")
"""The run's first statement: the waiting refusals for the missing permission `workflows`
(`merging.policy.WORKFLOWS_REFUSED`, the literal of the partial index) of the accounts' repositories that ended before
the grant, at most `PER_STATEMENT`, their facts key cleared (module docstring)."""
_REFUSED_AFTER = _STATEMENT.replace("<after>", _AFTER)
"""Each further statement of the run: as `_REFUSED`, after the last request the statement before found."""
_IN_TRANSIT = (
    "SELECT EXISTS (SELECT 1 FROM hub.merge_request m"
    " CROSS JOIN LATERAL (SELECT 1 FROM hub.auto_merge_state s"
    " WHERE s.wg_id = m.wg_id AND s.ordered IS NOT NULL AND textcat('auto-', s.ordered::text) = m.idempotency_key"
    " AND s.state = 'merging' LIMIT 1) a"
    " WHERE m.actor_kind = 'hub' AND m.state = 'refused' AND m.reason = 'workflows_permission_missing'"
    " AND m.origin IN ('auto_merge', 'merge_order') AND m.ended_at < %(granted)s"
    " AND split_part(m.repo, '/', 1) = ANY(%(accounts)s::text[]))"
)
"""Whether a request of the accounts' repositories ended refused for the missing permission before the grant while its
link is still `merging`: the hub's decision has not taken the refusal over yet, so `_REFUSED` cannot match the link
(`in_transit`)."""


@dataclass(frozen=True)
class Step:
    """One statement of `decide_again`: the states it found and changed, and the key of the last request it found
    (`after_wg`, `after_key`; None when it found none)."""

    found: int
    changed: int
    after: dict[str, Any] | None


def step(connection: Any, values: dict[str, Any], after: dict[str, Any] | None) -> Step:
    """Run one statement of `decide_again` on `connection` with `values`, after the request `after` names (None: the
    first statement of the run)."""
    statement, asked = (_REFUSED, values) if after is None else (_REFUSED_AFTER, {**values, **after})
    row = connection.execute(statement, asked).fetchone()
    found, changed, wg, key = row if row is not None else (0, 0, None, None)
    last = None if wg is None else {"after_wg": wg, "after_key": key}
    return Step(int(found), int(changed), last)


def decide_again(pool: Any, accounts: Sequence[str], granted: datetime) -> int:
    """Clear the facts key of every state refused for the missing permission `workflows` in a repository of `accounts`
    (logins in lower case) before `granted` (module docstring), up to `PER_STATEMENT` states per statement, each in a
    transaction of its own; the number of states changed.

    Each statement goes on after the last request the statement before found, in the order of the partial index, and
    the run ends when a statement found fewer than `PER_STATEMENT`: nothing more is left. So a link found but left
    alone under its lock ends no run early, and the run never finds the same request twice, so it ends after at most
    one statement per `PER_STATEMENT` refusals it finds and one more, however many links stay locked or are left
    alone."""
    values = {
        "granted": granted,
        "accounts": sorted({account.lower() for account in accounts}),
        "limit": PER_STATEMENT,
    }
    changed = 0
    after: dict[str, Any] | None = None
    while True:
        with pool.connection() as connection:
            done = step(connection, values, after)
        changed += done.changed
        if done.found < PER_STATEMENT or done.after is None:
            return changed
        after = done.after


def in_transit(pool: Any, accounts: Sequence[str], granted: datetime) -> bool:
    """Whether a link of `accounts` whose request the executor refused for the missing permission `workflows` before
    `granted` still waits `merging`, because the hub's decision has not taken the refusal over yet (`_IN_TRANSIT`): the
    job `dfx_app.verify` then keeps the account's grant for its next pass, so that link is decided again once it waits
    `refused` (`jobs._granted`)."""
    values = {"granted": granted, "accounts": sorted({account.lower() for account in accounts})}
    with pool.connection() as connection:
        row = connection.execute(_IN_TRANSIT, values).fetchone()
    return bool(row is not None and row[0])
