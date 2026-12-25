"""Subscriptions owned by an organization (ADR-1892), behind the switch `org_subscriptions`.

A `claude_subscription` record may be owned by an organization (`owner_kind = org`): sealed under the organization's
credential key, which every active admin reads (KM-35 as amended). Every active admin has the owner's rights on it, and
no admin more than another; a member that is no admin, a former admin and anybody else get `404 not_found`, as for
another user's record.

- `admin_orgs(connection, user)`: the organizations the user is an active admin of, sorted.
- `manageable(connection, record_id, user, enabled=..., programs=...)`: the record the caller may manage - its own, or
  one of an organization it is an active admin of while the switch is on - else `404 not_found`. An organization's
  subscriptions of the second program (`PROGRAM_KINDS`, the primary one and the further ones, ADR-1882 amendment of
  2026-12-24) are managed here by the same right; a person's own one is not (`/v1/me/credentials`). Who is an admin is
  the existing right `rights.ORG_ADMIN` (`rights.can`, `rights.require`), used by every route of this module.
- `org_records(connection, org)`: the organization's subscription records of either program, the primary one first, then
  newest change first; `program_rows` the rows of its subscriptions of the second program.
- Transfer (section 4): `start_transfer`, `put_item`, `transfer_view`, `transfers_of`. A job moves the caller's own
  further subscriptions to the organization (`to_org`) or, as the rollback, the organization's subscriptions the caller
  moved there back to the caller (`to_user`). The hub moves no key: the caller's client seals each record again under
  the new owner's current epoch and stores it item by item (`put_item`), each in one short transaction; the record
  keeps its ID, so its readings, limits, usage and history stay attached, and the mirrors that name the owner
  (`MIRRORS`) follow it. A job also moves the caller's one primary subscription login of the second agent program's
  family (`PROGRAM_KINDS`, ADR-1882 amendment of 2026-12-23) to the organization and back, by the same steps: the
  organization's primary record of the kind while it holds none, else a further one (amendment of 2026-12-25, only with
  the switch `org_program_subscriptions`); back at the person it is the primary one again, whichever it was. The record
  is updated in place, so there is never a second live copy of the login, and a renewal stored meanwhile is a newer
  version the item's write refuses (`version_conflict`) until the client sealed it.
- `rotate_org(...)`: a new epoch of the organization's credential key with its wraps for every reader (devices,
  admins, their agents) and every record of the organization sealed again under it, all or nothing - its KAS login
  (`agent_hub.credentials.orgkas`) included; the client of an admin runs it after an admin was removed or demoted
  (section 2).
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
from agent_hub.credentials import notices, orgkas, records
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.orgs import rights
from agent_hub.wraps.rules import cred_epoch, org_cred_readers, store_wraps

Connection = psycopg.Connection[Any]
KIND = records.SUBSCRIPTION
TO_ORG, TO_USER = "to_org", "to_user"
DIRECTIONS = (TO_ORG, TO_USER)
MAX_ITEMS = records.MAX_SUBSCRIPTIONS
"""At most this many records per job: every further subscription of one program an owner holds."""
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


_ADMIN_ORGS = (
    "SELECT org_id FROM hub.org_member WHERE principal_id = %s AND role = 'admin' AND removed_seq IS NULL"
    " ORDER BY org_id"
)


def admin_orgs(connection: Connection, user: UUID) -> list[UUID]:
    """The organizations the user is an active admin of, sorted."""
    return [UUID(str(row[0])) for row in connection.execute(_ADMIN_ORGS, (user,))]


def manageable(
    connection: Connection, record_id: UUID, user: UUID, *, enabled: bool, programs: bool
) -> records.Identity:
    """The subscription record the caller manages (module docstring), `404 not_found` otherwise; `programs` False (the
    feature `multi_agent` off): the second program's records are unknown."""
    identity = records.load_subscription(connection, record_id)
    if identity is None or (identity.kind != KIND and (not programs or identity.owner.kind != records.ORG)):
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
    """The organization's subscription records of both programs in one statement: the primary one of the second program
    first, then newest change first (then ID descending)."""
    rows = connection.execute(
        f"SELECT {records.IDENTITY_COLUMNS} FROM hub.credential WHERE owner_id = %s AND owner_kind = 'org'"
        " AND kind = ANY(%s::text[]) ORDER BY is_primary DESC, updated_at DESC, id DESC",
        (org, sorted(records.SUBSCRIPTION_KINDS)),
    ).fetchall()
    return [records.identity_of(row) for row in rows]


