"""Subscriptions owned by an organization (ADR-1892), behind the switch `org_subscriptions`.

A `claude_subscription` record may be owned by an organization (`owner_kind = org`): sealed under the organization's
credential key, which every active admin reads (KM-35 as amended). Every active admin has the owner's rights on it, and
no admin more than another; a member that is no admin, a former admin and anybody else get `404 not_found`, as for
another user's record.

- `admin_orgs(connection, user)`: the organizations the user is an active admin of, sorted.
- `manageable(connection, record_id, user, enabled=...)`: the record the caller may manage - its own, or one of an
  organization it is an active admin of while the switch is on - else `404 not_found`. Who is an admin is the existing
  right `rights.ORG_ADMIN` (`rights.can`, `rights.require`), used by every route of this module.
- `org_records(connection, org)`: the organization's subscription records, newest change first.
- Transfer (section 4): `start_transfer`, `put_item`, `transfer_view`, `transfers_of`. A job moves the caller's own
  further subscriptions to the organization (`to_org`) or, as the rollback, the organization's subscriptions the caller
  moved there back to the caller (`to_user`). The hub moves no key: the caller's client seals each record again under
  the new owner's current epoch and stores it item by item (`put_item`), each in one short transaction; the record
  keeps its ID, so its readings, limits, usage and history stay attached, and the mirrors that name the owner
  (`MIRRORS`) follow it.
- `rotate_org(...)`: a new epoch of the organization's credential key with its wraps for every reader (devices,
  admins, their agents) and every record of the organization sealed again under it, all or nothing; the client of an
  admin runs it after an admin was removed or demoted (section 2).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.credentials import notices, records
from agent_hub.crypto.encoding import b64u_decode, canonical, format_time
from agent_hub.errors import HubError
from agent_hub.orgs import rights
from agent_hub.subscriptions import verdict
from agent_hub.wraps.rules import cred_epoch, org_cred_readers, store_wraps

Connection = psycopg.Connection[Any]
KIND = records.SUBSCRIPTION
TO_ORG, TO_USER = "to_org", "to_user"
DIRECTIONS = (TO_ORG, TO_USER)
MAX_ITEMS = records.MAX_SUBSCRIPTIONS
"""At most this many records per job: every further subscription an owner holds."""
MAX_JOBS = 20
"""The jobs `transfers_of` lists, newest first."""
MIRRORS = (
    "hub.subscription_quota",
    "hub.subscription_use",
    "hub.subscription_account",
    "hub.subscription_need",
    "hub.mailbox_write",
)
"""The tables that keep the current owner of a subscription next to its record ID, one row per record; a transfer
moves their rows with the record. The rows of the past stay as they are, keyed by the record ID: the history samples
(`hub.subscription_sample`, up to 90 days of them) and the usage (`hub.subscription_usage`) keep the owner of their
time, so a transfer writes a bounded number of rows (ADR-1191)."""


def _held(connection: Connection, owner: UUID) -> int:
    row = connection.execute(
        "SELECT count(*) FROM hub.credential WHERE owner_id = %s AND kind = %s", (owner, KIND)
    ).fetchone()
    return int(cast(tuple[int], row)[0])


_ADMIN_ORGS = (
    "SELECT org_id FROM hub.org_member WHERE principal_id = %s AND role = 'admin' AND removed_seq IS NULL"
    " ORDER BY org_id"
)


def admin_orgs(connection: Connection, user: UUID) -> list[UUID]:
    """The organizations the user is an active admin of, sorted."""
    return [UUID(str(row[0])) for row in connection.execute(_ADMIN_ORGS, (user,))]


def manageable(connection: Connection, record_id: UUID, user: UUID, *, enabled: bool) -> records.Identity:
    """The subscription record the caller manages (module docstring), `404 not_found` otherwise."""
    identity = records.load_identity(connection, record_id, KIND)
    if identity is None:
        raise HubError("not_found")
    if identity.owner.kind == records.USER and identity.owner.id == user:
        return identity
    if (
        enabled
        and identity.owner.kind == records.ORG
        and rights.can(connection, user, rights.ORG_ADMIN, org_id=identity.owner.id)
    ):
        return identity
    raise HubError("not_found")


def org_records(connection: Connection, org: UUID) -> list[records.Identity]:
    """The organization's subscription records, newest change first (then ID descending)."""
    rows = connection.execute(
        f"SELECT {records.IDENTITY_COLUMNS} FROM hub.credential WHERE owner_id = %s AND owner_kind = 'org'"
        " AND kind = %s ORDER BY updated_at DESC, id DESC",
        (org, KIND),
    ).fetchall()
    return [records.identity_of(row) for row in rows]


