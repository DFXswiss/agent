"""Subscriptions owned by an organization (ADR-1892), behind the switch `org_subscriptions`.

A `claude_subscription` record may be owned by an organization (`owner_kind = org`): sealed under the organization's
credential key, which every active admin reads (KM-35 as amended). Every active admin has the owner's rights on it, and
no admin more than another; a member that is no admin, a former admin and anybody else get `404 not_found`, as for
another user's record.

- `admin_orgs(connection, user)`: the organizations the user is an active admin of, sorted.
- `manageable(connection, record_id, user, enabled=..., programs=...)`: the record the caller may manage - its own, or
  one of an organization it is an active admin of while the switch is on - else `404 not_found`. A record of either
  provider is managed by the same right, a person's own one too (PR-3381). Who is an admin is the existing right
  `rights.ORG_ADMIN` (`rights.can`, `rights.require`), used by every route of this module.
- `org_records(connection, org)`: the organization's subscription records of either program, the primary one first, then
  newest change first; `program_rows` the rows of its subscriptions of the second program.
- Transfer (section 4): `start_transfer`, `put_item`, `transfer_view`, `transfers_of`. A job moves the caller's own
  further subscriptions to the organization (`to_org`) or, as the rollback, the organization's subscriptions the caller
  moved there back to the caller (`to_user`). The hub moves no key: the caller's client seals each record again under
  the new owner's current epoch and stores it item by item (`put_item`), each in one short transaction; the record
  keeps its ID, so its usage and history stay attached, and the mirrors that name the owner (`MIRRORS`) follow it. What
  is kept under the owner of a person's primary record - the marks of a used-up quota of either program and the first
  one's reading - goes with it: to its ID when it leaves (`store.carry`), back when it returns as the primary one
  (`store.carry_back`), so no session is placed on a used-up login. A job also moves the caller's primary subscription
  login of either program to the organization and back, by the same steps (ADR-1882 amendments of 2026-12-23 and
  2026-12-29). There it is a further record; one of a kind of `PROGRAM_KINDS` is the organization's primary record
  while it holds none, else a further one (amendment of 2026-12-25, only with the switch
  `org_program_subscriptions`). Back at the person it is the primary one while the
  person holds none and nothing speaks against it (`_returns_further`), whichever it was: a record whose use names the
  pool, an organization or the person stays a further one, because a chosen use ends the mark (ADR-1882). The record
  is updated in place, so there is never a second live copy of the login, and a renewal stored meanwhile is a newer
  version the item's write refuses (`version_conflict`) until the client sealed it. While a device may still write a
  renewal it claimed (`claims.outstanding`), the item waits as for an open login (`409 conflict`, `in_use`), for either
  program and in both directions: the provider ended the former refresh token, and the device could store the new one
  nowhere after the move.
- `rotate_org(...)`: a new epoch of the organization's credential key with its wraps for every reader (devices,
  admins, their agents) and every record of the organization sealed again under it, all or nothing - its KAS login
  (`agent_hub.credentials.orgkas`) included; the client of an admin runs it after an admin was removed or demoted
  (section 2). With more than `MAX_ROTATED` records or `MAX_ROTATED_CHARS` of ciphertext the client uploads them in
  parts first (`put_rotation_records`) and then switches the key and all of them at once (`finish_rotation`), so no
  request checks hundreds of signatures or takes in megabytes of ciphertext (ADR-1191, ADR-1882 "Built: a limit per
  program"); `prune_uploads` removes what is left of an upload.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.auth.keys import Principal
from agent_hub.central.renewals import may_hand_over
from agent_hub.credentials import claims, notices, orgkas, records
from agent_hub.credentials.eligibility import eligible_device_ids, writes_for
from agent_hub.credentials.given import NONE, Given
from agent_hub.crypto.encoding import format_time
from agent_hub.device.features import OWN_WORDS, outdated_devices
from agent_hub.errors import HubError
from agent_hub.events import ordered
from agent_hub.orgs import rights
from agent_hub.orgs.logs import member_orgs
from agent_hub.requests.store import TTL
from agent_hub.subscriptions import accounts, addresses, choice, store
from agent_hub.subscriptions.store import IS_SUBSCRIPTION, provider_of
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
    "hub.subscription_failure",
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
    if identity is None or (identity.kind != KIND and not programs):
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
    two fields that judge a first-program account (`fable_state`, `duplicate`) are left out. A record without a row is
    not listed yet (its measurement has no outcome, `agent_hub.subscriptions.outcomes`)."""
    first: list[Mapping[str, Any]] = []
    second: list[dict[str, Any]] = []
    identities = {str(identity.id): identity for identity in found}
    for row in rows:
        identity = identities[str(row["id"])]
        if identity.kind == KIND:
            first.append(row)
            continue
        shown = {name: value for name, value in row.items() if name not in ("fable_state", "duplicate")}
        sealed = records.record_json(identity.header_text, identity.ct, identity.sig)
        second.append({"kind": identity.kind, "record": sealed, **shown})
    return first, second


PARTS = ("subscriptions", "program_records")
"""The lists of `GET /v1/orgs/{org}/subscriptions` a request with `part` reads page by page."""