def asked_records(connection: Connection, org: UUID, *, programs: bool) -> list[records.Identity]:
    """The organization's subscription records that can ask its admins for a login or a check: those of both programs
    (`org_records`) while the switch `multi_agent` is on (`programs`), else the first program's alone - no login of the
    second one can be started then, so nothing of it asks. The one set of the list of the organization
    (`summary.org_owner_keys`), the tile (`summary.org_requests`) and the health check
    (`agent_hub.health.subscriptions.scope_waiting`); one statement."""
    return [identity for identity in org_records(connection, org) if programs or identity.kind == KIND]


def program_rows(
    found: Sequence[records.Identity], rows: Sequence[Mapping[str, Any]]
) -> tuple[list[Mapping[str, Any]], list[dict[str, Any]]]:
    """The rows of `store.rows_for` of the records `found` (`org_records`) apart: those of the first program as they
    are, and those of the second program as `program_records` lists them - `{kind, record}` with the sealed record,
    which a client from before reads alone, and the same metadata, reading, state and need as a first-program row. The
    two fields that judge a first-program account (`fable_state`, `duplicate`) are left out."""
    first: list[Mapping[str, Any]] = []
    second: list[dict[str, Any]] = []
    for identity, row in zip(found, rows, strict=True):
        if identity.kind == KIND:
            first.append(row)
            continue
        shown = {name: value for name, value in row.items() if name not in ("fable_state", "duplicate")}
        sealed = records.record_json(identity.header_text, identity.ct, identity.sig)
        second.append({"kind": identity.kind, "record": sealed, **shown})
    return first, second


SEALED = (
    "SELECT id, header_text, ct, sig FROM hub.credential WHERE owner_id = %s AND owner_kind = 'org' AND kind = %s"
    " ORDER BY id"
)
"""Every subscription record of an organization sealed as stored, one statement over the index of the owner's records
(at most `records.MAX_SUBSCRIPTIONS` rows)."""


def org_sealed(connection: Connection, org: UUID) -> list[dict[str, Any]]:
    """The organization's first-program subscription records as `{id, record}` by ID (`GET /v1/orgs/{org}/subscriptions`
    with `records=sealed`, ADR-1892 section 6c): an admin's client opens them with the organization's key in one request
    to seal their addresses for the members."""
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
    "SELECT r.id FROM unnest(%s::uuid[]) AS r(id) CROSS JOIN LATERAL (SELECT i.transfer_id, i.from_owner, i.to_owner"
    " FROM hub.subscription_transfer_item i WHERE i.credential_id = r.id AND i.state = 'done'"
    " ORDER BY i.done_seq DESC LIMIT 1) AS last"
    " WHERE last.from_owner = %s AND last.to_owner = %s"
    " AND (SELECT t.direction FROM hub.subscription_transfer t WHERE t.id = last.transfer_id) = 'to_org'"
)
"""The records among some whose last done move brought them from the user to the organization (the rollback's
condition): per record its last done item by the completion order `done_seq` - numbered per record under both owners'
locks when the item became done, never the wall clock of `updated_at`, which two moves may share - read as one entry of
the unique partial index `subscription_transfer_item_credential_last` (the migration
`20261223200001_transfer_login_replay_order`), and that item's job by its primary key - so a long finished history of a
record is never read."""
PROGRAM_KINDS = records.ORG_PRIMARY_KINDS
"""The kinds of a primary record a job moves as well (ADR-1882 amendment of 2026-12-23): the subscription login of the
second agent program's family, which a person holds as its one primary record of the kind and an organization holds as
its primary record of the kind or as a further one (`records.ORG_PRIMARY_KINDS`), moved without a new login like the
further subscriptions of the first program - one record, so never two live copies of one login."""
MOVABLE = (KIND, *sorted(PROGRAM_KINDS))
_OWNERS = (
    "SELECT id, owner_id, owner_kind, is_primary, kind FROM hub.credential WHERE id = ANY(%s::uuid[])"
    " AND kind = ANY(%s::text[])"
)
_PRIMARY_HELD = "SELECT kind FROM hub.credential WHERE owner_id = %s AND kind = ANY(%s::text[]) AND is_primary"
"""The kinds of `PROGRAM_KINDS` the new owner holds a primary record of already (one probe of the unique index
`credential_owner_primary` per kind): a person holds one login of the kind, so it takes no other (`_becomes_further`);
an organization takes it as a further one."""


