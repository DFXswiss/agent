"""The hub voids every release request whose facts moved, in the background (ADR-1821 section 6).

A new head of `staging`, a new commit of `main`, another merge tree, a closed pull request or the expiry voids the open
request and its approvals; the hub keeps them (E-66) and never counts them again. The job `release.facts` runs `sweep`
after every pass of `facts.read_facts`, also when it read nothing (a closed pull request, an expiry): one statement
voids every open request whose kept observation differs, and each voided request gets one `pr.release_approval` audit
row `{event: void}` of the hub. Earlier audit rows stay as they are.

The comparison is with what the hub last observed, never with a wish:

- `expired`: the request's `not_after` passed;
- `not_open`: the reader's row of the pull request is no open one from `staging` into `main` of a listed, coordinated
  `dfxswiss/agent`, or there is none;
- `stale_head`: the reader's head or the kept facts' head is another than the request's;
- `stale_base`: the kept head of `main` is another than the request's base;
- `stale_tree`: GitHub's computed merge is kept and is not exactly `[base, head]` with the request's tree.

A missing observation (no facts read yet, GitHub computing no merge) voids nothing: the approval route and the
executor refuse such a request anyway (`facts_missing`, `stale_tree`, `release_stale`). A void request is terminal: the
statement changes only `open` rows, nothing writes `open` again, and the approval route refuses its text
(`request_void`). When the branch returns to an old head, base or tree, the device's next proposal is a new text with
a new nonce and a new request; the old one stays void.

The statement reads the open requests by the partial index `release_request_open` (a few at most) and joins the
reader's row and the kept facts by their keys (ADR-1191).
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
SWEEP = (
    "UPDATE hub.release_request q SET state = 'void', reason = v.reason, updated_at = %(now)s FROM ("
    " SELECT o.id, CASE"
    " WHEN o.not_after <= %(now)s THEN 'expired'"
    " WHEN p.state IS DISTINCT FROM 'open' OR p.base IS DISTINCT FROM %(branch)s"
    " OR p.head IS DISTINCT FROM %(head_branch)s THEN 'not_open'"
    " WHEN p.head_sha IS NOT NULL AND p.head_sha <> o.head THEN 'stale_head'"
    " WHEN f.head_sha IS NOT NULL AND f.head_sha <> o.head THEN 'stale_head'"
    " WHEN f.main_sha IS NOT NULL AND f.main_sha <> o.base THEN 'stale_base'"
    " WHEN f.merge_sha IS NOT NULL AND (f.parent_base <> o.base OR f.parent_head <> o.head OR f.tree <> o.tree)"
    " THEN 'stale_tree' END AS reason"
    " FROM hub.release_request o"
    " LEFT JOIN hub.core_repo r ON r.org_id = o.org_id AND r.full_name = %(repo)s AND r.unlisted_at IS NULL"
    " AND r.coordinated"
    " LEFT JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = o.number"
    " LEFT JOIN hub.release_fact f ON f.org_id = o.org_id AND f.number = o.number"
    " WHERE o.state = 'open' ORDER BY o.id LIMIT %(limit)s FOR UPDATE OF o SKIP LOCKED"
    ") v WHERE q.id = v.id AND v.reason IS NOT NULL AND q.state = 'open'"
    " RETURNING q.id, q.org_id, q.wg_id, q.number, q.reason"
)
"""One statement: every open request whose kept observation differs becomes `void` with its reason (module
docstring). `SKIP LOCKED` leaves a request an approval holds right now to the next pass (30 s later)."""
PER_PASS = 200
"""The most open requests one pass looks at (one open request per release pull request in practice)."""


def sweep_once(connection: Connection, now: datetime) -> list[tuple[Any, ...]]:
    """Void the open requests whose facts moved (module docstring), with one audit row each; the voided rows."""
    params = {"now": now, "branch": BRANCH, "head_branch": HEAD_BRANCH, "repo": REPO, "limit": PER_PASS}
    voided = connection.execute(SWEEP, params).fetchall()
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


def sweep(pool: Any, clock: Callable[[], datetime]) -> list[UUID]:
    """One pass in its own transaction; the IDs of the requests it voided."""
    with transaction(pool) as connection:
        return [row[0] for row in sweep_once(connection, clock())]
