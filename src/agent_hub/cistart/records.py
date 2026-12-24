"""The start of the light checks a Review 1 record queues for a pull request outside the core repositories
(docs/platform/pull-request-records.md, "Light checks, Ready and the prompts outside the core repositories"; migration
`20261224090000_ci_start_record`).

While `pull_records` and `pull_records_all_repositories` are on (`agent_hub.records.outside.on`), the transaction that
stores a Review 1 record without merge blocker of a pull request outside the core repositories also stores a start of
origin `record` of its head (`queue`, called by `agent_hub.operations.review_records.record`): the row's workgroup and
task (`hub.pull_record_pull`), the registering `review.verdict` operation and its device, no check names, `open`,
audited `pr.ci_start` `queued` by the hub. Nothing in that
transaction waits for GitHub or a device, and nothing is queued for a Review 2, for a Review 1 with a merge blocker, for
a record of a core pull request (the CI controller starts those) or while either switch is off.

The device that registered the record - it keeps that operation and with it the account the session acts with - reads
its open starts whose head is still the row's head (`open_starts`, `GET /v1/device/light-starts`, oldest first, at
most `DEVICE_SHOWN`) and ends each once (`end`, `POST /v1/device/light-starts/{start}`): `taken` once it dispatched the
repository's light workflows with that operation's account (`agent_runner.github.light_starts`), or `refused` with the
one reason only it can judge (`DEVICE_REASONS`). The end is one conditional update of an open start of a current head
that names the device, so a start is taken at most once, also across restarts; the same end again by the same device
answers the same state, any other is `409 conflict` `ended`, and a start whose head was pushed over or that
no device ended within `store.OPEN_FOR_S` is `409 conflict` `not_the_head` or `expired` (`state_of`, derived, never
written). A pushed-over head gets its own start from its own Review 1 record. The hub deletes no row.

**Statements** (ADR-1191, each one bounded read or write by a key or one index range): `queue` one insert from the row
by its primary key with the duplicate probe of `ci_start_open_head`; `open_starts` one range of `ci_start_open_device`
joined to the row by `pull_record_pull_key`, at most `DEVICE_SHOWN + 1` rows; `end` one conditional update by the
primary key and, without a row, one read by it.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, LiteralString, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.records import outside
from agent_hub.records.store import Record

from . import store

Connection = psycopg.Connection[Any]
DEVICE_SHOWN = 20
"""The oldest open starts of its tasks one read of a device answers; `cut` says when more are open."""
DEVICE_REASONS = ("no_light_workflows", "not_dispatchable", "workflow_changed")
"""The reasons only the device judges (`LightEndRequest.reason`, the table's `CHECK`): the trusted
`.github/pr-guard.json` names no light workflow, the pull request may get none (`agent_runner.ci.light.refusal`), or its
branch changed or added a listed workflow."""
DERIVED = ("not_the_head", "expired")
"""The states of an open start of a record that the hub derives when it reads it (`state_of`), never writes."""
QUEUE: LiteralString = (
    "INSERT INTO hub.ci_start (id, org_id, wg_id, repo, number, head_sha, checks, origin, task_id, operation_id,"
    " for_device, state, created_at) SELECT %(id)s, p.org_id, p.wg_id, p.repo, p.number, p.head_sha, '{}', 'record',"
    " p.task_id, %(operation)s, %(device)s, 'open', %(now)s"
    " FROM hub.pull_record_pull p WHERE p.id = %(pull)s AND p.head_sha = %(head)s AND NOT EXISTS (SELECT 1 FROM"
    " hub.ci_start s WHERE s.org_id = p.org_id AND s.repo = p.repo AND s.number = p.number AND s.head_sha = p.head_sha"
    " AND s.state = 'open' AND s.created_at > %(since)s) RETURNING id, org_id, wg_id"
)
"""The start of the row's head, unless one is open (`ci_start_open_head`); the row is held by `insert_record`
(`agent_hub.records.store.LOCK_OUTSIDE`), so two records of the head cannot both pass the probe."""
_COLUMNS = (
    "s.id, s.org_id, s.wg_id, s.repo, s.number, s.head_sha, s.task_id, s.state, s.reason, s.created_at, s.operation_id"
)
OPEN: LiteralString = cast(
    LiteralString,
    f"SELECT {_COLUMNS} FROM hub.ci_start s JOIN hub.pull_record_pull p ON p.org_id = s.org_id AND p.repo = s.repo"
    " AND p.number = s.number AND p.head_sha = s.head_sha"
    " WHERE s.for_device = %(device)s AND s.state = 'open' AND s.origin = 'record' AND s.created_at > %(since)s"
    " ORDER BY s.created_at, s.id LIMIT %(limit)s",
)
END: LiteralString = cast(
    LiteralString,
    "UPDATE hub.ci_start s SET state = %(state)s, reason = %(reason)s, ended_at = %(now)s, device_id = %(device)s"
    " FROM hub.pull_record_pull p WHERE s.id = %(start)s AND s.origin = 'record' AND s.state = 'open'"
    " AND s.created_at > %(since)s AND s.for_device = %(device)s AND p.org_id = s.org_id AND p.repo = s.repo"
    f" AND p.number = s.number AND p.head_sha = s.head_sha RETURNING {_COLUMNS}",
)
"""The one end of an open start of a current head that names the device (module docstring)."""
ONE: LiteralString = cast(
    LiteralString,
    f"SELECT {_COLUMNS}, s.device_id, p.head_sha FROM hub.ci_start s LEFT JOIN hub.pull_record_pull p"
    " ON p.org_id = s.org_id AND p.repo = s.repo AND p.number = s.number"
    " WHERE s.id = %(start)s AND s.origin = 'record' AND s.for_device = %(device)s",
)
"""A start of a record the device is to take, by its key, with its row's current head."""


def queue(
    connection: Connection, record: Record, *, switches: Any, now: datetime, operation: UUID, device: UUID
) -> UUID | None:
    """Store the start of the light checks of a stored record (module docstring), in its transaction, for the device
    `device` that registered it with the operation `operation`; its ID, None when the record queues none or a start of
    its head is open."""
    if not outside.on(switches) or not record.outside or record.kind != "review" or record.run != 1:
        return None
    if (record.counts or {}).get("merge_blocker", 0) != 0:
        return None
    since = now - timedelta(seconds=store.OPEN_FOR_S)
    ident = UUID(uuid7(int(now.timestamp() * 1000)))
    params = {
        "id": ident,
        "now": now,
        "pull": record.repo,
        "head": record.head,
        "since": since,
        "operation": operation,
        "device": device,
    }
    row = connection.execute(QUEUE, params).fetchone()
    if row is None:
        return None
    append_audit(connection, _audit(now=now, kind="hub", actor=None, row=row, event="queued", state="open"))
    return ident


def _audit(
    *, now: datetime, kind: str, actor: UUID | None, row: Any, event: str, state: str, reason: str | None = None
) -> AuditRow:
    """One `pr.ci_start` row of a start of a record (`store.audit_row`, no check names: `checks` 0; the hub's own
    `queued` names no actor)."""
    return store.audit_row(
        now=now,
        kind=kind,
        actor=actor,
        org=cast(UUID, row[1]),
        wg=cast(UUID, row[2]),
        target=str(row[0]),
        event=event,
        state=state,
        reason=reason,
        checks=0,
    )


def state_of(row: Any, now: datetime) -> str:
    """The state of a start of a record as the hub reads it (`ONE`): a stored end as it is; an open start whose row
    names another head `not_the_head`, older than `store.OPEN_FOR_S` `expired`, else `open`."""
    state, created, current = row[7], row[9], row[12]
    if state != "open":
        return str(state)
    if current != row[5]:
        return "not_the_head"
    if created <= now - timedelta(seconds=store.OPEN_FOR_S):
        return "expired"
    return "open"


def open_starts(connection: Connection, device: UUID, now: datetime) -> dict[str, Any]:
    """`GET /v1/device/light-starts` (module docstring): `{starts: [{id, task_id, operation_id, repo, number, head_sha,
    created_at}], cut}`, the oldest `DEVICE_SHOWN` open starts the device is to take whose head is the row's head."""
    since = now - timedelta(seconds=store.OPEN_FOR_S)
    rows = connection.execute(OPEN, {"device": device, "since": since, "limit": DEVICE_SHOWN + 1}).fetchall()
    starts = [
        {
            "id": str(row[0]),
            "task_id": str(row[6]),
            "operation_id": str(row[10]),
            "repo": row[3],
            "number": row[4],
            "head_sha": row[5],
            "created_at": format_time(row[9]),
        }
        for row in rows[:DEVICE_SHOWN]
    ]
    return {"starts": starts, "cut": len(rows) > DEVICE_SHOWN}


def end(
    connection: Connection, device: UUID, start: UUID, outcome: str, reason: str | None, *, now: datetime
) -> dict[str, Any]:
    """`POST /v1/device/light-starts/{start}` (module docstring): `{state}` after the end. A start another device is to
    take is `404 not_found`, as one that does not exist."""
    since = now - timedelta(seconds=store.OPEN_FOR_S)
    state = "taken" if outcome == "taken" else "refused"
    params = {"state": state, "reason": reason, "now": now, "device": device, "start": start, "since": since}
    row = connection.execute(END, params).fetchone()
    if row is not None:
        audit = _audit(now=now, kind="device", actor=device, row=row, event=state, state=state, reason=reason)
        append_audit(connection, audit)
        return {"state": state}
    known = connection.execute(ONE, {"start": start, "device": device}).fetchone()
    if known is None:
        raise HubError("not_found")
    current = state_of(known, now)
    if current in DERIVED:
        raise HubError("conflict", detail={"reason": current})
    if (known[7], known[8], known[11]) == (state, reason, device):
        unchanged()  # the same end again by the same device (a lost answer): nothing changes, nothing is audited
        return {"state": state}
    raise HubError("conflict", detail={"reason": "ended"})