@dataclass(frozen=True)
class Moved:
    """One record of a new job (`_item_owners`): its ID, kind, former and new owner, and whether it is a further
    subscription of its new owner, which counts against the bound of its program."""

    record_id: UUID
    kind: str
    source: UUID
    target: UUID
    further: bool


def movable(kind: str, primary: bool) -> bool:
    """A record a job moves (module docstring): a further subscription of the first program (never a primary one), or a
    subscription login of the second program's family (`PROGRAM_KINDS`), primary or further."""
    return kind in PROGRAM_KINDS or (kind == KIND and not primary)


def _becomes_further(held: bool, direction: str, create_further: bool) -> bool:
    """Whether a login of `PROGRAM_KINDS` becomes a further one of its new owner, which holds a primary one already
    (`held`); `409 conflict` with the reason `exists` for a person, who holds one login of the kind alone, and for an
    organization while `create_further`, the switch `org_program_subscriptions`, is off."""
    if held and (direction != TO_ORG or not create_further):
        raise HubError("conflict", detail={"reason": "exists"})
    return held


def _item_owners(
    connection: Connection, org: UUID, user: UUID, direction: str, wanted: Sequence[UUID], *, create_further: bool
) -> list[Moved]:
    """Every record of a new job, in at most three statements for up to `MAX_ITEMS` records (ADR-1191);
    `request_invalid` (pointer `/subscriptions`) when one of them is a record the caller may not move in that
    direction, `409 conflict` with the reason `exists` when the new owner takes no other login of a moved kind of
    `PROGRAM_KINDS` (`_becomes_further`), also when a job names two of them for one person."""
    found = {
        UUID(str(row[0])): (records.Owner(UUID(str(row[1])), str(row[2])), bool(row[3]), str(row[4]))
        for row in connection.execute(_OWNERS, ([str(item) for item in wanted], list(MOVABLE)))
    }
    moved: set[UUID] = set()
    if direction != TO_ORG:
        rows = connection.execute(_MOVED_BY, ([str(item) for item in wanted], user, org))
        moved = {UUID(str(row[0])) for row in rows}
    expected = records.Owner(user, records.USER) if direction == TO_ORG else records.Owner(org, records.ORG)
    source, target = (user, org) if direction == TO_ORG else (org, user)
    kinds: list[tuple[UUID, str]] = []
    for record_id in wanted:
        owner, primary, kind = found.get(record_id, (None, True, KIND))
        if not movable(kind, primary) or owner != expected or (direction != TO_ORG and record_id not in moved):
            raise HubError("request_invalid", detail={"pointers": ["/subscriptions"]})
        kinds.append((record_id, kind))
    programs = sorted({kind for _record_id, kind in kinds if kind in PROGRAM_KINDS})
    held: set[str] = set()
    if programs:
        held = {str(row[0]) for row in connection.execute(_PRIMARY_HELD, (target, programs))}
    owners = []
    for record_id, kind in kinds:
        further = kind == KIND or _becomes_further(kind in held, direction, create_further)
        if kind in PROGRAM_KINDS:
            held.add(kind)  # the next login of the kind finds this one
        owners.append(Moved(record_id, kind, source, target, further))
    return owners


