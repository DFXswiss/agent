"""The hub's single merge executor (ADR-1660 section 4): one pass, run by the job `merging.execute` on the hub only.

- **Serialized per base**: a pass claims, per organization, repository and base, the oldest queued request under a
  transaction-scoped advisory lock of that base with `FOR UPDATE SKIP LOCKED`, and only while no request of that base is
  `running` (the partial unique index `merge_request_running` holds it in the database as well), so two hub processes
  never run two merges into one base. The bases are taken oldest request first, without the bases of a frozen
  organization or with a running request (`_BASES`), so none starves and no tenant blocks another; an error of one
  request is logged and never stops the pass (its lease returns it to the queue).
- **Leased and fenced**: a claim holds `lease_until` (`LEASE_SECONDS`) and a fresh `claim_id`; every later write of the
  claim matches that `claim_id`, so a worker whose lease ran out and whose request another worker claimed again changes
  nothing and writes nothing. A running request whose lease ran out returns to `queued` with one more attempt.
- **Revalidated right before the write** (`revalidate`, in this order): a requested cancellation ends it `cancelled`;
  a freeze puts it back to `queued` without an attempt; else it ends `refused` with `rights_lost`, `grant_revoked`,
  `order_ended`, `switch_off`, `pull_unknown`, `not_open`, `base_mismatch`, `stale_head`, `assessment_unavailable`,
  `policy_changed`, or `assessment_failed` when the decision engine does not pass exactly this head with the pinned
  policy version. The checks run once before the assessment and once after it; the second time also renews the lease,
  which must still hold, so the write starts with a full lease (the writer answers within `policy.ANSWER_SECONDS`).
- **One write**: the writer gets the pinned head as GitHub's expected head SHA, so GitHub itself refuses a moved head.
  An unclear answer or a lost lease is never written again blindly: the request returns to `queued`, and every later
  attempt first asks the writer whether the pull request is already merged at the pinned head and then ends `merged`
  without a write. After `MAX_ATTEMPTS` the request ends `failed` (`attempts_exhausted`), and only after that read too.
  A refusal of GitHub is recorded `refused` only after the same read, since a late earlier write is refused again.
- **Audited**: every transition is one `pr.merge_request` row (`requests.audit`).

What stays open between the second check and the write (a cancel, a revoke or a freeze in that moment) is not honoured;
GitHub's expected head still refuses a moved head. Nothing here runs inside a request; every statement is keyed by an
index (`20261218170000_merge_requests`).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.crypto.ids import uuid7
from agent_hub.merging import freeze, grants, policy, requests
from agent_hub.merging.policy import Assessment, Assessor, Pinned, Writer, Written
from agent_hub.orgs import rights

Connection = psycopg.Connection[Any]
Pool = ConnectionPool[Connection]
LOG = logging.getLogger("agent_hub.merging")
LEASE_SECONDS = 120
"""The lease of a claim: well above `policy.ANSWER_SECONDS` for the assessment and again for the write."""
MAX_ATTEMPTS = 3
BASES_PER_PASS = 20
REQUEUED = "frozen"
C = requests.COLUMNS
ID, ORG, WG, REPO, NUMBER, BASE, HEAD = 0, 1, 2, 3, 4, 5, 6
ACTOR, ORIGIN, GRANT, ORDER, VERSION, REASON, CANCEL, ATTEMPTS, LEASE, CLAIM = 8, 9, 10, 11, 12, 15, 16, 17, 18, 23
ENQUEUED = "enqueued"
"""The reason of a request the writer put into its base's merge queue (ADR-1471): it waits `queued` without an attempt,
and every later claim first reads whether GitHub merged it at the pinned head."""
_EXPIRED = (
    "UPDATE hub.merge_request SET attempts = least(attempts + 1, 10), lease_until = NULL, claim_id = NULL,"
    " updated_at = %(now)s, state = 'queued', reason = 'lease_expired'"
    f" WHERE state = 'running' AND lease_until < %(now)s RETURNING {C}"
)
_BASES = (
    "SELECT q.org_id, q.repo, q.base FROM hub.merge_request q WHERE q.state = 'queued'"
    " AND NOT EXISTS (SELECT 1 FROM hub.merge_freeze f WHERE f.org_id = q.org_id AND f.frozen)"
    " AND NOT EXISTS (SELECT 1 FROM hub.merge_request r WHERE r.org_id = q.org_id AND r.repo = q.repo"
    " AND r.base = q.base AND r.state = 'running')"
    " GROUP BY q.org_id, q.repo, q.base ORDER BY min(q.created_at), q.org_id, q.repo, q.base LIMIT %s"
)
"""The bases a pass may claim, oldest queued request first: a frozen organization's bases and a base with a running
request take no place, so neither starves the others of the pass."""
_OLDEST = (
    f"SELECT {C} FROM hub.merge_request WHERE org_id = %s AND repo = %s AND base = %s AND state = 'queued'"
    " ORDER BY reason IS NOT DISTINCT FROM 'enqueued',"
    " CASE WHEN reason = 'enqueued' THEN updated_at ELSE created_at END, id"
    " LIMIT 1 FOR UPDATE SKIP LOCKED"
)
"""The next request of a base: the oldest that is not waiting in the base's merge queue, else the enqueued one looked at
longest ago, so a request in the merge queue never holds the others of its base back."""
_RUNNING = "SELECT 1 FROM hub.merge_request WHERE org_id = %s AND repo = %s AND base = %s AND state = 'running'"
_ORDER_OPEN = "SELECT 1 FROM hub.auto_merge_order WHERE id = %s AND wg_id = %s AND ended_at IS NULL"
_SWITCH_OFF = "SELECT 1 FROM hub.auto_merge_release WHERE wg_id = %s AND NOT enabled"
"""The workgroup's auto-merge switch (ADR-695) is off, the emergency stop of every automatic merge; a workgroup
without a row has it on (owner decision of 2026-12-14, ADR-695 "merge by default", `automerge.store`)."""


def pinned(row: tuple[Any, ...]) -> Pinned:
    return Pinned(
        id=str(row[ID]),
        org=str(row[ORG]),
        repo=str(row[REPO]),
        number=int(row[NUMBER]),
        base=str(row[BASE]),
        head_sha=str(row[HEAD]),
        policy_version=row[VERSION],
        attempts=int(row[ATTEMPTS]),
        origin=str(row[ORIGIN]),
        person=row[ACTOR] is not None,
    )


def _update(connection: Connection, row: tuple[Any, ...], sets: str, params: tuple[Any, ...]) -> tuple[Any, ...] | None:
    """Change the running request of the claim `row` holds; None when that claim no longer runs it (fenced)."""
    return cast(
        tuple[Any, ...] | None,
        connection.execute(
            f"UPDATE hub.merge_request SET {sets} WHERE id = %s AND state = 'running' AND claim_id = %s RETURNING {C}",
            (*params, row[ID], row[CLAIM]),
        ).fetchone(),
    )


def _end(connection: Connection, row: tuple[Any, ...], state: str, reason: str | None, now: datetime) -> bool:
    """End the claimed request; False when its claim no longer runs it (fenced: nothing written, nothing audited)."""
    done = _update(
        connection,
        row,
        "state = %s, reason = %s, lease_until = NULL, claim_id = NULL, updated_at = %s, ended_at = %s",
        (state, reason, now, now),
    )
    if done is None:
        return False
    requests.audit(connection, done, state, now=now, actor=None, result="ok" if state == "merged" else "denied")
    return True


def _requeue(connection: Connection, row: tuple[Any, ...], reason: str, now: datetime, *, attempt: bool) -> None:
    """Return the claimed request to the queue; every caller holds the row of its claim locked (`_fresh`)."""
    done = _update(
        connection,
        row,
        "state = 'queued', reason = %s, lease_until = NULL, claim_id = NULL, updated_at = %s,"
        " attempts = least(attempts + %s, 10)",
        (reason, now, 1 if attempt else 0),
    )
    requests.audit(connection, cast(tuple[Any, ...], done), "requeued", now=now, actor=None)


def _authority(connection: Connection, row: tuple[Any, ...], now: datetime) -> str | None:
    """Why the request's authority is gone, None while it holds: for a person `wg:write` (which needs an active
    membership of the organization) and the pinned grant; for the hub's own paths the workgroup's auto-merge switch and,
    for a merge order, that the order is still open."""
    wg, actor, grant, order = row[WG], row[ACTOR], row[GRANT], row[ORDER]
    if actor is None:
        if connection.execute(_SWITCH_OFF, (wg,)).fetchone() is not None:
            return "switch_off"
        if order is not None and connection.execute(_ORDER_OPEN, (order, wg)).fetchone() is None:
            return "order_ended"
        return None
    if not rights.can(connection, actor, rights.WG_WRITE, wg_id=wg):
        return "rights_lost"
    covered = grant is not None and grants.still_covers(
        connection, grant, wg=wg, person=actor, repo=row[REPO], base=row[BASE], now=now
    )
    return None if covered else "grant_revoked"


def _facts(connection: Connection, row: tuple[Any, ...]) -> str | None:
    """The first difference between the pinned pull request and the hub reader's facts of it, None when they agree."""
    found = requests.pull(connection, org=row[ORG], wg=row[WG], repo=row[REPO], number=row[NUMBER])
    if found is None or not found.linked:
        return "pull_unknown"
    for reason, differs in (
        ("not_open", found.state != "open"),
        ("base_mismatch", found.base != row[BASE]),
        ("stale_head", found.head_sha != row[HEAD]),
    ):
        if differs:
            return reason
    return None


