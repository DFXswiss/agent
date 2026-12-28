"""The subscriptions of the second agent program by record ID (ADR-1882 as amended on 2026-12-24 and 2026-12-27).

An organization and a person alike hold several `openai_subscription` records, each an equal one. This device keeps
every one by its ID in `runner.subscription_cache` (`subscriptions.py`), as the first program's subscriptions. One of
them is the record the endpoints without an ID mean (`own_order`), "the unnamed one" below. No record takes the place of
another, and a caller that names a record ID gets exactly that record:

- `opened(context, org, kind, record_id)`: `(header, body)` of exactly the record `record_id` of the organization, for
  one use. A cached record is opened from the cache; else the unnamed one
  when it is that record (fetched when none is cached, from a hub of every level); else the record is read by its ID
  once, unless this device already knows it as another owner's. At most two reads of the hub, none repeated. Anything
  else is `CredentialUnavailable`: `missing` when the organization holds no record and the hub does not know the ID,
  else the reason why it does not open - `invalid` also when the hub refuses a read or cannot be reached, so an order is
  refused `unreadable` and the hub decides again. Never another record.
- `person(context, owner, record_id)`: the opened body of a person's record another person's session may be
  ordered on, from the cache or read once by its ID; the caller checks the release and the sealed use
  (`model.ordered`, `relay.resolver`). Never one of another owner than `owner`.
- `held(conn, owner, kind, record_id)`: this device caches that record for that owner - a local read only.
- `sync(context, owner, desired)`: the owner's records follow the hub's list (`subscriptions.sync_owner`) on its change
  notice; nothing towards a hub that does not list them (`API` for an organization, `PERSONAL_API` for a person).
- `reread(context, owner, desired)`: what a change notice of an owner re-reads (the hint `credentials` and the reconcile
  step `credentials`). The hub keeps one notice per owner and kind, which the list clears. A list that failed, or a hub
  whose level this device does not know yet (`desired` None), leaves the notice, and the next reconcile reads it again -
  as the first program's list. A hub below `API` lists no records of the kind: there the unnamed one is read.
  For a person the list comes first as well; a list that failed, or one not asked because this device has no state of
  the hub yet, notes the owner for the next round (`cache.unread`), since the read of the unnamed one clears the same
  notice.
  A record whose own read fails after the list cleared the notice is read again as well: this device remembers the
  owner (`cache.unread`) until a round read everything.
- `reread_regularly(context, org)`: the same list without a notice, on every device that holds the organization's key
  (`holding`) and does not renew its records (`quota.program_renewal`): it heals a change whose notice was cleared
  before the device read it. The list clears the notice, and only up to its own time.
- `store_login(...)`: the login of one record - by its ID, without one the unnamed one.
  Without a request it is the platform's own login on the device that renews the owner's records (`login.unattended`),
  written as that device writes a renewal.
  Both writers behind it store no login without its account's address (`addresses`, ADR-1892 section 6e).
  An organization's and a person's record keep their owner's words alike (`kept.kept_fields`), also when the
  request names neither the record nor its words, as an older client's.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from typing import Any, cast

from psycopg import AsyncConnection

from agent_runner.credentials import cache, identities, own_order, subscriptions
from agent_runner.credentials.cache import CredentialUnavailable, RecordRefused, Sleep
from agent_runner.crypto.log.wraps import CRED
from agent_runner.orgs.book import book_for
from agent_runner.orgs.db import session
from agent_runner.orgs.keys import newest_held
from agent_runner.sync.http import HubRefusal, HubTransportError

KIND = subscriptions.PROGRAM_KIND
API = 9
"""`subscriptions.api` from which the hub lists an organization's records of the second program by ID, answers and takes
each by its ID and keeps the need of each (`agent_hub.subscriptions.device_state.API`)."""
PERSONAL_API = 11
"""`subscriptions.api` from which a person may hold several records of the second program at the hub, listed by ID."""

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
    """The owner's records as the hub lists them (module docstring); False when nothing was read."""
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
    if api(desired):
        await sync(context, owner, desired)
        return
    await cache.refresh_owner(context, owner, cache.ORG_KINDS)


async def reread_regularly(context: Any, org: str) -> None:
    """The records of an organization of `holding` without a notice, from a hub of `API` (module docstring)."""
    await subscriptions.sync_owner(context, org, KIND)


def _id(record: Mapping[str, Any]) -> object:
    header = record.get("header")
    return header.get("id") if isinstance(header, Mapping) else None


async def held(conn: AsyncConnection[Any], owner: str, kind: str, record_id: str) -> bool:
    """This device caches the record `record_id` of `kind` for `owner`."""
    if kind in own_order.KINDS:
        found = await subscriptions.cached(conn, record_id, kind)
        return found is not None and found.owner == owner
    single = await cache.cached(conn, owner, kind)
    return single is not None and _id(single[1]) == record_id