_PENDING_FURTHER = (
    "SELECT count(*) FROM hub.subscription_transfer_item WHERE to_owner = %s AND state = 'pending' AND further"
    " AND further_kind = %s"
)
"""The pending items of further subscriptions of one program towards an owner (`start_transfer`'s bound), by the partial
index `subscription_transfer_item_further_kind_pending` (the migration `20261224204425_transfer_item_program`), no join:
an item is marked `further` with its program (`further_kind`) when it is inserted, by what the record becomes at its new
owner (`Moved.further`), and a deleted record ends its pending items (the trigger `credential_ends_transfer_items`), so
every row read counts, and a start keeps their number within `MAX_ITEMS`. A pending item of a login of `PROGRAM_KINDS`
that becomes the new owner's primary record is no further subscription and is not read."""


def _lock_owners(connection: Connection, user: UUID, org: UUID) -> None:
    """The first locks of every write of a job (`start_transfer`, `put_item`, `fail_item`): both owners of its records -
    the person (`hub.principal`) and the organization (`hub.org`), `records.lock_owner` - in the order of their IDs,
    whatever the job's direction. Every other credential write takes its owner's lock before the record's
    (`records.put_record`, `delete_record`, `rotate`, `rotate_org`), and the job and item rows come after the owners, so
    no two of them wait for each other. Every move of one record shares one of these locks (the person's: a login and
    a further subscription move only between the person and an organization), so two starts of the same login run one
    after the other, an item and a renewal or rotation of its record as well, and each one reads the job, the item and
    the record again once it holds the locks."""
    pairs = sorted([(user, records.USER), (org, records.ORG)], key=lambda pair: str(pair[0]))
    for owner, kind in pairs:
        records.lock_owner(connection, owner, kind)
    # the admin right again under the organization's lock: a change of the organization's log (a demotion) holds the
    # same row (`orgs.append`) and may have committed while this write waited; the early check before the locks only
    # keeps a caller from locking an organization it is no admin of
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org)


_PENDING_PROGRAM = (
    "SELECT i.transfer_id, i.credential_id,"
    " (SELECT t.org_id FROM hub.subscription_transfer t WHERE t.id = i.transfer_id),"
    " (SELECT t.started_by FROM hub.subscription_transfer t WHERE t.id = i.transfer_id), i.updated_at"
    " FROM hub.subscription_transfer_item i WHERE i.credential_id = ANY(%s::uuid[]) AND i.state = 'pending'"
    " ORDER BY i.transfer_id"
)
"""The pending items of program logins with their job's organization and starter: the items by their own partial
index (`subscription_transfer_item_credential_pending`, the migration
`20261223152632_subscription_transfer_item_reservation`), which holds only pending items, so a long finished history
of the record is never read; each job by its primary key (scalar subqueries, never a join that reads every job)."""
RESERVATION_S = 3600
"""How long a pending item reserves its program login (`_reserve_program`): longer than the tool waits for a renewal
before it goes on with the job (`agent_platform.orgsubs`, `RENEW_BEFORE_S` plus `MOVE_MARGIN_S`); after it a new start
of the same login releases the item."""
RELEASED = "released"
"""The reason of a pending item a new start released (`_reserve_program`)."""