def limited(
    held: Sequence[records.Identity],
    kas: Sequence[dict[str, Any]],
    wanted: ordered.Wanted,
    rows_of: Callable[[list[records.Identity]], list[dict[str, Any]]],
    asked: choice.Choice = choice.EVERY,
) -> dict[str, Any]:
    """The two lists of an answer with `limit` or `part`: `held` every listed record (`store.listed`), `kas` the KAS
    login after them, `rows_of` the rows of the records of a page (`store.rows_for`), so only a page's rows are read -
    unless the request filters or sorts by what the hub judges (`asked`), which needs the row of every record once."""
    answer: dict[str, Any] = {} if wanted.part is None else {"part": wanted.part}
    judged = {record.id: row for record, row in asked.chosen(held, rows_of)} if asked.judges else None

    def place(item: records.Identity | dict[str, Any]) -> tuple[int, int, int]:
        if asked.sort is None or not isinstance(item, records.Identity):
            return _listed(item)
        return asked.place(item, (judged or {})[item.id])

    for part in PARTS if wanted.part is None else (wanted.part,):
        items: list[records.Identity | dict[str, Any]] = [
            identity
            for identity in held
            if (identity.kind == KIND) == (part == "subscriptions") and (judged is None or identity.id in judged)
        ]
        if part == "program_records" and not asked.filters:
            items += kas
        page = ordered.page(items, place, LISTED, before=wanted.before, limit=wanted.limit)
        kept = [item for item in page.rows if isinstance(item, records.Identity)]
        rows, program = program_rows(kept, rows_of(kept) if judged is None else [judged[item.id] for item in kept])
        logins = [item for item in page.rows if not isinstance(item, records.Identity)]
        answer[part] = [*rows, *program, *logins]
        answer |= {f"{part}_total": page.total} if wanted.part is None else page.extra()
    return answer


LISTED = (int, int, int)
"""The types of `_listed`, for the cursor of a page."""


def _listed(item: records.Identity | dict[str, Any]) -> tuple[int, int, int]:
    """The place of a row in its list: as `org_records` orders the records, the KAS login after them."""
    if not isinstance(item, records.Identity):
        return (3, 0, 0)  # after every rank of `choice.Choice.place` as well
    return (int(not item.primary), *ordered.newest(item.updated_at, item.id))


