"""The jobs of the orgs area (ADR-027 section 4 `<area>/jobs.py:JOBS`): the one-time fill of the membership spans
(migration `20261215074814_org_member_span`, 02-data-model.md section 2.2), described below, and the count of the
totals of the accounts and access the admins ask for (`orgs.access_totals`, ADR-1811 section 5; its module
`agent_hub.orgs.access_totals`).

The migration copied the newest membership of every member from `hub.org_member` into `hub.org_member_span`; the
earlier memberships of a member that left and joined again before it are only in the membership log.
`orgs.fill_member_spans` writes them within the release, without a person: it runs at start (`at_start`: the hub serves
no request before every org is done, so no export or rebuild sees the incomplete table after the start) and folds the
log of one org after the other with the projection's own code (`agent_hub.orgs.projections.fill_spans`), each in its
own transaction under that org's row lock - the lock every append takes first, so a join or removal of the org waits
for it and none is lost; no table is locked as a whole and nothing but the org's span rows is written. The cursor
`hub.org_member_span_fill` (one row: the last org done, `done` once every org is) commits with each org, so a stop
restarts after the last org done. An org created later is projected by its appends and is folded again only when its
ID sorts after the cursor, which writes the same rows.

An org whose stored log does not verify (`agent_hub.orgs.logs.StoredLogInvalid`: a damaged log or head, a founder
without a registered identity, also a platform log that does not verify) is no reason to stop the hub, which answers
only that org's requests with `503 unavailable` (`agent_hub.orgs.logs`): the fill logs it without content, records it
in `pending`, moves the cursor past it and goes on, so the start succeeds. Such an org keeps its newest membership per
member (its capacity chart counts those) until a pass fills it: every pass - at start and hourly - retries the
recorded orgs once each and drops an org from `pending` once it is filled. A database error is not caught: it fails
the pass as before. Once `done` and nothing is pending, a pass reads the one row and ends.

The cursor row is written by the first pass (no row: the fill has not started). On a hub that had no org yet, migration
`20261227003000_org_member_span_fill_seed` wrote it as `done`: there is nothing to fill, so a pass writes nothing and
no commit of it waits for the disk (ADR-1191, F-PR2306). The row is hub-wide state that names other orgs, so no org's
export carries it (`agent_hub.backup.tables.EXCLUDED_SEEDED`): a restore starts on an empty target, which holds the
seeded row, and checks the span rows it wrote against the log.

**The wait for the disk is no part of a statement** (ADR-1191, F-PR2306). A `COMMIT` that waits for the flush of the
write-ahead log takes as long as the disk stalls, over 100 ms on a busy one. So a step commits with
`synchronous_commit` off for its transaction only, and a pass that wrote something ends only once the log is on the
disk (`until_durable`: short reads with a pause between them). Every step is durable when the pass is over, so at the
start before the hub serves; a crash of the database before that forgets whole steps, each with its move of the cursor,
and the next pass does them again. A retry that filled nothing is rolled back: it wrote nothing but its locks.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.orgs import access_totals, projections
from agent_hub.orgs.logs import StoredLogInvalid

FILL_INTERVAL_SECONDS = 3600.0
"""How often a pass retries the orgs still pending (the sweep over every org ends with the first pass at start)."""
FLUSH_PAUSE_SECONDS = 0.02
"""The pause between two looks whether the log is on the disk (`until_durable`)."""
ENTER = (
    "INSERT INTO hub.org_member_span_fill (id)"
    " SELECT 1 FROM (SELECT pg_catalog.set_config('synchronous_commit', 'off', true) OFFSET 0) s"
    " ON CONFLICT (id) DO NOTHING"
)
NEXT = (
    "SELECT after_org, done, pg_catalog.set_config('synchronous_commit', 'off', true)"
    " FROM hub.org_member_span_fill WHERE id = 1 FOR UPDATE"
)
PENDING = (
    "SELECT pending, pg_catalog.set_config('synchronous_commit', 'off', true)"
    " FROM hub.org_member_span_fill WHERE id = 1 FOR UPDATE"
)
"""Each locks or enters the cursor and lets its transaction commit without waiting for the disk (module docstring)."""
MARK = (
    "SELECT pg_catalog.pg_logical_emit_message(true, 'orgs.fill_member_spans', '')::text,"
    " pg_catalog.set_config('synchronous_commit', 'off', true)"
)
"""Writes a record that changes nothing after everything committed before; its end in the log. The WAL writer flushes it
with its commit, while the log's insert position may lie past the last record, where no flush reaches on an idle hub."""
ON_DISK = "SELECT pg_catalog.pg_current_wal_flush_lsn() >= %s::pg_lsn"
LOG = logging.getLogger("agent_hub.orgs")