SEALED = (
    "SELECT id, header_text, ct, sig FROM hub.credential WHERE owner_id = %s AND owner_kind = 'org' AND kind = %s"
    " ORDER BY id"
)
"""Every subscription record of an organization sealed as stored, one statement over the index of the owner's records
(at most `records.MAX_SUBSCRIPTIONS` rows)."""


def org_sealed(connection: Connection, org: UUID) -> list[dict[str, Any]]:
    """The organization's subscription records as `{id, record}` by ID (`GET /v1/orgs/{org}/subscriptions` with
    `records=sealed`, ADR-1892 amendment of 2026-12-23): an admin's client opens them with the organization's key in one
    request to seal their addresses for the members."""
    rows = connection.execute(SEALED, (org, KIND)).fetchall()
    return [
        {"id": str(record_id), "record": records.record_json(text, bytes(ct), bytes(sig))}
        for record_id, text, ct, sig in rows
    ]


# --- transfer -----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Item:
    """One record of a job: its former and new owner and its state."""

    credential_id: UUID
    from_owner: UUID
    to_owner: UUID
    state: str
    reason: str | None
    updated_at: datetime

    def json(self) -> dict[str, Any]:
        return {
            "subscription_id": str(self.credential_id),
            "from_owner": str(self.from_owner),
            "to_owner": str(self.to_owner),
            "state": self.state,
            "reason": self.reason,
            "updated_at": format_time(self.updated_at),
        }


_MOVED_BY = (
    "SELECT DISTINCT i.credential_id FROM hub.subscription_transfer_item i"
    " JOIN hub.subscription_transfer t ON t.id = i.transfer_id"
    " WHERE i.credential_id = ANY(%s::uuid[]) AND i.from_owner = %s AND i.to_owner = %s AND i.state = 'done'"
    " AND t.direction = 'to_org'"
)
"""The records among some that were moved from the user to the organization by a job item that is done (the
rollback's condition), one probe of `subscription_transfer_item_credential` per record in one statement."""
_OWNERS = "SELECT id, owner_id, owner_kind, is_primary FROM hub.credential WHERE id = ANY(%s::uuid[]) AND kind = %s"


def _item_owners(
    connection: Connection, org: UUID, user: UUID, direction: str, wanted: Sequence[UUID]
) -> list[tuple[UUID, UUID, UUID]]:
    """`(record, from, to)` of every record of a new job, in two statements for up to `MAX_ITEMS` records (ADR-1191);
    `request_invalid` (pointer `/subscriptions`) when one of them is a record the caller may not move in that
    direction."""
    found = {
        UUID(str(row[0])): (records.Owner(UUID(str(row[1])), str(row[2])), bool(row[3]))
        for row in connection.execute(_OWNERS, ([str(item) for item in wanted], KIND))
    }
    moved: set[UUID] = set()
    if direction != TO_ORG:
        rows = connection.execute(_MOVED_BY, ([str(item) for item in wanted], user, org))
        moved = {UUID(str(row[0])) for row in rows}
    expected = records.Owner(user, records.USER) if direction == TO_ORG else records.Owner(org, records.ORG)
    owners = []
    for record_id in wanted:
        owner, primary = found.get(record_id, (None, True))
        if primary or owner != expected or (direction != TO_ORG and record_id not in moved):
            raise HubError("request_invalid", detail={"pointers": ["/subscriptions"]})
        owners.append((record_id, user, org) if direction == TO_ORG else (record_id, org, user))
    return owners