# --- transfer -----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Item:
    """One record of a job: its former and new owner, its state and its kind (None: the record is gone)."""

    credential_id: UUID
    from_owner: UUID
    to_owner: UUID
    state: str
    reason: str | None
    updated_at: datetime
    kind: str | None

    def json(self) -> dict[str, Any]:
        return {
            "subscription_id": str(self.credential_id),
            "provider": None if self.kind is None else provider_of(self.kind),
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
"""The kinds an organization holds a primary record of (`records.ORG_PRIMARY_KINDS`): a moved login of one becomes it
while the organization holds none. Of every other kind an organization holds further records alone."""
MOVABLE = tuple(sorted(records.SUBSCRIPTION_KINDS))
"""The kinds a job moves, of each the primary and the further records alike (ADR-1882 amendment of 2026-12-29), without
a new login - one record, so never two live copies of one login."""
_OWNERS = (
    "SELECT id, owner_id, owner_kind, kind FROM hub.credential WHERE id = ANY(%s::uuid[]) AND kind = ANY(%s::text[])"
)
_PRIMARY_HELD = "SELECT kind FROM hub.credential WHERE owner_id = %s AND kind = ANY(%s::text[]) AND is_primary"
"""The kinds of `MOVABLE` the new owner holds a primary record of already (one probe of the unique index
`credential_owner_primary` per kind): it takes the moved login as a further one (`_becomes_further`)."""


@dataclass(frozen=True)
class Moved:
    """One record of a new job (`_item_owners`): its ID, kind, former and new owner."""

    record_id: UUID
    kind: str
    source: UUID
    target: UUID


def _becomes_further(kind: str, held: bool, direction: str, create_further: bool) -> bool:
    """Whether a login of `kind` becomes a further one of its new owner: of one that holds a primary one already
    (`held`), a person or an organization, and of an organization that holds none of the kind at all
    (`PROGRAM_KINDS`). `409 conflict` with the reason `exists` for an organization that holds a primary one while
    `create_further`, the switch `org_program_subscriptions`, is off."""
    if direction == TO_ORG and kind not in PROGRAM_KINDS:
        return True
    if held and direction == TO_ORG and not create_further:
        raise HubError("conflict", detail={"reason": "exists"})
    return held


_MISREAD = (KIND,)
"""The kinds whose primary record a runner without `subscriptions.own_words` takes for a further one when its body holds
a name, a note or a use; no runner ever read one of another kind that way."""


def _returns_further(
    connection: Connection, user: UUID, kind: str, use: tuple[bool, Sequence[str]] | None, own_words: bool | None
) -> bool:
    """Whether a record that comes back to a person who holds no primary one stays a further one, so that the person's
    own sessions do not use it (`without_login`). It does for both programs when its use (the pool, the organizations)
    names anybody, since a chosen use ends the mark and the mark would take the record from those it serves
    (`shared.RELEASABLE`), and when the item names no use (the sealed body may hold one, or a name without the
    person's permission). A device of the person that has not announced `subscriptions.own_words` counts where its
    runner misreads the record, one of `_MISREAD` whose body holds words of its owner, and for both programs when the
    client does not say whether it does (`own_words` None): such a client names the empty use of a record that is only
    measured as well, and an older runner does not check the sealed one before it gives the login out."""
    if use is None or use[0] or use[1]:
        return True
    if own_words is False or (own_words and kind not in _MISREAD):
        return False
    return bool(outdated_devices(connection, map(str, eligible_device_ids(connection, user)), OWN_WORDS))


def without_login(connection: Connection, moved: records.Identity) -> bool:
    """Whether the way back of `moved` left the person's own sessions without a login of its kind: it is a further
    record there, and the person holds no primary one."""
    if moved.owner.kind != records.USER or moved.primary:
        return False
    return connection.execute(_PRIMARY_HELD, (moved.owner.id, [moved.kind])).fetchone() is None


def _item_owners(
    connection: Connection, org: UUID, user: UUID, direction: str, wanted: Sequence[UUID], *, create_further: bool
) -> list[Moved]:
    """Every record of a new job, in at most three statements for up to `MAX_ITEMS` records (ADR-1191);
    `request_invalid` (pointer `/subscriptions`) when one of them is a record the caller may not move in that
    direction, `409 conflict` with the reason `exists` when an organization takes no other login of a moved kind of
    `PROGRAM_KINDS` (`_becomes_further`)."""
    found = {
        UUID(str(row[0])): (records.Owner(UUID(str(row[1])), str(row[2])), str(row[3]))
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
        owner, kind = found.get(record_id, (None, ""))
        if owner != expected or (direction != TO_ORG and record_id not in moved):
            raise HubError("request_invalid", detail={"pointers": ["/subscriptions"]})
        kinds.append((record_id, kind))
    programs = sorted({kind for _record_id, kind in kinds if kind in PROGRAM_KINDS})
    held: set[str] = set()
    if programs:
        held = {str(row[0]) for row in connection.execute(_PRIMARY_HELD, (target, programs))}
    owners = []
    for record_id, kind in kinds:
        if kind in PROGRAM_KINDS:
            # refuses one the organization does not take
            _becomes_further(kind, kind in held, direction, create_further)
            held.add(kind)  # the next login of the kind finds this one
        owners.append(Moved(record_id, kind, source, target))
    return owners


_PENDING_FURTHER = (
    "SELECT count(*) FROM hub.subscription_transfer_item WHERE to_owner = %s AND state = 'pending' AND further"
    " AND further_kind = %s"
)
"""The pending items of one program towards an owner (`start_transfer`'s bound), by the partial index
`subscription_transfer_item_further_kind_pending` (the migration `20261224204425_transfer_item_program`), no join: a
start marks every item it inserts (`further`) with its program (`further_kind`), whether the record becomes the new
owner's primary one or a further one, because the limit counts both (`records.held_subscriptions`) and so does the
bound of its write (`put_item`). A deleted record ends its pending items (the trigger `credential_ends_transfer_items`),
so every row read counts, and a start keeps their number within `MAX_ITEMS`. An unmarked item, one of a primary record
inserted by the hub code before 2026-12-28 or past the hub, is not read; the bound of its write stays exact."""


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
    # the new owner holds at most `MAX_SUBSCRIPTIONS` subscriptions of a program: its own, those of its pending items
    # and those of this job (ADR-1892), each program by itself (ADR-1882, the owner decision of 2026-12-24)
    target = owners[0].target
    for kind in sorted({item.kind for item in owners}):  # one program each, at most two
        moving = sum(1 for item in owners if item.kind == kind)
        pending = int(cast(tuple[int], connection.execute(_PENDING_FURTHER, (target, kind)).fetchone())[0])
        if records.held_subscriptions(connection, target, kind) + pending + moving > MAX_ITEMS:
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
            " updated_at, further, further_kind) VALUES (%s, %s, %s, %s, 'pending', %s, true, %s)",
            [(transfer_id, item.record_id, item.source, item.target, now, item.kind) for item in owners],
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
    """A job with every item (at most `MAX_ITEMS`) and the provider of its record (null for one that is gone), for
    every admin of the organization."""
    job = _job(connection, org, transfer_id)
    items = [
        Item(UUID(str(row[0])), UUID(str(row[1])), UUID(str(row[2])), *row[3:]).json()
        for row in connection.execute(
            "SELECT i.credential_id, i.from_owner, i.to_owner, i.state, i.reason, i.updated_at, c.kind"
            " FROM hub.subscription_transfer_item i"
            f" LEFT JOIN hub.credential c ON c.id = i.credential_id AND {IS_SUBSCRIPTION}"
            " WHERE i.transfer_id = %s ORDER BY i.credential_id",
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


_OPEN_LOGIN = (
    "SELECT 1 FROM hub.device_request r WHERE r.user_id IN (SELECT %(source)s::uuid UNION ALL"
    " SELECT principal_id FROM hub.org_member WHERE org_id = %(source)s AND role = 'admin' AND removed_seq IS NULL)"
    " AND r.created_at > %(since)s AND r.kind = 'claude.login' AND r.state IN ('pending', 'delivered')"
    " AND coalesce(r.org_id, r.user_id) = %(source)s LIMIT 1"
)
"""An open login request of the first program for an owner: the person's own, or one an active admin sent for the
organization. It reads the newest requests of these senders alone (the index `device_request_user`), back to twice the
life of a request, by which the expiry job has closed every older one."""


def _login_open(connection: Connection, kind: str, source: UUID, now: datetime) -> None:
    """`409 conflict` with the reason `in_use` while the former owner of a login of the first program has an open login
    request, the rule the trigger `LOGIN_OPEN` keeps for the second program's: that request may still write, and its
    login would become a second record of the account at the owner the subscription just left."""
    if kind != KIND:
        return
    if connection.execute(_OPEN_LOGIN, {"source": source, "since": now - 2 * TTL}).fetchone() is not None:
        raise HubError("conflict", detail={"reason": "in_use"})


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
    given: Given = NONE,
    expected_sig: bytes | None = None,
    use: tuple[bool, Sequence[str]] | None = None,
    own_words: bool | None = None,
) -> records.Change:
    """Store one record of a job under its new owner (module docstring): only the job's starter while it is an active
    admin; the record must be sealed for the new owner under its current epoch, signed by the caller, with the same ID
    and the next version. A done item answers its stored version again (an idempotent retry). What a login of the second
    program becomes is judged here again, by what the new owner holds now (`create_further`, `start_transfer`).
    `given`: the account's address sealed for the new owner and, for an organization, for its members (ADR-1892 section
    6e); the former owner's addresses end with the move. `use`: whom the sealed record serves, the pool and the
    organizations, as the item names it (None: it names none), and `own_words`, whether its body holds a name, a note
    or a use (None: the client does not say); they decide what a record is back at a person (`_returns_further`), and
    the caller stores the mirror of the use."""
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
    held = connection.execute(_PRIMARY_HELD, (target, [kind])).fetchone() is not None
    further = _becomes_further(kind, held, str(job[3]), create_further)
    if target_kind == records.USER and not further:
        further = _returns_further(connection, target, kind, use, own_words)
    _login_open(connection, kind, source, now)
    if claims.outstanding(
        connection,
        record_id,
        version=stored.version,
        now=now,
        may_write=lambda device: writes_for(connection, device, source, root_key),
    ) or claims.reopened_waits(
        connection,
        record_id,
        now=now,
        may_hand_over=lambda sender: may_hand_over(connection, sender, source, root_key),
    ):
        raise HubError("conflict", detail={"reason": "in_use"})  # its device could write nothing after the move
    if records.held_subscriptions(connection, target, kind) >= MAX_ITEMS:
        raise records.program_full(kind)
    # a renewal of the login stored meanwhile (the provider rotates its refresh token) is a newer version: the client
    # opens it and seals it again, so the moved record holds the newest tokens and no copy of the login stays behind;
    # so does one deleted and created again under its ID
    if expected_version != stored.version or records.another(expected_sig, stored.sig):
        raise HubError("version_conflict", detail={"expected": stored.version})
    found = records.verified_record(
        record, owner=target, kind=kind, author=author, epoch=cred_epoch(connection, str(target))
    )
    header = found.header
    if header["id"] != str(record_id) or header["version"] != expected_version + 1:
        raise HubError("request_invalid", detail={"pointers": ["/record/header"]})
    address = given.checked(kind, header["epoch"], new=True)
    # the same login at its new owner: one that ended stays ended, and its time stays
    kept = records.SAME_LOGIN.format(c="credential", version="%s")
    connection.execute(
        f"UPDATE hub.credential SET {kept}, owner_id = %s, owner_kind = %s, version = %s, epoch = %s, header_text = %s,"
        " ct = %s, sig = %s, updated_at = %s, is_primary = %s, address_epoch = %s, address = %s WHERE id = %s",
        (
            header["version"],
            header["version"],
            target,
            target_kind,
            header["version"],
            header["epoch"],
            found.header_text,
            found.ct,
            found.sig,
            now,
            not further,
            *address,
            record_id,
        ),
    )
    to_org = target_kind == records.ORG
    addresses.with_record(
        connection,
        addresses.Record(record_id, int(header["version"]), user, now),
        given.addresses,
        allowed=lambda: [str(target)] if to_org else [str(item.id) for item in member_orgs(connection, user)],
        replace=True,
        required=(target,) if to_org else (),
    )
    _move_mirrors(connection, record_id, target)
    # under both owners' locks and before the audit row, as every write that ends marks (`occasions.new_version`)
    if stored.primary and stored.owner.kind == records.USER:
        store.carry(connection, record_id, source, kind, now, holder=target)
    if target_kind == records.USER and not further:
        store.carry_back(connection, record_id, target, kind, now)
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
    # the same login at its new owner: the account named for the replaced version stays the one of the new version
    accounts.login_renewed(connection, record_id, version=stored.version, stored_at=stored.updated_at, now=now)
    devices = set(notices.note_change(connection, source, [kind], now, root_key=root_key))
    devices |= set(notices.note_change(connection, target, [kind], now, root_key=root_key))
    return records.Change(version=version, devices=tuple(sorted(devices, key=str)))


def moved_record(connection: Connection, record_id: UUID) -> records.Identity:
    """The record of a job's item after its write (`put_item` stored or found it), one probe of the primary key."""
    row = connection.execute(
        f"SELECT {records.IDENTITY_COLUMNS} FROM hub.credential WHERE id = %s AND kind = ANY(%s::text[])",
        (record_id, list(MOVABLE)),
    ).fetchone()
    assert row is not None  # the item's write found the record under the job's lock
    return records.identity_of(row)


def _kind_of(connection: Connection, record_id: UUID) -> str:
    """The stored kind of a job's record (one probe of the primary key): a kind of `MOVABLE`; none (`""`) for a
    record that is gone, which `put_item` refuses (`transfer_item_moved`)."""
    row = connection.execute(
        "SELECT kind FROM hub.credential WHERE id = %s AND kind = ANY(%s::text[])", (record_id, list(MOVABLE))
    ).fetchone()
    return "" if row is None else str(row[0])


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
    f" updated_at = %s, {records.SAME_LOGIN.format(c='c', version='u.version')}"
    " FROM unnest(%b::uuid[], %b::integer[], %b::text[], %b::bytea[], %b::bytea[])"
    " AS u(id, version, header_text, ct, sig) WHERE c.id = u.id"
)
"""Every record of a rotation sealed again under the new epoch (`rotate_org`): one statement over the primary key for
all of them, not one statement per record (ADR-1191; M73 measures it with every record of an organization). The arrays
go in the binary form (`%b`): the text form writes every ciphertext out as hex digits, twice its size."""


def _open_rotation(connection: Connection, *, org: UUID, user: UUID, epoch: int, caller: Principal | None) -> None:
    """The gate every step of a rotation passes: the organization's lock, an active admin of it (`404 not_found`), no
    agent of an ordinary session while the organization holds its KAS login (`403 forbidden` `human_only`), and `epoch`
    the next one of the organization's credential key (`409 version_conflict` with `expected`). The person's hosted
    orchestrator rotates as its person does (ADR-4749 D6): while the login is stored it passes the one check of
    ADR-4880 section 2 here, under the organization's lock (`orgkas.allow`)."""
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org)
    records.lock_owner(connection, org, records.ORG)
    # the admin right again under the organization's lock, which a demotion in its log holds as well
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org)
    # the KAS login's presence under the same lock, which its first store and its move hold too (`orgkas`): the agent
    # of an ordinary session is refused whenever the login exists when its rotation is decided, after the 404 rule
    if orgkas.held(connection, org):
        if orgkas.limited(caller):
            raise HubError("forbidden", detail={"reason": "human_only"})
        orgkas.allow(connection, caller)
    current = cred_epoch(connection, str(org)) or 0
    if epoch != current + 1:
        raise HubError("version_conflict", detail={"expected": current + 1})


