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

The cursor row is written by the first pass (no row: the fill has not started). It is hub-wide state that names other
orgs, so no org's export carries it (`agent_hub.backup.tables.EXCLUDED`): a restore starts on an empty target, and the
hub's first start fills again, which writes the span rows the restore already holds.

**No wait for the disk.** Every transaction of a pass that writes commits with `synchronous_commit` off, for itself
only, set in the statement that enters or locks the cursor (`ENTER`, `NEXT`, `PENDING`), as the back-fills of
`agent_hub.subscriptions.usagehours` and `agent_hub.subscriptions.steps` do (ADR-1191, ADR-2721): a COMMIT that waited
for the flush of the write-ahead log took over 100 ms while others wrote, also for the one row of the cursor. The span
rows of an org and the cursor change in one transaction, so a crash of the database before the next flush forgets the
step as a whole, and the next pass folds the same org again from its log, which writes the same rows. An append to the
org takes the org row's lock after the step and commits with a wait for the disk, which flushes the step with it.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.orgs import access_totals, projections
from agent_hub.orgs.logs import StoredLogInvalid

FILL_INTERVAL_SECONDS = 3600.0
"""How often a pass retries the orgs still pending (the sweep over every org ends with the first pass at start)."""
LOG = logging.getLogger("agent_hub.orgs")
ENTER = (
    "INSERT INTO hub.org_member_span_fill (id)"
    " SELECT 1 FROM (SELECT pg_catalog.set_config('synchronous_commit', 'off', true) OFFSET 0) s"
    " ON CONFLICT (id) DO NOTHING"
)
"""Writes the cursor row when it is missing; its transaction commits without waiting for the disk (module
docstring)."""
NEXT = (
    "SELECT after_org, done, pg_catalog.set_config('synchronous_commit', 'off', true)"
    " FROM hub.org_member_span_fill WHERE id = 1 FOR UPDATE"
)
"""Locks the cursor for a step of the sweep and lets the step's transaction commit without waiting for the disk."""
PENDING = (
    "SELECT pending, pg_catalog.set_config('synchronous_commit', 'off', true)"
    " FROM hub.org_member_span_fill WHERE id = 1 FOR UPDATE"
)
"""Locks the cursor for a retry of a recorded org and lets its transaction commit without waiting for the disk."""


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


def fill_member_spans(context: Any) -> int:
    """One pass (module docstring): the sweep over every org not yet done, then one retry of every org pending from an
    earlier pass, each org in its own transaction; how many orgs were filled."""
    root_key = context.config.platform_root_key
    with transaction(context.pool) as connection:
        state = connection.execute("SELECT done, cardinality(pending) FROM hub.org_member_span_fill").fetchone()
        if state is None:
            # the first pass after the migration (or after a restore into an empty hub): the fill starts
            connection.execute(ENTER)
    if state is not None and state[0] and state[1] == 0:
        return 0
    # the orgs this pass reached already: swept (a recorded one is retried by the next pass), or retried once
    tried: set[UUID] = set()
    filled = 0
    retrying = False
    while True:
        with transaction(context.pool) as connection:
            outcome = retry_next(connection, root_key, tried) if retrying else fill_next(connection, root_key)
        if outcome is None and retrying:
            return filled
        if outcome is None:
            retrying = True
            continue
        tried.add(outcome[0])
        filled += int(outcome[1])


JOBS = (
    Job("orgs.fill_member_spans", FILL_INTERVAL_SECONDS, fill_member_spans, at_start=True),
    # the totals of the accounts and access the admins ask for (ADR-1811 section 5, `agent_hub.orgs.access_totals`)
    Job("orgs.access_totals", access_totals.INTERVAL_SECONDS, access_totals.count_totals),
)