async def _known_elsewhere(conn: AsyncConnection[Any], org: str, kind: str, record_id: str) -> bool:
    """This device caches the record for another owner."""
    found = await subscriptions.cached(conn, record_id, kind)
    return found is not None and found.owner != org


async def _unnamed(context: Any, org: str, kind: str, record_id: str) -> Opened | None:
    """The record the form without an ID gives for the organization when it is `record_id`, None when it is another
    one."""
    async with cache.opened_header(context, org, kind) as (header, body):
        return (header, dict(body)) if header.get("id") == record_id else None


async def _by_id(context: Any, found: subscriptions.Subscription) -> Opened:
    async with subscriptions.opened(context, found) as body:
        return cast(dict[str, Any], found.record["header"]), dict(body)


async def person(context: Any, owner: str, record_id: str) -> tuple[int, dict[str, Any]]:
    """`(version, body)` of the record `record_id` of the person `owner` (module docstring); else
    `CredentialUnavailable`: `missing` when the hub does not know it or it is another owner's, `invalid` when it does
    not open or the hub gave none."""
    async with session(context.pool) as conn:
        found = await subscriptions.cached(conn, record_id, KIND)
    if found is None:
        try:
            found = await subscriptions.fetch(context, record_id, KIND)
        except (RecordRefused, HubRefusal, HubTransportError):
            raise CredentialUnavailable("invalid") from None
    if found is None or found.owner != owner:
        raise CredentialUnavailable("missing")
    async with subscriptions.opened(context, found) as body:
        return found.version, dict(body)


async def _open(context: Any, org: str, kind: str, record_id: str) -> Opened:
    async with session(context.pool) as conn:
        cached = await subscriptions.cached(conn, record_id, kind)
    if cached is not None and cached.owner == org:
        return await _by_id(context, cached)
    failed = CredentialUnavailable("invalid")
    try:
        try:
            unnamed = await _unnamed(context, org, kind, record_id)
        except CredentialUnavailable as exc:
            failed, unnamed = exc, None
        if unnamed is not None:
            return unnamed
        async with session(context.pool) as conn:
            if await _known_elsewhere(conn, org, kind, record_id):
                raise failed
        found = await subscriptions.fetch(context, record_id, kind)
        if found is None or found.owner != org:
            raise failed
    finally:  # no cycle with its traceback, also when a later read gives the record (`GitHubClient._ask`)
        del failed
    return await _by_id(context, found)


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


async def _store_unnamed(
    context: Any,
    owner: str,
    record_id: str | None,
    fields: Mapping[str, object],
    *,
    request_id: str | None,
    same_account: bool,
    delays: Sequence[float],
    sleep: Sleep | None,
) -> int:
    """The login of the record the form without an ID means for the owner (`subscriptions.login_slot`); with
    `record_id` only while it is that one, and with `same_account` only over one of the same account
    (`subscriptions.check_account`)."""

    async def slot() -> tuple[int, str, Mapping[str, object]]:
        version, current, body = await subscriptions.login_slot(context, owner, KIND, fields, same_account=same_account)
        if record_id is not None and current != record_id:
            raise CredentialUnavailable("refused", "not_found")
        return version, current, body

    if request_id is not None:
        return await cache.put(context, owner, KIND, fields, request_id, delays=delays, sleep=sleep, slot=slot)
    for _attempt in range(cache.PUT_ATTEMPTS):
        version, current, body = await slot()
        sealed = await cache.seal(context, owner, KIND, current, version=version, body=body)
        stored = await cache.put_renewal(context, owner, KIND, sealed, version)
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
    same_account: bool = False,
    delays: Sequence[float] = (),
    sleep: Sleep | None = None,
) -> int:
    """Store a login as the owner's record `record_id`; without an ID as the unnamed one (module docstring). The stored
    version. `name`, `note`, `use`, `mailbox` and - for the same account - the address of the record stay unless
    `fields` names them; a current record that does not open here is not replaced (`CredentialUnavailable`). With
    `same_account` a login of another account than the record's former one is refused
    (`subscriptions.OTHER_ACCOUNT`)."""
    how: dict[str, Any] = {"same_account": same_account, "delays": delays, "sleep": sleep}
    if record_id is not None:
        try:
            return await subscriptions.store_login(context, owner, record_id, fields, request_id, kind=KIND, **how)
        except CredentialUnavailable as unavailable:
            if unavailable.code != subscriptions.UNNAMED:
                raise
    return await _store_unnamed(context, owner, record_id, fields, request_id=request_id, **how)