def _check_wraps(
    connection: Connection, org: UUID, epoch: int, wraps: Sequence[Mapping[str, Any]], root_key: bytes
) -> None:
    """The wraps of a rotation name the organization's key of `epoch` and reach every reader of it."""
    for index, wrap in enumerate(wraps):
        if (wrap.get("scope"), wrap.get("scope_id"), wrap.get("epoch")) != ("cred", str(org), epoch):
            raise HubError("request_invalid", detail={"pointers": [f"/wraps/{index}"]})
    readers = org_cred_readers(connection, org, root_key, admins=True)
    if not readers <= {wrap.get("recipient_id") for wrap in wraps}:
        raise HubError("request_invalid", detail={"pointers": ["/wraps"]})


def _verified(
    record_list: Sequence[Mapping[str, Any]], *, org: UUID, author: records.Author, epoch: int
) -> dict[UUID, tuple[str, int, records.Verified]]:
    """`(kind, version, parts to store)` of every record by its ID, each signature checked once (`verified_record`);
    a record given twice is `409 version_conflict`."""
    found: dict[UUID, tuple[str, int, records.Verified]] = {}
    for record in record_list:
        header = record.get("header")
        kind = header.get("kind") if isinstance(header, dict) else None
        if not isinstance(kind, str) or kind not in records.KINDS:
            raise HubError("header_invalid")
        parts = records.verified_record(record, owner=org, kind=kind, author=author, epoch=epoch)
        record_id = UUID(cast(str, parts.header["id"]))
        if record_id in found:
            raise HubError("version_conflict")
        found[record_id] = (kind, cast(int, parts.header["version"]), parts)
    return found


