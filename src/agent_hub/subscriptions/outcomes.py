"""The outcome of a subscription's measurement: a reading, or a failure with its cause (ADR-1892 section 6d;
`hub.subscription_failure`, migration `20261227143500_subscription_failure`).

**The rule**: a subscription record of either program is listed, counted and shown only once its measurement has an
outcome; the choice of a subscription for a session does not wait for it. The device that measures the owner reads a new
record at once (`agent_runner.quota.after_login`), outside every request, and reports a reading or why there is none. No
answer of the hub knows a third state.

- `HAS_OUTCOME`: the rule as an SQL condition over a record `c`, for the statements that select records themselves.
- `LISTED`: `HAS_OUTCOME` and no unfinished record (`UNFINISHED`, `agent_hub.subscriptions.unfinished`): what every
  list, count and figure holds.
- `pending(connection, records)`: those of the given records that are not `LISTED`, in one statement.
- `fail(connection, ...)`: a device's report of a measurement that gave no reading. The newer report wins, and a report
  older than the record's reading is dropped. A record that has a reading keeps showing it, with the failure of a
  later round beside it (`beside`).
- `ended(connection, ...)`: a reading ends the failures reported before it.
- `failures(connection, records)`: the failures of the given records, by record; a row shows them by `beside`.
- `forget(connection, ...)`: a new record of the kind whose readings are kept by its owner (`KEPT_BY_OWNER`) starts
  without what the owner's record before it left: neither its reading nor its refusal is an outcome of the new one.
- `of_former(connection, ...)`: whether a late report is about the record before the stored one, so that nothing it
  says counts for the new one.
- `expire(connection, now)`: the job `subscriptions.outcomes`. A record whose measurement no device reported within
  `WAIT` of its last change gets the failure `no_device`, so none stays out of the lists for longer than that.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any, Literal, get_args
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.subscription_kinds import SUBSCRIPTION_KINDS
from agent_hub.subscriptions.reported import KEPT_BY_OWNER, by_owner

Connection = psycopg.Connection[Any]
Cause = Literal["rate_limited", "unreachable", "provider_error", "invalid_answer", "no_windows", "unopened", "no_login"]
"""Why a device's measurement gave no reading: the provider's `429`, no connection or a timeout, another status, a
document out of form, a document without a window, a record that does not open on the device, a record without a
login."""
CAUSES: tuple[str, ...] = get_args(Cause)
NO_DEVICE = "no_device"
"""The hub's own cause: no device reported an outcome within `WAIT`."""
WAIT = timedelta(minutes=2)
"""How long a changed record waits for its first outcome before the hub names `NO_DEVICE`."""
EXPIRED_AT_ONCE = 200
"""The most records one statement of `expire` ends; the job repeats it while it is full."""

