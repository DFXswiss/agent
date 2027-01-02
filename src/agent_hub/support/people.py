"""The organizations are told that a person joined or left support (ADR-096 sections 3 and 5, ADR-1191).

An append to the platform log that changes the roster stores what is to be told in one row of `support_people_due`
(`note`), however many organizations have a release; the person's own access changes in the append itself
(`agent_hub.support.store.sync_people`). The job `support.tell_people` (`agent_hub.support.jobs`) tells up to
`STEP_ORGS` organizations per transaction (`tell`), in a number of statements that does not grow with them: the
rotations their releases owe now are added to `org.rotation_pending`, and each change gets an audit row of the
organization and a notification to its admins.

An organization whose last try failed stays on the row and is named in its `failed_ids` too (`note_failed`), until it is
told. `GET /v1/orgs/{org}/support` shows what an organization still waits for (`pending`).

That transaction also sends the frames of the notifications (`agent_hub.notifications.rules.tell_rows`), so they reach
the browsers at every hub process with its commit, also when this one stops right after it.

An append waits for no stored row of `support_people_due`, but it may hold several organizations, taken in any order,
and another writer may hold the audit lock while it waits for an organization. So no two of them ever wait for each
other in a circle:
- a transaction that tells several organizations waits for none of them: one that is held stays on the row and is told
  alone; one that tells a single organization waits for it while it holds nothing but the row of `support_people_due`;
- while it holds an organization it only tries the audit lock: held by another, the transaction is rolled back, and the
  next one takes the audit lock first and then waits for no organization (`audited`, `agent_hub.support.jobs`).
The membership logs are verified before an organization is locked, so nobody waits for that."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, NamedTuple
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.audit.chain import AuditRow, append_audits, try_audit_lock
from agent_hub.crypto.encoding import format_time
from agent_hub.db.arrays import uuid_array
from agent_hub.jobs import wake
from agent_hub.log.rotation import as_json
from agent_hub.log.state import Scope
from agent_hub.notifications.rules import tell_rows
from agent_hub.orgs import logs as org_logs
from agent_hub.support import notify, store

Connection = psycopg.Connection[Any]
JOB = "support.tell_people"
"""The job that tells the organizations (`agent_hub.support.jobs`), woken by the append after its commit."""
PAGE_ROWS = 100
"""How many waiting rows one statement of the job reads, the oldest first; a pass reads page by page to the last one."""
STEP_ORGS = 50
"""How many organizations one transaction tells at most: it holds their rows, so an append to one of them waits for it
only a short time."""
STEP_ROWS = 100
"""How many audit rows one transaction writes at most (one per organization and change), unless the changes of a single
organization are more."""


WOKEN: set[UUID] = set()
"""The rows of `support_people_due` whose append woke the job in this process (`wake_for`), until the job forgets them.
A row it finds that is not in here has lost its event."""


class Waiting(NamedTuple):
    """One row of `support_people_due`: its time and ID, the organizations it still names and the number of changes."""

    at: datetime
    due: UUID
    orgs: list[UUID]
    changes: int


def note(connection: Connection, joined: Sequence[str], left: Sequence[str], at: datetime) -> UUID | None:
    """Store that the users `joined` and `left` support, for every organization with an active release; the row, for
    which the caller wakes the job after its commit (`wake_for`), None when there is nothing to tell."""
    if not joined and not left:
        return None
    stored = connection.execute(
        "INSERT INTO hub.support_people_due (id, joined_ids, left_ids, org_ids, at)"
        " SELECT gen_random_uuid(), %s::uuid[], %s::uuid[], array_agg(DISTINCT org_id ORDER BY org_id), %s"
        " FROM hub.support_release HAVING count(*) > 0 RETURNING id",
        (uuid_array(joined), uuid_array(left), at),
    ).fetchone()
    return None if stored is None else stored[0]


def wake_for(due: UUID) -> None:
    """The event of the committed row `due`: the job begins its next pass now and knows what woke it."""
    WOKEN.add(due)
    wake(JOB)


def waiting(connection: Connection, after: tuple[datetime, UUID] | None) -> list[Waiting]:
    """The next `PAGE_ROWS` waiting rows behind the row `after` (its time and ID; None: from the oldest on)."""
    at, due = after or (None, None)
    rows = connection.execute(
        "SELECT at, id, org_ids, cardinality(joined_ids) + cardinality(left_ids) FROM hub.support_people_due"
        " WHERE %s::timestamptz IS NULL OR (at, id) > (%s::timestamptz, %s::uuid) ORDER BY at, id LIMIT %s",
        (at, at, due, PAGE_ROWS),
    ).fetchall()
    return [Waiting(*row) for row in rows]


def steps(found: Waiting) -> list[list[UUID]]:
    """The organizations of the row, split into what one transaction tells each (`STEP_ORGS`, `STEP_ROWS`)."""
    size = max(1, min(STEP_ORGS, STEP_ROWS // max(1, found.changes)))
    return [found.orgs[start : start + size] for start in range(0, len(found.orgs), size)]


def tell(
    connection: Connection, root: bytes, due: UUID, org_ids: Sequence[UUID], audited: bool = False
) -> list[UUID] | None:
    """Tell the organizations what the row names and take them off it, the last ones with the row; those told. None when
    all of them are told already or another process holds the row. Of several, those whose row is held or missing are
    left; one alone is waited for, unless the caller holds the audit lock (`audited`). `AuditHeld` when another
    transaction holds that lock: the caller rolls back (module docstring)."""
    found = connection.execute(
        "SELECT joined_ids, left_ids, at, cardinality(org_ids),"
        " ARRAY(SELECT o FROM unnest(org_ids) AS o WHERE o = ANY(%s::uuid[]) ORDER BY o)"
        " FROM hub.support_people_due WHERE id = %s FOR UPDATE SKIP LOCKED",
        (uuid_array(org_ids), due),
    ).fetchone()
    if found is None or not found[4]:
        return None
    joined, left, at, count, named = found
    told: list[UUID]
    # before an organization is locked: a log this process does not keep yet (after a start) takes long to verify
    unlocked = org_logs.org_rows(connection, named)
    org_logs.verified_logs(connection, unlocked, org_logs.platform_state(connection, root))
    if len(named) == 1 and not audited:
        alone = org_logs.org_row(connection, named[0], lock=True)
        orgs, told = [] if alone is None else [alone], named
    else:
        orgs = org_logs.org_rows(connection, named, lock_free=True)
        told = [org.id for org in orgs]
    _take_off(connection, due, told, last=len(told) == count)
    if not orgs:  # all held, or a release row without its org (a damaged table): nothing to rotate, nobody to tell
        return told
    platform = org_logs.platform_state(connection, root)
    logs = org_logs.verified_logs(connection, orgs, platform)  # kept by now, unless an append came in between
    _owe(connection, orgs, store.owed_of(connection, [logs[org.id].state for org in orgs], store.roster(platform)))
    changes = [("joined", str(user)) for user in joined] + [("left", str(user)) for user in left]
    tell_rows(connection, notify.people_notices(connection, told, changes, at))
    try_audit_lock(connection)
    append_audits(connection, [_audit(org, change, user, at) for org in told for change, user in changes])
    return told


def note_failed(connection: Connection, due: UUID, org: UUID) -> None:
    """Store that the last try to tell the organization failed, once, while the row still names it. A row another
    process holds is left alone: that process tells of it now."""
    connection.execute(
        "UPDATE hub.support_people_due SET failed_ids = failed_ids || %(org)s::uuid WHERE id ="
        " (SELECT id FROM hub.support_people_due WHERE id = %(due)s AND %(org)s = ANY(org_ids)"
        " AND NOT %(org)s = ANY(failed_ids) FOR UPDATE SKIP LOCKED)",
        {"org": org, "due": due},
    )


def pending(connection: Connection, org: UUID) -> dict[str, Any] | None:
    """What the organization still waits to be told of: the time of the oldest waiting row that names it, and whether
    the last try of one of its rows failed; None when nothing waits. The table holds only what waits, so it is read
    without an index."""
    since, failed = connection.execute(
        "SELECT min(at), bool_or(%(org)s = ANY(failed_ids)) FROM hub.support_people_due WHERE %(org)s = ANY(org_ids)",
        {"org": org},
    ).fetchall()[0]
    return None if since is None else {"since": format_time(since), "failed": failed}


def _take_off(connection: Connection, due: UUID, told: Sequence[UUID], *, last: bool) -> None:
    """Take the organizations off the row, which goes with the `last` ones."""
    if last:
        connection.execute("DELETE FROM hub.support_people_due WHERE id = %s", (due,))
    elif told:
        connection.execute(
            "UPDATE hub.support_people_due SET org_ids = ARRAY(SELECT k.id FROM unnest(org_ids) WITH ORDINALITY"
            " AS k(id, n) WHERE NOT k.id = ANY(%(told)s::uuid[]) ORDER BY k.n),"
            " failed_ids = ARRAY(SELECT f FROM unnest(failed_ids) AS f WHERE NOT f = ANY(%(told)s::uuid[]))"
            " WHERE id = %(due)s",
            {"told": uuid_array(told), "due": due},
        )


def _owe(connection: Connection, orgs: Sequence[org_logs.OrgRow], owed: Sequence[Sequence[Scope]]) -> None:
    """Add to `rotation_pending` of each organization, whose row the caller holds locked, the scopes at its place."""
    changed: list[tuple[UUID, Jsonb]] = []
    for org, scopes in zip(orgs, owed, strict=True):
        stored = frozenset(org.rotation_pending)
        if not stored.issuperset(scopes):
            changed.append((org.id, Jsonb(as_json(stored | frozenset(scopes)))))
    if changed:
        connection.execute(
            "UPDATE hub.org o SET rotation_pending = k.pending FROM unnest(%s::uuid[], %b::jsonb[]) AS k(id, pending)"
            " WHERE o.id = k.id",
            (uuid_array(org for org, _pending in changed), [pending for _org, pending in changed]),
        )


def _audit(org: UUID, change: str, user: str, at: datetime) -> AuditRow:
    return AuditRow(
        at=at,
        actor_kind="operator",
        action="support.people",
        result="ok",
        org_id=org,
        target_kind="user",
        target_id=user,
        detail={"change": change},
    )