def revalidate(connection: Connection, row: tuple[Any, ...], now: datetime, assessor: Assessor) -> str | None:
    """The first reason the claimed request may not be written now (module docstring), None when every check holds."""
    if row[CANCEL]:
        return "cancelled"
    if freeze.frozen(connection, row[ORG]):
        return REQUEUED
    reason = _authority(connection, row, now) or _facts(connection, row)
    if reason is not None:
        return reason
    current = assessor.version(connection, str(row[ORG]), row[REPO], row[BASE])
    if current is None:
        return "assessment_unavailable"
    if row[VERSION] != current:
        return "policy_changed"
    return None


def _settle(connection: Connection, row: tuple[Any, ...], reason: str, now: datetime) -> None:
    if reason == REQUEUED:
        _requeue(connection, row, reason, now, attempt=False)
    elif reason == "cancelled":
        _end(connection, row, "cancelled", reason, now)
    else:
        _end(connection, row, "refused", reason, now)


def _claim(pool: Pool, now: datetime, org: UUID, repo: str, base: str) -> tuple[Any, ...] | None:
    """Claim the oldest queued request of one base of an organization (module docstring), None when none may run."""
    with pool.connection() as connection, connection.transaction():
        connection.execute(
            "SELECT pg_catalog.pg_advisory_xact_lock(hashtextextended(%s::text, 1660))", (f"base:{org}:{repo}:{base}",)
        )
        if connection.execute(_RUNNING, (org, repo, base)).fetchone() is not None:
            return None
        if freeze.frozen(connection, org):
            return None
        row = connection.execute(_OLDEST, (org, repo, base)).fetchone()
        if row is None:
            return None
        claimed = connection.execute(
            "UPDATE hub.merge_request SET state = 'running', lease_until = %s, claim_id = %s, updated_at = %s"
            f" WHERE id = %s RETURNING {C}",
            (now + timedelta(seconds=LEASE_SECONDS), UUID(uuid7()), now, row[ID]),
        ).fetchone()
        claimed = cast(tuple[Any, ...], claimed)
        requests.audit(connection, claimed, "claimed", now=now, actor=None)
        return claimed