HAS_OUTCOME = (
    "(EXISTS (SELECT 1 FROM hub.subscription_quota oq WHERE oq.credential_id = c.id)"
    " OR EXISTS (SELECT 1 FROM hub.subscription_failure ox WHERE ox.credential_id = c.id)"
    f" OR ({KEPT_BY_OWNER} AND ("
    "EXISTS (SELECT 1 FROM hub.quota_snapshot os WHERE os.owner_id = c.owner_id)"
    " OR EXISTS (SELECT 1 FROM hub.quota_unreadable ou WHERE ou.owner_id = c.owner_id))))"
)
"""Over a record `c` of `hub.credential`: its measurement has an outcome. Each branch is a probe of a primary key (some
readings are kept by owner, `reported.KEPT_BY_OWNER`)."""
REMOVED = (
    "EXISTS (SELECT 1 FROM hub.row_history h WHERE h.table_name = 'credential' AND h.op = 'delete'"
    " AND h.row_key ->> 'id' = c.id::text)"
)
"""Over a record `c`: a record of its ID was removed before, by the history row every deletion leaves (rule E-66); a
probe of the partial index over the removed credential records."""
INCOMPLETE = "login_incomplete"
ADDRESS_UNKNOWN = "address_unknown"
UNSHOWN = (INCOMPLETE, ADDRESS_UNKNOWN)
"""The needs of a record that is in no list, so no answer names them (`agent_hub.subscriptions.unfinished`)."""
NEVER = (
    "EXISTS (SELECT 1 FROM hub.subscription_need un WHERE un.credential_id = c.id"
    f" AND un.cause = '{INCOMPLETE}' AND un.record_version = c.version)"
)
"""Over a record `c`: its login never completed, so it never served anything."""
UNFINISHED = (
    "EXISTS (SELECT 1 FROM hub.subscription_need un WHERE un.credential_id = c.id"
    f" AND ((un.cause = '{INCOMPLETE}' AND un.record_version = c.version)"
    " OR (c.address_legacy AND un.blocker IS NOT NULL)))"
)
"""Over a record `c`: its login never completed, or it is a record from before without an address whose login needs a
person (`agent_hub.subscriptions.unfinished`); a probe of the primary key of the needs."""
LISTED = f"({HAS_OUTCOME} AND NOT {UNFINISHED})"
"""Over a record `c`: it is listed and counted."""
COSTED = f"({HAS_OUTCOME} AND NOT {NEVER})"
"""Over a record `c`: its cost counts. A record from before without an address is in no list (`UNFINISHED`), but its use
stays in every sum, so its cost stays beside it."""
PRIMARY = "SELECT id FROM hub.credential WHERE owner_id = %s AND kind = %s AND is_primary"
PENDING = "SELECT c.id FROM hub.credential c WHERE c.id = ANY(%s::uuid[]) AND NOT " + LISTED
_AT = "SELECT c.created_at FROM hub.credential c WHERE c.owner_id = %(owner)s AND "
STORED = _AT + "c.id = %(id)s FOR KEY SHARE OF c"
STORED_PRIMARY = _AT + "c.kind = %(kind)s AND c.is_primary FOR KEY SHARE OF c"
"""When the record a report is about was stored. The lock keeps it from being removed and stored again before the
report is kept."""
FORMER = "SELECT 1 FROM hub.credential c WHERE c.id = %(id)s AND " + REMOVED
FORMER_PRIMARY = (
    "SELECT 1 FROM hub.row_history h WHERE h.sel_kind IN ('user', 'org') AND h.sel_id = %(owner)s"
    " AND h.table_name = 'credential' AND ((h.op = 'delete' AND h.old_values ->> 'kind' = %(kind)s)"
    " OR (h.op = 'update' AND h.old_values ? 'owner_id')) LIMIT 1"
)
"""Whether there was a record before the stored one that a report may be about: one of the same ID; for a report without
an ID one of the owner's that was removed, of the kind, or moved to another owner."""
FAIL = (
    "INSERT INTO hub.subscription_failure (credential_id, owner_id, cause, failed_at, device_id)"
    " SELECT c.id, c.owner_id, %(cause)s, %(at)s, %(device)s FROM hub.credential c"
    " WHERE c.id = %(id)s AND c.owner_id = %(owner)s AND c.kind = ANY(%(kinds)s::text[])"
    " AND NOT EXISTS (SELECT 1 FROM hub.subscription_quota q WHERE q.credential_id = c.id AND q.fetched_at > %(at)s)"
    " ON CONFLICT (credential_id) DO UPDATE SET cause = EXCLUDED.cause, failed_at = EXCLUDED.failed_at,"
    " device_id = EXCLUDED.device_id WHERE hub.subscription_failure.failed_at <= EXCLUDED.failed_at"
)
END = (
    "DELETE FROM hub.subscription_failure x WHERE x.credential_id = %s AND x.owner_id = %s AND x.failed_at <= %s"
    " AND EXISTS (SELECT 1 FROM hub.credential c WHERE c.id = x.credential_id AND c.kind = %s)"
)
FAILURES = "SELECT credential_id, cause, failed_at FROM hub.subscription_failure WHERE credential_id = ANY(%s::uuid[])"
FORGET = (
    "WITH read AS (DELETE FROM hub.quota_snapshot WHERE owner_id = %(owner)s)"
    " DELETE FROM hub.quota_unreadable WHERE owner_id = %(owner)s"
)
EXPIRE = (
    "INSERT INTO hub.subscription_failure (credential_id, owner_id, cause, failed_at)"
    " SELECT c.id, c.owner_id, '" + NO_DEVICE + "', %(now)s FROM hub.credential c"
    " WHERE c.kind = ANY(%(kinds)s::text[]) AND c.updated_at <= %(before)s AND NOT "
    + HAS_OUTCOME
    + " ORDER BY c.id LIMIT %(most)s ON CONFLICT (credential_id) DO NOTHING RETURNING credential_id, owner_id"
)


