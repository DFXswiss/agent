"""The organizations are told that a person joined or left support (ADR-096 sections 3 and 5, ADR-1191).

An append to the platform log that changes the roster stores what is to be told in one row of `support_people_due`
(`note`), however many organizations have a release; the person's own access changes in the append itself
(`agent_hub.support.store.sync_people`). The job `support.tell_people` (`agent_hub.support.jobs`) tells one
organization per transaction (`tell`): the rotations its releases owe now are added to `org.rotation_pending`, and
each change gets an audit row of the organization and a notification to its admins.

Lock order of that transaction: the row of `support_people_due`, the organization, the audit lock. An append waits for
no stored row of that table, so the two never wait for each other in a circle."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audits
from agent_hub.db.arrays import uuid_array
from agent_hub.jobs import wake
from agent_hub.notifications.rules import Notification
from agent_hub.orgs import logs as org_logs
from agent_hub.support import notify, store

Connection = psycopg.Connection[Any]
JOB = "support.tell_people"
"""The job that tells the organizations (`agent_hub.support.jobs`), woken by the append after its commit."""
PAGE_ROWS = 100
"""How many waiting rows one statement of the job reads, the oldest first; a pass reads page by page to the last one."""


WOKEN: set[UUID] = set()
"""The rows of `support_people_due` whose append woke the job in this process (`wake_for`), until the job forgets them.
A row it finds that is not in here has lost its event."""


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


def waiting(connection: Connection, after: tuple[datetime, UUID] | None) -> list[tuple[datetime, UUID, list[UUID]]]:
    """The next `PAGE_ROWS` waiting rows behind the row `after` (its time and ID; None: from the oldest on), each with
    the organizations it still names."""
    at, due = after or (None, None)
    return connection.execute(
        "SELECT at, id, org_ids FROM hub.support_people_due"
        " WHERE %s::timestamptz IS NULL OR (at, id) > (%s::timestamptz, %s::uuid) ORDER BY at, id LIMIT %s",
        (at, at, due, PAGE_ROWS),
    ).fetchall()


def tell(connection: Connection, root: bytes, due: UUID, org_id: UUID) -> list[Notification] | None:
    """Tell the organization what the row names and take it off the row, the last one with the row; the notifications
    to publish after the commit. None when it is told already or another process holds the row."""
    found = connection.execute(
        "SELECT joined_ids, left_ids, at, cardinality(org_ids) FROM hub.support_people_due"
        " WHERE id = %s AND %s = ANY(org_ids) FOR UPDATE SKIP LOCKED",
        (due, org_id),
    ).fetchone()
    if found is None:
        return None
    joined, left, at, count = found
    if count == 1:
        connection.execute("DELETE FROM hub.support_people_due WHERE id = %s", (due,))
    else:
        connection.execute(
            "UPDATE hub.support_people_due SET org_ids = array_remove(org_ids, %s) WHERE id = %s", (org_id, due)
        )
    org = org_logs.org_row(connection, org_id, lock=True)
    if org is None:  # a release row without its org (a damaged table): nothing to rotate and nobody to tell
        return []
    platform = org_logs.platform_state(connection, root)
    log = org_logs.verified_log(connection, org, platform)
    store.merge_pending(connection, org.id, store.owed(connection, log.state, store.roster(platform)))
    changes = [("joined", str(user)) for user in joined] + [("left", str(user)) for user in left]
    notices = notify.people_notices(connection, org.id, changes, at)
    append_audits(connection, [_audit(org.id, change, user, at) for change, user in changes])
    return notices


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