def _reserve_program(connection: Connection, *, org: UUID, user: UUID, logins: Sequence[UUID], now: datetime) -> None:
    """At most one outstanding item per record (`logins`: every record of the start - a program login of
    `PROGRAM_KINDS` and, since the second review of #2311, a further subscription as well, so a record's deletion ends
    at most one item, the unique index `subscription_transfer_item_one_pending` of the migration
    `20261223194021_subscription_transfer_item_one_pending`): the caller holds both owners' locks
    (`_lock_owners`; the person's lock, which every start, item and renewal of the login takes, so concurrent starts of
    the same login run one after the other). A pending item of another job
    that can still finish is `409 conflict` with the reason `duplicate` and the job's `transfer_id`, which the person
    resumes (`--job`). One that cannot is obsolete, and this start releases it (`failed` with the reason `released`,
    as `fail_item` ends an item): its job's starter is no active admin of that job's organization any more, so nobody
    can finish it; its job moves the login to another organization (the login is still the caller's, the record never
    left it: the person moves it elsewhere now); or it is older than `RESERVATION_S`. The record is one row, and its
    owner changes only in `put_item`, which holds the person's lock as this start does, so no release can make a second
    copy of the login."""
    if not logins:
        return
    ids = sorted(str(item) for item in logins)
    for job, record_id, job_org, starter, updated in connection.execute(_PENDING_PROGRAM, (ids,)).fetchall():
        obsolete = (
            UUID(str(job_org)) != org
            or updated.timestamp() + RESERVATION_S <= now.timestamp()
            or not rights.can(connection, UUID(str(starter)), rights.ORG_ADMIN, org_id=UUID(str(job_org)))
        )
        if not obsolete:
            raise HubError("conflict", detail={"reason": "duplicate", "transfer_id": str(job)})
        _fail_pending(connection, UUID(str(job)), UUID(str(record_id)), RELEASED, now)
        _audit(
            connection,
            "subscription.transfer_item",
            user,  # the caller whose start released it, never the old job's starter
            now,
            UUID(str(job_org)),
            target_id=str(job),
            detail={"transfer_id": str(job), "subscription_id": str(record_id), "failed": RELEASED},
        )


def _fail_pending(connection: Connection, transfer_id: UUID, record_id: UUID, reason: str, now: datetime) -> bool:
    """End a pending item `failed` with `reason` and count it in its job; True when it was pending."""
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
    return bool(changed)


_STORED_JOB = (
    "SELECT t.org_id, t.started_by, t.direction, t.filter,"
    " array(SELECT i.credential_id::text FROM hub.subscription_transfer_item i WHERE i.transfer_id = t.id"
    " ORDER BY i.credential_id) FROM hub.subscription_transfer t WHERE t.id = %s"
)
"""A stored job with the IDs of its records (`_repeat`; the job's primary key and `subscription_transfer_item`'s)."""