def _fresh(connection: Connection, row: tuple[Any, ...]) -> tuple[Any, ...] | None:
    """The request as the claim `row` still holds it, locked; None when the claim no longer runs it (fenced)."""
    return cast(
        tuple[Any, ...] | None,
        connection.execute(
            f"SELECT {C} FROM hub.merge_request WHERE id = %s AND state = 'running' AND claim_id = %s FOR UPDATE",
            (row[ID], row[CLAIM]),
        ).fetchone(),
    )


def _merged(pool: Pool, clock: Callable[[], datetime], row: tuple[Any, ...], sha: str) -> str:
    """End the claimed request `merged` with the merge commit `sha`."""
    with pool.connection() as connection, connection.transaction():
        now = clock()
        done = _update(
            connection,
            row,
            "state = 'merged', reason = NULL, merge_sha = %s, lease_until = NULL, claim_id = NULL, updated_at = %s,"
            " ended_at = %s",
            (sha, now, now),
        )
        if done is None:
            return "lost"
        requests.audit(connection, done, "merged", now=now, actor=None)
    return "merged"


def _passes(assessment: Assessment, request: Pinned) -> bool:
    """The assessment passes exactly the pinned head under exactly the pinned policy version, with a method."""
    return (
        assessment.passes
        and assessment.head_sha == request.head_sha
        and assessment.policy_version is not None
        and assessment.policy_version == request.policy_version
        and assessment.method is not None
    )


