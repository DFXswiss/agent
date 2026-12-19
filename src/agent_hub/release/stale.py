"""The hub voids every release request whose facts moved, in the background (ADR-1821 section 6).

A new head of `staging`, a new commit of `main`, another merge tree, a closed pull request or the expiry voids the open
request and its approvals; the hub keeps them (E-66) and never counts them again. Each voided request gets one
`pr.release_approval` audit row `{event: void}` of the hub; earlier audit rows stay as they are.

**What voids.** What the hub observed after the request was created, never only the values of now, so a change that is
reverted before the next pass still voids:

- `expired`: the request's `not_after` passed;
- `not_open`: the reader recorded a closure or merge of the pull request since the request was created
  (`hub.core_pull_change`), or its row is now no open one from `staging` into `main` of a listed, coordinated
  `dfxswiss/agent`, or there is none;
- `stale_head`: the reader recorded another head since the request was created (`hub.core_pull_change`, also when the
  head is back now), or the reader's head or the kept facts' head is another now;
- `stale_base`: the kept head of `main` is another than the request's base;
- `stale_tree`: GitHub's computed merge is kept and is not exactly `[base, head]` with the request's tree.

**Where.** `sweep_pull` runs in the transaction of every read the job `release.facts` keeps (`facts.read_facts`), for
that pull request, waiting for a request an approval holds: a base or tree the hub keeps is acted on in the commit that
keeps it, so it cannot change back unseen. `sweep` runs after every pass over every open request - also while the
switch `merge_requests` is off and without a token provider, and so catching up on the reader's recorded changes when
the switch comes back on; it skips a request an approval holds right now (`SKIP LOCKED`), which the approval's own
check (`facts.check` and `facts.moved_since` under the request's lock) or the next pass voids. The executor checks the
same rule before its write (`gate.check_merge`).

A missing observation (no facts read yet, GitHub computing no merge) voids nothing: the approval route and the
executor refuse such a request anyway (`facts_missing`, `stale_tree`, `release_stale`). A void request is terminal: the
statement changes only `open` rows, nothing writes `open` again, and the approval route refuses its text
(`request_void`). When the branch returns to an old head, base or tree, the device's next proposal is a new text with
a new nonce and a new request; the old one stays void.

The statement reads the open requests by the partial index `release_request_open` (a few at most), the reader's row
and the kept facts by their keys, and the recorded changes of the pull request since the request's creation by the
indexes `core_pull_change_pull` and `core_pull_change_head` (ADR-1191).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.db.pool import transaction
from agent_hub.release import approvals
from agent_hub.release.text import BRANCH, HEAD_BRANCH, REPO

Connection = psycopg.Connection[Any]
AUDIT = "pr.release_approval"
_SELECT = (
    " SELECT o.id, CASE"
    " WHEN o.not_after <= %(now)s THEN 'expired'"
    " WHEN p.state IS DISTINCT FROM 'open' OR p.base IS DISTINCT FROM %(branch)s"
    " OR p.head IS DISTINCT FROM %(head_branch)s THEN 'not_open'"
    " WHEN EXISTS (SELECT 1 FROM hub.core_pull_change c WHERE c.repo_id = r.id AND c.number = o.number"
    " AND c.kind IN ('closed', 'merged') AND c.at > o.created_at) THEN 'not_open'"
    " WHEN p.head_sha IS NOT NULL AND p.head_sha <> o.head THEN 'stale_head'"
    " WHEN f.head_sha IS NOT NULL AND f.head_sha <> o.head THEN 'stale_head'"
    " WHEN EXISTS (SELECT 1 FROM hub.core_pull_change c WHERE c.repo_id = r.id AND c.number = o.number"
    " AND c.kind = 'head' AND c.at > o.created_at AND c.to_value IS DISTINCT FROM o.head) THEN 'stale_head'"
    " WHEN f.main_sha IS NOT NULL AND f.main_sha <> o.base THEN 'stale_base'"
    " WHEN f.merge_sha IS NOT NULL AND (f.parent_base <> o.base OR f.parent_head <> o.head OR f.tree <> o.tree)"
    " THEN 'stale_tree' END AS reason"
    " FROM hub.release_request o"
    " LEFT JOIN hub.core_repo r ON r.org_id = o.org_id AND r.full_name = %(repo)s AND r.unlisted_at IS NULL"
    " AND r.coordinated"
    " LEFT JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = o.number"
    " LEFT JOIN hub.release_fact f ON f.org_id = o.org_id AND f.number = o.number"
)
_UPDATE = "UPDATE hub.release_request q SET state = 'void', reason = v.reason, updated_at = %(now)s FROM ("
_DONE = (
    ") v WHERE q.id = v.id AND v.reason IS NOT NULL AND q.state = 'open'"
    " RETURNING q.id, q.org_id, q.wg_id, q.number, q.reason"
)
SWEEP = (
    _UPDATE + _SELECT + " WHERE o.state = 'open' ORDER BY o.id LIMIT %(limit)s FOR UPDATE OF o SKIP LOCKED" + _DONE
)
"""Every open request whose observation moved becomes `void` with its reason (module docstring); `SKIP LOCKED` leaves
a request an approval holds right now to that approval's own check or the next pass."""
SWEEP_PULL = (
    _UPDATE
    + _SELECT
    + " WHERE o.state = 'open' AND o.org_id = %(org)s AND o.number = %(number)s ORDER BY o.id LIMIT %(limit)s"
    " FOR UPDATE OF o"
    + _DONE
)
"""The same for the open requests of one pull request, waiting for their locks: run in the transaction that keeps the
pull request's facts (`facts.read_facts`)."""
PER_PASS = 200
"""The most open requests one pass looks at (one open request per release pull request in practice)."""


def _params(now: datetime, **more: object) -> dict[str, object]:
    return {"now": now, "branch": BRANCH, "head_branch": HEAD_BRANCH, "repo": REPO, "limit": PER_PASS, **more}


def _audited(connection: Connection, voided: list[tuple[Any, ...]], now: datetime) -> list[tuple[Any, ...]]:
    """One `pr.release_approval {event: void}` row of the hub per voided request."""
    if not voided:
        return []
    counting = approvals.counting(connection, [row[0] for row in voided])
    for release, org, wg, number, reason in voided:
        append_audit(
            connection,
            AuditRow(
                at=now,
                actor_kind="hub",
                action=AUDIT,
                result="ok",
                org_id=org,
                wg_id=wg,
                target_kind="release_request",
                target_id=str(release),
                detail={
                    "event": "void",
                    "pull": int(number),
                    "state": "void",
                    "reason": reason,
                    "count": counting.get(release, 0),
                },
            ),
        )
    return list(voided)


def sweep_once(connection: Connection, now: datetime) -> list[tuple[Any, ...]]:
    """Void the open requests whose observation moved (module docstring), with one audit row each; the voided rows."""
    return _audited(connection, connection.execute(SWEEP, _params(now)).fetchall(), now)


def sweep_pull(connection: Connection, org: UUID, number: int, now: datetime) -> list[tuple[Any, ...]]:
    """`sweep_once` for the open requests of one pull request, in the caller's transaction (the kept facts')."""
    return _audited(connection, connection.execute(SWEEP_PULL, _params(now, org=org, number=number)).fetchall(), now)


def sweep(pool: Any, clock: Callable[[], datetime]) -> list[UUID]:
    """One pass in its own transaction; the IDs of the requests it voided."""
    with transaction(pool) as connection:
        return [row[0] for row in sweep_once(connection, clock())]