def _repeat(connection: Connection, org: UUID, transfer_id: UUID, asked: tuple[Any, ...]) -> dict[str, Any] | None:
    """The answer to a start under the ID of a stored job: the job itself for an identical repeat (`asked`: the same
    organization, starter, direction, filter and records), `409 id_conflict` for any other body; None without one."""
    stored = connection.execute(_STORED_JOB, (transfer_id,)).fetchone()
    if stored is None:
        return None
    body = (UUID(str(stored[0])), UUID(str(stored[1])), stored[2], stored[3], sorted(str(item) for item in stored[4]))
    if body != asked:
        raise HubError("id_conflict")
    unchanged()  # an identical repeat writes nothing
    return transfer_view(connection, org, transfer_id)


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
    create_further: bool = False,
) -> dict[str, Any]:
    """Record a job (module docstring); an identical repeat of a stored job is answered with it, also one that ran at
    the same time (`_repeat` again after the owners' locks; the insert's `ON CONFLICT` for a job of other records).
    `create_further`: the switch `org_program_subscriptions`, under which a login of the second program becomes a
    further one of an organization that holds a primary one (`_becomes_further`)."""
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org)
    wanted = sorted(set(subscriptions), key=str)
    if direction not in DIRECTIONS or not 1 <= len(wanted) <= MAX_ITEMS or len(wanted) != len(subscriptions):
        raise HubError("request_invalid", detail={"pointers": ["/subscriptions"]})
    asked = (org, user, direction, filter_text, [str(item) for item in wanted])
    if (answer := _repeat(connection, org, transfer_id, asked)) is not None:
        return answer
    # both owners are locked before the records' owners are read: a concurrent start or item of the same record waits,
    # and a start of the same job that committed meanwhile is a repeat
    _lock_owners(connection, user, org)
    if (answer := _repeat(connection, org, transfer_id, asked)) is not None:
        return answer
    owners = _item_owners(connection, org, user, direction, wanted, create_further=create_further)
    # at most one outstanding item per record, a program login's and a further subscription's alike (the unique index
    # `subscription_transfer_item_one_pending`): a deletion of a record then ends at most one item and one job (the
    # trigger `credential_ends_transfer_items`), whatever jobs and targets named it
    _reserve_program(connection, org=org, user=user, logins=[item.record_id for item in owners], now=now)
    # the new owner holds at most `MAX_SUBSCRIPTIONS` further subscriptions of a program: its own and those of its
    # pending items (ADR-1892), each program by itself (ADR-1882, the owner decision of 2026-12-24); a login of
    # `PROGRAM_KINDS` that becomes the primary record is no further subscription and counts in no such bound, neither as
    # an item of this job nor as a pending item of another one
    target = owners[0].target
    for kind in sorted({item.kind for item in owners if item.further}):  # one program each, at most two
        further = sum(1 for item in owners if item.further and item.kind == kind)
        pending = int(cast(tuple[int], connection.execute(_PENDING_FURTHER, (target, kind)).fetchone())[0])
        if records.held_subscriptions(connection, target, kind) + pending + further > MAX_ITEMS:
            raise records.program_full(kind)
    inserted = connection.execute(
        "INSERT INTO hub.subscription_transfer (id, org_id, started_by, direction, filter, items, created_at,"
        " updated_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING",
        (transfer_id, org, user, direction, filter_text, len(owners), now, now),
    ).rowcount
    if not inserted:
        # a start under the same ID with other records committed meanwhile (the insert waited for it): no repeat
        raise HubError("id_conflict")
    with connection.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO hub.subscription_transfer_item (transfer_id, credential_id, from_owner, to_owner, state,"
            " updated_at, further, further_kind) VALUES (%s, %s, %s, %s, 'pending', %s, %s, %s)",
            [
                (
                    transfer_id,
                    item.record_id,
                    item.source,
                    item.target,
                    now,
                    item.further,
                    item.kind if item.further else None,
                )
                for item in owners
            ],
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


LOGIN_OPEN = "subscription_transfer_item_login_open"
"""The constraint name with which the trigger of that name refuses an item of a second-program login while its former
owner has an active `program.login`, bound or not (the migration `20261223233051_transfer_login_open_any`): that
request may still write - through the previous hub code also without its binding -, so its owner's login does not move
until it ended, and no write of a request started before a move lands after it."""


def _mark_done(connection: Connection, transfer_id: UUID, record_id: UUID, now: datetime) -> None:
    """The item becomes done, numbered by the trigger `subscription_transfer_item_done_seq`. A refusal of the trigger
    `LOGIN_OPEN` is `409 conflict` with the reason `in_use`, and the caller's transaction with the record's write rolls
    back; the person repeats the move once that request ended (`--job`). Any other violation is raised as it is."""
    try:
        connection.execute(
            "UPDATE hub.subscription_transfer_item SET state = 'done', updated_at = %s"
            " WHERE transfer_id = %s AND credential_id = %s",
            (now, transfer_id, record_id),
        )
    except psycopg.errors.CheckViolation as error:
        if error.diag.constraint_name != LOGIN_OPEN:
            raise
        raise HubError("conflict", detail={"reason": "in_use"}) from None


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
    create_further: bool = False,
) -> records.Change:
    """Store one record of a job under its new owner (module docstring): only the job's starter while it is an active
    admin; the record must be sealed for the new owner under its current epoch, signed by the caller, with the same ID
    and the next version. A done item answers its stored version again (an idempotent retry). What a login of the second
    program becomes is judged here again, by what the new owner holds now (`create_further`, `start_transfer`)."""
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org)
    _lock_owners(connection, user, org)  # the owners first, then the job, the item and the record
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
    kind = _kind_of(connection, record_id)
    stored = records.load_identity(connection, record_id, kind)
    if state == "done" and stored is not None and stored.owner == owner:
        unchanged()  # an idempotent retry writes nothing
        return records.Change(version=stored.version, devices=(), stored=False)
    if state != "pending" or stored is None or stored.owner.id != source:
        raise HubError("conflict", detail={"reason": "transfer_item_moved"})
    further = kind == KIND
    if kind in PROGRAM_KINDS:
        held = connection.execute(_PRIMARY_HELD, (target, [kind])).fetchone() is not None
        further = _becomes_further(held, str(job[3]), create_further)
    if further and records.held_subscriptions(connection, target, kind) >= MAX_ITEMS:
        raise records.program_full(kind)
    # a renewal of the login stored meanwhile (the provider rotates its refresh token) is a newer version: the client
    # opens it and seals it again, so the moved record holds the newest tokens and no copy of the login stays behind
    if expected_version != stored.version:
        raise HubError("version_conflict", detail={"expected": stored.version})
    found = records.verified_record(
        record, owner=target, kind=kind, author=author, epoch=cred_epoch(connection, str(target))
    )
    header = found.header
    if header["id"] != str(record_id) or header["version"] != expected_version + 1:
        raise HubError("request_invalid", detail={"pointers": ["/record/header"]})
    connection.execute(
        "UPDATE hub.credential SET owner_id = %s, owner_kind = %s, version = %s, epoch = %s, header_text = %s,"
        " ct = %s, sig = %s, updated_at = %s, is_primary = %s WHERE id = %s",
        (
            target,
            target_kind,
            header["version"],
            header["epoch"],
            found.header_text,
            found.ct,
            found.sig,
            now,
            not further,
            record_id,
        ),
    )
    _move_mirrors(connection, record_id, target)
    _mark_done(connection, transfer_id, record_id, now)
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
    devices = set(notices.note_change(connection, source, [kind], now, root_key=root_key))
    devices |= set(notices.note_change(connection, target, [kind], now, root_key=root_key))
    return records.Change(version=version, devices=tuple(sorted(devices, key=str)))


