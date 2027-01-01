"""Subscription records by ID on the device (KOR-69, ADR-090 sections 1 and 2; 03-api.md section 6.1
`/v1/device/subscriptions`; 04-crypto.md section 4.4; 02-data-model.md section 4 `subscription_cache`).

A subscription is one record of a user or an organization, named by its record ID, sealed in the user's `cred`
scope like every record of the user. The primary record is the one of the legacy cache (`cache.py`); the further ones
are created by this device's logins (`store_login`) and by the owner's clients.

- `fetch(context, id)`: `GET /v1/device/subscriptions/{id}` -> `{owner_id, primary, record}`, verified before it is
  cached: the header names the asked ID, the answer's owner and the kind, the author is the owner, the owner's agent
  or an eligible device (`cache.verify_record`), and no rollback (a version older than the cached one is
  `version_conflict`, but not a record removed and stored again under its ID: `cache.stored_again`; from then on a
  version signed before that one is `version_conflict`, however high it is: `cache.former`). `404` purges the
  cached row; a refused record is not cached, logged and audited (`runner.inbound_rejected`, source `credential`,
  target the record ID); other refusals and transport errors propagate.
- `sync_owner(context, owner)`: `GET /v1/device/subscriptions?owner_id=` lists the owner's records; records the list
  names in another version than cached are fetched, those whose last answer was refused here (`cache.refused`), one
  of the first program the primary cache holds as another login of the same version (`_outdated`), and after a change
  notice of the hub (`noticed`) every one once whose login the list does not prove to be the cached one (`_current`):
  by the signature it names, which an older hub does not send, so there every one is read;
  cached ones it no longer names are purged, and so is what is kept of their refused answers (`_drop_refused`). One of
  them cached under the owner goes as after a `404` (`_gone_at_owner`), and no read that began before the list brings
  one back (`cache.unlisted`). The list is a hint only
  (IDs and versions); an entry of another owner or out of form makes the whole answer unusable. No list (a refusal, a
  transport error, a malformed answer) purges nothing (False). A list or a listed record that could not be read now is
  read again with the next reconcile (`cache.read_failed`). **The marks of the list decide which record is the owner's
  primary one**, by one rule for both programs (`_primary_replaced`): when it marks another record than the one cached
  under the owner, the marked one is read in its place, also at a lower version (this device missed the `404` between
  them) - whether the former one is gone or is listed as a further record now. That holds on every device, whether it
  may renew the login or not, and for every login, also one without a refresh token. Where a primary record is cached
  twice, under its owner and by its ID, one list brings both to the login the hub holds, whichever was behind
  (`_outdated`, `_later`): without it the readers of the one and of the other choose different logins of one record.
- `held_at_hub(context, owner, id)`: the proof a pending renewal needs before it goes (`quota.renewal`,
  `quota.program_renewal`). A refused write and a `404` by ID prove no deletion: the hub answers both also to a device
  that lost the owner's key, for a record it still holds. A list does: the hub gives it only to a device that may read
  the owner's records, and it names every one of them.
- The `credentials` hint and the reconcile step `credentials` call `sync_owner` for every changed owner, so a changed
  use or a new login of a shared subscription reaches the pool (`model.operator`).
- `opened(context, found, serving=...)`: the decrypted body for one use (verified again); never written or logged.
- `store_login(context, owner, id, fields, request_id)`: the login of a further subscription (ADR-090 section 2): the
  current record is read (`fetch`; none: version 0), its `name`, `note` and `use` are kept unless `fields` names them,
  the new body is sealed under the newest `CK` epoch this device holds (author this device) and stored with `PUT
  /v1/device/subscriptions/{id}` while answering `request_id` (none: the platform's own login on the device that
  measures the owner, `login.unattended`); a concurrent write (`version_conflict`) is retried up to
  `cache.PUT_ATTEMPTS` times, but never by the platform's own login: that one is written only over the version it
  began with (`check_started`). A new record of an organization names it as its use (`new_fields`). The primary record
  is never written here (`refused primary`): the platform's own login of one goes to its own endpoint
  (`program_records.store_login`, for both programs), and so does a login a person asked for when this device refuses
  the version the hub answers as a former one. A login is only written
  with its account's address (ADR-1892 section 6e, `addresses`): in the body's `email`, and in `address` and
  `addresses` of the same request; without one nothing is written.
- `reseal(context, found)`: a further subscription under an older epoch than the newest one this device holds is
  sealed again under it (same body, version + 1, without a request; ADR-090 section 1); a concurrent write leaves it
  for the next round.

**The second agent program (`PROGRAM_KIND`, ADR-1882 as amended on 2026-12-24 and 2026-12-27).** The further
`openai_subscription` records of an organization and of a person are kept here by record ID as well, by the same steps:
every function takes the record `kind` (the first program's by default) and sees only rows of that kind, so no reader of
one program ever meets a record of the other. What differs:

- The owner's **primary** record of the kind stays where it is, in `runner.credential_cache` under its owner
  and kind (`cache.py`): it is never cached here (`sync_owner` skips it). One `fetch` reads by its ID is cached there
  (`_as_primary`), so no former version the hub answers for the owner afterwards takes its place. A row whose
  record became the primary one goes without a purge: the record still exists.
- A purged row calls the listeners of `cache.subscribe` with its record ID, so the gateways withdraw a deleted record
  from the sessions that hold exactly it (the first program's further records are released by the pool,
  `model.operator`).
- An empty list proves nothing by itself: while its feature `multi_agent` is off, the hub answers one for this kind
  whatever it holds. So before an empty list purges or proves anything, this device reads its state from the hub, which
  names whether the kind is served (`_served`); otherwise it counts as no list. Until then it only refuses the answers
  of reads that began before it, which changes no copy.
- A new login keeps `name`, `note`, `use` and `mailbox`, and the address (`email`, or the one only the former token
  named) only while the account is the same one (`kept_fields`).
- For both programs alike, a login no person chose the account of is stored only over a record of the same account
  (`same_account`, `check_account`).

One record is read and written at the hub one after the other on this device (`cache._record_lock`).

`CredentialUnavailable` reasons: `key_missing` (no `CK` epoch held), `invalid` (a record that does not verify or open),
`refused <code>` (the hub refused the write), `no_address` and `address_unread` (`addresses.named`: a login without its
account's address).
"""

from __future__ import annotations

import functools
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager, nullcontext
from dataclasses import dataclass
from typing import Any, cast

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from agent_runner.credentials import addresses, cache
from agent_runner.credentials.cache import CredentialUnavailable, RecordRefused, Sleep
from agent_runner.crypto import credential as credential_format
from agent_runner.crypto.encoding import parse_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.orgs import audit
from agent_runner.orgs.book import book_for
from agent_runner.orgs.db import session
from agent_runner.quota import program_account
from agent_runner.reconcile import wire
from agent_runner.subscription_kinds import SUBSCRIPTIONS
from agent_runner.sync.http import HubRefusal, HubTransportError

