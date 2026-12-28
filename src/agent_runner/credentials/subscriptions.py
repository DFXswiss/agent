"""Subscription records by ID on the device (KOR-69, ADR-090 sections 1 and 2; 03-api.md section 6.1
`/v1/device/subscriptions`; 04-crypto.md section 4.4; 02-data-model.md section 4 `subscription_cache`).

A subscription is one record of a user or an organization, named by its record ID, sealed in the owner's `cred`
scope like every record of the owner. Every record is an equal one: read, written, sealed again, measured and renewed by
its ID. The hub names one of them for the forms that name no ID (`own_order`, field `unnamed`).

- `fetch(context, id)`: `GET /v1/device/subscriptions/{id}` -> `{owner_id, primary, record}` (`primary`: the forms
  without an ID mean it, `own_order`), verified before it is cached: the header names the asked ID, the answer's owner
  and the kind, the author is the owner, the owner's agent or an eligible device (`cache.verify_record`), and no
  rollback (a version older than the cached one is `version_conflict`). `404` purges the cached row; a refused record is
  not cached, logged and audited (`runner.inbound_rejected`, source `credential`, target the record ID); other refusals
  and transport errors propagate.
- `sync_owner(context, owner)`: `GET /v1/device/subscriptions?owner_id=` lists the owner's records; records the list
  names in a newer version than cached are fetched, cached ones it no longer names are purged. The list is a hint only
  (IDs and versions); an entry of another owner or out of form makes the whole answer unusable. No list (a refusal, a
  transport error, a malformed answer) purges nothing (False). A list or a listed record that could not be read now is
  read again with the next reconcile (`cache.read_failed`). A record in the place of a deleted one is another ID, so it
  is fetched at any version, also when this device missed the `404` between them. That holds on every device, whether
  it may renew the login or not, and for every login, also one without a refresh token.
- `held_at_hub(context, owner, id)`: the proof a pending renewal needs before it goes (`quota.renewal`,
  `quota.program_renewal`). A refused write and a `404` by ID prove no deletion: the hub answers both also to a device
  that lost the owner's key, for a record it still holds. A list does: the hub gives it only to a device that may read
  the owner's records, and it names every one of them.
- The `credentials` hint and the reconcile step `credentials` call `sync_owner` for every changed owner, so a changed
  use or a new login of a shared subscription reaches the pool (`model.operator`).
- `opened(context, found)`: the decrypted body for one use (verified again); never written or logged.
- `store_login(context, owner, id, fields, request_id)`: the login of one subscription (ADR-090 section 2): the
  current record is read (`fetch`; none: version 0), its `name`, `note` and `use` are kept unless `fields` names them,
  the new body is sealed under the newest `CK` epoch this device holds (author this device) and stored with `PUT
  /v1/device/subscriptions/{id}` while answering `request_id` (none: the platform's own login on the device that
  measures the owner, `login.unattended`); a concurrent write (`version_conflict`) is retried up to
  `cache.PUT_ATTEMPTS` times. A new record of an organization names it as its use (`new_fields`). A record of the second
  program the forms without an ID mean is written through that form, which hubs of every level take (`UNNAMED`,
  `program_records.store_login`).
  A login is only written with its account's address (ADR-1892 section 6e, `addresses`): in the body's `email`, and in
  `address` and `addresses` of the same request; without one nothing is written.
- `login_slot(...)`: the same for a login without an ID, which `cache.put` writes: what the record keeps stays, and one
  that does not open is not replaced.
- `reseal(context, found)`: a subscription under an older epoch than the newest one this device holds is
  sealed again under it (same body, version + 1, without a request; ADR-090 section 1); a concurrent write leaves it
  for the next round.

**The second agent program (`PROGRAM_KIND`, ADR-1882 as amended on 2026-12-24 and 2026-12-27).** The
`openai_subscription` records of an organization and of a person are kept here by record ID as well, by the same steps:
every function takes the record `kind` (the first program's by default) and sees only rows of that kind, so no reader of
one program ever meets a record of the other. What differs:

- The form without an ID (`own_order`) reads and writes the record it means as well (`cache.py`), which hubs of every
  level answer. A cached record that became the one it means, or no longer is, stays cached (`own_order.point`,
  `release`).
- A purged row calls the listeners of `cache.subscribe` with its record ID, so the gateways withdraw a deleted record
  from the sessions that hold exactly it (a shared record of the first program is released by the pool as well,
  `model.operator`).
- An empty list proves nothing by itself: while its feature `multi_agent` is off, the hub answers one for this kind
  whatever it holds. So before an empty list purges or proves anything, this device reads its state from the hub, which
  names whether the kind is served (`_served`); otherwise it counts as no list.
- A new login keeps `name`, `note`, `use` and `mailbox`, and the address (`email`, or the one only the former token
  named) only while the account is the same one (`kept_fields`).
- For both programs alike, a login no person chose the account of is stored only over a record of the same account
  (`same_account`, `check_account`).

One record is read and written at the hub one after the other on this device (`cache._fetch_lock`, by record ID).

`CredentialUnavailable` reasons: `key_missing` (no `CK` epoch held), `invalid` (a record that does not verify or open),
`refused <code>` (the hub refused the write), `no_address` and `address_unread` (`addresses.named`: a login without its
account's address).
"""