def moved_record(connection: Connection, record_id: UUID) -> records.Identity:
    """The record of a job's item after its write (`put_item` stored or found it): a further subscription or a record of
    `PROGRAM_KINDS`, one probe of the primary key."""
    row = connection.execute(
        f"SELECT {records.IDENTITY_COLUMNS} FROM hub.credential WHERE id = %s AND kind = ANY(%s::text[])",
        (record_id, list(MOVABLE)),
    ).fetchone()
    assert row is not None  # the item's write found the record under the job's lock
    return records.identity_of(row)


def _kind_of(connection: Connection, record_id: UUID) -> str:
    """The stored kind of a job's record (one probe of the primary key): a kind of `MOVABLE`; a record that is gone
    reads as a further subscription, whose missing record `put_item` refuses as before (`transfer_item_moved`)."""
    row = connection.execute(
        "SELECT kind FROM hub.credential WHERE id = %s AND kind = ANY(%s::text[])", (record_id, list(MOVABLE))
    ).fetchone()
    return KIND if row is None else str(row[0])


def fail_item(
    connection: Connection, *, org: UUID, user: UUID, transfer_id: UUID, record_id: UUID, reason: str, now: datetime
) -> str:
    """The client could not move one record (for example a record that does not open): the item ends `failed` with
    the client's reason (a short code), so the job's status says so. Answers the item's state: `failed`, or the state
    of an item that was no longer pending (`done`: its record moved; `failed` already), which this call leaves as it is;
    an item the job does not have is `404 not_found`."""
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org)
    _lock_owners(connection, user, org)  # the owners first, then the job and the item
    job = _job(connection, org, transfer_id, lock=True)
    if job[2] != user:
        raise HubError("forbidden")
    if not _fail_pending(connection, transfer_id, record_id, reason, now):
        row = connection.execute(
            "SELECT state FROM hub.subscription_transfer_item WHERE transfer_id = %s AND credential_id = %s",
            (transfer_id, record_id),
        ).fetchone()
        if row is None:
            raise HubError("not_found")
        unchanged()  # an item that is no longer pending stays as it is
        return str(row[0])
    _audit(
        connection,
        "subscription.transfer_item",
        user,
        now,
        org,
        target_id=str(transfer_id),
        detail={"transfer_id": str(transfer_id), "subscription_id": str(record_id), "failed": reason},
    )
    return "failed"