KIND = "claude_subscription"
PROGRAM_KIND = "openai_subscription"
"""The second agent program's subscription kind (module docstring)."""
LIST_TARGET = "/v1/device/subscriptions"
STATE_TARGET = "/v1/device/state"
NOT_HELD = ("forbidden", "not_found")
"""The codes of a refused write that may mean that the hub does not hold the record (`held_at_hub` decides)."""
STORED = "stored"
FURTHER = "further"
"""The hub holds the record, no longer as the primary one: its owner chose its use (ADR-1882)."""
UNPROVEN = "unproven"
KEPT = ("name", "note", "use", "mailbox")
"""Body fields a new login keeps from the record it replaces, alike for both kinds (`kept_fields`)."""


def kept_fields(kind: str, previous: Mapping[str, object], fields: Mapping[str, object]) -> dict[str, object]:
    """What a login with `fields` keeps from the body it replaces: `KEPT`, and for the second program the account's
    address while the login is of the same account."""
    kept = {name: previous[name] for name in KEPT if name in previous}
    account, address = previous.get("account_id"), program_account.address_of(previous)
    same = account is not None and account == fields.get("account_id")
    if kind == PROGRAM_KIND and address is not None and same:
        kept["email"] = address  # also the one only the former token named
    return kept


WORDS = frozenset({"name", "note"})


def own_permission(owner: str, kept: Mapping[str, object], fields: Mapping[str, object]) -> dict[str, object]:
    """The use a login with `fields` seals into the owner's primary record beside what it `kept` of the former body:
    the one that names the owner, when the login brings the record's first name or note, since a named record of the
    first program without a use serves nobody (`model.operator.serves_owner`). A record that had a name, a note or a
    use keeps what it says: a login never lets one that is measured only serve the own sessions."""
    if {*WORDS, "use"} & set(kept) or "use" in fields or not WORDS & set(fields):
        return {}
    return {"use": {"pool": False, "orgs": [owner]}}


OTHER_ACCOUNT = "other_account"


def check_account(previous: Mapping[str, object], fields: Mapping[str, object]) -> None:
    """`CredentialUnavailable("refused", OTHER_ACCOUNT)` for a login of another account than the record's former one
    (`program_account.other_account`), which no person chose."""
    if program_account.other_account(previous, fields):
        raise CredentialUnavailable("refused", OTHER_ACCOUNT)


State = tuple[int, str | None]
"""Exactly one stored state of a record: its version and its signature (`cache.signature`). A record deleted and created
again under its ID has the same version, never the same signature."""

Login = tuple[str, int, str | None]
"""One stored login: the record ID and its `State`."""


def state_of(version: int, record: object) -> State:
    return version, cache.signature(record)


NO_RECORD: State = (0, None)


@dataclass(frozen=True)
class Subscription:
    """A cached, verified subscription record (metadata; the body stays encrypted)."""

    id: str
    owner: str
    primary: bool
    version: int
    record: Mapping[str, Any]

    @property
    def epoch(self) -> int:
        return int(cast(Mapping[str, Any], self.record["header"])["epoch"])

    @property
    def kind(self) -> str:
        return str(cast(Mapping[str, Any], self.record.get("header") or {}).get("kind", KIND))

    @property
    def state(self) -> State:
        return state_of(self.version, self.record)

    @property
    def login(self) -> Login:
        return self.id, *self.state


COLUMNS = "id::text, owner_id::text, is_primary, version, record"
OF_KIND = "record->'header'->>'kind' = %s"


def _row(row: tuple[Any, ...]) -> Subscription:
    return Subscription(str(row[0]), str(row[1]), bool(row[2]), int(row[3]), cast(dict[str, Any], row[4]))


def _target(record_id: str) -> str:
    return f"{LIST_TARGET}/{record_id}"


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.subscriptions {text}\n")
    context.log.flush()


async def cached(conn: AsyncConnection[Any], record_id: str, kind: str = KIND) -> Subscription | None:
    """The cached record `record_id` of `kind`; None also for a record of another kind."""
    cur = await conn.execute(
        f"SELECT {COLUMNS} FROM runner.subscription_cache WHERE id = %s AND {OF_KIND}", (record_id, kind)
    )
    row = await cur.fetchone()
    return None if row is None else _row(row)


async def cached_of(conn: AsyncConnection[Any], owner: str, kind: str = KIND) -> list[Subscription]:
    """Every cached subscription record of `owner` of `kind`, by ID."""
    cur = await conn.execute(
        f"SELECT {COLUMNS} FROM runner.subscription_cache WHERE owner_id = %s AND {OF_KIND} ORDER BY id",
        (owner, kind),
    )
    return [_row(row) for row in await cur.fetchall()]


async def stands(conn: AsyncConnection[Any], owner: str, login: Login, *, primary: bool) -> bool:
    """The record of `owner` is still cached as `login`: what was judged of it is about the login the record holds.
    Without a signature the version alone tells it. The copy that was read decides, the one under the owner (`primary`)
    or the one by the ID; the other one only once that copy is gone, because the record became a further or the primary
    one. It stands no more either when the other copy holds a newer login (`newer`), or when this device knows of a
    newer one, also one that left its cache again (`cache.superseded`): a copy that is behind proves nothing.
    In a transaction of the caller it stays so until the end of it: the lock of the record comes first
    (`cache.lock_record`), so no login enters a cache that holds none, and both rows are locked against a writer that
    puts another record in their place. The caller locks nothing before and only the outbox after it, and no writer
    locks the outbox in the transaction that changes a cache, so nobody waits in a circle."""
    record_id, version, sig = login
    await cache.lock_record(conn, record_id)
    # two statements: PostgreSQL takes no row lock in a UNION. The owner's row first, like a writer that replaces it and
    # then notes which login is gone (`cache.note_gone`)
    cur = await conn.execute(
        "SELECT record->'header'->>'id', owner_id::text, true, version, record FROM runner.credential_cache"
        " WHERE owner_id = %s AND record->'header'->>'id' = %s FOR SHARE",
        (owner, record_id),
    )
    own = [_row(row) for row in await cur.fetchall()]
    cur = await conn.execute(
        f"SELECT {COLUMNS} FROM runner.subscription_cache WHERE id = %s AND owner_id = %s FOR SHARE", (record_id, owner)
    )
    by_id = [_row(row) for row in await cur.fetchall()]
    copies = [*own, *by_id] if primary else [*by_id, *own]
    if not copies or copies[0].version != version or sig not in (None, copies[0].state[1]):
        return False
    if any(newer(other, version, copies[0].record) for other in copies[1:]):
        return False
    return not await cache.superseded(conn, copies[0].record)


async def _store(context: Any, conn: AsyncConnection[Any], found: Subscription) -> None:
    cur = await conn.execute(
        "INSERT INTO runner.subscription_cache (id, owner_id, is_primary, version, record)"
        " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (id) DO UPDATE SET owner_id = EXCLUDED.owner_id,"
        " is_primary = EXCLUDED.is_primary, version = EXCLUDED.version, record = EXCLUDED.record"
        " WHERE runner.subscription_cache.version <= EXCLUDED.version",
        (found.id, found.owner, found.primary, found.version, Jsonb(dict(found.record))),
    )
    if cur.rowcount > 0:
        cache.wrote(context, cache.by_id(found.id), found.kind)