from __future__ import annotations

import functools
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from typing import Any, cast

from psycopg import AsyncConnection

from agent_runner.credentials import addresses, cache, own_order
from agent_runner.credentials import kept as keeping
from agent_runner.credentials.cache import CredentialUnavailable, RecordRefused, Sleep
from agent_runner.crypto import credential as credential_format
from agent_runner.crypto.encoding import parse_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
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
BY_ID_API = 12
"""`subscriptions.api` from which the hub takes the readings, the renewals and the new seals of every record by its ID,
also of the one the forms without an ID mean (`every`)."""
UNNAMED = "unnamed"
"""`CredentialUnavailable("refused", UNNAMED)`: the record is written through the form without an ID (module
docstring)."""
STORED = "stored"
UNPROVEN = "unproven"


def every(desired: Mapping[str, Any] | None) -> bool:
    """The hub measures and renews every record by its ID (`subscriptions.api >= BY_ID_API` in its device state)."""
    found = None if desired is None else desired.get("subscriptions")
    version = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(version, int) and not isinstance(version, bool) and version >= BY_ID_API


async def login_slot(
    context: Any, owner: str, kind: str, fields: Mapping[str, object], *, same_account: bool = False
) -> tuple[int, str, Mapping[str, object]]:
    """The `slot` of `cache.put` for a login without a record ID: version and ID of the record the owner and the kind
    mean at the hub now, and `fields` with what that record keeps (`kept_fields`); `(0, new ID, fields)` without one.
    A record that does not verify or open here is not replaced: `CredentialUnavailable`, as `store_login` by its ID -
    its name, note, use and mailbox would be lost with nobody told. With `same_account` never over one of another
    account (`check_account`)."""
    try:
        record = await cache.fetch(context, owner, kind)
    except RecordRefused:
        raise CredentialUnavailable("invalid") from None
    if record is None:
        return 0, uuid7(), dict(fields)
    previous = await cache.open_record(context, owner, kind, record)
    try:
        if same_account:
            check_account(previous, fields)
        kept = keeping.kept_fields(previous, fields)
    finally:
        previous.clear()
    header = cast(Mapping[str, Any], record["header"])
    return int(header["version"]), str(header["id"]), {**kept, **fields}


OTHER_ACCOUNT = "other_account"


def check_account(previous: Mapping[str, object], fields: Mapping[str, object]) -> None:
    """`CredentialUnavailable("refused", OTHER_ACCOUNT)` for a login of another account than the record's former one
    (`program_account.other_account`), which no person chose."""
    if program_account.other_account(previous, fields):
        raise CredentialUnavailable("refused", OTHER_ACCOUNT)


@dataclass(frozen=True)
class Subscription:
    """A cached, verified subscription record (metadata; the body stays encrypted)."""

    id: str
    owner: str
    unnamed: bool
    """The hub names it for the form without an ID (`own_order`); no rank among the owner's records."""
    version: int
    record: Mapping[str, Any]

    @property
    def epoch(self) -> int:
        return int(cast(Mapping[str, Any], self.record["header"])["epoch"])

    @property
    def kind(self) -> str:
        return str(cast(Mapping[str, Any], self.record.get("header") or {}).get("kind", KIND))


OWN = "EXISTS (SELECT 1 FROM runner.own_order o WHERE o.id = subscription_cache.id)"
COLUMNS = f"id::text, owner_id::text, {OWN}, version, record"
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


