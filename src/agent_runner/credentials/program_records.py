"""The subscriptions of the second agent program by record ID (ADR-1882 as amended on 2026-12-24 and 2026-12-27).

An organization and a person alike hold at most one primary `openai_subscription` record and further ones. This device
keeps the primary one where it always was, in `runner.credential_cache` under the organization and the kind (`cache.py`;
it is unique there), and every further one by its ID in `runner.subscription_cache` (`subscriptions.py`), as the first
program's further subscriptions. No record takes the place of another, and a caller that names a record ID gets exactly
that record:

- `opened(context, org, kind, record_id)`: `(header, body)` of exactly the record `record_id` of the organization, for
  one use, whichever of the two places holds it. A cached further record is opened from the cache; else the primary one
  when it is that record (fetched when none is cached); else the record is read by its ID once, unless this device
  already knows it as another owner's. At most three reads of the hub, none repeated. Anything else is
  `CredentialUnavailable`: `missing` when the organization holds no primary record and the hub does not know the ID,
  else the reason why it does not open - `invalid` also when the hub refuses a read or cannot be reached, so an order is
  refused `unreadable` and the hub decides again. Never another record.
- `person(context, owner, record_id)`: the opened body of a person's further record another person's session may be
  ordered on, from the cache or read once by its ID, never a login this device knows a newer one of
  (`subscriptions.present`); the caller checks the release and the sealed use
  (`model.ordered`, `relay.resolver`). Never a primary record, never one of another owner than `owner`.
- `held(conn, owner, kind, record_id)`: this device caches that record for that owner - a local read only.
- `sync(context, owner, desired)`: the owner's further records follow the hub's list (`subscriptions.sync_owner`) on its
  change notice; nothing towards a hub that does not list them (`API` for an organization, `PERSONAL_API` for a
  person).
- `reread(context, owner, desired)`: what a change notice of an owner re-reads (the hint `credentials` and the reconcile
  step `credentials`). The hub keeps one notice per owner and kind, and both the list of the further records and the
  read of the primary one clear it. So the list comes first, and the primary record is read only once the list was: a
  list that failed, or a hub whose level this device does not know yet (`desired` None), leaves the notice, and the next
  reconcile reads both again - as the first program's list, the only read that clears its notice for an organization.
  For a person the list comes first too; a list that failed, or one not asked because this device has no state of the
  hub yet, notes the owner for the next round (`cache.unread`), since the read of the primary record clears the same
  notice.
  A record whose own read fails after the list cleared the notice is read again as well: this device remembers the
  owner (`cache.unread`) until a round read everything. The notice itself makes the lists read every record once
  (`subscriptions.noticed`, which its two callers mark); a round for an owner of `cache.unread` reads only what is left.
- `reread_regularly(context, org)`: the same list without a notice, on every device that holds the organization's key
  (`holding`) and does not renew its records (`quota.program_renewal`): it heals a change whose notice was cleared
  before the device read it. The primary record is read only when the list names another ID or version of it than this
  device caches, or one of the two has none. The list alone clears the notice, and only up to its own time.
- `store_login(...)`: the login of one record - by ID a further one or the primary one, without an ID the primary one.
  Without a request it is the platform's own login on the device that renews the owner's records (`login.unattended`),
  written as that device writes a renewal, and only over the version it began with (`subscriptions.check_started`);
  with `kind` a record of the first program is stored the same way, its primary one too.
  Every login is stored with its account's address (`addresses`, ADR-1892 section 6e), by which the hub tells the
  platform's own one from a renewal.
  An organization's and a person's record keep their owner's words alike (`subscriptions.kept_fields`), also when the
  request names neither the record nor its words, as an older client's. The first name or note of a primary record
  seals its owner's permission for the own sessions with it (`subscriptions.own_permission`).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from typing import Any, cast

from psycopg import AsyncConnection

from agent_runner.credentials import addresses, cache, identities, subscriptions
from agent_runner.credentials.cache import CredentialUnavailable, RecordRefused, Sleep
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.wraps import CRED
from agent_runner.orgs.book import book_for
from agent_runner.orgs.db import session
from agent_runner.orgs.keys import newest_held
from agent_runner.quota import program_account
from agent_runner.sync.http import HubRefusal, HubTransportError

KIND = subscriptions.PROGRAM_KIND
API = 9
"""`subscriptions.api` from which the hub lists an organization's records of the second program by ID, answers and takes
each by its ID and keeps the need of each (`agent_hub.subscriptions.device_state.API`)."""
PERSONAL_API = 11
"""`subscriptions.api` from which a person may hold further records of the second program at the hub."""

Opened = tuple[dict[str, Any], dict[str, Any]]


def api(desired: Mapping[str, Any] | None, level: int = API) -> bool:
    """The hub announces `subscriptions.api >= level` in its device state."""
    found = None if desired is None else desired.get("subscriptions")
    version = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(version, int) and not isinstance(version, bool) and version >= level


async def is_org(context: Any, owner: str) -> bool:
    """`owner` is an organization this device acts in, by its verified logs."""
    book = book_for(context)
    async with session(context.pool) as conn:
        await book.ensure_loaded(conn)
    return owner in book.acting_orgs()


async def holding(context: Any) -> list[str]:
    """The organizations this device acts in whose credential key it holds itself (`orgs.keys.newest_held`)."""
    book = book_for(context)
    async with session(context.pool) as conn:
        await book.ensure_loaded(conn)
        held = await newest_held(conn, CRED)
    return [org for org in book.acting_orgs() if org in held]


async def sync(context: Any, owner: str, desired: Mapping[str, Any] | None) -> bool:
    """The owner's further records as the hub lists them (module docstring); False when nothing was read."""
    if not api(desired) or not (api(desired, PERSONAL_API) or await is_org(context, owner)):
        return False
    return await subscriptions.sync_owner(context, owner, KIND)