def fill_org(connection: Any, org: UUID, root_key: bytes) -> bool:
    """Fill the spans of `org` in a savepoint of the caller's transaction; False when its stored log does not verify
    (logged without content, nothing of it written)."""
    try:
        with connection.transaction():
            projections.fill_spans(connection, org, root_key)
    except StoredLogInvalid as failure:
        LOG.warning("orgs.fill_member_spans org_id=%s skipped: %s", org, failure)
        return False
    return True


def fill_next(connection: Any, root_key: bytes) -> tuple[UUID, bool] | None:
    """Fill the next org after the cursor and move the cursor to it - recorded in `pending` when its log does not
    verify -, or mark the sweep done when no org is left: `(org, filled)`, None when nothing is left."""
    found = connection.execute(NEXT).fetchone()
    if found is None or found[1]:
        return None
    after: UUID | None = found[0]
    row = connection.execute(
        "SELECT id FROM hub.org WHERE %(after)s::uuid IS NULL OR id > %(after)s::uuid ORDER BY id LIMIT 1",
        {"after": after},
    ).fetchone()
    if row is None:
        connection.execute("UPDATE hub.org_member_span_fill SET done = true WHERE id = 1")
        return None
    filled = fill_org(connection, row[0], root_key)
    connection.execute(
        "UPDATE hub.org_member_span_fill SET after_org = %(org)s,"
        " pending = CASE WHEN %(filled)s THEN pending ELSE array_append(array_remove(pending, %(org)s), %(org)s) END"
        " WHERE id = 1",
        {"org": row[0], "filled": filled},
    )
    return row[0], filled


def retry_next(connection: Any, root_key: bytes, tried: set[UUID]) -> tuple[UUID, bool] | None:
    """Retry the first pending org not in `tried`, dropped from `pending` once filled and kept otherwise:
    `(org, filled)`, None when none is left to try."""
    found = connection.execute(PENDING).fetchone()
    waiting = [org for org in (found[0] if found is not None else []) if org not in tried]
    if not waiting:
        return None
    org = waiting[0]
    filled = fill_org(connection, org, root_key)
    if filled:
        connection.execute(
            "UPDATE hub.org_member_span_fill SET pending = array_remove(pending, %s) WHERE id = 1", (org,)
        )
    return org, filled


def until_durable(pool: Any, sleep: Callable[[float], None] = time.sleep) -> None:
    """Return once everything committed before the call is on the disk, however long the disk takes; no transaction is
    open during a pause. PostgreSQL's WAL writer flushes a commit that did not wait within three times
    `wal_writer_delay`."""
    with transaction(pool) as connection:
        ((mark, _),) = connection.execute(MARK).fetchall()
    while True:
        with transaction(pool) as connection:
            ((on_disk,),) = connection.execute(ON_DISK, (mark,)).fetchall()
        if on_disk:
            return
        sleep(FLUSH_PAUSE_SECONDS)


def fill_member_spans(context: Any) -> int:
    """One pass (module docstring): the sweep over every org not yet done, then one retry of every org pending from an
    earlier pass, each org in its own transaction, all of them on the disk at its end; how many orgs were filled."""
    root_key = context.config.platform_root_key
    with transaction(context.pool) as connection:
        state = connection.execute("SELECT done, cardinality(pending) FROM hub.org_member_span_fill").fetchone()
        if state is None:
            # the first pass on a hub that had orgs when it was migrated: the fill starts
            connection.execute(ENTER)
    if state is not None and state[0] and state[1] == 0:
        return 0
    # the orgs this pass reached already: swept (a recorded one is retried by the next pass), or retried once
    tried: set[UUID] = set()
    filled = 0
    retrying = False
    # a sweep always writes, at least its end; a retry only when it fills
    written = state is None or not state[0]
    while True:
        with transaction(context.pool) as connection:
            outcome = retry_next(connection, root_key, tried) if retrying else fill_next(connection, root_key)
            if retrying and (outcome is None or not outcome[1]):
                raise psycopg.Rollback
        if outcome is None and retrying:
            if written or filled:
                until_durable(context.pool)
            return filled
        if outcome is None:
            retrying = True
            continue
        tried.add(outcome[0])
        filled += int(outcome[1])


JOBS = (
    # the pass at start has just run, so the first one beside the requests comes an interval later
    Job(
        "orgs.fill_member_spans",
        FILL_INTERVAL_SECONDS,
        fill_member_spans,
        initial_delay_seconds=FILL_INTERVAL_SECONDS,
        at_start=True,
    ),
    # the totals of the accounts and access the admins ask for (ADR-1811 section 5, `agent_hub.orgs.access_totals`)
    Job("orgs.access_totals", access_totals.INTERVAL_SECONDS, access_totals.count_totals),
)