def start_transfer(
    connection: Connection,
    *,
    org: UUID,
    user: UUID,
    transfer_id: UUID,
    direction: str,
    filter_text: str,
    subscriptions: Sequence[UUID],
    now: datetime,
) -> dict[str, Any]:
    """Record a job (module docstring); an identical repeat of a stored job is answered with it."""
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org)
    wanted = sorted(set(subscriptions), key=str)
    if direction not in DIRECTIONS or not 1 <= len(wanted) <= MAX_ITEMS or len(wanted) != len(subscriptions):
        raise HubError("request_invalid", detail={"pointers": ["/subscriptions"]})
    stored = connection.execute(
        "SELECT org_id, started_by, direction, filter FROM hub.subscription_transfer WHERE id = %s", (transfer_id,)
    ).fetchone()
    if stored is not None:
        if (stored[0], stored[1], stored[2], stored[3]) != (org, user, direction, filter_text):
            raise HubError("id_conflict")
        unchanged()  # an identical repeat writes nothing
        return transfer_view(connection, org, transfer_id)
    owners = _item_owners(connection, org, user, direction, wanted)
    # the new owner holds at most `MAX_SUBSCRIPTIONS` records: its own and those of its pending items (ADR-1892)
    target = owners[0][2]
    pending = connection.execute(
        "SELECT count(*) FROM hub.subscription_transfer_item WHERE to_owner = %s AND state = 'pending'", (target,)
    ).fetchone()
    if _held(connection, target) + int(cast(tuple[int], pending)[0]) + len(owners) > MAX_ITEMS:
        raise HubError("size_exceeded")
    connection.execute(
        "INSERT INTO hub.subscription_transfer (id, org_id, started_by, direction, filter, items, created_at,"
        " updated_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (transfer_id, org, user, direction, filter_text, len(owners), now, now),
    )
    with connection.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO hub.subscription_transfer_item (transfer_id, credential_id, from_owner, to_owner, state,"
            " updated_at) VALUES (%s, %s, %s, %s, 'pending', %s)",
            [(transfer_id, record_id, source, target, now) for record_id, source, target in owners],
        )
    _audit(
        connection,
        "subscription.transfer_start",
        user,
        now,
        org,
        target_id=str(transfer_id),
        detail={"transfer_id": str(transfer_id), "direction": direction, "items": len(owners)},
    )
    return transfer_view(connection, org, transfer_id)


def _audit(
    connection: Connection,
    action: str,
    user: UUID,
    now: datetime,
    org: UUID,
    *,
    target_id: str,
    detail: Mapping[str, Any],
    agent: UUID | None = None,
) -> None:
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            agent_id=agent,
            action=action,
            result="ok",
            org_id=org,
            target_kind="subscription_transfer" if action.startswith("subscription.") else "credential_key",
            target_id=target_id,
            detail=dict(detail),
        ),
    )