def pending(connection: Connection, records: Iterable[UUID | str]) -> set[UUID]:
    """The records of `records` that are in no list (`LISTED`): without an outcome of their measurement yet, or
    unfinished; no statement without a record."""
    asked = sorted({str(record) for record in records})
    if not asked:
        return set()
    return {UUID(str(row[0])) for row in connection.execute(PENDING, (asked,)).fetchall()}


def primary(connection: Connection, owner: UUID, kind: str) -> UUID | None:
    """The record a report without a record ID is about: the owner's one of `kind` an older runner reads."""
    row = connection.execute(PRIMARY, (owner, kind)).fetchone()
    return None if row is None else UUID(str(row[0]))


def fail(connection: Connection, *, record: UUID, owner: UUID, cause: str, at: datetime, device: UUID) -> None:
    """Keep the failure a device reported (module docstring); dropped without an error when the owner holds no such
    subscription record (it may have been deleted meanwhile)."""
    kinds = sorted(SUBSCRIPTION_KINDS)
    names = {"id": record, "owner": owner, "cause": cause, "at": at, "device": device, "kinds": kinds}
    connection.execute(FAIL, names)


def ended(connection: Connection, *, record: UUID, owner: UUID, kind: str, at: datetime) -> None:
    """End the failure of a record that was read at `at` (module docstring). `kind`: the kind the report reads; a
    renewal report of the second program names no family and is about no reading, so it ends nothing."""
    connection.execute(END, (record, owner, at, kind))


def forget(connection: Connection, *, owner: UUID, kind: str) -> None:
    """Remove what an earlier primary record of `kind` left with its owner (module docstring), in the transaction that
    stores a new one."""
    if by_owner(kind, True):
        connection.execute(FORGET, {"owner": owner})


def of_former(connection: Connection, *, owner: UUID, kind: str, record: UUID | None, at: datetime) -> bool:
    """Whether a measurement of the time `at` was of the record before the stored one (ADR-1892 section 6d): it is from
    before the stored one was created, and there was one before. `record`: the ID the report names; without it the
    report is about the owner's primary record of `kind`. The first record of an owner has none before it, so a device
    whose clock runs behind never loses its first reading."""
    names = {"owner": owner, "kind": kind, "id": record}
    when, former = (STORED_PRIMARY, FORMER_PRIMARY) if record is None else (STORED, FORMER)
    stored = connection.execute(when, names).fetchone()
    if stored is None:  # none, or it was removed while the statement waited for its lock: look for the one in its place
        stored = connection.execute(when, names).fetchone()
    if stored is None or at >= stored[0]:
        return False
    return connection.execute(former, names).fetchone() is not None


def failures(connection: Connection, records: Iterable[UUID | str]) -> dict[UUID, dict[str, Any]]:
    """Record ID -> `{cause, at}` of the given records that have a failure (`beside`)."""
    asked = sorted({str(record) for record in records})
    if not asked:
        return {}
    rows = connection.execute(FAILURES, (asked,)).fetchall()
    return {UUID(str(record)): {"cause": str(cause), "at": format_time(at)} for record, cause, at in rows}


def beside(failure: dict[str, Any] | None, reading: dict[str, Any] | None) -> dict[str, Any] | None:
    """The failure a row shows with its newest reading (`fetched_at` as text): why there is none, or why a measurement
    after it gave none; a failure from before the reading is over."""
    if failure is None or (reading is not None and failure["at"] <= reading["fetched_at"]):
        return None
    return failure


def expire(connection: Connection, now: datetime) -> list[tuple[UUID, UUID]]:
    """Name `NO_DEVICE` for at most `EXPIRED_AT_ONCE` records that waited longer than `WAIT` (module docstring); the
    records with their owners."""
    names = {"now": now, "before": now - WAIT, "kinds": sorted(SUBSCRIPTION_KINDS), "most": EXPIRED_AT_ONCE}
    return [(UUID(str(record)), UUID(str(owner))) for record, owner in connection.execute(EXPIRE, names).fetchall()]
