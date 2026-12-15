"""The one-time fill of the membership spans (ADR-027 section 4 `<area>/jobs.py:JOBS`; migration
`20261215074814_org_member_span`, 02-data-model.md section 2.2).

The migration copied the newest membership of every member from `hub.org_member` into `hub.org_member_span`; the
earlier memberships of a member that left and joined again before it are only in the membership log.
`orgs.fill_member_spans` writes them within the release, without a person: it runs at start (`at_start`: the hub serves
no request before every org is done, so no export or rebuild sees the incomplete table after the start) and folds the
log of one org after the other with the projection's own code (`agent_hub.orgs.projections.fill_spans`), each in its
own transaction under that org's row lock - the lock every append takes first, so a join or removal of the org waits
for it and none is lost; no table is locked as a whole and nothing but the org's span rows is written. The cursor
`hub.org_member_span_fill` (one row: the last org done, `done` once every org is) commits with each org, so a stop
restarts after the last org done; once `done`, a pass reads the one row and ends. An org created later is projected by
its appends and is folded again only when its ID sorts after the cursor, which writes the same rows.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.orgs import projections

FILL_INTERVAL_SECONDS = 3600.0
"""How often a pass looks whether the fill is done (it is after the first pass at start)."""


def fill_next(connection: Any, root_key: bytes) -> bool:
    """Fill the spans of the next org after the cursor and move the cursor to it, or mark the fill done when no org is
    left; True when an org was filled."""
    found = connection.execute(
        "SELECT after_org, done FROM hub.org_member_span_fill WHERE id = 1 FOR UPDATE"
    ).fetchone()
    if found is None or found[1]:
        return False
    after: UUID | None = found[0]
    row = connection.execute(
        "SELECT id FROM hub.org WHERE %(after)s::uuid IS NULL OR id > %(after)s::uuid ORDER BY id LIMIT 1",
        {"after": after},
    ).fetchone()
    if row is None:
        connection.execute("UPDATE hub.org_member_span_fill SET done = true WHERE id = 1")
        return False
    projections.fill_spans(connection, row[0], root_key)
    connection.execute("UPDATE hub.org_member_span_fill SET after_org = %s WHERE id = 1", (row[0],))
    return True


def fill_member_spans(context: Any) -> int:
    """One pass (module docstring): every org not yet done, each in its own transaction; how many."""
    filled = 0
    while True:
        with transaction(context.pool) as connection:
            if not fill_next(connection, context.config.platform_root_key):
                return filled
        filled += 1


JOBS = (Job("orgs.fill_member_spans", FILL_INTERVAL_SECONDS, fill_member_spans, at_start=True),)