async def stands(conn: AsyncConnection[Any], owner: str, record_id: str, version: int) -> bool:
    """The record `record_id` of `owner` is still cached at `version`: what was judged of that version is about the
    login the record holds."""
    cur = await conn.execute(
        "SELECT 1 FROM runner.subscription_cache WHERE id = %s AND owner_id = %s AND version = %s",
        (record_id, owner, version),
    )
    return await cur.fetchone() is not None


async def _follow(conn: AsyncConnection[Any], found: Subscription, *, own: bool) -> None:
    """What the hub says of a cached record: the form without an ID means it, or not."""
    if own:
        await own_order.point(conn, found.owner, found.kind, found.id)
    else:
        await own_order.release(conn, found.id)


async def _delete(context: Any, record_id: str, kind: str) -> Subscription | None:
    """Delete the cached record of `kind` and answer it, None when none was cached. No listener is called."""
    async with session(context.pool) as conn:
        cur = await conn.execute(
            f"DELETE FROM runner.subscription_cache WHERE id = %s AND {OF_KIND} RETURNING {COLUMNS}",
            (record_id, kind),
        )
        row = await cur.fetchone()
    return None if row is None else _row(row)


async def _purged(context: Any, gone: Subscription) -> None:
    """After a purge: the fact line, and the listeners with the record ID (module docstring)."""
    _line(context, f"purged id={gone.id}")
    await cache._purged(context, gone.owner, gone.kind, gone.id)


async def purge(context: Any, record_id: str, kind: str = KIND) -> bool:
    """Delete a cached record; True when one was cached."""
    gone = await _delete(context, record_id, kind)
    if gone is None:
        return False
    await _purged(context, gone)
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
    unnamed = answer.get("primary")
    try:
        owner = wire.uuid_text(answer.get("owner_id"), "subscription")
    except wire.ResponseInvalid:
        raise RecordRefused("header_invalid") from None
    if not isinstance(unnamed, bool):
        raise RecordRefused("header_invalid")
    return owner, unnamed, answer.get("record")


async def fetch(context: Any, record_id: str, kind: str = KIND) -> Subscription | None:
    """Fetch, verify and cache one record; None after a `404` (purged)."""
    gone: Subscription | None = None
    found: Subscription | None = None
    async with cache._fetch_lock(context, record_id, kind):
        try:
            answer = await cache._sync(context).client.request("GET", _target(record_id))
        except HubRefusal as refusal:
            if refusal.status != 404:
                raise
            gone = await _delete(context, record_id, kind)
        else:
            found, gone = await _fetched(context, record_id, kind, answer)
    if gone is not None:
        await _purged(context, gone)
    return found


async def fetch_named(context: Any, record_id: str) -> Subscription | None:
    """`fetch` of a record whose kind the caller does not know: the one its header names, of the registered ones; None
    after a `404` (the owner's next list drops it from the cache)."""
    async with AsyncExitStack() as locks:
        for entry in SUBSCRIPTIONS:
            await locks.enter_async_context(cache._fetch_lock(context, record_id, entry.kind))
        try:
            answer = await cache._sync(context).client.request("GET", _target(record_id))
        except HubRefusal as refusal:
            if refusal.status != 404:
                raise
            return None
        record = answer.get("record")
        header = record.get("header") if isinstance(record, Mapping) else None
        named = header.get("kind") if isinstance(header, Mapping) else None
        # a header of any other kind is refused with every registered one (`verify`)
        kind = next((entry.kind for entry in SUBSCRIPTIONS if entry.kind == named), SUBSCRIPTIONS[0].kind)
        found, gone = await _fetched(context, record_id, kind, answer)
    if gone is not None:
        await _purged(context, gone)
    return found


async def _fetched(
    context: Any, record_id: str, kind: str, answer: Mapping[str, object]
) -> tuple[Subscription, Subscription | None]:
    """Verify and cache a fetched record (`fetch`); `RecordRefused` (logged and audited) when it is refused. Also the
    copy it replaced when the record moved here from another owner: it is gone for that one."""
    try:
        owner, unnamed, record = _answer(answer)
        header, _key = await verify(context, record_id, owner, record, kind)
        found = Subscription(record_id, owner, unnamed, cast(int, header["version"]), cast(dict[str, Any], record))
        async with session(context.pool) as conn, conn.transaction():
            current = await cached(conn, record_id, kind)
            if current is not None and current.version > found.version:
                raise RecordRefused("version_conflict")
            await own_order.keep(conn, owner, record_id, found.version, found.record)
            await _follow(conn, found, own=unnamed)
    except RecordRefused as refused:
        _line(context, f"record_refused id={record_id} code={refused.code}")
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
    return found, current if current is not None and current.owner != owner else None