async def reread(context: Any, owner: str, desired: Mapping[str, Any] | None) -> None:
    """Re-read every record of an owner whose change the hub noticed (module docstring)."""
    if desired is not None:
        cache.unread(context).discard(owner)  # a read of this round that fails notes the owner again
    org = await is_org(context, owner)
    if not org and desired is None:
        cache.unread(context).add(owner)  # the level of the hub is unknown: the list is asked with the next round
    elif not org and api(desired, PERSONAL_API):
        await sync(context, owner, desired)
    await identities.refresh(context, owner)
    await subscriptions.sync_owner(context, owner)
    if desired is None or not org:
        return
    if api(desired) and not await sync(context, owner, desired):
        return
    await cache.refresh_owner(context, owner, cache.ORG_KINDS)


async def reread_regularly(context: Any, org: str) -> None:
    """The records of an organization of `holding` without a notice, from a hub of `API` (module docstring)."""
    found = await subscriptions.sync_listed(context, org, KIND)
    if found is None:
        return
    versions, primary = found
    async with session(context.pool) as conn:
        kept = await cache.cached(conn, org, KIND)
    held = [] if kept is None else [(_id(kept[1]), kept[0])]
    if held != [(record_id, versions[record_id]) for record_id in sorted(primary)]:
        await cache.refresh_owner(context, org, cache.ORG_KINDS)


def _id(record: Mapping[str, Any]) -> object:
    header = record.get("header")
    return header.get("id") if isinstance(header, Mapping) else None


async def held(conn: AsyncConnection[Any], owner: str, kind: str, record_id: str) -> bool:
    """This device caches the record `record_id` of `kind` for `owner`, as its primary or as a further one."""
    primary = await cache.cached(conn, owner, kind)
    if primary is not None and _id(primary[1]) == record_id:
        return True
    if kind != KIND:
        return False
    further = await subscriptions.cached(conn, record_id, kind)
    return further is not None and further.owner == owner


async def _known_elsewhere(conn: AsyncConnection[Any], org: str, kind: str, record_id: str) -> bool:
    """This device caches the record for another owner."""
    further = await subscriptions.cached(conn, record_id, kind)
    if further is not None:
        return further.owner != org
    cur = await conn.execute(
        "SELECT 1 FROM runner.credential_cache WHERE kind = %s AND owner_id <> %s AND record->'header'->>'id' = %s",
        (kind, org, record_id),
    )
    return await cur.fetchone() is not None


async def _primary(context: Any, org: str, kind: str, record_id: str) -> Opened | None:
    """The organization's primary record when it is `record_id`, None when it is another one;
    `CredentialUnavailable("invalid")` for a login this device knows a newer one of (`cache.superseded`), whose release
    may be withdrawn."""
    async with cache.opened_copy(context, org, kind) as (record, body):
        if _id(record) != record_id:
            return None
        async with session(context.pool) as conn:
            if await cache.superseded(conn, record):
                raise CredentialUnavailable("invalid")
        return cast(dict[str, Any], record["header"]), dict(body)


