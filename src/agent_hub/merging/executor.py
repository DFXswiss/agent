"""The hub's single merge executor (ADR-1660 section 4): one pass, run by the job `merging.execute` on the hub only.

- **Serialized per base**: a pass claims, per repository and base, the oldest queued request under a transaction-scoped
  advisory lock of that base with `FOR UPDATE SKIP LOCKED`, and only while no request of that base is `running` (the
  partial unique index `merge_request_running` holds it in the database as well), so two hub processes never run two
  merges into one base.
- **Leased**: a claim holds `lease_until` (`LEASE_SECONDS`); a running request whose lease ran out returns to `queued`
  with one more attempt, and after `MAX_ATTEMPTS` ends `failed` (`attempts_exhausted`).
- **Revalidated right before the write** (`revalidate`, in this order): a requested cancellation ends it `cancelled`;
  a freeze puts it back to `queued` without an attempt; else it ends `refused` with `rights_lost`, `grant_revoked`,
  `pull_unknown`, `not_open`, `base_mismatch`, `stale_head`, `policy_changed`, or `assessment_failed` when the
  decision engine does not pass exactly this head with the pinned policy version. The checks run once before the
  assessment and once after it, right before the write.
- **One write**: the writer gets the pinned head as GitHub's expected head SHA, so GitHub itself refuses a moved head.
  An unclear answer is never retried blindly: the request returns to `queued`, and the next attempt first asks the
  writer whether the pull request is already merged at the pinned head, and then ends `merged` without a write.
- **Audited**: every transition is one `pr.merge_request` row (`requests.audit`).

Nothing here runs inside a request; every statement is keyed by an index (`20261218170000_merge_requests`).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, cast

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.merging import freeze, grants, policy, requests
from agent_hub.merging.policy import Assessment, Assessor, Pinned, Writer, Written
from agent_hub.orgs import rights

Connection = psycopg.Connection[Any]
Pool = ConnectionPool[Connection]
LEASE_SECONDS = 120
MAX_ATTEMPTS = 3
BASES_PER_PASS = 20
REQUEUED = "frozen"
C = requests.COLUMNS
_EXPIRED = (
    "UPDATE hub.merge_request SET attempts = attempts + 1, lease_until = NULL, updated_at = %(now)s,"
    " state = CASE WHEN attempts + 1 >= %(max)s THEN 'failed' ELSE 'queued' END,"
    " reason = CASE WHEN attempts + 1 >= %(max)s THEN 'attempts_exhausted' ELSE 'lease_expired' END,"
    " ended_at = CASE WHEN attempts + 1 >= %(max)s THEN %(now)s END"
    f" WHERE state = 'running' AND lease_until < %(now)s RETURNING {C}"
)
_BASES = "SELECT DISTINCT repo, base FROM hub.merge_request WHERE state = 'queued' ORDER BY repo, base LIMIT %s"
_OLDEST = (
    f"SELECT {C} FROM hub.merge_request WHERE repo = %s AND base = %s AND state = 'queued'"
    " ORDER BY created_at, id LIMIT 1 FOR UPDATE SKIP LOCKED"
)
_RUNNING = "SELECT 1 FROM hub.merge_request WHERE repo = %s AND base = %s AND state = 'running'"
_ORDER_OPEN = "SELECT 1 FROM hub.auto_merge_order WHERE id = %s AND wg_id = %s AND ended_at IS NULL"


def pinned(row: tuple[Any, ...]) -> Pinned:
    return Pinned(str(row[0]), str(row[3]), int(row[4]), str(row[5]), str(row[6]), row[12], int(row[17]))


def _update(connection: Connection, ident: Any, sets: str, params: tuple[Any, ...]) -> tuple[Any, ...] | None:
    return cast(
        tuple[Any, ...] | None,
        connection.execute(
            f"UPDATE hub.merge_request SET {sets} WHERE id = %s AND state = 'running' RETURNING {C}", (*params, ident)
        ).fetchone(),
    )


def _end(connection: Connection, row: tuple[Any, ...], state: str, reason: str | None, now: datetime) -> None:
    done = _update(
        connection,
        row[0],
        "state = %s, reason = %s, lease_until = NULL, updated_at = %s, ended_at = %s",
        (state, reason, now, now),
    )
    if done is not None:
        requests.audit(connection, done, state, now=now, actor=None, result="ok" if state == "merged" else "denied")


def _requeue(connection: Connection, row: tuple[Any, ...], reason: str, now: datetime, *, attempt: bool) -> None:
    if attempt and int(row[17]) + 1 >= MAX_ATTEMPTS:
        _end(connection, row, "failed", "attempts_exhausted", now)
        return
    done = _update(
        connection,
        row[0],
        "state = 'queued', reason = %s, lease_until = NULL, updated_at = %s, attempts = attempts + %s",
        (reason, now, 1 if attempt else 0),
    )
    if done is not None:
        requests.audit(connection, done, "requeued", now=now, actor=None)


def _authority(connection: Connection, row: tuple[Any, ...], now: datetime) -> str | None:
    """`rights_lost` or `grant_revoked` when the request's authority is gone: the person's `wg:write` (which needs an
    active membership of the organization) and the pinned grant, or the open merge order of an automatic request."""
    wg, repo, base, actor, grant, order = row[2], row[3], row[5], row[8], row[10], row[11]
    if actor is None:
        if order is not None and connection.execute(_ORDER_OPEN, (order, wg)).fetchone() is None:
            return "grant_revoked"
        return None
    if not rights.can(connection, actor, rights.WG_WRITE, wg_id=wg):
        return "rights_lost"
    covered = grant is not None and grants.still_covers(
        connection, grant, wg=wg, person=actor, repo=repo, base=base, now=now
    )
    return None if covered else "grant_revoked"


def _facts(connection: Connection, row: tuple[Any, ...]) -> str | None:
    """The first difference between the pinned pull request and the hub reader's facts of it, None when they agree."""
    found = requests.pull(connection, org=row[1], wg=row[2], repo=row[3], number=row[4])
    if found is None or not found.linked:
        return "pull_unknown"
    for reason, differs in (
        ("not_open", found.state != "open"),
        ("base_mismatch", found.base != row[5]),
        ("stale_head", found.head_sha != row[6]),
    ):
        if differs:
            return reason
    return None