def _job(connection: Connection, org: UUID, transfer_id: UUID, *, lock: bool = False) -> tuple[Any, ...]:
    row = connection.execute(
        "SELECT id, org_id, started_by, direction, filter, items, done, failed, created_at, updated_at"
        f" FROM hub.subscription_transfer WHERE id = %s AND org_id = %s{' FOR UPDATE' if lock else ''}",
        (transfer_id, org),
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    return cast(tuple[Any, ...], row)


def _job_json(row: Sequence[Any]) -> dict[str, Any]:
    pending = int(row[5]) - int(row[6]) - int(row[7])
    return {
        "id": str(row[0]),
        "org_id": str(row[1]),
        "started_by": str(row[2]),
        "direction": row[3],
        "filter": row[4],
        "items": int(row[5]),
        "done": int(row[6]),
        "failed": int(row[7]),
        "state": "running" if pending else "finished",
        "created_at": format_time(row[8]),
        "updated_at": format_time(row[9]),
    }


def transfer_view(connection: Connection, org: UUID, transfer_id: UUID) -> dict[str, Any]:
    """A job with every item (at most `MAX_ITEMS`), for every admin of the organization."""
    job = _job(connection, org, transfer_id)
    items = [
        Item(UUID(str(row[0])), UUID(str(row[1])), UUID(str(row[2])), row[3], row[4], row[5]).json()
        for row in connection.execute(
            "SELECT credential_id, from_owner, to_owner, state, reason, updated_at FROM hub.subscription_transfer_item"
            " WHERE transfer_id = %s ORDER BY credential_id",
            (transfer_id,),
        )
    ]
    return {"transfer": _job_json(job), "items": items}


def transfers_of(connection: Connection, org: UUID) -> list[dict[str, Any]]:
    """The newest `MAX_JOBS` jobs of the organization (without items), newest first."""
    rows = connection.execute(
        "SELECT id, org_id, started_by, direction, filter, items, done, failed, created_at, updated_at"
        " FROM hub.subscription_transfer WHERE org_id = %s ORDER BY created_at DESC, id DESC LIMIT %s",
        (org, MAX_JOBS),
    ).fetchall()
    return [_job_json(row) for row in rows]


def _move_mirrors(connection: Connection, record_id: UUID, owner: UUID) -> None:
    for table in MIRRORS:
        connection.execute(f"UPDATE {table} SET owner_id = %s WHERE credential_id = %s", (owner, record_id))


def put_item(
    connection: Connection,
    *,
    org: UUID,
    user: UUID,
    transfer_id: UUID,
    record_id: UUID,
    record: Mapping[str, Any],
    expected_version: int,
    author: records.Author,
    now: datetime,
    root_key: bytes,
) -> records.Change:
    """Store one record of a job under its new owner (module docstring): only the job's starter while it is an active
    admin; the record must be sealed for the new owner under its current epoch, signed by the caller, with the same ID
    and the next version. A done item answers its stored version again (an idempotent retry)."""
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org)
    job = _job(connection, org, transfer_id, lock=True)
    if job[2] != user:
        raise HubError("forbidden")
    item = connection.execute(
        "SELECT from_owner, to_owner, state FROM hub.subscription_transfer_item"
        " WHERE transfer_id = %s AND credential_id = %s FOR UPDATE",
        (transfer_id, record_id),
    ).fetchone()
    if item is None:
        raise HubError("not_found")
    source, target, state = UUID(str(item[0])), UUID(str(item[1])), str(item[2])
    target_kind = records.ORG if job[3] == TO_ORG else records.USER
    owner = records.Owner(target, target_kind)
    records.lock_owner(connection, source, records.USER if target_kind == records.ORG else records.ORG)
    records.lock_owner(connection, target, target_kind)
    stored = records.load_identity(connection, record_id, KIND)
    if state == "done" and stored is not None and stored.owner == owner:
        unchanged()  # an idempotent retry writes nothing
        return records.Change(version=stored.version, devices=(), stored=False)
    if state != "pending" or stored is None or stored.owner.id != source:
        raise HubError("conflict", detail={"reason": "transfer_item_moved"})
    if _held(connection, target) >= MAX_ITEMS:
        raise HubError("size_exceeded")
    if expected_version != stored.version:
        raise HubError("version_conflict", detail={"expected": stored.version})
    header = records.verify_record(
        record, owner=target, kind=KIND, author=author, epoch=cred_epoch(connection, str(target))
    )
    if header["id"] != str(record_id) or header["version"] != expected_version + 1:
        raise HubError("request_invalid", detail={"pointers": ["/record/header"]})
    content = (canonical(dict(header)).decode("ascii"), b64u_decode(record["ct"]), b64u_decode(record["sig"]))
    connection.execute(
        "UPDATE hub.credential SET owner_id = %s, owner_kind = %s, version = %s, epoch = %s, header_text = %s,"
        " ct = %s, sig = %s, updated_at = %s WHERE id = %s",
        (target, target_kind, header["version"], header["epoch"], *content, now, record_id),
    )
    _move_mirrors(connection, record_id, target)
    connection.execute(
        "UPDATE hub.subscription_transfer_item SET state = 'done', updated_at = %s"
        " WHERE transfer_id = %s AND credential_id = %s",
        (now, transfer_id, record_id),
    )
    connection.execute(
        "UPDATE hub.subscription_transfer SET done = done + 1, updated_at = %s WHERE id = %s", (now, transfer_id)
    )
    version = int(header["version"])
    _audit(
        connection,
        "subscription.transfer_item",
        user,
        now,
        org,
        target_id=str(transfer_id),
        detail={
            "transfer_id": str(transfer_id),
            "subscription_id": str(record_id),
            "from_owner": str(source),
            "to_owner": str(target),
            "version": version,
        },
        agent=author.id if author.kind == "agent" else None,
    )
    devices = set(notices.note_change(connection, source, [KIND], now, root_key=root_key))
    devices |= set(notices.note_change(connection, target, [KIND], now, root_key=root_key))
    return records.Change(version=version, devices=tuple(sorted(devices, key=str)))