def _next_versions(connection: Connection, org: UUID) -> dict[UUID, tuple[str, int]]:
    """`(kind, version)` every record of the organization has after a rotation, by its ID; the rows are locked."""
    return {
        row[0]: (str(row[1]), int(row[2]) + 1)
        for row in connection.execute(
            "SELECT id, kind, version FROM hub.credential WHERE owner_id = %s AND owner_kind = 'org' FOR UPDATE",
            (org,),
        )
    }


def _switched(
    connection: Connection,
    *,
    org: UUID,
    author: records.Author,
    epoch: int,
    wraps: Sequence[Mapping[str, Any]],
    given: Mapping[UUID, tuple[str, int]],
    now: datetime,
    root_key: bytes,
) -> frozenset[str]:
    """The new epoch with its wraps, once `given` - the `(kind, version)` of every record sealed again - is exactly what
    the organization's records are next (`409 version_conflict`); the caller writes the records in the same transaction
    and ends it with `_rotated`. The recipients of the wraps."""
    if dict(given) != _next_versions(connection, org):
        raise HubError("version_conflict")
    connection.execute(
        "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, %s, %s)",
        (org, epoch, now),
    )
    return store_wraps(connection, list(wraps), wrapper=str(author.id), now=now, root_key=root_key).recipients


