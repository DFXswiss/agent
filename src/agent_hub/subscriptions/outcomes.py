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

from agent_hub.auth.gate import TIME_WINDOW_SECONDS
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
SKEW = timedelta(seconds=TIME_WINDOW_SECONDS)
"""How far a device's clock may be off: the hub takes no signed request of one that is further off."""
NONE = UUID(int=0)
"""The ID of no record."""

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
_OF_OWNER = " FROM hub.credential c WHERE c.owner_id = %(owner)s AND "
STORED = "SELECT c.id, c.created_at, c.sig" + _OF_OWNER + "c.id = %(id)s FOR NO KEY UPDATE OF c"
STORED_PRIMARY = (
    "SELECT c.id, GREATEST(c.created_at, (SELECT i.updated_at FROM hub.subscription_transfer_item i"
    " WHERE i.credential_id = c.id AND i.state = 'done' ORDER BY i.done_seq DESC LIMIT 1)), c.sig"
    + _OF_OWNER
    + "c.kind = %(kind)s AND c.is_primary FOR NO KEY UPDATE OF c"
)
"""The record a report is about, and when it was stored: the owner's primary one since its last move, if it was moved to
the owner, because a report without an ID from before that is of the owner's record before it. The move is one entry of
the unique index `subscription_transfer_item_credential_last`. The lock keeps the record from being moved, or
removed and stored again, before the report is kept, and lets the next report of it wait (`of_former`)."""
UNSTORED = "SELECT pg_advisory_xact_lock(hashtextextended('subscription_reading:' || %(owner)s::text, 0))"
"""Held by the reports of an owner who holds no record they could be about."""
KEPT_COPY = (
    "WITH kept AS MATERIALIZED (SELECT h.changed_at FROM hub.row_history h WHERE h.table_name = 'credential'"
    " AND h.old_values ->> 'sig' IS NOT NULL AND h.old_values ->> 'sig' = %(sig)s AND h.row_key ->> 'id' = %(id)s)"
    " SELECT EXISTS (SELECT 1 FROM hub.row_history d WHERE d.table_name = 'credential' AND d.op = 'delete'"
    " AND d.row_key ->> 'id' = %(id)s AND d.changed_at >= k.changed_at)"
    " FROM kept k ORDER BY k.changed_at DESC LIMIT 1"
)
"""Whether a version of a record that is stored no more went with its removal, or a later removal of the record followed
it; no row: the hub never held that version. A probe of `row_history_credential_sig`, then of the removed records. The
versions are found before they are ordered: with the order and the limit beside the condition the database walked the
index by time through every kept version once there were millions, seconds for a version the hub never held."""
FORMER = "SELECT 1 FROM hub.credential c WHERE c.id = %(id)s AND " + REMOVED
FORMER_PRIMARY = (
    "SELECT 1 FROM hub.row_history h WHERE h.sel_id = %(owner)s AND h.table_name = 'credential'"
    " AND (h.op = 'delete' OR h.old_values ->> 'owner_id' IS NOT NULL OR h.old_values ->> 'is_primary' = 'true')"
    " AND ((h.op = 'delete' AND h.old_values ->> 'kind' = %(kind)s"
    " AND COALESCE(h.old_values ->> 'is_primary', 'true') = 'true')"
    " OR (h.op = 'update' AND h.row_key ->> 'id' <> %(stored)s"
    " AND h.old_values ->> 'is_primary' IS DISTINCT FROM 'false'"
    " AND (EXISTS (SELECT 1 FROM hub.credential k WHERE k.id = (h.row_key ->> 'id')::uuid AND k.kind = %(kind)s"
    " AND (k.is_primary OR h.old_values ->> 'is_primary' = 'true'))"
    " OR EXISTS (SELECT 1 FROM hub.row_history d WHERE d.table_name = 'credential' AND d.op = 'delete'"
    " AND d.row_key ->> 'id' = h.row_key ->> 'id' AND d.old_values ->> 'kind' = %(kind)s"
    " AND 'true' IN (h.old_values ->> 'is_primary', COALESCE(d.old_values ->> 'is_primary', 'true'))))))"
    " ORDER BY h.row_key ->> 'id' LIMIT 1"
)
"""Whether there was a record before the stored one that a report may be about: one of the same ID; for a report without
an ID one of the owner's, of the kind, that was the primary one and was removed, moved to another owner or got a use of
its own, which changes `is_primary` alone. The second line is the condition of the index
`row_history_credential_former`, word for word: every renewal of a login keeps a row of its owner, and none of those is
in the index. A move that changed the mark keeps the one before it; one that did not leaves no word of it, so the record
as it is now, or as it was removed, says it: a moved further record is none. (A primary record that was moved with its
mark and lost it at its new owner is missed; only a report of an older runner without a copy asks here.) The order means
nothing; only that index has it, so the database never looks for the one row in the whole table instead."""
NAMED = (
    "SELECT a.account_ref = %(account)s FROM hub.subscription_account a"
    " WHERE a.credential_id = %(stored)s AND a.account_ref IS NOT NULL AND a.source = 'upload'"
)
"""Whether the account a reading names is the one the upload of the stored record named; no row: it named none. An
account only a measurement named is no evidence: that measurement may itself have been of the record before, by a device
whose clock runs fast, and would then hold back the readings of the stored one."""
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