def fail_item(
    connection: Connection, *, org: UUID, user: UUID, transfer_id: UUID, record_id: UUID, reason: str, now: datetime
) -> None:
    """The client could not move one record (for example a record that does not open): the item ends `failed` with
    the client's reason (a short code), so the job's status says so."""
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org)
    job = _job(connection, org, transfer_id, lock=True)
    if job[2] != user:
        raise HubError("forbidden")
    changed = connection.execute(
        "UPDATE hub.subscription_transfer_item SET state = 'failed', reason = %s, updated_at = %s"
        " WHERE transfer_id = %s AND credential_id = %s AND state = 'pending'",
        (reason, now, transfer_id, record_id),
    ).rowcount
    if changed:
        connection.execute(
            "UPDATE hub.subscription_transfer SET failed = failed + 1, updated_at = %s WHERE id = %s",
            (now, transfer_id),
        )
        _audit(
            connection,
            "subscription.transfer_item",
            user,
            now,
            org,
            target_id=str(transfer_id),
            detail={"transfer_id": str(transfer_id), "subscription_id": str(record_id), "failed": reason},
        )


# --- rotation of the organization's credential key ----------------------------------------------------------------

_RESEAL = (
    "UPDATE hub.credential c SET version = u.version, epoch = %s, header_text = u.header_text, ct = u.ct, sig = u.sig,"
    " updated_at = %s FROM unnest(%s::uuid[], %s::integer[], %s::text[], %s::bytea[], %s::bytea[])"
    " AS u(id, version, header_text, ct, sig) WHERE c.id = u.id"
)
"""Every record of a rotation sealed again under the new epoch (`rotate_org`): one statement over the primary key for
all of them, not one statement per record (ADR-1191; M73 measures it with the 201 records of an organization)."""


def rotate_org(
    connection: Connection,
    *,
    org: UUID,
    user: UUID,
    author: records.Author,
    epoch: int,
    wraps: Sequence[Mapping[str, Any]],
    record_list: Sequence[Mapping[str, Any]],
    now: datetime,
    root_key: bytes,
) -> records.Rotation:
    """A new epoch of the organization's credential key and every record of the organization sealed again under it
    (module docstring): the wraps reach every reader of the hub's verified log (devices, active admins and their
    agents), every record of the organization comes once with the next version, signed by the caller; anything missing,
    extra or stale is `409 version_conflict`, a wrap of another scope or epoch `request_invalid`. The worker's checks of
    the stored records (`verdict.prepare`) start once the rotation's own work is done (`verdict.held`)."""
    with verdict.held():
        return _rotate_org(
            connection,
            org=org,
            user=user,
            author=author,
            epoch=epoch,
            wraps=wraps,
            record_list=record_list,
            now=now,
            root_key=root_key,
        )