def _listed(owner: str, answer: Mapping[str, object]) -> tuple[dict[str, int], frozenset[str]]:
    """The versions of the listed records by ID, and the IDs of those the forms without an ID mean."""
    found: dict[str, int] = {}
    unnamed: set[str] = set()
    for item in wire.array(answer.get("subscriptions"), "subscriptions"):
        data = wire.obj(item, "subscriptions")
        if wire.uuid_text(data.get("owner_id"), "subscriptions") != owner:
            raise wire.ResponseInvalid("subscriptions")
        record_id = wire.uuid_text(data.get("id"), "subscriptions")
        found[record_id] = wire.seq(data.get("version"), "subscriptions", 1)
        if data.get("primary") is True:
            unnamed.add(record_id)
    return found, frozenset(unnamed)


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


async def held_at_hub(context: Any, owner: str, record_id: str, kind: str = KIND) -> str | None:
    """None when the hub provably holds no record `record_id` of `owner` any more (module docstring); else why a pending
    renewal of it stays: `STORED`, the list names it, or `UNPROVEN`, no list was read."""
    found = await sync_listed(context, owner, kind, proof=True)
    if found is None:
        return UNPROVEN
    return STORED if record_id in found[0] else None


async def sync_listed(
    context: Any, owner: str, kind: str, *, proof: bool = False
) -> tuple[dict[str, int], frozenset[str]] | None:
    """`sync_owner`, and what the list named (`_listed`); None when no list was read, or an empty one of a kind the hub
    does not serve (`_served`), which is asked when the list would purge a record or is a `proof`."""
    first = kind == KIND
    query = f"{LIST_TARGET}?owner_id={owner}" + ("" if first else f"&kind={kind}")
    try:
        answer = await cache._sync(context).client.request("GET", query)
        listed, unnamed = _listed(owner, answer)
    except (HubRefusal, HubTransportError, wire.ResponseInvalid) as exc:
        _line(context, f"list_failed owner={owner} error={type(exc).__name__}")
        cache.read_failed(context, owner, exc)
        return None
    async with session(context.pool) as conn:
        items = await cached_of(conn, owner, kind)
        for item in items:
            if item.id in listed and item.unnamed != (item.id in unnamed):
                await _follow(conn, item, own=item.id in unnamed)
        held = {item.id: item.version for item in items}
    if not first and not listed and (held or proof) and not await _served(context, owner, kind):
        return None
    for record_id in sorted(set(held) - set(listed)):
        await purge(context, record_id, kind)
    for record_id, version in sorted(listed.items()):
        if held.get(record_id, 0) >= version:
            continue
        try:
            await fetch(context, record_id, kind)
        except Exception as exc:
            detail = f" code={exc.code}" if isinstance(exc, (HubRefusal, RecordRefused)) else ""
            _line(context, f"fetch_failed id={record_id} error={type(exc).__name__}{detail}")
            cache.read_failed(context, owner, exc)
    return listed, unnamed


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
async def opened(context: Any, found: Subscription) -> AsyncIterator[dict[str, Any]]:
    """The decrypted body of a record for the duration of the block (`CredentialUnavailable`)."""
    body = await _open(context, found)
    try:
        yield body
    finally:
        body.clear()


async def seal(
    context: Any, owner: str, record_id: str, version: int, body: Mapping[str, object], *, kind: str = KIND
) -> dict[str, Any]:
    """`body` sealed as version `version + 1` under the newest `CK` epoch this device holds (author this device)."""
    return await cache.seal(context, owner, kind, record_id, version=version, body=body)