def _rotated(
    connection: Connection,
    *,
    org: UUID,
    user: UUID,
    author: records.Author,
    epoch: int,
    given: Mapping[UUID, tuple[str, int]],
    recipients: frozenset[str],
    named: Sequence[UUID],
    now: datetime,
    root_key: bytes,
) -> records.Rotation:
    """The audit row of a rotation, the accounts of its logins and its notices: `named` are the records whose account
    was named for the version the rotation replaced (`accounts.named_now`), and it stays named for the new one. Every
    record of the organization, its primary record of the second program's subscription kind included, is noticed to
    every holder of its key (ADR-1882 amendment of 2026-12-23); its KAS login to no device, since no device reads it
    (`agent_hub.credentials.orgkas`). The logins are the same under a new key, so a claimed renewal of one goes on
    (`claims.carry`)."""
    claims.carry(connection, list(given))
    _audit(
        connection,
        "credential.rotate",
        user,
        now,
        org,
        target_id=str(org),
        detail={"epoch": epoch, "records": len(given), "owner_kind": records.ORG},
        agent=author.id if author.kind == "agent" else None,
    )
    accounts.logins_kept(connection, named, now)
    noticed = sorted({kind for kind, _version in given.values()} - {records.KAS})
    devices = notices.note_change(connection, org, noticed, now, root_key=root_key) if noticed else []
    return records.Rotation(devices=tuple(devices), recipients=recipients)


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
    caller: Principal | None = None,
) -> records.Rotation:
    """A new epoch of the organization's credential key and every record of the organization sealed again under it, in
    one request (module docstring): the wraps reach every reader of the hub's verified log (devices, active admins and
    their agents), every record of the organization comes once with the next version, signed by the caller; anything
    missing, extra or stale is `409 version_conflict`, a wrap of another scope or epoch `request_invalid`. An admin's
    agent of an ordinary session (`caller`, `orgkas.limited`) is `403 forbidden` `human_only` while the organization
    holds its KAS login, which never reaches such a session (`agent_hub.credentials.orgkas`); a rotation without it
    would be incomplete. The person's hosted orchestrator rotates as its person does (`_open_rotation`).
    Each signature is checked once, here; the later verdicts of the records find that check kept (`verdict.keep`). At
    most `MAX_ROTATED` records with `MAX_ROTATED_CHARS` of ciphertext: beyond either the request is `size_exceeded` with
    the reason `rotation_in_parts`, before any signature is checked, and the client uploads the records in parts
    (`put_rotation_records`, `finish_rotation`)."""
    _open_rotation(connection, org=org, user=user, epoch=epoch, caller=caller)
    if len(record_list) > MAX_ROTATED or _ct_chars(record_list) > MAX_ROTATED_CHARS:
        raise HubError("size_exceeded", detail={"reason": "rotation_in_parts"})
    _check_wraps(connection, org, epoch, wraps, root_key)
    sealed = _verified(record_list, org=org, author=author, epoch=epoch)
    given = {record_id: (kind, version) for record_id, (kind, version, _parts) in sealed.items()}
    recipients = _switched(
        connection, org=org, author=author, epoch=epoch, wraps=wraps, given=given, now=now, root_key=root_key
    )
    named = accounts.named_now(connection, org) if sealed else []
    if sealed:
        # every record in one statement over the primary key (ADR-1191), not one statement per record
        connection.execute(_RESEAL, (epoch, now, *_columns(sealed)))
    return _rotated(
        connection, org=org, user=user, author=author, epoch=epoch, given=given, recipients=recipients, named=named,
        now=now, root_key=root_key,
    )  # fmt: skip


def _ct_chars(record_list: Sequence[Mapping[str, Any]]) -> int:
    """The characters of every ciphertext as it came; one that is no text counts nothing, `_verified` refuses it."""
    return sum(len(ct) for record in record_list if isinstance(ct := record.get("ct"), str))


def _columns(sealed: Mapping[UUID, tuple[str, int, records.Verified]]) -> tuple[list[Any], ...]:
    """The records of `_verified` as the arrays of one statement: IDs, versions, headers, ciphertexts, signatures."""
    parts = [found for _kind, _version, found in sealed.values()]
    return (
        list(sealed),
        [version for _kind, version, _found in sealed.values()],
        [found.header_text for found in parts],
        [found.ct for found in parts],
        [found.sig for found in parts],
    )