def _rotate_org(
    connection: Connection,
    *,
    org: UUID,
    user: UUID,
    author: records.Author,
    epoch: int,
    wraps: Sequence[Mapping[str, Any]],
    record_list: Sequence[Mapping[str, Any]],
    now: datetime,
    root_key: bytes,
) -> records.Rotation:
    """`rotate_org` inside its `verdict.held` block."""
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org)
    records.lock_owner(connection, org, records.ORG)
    current = cred_epoch(connection, str(org)) or 0
    if epoch != current + 1:
        raise HubError("version_conflict", detail={"expected": current + 1})
    for index, wrap in enumerate(wraps):
        if (wrap.get("scope"), wrap.get("scope_id"), wrap.get("epoch")) != ("cred", str(org), epoch):
            raise HubError("request_invalid", detail={"pointers": [f"/wraps/{index}"]})
    readers = org_cred_readers(connection, org, root_key, admins=True)
    if not readers <= {wrap.get("recipient_id") for wrap in wraps}:
        raise HubError("request_invalid", detail={"pointers": ["/wraps"]})
    stored = {
        str(row[0]): (str(row[1]), int(row[2]))
        for row in connection.execute(
            "SELECT id, kind, version FROM hub.credential WHERE owner_id = %s AND owner_kind = 'org' FOR UPDATE",
            (org,),
        )
    }
    updates: list[tuple[Any, ...]] = []
    kinds: set[str] = set()
    for record in record_list:
        header = record.get("header")
        kind = header.get("kind") if isinstance(header, dict) else None
        if not isinstance(kind, str) or kind not in records.KINDS:
            raise HubError("header_invalid")
        checked = records.verify_record(record, owner=org, kind=kind, author=author, epoch=epoch)
        previous = stored.pop(cast(str, checked["id"]), None)
        if previous is None or previous[0] != kind or checked["version"] != previous[1] + 1:
            raise HubError("version_conflict")
        kinds.add(kind)
        updates.append(
            (
                UUID(cast(str, checked["id"])),
                checked["version"],
                canonical(checked).decode("ascii"),
                b64u_decode(record["ct"]),
                b64u_decode(record["sig"]),
            )
        )
    if stored:
        raise HubError("version_conflict")
    connection.execute(
        "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, %s, %s)",
        (org, epoch, now),
    )
    wrapped = store_wraps(connection, list(wraps), wrapper=str(author.id), now=now, root_key=root_key)
    if updates:
        # every record in one statement over the primary key (ADR-1191), not one statement per record
        ids, versions, headers, cts, sigs = (list(column) for column in zip(*updates, strict=True))
        connection.execute(_RESEAL, (epoch, now, ids, versions, headers, cts, sigs))
    _audit(
        connection,
        "credential.rotate",
        user,
        now,
        org,
        target_id=str(org),
        detail={"epoch": epoch, "records": len(updates), "owner_kind": records.ORG},
        agent=author.id if author.kind == "agent" else None,
    )
    # the organization's primary records of `records.ORG_PRIMARY_KINDS` only to the central executors that read them
    devices = (
        notices.note_change(
            connection, org, sorted(kinds), now, root_key=root_key, central_kinds=records.ORG_PRIMARY_KINDS
        )
        if kinds
        else []
    )
    return records.Rotation(devices=tuple(devices), recipients=wrapped.recipients)


def rotation_due(connection: Connection, org: UUID, root_key: bytes) -> bool:
    """The organization's credential key has a holder that is no reader any more (a removed or demoted admin, a
    removed agent): some wrap of its current epoch names a recipient outside today's readers. The client of an admin
    then runs `rotate_org`; the hub cannot rotate (it holds no key)."""
    epoch = cred_epoch(connection, str(org))
    if epoch is None:
        return False
    holders = {
        str(row[0])
        for row in connection.execute(
            "SELECT recipient_id FROM hub.key_wrap WHERE scope = 'cred' AND scope_id = %s AND epoch = %s",
            (org, epoch),
        )
    }
    return not holders <= org_cred_readers(connection, org, root_key, admins=True)