def _former_copy(connection: Connection, record: UUID, sig: bytes, read: tuple[UUID, bytes]) -> bool | None:
    """Whether what a device read (`read`: ID and signature) is of the record before the stored one (`record`, `sig`);
    None for a version of the record the hub never held."""
    if read[0] != record:
        return True
    if read[1] == sig:
        return False
    kept = connection.execute(KEPT_COPY, {"id": str(record), "sig": "\\x" + read[1].hex()}).fetchone()
    return None if kept is None else bool(kept[0])


def _of_account(connection: Connection, names: dict[str, Any]) -> bool | None:
    """Whether a reading is of the account the upload of the stored record named; None when either names none."""
    row = None if names["account"] is None else connection.execute(NAMED, names).fetchone()
    return None if row is None else bool(row[0])


def of_former(
    connection: Connection,
    *,
    owner: UUID,
    kind: str,
    record: UUID | None,
    at: datetime,
    read: tuple[UUID, bytes] | None = None,
    account: str | None = None,
) -> bool:
    """Whether a measurement was of the record before the stored one (ADR-1892 section 6d). `record`: the ID the report
    names; without it the report is about the owner's primary record of `kind`.

    `read`: the ID and the signature of the very record the device read. They decide without any clock: another ID
    is of the former record, the stored signature never is, and an earlier version is by what the history keeps of it
    (`KEPT_COPY`).

    Without them (an older runner), or for a version the hub never held, the time decides: the measurement `at` is from
    before the stored record was created (without an ID: or moved to the owner), and there was a record before it. The
    first record of an owner has none before it, so a device whose clock runs behind never loses its first reading; nor
    does a reading that names the `account` the upload of the stored record named. One that names another account than
    that upload is of the former record up to `SKEW` after the creation, since the clock of its device may run fast; no
    longer, so that a wrong naming never holds back every later reading. When no upload named an account, the newer
    reading counts (`NAMED`). Of any other report from before nothing tells whether the time is early or the login the
    former one: it is dropped, and the next measurement counts.

    With no record stored a report is about the one that is gone. No row is locked then, so a login stored right after
    must find nothing of it. An owner who never held one keeps what is reported without an ID.

    A report that counts holds the stored record until its transaction ends, so the reports of one subscription are
    kept one after the other, whichever devices send them, and each reads what the one before it left
    (`agent_hub.subscriptions.order`); a move, a renewal or a removal of the record waits as well. An owner without
    a record has the transaction lock `UNSTORED` in its place."""
    names: dict[str, Any] = {"owner": owner, "kind": kind, "id": record}
    when = STORED_PRIMARY if record is None else STORED
    stored = connection.execute(when, names).fetchone()
    if stored is None:  # none, or it was removed while the statement waited for its lock: look for the one in its place
        stored = connection.execute(when, names).fetchone()
    if stored is None:
        names["stored"] = str(NONE)
        if record is not None or connection.execute(FORMER_PRIMARY, names).fetchone() is not None:
            return True
        connection.execute(UNSTORED, names)
        return False
    told = None if read is None else _former_copy(connection, UUID(str(stored[0])), bytes(stored[2]), read)
    if told is not None:
        return told
    if at >= stored[1] + SKEW:
        return False
    names |= {"stored": str(stored[0]), "account": account}
    same = _of_account(connection, names)
    if same or (same is None and at >= stored[1]):
        return False
    return connection.execute(FORMER_PRIMARY if record is None else FORMER, names).fetchone() is not None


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