async def put_sealed(
    context: Any,
    owner: str,
    record_id: str,
    version: int,
    record: Mapping[str, Any],
    *,
    kind: str = KIND,
    request_id: str | None = None,
    sealed: Mapping[str, object] | None = None,
    delays: Sequence[float] = (),
    sleep: Sleep | None = None,
) -> int | None:
    """Write `record`, sealed as version `version + 1`, and cache it: the stored version, None after a
    `version_conflict`; any other refusal is `CredentialUnavailable("refused", code)`, transport errors propagate.
    `sealed`: the address fields of a login (`addresses.sealed`)."""
    out: dict[str, Any] = {
        "owner_id": owner,
        "record": dict(record),
        "expected_version": version,
        **(sealed or {}),
    }
    if request_id is not None:
        out["request_id"] = request_id
    send = functools.partial(cache._sync(context).client.request, "PUT", _target(record_id))
    call = functools.partial(addresses.write, send, out, owner)
    # the write and its caching under the record's lock, as a fetch: the answer of an earlier read never replaces it
    async with cache._fetch_lock(context, record_id, kind):
        try:
            answer = await cache._transient(context, call, delays, sleep, "write")
        except HubRefusal as refusal:
            if refusal.code == "version_conflict":
                return None
            raise CredentialUnavailable("refused", refusal.code) from None
        stored = answer.get("version")
        if not isinstance(stored, int) or isinstance(stored, bool) or stored < 1:
            raise CredentialUnavailable("refused", "response_invalid")
        async with session(context.pool) as conn:
            await own_order.keep(conn, owner, record_id, stored, record)
    _line(context, f"stored owner={owner} id={record_id} version={stored}")
    return stored


async def _put(
    context: Any,
    owner: str,
    record_id: str,
    version: int,
    body: Mapping[str, object],
    *,
    request_id: str | None,
    kind: str = KIND,
    login: bool = False,
    delays: Sequence[float] = (),
    sleep: Sleep | None = None,
) -> int | None:
    """Seal `body` as version `version + 1` under the newest epoch and write it, a `login` with its address sealed
    beside it (`addresses.sealed`); None after a `version_conflict`."""
    record = await seal(context, owner, record_id, version, body, kind=kind)
    sealed = await addresses.sealed(context, record, str(body["email"]), body) if login else None
    return await put_sealed(
        context,
        owner,
        record_id,
        version,
        record,
        kind=kind,
        request_id=request_id,
        sealed=sealed,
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


async def store_login(
    context: Any,
    owner: str,
    record_id: str,
    fields: Mapping[str, object],
    request_id: str | None,
    *,
    kind: str = KIND,
    same_account: bool = False,
    delays: Sequence[float] = (),
    sleep: Sleep | None = None,
) -> int:
    """Write the login of one subscription (module docstring); the stored version. Without `request_id` the
    platform's own login of the measuring device (`login.unattended`). With `same_account` never one of another account
    than the record holds or held at the time of the write (`check_account`). `fields` without a token are no login:
    they change a stored record and create none (0)."""
    login = "token" in fields
    for _attempt in range(cache.PUT_ATTEMPTS):
        current = await cache._transient(context, lambda: fetch(context, record_id, kind), delays, sleep, "read")
        kept: dict[str, object] = {}
        version = 0
        if current is not None:
            if current.owner != owner:
                raise CredentialUnavailable("refused", "owner")
            if current.unnamed and kind != KIND:
                raise CredentialUnavailable("refused", UNNAMED)
            async with opened(context, current) as previous:
                if same_account:
                    check_account(previous, fields)
                kept = keeping.kept_fields(previous, fields)
                if not login and "email" in previous:
                    kept["email"] = previous["email"]
            version = current.version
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
                version,
                body,
                request_id=request_id,
                kind=kind,
                login=login,
                delays=delays,
                sleep=sleep,
            )
        finally:
            body.clear()
        if stored is not None:
            return stored
    raise CredentialUnavailable("refused", "version_conflict")


async def reseal(context: Any, found: Subscription) -> bool:
    """Seal a subscription under the newest epoch this device holds (module docstring); True when written."""
    newest = await cache.newest_epoch(context, found.owner)
    if newest is None or found.epoch >= newest:
        return False
    try:
        async with opened(context, found) as body:
            stored = await _put(context, found.owner, found.id, found.version, body, request_id=None, kind=found.kind)
    except (CredentialUnavailable, HubRefusal, HubTransportError) as exc:
        reason = exc.reason if isinstance(exc, CredentialUnavailable) else type(exc).__name__
        _line(context, f"reseal_failed id={found.id} reason={reason}")
        return False
    if stored is None:
        return False
    _line(context, f"resealed id={found.id} epoch={newest}")
    return True
