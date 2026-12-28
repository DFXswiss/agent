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

`_REFUSED` reads the waiting refusals by the partial index `auto_merge_state_refused` (migration
`20261228225500_auto_merge_state_refused`) and each one's request by its unique key (`merge_request_key_hub`); it
changes at most `PER_STATEMENT` states per statement and locks them in the order of their keys, as a report does
(`store._LOCKED_MANY`), so the two never wait for each other in a cycle. It runs in the job, never in a request path
(ADR-1191).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from agent_hub.merging.policy import WORKFLOWS_REFUSED

PER_STATEMENT = 100
"""The states one statement changes at most (`decide_again` repeats it until fewer are left)."""
_REFUSED = (
    "WITH found AS ("
    "SELECT s.wg_id, s.epoch, s.tag FROM hub.auto_merge_state s"
    " JOIN hub.merge_request m ON m.wg_id = s.wg_id AND m.actor_kind = 'hub'"
    " AND m.origin IN ('auto_merge', 'merge_order') AND m.idempotency_key = 'auto-' || s.ordered::text"
    " WHERE s.state = 'waiting' AND s.reason = 'refused' AND s.facts_key IS NOT NULL"
    " AND m.state = 'refused' AND m.reason = %(reason)s AND m.ended_at < %(granted)s"
    " AND split_part(m.repo, '/', 1) = ANY(%(accounts)s::text[])"
    ' ORDER BY s.wg_id, s.epoch, s.tag COLLATE "C" LIMIT %(limit)s FOR UPDATE OF s)'
    " UPDATE hub.auto_merge_state s SET facts_key = NULL, updated_at = %(granted)s FROM found"
    " WHERE s.wg_id = found.wg_id AND s.epoch = found.epoch AND s.tag = found.tag"
    " RETURNING s.wg_id"
)
"""The waiting refusals for the missing permission `workflows` of the accounts' repositories that ended before the
grant, at most `PER_STATEMENT`, their facts key cleared (module docstring)."""


def decide_again(pool: Any, accounts: Sequence[str], granted: datetime) -> int:
    """Clear the facts key of every state refused for the missing permission `workflows` in a repository of `accounts`
    (logins in lower case) before `granted` (module docstring), one statement per `PER_STATEMENT` states, each in a
    transaction of its own; the number of states changed."""
    values = {
        "reason": WORKFLOWS_REFUSED,
        "granted": granted,
        "accounts": sorted({account.lower() for account in accounts}),
        "limit": PER_STATEMENT,
    }
    changed = 0
    while True:
        with pool.connection() as connection:
            found = len(connection.execute(_REFUSED, values).fetchall())
        changed += found
        if found < PER_STATEMENT:
            return changed