# --- the same rotation with its records uploaded in parts ----------------------------------------------------------

MAX_ROTATED = 100
"""The most records of one `rotate_org`, as many as one part holds: with 222 of them a single request took up to 122.3
ms, none of its statements over 47.6 (ADR-1191, M73), since it checks every signature and writes every record."""
MAX_ROTATED_CHARS = 1024 * 1024
"""The most ciphertext of all records of one `rotate_org`, in characters of base64url as they come: 222 records with
4 MiB took over 100 ms (ADR-1191, ADR-1882 "Built: a limit per program" point 5), and beyond this bound
they come in parts, whose bodies hold at most as much."""
MAX_FULL = 2 * records.MAX_SUBSCRIPTIONS + records.MAX_GITHUB_RECORDS + len(records.ORG_SINGLE_KINDS)
"""Every record an organization can hold: the further ones of each program have a limit of their own. The most
records the body of `rotate_org` names, so a longer list is refused before its items are read (ADR-1191)."""
MAX_PART = 100
"""The most records of one part (`put_rotation_records`)."""
MAX_UPLOAD_BYTES = 4 * 1024 * 1024
"""The most ciphertext of all records of one rotation in parts: `finish_rotation` copies it in one statement and the
next rotation's first part removes it in one, each within its maximum (ADR-1191, ADR-1882 "Built: a limit per program"
point 5). More than one `rotate_org` ever took: its body of 4 MiB held about 3 MiB of ciphertext in base64url before
`MAX_ROTATED_CHARS`."""
UPLOAD_KEPT = timedelta(hours=1)
"""How long an uploaded record waits for its `finish_rotation` before `prune_uploads` removes it."""
PRUNE_ROWS = 500
"""The rows one statement of `prune_uploads` removes."""
_UPLOADED = "org_id = %s AND user_id = %s AND rotation_id = %s"
"""One upload: it belongs to the person, whoever signed it - the user or the user's own agent, which acts for its
user. Whose signature its records carry is `author_key`."""
_STORE_PART = (
    "INSERT INTO hub.org_rotation_record (org_id, user_id, rotation_id, credential_id, kind, version, epoch,"
    " header_text, ct, sig, author_key, created_at)"
    " SELECT %s, %s, %s, u.id, u.kind, u.version, %s, u.header_text, u.ct, u.sig, %b, %s"
    " FROM unnest(%b::uuid[], %b::integer[], %b::text[], %b::bytea[], %b::bytea[], %b::text[])"
    " AS u(id, version, header_text, ct, sig, kind) ON CONFLICT DO NOTHING"
)
_SAME_PART = (
    "SELECT count(*) FROM hub.org_rotation_record r"
    " JOIN unnest(%b::uuid[], %b::text[], %b::bytea[], %b::bytea[]) AS u(id, header_text, ct, sig)"
    f" ON r.credential_id = u.id WHERE r.{_UPLOADED.replace(' AND ', ' AND r.')}"
    " AND r.header_text = u.header_text AND r.ct = u.ct AND r.sig = u.sig AND r.author_key = %b"
)
"""How many records of a part are stored with exactly these bytes, signed under this key: a repeat of its request."""
_UPLOADED_BYTES = f"SELECT coalesce(sum(octet_length(ct)), 0) FROM hub.org_rotation_record WHERE {_UPLOADED}"
"""The ciphertext of an upload (`MAX_UPLOAD_BYTES`); PostgreSQL reads each length from its row, not the ciphertext."""
_RESEAL_UPLOADED = (
    "UPDATE hub.credential c SET version = r.version, epoch = r.epoch, header_text = r.header_text, ct = r.ct,"
    f" sig = r.sig, updated_at = %s, {records.SAME_LOGIN.format(c='c', version='r.version')}"
    f" FROM hub.org_rotation_record r WHERE r.{_UPLOADED.replace(' AND ', ' AND r.')}"
    " AND r.epoch = %s AND r.author_key = %b AND c.id = r.credential_id"
)
"""`_RESEAL` from the uploaded records: no record passes through the request that switches the key."""