def _cleared(
    pool: Pool, clock: Callable[[], datetime], row: tuple[Any, ...], assessor: Assessor, assessment: Assessment | None
) -> str | None:
    """Revalidate the claimed request in one transaction and settle it when a check fails; None when the write may
    follow. With `assessment` (the second check, right before the write) the lease must still hold, a failed assessment
    ends it after every other check (`assessment_failed` is the last reason, ADR-1660 section 4), and the lease is
    renewed for the write."""
    with pool.connection() as connection, connection.transaction():
        now = clock()
        fresh = _fresh(connection, row)
        if fresh is None or (assessment is not None and fresh[LEASE] <= now):
            return "lost"  # the lease ran out: another pass may hold the request; this one writes nothing
        reason = revalidate(connection, fresh, now, assessor)
        if reason is None and assessment is not None and not _passes(assessment, pinned(fresh)):
            reason = "assessment_failed"
        if reason is not None:
            _settle(connection, fresh, reason, now)
            return reason
        if assessment is not None:
            _update(connection, fresh, "lease_until = %s", (now + timedelta(seconds=LEASE_SECONDS),))
        return None


def _exhausted(pool: Pool, clock: Callable[[], datetime], row: tuple[Any, ...]) -> str:
    """End a request whose attempts ran out `failed` (`attempts_exhausted`); the caller read before that GitHub did not
    merge it at the pinned head."""
    with pool.connection() as connection, connection.transaction():
        ended = _end(connection, row, "failed", "attempts_exhausted", clock())
    return "attempts_exhausted" if ended else "lost"


def _run(pool: Pool, clock: Callable[[], datetime], row: tuple[Any, ...], assessor: Assessor, writer: Writer) -> str:
    """Carry out one claimed request; the state it ends in, or why it waits or was left."""
    request = pinned(row)
    if request.attempts > 0 or row[REASON] == ENQUEUED:
        # after an unclear answer, a lost lease or an enqueue: never a second write of a done merge
        sha = writer.merged_at(request)
        if sha is not None:
            return _merged(pool, clock, row, sha)
        if request.attempts >= MAX_ATTEMPTS:
            return _exhausted(pool, clock, row)
    stopped = _cleared(pool, clock, row, assessor, None)
    if stopped is not None:
        return stopped
    assessment = assessor.assess(request)
    stopped = _cleared(pool, clock, row, assessor, assessment)
    if stopped is not None:
        return stopped
    return _record(pool, clock, row, writer, writer.merge(request, cast(str, assessment.method)))


def _record(pool: Pool, clock: Callable[[], datetime], row: tuple[Any, ...], writer: Writer, written: Written) -> str:
    """Record the writer's answer: `merged`; for a refusal first the read whether an earlier unclear write of this
    request merged it after all (GitHub refuses a second write of a merged pull request), else `refused`
    (`github_refused`); back to `queued` after an unclear one (one more attempt) and after an enqueue (`ENQUEUED`,
    none)."""
    if written.outcome == "merged" and written.merge_sha is not None:
        return _merged(pool, clock, row, written.merge_sha)
    if written.outcome == "refused":
        sha = writer.merged_at(pinned(row))
        if sha is not None:
            return _merged(pool, clock, row, sha)
    with pool.connection() as connection, connection.transaction():
        fresh = _fresh(connection, row)
        if fresh is None:
            return "lost"
        if written.outcome == "refused":
            _end(connection, fresh, "refused", "github_refused", clock())
            return "github_refused"
        if written.outcome == ENQUEUED:
            _requeue(connection, fresh, ENQUEUED, clock(), attempt=False)
            return ENQUEUED
        _requeue(connection, fresh, "unclear", clock(), attempt=True)
        return "unclear"


def run_pass(
    pool: Pool,
    clock: Callable[[], datetime],
    *,
    assessor: Assessor | None = None,
    writer: Writer | None = None,
) -> int:
    """One pass of the executor (module docstring); the number of requests it carried to a new state. Without an
    available writer it claims nothing and changes nothing: every queued request waits as it is (ADR-1660 section 7)."""
    found_assessor = policy.current() if assessor is None else assessor
    found_writer = policy.writer() if writer is None else writer
    if not found_writer.available():
        return 0
    moved = 0
    with pool.connection() as connection, connection.transaction():
        now = clock()
        for expired in connection.execute(_EXPIRED, {"now": now}).fetchall():
            requests.audit(connection, expired, "lease_expired", now=now, actor=None)
            moved += 1
    with pool.connection() as connection:
        bases = connection.execute(_BASES, (BASES_PER_PASS,)).fetchall()
    for org, repo, base in bases:
        claimed = _claim(pool, clock(), org, repo, base)
        if claimed is None:
            continue
        try:
            _run(pool, clock, claimed, found_assessor, found_writer)
        except Exception:  # one request's failure never stops the pass; its lease returns it to the queue
            LOG.exception("merging.execute request failed")
        moved += 1
    return moved