def revalidate(connection: Connection, row: tuple[Any, ...], now: datetime, assessor: Assessor) -> str | None:
    """The first reason the claimed request may not be written now (module docstring), None when every check holds."""
    if row[16]:
        return "cancelled"
    if freeze.frozen(connection, row[1]):
        return REQUEUED
    reason = _authority(connection, row, now) or _facts(connection, row)
    if reason is not None:
        return reason
    version = row[12]
    if version is None or assessor.version(connection, row[3], row[5]) != version:
        return "policy_changed"
    return None


def _settle(connection: Connection, row: tuple[Any, ...], reason: str, now: datetime) -> None:
    if reason == REQUEUED:
        _requeue(connection, row, reason, now, attempt=False)
    elif reason == "cancelled":
        _end(connection, row, "cancelled", reason, now)
    else:
        _end(connection, row, "refused", reason, now)


def _claim(pool: Pool, now: datetime, repo: str, base: str) -> tuple[Any, ...] | None:
    with pool.connection() as connection, connection.transaction():
        connection.execute(
            "SELECT pg_catalog.pg_advisory_xact_lock(hashtextextended(%s::text, 1660))", (f"base:{repo}:{base}",)
        )
        if connection.execute(_RUNNING, (repo, base)).fetchone() is not None:
            return None
        row = connection.execute(_OLDEST, (repo, base)).fetchone()
        if row is None or freeze.frozen(connection, row[1]):
            return None
        claimed = connection.execute(
            "UPDATE hub.merge_request SET state = 'running', lease_until = %s, updated_at = %s, reason = NULL"
            f" WHERE id = %s RETURNING {C}",
            (now + timedelta(seconds=LEASE_SECONDS), now, row[0]),
        ).fetchone()
        claimed = cast(tuple[Any, ...], claimed)
        requests.audit(connection, claimed, "claimed", now=now, actor=None)
        return claimed