def put_rotation_records(
    connection: Connection,
    *,
    org: UUID,
    user: UUID,
    author: records.Author,
    rotation: UUID,
    epoch: int,
    record_list: Sequence[Mapping[str, Any]],
    now: datetime,
    caller: Principal | None = None,
) -> int:
    """Store one part of the records of the rotation `rotation`, sealed again under the next epoch, beside the records
    of the organization, which stay as they are until `finish_rotation` (ADR-1191: the signature checks of a full
    organization leave the request that switches the key). The gate and the checks of every record are those of
    `rotate_org`; a record the organization does not hold, of another kind or not the next version is `409
    version_conflict`, and so is one the rotation holds already with other bytes; the same bytes again change nothing.
    A person has one open upload per organization, the person's own agent included: a part of a new rotation removes the
    records of the former one. A part with which the upload would hold more than `MAX_UPLOAD_BYTES` is `size_exceeded`
    with the reason `rotation_too_large`, and nothing of it is stored. The number of records of the part."""
    _open_rotation(connection, org=org, user=user, epoch=epoch, caller=caller)
    sealed = _verified(record_list, org=org, author=author, epoch=epoch)
    ids, versions, headers, cts, sigs = _columns(sealed)
    held = {
        row[0]: (str(row[1]), int(row[2]) + 1)
        for row in connection.execute(
            "SELECT id, kind, version FROM hub.credential WHERE id = ANY(%s::uuid[]) AND owner_id = %s"
            " AND owner_kind = 'org'",
            (ids, org),
        )
    }
    if held != {record_id: (kind, version) for record_id, (kind, version, _parts) in sealed.items()}:
        raise HubError("version_conflict")
    connection.execute(
        "DELETE FROM hub.org_rotation_record WHERE org_id = %s AND user_id = %s AND rotation_id <> %s",
        (org, user, rotation),
    )
    kinds = [kind for kind, _version, _parts in sealed.values()]
    stored = connection.execute(
        _STORE_PART,
        (org, user, rotation, epoch, author.sig_public, now, ids, versions, headers, cts, sigs, kinds),
    ).rowcount
    if stored < len(ids):
        same = connection.execute(
            _SAME_PART, (ids, headers, cts, sigs, org, user, rotation, author.sig_public)
        ).fetchone()
        if same is None or int(same[0]) != len(ids):
            raise HubError("version_conflict")
    total = connection.execute(_UPLOADED_BYTES, (org, user, rotation)).fetchone()
    assert total is not None  # an aggregate always answers one row
    if int(total[0]) > MAX_UPLOAD_BYTES:
        raise HubError("size_exceeded", detail={"reason": "rotation_too_large"})
    return len(ids)


def finish_rotation(
    connection: Connection,
    *,
    org: UUID,
    user: UUID,
    author: records.Author,
    rotation: UUID,
    epoch: int,
    wraps: Sequence[Mapping[str, Any]],
    now: datetime,
    root_key: bytes,
    caller: Principal | None = None,
) -> tuple[records.Rotation, int]:
    """Switch the organization to the next epoch of its credential key with the records the caller uploaded for
    `rotation` (`put_rotation_records`), all in this one transaction: `rotate_org` with its records read from the
    upload. The uploaded records must be exactly the organization's records, each with its next version, uploaded by the
    same person and signed under the key the caller signs with now; one missing, extra or stale - also of another
    rotation, of another admin, signed by the person's other identity (the user or the user's agent), or removed since -
    is `409 version_conflict`, and nothing changes. The outcome and the number of records; the job
    `subscriptions.prune_rotations` removes the used upload."""
    _open_rotation(connection, org=org, user=user, epoch=epoch, caller=caller)
    _check_wraps(connection, org, epoch, wraps, root_key)
    upload = (org, user, rotation, epoch, author.sig_public)
    given = {
        row[0]: (str(row[1]), int(row[2]))
        for row in connection.execute(
            f"SELECT credential_id, kind, version FROM hub.org_rotation_record WHERE {_UPLOADED} AND epoch = %s"
            " AND author_key = %b",
            upload,
        )
    }
    recipients = _switched(
        connection, org=org, author=author, epoch=epoch, wraps=wraps, given=given, now=now, root_key=root_key
    )
    named = accounts.named_now(connection, org)
    # every record read above must be written: one gone since would leave a record under the former key beside the new
    # one. The organization's lock keeps `prune_uploads` and every other request out; this holds without relying on it
    if connection.execute(_RESEAL_UPLOADED, (now, *upload)).rowcount != len(given):
        raise HubError("version_conflict")
    rotated = _rotated(
        connection, org=org, user=user, author=author, epoch=epoch, given=given, recipients=recipients, named=named,
        now=now, root_key=root_key,
    )  # fmt: skip
    return rotated, len(given)


def prune_uploads(connection: Connection, now: datetime) -> int:
    """Remove at most `PRUNE_ROWS` uploaded records no rotation can use any more: older than `UPLOAD_KEPT`, or of an
    epoch the organization has reached (`finish_rotation` used them, or another rotation came first). It takes the lock
    of each organization it removes rows of, which every step of a rotation holds (`_open_rotation`), and leaves out one
    that is held (`SKIP LOCKED`; a later pass comes to it): the job and a request never each hold rows the other waits
    for. The weaker lock lets the writes of other tables that name the organization go on. The number removed."""
    return connection.execute(
        "DELETE FROM hub.org_rotation_record WHERE (org_id, user_id, rotation_id, credential_id) IN"
        " (SELECT r.org_id, r.user_id, r.rotation_id, r.credential_id FROM hub.org_rotation_record r"
        " JOIN hub.org o ON o.id = r.org_id"
        " WHERE r.created_at < %s OR EXISTS (SELECT 1 FROM hub.scope_epoch e WHERE e.scope = 'cred'"
        " AND e.scope_id = r.org_id AND e.epoch = r.epoch) LIMIT %s FOR NO KEY UPDATE OF o SKIP LOCKED)",
        (now - UPLOAD_KEPT, PRUNE_ROWS),
    ).rowcount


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