async def _further(context: Any, found: subscriptions.Subscription) -> Opened:
    async with subscriptions.opened(context, found) as body:
        return cast(dict[str, Any], found.record["header"]), dict(body)


async def person(context: Any, owner: str, record_id: str) -> tuple[int, dict[str, Any]]:
    """`(version, body)` of the further record `record_id` of the person `owner` (module docstring); else
    `CredentialUnavailable`: `missing` when the hub does not know it or it is no such record, `invalid` when it does not
    open or the hub gave none."""
    try:
        found = await subscriptions.present(context, record_id, KIND)
    except (RecordRefused, HubRefusal, HubTransportError):
        raise CredentialUnavailable("invalid") from None
    if found is None or found.owner != owner or found.primary:
        raise CredentialUnavailable("missing")
    async with subscriptions.opened(context, found) as body:
        return found.version, dict(body)


async def _open(context: Any, org: str, kind: str, record_id: str) -> Opened:
    async with session(context.pool) as conn:
        cached = await subscriptions.cached(conn, record_id, kind)
        # a copy the organization's own one or a login that left is newer than gives way to the reads below
        behind = cached is not None and await cache.superseded(conn, cached.record)
    if cached is not None and cached.owner == org and not behind:
        return await _further(context, cached)
    failed = CredentialUnavailable("invalid")
    try:
        try:
            primary = await _primary(context, org, kind, record_id)
        except CredentialUnavailable as exc:
            failed, primary = exc, None
        if primary is not None:
            return primary
        async with session(context.pool) as conn:
            if await _known_elsewhere(conn, org, kind, record_id):
                raise failed
        found = await subscriptions.fetch(context, record_id, kind)
        if found is None or found.owner != org or await subscriptions._behind(context, found):
            raise failed
    finally:  # no cycle with its traceback, also when a later read gives the record (`GitHubClient._ask`)
        del failed
    if not found.primary:
        return await _further(context, found)
    # the primary one after all: the cached one is another record or an older state of it
    await cache.fetch(context, org, kind)
    primary = await _primary(context, org, kind, record_id)
    if primary is None:
        raise CredentialUnavailable("invalid")
    return primary


@asynccontextmanager
async def opened(context: Any, org: str, kind: str, record_id: str) -> AsyncIterator[Opened]:
    """`(header, body)` of exactly the organization's record `record_id` for the duration of the block (module
    docstring)."""
    try:
        header, body = await _open(context, org, kind, record_id)
    except (RecordRefused, HubRefusal, HubTransportError):  # a read of the hub that gave no record
        raise CredentialUnavailable("invalid") from None
    try:
        yield header, body
    finally:
        body.clear()


async def _present(conn: AsyncConnection[Any], owner: str, kind: str, record_id: str) -> Mapping[str, Any] | None:
    """The newest login of the owner's record `record_id` this device holds, under the owner or by the ID
    (`subscriptions.newer`); None without one. One this device knows a newer login of (`cache.superseded`) is none:
    only one of the two caches may have seen that one, and it may have left it again."""
    own, copy = await cache.cached(conn, owner, kind), await subscriptions.cached(conn, record_id, kind)
    if own is not None and (_id(own[1]) != record_id or await cache.superseded(conn, own[1])):
        own = None
    if copy is not None and (copy.owner != owner or await cache.superseded(conn, copy.record)):
        copy = None
    if own is None or (copy is not None and subscriptions.newer(copy, *own)):
        return None if copy is None else copy.record
    return own[1]


async def _previous(
    context: Any,
    owner: str,
    kind: str,
    record: Mapping[str, Any],
    *,
    former: bool,
    primary: bool,
    first: cache.ReadFirst,
) -> dict[str, Any]:
    """The opened body whose words a login over the hub's `record` keeps. A `former` one (`cache.replaceable`) is no
    word of the owner any more: a login that kept its words would sign a release its owner withdrew anew. So the words
    come from the login of the same record this device holds (`_present`), and none are kept without one
    (`CredentialUnavailable`). The former one may be the owner's last word all the same, signed by a slower clock, so
    only the use both logins name is kept. Below the version of the login this device holds no release is kept at all,
    only the permission for the owner's own sessions both name (`cache.own_use`). Where only one of the two names no
    use, that one says what it allows without it as the owner's `primary` record or a further one (`cache.allowed`).
    `first` keeps which login the words are of."""
    if not former:
        first.words = record
        return await cache.open_record(context, owner, kind, record)
    async with session(context.pool) as conn:
        present = await _present(conn, owner, kind, str(_id(record)))
    if present is None:
        raise CredentialUnavailable("missing")
    first.words = present
    refused = await cache.open_record(context, owner, kind, record)
    named = "use" in refused  # a null use denies the own sessions, an absent one does not
    use = cache.allowed(owner, kind, refused, primary=primary)
    refused.clear()
    previous = await cache.open_record(context, owner, kind, present)
    if named or "use" in previous:
        both = cache.common_use(cache.allowed(owner, kind, previous, primary=primary), use)
        lower = record["header"]["version"] < present["header"]["version"]
        previous["use"] = cache.own_use(owner, both) if lower else both
    return previous