def _fresh(connection: Connection, ident: Any) -> tuple[Any, ...] | None:
    return cast(
        tuple[Any, ...] | None,
        connection.execute(
            f"SELECT {C} FROM hub.merge_request WHERE id = %s AND state = 'running' FOR UPDATE", (ident,)
        ).fetchone(),
    )


def _merged(pool: Pool, clock: Callable[[], datetime], ident: Any, sha: str) -> str:
    """End the running request `merged` with the merge commit `sha`."""
    with pool.connection() as connection, connection.transaction():
        now = clock()
        done = _update(
            connection,
            ident,
            "state = 'merged', reason = NULL, merge_sha = %s, lease_until = NULL, updated_at = %s, ended_at = %s",
            (sha, now, now),
        )
        if done is not None:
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
    follow. With `assessment` (the second check, right before the write) a failed assessment ends it as well."""
    with pool.connection() as connection, connection.transaction():
        fresh = _fresh(connection, row[0])
        if fresh is None:  # the lease ran out meanwhile and another pass took over
            return "lost"
        if assessment is not None and not _passes(assessment, pinned(fresh)):
            _end(connection, fresh, "refused", "assessment_failed", clock())
            return "assessment_failed"
        reason = revalidate(connection, fresh, clock(), assessor)
        if reason is not None:
            _settle(connection, fresh, reason, clock())
        return reason


def _run(pool: Pool, clock: Callable[[], datetime], row: tuple[Any, ...], assessor: Assessor, writer: Writer) -> str:
    """Carry out one claimed request; the state it ends in (or the reason it waits or ended)."""
    request = pinned(row)
    if request.attempts > 0:  # after an unclear answer or a lost lease: never a second write of a done merge
        sha = writer.merged_at(request)
        if sha is not None:
            return _merged(pool, clock, row[0], sha)
    stopped = _cleared(pool, clock, row, assessor, None)
    if stopped is not None:
        return stopped
    assessment = assessor.assess(request)
    stopped = _cleared(pool, clock, row, assessor, assessment)
    if stopped is not None:
        return stopped
    return _record(pool, clock, row[0], writer.merge(request, cast(str, assessment.method)))


def _record(pool: Pool, clock: Callable[[], datetime], ident: Any, written: Written) -> str:
    """Record the writer's answer: `merged`, `refused` (`github_refused`), or back to `queued` after an unclear one."""
    if written.outcome == "merged" and written.merge_sha is not None:
        return _merged(pool, clock, ident, written.merge_sha)
    with pool.connection() as connection, connection.transaction():
        fresh = _fresh(connection, ident)
        if fresh is None:
            return "lost"
        if written.outcome == "refused":
            _end(connection, fresh, "refused", "github_refused", clock())
            return "github_refused"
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
    available writer it claims nothing: every queued request waits (`executor_unavailable`, ADR-1660 section 7)."""
    found_assessor = policy.current() if assessor is None else assessor
    found_writer = policy.writer() if writer is None else writer
    if not found_writer.available():
        return 0
    moved = 0
    with pool.connection() as connection, connection.transaction():
        now = clock()
        for expired in connection.execute(_EXPIRED, {"now": now, "max": MAX_ATTEMPTS}).fetchall():
            requests.audit(connection, expired, "lease_expired", now=now, actor=None)
            moved += 1
    with pool.connection() as connection:
        bases = connection.execute(_BASES, (BASES_PER_PASS,)).fetchall()
    for repo, base in bases:
        claimed = _claim(pool, clock(), repo, base)
        if claimed is None:
            continue
        _run(pool, clock, claimed, found_assessor, found_writer)
        moved += 1
    return moved