async def _delete(context: Any, record_id: str, kind: str, *, sig: str | None = None) -> str | None:
    """Delete the cached record of `kind`, with `sig` only the very login of this signature: its owner, None when none
    was cached. No listener is called."""
    async with session(context.pool) as conn, conn.transaction():
        await cache.lock_generation(conn, {"header": {"id": record_id, "kind": kind}})
        return await _dropped(conn, record_id, kind, sig=sig)


async def _dropped(conn: AsyncConnection[Any], record_id: str, kind: str, *, sig: str | None = None) -> str | None:
    """`_delete` in the caller's transaction, which holds the record's generation; what left is kept in mind
    (`cache.note_gone`)."""
    cur = await conn.execute(
        f"DELETE FROM runner.subscription_cache WHERE id = %s AND {OF_KIND}"
        " AND (%s::text IS NULL OR record->>'sig' = %s) RETURNING owner_id::text, record",
        (record_id, kind, sig, sig),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    await cache.note_gone(conn, row[1])
    return str(row[0])


async def _purged(context: Any, owner: str, record_id: str, kind: str) -> None:
    """After a purge: the fact line, and for the second program the listeners with the record ID (module docstring)."""
    _line(context, f"purged id={record_id}")
    if kind != KIND:
        await cache._purged(context, owner, kind, record_id)


async def purge(context: Any, record_id: str, kind: str = KIND, *, sig: str | None = None) -> bool:
    """Delete a cached record that is gone; True when one was cached. No read of it that is on its way brings it back
    (`cache.dropped`). `sig`: only the very login of this signature, which says nothing about a later one of the record
    (`cache.recall`). A cancelled caller leaves once the listeners were called (`cache.finished`)."""
    if sig is None:
        cache.dropped(context, record_id, kind)
    return await cache.finished(_purge(context, record_id, kind, sig))


async def _purge(context: Any, record_id: str, kind: str, sig: str | None) -> bool:
    owner = await _delete(context, record_id, kind, sig=sig)
    if owner is None:
        return False
    await _purged(context, owner, record_id, kind)
    return True


async def verify(
    context: Any, record_id: str, owner: str, record: object, kind: str = KIND
) -> tuple[dict[str, object], bytes]:
    """The checked header and the author's key (`RecordRefused` otherwise)."""
    header, key = await cache.verify_record(context, owner, kind, record)
    if header["id"] != record_id:
        raise RecordRefused("header_invalid")
    return header, key


def _answer(answer: Mapping[str, object]) -> tuple[str, bool, object]:
    primary = answer.get("primary")
    try:
        owner = wire.uuid_text(answer.get("owner_id"), "subscription")
    except wire.ResponseInvalid:
        raise RecordRefused("header_invalid") from None
    if not isinstance(primary, bool):
        raise RecordRefused("header_invalid")
    return owner, primary, answer.get("record")


async def fetch(context: Any, record_id: str, kind: str = KIND) -> Subscription | None:
    """Fetch, verify and cache one record; None after a `404` (purged). A primary record of the second program is
    cached under its owner (module docstring)."""
    found: Subscription | None = None
    async with _removals(context, record_id) as gone, cache.storing(context) as held:
        async with cache._record_lock(context, record_id, kind):
            asked = cache.asking(context)
            try:
                answer = await cache._sync(context).client.request("GET", _target(record_id))
            except HubRefusal as refusal:
                if refusal.status != 404:
                    raise
                await cache.finished(_removed(context, record_id, [kind], gone))
            else:
                found = await _fetched(context, record_id, kind, answer, (asked, held))
        await _still_listed(context, found, asked)
    return await _told(context, found, kind)


async def _removed(context: Any, record_id: str, kinds: Sequence[str], gone: dict[str, str | None]) -> None:
    """The hub answered `404` for the record: `_delete` of its copies by the ID, under the lock of the record. No read
    of it that began before, by its ID or by its owner, brings it back (`cache.dropped`). `gone`: every kind, with the
    owner of the copy that left, for `_removals`."""
    for kind in kinds:
        cache.dropped(context, record_id, kind)
        gone[kind] = None
    for kind in kinds:
        gone[kind] = await _delete(context, record_id, kind)
        cache.refused(context).pop((record_id, kind), None)


@asynccontextmanager
async def _removals(context: Any, record_id: str) -> AsyncIterator[dict[str, str | None]]:
    """What follows `_removed` once the block has given its locks back: the copy under an owner, then the listeners
    with the owner of the copy by the ID. When it is cut short, by a cancelled read for example, the copies under an
    owner leave without another read of the hub, and the listeners are called all the same."""
    gone: dict[str, str | None] = {}
    try:
        yield gone
        for kind in gone:
            await _gone_at_owner(context, record_id, kind)
    except BaseException:
        if gone:
            await cache.finished(_cut_short(context, record_id, gone))
        raise
    if gone:
        await cache.finished(_tell(context, record_id, gone))


async def _cut_short(context: Any, record_id: str, gone: Mapping[str, str | None]) -> None:
    for kind in gone:
        await _withdrawn(context, record_id, kind, None)
    await _tell(context, record_id, gone)


async def _tell(context: Any, record_id: str, gone: Mapping[str, str | None]) -> None:
    for kind, owner in gone.items():
        if owner is not None:
            await _purged(context, owner, record_id, kind)


async def _owners(context: Any, record_id: str, kind: str) -> list[str]:
    """The owners under whom this device caches the record as the primary one."""
    async with session(context.pool) as conn:
        cur = await conn.execute(
            "SELECT owner_id::text FROM runner.credential_cache WHERE kind = %s AND record->'header'->>'id' = %s",
            (kind, record_id),
        )
        return [str(row[0]) for row in await cur.fetchall()]


async def _gone_at_owner(
    context: Any, record_id: str, kind: str, *, owners: Sequence[str] | None = None, proven: bool = True
) -> None:
    """The hub answered `404` for the record, or a list of its owner without it: the copy under its owner is of a
    deleted login too. The owner is read
    again, which removes it, or puts the owner's present record in its place. When that read brings no answer, or a
    record that does not verify, whatever ID it names, the copy goes all the same and the owner is read with the next
    reconcile. It stays when the hub still answers this record for the owner, also a former version of it, which is
    refused once it verified (`version_conflict`): it is newer than the list then (`cache.confirmed`), but for a
    deletion this device learnt since that read began. An empty list that came since and that nobody proved yet may be
    such a deletion: the copy stays, but the answer does not make it newer, and the owner is read again. It stays also
    while its deletion is not `proven`: then only an answer of this read removes it. `owners`: those whose copy it is,
    None for everyone's. A caller whose read is cut short lets the copy leave without one (`_withdrawn`)."""
    for owner in await _owners(context, record_id, kind) if owners is None else owners:
        asked = cache.asking(context)
        try:
            await cache.fetch(context, owner, kind)
        except (HubRefusal, HubTransportError, RecordRefused) as exc:
            answer = exc.record if isinstance(exc, RecordRefused) else None
            header = answer.get("header") if isinstance(answer, Mapping) else None
            verified = isinstance(exc, RecordRefused) and exc.code == "version_conflict"
            still = verified and isinstance(header, Mapping) and header.get("id") == record_id
            if still and isinstance(answer, Mapping) and not cache._gone_since(context, answer, asked):
                if cache.unlisted(context, answer, asked, unproven=True):
                    cache.unread(context).add(owner)
                else:
                    cache.confirmed(context, owner, kind, asked)
            elif not proven or await cache.purge(context, owner, kind, record_id=record_id):
                cache.unread(context).add(owner)


async def _withdrawn(context: Any, record_id: str, kind: str, owners: Sequence[str] | None) -> None:
    """The copy of the record under each of `owners` (None: everyone's) leaves without a read of the hub, and its
    listeners are called: its deletion is proven, and the read that would tell what the owner holds now was cut short.
    The owner is read with the next reconcile. A failure is logged: the caller raises what cut the read short."""
    try:
        for owner in await _owners(context, record_id, kind) if owners is None else owners:
            cache.unread(context).add(owner)
            await cache.purge(context, owner, kind, record_id=record_id)
    except Exception as exc:
        _line(context, f"withdrawal_failed id={record_id} error={type(exc).__name__}")


async def present(context: Any, record_id: str, kind: str) -> Subscription | None:
    """The record whose sealed use decides for whom else it serves: the cached copy, read anew when there is none or
    when this device knows of a newer login of the record (`cache.superseded`), whose release may be withdrawn. None
    after a `404`; `RecordRefused` while the hub still answers a former login."""
    async with session(context.pool) as conn:
        found = await cached(conn, record_id, kind)
        if found is not None and not await cache.superseded(conn, found.record):
            return found
    found = await fetch(context, record_id, kind)
    if found is not None and await _behind(context, found):
        raise RecordRefused("version_conflict")
    return found


async def _behind(context: Any, found: Subscription) -> bool:
    """This device knows of a newer login of the record, in either cache or gone from one."""
    async with session(context.pool) as conn:
        return await cache.superseded(conn, found.record)


async def fetch_named(context: Any, record_id: str) -> Subscription | None:
    """`fetch` of a record whose kind the caller does not know: the one its header names, of the registered ones; None
    after a `404`, purged as after `fetch`, for every registered kind."""
    found: Subscription | None = None
    async with _removals(context, record_id) as gone, cache.storing(context) as held:
        async with AsyncExitStack() as locks:
            for entry in SUBSCRIPTIONS:
                await locks.enter_async_context(cache._record_lock(context, record_id, entry.kind))
            asked = cache.asking(context)
            try:
                answer = await cache._sync(context).client.request("GET", _target(record_id))
            except HubRefusal as refusal:
                if refusal.status != 404:
                    raise
                await cache.finished(_removed(context, record_id, [entry.kind for entry in SUBSCRIPTIONS], gone))
            else:
                record = answer.get("record")
                header = record.get("header") if isinstance(record, Mapping) else None
                named = header.get("kind") if isinstance(header, Mapping) else None
                # a header of any other kind is refused with every registered one (`verify`)
                kind = next((entry.kind for entry in SUBSCRIPTIONS if entry.kind == named), SUBSCRIPTIONS[0].kind)
                found = await _fetched(context, record_id, kind, answer, (asked, held))
        await _still_listed(context, found, asked)
    return None if found is None else await _told(context, found, kind)


def _under_owner(found: Subscription, kind: str) -> bool:
    """Whether the record is cached under its owner (`_as_primary`): a primary one of the second program."""
    return found.primary and kind != KIND


async def _still_listed(context: Any, found: Subscription | None, asked: cache.Asked) -> None:
    """`RecordRefused` for a record a list of the owner no longer named while it was stored (`cache.left_out`): it
    leaves again (`cache.storing`)."""
    if found is not None and await cache.left_out(context, found.record, asked):
        _line(context, f"record_refused id={found.id} code=version_conflict")
        raise RecordRefused("version_conflict", primary_of=found.owner if found.primary else None)


async def _told(context: Any, found: Subscription | None, kind: str) -> Subscription | None:
    """`found`, once the listeners of a stored record heard of a primary one of the second program, as after
    `cache.fetch`; not under the lock of the fetch."""
    if found is not None and _under_owner(found, kind):
        await cache._stored(context, found.owner, kind)
    return found


async def _fetched(
    context: Any, record_id: str, kind: str, answer: Mapping[str, object], under: tuple[cache.Asked, cache.Held]
) -> Subscription:
    """Verify and cache the record a fetch asked for (`fetch`; `under`: its start and its `cache.storing`);
    `RecordRefused` (logged and audited) when it is refused."""
    asked, held = under
    try:
        owner, primary, record = _answer(answer)
        header, _key = await verify(context, record_id, owner, record, kind)
        cache.answered(context, record_id, record_id, kind, asked)
        found = Subscription(record_id, owner, primary, cast(int, header["version"]), cast(dict[str, Any], record))
        held.append((found.record, asked))
        under_owner = _under_owner(found, kind)  # then it is written under the owner's lock too
        owners = cache._fetch_lock(context, owner, kind) if under_owner else nullcontext()
        async with owners:
            async with session(context.pool) as conn, conn.transaction():
                take = functools.partial(_take, context, conn, found, kind, asked)
                stored = await cache.taken(context, conn, found.record, take, asked)
            if stored and under_owner:
                cache.settled(context, owner, kind)
        if not stored:  # raised once the transaction is stored, which wrote the record into no cache
            raise RecordRefused("version_conflict", primary_of=owner if primary else None)
    except RecordRefused as refused:
        held.clear()
        _line(context, f"record_refused id={record_id} code={refused.code}")
        owner_id, sealed = answer.get("owner_id"), answer.get("record")
        cache.note_refused(context, record_id, owner_id, kind, sealed, code=refused.code, asked=asked)
        async with session(context.pool) as conn, conn.transaction():
            await audit.reject(
                context,
                cache._sync(context),
                conn,
                source="credential",
                code=refused.code,
                target_kind="credential",
                target_id=record_id,
            )
        raise
    return found


async def _as_primary(
    context: Any, conn: AsyncConnection[Any], found: Subscription, kind: str, asked: cache.Asked
) -> bool:
    """Cache the owner's primary record of the second program where a read of the owner would (`cache.fetch`), in the
    caller's transaction and under the owner's fetch lock: the hub said now that it is the primary one, and a version it
    withdrew something with must not be forgotten before the owner is read. False when a newer version of it is cached
    there. Another record gives way to it. What this device learnt of the owner after this read began (`cache.settled`)
    stays, another record as well as a deletion: this login only stays in mind (`cache.note_gone`). In both cases the
    owner is read again."""
    current = await cache.cached(conn, found.owner, kind)
    held = None if current is None else str(current[1]["header"]["id"])
    if held != found.id:
        late = cache.settled_after(context, found.owner, kind, asked)
        if late or held is not None:
            cache.unread(context).add(found.owner)
        if late:
            await cache.note_gone(conn, found.record)
            return True
    return await cache._take_fetched(context, conn, found.owner, kind, found.record)


async def _take(context: Any, conn: AsyncConnection[Any], found: Subscription, kind: str, asked: cache.Asked) -> bool:
    """Cache the verified login that is no former one (`cache.former`) in the caller's transaction, a primary record of
    the second program under its owner (`_as_primary`); False when the cached copy is a newer version of it. That copy
    stays also when the record is the primary one now: it is what tells that the hub served a former version."""
    current = await cached(conn, found.id, kind)
    lower = current is not None and current.version > found.version
    if current is not None and lower and not cache.stored_again(current.record, found.record):
        return False
    if _under_owner(found, kind):
        if not await _as_primary(context, conn, found, kind, asked):
            return False
        await _dropped(conn, found.id, kind)  # no purge: the record exists, as the primary one
        return True
    if current is not None and lower:
        # only the login compared here gives way: `_store` leaves a newer one another writer put there
        await conn.execute(
            "DELETE FROM runner.subscription_cache WHERE id = %s AND record->>'sig' = %s",
            (found.id, current.state[1]),
        )
        _line(context, f"record_stored_again id={found.id} version={found.version}")
    await _store(context, conn, found)
    return True


def _listed(owner: str, answer: Mapping[str, object]) -> tuple[dict[str, int], frozenset[str]]:
    """The versions of the listed records by ID, and the IDs of those the list marks as primary."""
    found: dict[str, int] = {}
    primary: set[str] = set()
    for item in wire.array(answer.get("subscriptions"), "subscriptions"):
        data = wire.obj(item, "subscriptions")
        if wire.uuid_text(data.get("owner_id"), "subscriptions") != owner:
            raise wire.ResponseInvalid("subscriptions")
        record_id = wire.uuid_text(data.get("id"), "subscriptions")
        found[record_id] = wire.seq(data.get("version"), "subscriptions", 1)
        if data.get("primary") is True:
            primary.add(record_id)
    return found, frozenset(primary)


def _signatures(answer: Mapping[str, object]) -> dict[str, str]:
    """The signatures the list names, by record ID; an older hub names none. Without one, or with one out of form, the
    version alone tells a change, as before."""
    rows = wire.array(answer.get("subscriptions"), "subscriptions")
    return {
        str(row["id"]): row["sig"] for row in rows if isinstance(row, Mapping) and isinstance(row.get("sig"), str)
    }


def noticed(context: Any, owner: str) -> None:
    """The hub noticed a change of the owner's records: the next list of each program reads every record it names once
    (`cache.owed`), whatever version this device holds, but for those the list proves to be held (`_current`)."""
    cache.owed(context).update({(owner, entry.kind): owner for entry in SUBSCRIPTIONS})


def _owed(context: Any, owner: str, kind: str, by_id: set[str]) -> set[str]:
    """The records of the owner's list, those read `by_id`, that a change notice still owes a read (`cache.owed`)."""
    due = cache.owed(context)
    if due.pop((owner, kind), None) is not None:
        due.update({(record_id, kind): owner for record_id in by_id})
    for key in [key for key, of in due.items() if of == owner and key[1] == kind and key[0] not in by_id]:
        del due[key]
    return {record_id for record_id, of in due if of == kind}


async def sync_owner(context: Any, owner: str, kind: str = KIND) -> bool:
    """Fetch what the owner's list names anew, purge what it no longer names (module docstring)."""
    return await sync_listed(context, owner, kind) is not None


async def _served(context: Any, owner: str, kind: str) -> bool:
    """The hub serves the second program's `kind`, by this device's state read now (module docstring). Otherwise the
    reason is logged and the owner noted in `cache.unread`: the empty list cleared the change notice."""
    from agent_runner.credentials import program_records  # noqa: PLC0415 - it imports this module

    reason = "kind_off"
    try:
        if program_records.api(await cache._sync(context).client.request("GET", STATE_TARGET)):
            return True
    except (HubRefusal, HubTransportError) as exc:
        reason = type(exc).__name__
    _line(context, f"list_unproven owner={owner} kind={kind} reason={reason}")
    cache.unread(context).add(owner)
    return False


def shared_rows(desired: Mapping[str, Any] | None, kind: str | None) -> list[Any] | None:
    """The rows of `subscriptions.shared` of the desired state but those of the programs other than `kind` (None: the
    first one): a row names its `kind` towards a runner that knows both, and one without it is the first program's. None
    when the desired state has no such list."""
    section = None if desired is None else desired.get("subscriptions")
    rows = section.get("shared") if isinstance(section, Mapping) else None
    if not isinstance(rows, list):
        return None
    wanted = kind or KIND
    return [row for row in rows if not isinstance(row, Mapping) or row.get("kind", KIND) == wanted]


async def held_at_hub(
    context: Any, owner: str, record_id: str, kind: str = KIND, *, primary: bool = False
) -> str | None:
    """None when the hub provably holds no record `record_id` of `owner` any more (module docstring); else why a pending
    renewal of it stays: `STORED`, the list names it, or `UNPROVEN`, no list was read. `FURTHER` for a renewal made of
    the owner's `primary` record that the list names as a further one."""
    found = await sync_listed(context, owner, kind, proof=True)
    if found is None:
        return UNPROVEN
    listed, marked = found
    if record_id not in listed:
        return None
    return FURTHER if primary and record_id not in marked else STORED


def _drop_refused(context: Any, owner: str, kind: str, listed: Mapping[str, int], by_id: set[str]) -> None:
    """Forget the refused answers for records read by ID that the owner's list no longer names, or names outside
    `by_id`: the primary one of the second program, which is read under its owner. Nobody asks by that ID again, so no
    answer would end the refusal, and it would say of every later login of the record that it is a former one
    (`quota.unopened`)."""
    for key, found in list(cache.refused(context).items()):
        if key == (found.id, kind) and found.id not in by_id and (found.owner == owner or found.id in listed):
            del cache.refused(context)[key]


def _outdated(held: Login | None, version: int, read: Login | None) -> bool:
    """The listed `version` of a record is not the login `held` here; a lower one is a record stored again, or a list
    older than this device's own write, which the fetch tells. An older hub names no signature; the login `read` as the
    owner's primary one tells that the record was stored again at the same version."""
    if held is None or held[1] != version:
        return True
    return read is not None and read[:2] == held[:2] and read[2] != held[2]


def _current(copy: Subscription | None, version: int, sig: str | None, *, primary: bool) -> bool:
    """The `copy` is exactly the login the list names, by its version and signature, and has its mark: a read of the
    record would bring nothing. Never without a signature."""
    return copy is not None and sig is not None and copy.state == (version, sig) and copy.primary == primary


async def _fetch_listed(context: Any, owner: str, record_id: str, kind: str) -> bool:
    """`fetch` of a listed record; a failure is logged and noted (`cache.read_failed`). Whatever a change notice owed
    is done with it (`cache.owed`), unless the read may succeed later. False when it failed."""
    read = True
    try:
        await fetch(context, record_id, kind)
    except Exception as exc:
        detail = f" code={exc.code}" if isinstance(exc, (HubRefusal, RecordRefused)) else ""
        _line(context, f"fetch_failed id={record_id} error={type(exc).__name__}{detail}")
        read = False
        if cache.read_failed(context, owner, exc):
            return read
    cache.owed(context).pop((record_id, kind), None)
    return read


async def _leave(context: Any, kind: str, gone: Sequence[str], asked: cache.Asked) -> list[str]:
    """The copies by their ID the owner's list, `asked` for then, no longer names are purged, but for those this device
    wrote since: they are maybe newer than the list and are answered, for `_ask_again`. A login that came under the
    owner meanwhile says nothing about the copy by the ID (`cache.wrote`)."""
    newer = []
    for record_id in gone:
        if cache.wrote_after(context, cache.by_id(record_id), kind, asked):
            newer.append(record_id)
        else:
            await purge(context, record_id, kind)
    return newer


Copies = tuple[dict[str, Subscription], tuple[int, dict[str, Any]] | None]
"""The cached records of an owner's kind: those by their ID, and the one under the owner."""


async def _copies(context: Any, owner: str, kind: str) -> Copies:
    async with session(context.pool) as conn:
        found = {found.id: found for found in await cached_of(conn, owner, kind)}
        return found, await cache.cached(conn, owner, kind)


async def _cut_list(context: Any, owner: str, kind: str, listed: Mapping[str, int], asked: cache.Asked) -> None:
    """What the owner's list, `asked` for then, no longer names leaves without another read of the hub: bringing this
    device up to the list was cut short, by a cancelled read for example. A copy that is maybe newer than the list
    stays. A failure is logged: the caller raises what cut it short."""
    try:
        copies, under = await _copies(context, owner, kind)
        await _leave(context, kind, sorted(set(copies) - set(listed)), asked)
    except Exception as exc:
        _line(context, f"withdrawal_failed owner={owner} error={type(exc).__name__}")
        return
    record_id = None if under is None else str(under[1]["header"]["id"])
    if record_id is not None and record_id not in listed and not cache.wrote_after(context, owner, kind, asked):
        await _withdrawn(context, record_id, kind, [owner])


async def _ask_again(context: Any, owner: str, kind: str, newer: Sequence[str]) -> None:
    """Read each of `_leave`'s records itself, which purges it after a `404`. Only once every copy that is proven gone
    has left and every record the list names in another version was read, whose release may be withdrawn, because a read
    may take long. A copy that stays without an answer, also after a cancelled read, is asked
    for again with the next reconcile (`cache.unread`)."""
    for record_id in newer:
        read = False
        try:
            read = await _fetch_listed(context, owner, record_id, kind)
        finally:
            if not read:
                cache.unread(context).add(owner)


async def sync_listed(
    context: Any, owner: str, kind: str, *, proof: bool = False
) -> tuple[dict[str, int], frozenset[str]] | None:
    """`sync_owner`, and what the list named (`_listed`); None when no list was read, or an empty one of a kind the hub
    does not serve (`_served`), which is asked when the list would purge a record or is a `proof`."""
    first = kind == KIND
    query = f"{LIST_TARGET}?owner_id={owner}" + ("" if first else f"&kind={kind}")
    asked = cache.asking(context)
    try:
        answer = await cache._sync(context).client.request("GET", query)
        listed, primary = _listed(owner, answer)
        signed = _signatures(answer)
    except (HubRefusal, HubTransportError, wire.ResponseInvalid) as exc:
        _line(context, f"list_failed owner={owner} error={type(exc).__name__}")
        cache.read_failed(context, owner, exc)
        return None
    proven = first or bool(listed)
    order = cache.listed(context, owner, kind, listed, proven=proven)
    try:
        copies = await _copies(context, owner, kind)
        # an empty list of the second program's kind that would purge nothing, and that nobody asked for as a proof, is
        # no question to the hub: a read under way that stores a login asks for the proof itself (`cache.left_out`)
        if not proven and (proof or any(copies)):
            if not await _served(context, owner, kind):
                return None
            cache.proved(context, owner, kind, order)
            proven = True
            copies = await _copies(context, owner, kind)
        found = (listed, primary, signed)
        await _bring_up(context, owner, kind, found, asked, held_now=copies, first=first, proof=proof)
    except BaseException:  # also a cancelled read: the notice of the hub is cleared, so this device asks again
        cache.unread(context).add(owner)
        if proven:
            await cache.finished(_cut_list(context, owner, kind, listed, asked))
        raise
    return listed, primary


async def _bring_up(
    context: Any,
    owner: str,
    kind: str,
    found: tuple[dict[str, int], frozenset[str], dict[str, str]],
    asked: cache.Asked,
    *,
    held_now: Copies,
    first: bool,
    proof: bool,
) -> None:
    """Bring this device up to the owner's list (`found`, `asked` for then): `sync_owner` once the list counts.
    `held_now`: what it holds of the owner, read after the list came; nothing for an empty list nobody proved.
    `first`: the kind is the first program's."""
    (listed, primary, signed), (copies, under) = found, held_now
    held = {one.id: one.login for one in copies.values()}
    own = under if first else None
    read = None if own is None else (str(own[1]["header"]["id"]), own[0], cache.signature(own[1]))
    by_id = set(listed) if first else set(listed) - primary
    _drop_refused(context, owner, kind, listed, by_id)
    # a proof is asked for with every try of a pending renewal: what a notice owes stays for the next list
    owed: set[str] = set() if proof else _owed(context, owner, kind, by_id)
    first_held = None if under is None else str(under[1]["header"]["id"])
    newer = await _leave(context, kind, sorted(set(held) - set(listed)), asked)
    left = first_held if first_held not in listed else None  # the same login under its owner
    maybe_newer = cache.wrote_after(context, owner, kind, asked)  # then it was stored after the list was made, perhaps
    if left is not None and not maybe_newer:
        await _gone_at_owner(context, left, kind, owners=[owner])
    for record_id, version in sorted(listed.items()):
        if not first and record_id in primary:
            if record_id in held:
                await _delete(context, record_id, kind)  # no purge: the record exists, as the primary one
            continue
        # one whose last answer this device refused is asked for again, like an owner's primary record: the cached login
        # may be a former one of the same version, which an older hub's list does not tell. A proof only needs it and is
        # asked for with every try of a pending renewal, so it reads no record whose answer may be refused each time
        login, refused = held.get(record_id), (record_id, kind) in cache.refused(context)
        sig = signed.get(record_id)
        if not refused and _current(copies.get(record_id), version, sig, primary=record_id in primary):
            cache.owed(context).pop((record_id, kind), None)  # the list itself answers what a notice owes
            continue
        lower = login is not None and version < login[1]
        another = login is not None and sig not in (None, login[2])  # stored again at the same version
        due = refused or record_id in owed or another or _outdated(login, version, read)
        if (proof and (refused or lower)) or not due:
            continue
        if lower and own is not None and cache.stored_again(copies[record_id].record, own[1]):
            # the owner's copy is the record stored again, by the time it was signed: this one is the login before it.
            # Without that proof it stays, and `fetch` judges the lower version by the same rule
            await _delete(context, record_id, kind)  # no purge: the record exists
        await _fetch_listed(context, owner, record_id, kind)
    if left is not None and maybe_newer:  # only now, as `_ask_again`
        await _gone_at_owner(context, left, kind, owners=[owner], proven=False)
    if primary and not proof:  # a proof's caller reads the primary record itself (`read_primary`)
        await _primary_replaced(context, owner, kind, primary)
    await _ask_again(context, owner, kind, newer)


async def _primary_replaced(context: Any, owner: str, kind: str, primary: frozenset[str]) -> None:
    """The list marks another record as the owner's primary one of the kind than the one cached under the owner: the
    marked one takes its place whatever its version (module docstring, `sync_owner`). The owner's one is read again as
    well while the copy by its ID, which this list brought up to date, holds a later login of it (`_later`)."""
    async with session(context.pool) as conn:
        current = await cache.cached(conn, owner, kind)
        held = None if current is None else current[1]["header"].get("id")
        copy = None if held is None else await cached(conn, held, kind)
    if current is None or held is None:
        return
    if held not in primary or (copy is not None and _later(copy, *current)):
        await read_primary(context, owner, current[1])


def _later(copy: Subscription, version: int, record: Mapping[str, Any]) -> bool:
    """The `copy` by ID is another login of the same record than the one cached under its owner, and the hub may answer
    it for the owner too: a higher version, one stored again at the same version, or at a lower one
    (`cache.stored_again`). An older hub's list names no signature, so there only this comparison tells a login stored
    again at the same version from the former one."""
    if copy.state == state_of(version, record):
        return False
    return copy.version >= version or cache.stored_again(record, copy.record)


def newer(copy: Subscription, version: int, record: Mapping[str, Any]) -> bool:
    """The `copy` by ID is a newer login than the `record` of the same ID cached under its owner (`cache.later`)."""
    return cache.later({**copy.record["header"], "version": copy.version}, {**record["header"], "version": version})


def one_copy_each(
    owner: str, own: tuple[int, Mapping[str, Any]] | None, copies: Sequence[Subscription]
) -> dict[str, Subscription]:
    """The one login of each record of `owner` that is judged and measured, by ID: of the record cached under the owner
    (`own`) and the `copies` by ID. One both caches hold is taken from the owner's one, whatever the versions, since the
    copy may be the login before it, also at a higher version. Not when the copy is newer (`newer`) and no longer marked
    as the primary one: the owner chose its use meanwhile, and it is a further one now."""
    found = {item.id: item for item in copies}
    if own is not None:
        version, record = own
        record_id = str(record["header"]["id"])
        copy = found.get(record_id)
        if copy is None or copy.primary or not newer(copy, int(version), record):
            found[record_id] = Subscription(record_id, owner, True, int(version), record)
    return found


async def read_primary(context: Any, owner: str, former: Mapping[str, Any]) -> bool:
    """The owner's primary record of the kind of `former` read anew, now that the list or the copy by its ID proved that
    `former` is it no more; False when it was not read: the owner is read again with the next reconcile."""
    header = former["header"]
    try:
        await cache.fetch(context, owner, header["kind"])
    except Exception as exc:
        _line(context, f"primary_fetch_failed owner={owner} id={header['id']} error={type(exc).__name__}")
        cache.read_failed(context, owner, exc)
        return False
    return True


async def _open(context: Any, found: Subscription) -> dict[str, Any]:
    try:
        header, author = await verify(context, found.id, found.owner, found.record, found.kind)
    except RecordRefused:
        raise CredentialUnavailable("invalid") from None
    key = await cache._key(context, found.owner, cast(int, header["epoch"]))
    try:
        body = parse_json(credential_format.open_credential(key, dict(found.record), author))
    except CryptoError:
        raise CredentialUnavailable("invalid") from None
    if not isinstance(body, dict):
        raise CredentialUnavailable("invalid")
    return body


@asynccontextmanager
async def opened(context: Any, found: Subscription, *, serving: bool = False) -> AsyncIterator[dict[str, Any]]:
    """The decrypted body of a record for the duration of the block (`CredentialUnavailable`). `serving`: a session or a
    release is about to rest on it, so it is `invalid` when this device holds it no more or knows a newer login of the
    record by the time it is open (`cache.serves`): another read may have brought a deletion or a withdrawal
    meanwhile."""
    body = await _open(context, found)
    try:
        if serving:
            async with session(context.pool) as conn:
                if not await cache.serves(conn, found.record):
                    raise CredentialUnavailable("invalid")
        yield body
    finally:
        body.clear()


async def seal(
    context: Any,
    owner: str,
    record_id: str,
    replaced: State,
    body: Mapping[str, object],
    *,
    kind: str = KIND,
) -> dict[str, Any]:
    """`body` sealed as the version after `replaced` under the newest `CK` epoch this device holds (author this
    device)."""
    version, sig = replaced
    return await cache.seal(context, owner, kind, record_id, version=version, body=body, over=sig)


async def put_sealed(
    context: Any,
    owner: str,
    record_id: str,
    version: int,
    record: Mapping[str, Any],
    *,
    sig: str | None,
    kind: str = KIND,
    request_id: str | None = None,
    sealed: Mapping[str, object] | None = None,
    renewed: bool = False,
    words: Mapping[str, Any] | None = None,
    delays: Sequence[float] = (),
    sleep: Sleep | None = None,
) -> int | None:
    """Write `record`, sealed as version `version + 1`, and cache it: the stored version, None after a
    `version_conflict`; any other refusal is `CredentialUnavailable("refused", code)`, transport errors propagate.
    `sig`: the signature of the record it replaces, None for a new one (`cache.send_expecting`). `sealed`: the address
    fields of a login (`addresses.sealed`). `renewed`: the login a renewal brought (`cache.send_expecting`). `words`:
    the sealed login whose words it keeps (`cache.checked`); None as well when a newer login or a reset overtook the
    sealed record."""
    out: dict[str, Any] = {
        "owner_id": owner,
        "record": dict(record),
        "expected_version": version,
        **(sealed or {}),
    }
    if request_id is not None:
        out["request_id"] = request_id
    send = cache.checked(
        context, functools.partial(cache._sync(context).client.request, "PUT", _target(record_id)), record, sig, words
    )
    write = functools.partial(addresses.write, send, owner=owner)
    call = functools.partial(cache.send_expecting, write, out, sig, renewed=renewed)
    # the write and its caching under the record's lock, as a fetch: the answer of an earlier read never replaces it
    async with cache.storing(context, own=True) as held, cache._record_lock(context, record_id, kind):
        before = await cache.before_write(context, record, held)
        try:
            answer = await cache._transient(context, call, delays, sleep, "write")
        except cache._Overtaken:
            return None
        except HubRefusal as refusal:
            if refusal.code == "version_conflict":
                held.clear()  # the hub stored nothing: a login stored again meanwhile stays (`recall`)
                return None
            raise CredentialUnavailable("refused", refusal.code) from None
        stored = answer.get("version")
        if not isinstance(stored, int) or isinstance(stored, bool) or stored < 1:
            raise CredentialUnavailable("refused", "response_invalid")
        async with session(context.pool) as conn, conn.transaction():
            if await cache._stands_in(context, conn, owner, kind, record, before=before):
                await _store(context, conn, Subscription(record_id, owner, False, stored, record))
                cache.learnt(context, record)
            else:  # a renewal that waited for its write since before a reset
                _line(context, f"former_not_cached id={record_id} version={stored}")
    _line(context, f"stored owner={owner} id={record_id} version={stored}")
    return stored


async def _put(
    context: Any,
    owner: str,
    record_id: str,
    replaced: State,
    body: Mapping[str, object],
    *,
    request_id: str | None,
    kind: str = KIND,
    login: bool = False,
    renewed: bool = False,
    words: Mapping[str, Any] | None = None,
    delays: Sequence[float] = (),
    sleep: Sleep | None = None,
) -> int | None:
    """Seal `body` as the version after `replaced` (`NO_RECORD`: a new record) under the newest epoch and write it over
    that record alone, a `login` with its address sealed beside it (`addresses.sealed`); None after a
    `version_conflict`."""
    version, sig = replaced
    record = await seal(context, owner, record_id, replaced, body, kind=kind)
    sealed = await addresses.sealed(context, record, str(body["email"]), body) if login else None
    return await put_sealed(
        context,
        owner,
        record_id,
        version,
        record,
        sig=sig,
        kind=kind,
        request_id=request_id,
        sealed=sealed,
        renewed=renewed,
        words=words,
        delays=delays,
        sleep=sleep,
    )


async def new_fields(context: Any, owner: str, kind: str) -> dict[str, object]:
    """What the login of a new record seals besides the login itself: an organization's subscription of the first
    program serves that organization alone (ADR-1882, amendment of 2026-12-27), named in the body, since a runner from
    before that change refuses a record without a use. The hub mirrors it. Every runner opens an organization's record
    of the second program without one, and a person's new record serves nobody else."""
    if kind != KIND:
        return {}
    book = book_for(context)
    async with session(context.pool) as conn:
        await book.ensure_loaded(conn)
    return {"use": {"pool": False, "orgs": [owner]}} if owner in book.acting_orgs() else {}


def check_started(started: State | None, current: State) -> None:
    """Refuse a login that began with the record `started` when `current` is another one (`NO_RECORD`: gone): its owner
    logged it out, deleted it, also when a new one took its ID and version, or changed it meanwhile. None: a login a
    person asked for, which replaces it."""
    if started is not None and started != current:
        raise CredentialUnavailable("refused", "version_conflict")


async def _kept(
    context: Any,
    current: Subscription,
    fields: Mapping[str, object],
    *,
    manual: bool,
    same_account: bool,
    first: cache.ReadFirst,
) -> dict[str, object]:
    """What a login or an edit with `fields` keeps of the stored record `current` (`kept_fields`). The hub may answer a
    former login this device took, because only the owner's copy or one that left knows the newer one (`_behind`): a
    login a person asked for (`manual`) then keeps the words of the newer one as at the primary record
    (`program_records._previous`), those of a new record without one, and every other login is refused. `first` keeps
    which login they are of."""
    from agent_runner.credentials import program_records  # noqa: PLC0415 - it imports this module

    login, kind = "token" in fields, current.kind
    if login and await _behind(context, current):
        if not manual:
            raise RecordRefused("version_conflict")
        try:
            words = await program_records._previous(
                context, current.owner, kind, current.record, former=True, primary=current.primary, first=first
            )
        except CredentialUnavailable:
            first.words = None
            return await new_fields(context, current.owner, kind)
        try:
            return kept_fields(kind, words, fields)
        finally:
            words.clear()
    first.words = current.record
    async with opened(context, current) as previous:
        if same_account:
            check_account(previous, fields)
        kept = kept_fields(kind, previous, fields)
        if not login and "email" in previous:
            kept["email"] = previous["email"]
        return kept


async def store_login(
    context: Any,
    owner: str,
    record_id: str,
    fields: Mapping[str, object],
    request_id: str | None,
    *,
    kind: str = KIND,
    same_account: bool = False,
    started: State | None = None,
    delays: Sequence[float] = (),
    sleep: Sleep | None = None,
) -> int:
    """Write the login of a further subscription (module docstring); the stored version. Without `request_id` the
    platform's own login of the measuring device (`login.unattended`). With `same_account` never one of another account
    than the record holds or held at the time of the write (`check_account`). With `started`, the record the login began
    with, only while it is still that one (`check_started`). Every write replaces only the record that was read for it.
    `fields` without a token are no login: they change a stored record and create none (0).

    The hub may answer a former version of the owner's primary record, which this device refuses. A login a person asked
    for goes over it all the same, on the endpoint of the primary record (`refused primary`): this device verified that
    it is that record. Every other login, and one of a further record, stays refused (`RecordRefused`). What a login
    over a former version it did not refuse keeps: `_kept`."""
    login = "token" in fields
    manual = request_id is not None and not same_account and started is None
    for _attempt in range(cache.PUT_ATTEMPTS):
        try:
            current = await cache._transient(context, lambda: fetch(context, record_id, kind), delays, sleep, "read")
        except RecordRefused as former:
            if not manual or former.primary_of != owner:
                raise
            raise CredentialUnavailable("refused", "primary") from None
        first = cache.ReadFirst()
        kept: dict[str, object] = {}
        replaced = NO_RECORD if current is None else current.state
        if current is not None and (current.primary or current.owner != owner):
            raise CredentialUnavailable("refused", "primary" if current.primary else "owner")
        check_started(started, replaced)
        if current is not None:
            kept = await _kept(context, current, fields, manual=manual, same_account=same_account, first=first)
        elif not login:
            return 0
        else:
            kept = await new_fields(context, owner, kind)
        body = {**kept, **fields}
        try:
            if login:
                body = await addresses.named(context, kind, body)
            stored = await _put(
                context,
                owner,
                record_id,
                replaced,
                body,
                request_id=request_id,
                kind=kind,
                login=login,
                words=first.words,
                delays=delays,
                sleep=sleep,
            )
        finally:
            body.clear()
        if stored is not None:
            return stored
    raise CredentialUnavailable("refused", "version_conflict")


async def reseal(context: Any, found: Subscription) -> bool:
    """Seal a further subscription under the newest epoch this device holds (module docstring); True when written."""
    newest = await cache.newest_epoch(context, found.owner)
    if found.primary or newest is None or found.epoch >= newest:
        return False
    try:
        async with opened(context, found) as body:
            stored = await _put(
                context, found.owner, found.id, found.state, body, request_id=None, kind=found.kind, words=found.record
            )
    except (CredentialUnavailable, HubRefusal, HubTransportError) as exc:
        reason = exc.reason if isinstance(exc, CredentialUnavailable) else type(exc).__name__
        _line(context, f"reseal_failed id={found.id} reason={reason}")
        return False
    if stored is None:
        return False
    _line(context, f"resealed id={found.id} epoch={newest}")
    return True