# --- rotation of the organization's credential key ----------------------------------------------------------------

_RESEAL = (
    "UPDATE hub.credential c SET version = u.version, epoch = %s, header_text = u.header_text, ct = u.ct, sig = u.sig,"
    " updated_at = %s FROM unnest(%b::uuid[], %b::integer[], %b::text[], %b::bytea[], %b::bytea[])"
    " AS u(id, version, header_text, ct, sig) WHERE c.id = u.id"
)
"""Every record of a rotation sealed again under the new epoch (`rotate_org`): one statement over the primary key for
all of them, not one statement per record (ADR-1191; M73 measures it with every record of an organization). The arrays
go in the binary form (`%b`): the text form writes every ciphertext out as hex digits, twice its size."""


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
    session: bool = False,
) -> records.Rotation:
    """A new epoch of the organization's credential key and every record of the organization sealed again under it
    (module docstring): the wraps reach every reader of the hub's verified log (devices, active admins and their
    agents), every record of the organization comes once with the next version, signed by the caller; anything missing,
    extra or stale is `409 version_conflict`, a wrap of another scope or epoch `request_invalid`. An admin's agent
    paired to a platform session (`session`) is `403 forbidden` `human_only` while the organization holds its KAS login,
    which never reaches a session (`agent_hub.credentials.orgkas`); a rotation without it would be incomplete. Each
    signature is checked once, here; the later verdicts of the records find that check kept (`verdict.keep`)."""
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org)
    records.lock_owner(connection, org, records.ORG)
    # the admin right again under the organization's lock, which a demotion in its log holds as well
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org)
    # the KAS login's presence under the same lock, which its first store and its move hold too (`orgkas`): a session
    # is refused whenever the login exists when its rotation is decided, after the 404 rule
    if session and orgkas.held(connection, org):
        raise HubError("forbidden", detail={"reason": "human_only"})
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
        found = records.verified_record(record, owner=org, kind=kind, author=author, epoch=epoch)
        checked = found.header
        previous = stored.pop(cast(str, checked["id"]), None)
        if previous is None or previous[0] != kind or checked["version"] != previous[1] + 1:
            raise HubError("version_conflict")
        kinds.add(kind)
        updates.append((UUID(cast(str, checked["id"])), checked["version"], found.header_text, found.ct, found.sig))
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
    # every record of the organization, its primary record of the second program's subscription kind included, is
    # noticed to every holder of its key (ADR-1882 amendment of 2026-12-23); its KAS login to no device, since no
    # device reads it (`agent_hub.credentials.orgkas`)
    noticed = sorted(kinds - {records.KAS})
    devices = notices.note_change(connection, org, noticed, now, root_key=root_key) if noticed else []
    return records.Rotation(devices=tuple(devices), recipients=wrapped.recipients)


def rotation_due(connection: Connection, org: UUID, root_key: bytes) -> bool:
    """The organization's credential key has a holder that is no reader any more (a removed or demoted admin, a
    removed agent): some wrap of its current epoch names a recipient outside today's readers. The client of an admin
    then runs `rotate_org`; the hub cannot rotate (it holds no key). Read in the `REPEATABLE READ` snapshot of
    `GET /v1/orgs/{org}/subscriptions`, which writes nothing: the readers come without a lock of the organization's row
    (`share=False`), since a `FOR SHARE` there fails with a serialization error once a membership append updated the
    row after the snapshot began."""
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
    return not holders <= org_cred_readers(connection, org, root_key, admins=True, share=False)