async def _store_primary(
    context: Any,
    owner: str,
    record_id: str | None,
    fields: Mapping[str, object],
    *,
    kind: str,
    request_id: str | None,
    same_account: bool,
    started: subscriptions.State | None,
    delays: Sequence[float],
    sleep: Sleep | None,
) -> int:
    """The login of an owner's primary record of `kind`; with `record_id` only while the primary record is that one,
    with `same_account` only over a record that opens and is of the same account (`subscriptions.check_account`), and
    with `started` only over that record (`subscriptions.check_started`)."""
    first = cache.ReadFirst()

    async def slot() -> tuple[int, str, str | None, Mapping[str, object]]:
        first.words = None
        kept: dict[str, object] = {}
        other = False
        record, former = await cache.replaceable(context, owner, kind)
        if former and same_account:
            raise CredentialUnavailable("invalid")  # whose login it is stays unknown
        if record is None:
            version, current, sig = 0, uuid7(), None
        else:
            version, current = int(record["header"]["version"]), str(record["header"]["id"])
            sig = cache.signature(record)
            try:
                previous = await _previous(context, owner, kind, record, former=former, primary=True, first=first)
            except CredentialUnavailable:
                if same_account:
                    raise CredentialUnavailable("invalid") from None
                # it does not verify or open here: the login replaces exactly this one, as before. A record that took
                # its place meanwhile has another signature, so the hub refuses the write and its words stay
            else:
                try:
                    kept = subscriptions.kept_fields(kind, previous, fields)
                    other = same_account and program_account.other_account(previous, fields)
                finally:
                    previous.clear()
        subscriptions.check_started(started, (version, sig))
        if other:
            raise CredentialUnavailable("refused", subscriptions.OTHER_ACCOUNT)
        if record_id is not None and current != record_id:  # also a new one at the version of `started`
            raise CredentialUnavailable("refused", "not_found")
        return version, current, sig, {**kept, **fields, **subscriptions.own_permission(owner, kept, fields)}

    if request_id is not None:
        return await cache.put(
            context, owner, kind, fields, request_id, delays=delays, sleep=sleep, slot=slot, first=first
        )
    for _attempt in range(cache.PUT_ATTEMPTS):
        version, current, sig, body = await slot()
        first.hold(version, current)
        body = await addresses.named(context, kind, body)
        record = await cache.seal(context, owner, kind, current, version=version, body=body, over=sig)
        sealed = await addresses.sealed(context, record, str(body["email"]), body)
        stored = await cache.put_renewal(
            context, owner, kind, record, version, sig=sig, sealed=sealed, words=first.words
        )
        if stored is not None:
            return stored
    raise CredentialUnavailable("refused", "version_conflict")


async def store_login(
    context: Any,
    owner: str,
    record_id: str | None,
    fields: Mapping[str, object],
    request_id: str | None,
    *,
    kind: str = KIND,
    same_account: bool = False,
    started: subscriptions.State | None = None,
    delays: Sequence[float] = (),
    sleep: Sleep | None = None,
) -> int:
    """Store a login as the owner's record `record_id` of `kind`, a further one or the primary one; without an ID as
    the primary one (module docstring). The stored version. `name`, `note`, `use`, `mailbox` and - for the same
    account - the address of the record stay unless `fields` names them. With `same_account` a login of another account
    than the record's former one is refused (`subscriptions.OTHER_ACCOUNT`), with `started` one of a record that is no
    longer the one the login began with (`subscriptions.check_started`)."""
    how: dict[str, Any] = {"kind": kind, "same_account": same_account, "started": started}
    how |= {"delays": delays, "sleep": sleep}
    if record_id is not None:
        try:
            return await subscriptions.store_login(context, owner, record_id, fields, request_id, **how)
        except CredentialUnavailable as unavailable:
            if unavailable.code != "primary":
                raise
    return await _store_primary(context, owner, record_id, fields, request_id=request_id, **how)
