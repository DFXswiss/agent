"""Credential cache of the runner (05-runner.md section 2.6, 03-api.md section 6.1, 04-crypto.md section 4.4,
02-data-model.md section 4 `credential_cache`).

Records are end-to-end encrypted under the owner's credential key `CK` (scope `cred`, scope ID = owner, one key per
epoch, held sealed with the storage key in `runner.scope_key`). The cache keeps the record exactly as the hub stores it
(`record` jsonb: header, ciphertext, signature) with its `version`; the plaintext body exists only in memory for the
duration of one use (`opened`) and is never written, logged or put into an answer.

- `fetch(context, owner, kind)`: `GET /v1/device/credentials/{owner}/{kind}`; the record is verified before it is
  cached: form and author signature, the header names the owner and kind asked for, the author is the owner, the
  owner's active agent that is not revoked (ADR-082 section 9.5), a device eligible for the owner's `CK` in an
  acting org (`crypto.log.wraps.cred_readers`, decertified devices excluded; the keys come from the verified logs) or
  a platform device the verified platform log certifies now (ADR-470: it holds every user's `CK` through the platform
  key; its key comes from that log), and its version is not older than the cached one (no rollback).
  `404` purges the cached record (deleted at the hub: disconnect, 03-api.md section 4.8). A refused record is not
  cached, logged, counted (`verify_failures`) and audited (`runner.inbound_rejected`, source `credential`, target
  `<owner>:<kind>`, metadata only; KOR-07); a hub refusal or transport error leaves the cache unchanged.
- `refresh_owner(context, owner)`: re-reads every kind of an owner (hint `credentials {owner_id}` or
  `credentials_changed` of the desired state; the hub clears its change notice per kind it is read).
- `opened(context, owner, kind)`: the decrypted body for one use; a missing record is fetched first ("on demand").
- `opened_present(context, owner, kind)`: the record and its decrypted body for one use, always fetched first.
- `put(context, owner, kind, body, request_id)`: a record authored by this device while answering a device request
  of the owner (`PUT /v1/device/credentials/{owner}/{kind}`): encrypted under the newest `CK` epoch the device holds,
  version = current + 1 (`409 version_conflict` re-reads and retries, at most `PUT_ATTEMPTS` times, only while the
  record read first stands there: another one in its place is refused, `ReadFirst`). The current
  record is only read for its version and ID (`current_slot`), so a record whose author no longer verifies (a removed
  device) can be replaced by a new connection. With `delays` (KOR-18; the request flows pass `RESPOND_DELAYS`) a read
  or write that failed with `hub_unreachable` is sent again after each delay: the write with the **same** record bytes,
  which the hub answers with the stored version when the lost attempt had arrived, so a lost answer never stores a
  second version. Answers that do not verify and refusals are not repeated. With `slot` the caller reads the current
  record itself on every attempt and builds the body from it (`slot() -> (version, record ID, body)`): the write is
  pinned to the version that body was built from, so a field it carries over (the GitHub release `use`, ADR-636)
  never overwrites a version another device wrote meanwhile - that version conflicts and is read again.
  A login of either agent program is only written with its account's address (ADR-1892 section 6e, `addresses`): in the
  record's `email`, and in `address` and `addresses` of the same request; without one nothing is written.
- `replace(context, owner, kind, record, cached_id)`: a record the caller verified (`verify_record`) under another ID
  than the cached one takes its place in one transaction, only while the cached row, read `FOR UPDATE`, still holds the
  record `cached_id` (compare-and-swap on the cached ID); False and nothing changed otherwise (the Telegram bridge's
  `_replaced`, ADR-706: a disconnect and a new connection whose `404` this device missed).

The cache never goes back to an older version of a record (the upsert keeps a newer row); the exceptions are
`replace`, where another record - another ID, also at a lower version - takes the place of the cached one, and only
under the compare-and-swap on the cached ID, so a newer version stored meanwhile is never rolled back; and, for a kind
of `gives_way`, a fetched or written record of another ID than the cached one, which takes its place under the
cached row's lock (`fetch`, `_written`; ADR-1882 amendment, ADR-3819): another record of the owner's kind, not an older
version of the same one.
So does a subscription record removed and stored again under its ID, which begins at version 1: a lower version its
author signed later than the cached one (`stored_again`), for both agent programs. And so does a record of any other
kind this device wrote over a lower version it had refused (`_written`). The time that login was signed is
the start of the record's present generation (`runner.subscription_generation`, by record ID, for both caches): no
version signed before it is taken again, however high it is (`former`), until the row ends (`prune_generations`).

**Which of two logins of one subscription record is newer** is one rule for every place that asks (`later`): the higher
version, unless the lower one was signed later; at the same version the one signed later. Whether a login is no longer
the record's present one is one rule too (`superseded`): the record was stored again after it, or this device knows of
a later login at its version or above, in either cache or gone from one. A lower version signed later says that only
once a cache took it as the record stored again, since the clocks of two authors may differ.

One record may be read under its owner and by its ID (`subscriptions`). The answers this device refused are kept under
both (`refused`), each with the start of its fetch (`asking`): what the later fetch found about a record ID counts
(`answered`, `note_refused`), whichever of them ended first.

Purges call the listeners registered with `subscribe(context, listener)` (`listener(owner, kind, record_id)`, the ID of
the purged record, None when its header names none), so the model gateways (RUN-12) can withdraw a deleted credential
from the sessions that hold exactly it (05 section 2.6); a purged further record of the second program calls them too
(`subscriptions.purge`). Before the cached record
is deleted, the listeners of `subscribe_before_purge(context, listener)` get its decrypted body for one use
(`listener(owner, kind, body)`), so the GitHub area can revoke a token the platform minted (`github.revoke`, KOR-40);
a record that does not open is skipped with a fact line, and a failing listener changes nothing. Every record cached
by `fetch` or `put` calls the listeners of `subscribe_stored(context, listener)`, so operations held for the owner's
GitHub connection are checked again at once (KOR-25, 05-runner.md section 12 step 3).
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from dataclasses import replace as replace_fields
from datetime import timedelta
from typing import Any, cast

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from agent_runner.crypto import credential as credential_format
from agent_runner.crypto.encoding import b64u_decode, body_json, format_time, parse_json, parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.platform import CERTIFIED
from agent_runner.crypto.log.state import USER
from agent_runner.crypto.log.wraps import CRED, cred_readers
from agent_runner.orgs import audit
from agent_runner.orgs.book import OrgBook, book_for
from agent_runner.orgs.db import session
from agent_runner.orgs.keys import load_scope_key, newest_held
from agent_runner.sessions.records import time_text
from agent_runner.subscription_kinds import SUBSCRIPTION_KINDS
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import SyncRuntime, runtime

KINDS = tuple(sorted(credential_format.KINDS - credential_format.ORCHESTRATOR_KINDS))
"""The kinds a device reads and caches: every kind without the mission of the owner's orchestrators, which the hub
gives to no device."""
PUT_ATTEMPTS = 3
ATTRIBUTE = "credential_listeners"

Listener = Callable[[str, str], Awaitable[None]]
PurgeListener = Callable[[str, str, str | None], Awaitable[None]]
Sleep = Callable[[float], Awaitable[None]]
Slot = Callable[[], Awaitable[tuple[int, str, str | None, Mapping[str, object]]]]
"""`(version, record ID, signature, body)`: the record a write replaces, its signature None without one."""
Seal = Callable[[Mapping[str, object]], dict[str, Any]]


class CredentialUnavailable(Exception):
    """A credential cannot be used: `missing` (no record), `key_missing` (no `CK` of the record's epoch on this
    device), `invalid` (the record does not open or its body is not an object), `refused` (the hub refused a write:
    `code`), `unenrolled`, `no_address` and `address_unread` (a login of an agent program whose account names no
    address, or whose provider gave no answer: `addresses.named`), or from `acting.opened`: `no_owner` (an operation
    whose task owner is unknown), `not_owner` (another person's record) and `not_released` (the owner's record is not
    released to the workgroup, ADR-636)."""

    def __init__(self, reason: str, code: str | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.code = code


class RecordRefused(Exception):
    """A fetched record failed verification (`code`). `record`: what the hub answered for an owner and a kind (`fetch`),
    unproven, so a login that goes over it replaces exactly this one (`replaceable`); None anywhere else. `primary_of`:
    the owner whose primary record a verified but former version read by its ID is (`subscriptions.store_login`)."""

    def __init__(self, code: str, *, primary_of: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.record: object = None
        self.primary_of = primary_of


BeforePurge = Callable[[str, str, dict[str, Any]], Awaitable[None]]


@dataclass
class Listeners:
    items: list[PurgeListener] = field(default_factory=list)
    before: list[tuple[frozenset[str], BeforePurge]] = field(default_factory=list)
    stored: list[Listener] = field(default_factory=list)


def _listeners(context: Any) -> Listeners:
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Listeners):
        return found
    created = Listeners()
    setattr(context, ATTRIBUTE, created)
    return created


def subscribe(context: Any, listener: PurgeListener) -> None:
    """Call `listener(owner, kind, record_id)` after every purge of a cached record."""
    _listeners(context).items.append(listener)


def subscribe_before_purge(context: Any, kinds: frozenset[str], listener: BeforePurge) -> None:
    """Call `listener(owner, kind, body)` with the decrypted body before a cached record of `kinds` is purged."""
    _listeners(context).before.append((kinds, listener))


def subscribe_stored(context: Any, listener: Listener) -> None:
    """Call `listener(owner, kind)` after every record this device cached (fetched or written)."""
    _listeners(context).stored.append(listener)


async def _stored(context: Any, owner: str, kind: str) -> None:
    for listener in list(_listeners(context).stored):
        try:
            await listener(owner, kind)
        except Exception as exc:
            _line(context, f"listener_failed error={type(exc).__name__}")


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.credentials {text}\n")
    context.log.flush()


def _sync(context: Any) -> SyncRuntime:
    found = runtime(context)
    if found is None:
        raise CredentialUnavailable("unenrolled")
    return found


def _target(owner: str, kind: str) -> str:
    return f"/v1/device/credentials/{owner}/{kind}"


async def cached(
    conn: AsyncConnection[Any], owner: str, kind: str, *, hold: bool = False
) -> tuple[int, dict[str, Any]] | None:
    """`(version, record)` of the cached record; `hold`: no writer changes it before the caller's transaction ends."""
    cur = await conn.execute(
        "SELECT version, record FROM runner.credential_cache WHERE owner_id = %s AND kind = %s"
        + (" FOR SHARE" if hold else ""),
        (owner, kind),
    )
    row = await cur.fetchone()
    return None if row is None else (int(row[0]), cast(dict[str, Any], row[1]))


async def login_of(
    conn: AsyncConnection[Any], owner: str, kind: str, *, hold: bool = False
) -> tuple[str, int, str | None] | None:
    """`(record ID, version, signature)` of the cached record: another record may take its place at the same version,
    also one stored under the same ID after it was removed (`subscriptions.Login`), with `hold` only after the end of
    the caller's transaction."""
    current = await cached(conn, owner, kind, hold=hold)
    return None if current is None else (str(current[1]["header"]["id"]), current[0], signature(current[1]))


async def finished[T](work: Coroutine[Any, Any, T]) -> T:
    """`work` runs to its end also when the caller is cancelled, once or again meanwhile; the cancellation is raised
    after it. For what a proven deletion takes from this device: a caller that is cancelled never leaves the login
    usable, nor a session that holds it untold. `work` never waits for an answer of the hub."""
    running = asyncio.ensure_future(work)
    try:
        return await asyncio.shield(running)
    except asyncio.CancelledError:
        while not running.done():
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait([running])
        if not running.cancelled():
            running.exception()  # read, so the event loop does not report it as never retrieved
        raise


async def _store(conn: AsyncConnection[Any], owner: str, kind: str, version: int, record: Mapping[str, Any]) -> bool:
    """Whether the row was written: one with a higher version stays."""
    cur = await conn.execute(
        "INSERT INTO runner.credential_cache (owner_id, kind, version, record) VALUES (%s, %s, %s, %s) "
        "ON CONFLICT (owner_id, kind) DO UPDATE SET version = EXCLUDED.version, record = EXCLUDED.record "
        "WHERE runner.credential_cache.version <= EXCLUDED.version",
        (owner, kind, version, Jsonb(dict(record))),
    )
    return cur.rowcount > 0


async def _before_purge(context: Any, owner: str, kind: str, listeners: list[BeforePurge]) -> None:
    async with session(context.pool) as conn:
        found = await cached(conn, owner, kind)
    if found is None:
        return
    try:
        body = await _open(context, owner, kind, found[1])
    except CredentialUnavailable as error:
        _line(context, f"before_purge_skipped owner={owner} kind={kind} reason={error.reason}")
        return
    try:
        for listener in listeners:
            try:
                await listener(owner, kind, body)
            except Exception as exc:
                _line(context, f"before_purge_failed error={type(exc).__name__}")
    finally:
        body.clear()


async def purge(context: Any, owner: str, kind: str, *, record_id: str | None = None, sig: str | None = None) -> bool:
    """Delete a cached record; True when one was cached (the listeners are called then). `record_id`: only that record,
    never another one that took its place since the caller looked; `sig`: only the very login with this signature
    (`recall`). A cancelled caller leaves once the listeners were called (`finished`)."""
    return await finished(_purge(context, owner, kind, record_id, sig))


async def _purge(context: Any, owner: str, kind: str, record_id: str | None, sig: str | None) -> bool:
    gone = await _delete(context, owner, kind, record_id=record_id, sig=sig)
    if gone is None:
        return False
    await _purged(context, owner, kind, gone.record_id)
    return True


@dataclass(frozen=True)
class Gone:
    """A deleted cached record: its ID, None when its header names none."""

    record_id: str | None


async def _delete(
    context: Any, owner: str, kind: str, *, record_id: str | None = None, sig: str | None = None
) -> Gone | None:
    """The deletion of `purge` without its listeners: the listeners of `subscribe_before_purge` first, then the row;
    None when none was cached. Answers of the record that are on their way enter no cache any more (`dropped`)."""
    before = [listener for kinds, listener in _listeners(context).before if kind in kinds]
    if before:
        await _before_purge(context, owner, kind, before)
    settled(context, owner, kind)
    async with session(context.pool) as conn, conn.transaction():
        current = await cached(conn, owner, kind)
        if current is not None:
            await lock_generation(conn, current[1])
        cur = await conn.execute(
            "DELETE FROM runner.credential_cache WHERE owner_id = %s AND kind = %s"
            " AND (%s::text IS NULL OR record->'header'->>'id' = %s) AND (%s::text IS NULL OR record->>'sig' = %s)"
            " RETURNING record->'header'->>'id', record",
            (owner, kind, record_id, record_id, sig, sig),
        )
        row = await cur.fetchone()
        if row is not None:
            await note_gone(conn, row[1])
            if row[0] is not None:
                dropped(context, row[0], kind)
    return None if row is None else Gone(row[0])


async def _purged(context: Any, owner: str, kind: str, record_id: str | None) -> None:
    """The listeners of `subscribe` after a purge of the owner's record `record_id` of `kind`."""
    _line(context, f"purged owner={owner} kind={kind}")
    for listener in list(_listeners(context).items):
        try:
            await listener(owner, kind, record_id)
        except Exception as exc:
            _line(context, f"listener_failed error={type(exc).__name__}")


FETCHES = "credential_fetches"


def _fetch_lock(context: Any, owner: str, kind: str) -> asyncio.Lock:
    """The one lock of the reads and writes of an owner's record of `kind` at the hub by this device: `fetch` reads
    the hub and changes the cache under it; `put` and `put_renewal` send the record and cache it under it;
    `current_slot` reads the hub and purges on its `404` under it. So a read's answer never changes the cache after a
    later read or write did. Not under it: `cache.replace` (its compare-and-swap on the cached ID decides), `purge`
    called by others, and the listeners of a purge or a stored record. A fetch by its ID that caches a primary record
    of the second program under its owner takes this lock of the owner inside its own (`_record_lock`,
    `subscriptions._fetched`), never the other way round. `put` reads its slot before it takes the lock
    (`current_slot` takes it for its own read, the caller's `slot` may fetch). Not re-entrant: nothing that holds it
    fetches or reads a slot."""
    return _lock(context, owner, kind)


def _record_lock(context: Any, record_id: str, kind: str) -> asyncio.Lock:
    """The one lock of the reads and writes of a record by its ID (`agent_runner.credentials.subscriptions`). It is
    never the lock of an owner, whatever ID a record has: whoever stores one chooses its ID, also that of a person or
    an organization, and two reads would wait for each other's lock then."""
    return _lock(context, f"record:{record_id}", kind)


def _lock(context: Any, name: str, kind: str) -> asyncio.Lock:
    found = getattr(context, FETCHES, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, FETCHES, found)
    return cast(dict[tuple[str, str], asyncio.Lock], found).setdefault((name, kind), asyncio.Lock())


def signature(record: object) -> str | None:
    """The signature of a sealed record, None without one: with the ID and the version it names exactly this record,
    also against one deleted and created again under the same ID and version."""
    found = record.get("sig") if isinstance(record, Mapping) else None
    return found if isinstance(found, str) else None


def later(one: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    """`one` is the newer login of the two signed headers of the same subscription record (module docstring). Of two
    that differ in nothing but their signature neither is."""
    if one["version"] > other["version"]:
        return bool(one["ts"] >= other["ts"])  # one fixed form of time
    return bool(one["ts"] > other["ts"])


def stored_again(held: Mapping[str, Any], found: Mapping[str, Any], *, same_version: bool = False) -> bool:
    """`found`, a verified subscription record at a lower version than the cached `held` of the same ID, is no older
    version of it: the record was removed and stored again, which begins at version 1. Its author signed it later
    (`ts` of the signed header), and every write of a record signs a higher version, so a hub that answers with a
    former version, by mistake or set back, never replaces a newer login while the clocks of the authors are right.

    Limit: the time is the author's own clock. One that was behind keeps the new login refused until a later write of
    the record; one that was ahead when it signed a former version lets a hub that serves this version, by mistake, set
    back or on purpose, put it in the place of a newer login of the same record. It is still a record a permitted
    author of the owner signed, never another one's. What such a login begins is a generation of the record, whose
    start `former` keeps; with `same_version` one at the version of `held` counts too, which no version refuses."""
    now = found["header"]
    if now["kind"] not in SUBSCRIPTION_KINDS:
        return False
    before = held["header"]
    same = (before["id"], before.get("kind")) == (now["id"], now["kind"])
    lower = now["version"] < before["version"] or (same_version and now["version"] == before["version"])
    return bool(same and lower and later(now, before))


def _generation_id(record: Mapping[str, Any]) -> str | None:
    """The ID a subscription record has its generation under; None for a record of any other kind."""
    header = record.get("header") or {}
    return str(header["id"]) if header.get("kind") in SUBSCRIPTION_KINDS else None


async def lock_generation(conn: AsyncConnection[Any], record: Mapping[str, Any]) -> None:
    """One change of what this device holds of the record at a time, in whichever cache, until the caller's transaction
    ends; taken before any row of the caches, so nobody waits in a circle. One exception: a record that gives way to
    another ID (`gives_way`) is noted as gone without the lock of its own ID. Two owners who swap their records while
    both are stored again could wait for each other then; the store ends one of the two, which is read again."""
    record_id = _generation_id(record)
    if record_id is not None:
        await lock_record(conn, record_id)


async def lock_record(conn: AsyncConnection[Any], record_id: str) -> None:
    """`lock_generation` of the subscription record `record_id`. The order of every transaction is this lock, the rows
    of the caches, the outbox: a report about a login is stored under it as well (`subscriptions.stands`)."""
    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtext('runner.subscription.generation'), hashtext(%s))", (record_id,)
    )


@dataclass(frozen=True)
class Known:
    """What this device knows of the logins of one subscription record, as `version` and `ts` of their headers."""

    began: str | None
    """When the present generation began, None while the record was never stored again."""
    gone: Mapping[str, Any] | None
    """The login that left a cache last (`note_gone`)."""
    held: Sequence[Mapping[str, Any]]
    """Those in the two caches."""
    records: Sequence[Mapping[str, Any]] = ()
    """The sealed records of `held`, in the same order."""
    primary: Sequence[bool] = ()
    """Whether each of them is held as its owner's primary record, in the same order; either cache may hold one."""

    def ended(self, header: Mapping[str, Any]) -> bool:
        """The login is of a generation before the present one."""
        return self.began is not None and bool(header["ts"] < self.began)

    def superseded(self, header: Mapping[str, Any]) -> bool:
        """The rule of the function `superseded`."""
        others = [*self.held, *([] if self.gone is None else [self.gone])]
        return (
            self.ended(header)
            or any(held["version"] > header["version"] and not self.ended(held) for held in self.held)
            or any(other["version"] >= header["version"] and later(other, header) for other in others)
        )

    def above(self, version: int, *, but: Mapping[str, Any] | None = None) -> list[Mapping[str, Any]]:
        """The logins of the present generation at `version` or above, in a cache or gone from one, the one signed last
        first; without the login of the header `but`."""
        own = None if but is None else {"version": but["version"], "ts": but["ts"]}
        logins = [*self.held, *([] if self.gone is None else [self.gone])]
        found = [one for one in logins if one["version"] >= version and not self.ended(one) and one not in (but, own)]
        return sorted(found, key=lambda one: (one["ts"], one["version"]), reverse=True)

    def replaced(self, one: Mapping[str, Any], version: int, over: str | None) -> bool:
        """The login that is written over as `version`, the held one with the signature `over`, was itself signed later
        than `one`, which had a higher version: it was written over a former version the hub served, by one who knew
        `one` or after it. So `one` says nothing about this write any more. Another login of that version proves
        nothing: a renewal that waited may be of one from before `one`."""
        return over is not None and any(
            signature(held) == over and held["header"]["version"] == version - 1 and later(held["header"], one)
            for held in self.records
        )

    def binding(
        self, version: int, over: str | None, *, but: Mapping[str, Any] | None = None
    ) -> list[Mapping[str, Any]]:
        """The logins of `above` a write of `version` over the login with the signature `over` must not go beyond: not
        the one that left a cache once the login written over was signed later (`replaced`), since that one stays in
        mind for good (`_stands_in`)."""
        found = self.above(version, but=but)
        return [one for one in found if one is not self.gone or not self.replaced(one, version, over)]

    @property
    def left(self) -> Mapping[str, Any] | None:
        """The login that left a cache last, None when a cache holds a later one."""
        return None if self.gone is None or any(later(held, self.gone) for held in self.held) else self.gone

    def signed_at(self, now: str, version: int, over: str | None) -> str:
        """The time this device signs `version` of the record over the login `over` (its signature) at: never before the
        latest login of it or the start of its generation, so no login it replaced looks like one stored again
        (`former`). Version 1 stores a deleted
        record again, and a version over a former one the hub serves takes the place of a login with the same or a
        higher number (`binding`): both are signed a millisecond after the logins this device knows at least, also when
        its clock is behind, so that the present login is told from the one it replaced."""
        times = [str(one["ts"]) for one in (*self.held, *([] if self.gone is None else [self.gone]))]
        last = max([*times, *([] if self.began is None else [self.began])], default=now)
        if self.above(1) if version == 1 else self.binding(version, over):
            last = format_time(parse_time(last) + timedelta(milliseconds=1))
        return max(now, last)


async def _known(conn: AsyncConnection[Any], record_id: str, kind: str) -> Known:
    """One statement: a login that leaves a cache between two reads (`note_gone`) would be in neither of them."""
    cur = await conn.execute(
        "SELECT known.began, known.gone_version, known.gone_ts, held.record, held.is_primary FROM (SELECT 1) one"
        " LEFT JOIN runner.subscription_generation known ON known.id = %s"
        " LEFT JOIN (SELECT record, true AS is_primary FROM runner.credential_cache"
        " WHERE kind = %s AND record->'header'->>'id' = %s"
        " UNION ALL SELECT record, is_primary FROM runner.subscription_cache WHERE id = %s) held ON true",
        (record_id, kind, record_id, record_id),
    )
    found = await cur.fetchall()
    began, version, signed = found[0][:3]
    rows = [row[3:] for row in found if row[3] is not None]
    records = [cast(dict[str, Any], row[0]) for row in rows]
    gone = None if signed is None else {"version": version, "ts": signed}
    return Known(began, gone, [record["header"] for record in records], records, [bool(row[1]) for row in rows])


async def serves(conn: AsyncConnection[Any], record: Mapping[str, Any]) -> bool:
    """The opened subscription login `record` may be handed out now: a cache still holds this very one, so nobody
    deleted the record since it was read, and this device knows no newer login of it (`superseded`)."""
    header = record["header"]
    known = await _known(conn, str(header["id"]), str(header["kind"]))
    held = any(signature(one) == signature(record) for one in known.records)
    return held and not known.superseded(header)


async def generation_ended(conn: AsyncConnection[Any], record: Mapping[str, Any]) -> bool:
    """The subscription record was stored again after the login `record` was signed."""
    header = record["header"]
    return (await _known(conn, str(header["id"]), str(header["kind"]))).ended(header)


async def superseded(conn: AsyncConnection[Any], record: Mapping[str, Any]) -> bool:
    """`record` is no longer the present login of its subscription record, whichever cache held the newer one: the
    present generation began after it was signed, a cache holds a higher version of the present generation, or a login
    of its version or a higher one, in a cache or gone from one, is the later one (`later`). A lower version says
    nothing before a generation began with it: the author of `record` may have a clock that is behind.

    A higher version that is held counts whatever clock signed it, as within one cache: a withdrawal that arrived while
    a write of this device ran stays in the other cache (`_stands_in`), and until the owner is read again the written
    login serves nobody. One that left counts by its time alone, since a write may have taken its place."""
    header = record["header"]
    return (await _known(conn, str(header["id"]), str(header["kind"]))).superseded(header)


Login = tuple[int, str]
"""The version and the signed time of a login of a record."""


def _login(header: Mapping[str, Any]) -> Login:
    return int(header["version"]), str(header["ts"])


async def before_write(context: Any, record: Mapping[str, Any], held: Held) -> frozenset[Login]:
    """The logins of the record this device knows right before it writes `record`: a write takes the place of no other
    one (`_stands_in`). Read under the record's fetch lock of the write (`_fetch_lock`), before its request. `held`:
    `storing` of the write."""
    record_id = _generation_id(record)
    if record_id is None:
        return frozenset()
    held.append((record, asking(context)))
    async with session(context.pool) as conn:
        known = await _known(conn, record_id, str(record["header"]["kind"]))
    return frozenset(_login(one) for one in (*known.held, *([] if known.gone is None else [known.gone])))


class _Overtaken(Exception):
    """What a sealed write rests on has changed since it was sealed (`_still_holds`): it is not sent."""


async def _still_holds(
    context: Any, record: Mapping[str, Any], over: str | None, words: Mapping[str, Any] | None
) -> bool:
    """The sealed `record`, a write over the login with the signature `over`, still says what this device would seal
    now: no generation began after it was signed or after the login `words`, the sealed record whose release and name it
    keeps, and it releases no more than every newer login known by now (`_narrowing`). A withdrawal or a reset may have
    been read since the record was sealed, for example by another way or while the write waited."""
    record_id = _generation_id(record)
    if record_id is None:
        return True
    header = record["header"]
    owner, kind, version = str(header["owner"]), str(header["kind"]), int(header["version"])
    async with session(context.pool) as conn:
        known = await _known(conn, record_id, kind)
    if known.ended(header) or (words is not None and known.ended(words["header"])):
        return False
    binding = known.binding(version, over, but=header) if version > 1 else []
    narrow = await _narrowing(context, owner, kind, known, binding)
    if narrow is None:
        return True
    body = await _open(context, owner, kind, record)
    try:
        return narrow(body) == body
    finally:
        body.clear()


Sent = Callable[[dict[str, Any]], Awaitable[Mapping[str, Any]]]


def checked(
    context: Any, send: Sent, record: Mapping[str, Any], over: str | None, words: Mapping[str, Any] | None
) -> Sent:
    """`send` that asks `_still_holds` before every request of the write, a repeated one as well, and raises
    `_Overtaken` instead of sending: the writer reads the record again and builds the write anew, as after a
    `version_conflict`."""

    async def sent(body: dict[str, Any]) -> Mapping[str, Any]:
        if not await _still_holds(context, record, over, words):
            _line(context, f"write_overtaken id={record['header']['id']} version={record['header']['version']}")
            raise _Overtaken
        return await send(body)

    return sent


async def _stands_in(
    context: Any,
    conn: AsyncConnection[Any],
    owner: str,
    kind: str,
    record: Mapping[str, Any],
    *,
    before: frozenset[Login],
) -> bool:
    """Whether the caches take `record`, which this device wrote and the hub stored just now, over exactly the record it
    was written for. False for one of a generation that ended (`former`): `sealer` signs none, but a renewal may have
    waited for its write since before a reset.

    A new record (version 1) is judged like a fetched one and begins a generation over what this device knew of the ID.
    Any other write begins none, whatever time it is signed at: a login this device knows at its version or a higher
    one shows that the hub had served a former version, and that login - a withdrawn release, for example - is taken
    again once the hub returns to it at a version above this write. One at the very version of this write, signed
    before it, stays refused until its next version (`former`). Until then the write is what the hub holds, so the
    logins above it leave both caches, and none of them supersedes it, because it was signed after them (`superseded`,
    `Known.signed_at`). The last of them stays in mind (`note_gone`): a version between the two that the hub serves
    again is a former one, signed before that login, for example one from before the release was withdrawn.

    Only what this device knew `before` the write leaves: a login that came while the write ran, read by its ID for
    example, may be one another device stored right after it, and stays whatever its clock says. While it is held, the
    lower version of this write is not the present login (`superseded`), so it serves nobody. The owner is read again
    with the next reconcile, which brings such a login to both caches."""
    record_id, header = _generation_id(record), record["header"]
    if record_id is None or header["version"] == 1:
        return not await former(conn, record)
    await lock_generation(conn, record)
    known = await _known(conn, record_id, kind)
    if known.ended(header):
        return False
    if known.above(header["version"], but=header):
        for held in known.records:
            old = held["header"]
            if old["version"] < header["version"] or old["ts"] >= header["ts"] or _login(old) not in before:
                continue
            sig = signature(held)
            await conn.execute(
                "DELETE FROM runner.credential_cache WHERE kind = %s AND record->'header'->>'id' = %s"
                " AND record->>'sig' = %s",
                (kind, record_id, sig),
            )
            await conn.execute(
                "DELETE FROM runner.subscription_cache WHERE id = %s AND record->>'sig' = %s", (record_id, sig)
            )
            await note_gone(conn, held)
        unread(context).add(owner)
    return True


async def former(conn: AsyncConnection[Any], record: Mapping[str, Any]) -> bool:
    """The verified `record` is a former login of its ID and refused like a rollback: signed before the present
    generation began, whatever its version, or before a login of the same version that either cache holds - every write
    of a record signs a higher version, so the later one of the two was stored again, also when this device saw that
    one first. Every record is judged here in the transaction that caches it, first, and before anything is written.

    A valid login is never refused for good, also when its author's clock is behind: its next write has a higher
    version, which passes while no generation is known to have begun. So a refusal begins none. A version the other
    cache holds above this one refuses nothing here; the owner's list brings the two together.

    A record that was stored again after a login held here, under its owner, by its ID or before it left a cache
    (`stored_again`), begins a generation with the time it was signed, also at the version of that login: every write
    signs a higher one, so a later one at the same version is no write over it. A login of a generation before the
    present one begins none again: the other cache may still hold it while later versions of the present one arrive.
    The start only moves on.

    The hub serves this login after this device held none of the record any more: it is the present one, whatever clock
    signed the one that left before, so that one supersedes it no longer (`superseded`), and what is measured of it
    counts. Limit: no generation begins by that, so a former version above it that the hub serves again is taken; and
    while one of the two caches still holds the former login, nothing tells this one from a rollback."""
    record_id = _generation_id(record)
    if record_id is None:
        return False
    await lock_generation(conn, record)
    header = record["header"]
    known = await _known(conn, record_id, str(header["kind"]))
    if known.ended(header) or any(held["version"] == header["version"] and later(held, header) for held in known.held):
        return True
    before = [*known.held, *([] if known.left is None else [{**header, **known.left}])]
    present = [held for held in before if not known.ended(held)]
    if any(stored_again({"header": held}, record, same_version=True) for held in present):
        await conn.execute(
            "INSERT INTO runner.subscription_generation (id, began) VALUES (%s, %s)"
            " ON CONFLICT (id) DO UPDATE SET began = EXCLUDED.began, changed_at = now()",
            (record_id, header["ts"]),
        )
    elif not known.held and known.superseded(header):
        await conn.execute(
            "UPDATE runner.subscription_generation SET gone_version = %s, gone_ts = %s, changed_at = now()"
            " WHERE id = %s",
            (header["version"], header["ts"], record_id),
        )
    return False


class _NotTaken(Exception):
    """Ends the savepoint of `taken` for a refused record."""


async def taken(
    context: Any,
    conn: AsyncConnection[Any],
    record: Mapping[str, Any],
    take: Callable[[], Awaitable[bool]],
    asked: Asked,
) -> bool:
    """Judge the verified `record` the fetch `asked` was answered with (`_passed_by`, `former`) and cache it with
    `take`, which answers False when the cache keeps a newer login, all in the caller's transaction and under the
    record's lock. A refused record leaves nothing behind but the time it was served (`note_served`): a start of a
    generation `former` wrote for it is undone, because that start only moves on and would refuse a later valid login
    signed before it."""
    await lock_generation(conn, record)
    try:
        async with conn.transaction():  # a savepoint: the exception undoes what was written since
            if await _passed_by(context, conn, record, asked) or await former(conn, record) or not await take():
                raise _NotTaken
    except _NotTaken:
        await note_served(conn, record)
        return False
    learnt(context, record)
    return True


def learnt(context: Any, record: Mapping[str, Any]) -> None:
    """A cache takes a login of the subscription `record` now (`settled`, by the ID of the record): a fetch of it that
    began before may have been answered with the login before it. In the transaction that caches it, under the record's
    lock, so whoever judges such an answer next knows it."""
    record_id = _generation_id(record)
    if record_id is not None:
        settled(context, record_id, str(record["header"]["kind"]))


async def _passed_by(context: Any, conn: AsyncConnection[Any], record: Mapping[str, Any], asked: Asked) -> bool:
    """While the fetch `asked` ran, this device learnt another login of the record (`learnt`), and it knows one at the
    version of the answer or above. Which of the two the hub holds nobody knows: the answer may be the older one, also
    when it was signed later, by a clock that is ahead of the one that withdrew a release, and also when a cache still
    holds the login of the answer. So it takes the place of none and begins no generation, and the record is read again
    with the next reconcile, both ways (`unread`, `owed`). The same for any answer of a fetch that began before this
    device learnt that the record is gone (`dropped`, `unlisted`)."""
    record_id, header = _generation_id(record), record["header"]
    if record_id is None:
        return False
    if not _gone_since(context, record, asked) and not unlisted(context, record, asked, unproven=True):
        if not settled_after(context, record_id, str(header["kind"]), asked):
            return False
        known = await _known(conn, record_id, str(header["kind"]))
        if not known.above(header["version"], but=header):
            return False
    unread(context).add(str(header["owner"]))
    owed(context)[record_id, str(header["kind"])] = str(header["owner"])
    return True


async def note_gone(conn: AsyncConnection[Any], record: Mapping[str, Any]) -> None:
    """The cached `record` left its cache in the caller's transaction: its version and signed time stay, so a login
    stored again after it is still told from it (`former`). Of two signed at the same time the higher version stays.
    The row ends `GENERATION_KEEP_DAYS` days later."""
    record_id = _generation_id(record)
    if record_id is None:
        return
    await conn.execute(
        "INSERT INTO runner.subscription_generation AS known (id, gone_version, gone_ts) VALUES (%s, %s, %s)"
        " ON CONFLICT (id) DO UPDATE SET gone_ts = GREATEST(known.gone_ts, EXCLUDED.gone_ts), changed_at = now(),"
        " gone_version = CASE WHEN (known.gone_ts, known.gone_version) > (EXCLUDED.gone_ts, EXCLUDED.gone_version)"
        " THEN known.gone_version ELSE EXCLUDED.gone_version END",
        (record_id, record["header"]["version"], record["header"]["ts"]),
    )


async def note_served(conn: AsyncConnection[Any], record: Mapping[str, Any]) -> None:
    """The hub still serves a former version of the record (refused as `version_conflict`): its row begins its days
    anew, so it never ends while such a version keeps coming. In the transaction that judged the record, under the
    record's lock: it commits before the refusal is raised, so the retention never ends the row in between."""
    record_id = _generation_id(record)
    if record_id is not None:
        await conn.execute("UPDATE runner.subscription_generation SET changed_at = now() WHERE id = %s", (record_id,))


GENERATION_KEEP_DAYS = 90
"""How long the generation of a record is kept after this device held it last, or was last served a former version."""
GENERATION_BATCH = 1000
_ENDED = (
    " known.changed_at < now() - make_interval(days => %s)"
    " AND NOT EXISTS (SELECT 1 FROM runner.subscription_cache held WHERE held.id = known.id)"
    " AND NOT EXISTS (SELECT 1 FROM runner.credential_cache held WHERE held.record->'header'->>'id' = known.id::text)"
)


async def prune_generations(conn: AsyncConnection[Any]) -> int:
    """One batch of rows of records neither cache holds and nothing was heard of for `GENERATION_KEEP_DAYS` days (in
    the transaction of the daemon's retention), so the table never grows with every record that was once deleted. A
    record a cache holds keeps its row however old it is. It waits for nobody: a row or a record that is being written
    (`lock_generation`) is left to the next round, and what was written before is seen by the deletion."""
    cur = await conn.execute(
        f"SELECT known.id::text FROM runner.subscription_generation known WHERE{_ENDED}"
        " LIMIT %s FOR UPDATE SKIP LOCKED",
        (GENERATION_KEEP_DAYS, GENERATION_BATCH),
    )
    free: list[str] = []
    for (record_id,) in await cur.fetchall():
        cur = await conn.execute(
            "SELECT pg_try_advisory_xact_lock(hashtext('runner.subscription.generation'), hashtext(%s))", (record_id,)
        )
        row = await cur.fetchone()
        if row is not None and row[0]:
            free.append(record_id)
    cur = await conn.execute(
        f"DELETE FROM runner.subscription_generation known WHERE known.id = ANY(%s::uuid[]) AND{_ENDED}",
        (free, GENERATION_KEEP_DAYS),
    )
    return cur.rowcount


async def send_expecting(
    send: Callable[[dict[str, Any]], Awaitable[Mapping[str, Any]]],
    body: dict[str, Any],
    sig: str | None,
    *,
    renewed: bool = False,
) -> Mapping[str, Any]:
    """`send(body)` that replaces only the record with the signature `sig` (`expected_sig`; None: there is none yet):
    the hub compares it under the owner's lock and answers `version_conflict` for another record of the same version. A
    hub from before the field refuses it, points at the body and is asked once more without it; `expected_version` still
    holds then. A runner meets such a hub: a way back of the hub starts the image before, and a release that raises the
    minimum runner version releases the runners first (ADR-1882, "A write replaces exactly the record it read").
    `renewed`: the provider gave this device the login of `body` for the refresh token of the stored one, which the hub
    is told (`renewed`, ADR-092 section 2) and an older one, asked once more without the word, is not."""
    forms = [body] if sig is None else [{**body, "expected_sig": sig}, body]
    if renewed:
        forms.insert(0, {**forms[0], "renewed": True})
    for form in forms[:-1]:
        try:
            return await send(form)
        except HubRefusal as refusal:
            if refusal.code != "request_invalid" or refusal.detail.get("pointers") != [""]:
                raise
    return await send(forms[-1])


async def _written(
    context: Any, owner: str, kind: str, version: int, record: Mapping[str, Any], *, before: frozenset[Login]
) -> None:
    """Cache a record this device wrote and the hub stored (`put`, `put_renewal`): for a kind of `gives_way` a
    cached record under another ID (one this device missed the move or deletion of) gives way to it in the same
    transaction, as a fetched one does (`fetch`), and so does a former login of a subscription stored again under its
    ID (`stored_again`); else the upsert's guard by version. A subscription also takes the place of every newer login
    this device knew of its ID `before` the write (`_stands_in`); one of a generation that ended is not cached.

    A record of any other kind takes the place of a higher version of its ID as well: the hub stored it just now, over
    the version this device refused as a rollback, and no read of the record ran since (`_fetch_lock`), so the higher
    version is one the hub no longer holds. A GitHub account connected again would stay on its former token else."""
    settled(context, owner, kind)
    async with session(context.pool) as conn, conn.transaction():
        if not await _stands_in(context, conn, owner, kind, record, before=before):
            _line(context, f"former_not_cached owner={owner} kind={kind} version={version}")
            return
        current = await cached(conn, owner, kind)
        same = current is not None and current[1]["header"]["id"] == record["header"]["id"]
        overwrites = same and kind not in SUBSCRIPTION_KINDS  # whatever version this device held (docstring)
        if current is not None and (overwrites or stored_again(current[1], record)):
            await conn.execute(
                "DELETE FROM runner.credential_cache WHERE owner_id = %s AND kind = %s AND record->>'sig' = %s",
                (owner, kind, signature(current[1])),
            )
        if gives_way(kind):
            cur = await conn.execute(
                "DELETE FROM runner.credential_cache WHERE owner_id = %s AND kind = %s"
                " AND record->'header'->>'id' IS DISTINCT FROM %s RETURNING record",
                (owner, kind, str(record["header"]["id"])),
            )
            for row in await cur.fetchall():
                await note_gone(conn, row[0])
        if await _store(conn, owner, kind, version, record):
            wrote(context, owner, kind)
        learnt(context, record)


async def _take(conn: AsyncConnection[Any], owner: str, kind: str, record: Mapping[str, Any]) -> None:
    """`record` in place of the cached record of the owner's `kind`, whatever its version (the caller holds the cached
    row `FOR UPDATE` and compared its record ID): the step of `replace`, of a fetched record of another ID and of one
    stored again under the same ID (`stored_again`)."""
    cur = await conn.execute(
        "DELETE FROM runner.credential_cache WHERE owner_id = %s AND kind = %s RETURNING record", (owner, kind)
    )
    for row in await cur.fetchall():
        await note_gone(conn, row[0])
    await _store(conn, owner, kind, int(record["header"]["version"]), record)


async def replace(context: Any, owner: str, kind: str, record: Mapping[str, Any], cached_id: str) -> bool:
    """Put `record` in place of the cached record in one transaction: a record the caller verified (`verify_record`)
    under another ID than the cached one, which the version guard of `fetch` refuses when its version is lower (the
    Telegram bridge's `_replaced`, ADR-706: a disconnect and a new connection whose `404` this device missed). Only
    while the cached row, read `FOR UPDATE`, still holds the record `cached_id` the caller compared; otherwise another
    path (a `refresh_owner` on a change notice, a `purge`) moved it on meanwhile and nothing changes: False. The owner
    is never left without a cached record of the kind, so no listener of `purge` runs; the stored listeners do.

    Only the Telegram bridge calls it, and it opens the record through `opened_header`: The deviation from E-62 /
    ADR-538 named in ADR-706 (open owner decision): the runner device that serves the hosted orchestrator holds the bot
    token in plaintext, writes new versions of the `telegram_bot` record and handles the Telegram chat texts in
    plaintext; ADR-538 already places the bridge, its token and `telegram.link` at the central executor (Summary, §1,
    §4), only their package step (a §2 row and an entry in P4) waits for the owner's decision, and the deviation ends
    at the latest with P6, whose strip removes the credential cache the bridge reads the record through; the chat texts
    it handles are session content under ADR-538 §4a / P7 (D-538-3). ADR-835 widens it: the same device downloads a
    linked account's voice messages with the token (`getFile` and the download) and carries the audio in memory, for
    the one hand-over only, to the orchestrator's guest, which transcribes it offline; the transcript becomes the
    prompt."""
    async with session(context.pool) as conn, conn.transaction():
        cur = await conn.execute(
            "SELECT record->'header'->>'id' FROM runner.credential_cache WHERE owner_id = %s AND kind = %s FOR UPDATE",
            (owner, kind),
        )
        row = await cur.fetchone()
        if row is None or row[0] != cached_id:
            return False
        await _take(conn, owner, kind, record)
        wrote(context, owner, kind)
    _line(context, f"replaced owner={owner} kind={kind}")
    await _stored(context, owner, kind)
    return True


def eligible(context: Any, owner: str) -> bool:
    """This device is an eligible reader of the owner's `CK` in an acting org (the verified logs)."""
    book = book_for(context)
    states = [log.state for org in book.acting_orgs() if (log := book.log(org)) is not None]
    excluded = {device for org in book.acting_orgs() for device in book.excluded(org)}
    return context.identity.device.device_id in cred_readers(states, owner, excluded)


def author_key(context: Any, book: OrgBook, owner: str, author: str) -> bytes:
    """The Ed25519 key of a record's author: this device, or the owner, the owner's active agent that is not revoked or
    an eligible device of an acting org - the reader's rule of ADR-082 section 9.5. A record a removed or replaced agent
    of the owner wrote is refused like any other author's until the owner's client re-signs it (section 9.14): a
    session is never offered what the owner's own readers call unverifiable."""
    identity = context.identity
    if author == identity.device.device_id:
        return b64u_decode(identity.keys.sig_public)
    states = [log.state for org in book.acting_orgs() if (log := book.log(org)) is not None]
    excluded = {device for org in book.acting_orgs() for device in book.excluded(org)}
    platform = book.platform_state
    user = any((found := state.principals.get(owner)) is not None and found.kind == USER for state in states)
    if platform is not None and user and platform.status(author) == CERTIFIED:
        # ADR-470: a platform device the verified platform log certifies now holds every user's `CK` through the
        # platform key; its key comes from that log (a user's records only, never an organization's)
        return b64u_decode(platform.certifications[platform.devices[author]].sig)
    if author not in cred_readers(states, owner, excluded):
        raise RecordRefused("wrap_unauthorized")
    for state in states:
        found = state.member(author)
        if found is not None:
            return b64u_decode(found.sig)
    raise RecordRefused("key_unknown")


async def verify_record(context: Any, owner: str, kind: str, record: object) -> tuple[dict[str, object], bytes]:
    """The checked header and the author's key of a record (`RecordRefused` otherwise)."""
    book = book_for(context)
    async with session(context.pool) as conn:
        await book.ensure_loaded(conn)
    try:
        header = credential_format.check_header(record.get("header") if isinstance(record, dict) else None)
        if (header["owner"], header["kind"]) != (owner, kind):
            raise RecordRefused("header_invalid")
        key = author_key(context, book, owner, str(header["author"]))
        credential_format.verify_credential(record, key)
    except CryptoError as error:
        raise RecordRefused(error.code) from None
    return header, key


async def fetch(context: Any, owner: str, kind: str) -> dict[str, Any] | None:
    """Fetch, verify and cache one record; None after a `404` (purged). Hub refusals other than `404` and transport
    errors propagate; a refused record raises `RecordRefused` (logged and counted).

    The version guard holds for one record: a fetched record of the cached record's ID that is older is refused
    (`version_conflict`, no rollback), but not a subscription stored again under its ID (`stored_again`). For a kind of
    `gives_way` a verified record under **another ID** is another record of the owner's kind - the cached one was moved
    away or deleted and this device missed its `404` (a move of the organization's login back and another login moved to
    it, ADR-1882 amendment; a person who disconnected GitHub and connected it again, ADR-3819) - and takes the cached
    one's place whatever its version, in one transaction under the cached row's lock (`_take`, the step of `replace`).
    That takes no protection away: the guard by version never kept a hub from serving a deleted record, because a `404`
    before it empties the cache. A subscription of a generation that ended is refused as well, whatever its version and
    whichever record is cached (`former`). Every other kind keeps the guard by version alone (the Telegram bridge
    replaces its record itself, `replace`).
    The fetches of one record run one after the other on this device (`_fetch_lock`: the read of the hub and the
    change of the cache under one lock), so the answer of an earlier read never replaces that of a later one; the purge
    of a `404` is decided under it as well, its listeners run after it, also for a fetch that is cancelled."""
    sync = _sync(context)
    purged: list[Gone] = []
    record: dict[str, Any] | None = None
    try:
        async with storing(context) as held:
            async with _fetch_lock(context, owner, kind):
                asked = asking(context)
                try:
                    answer = await sync.client.request("GET", _target(owner, kind))
                except HubRefusal as refusal:
                    if refusal.status != 404:
                        raise
                    refused(context).pop((owner, kind), None)
                    await finished(_ended(context, owner, kind, purged))
                else:
                    record = cast(dict[str, Any], answer.get("record"))
                    await _fetched(context, owner, kind, record, (asked, held))
            # a list that came while the transaction ended: its reader saw no copy
            if record is not None and await left_out(context, record, asked):
                _line(context, f"record_refused owner={owner} kind={kind} code=version_conflict")
                raise RecordRefused("version_conflict")
    finally:
        for gone in purged:
            await finished(_purged(context, owner, kind, gone.record_id))
    if record is None:
        return None
    await _stored(context, owner, kind)
    return record


async def _ended(context: Any, owner: str, kind: str, purged: list[Gone]) -> None:
    """The hub answered `404` for the owner's record: the deletion of `purge`, noted in `purged` for its listeners."""
    gone = await _delete(context, owner, kind)
    if gone is not None:
        purged.append(gone)


async def _fetched(context: Any, owner: str, kind: str, record: dict[str, Any], under: tuple[Asked, Held]) -> None:
    """Verify and cache the record a fetch asked for (`fetch`; `under`: its start and its `storing`); `RecordRefused`
    (logged, counted and audited) when it is refused."""
    asked, held = under
    try:
        header, _key = await verify_record(context, owner, kind, record)
        held.append((record, asked))
        async with session(context.pool) as conn, conn.transaction():
            take = functools.partial(_take_fetched, context, conn, owner, kind, record)
            stored = await taken(context, conn, record, take, asked)
        if not stored:  # raised once the transaction is stored, which wrote the record into no cache
            raise RecordRefused("version_conflict")
        settled(context, owner, kind)
        answered(context, owner, str(header["id"]), kind, asked)
    except RecordRefused as failure:
        held.clear()
        failure.record = record
        _line(context, f"record_refused owner={owner} kind={kind} code={failure.code}")
        note_refused(context, owner, owner, kind, record, code=failure.code, asked=asked)
        async with session(context.pool) as conn, conn.transaction():
            await audit.reject(
                context,
                _sync(context),
                conn,
                source="credential",
                code=failure.code,
                target_kind="credential",
                target_id=f"{owner}:{kind}",
            )
        raise


async def _take_fetched(
    context: Any, conn: AsyncConnection[Any], owner: str, kind: str, record: Mapping[str, Any]
) -> bool:
    """Cache the verified record of a fetch that is no former login (`former`) in the caller's transaction; False when
    the cached one is a newer version of it (`fetch`)."""
    header = record["header"]
    version = int(header["version"])
    cur = await conn.execute(
        "SELECT version, record FROM runner.credential_cache WHERE owner_id = %s AND kind = %s FOR UPDATE",
        (owner, kind),
    )
    current = await cur.fetchone()
    held = None if current is None else current[1].get("header", {}).get("id")
    if current is not None and held != header["id"] and gives_way(kind):
        await _take(conn, owner, kind, record)  # another record of the kind: a change of identity
        _line(context, f"record_changed owner={owner} kind={kind} version={version}")
    elif current is not None and stored_again(current[1], record):
        await _take(conn, owner, kind, record)
        _line(context, f"record_stored_again owner={owner} kind={kind} version={version}")
    elif current is not None and int(current[0]) > version:
        return False
    else:
        await _store(conn, owner, kind, version, record)
    wrote(context, owner, kind)
    return True


ORG_KINDS = ("openai_subscription",)
"""The kinds an organization holds one primary record of (ADR-1882 as amended on 2026-12-21, the hub's
`records.ORG_PRIMARY_KINDS`): the organization's subscription of the second agent program, read like an owner's record
under the organization's credential key. Its further records of the kind are kept by record ID
(`subscriptions.PROGRAM_KIND`, `program_records`)."""


def gives_way(kind: str) -> bool:
    """Whether the cached record of `kind` gives way to one of another ID, also at a lower version (`fetch`,
    `_written`): a person's GitHub connection and a subscription of either kind."""
    return kind == "github" or kind in SUBSCRIPTION_KINDS


REFUSED = "credentials_refused"


@dataclass
class Refusal:
    """A record the hub answered and this device refused (`RecordRefused`): never cached, so only this names it."""

    owner: str
    id: str
    version: int
    counted: bool = False
    """`quota.unopened.refused` counted this try."""
    sig: str | None = None
    """The signature the record carries (`signature`), None when it carries none. It is not proven - the record may have
    been refused for it -, so it only says whether two answers of the hub are the same record."""
    order: int = 0
    """The place of the refused fetch among those of this device (`Asked`)."""
    at: float | None = None
    """When that fetch began, by the clock of the sync runtime."""


@dataclass(frozen=True)
class Asked:
    """The start of one fetch: its place among the fetches of this device and its time."""

    order: int
    at: float


FETCHED, VERIFIED = "credentials_fetched", "credentials_verified"


def asking(context: Any) -> Asked:
    """A fetch begins now, under the lock of its record and before its request."""
    order = getattr(context, FETCHED, 0) + 1
    setattr(context, FETCHED, order)
    return Asked(order, _sync(context).wall())


SETTLED = "credentials_settled"


def _settled(context: Any) -> dict[tuple[str, str], int]:
    """`(owner, kind)` -> the place among the fetches (`Asked.order`) at which this device learnt last of the owner's
    record: a fetch that cached one, also by its ID, a deletion, or an own write. `(record ID, kind)` -> the same of
    one subscription record, in either cache (`learnt`)."""
    found = getattr(context, SETTLED, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, SETTLED, found)
    return cast(dict[tuple[str, str], int], found)


def settled(context: Any, owner: str, kind: str) -> None:
    """This device learns now which record of `kind` is the owner's, or that there is none; under the owner's fetch
    lock. A read of a record by its ID that began before says nothing about it any more (`subscriptions._as_primary`),
    also one that began after the request of the fetch that is cached now: which of the two the hub answered last
    nobody knows."""
    _settled(context)[owner, kind] = asking(context).order


def settled_after(context: Any, owner: str, kind: str, asked: Asked) -> bool:
    """This device learnt of the owner's record of `kind` (`settled`) after the fetch `asked` began."""
    return _settled(context).get((owner, kind), 0) > asked.order


WROTE = "credentials_wrote"


def _writes(context: Any) -> dict[tuple[str, str], int]:
    """`(owner, kind)` -> the place among the fetches (`Asked.order`) of the last write of the copy under that owner;
    `by_id` and the kind -> the same of the copy by the ID."""
    found = getattr(context, WROTE, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, WROTE, found)
    return cast(dict[tuple[str, str], int], found)


def by_id(record_id: str) -> str:
    """The name of the copy by the ID in `wrote`: no owner's, whatever ID a record has (`_record_lock`)."""
    return f"record:{record_id}"


def confirmed(context: Any, copy: str, kind: str, asked: Asked) -> None:
    """The hub still answered the `copy`'s record to the read `asked`: the copy counts as written when that read began,
    never later, so a list asked for since then may still say that it is gone."""
    writes = _writes(context)
    writes[copy, kind] = max(writes.get((copy, kind), 0), asked.order)


def wrote(context: Any, copy: str, kind: str) -> None:
    """This device writes the `copy` now: the one under an owner, or `by_id`. Only that, or an answer of the hub that
    its record stands (`confirmed`), says that a copy is newer than a list of the owner; what this
    device learnt of the record by its other copy (`settled`) does not. In the transaction of the write, so whoever
    judges the copy meanwhile takes it for the newer one and asks the hub."""
    _writes(context)[copy, kind] = asking(context).order


def wrote_after(context: Any, copy: str, kind: str, asked: Asked) -> bool:
    """This device wrote the `copy` (`wrote`) after the fetch `asked` began."""
    return _writes(context).get((copy, kind), 0) > asked.order


DROPPED = "credentials_dropped"


def _dropped(context: Any) -> dict[tuple[str, str], int]:
    """`(record ID, kind)` -> the place among the fetches (`Asked.order`) at which this device learnt last that the
    record is gone."""
    found = getattr(context, DROPPED, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, DROPPED, found)
    return cast(dict[tuple[str, str], int], found)


def dropped(context: Any, record_id: str, kind: str) -> None:
    """This device learns now that the subscription record is gone: no read of it that began before enters a cache
    (`_passed_by`). Before its copies are deleted, or in that very transaction: both take the record's lock, so an
    answer is either cached by then and deleted, or it is judged with this in mind."""
    _dropped(context)[record_id, kind] = asking(context).order


Held = list[tuple[Mapping[str, Any], Asked]]
"""The logins this device is about to cache, each with the start of its fetch or of its own write (`storing`)."""


@asynccontextmanager
async def storing(context: Any, *, own: bool = False) -> AsyncIterator[Held]:
    """Around a fetch, or a write of this device's `own`, and outside its locks: the block names each login right before
    it is cached. A deletion this device learnt while the hub answered or the transaction ended saw no copy of that
    login, so it leaves again here (`_left_behind`), also when the block is cancelled at any place. A write the hub
    refused as `version_conflict` stored no login, so the block takes its name back. After a fetch that
    ends without an error nothing is left to do: it asked `left_out`."""
    held: Held = []
    try:
        yield held
    except BaseException:
        await finished(_left_behind(context, held, own=own))
        raise
    if own:
        for reading in await finished(_left_behind(context, held, own=own)):
            await reading()


async def _left_behind(context: Any, held: Held, *, own: bool) -> list[Callable[[], Awaitable[object]]]:
    """Recall each login of `held` whose record this device learnt to be gone since the fetch or the write began
    (`_gone_since`). After a fetch that was cut short an empty list nobody proved yet counts too: its reader found no
    copy here, so it asked for no proof, and nobody else would; a login that is still there comes back with the read of
    the owner at the next reconcile. The first version of an own write leaves as well, but the deletion may be the one
    of the record before it, stored again under its ID: only the hub can tell, so the answered reads put it back at once
    (`_read_again`). After such a list an own write stays, and the owner is only read again.
    A failure is logged: the caller raises what ended the block, and the owner is read again."""
    again: list[Callable[[], Awaitable[object]]] = []
    for record, asked in held:
        if _generation_id(record) is None:
            continue
        gone = _gone_since(context, record, asked)
        maybe = gone or unlisted(context, record, asked, unproven=True)
        if maybe:
            unread(context).add(str(record["header"]["owner"]))
        if gone or (maybe and not own):
            try:
                left = await recall(context, record)
            except Exception as exc:
                _line(context, f"recall_failed id={record['header']['id']} error={type(exc).__name__}")
                continue
            if own and record["header"]["version"] == 1:
                again += [functools.partial(_read_again, context, record, primary=primary) for primary in left]
    return again


async def _read_again(context: Any, record: Mapping[str, Any], *, primary: bool) -> None:
    """Read the login a write of this device stored and `recall` took back, into the cache it left. A failure is
    logged: the owner is read again with the next reconcile."""
    from agent_runner.credentials import subscriptions  # noqa: PLC0415 - it imports this module

    header = record["header"]
    owner, record_id, kind = str(header["owner"]), str(header["id"]), str(header["kind"])
    try:
        await (fetch(context, owner, kind) if primary else subscriptions.fetch(context, record_id, kind))
    except Exception as exc:
        _line(context, f"read_again_failed id={record_id} error={type(exc).__name__}")


async def recall(context: Any, record: Mapping[str, Any]) -> list[bool]:
    """The subscription login `record` leaves both caches, with the listeners of a purge: exactly this login, by its
    signature, so one that was stored meanwhile stays. Each cache on its own: a failure at one keeps the login in no
    other one, and is raised afterwards. The caches it left: True for the one under the owner, False for the one by
    the ID.
    A copy of the record it superseded leaves before it (`_purge_outranked`): a held withdrawal counts whatever clock
    signed it, one that left by its time alone (`superseded`), so the release it withdrew would serve again. The owner
    is read again, which brings the present login back. When such a copy cannot leave, the login stays as well: it is
    what keeps the copy from serving. One the hub serves only after that look is the present login (`former`), and an
    answer to an earlier read enters no cache (`_passed_by`)."""
    header, sig, left, failures = record["header"], signature(record), list[bool](), list[Exception]()
    if sig is None:
        return left
    await _purge_outranked(context, record)
    for primary in (True, False):
        try:
            found = await _purge_login(context, header, sig, primary=primary)
        except Exception as exc:
            failures.append(exc)
        else:
            left += [primary] if found else []
    if failures:
        raise failures[0]
    return left


async def _purge_login(context: Any, header: Mapping[str, Any], sig: str, *, primary: bool) -> bool:
    """The login with the signature `sig` of the record of `header` leaves one cache, with the listeners of a purge;
    whether it was there."""
    from agent_runner.credentials import subscriptions  # noqa: PLC0415 - it imports this module

    if primary:
        return await purge(context, str(header["owner"]), str(header["kind"]), sig=sig)
    return await subscriptions.purge(context, str(header["id"]), str(header["kind"]), sig=sig)


async def _purge_outranked(context: Any, record: Mapping[str, Any]) -> None:
    """The copies of the subscription `record` leave both caches that it supersedes while a cache holds it. Each is
    looked for in both: a primary record of the first program may lie in the cache by the ID (`Known.primary` names the
    record, not its cache)."""
    header = record["header"]
    async with session(context.pool) as conn:
        known = await _known(conn, str(header["id"]), str(header["kind"]))
    with_it = replace_fields(known, held=[*known.held, header])
    for one in known.records:
        sig = signature(one)
        if sig is not None and sig != signature(record) and with_it.superseded(one["header"]):
            for primary in (True, False):
                await _purge_login(context, one["header"], sig, primary=primary)


def _gone_since(context: Any, record: Mapping[str, Any], asked: Asked) -> bool:
    """This device learnt after `asked` that the subscription `record` is gone, by a `404` (`dropped`) or by a list
    (`unlisted`)."""
    header = record["header"]
    late = _dropped(context).get((str(header["id"]), str(header["kind"])), 0) > asked.order
    return late or unlisted(context, record, asked)


LISTED = "credentials_listed"


@dataclass
class Lists:
    """What the hub's lists of an owner's records of one kind say about a read that is under way."""

    named: list[tuple[int, frozenset[str]]] = field(default_factory=list)
    """By the place among the fetches (`Asked.order`) at which a list came: the IDs that this list and every later one
    name. So a list that arrives late never hides what another one left out, whichever of them the hub made last. Of
    two neighbours with the same IDs only the later one is kept, and the sets only grow from one to the next, so there
    are never more of them than IDs in the last one, and one."""
    unproven: int = 0
    """The place of the last empty list nobody proved yet (`subscriptions._served`), 0 for none."""

    def add(self, order: int, ids: frozenset[str]) -> None:
        kept = [(at, names & ids if at < order else names) for at, names in self.named]
        later = [names for at, names in kept if at > order]
        kept.append((order, ids & later[0] if later else ids))
        kept.sort(key=lambda one: one[0])
        after = [names for _, names in kept[1:]]
        self.named = [one for one, following in zip(kept, [*after, None], strict=True) if one[1] != following]

    def leaves_out(self, record_id: str, asked: Asked) -> bool:
        """A list that came after the fetch `asked` began does not name the record."""
        names = next((names for at, names in self.named if at > asked.order), None)
        return names is not None and record_id not in names


def _lists(context: Any) -> dict[tuple[str, str], Lists]:
    """`(owner, kind)` -> what the lists of the owner's records said (`Lists`)."""
    found = getattr(context, LISTED, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, LISTED, found)
    return cast(dict[tuple[str, str], Lists], found)


def listed(context: Any, owner: str, kind: str, ids: Iterable[str], *, proven: bool = True) -> int:
    """The hub answered now that the owner's records of `kind` are exactly `ids`; the place of the list among the
    fetches. Before the caches are looked at for what the list no longer names: a record that is being read is in none
    of them yet (`unlisted`). Not `proven`: an empty list of a kind the hub may not serve, until `proved`."""
    order = asking(context).order
    found = _lists(context).setdefault((owner, kind), Lists())
    if proven:
        found.add(order, frozenset(ids))
    else:
        found.unproven = order
    return order


def proved(context: Any, owner: str, kind: str, order: int) -> None:
    """The hub serves the `kind`: the empty list that came at `order` (`listed`) says that the owner has no record."""
    found = _lists(context).setdefault((owner, kind), Lists())
    found.add(order, frozenset())
    if found.unproven == order:
        found.unproven = 0


def unlisted(context: Any, record: Mapping[str, Any], asked: Asked, *, unproven: bool = False) -> bool:
    """A list of the owner that came after the fetch `asked` began does not name the subscription `record`: the answer
    may be from before its deletion. One stored after the list was made is refused as well and costs one more read.
    With `unproven` an empty list that proves nothing yet counts too: enough to refuse an answer, which leaves every
    copy as it is (`_passed_by`), never to purge one (`left_out`)."""
    header = record["header"]
    found = _lists(context).get((str(header["owner"]), str(header["kind"])))
    if found is None:
        return False
    return found.leaves_out(str(header["id"]), asked) or (unproven and found.unproven > asked.order)


async def left_out(context: Any, record: Mapping[str, Any], asked: Asked) -> bool:
    """`unlisted` once more when the answer is cached, outside the lock of the fetch: whoever judged a list that came in
    between did not see the copy, so the fetch purges it, with the listeners of a purge. For an empty list nobody proved
    yet the proof is asked for here: without it the login stays, and the owner is read with the next reconcile."""
    if unlisted(context, record, asked):
        return True
    if not unlisted(context, record, asked, unproven=True):
        return False
    from agent_runner.credentials import subscriptions  # noqa: PLC0415 - it imports this module

    owner, kind = str(record["header"]["owner"]), str(record["header"]["kind"])
    order = _lists(context)[owner, kind].unproven
    unread(context).add(owner)
    if not await subscriptions._served(context, owner, kind):
        return unlisted(context, record, asked)
    proved(context, owner, kind, order)
    return True


def _verified(context: Any) -> dict[tuple[str, str], int]:
    """`(record ID, kind)` -> the last fetch (`Asked.order`) that was answered with a record that verifies."""
    found = getattr(context, VERIFIED, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, VERIFIED, found)
    return cast(dict[tuple[str, str], int], found)


def answered(context: Any, key: str, record_id: str, kind: str, asked: Asked) -> None:
    """The fetch `asked` under `key` was answered with a record `record_id` that verifies: no refusal of an earlier
    fetch stands any more, neither one under `key` nor one of the same record under its other key."""
    refused(context).pop((key, kind), None)
    seen = _verified(context)
    seen[record_id, kind] = max(asked.order, seen.get((record_id, kind), 0))
    _supersede(context, record_id, kind, asked.order)


def _supersede(context: Any, record_id: str, kind: str, order: int, *, but: Refusal | None = None) -> None:
    """Drop the refusals of the record from before the fetch `order`, except those of the same login as `but`. What is
    cached under such a key may still be the login before it, and nobody asks for it again on account of the refusal:
    the owner is read again with the next reconcile (`unread`)."""
    for key, found in list(refused(context).items()):
        same = but is not None and (found.version, found.sig) == (but.version, but.sig)
        if (found.id, key[1]) == (record_id, kind) and found.order < order and not same:
            del refused(context)[key]
            unread(context).add(found.owner)


def refused(context: Any) -> dict[tuple[str, str], Refusal]:
    """`(owner, kind)` of a primary record or `(record ID, kind)` of a further one -> its last fetch that was refused,
    until one is not. Kept in memory: a restart of the runner forgets it."""
    found = getattr(context, REFUSED, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, REFUSED, found)
    return cast(dict[tuple[str, str], Refusal], found)


def note_refused(
    context: Any, key: str, owner: object, kind: str, record: object, *, code: str, asked: Asked | None = None
) -> None:
    """Keep the refused record under `key` (`refused`) with the ID and the version its header names, its signature and
    the fetch it was `asked` with. Not one that is older than the cached one (`version_conflict`): that verifies, and
    this device holds a newer one. Not one either that a later fetch of the same record has already gone beyond."""
    if code == "version_conflict":
        return
    try:
        header = credential_format.check_header(record.get("header") if isinstance(record, dict) else None)
    except CryptoError:
        return
    if (header["owner"], header["kind"]) != (owner, kind):
        return
    version, record_id = cast(int, header["version"]), str(header["id"])
    found = Refusal(str(owner), record_id, version, sig=signature(record))
    if asked is not None:
        found.order, found.at = asked.order, asked.at
        later = [other for (_, of), other in refused(context).items() if (other.id, of) == (record_id, kind)]
        if _verified(context).get((record_id, kind), 0) > asked.order or any(
            other.order > asked.order and (other.version, other.sig) != (version, found.sig) for other in later
        ):
            unread(context).add(found.owner)  # what is cached under `key` may be the login before it (`_supersede`)
            return
        refused(context).pop((key, kind), None)
        _supersede(context, record_id, kind, asked.order, but=found)
    refused(context)[key, kind] = found


async def again(context: Any, owner: str, kind: str) -> tuple[int, dict[str, Any]] | None:
    """Fetch the owner's record and answer the cached one (`cached`), None when there is none."""
    if await fetch(context, owner, kind) is None:
        return None
    async with session(context.pool) as conn:
        return await cached(conn, owner, kind)


OWED = "credentials_owed"


def owed(context: Any) -> dict[tuple[str, str], str]:
    """What a change notice of the hub still owes a read of the subscription records by ID: `(owner, kind)` until the
    owner's list was read, then `(record ID, kind)` of each record it named until that one was read; the value is the
    owner. An older hub's list names versions alone, so only the read tells a record that was stored again at its former
    version; a list with signatures settles a record this device holds without one (`subscriptions.sync_listed`). One
    read of each record per notice. Kept in memory, as `unread`."""
    found = getattr(context, OWED, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, OWED, found)
    return cast(dict[tuple[str, str], str], found)


UNREAD = "credentials_unread"


def unread(context: Any) -> set[str]:
    """The owners of whose records a read failed that may succeed later. The hub clears its change notice with a list,
    before the listed records are read, so this device itself reads them again: the reconcile step `credentials` takes
    these owners like those the hub names. Kept in memory: a restart of the runner forgets them."""
    found = getattr(context, UNREAD, None)
    if not isinstance(found, set):
        found = set()
        setattr(context, UNREAD, found)
    return cast(set[str], found)


def passing(exc: Exception) -> bool:
    """The hub was not reached or could not answer now; any other refusal, and a record that does not verify, would fail
    again."""
    if isinstance(exc, HubRefusal):
        return exc.status >= 500 or exc.status == 429
    return isinstance(exc, HubTransportError)


def read_failed(context: Any, owner: str, exc: Exception) -> bool:
    """Note the owner in `unread` when the failure passes (`passing`; True)."""
    if passing(exc):
        unread(context).add(owner)
        return True
    return False


async def refresh_owner(context: Any, owner: str, kinds: tuple[str, ...] = KINDS) -> None:
    """Re-read every kind of the owner (`kinds`: those of an organization, `ORG_KINDS`); a failing kind is logged and
    noted (`read_failed`), and the others are still read."""
    for kind in kinds:
        try:
            await fetch(context, owner, kind)
        except Exception as exc:
            detail = f" code={exc.code}" if isinstance(exc, (HubRefusal, RecordRefused)) else ""
            _line(context, f"refresh_failed owner={owner} kind={kind} error={type(exc).__name__}{detail}")
            read_failed(context, owner, exc)


async def _key(context: Any, owner: str, epoch: int) -> bytes:
    async with session(context.pool) as conn:
        key = await load_scope_key(conn, _sync(context).storage_key, CRED, owner, epoch)
    if key is None:
        raise CredentialUnavailable("key_missing")
    return key


@asynccontextmanager
async def opened(context: Any, owner: str, kind: str) -> AsyncIterator[dict[str, Any]]:
    """The decrypted body of the owner's credential for the duration of the block (fetched first when not cached)."""
    async with opened_header(context, owner, kind) as (_header, body):
        yield body


@asynccontextmanager
async def opened_present(context: Any, owner: str, kind: str) -> AsyncIterator[tuple[dict[str, Any], dict[str, Any]]]:
    """`(record, body)` of the owner's credential as the hub holds it now, for the duration of the block: read anew from
    the hub, never the cached copy, which may be of a record the owner removed or replaced since."""
    try:
        record = await fetch(context, owner, kind)
    except RecordRefused:
        raise CredentialUnavailable("invalid") from None
    if record is None:
        raise CredentialUnavailable("missing")
    body = await _open(context, owner, kind, record)
    try:
        yield record, body
    finally:
        body.clear()


@asynccontextmanager
async def opened_header(context: Any, owner: str, kind: str) -> AsyncIterator[tuple[dict[str, Any], dict[str, Any]]]:
    """`(header, body)` of the owner's credential for the duration of the block: the header of the very record the body
    was opened from (its ID and version), never a second read of the cache that a fetch may have moved."""
    async with opened_copy(context, owner, kind) as (record, body):
        yield cast(dict[str, Any], record["header"]), body


@asynccontextmanager
async def opened_copy(context: Any, owner: str, kind: str) -> AsyncIterator[tuple[dict[str, Any], dict[str, Any]]]:
    """`opened_header` with the whole sealed record, `(record, body)`. A subscription this device knows a newer login of
    (`superseded`), whose release may be withdrawn, is read anew; `CredentialUnavailable("invalid")` while the hub still
    answers a former login, or no answer comes. The opened login is judged once more, whether it was held or read: the
    cache of the records by their ID may hold a newer one, and another read may have brought one, or the deletion of
    the record, while it was opened (`serves`)."""
    async with session(context.pool) as conn:
        found = await cached(conn, owner, kind)
        behind = found is not None and kind in SUBSCRIPTION_KINDS and await superseded(conn, found[1])
    held = None if found is None or behind else found[1]
    try:
        record = held if held is not None else await fetch(context, owner, kind)
    except RecordRefused:
        raise CredentialUnavailable("invalid") from None
    except (HubRefusal, HubTransportError):
        if not behind:
            raise
        raise CredentialUnavailable("invalid") from None
    if record is None:
        raise CredentialUnavailable("missing")
    body = await _open(context, owner, kind, record)
    try:
        if kind in SUBSCRIPTION_KINDS:
            async with session(context.pool) as conn:
                if not await serves(conn, record):
                    raise CredentialUnavailable("invalid")
        yield record, body
    finally:
        body.clear()


async def _open(context: Any, owner: str, kind: str, record: object) -> dict[str, Any]:
    """The decrypted body of a record (verified first); `CredentialUnavailable("invalid")` when it does not open."""
    try:
        header, author = await verify_record(context, owner, kind, record)
    except RecordRefused:
        raise CredentialUnavailable("invalid") from None
    key = await _key(context, owner, cast(int, header["epoch"]))
    try:
        body = parse_json(credential_format.open_credential(key, cast(dict[str, Any], record), author))
    except CryptoError:
        raise CredentialUnavailable("invalid") from None
    if not isinstance(body, dict):
        raise CredentialUnavailable("invalid")
    return body


async def open_record(context: Any, owner: str, kind: str, record: object) -> dict[str, Any]:
    """The decrypted body of a given record of the owner (verified first; a pending renewal's or the record it
    replaces, `quota.program_renewal`); `CredentialUnavailable("invalid")` when it does not open."""
    return await _open(context, owner, kind, record)


async def put_renewal(
    context: Any,
    owner: str,
    kind: str,
    record: Mapping[str, Any],
    expected_version: int,
    *,
    sig: str | None,
    sealed: Mapping[str, object] | None = None,
    renewed: bool = False,
    words: Mapping[str, Any] | None = None,
) -> int | None:
    """Write `record` - sealed by the caller as version `expected_version + 1` - as the renewal of the owner's
    subscription login by the one renewing device, without a request: `PUT /v1/device/credentials/{owner}/{kind}`
    with `{record, expected_version, renewal: true}` - the first program's renewal write on
    `/v1/device/subscriptions/{id}` (`subscriptions.put_sealed` with `request_id` None) with the one field this endpoint
    needs, since a write without a request was never valid on it (`contracts/api/device-credential-put.request.json`,
    `contracts/changes/second-program-direct-access.md`). The stored version (cached at once), None after
    `version_conflict` (the caller reads the current record and decides); any other refusal is
    `CredentialUnavailable("refused", code)`, transport errors propagate. `sig`: the signature of the record it replaces
    (`send_expecting`). `sealed`: the address fields (`addresses.sealed`) of a login the platform made itself
    (`login.unattended`), by which the hub tells it from a renewal, as at a further record. `renewed`: the provider
    gave this login (`send_expecting`); a mark of a refused renewal goes without it. `words`: the sealed login whose
    words it keeps (`checked`); None as well when a newer login or a reset overtook the sealed record."""
    from agent_runner.credentials import addresses  # noqa: PLC0415 - it imports this module

    body_out = {"record": dict(record), "expected_version": expected_version, "renewal": True, **(sealed or {})}
    send = checked(
        context, functools.partial(_sync(context).client.request, "PUT", _target(owner, kind)), record, sig, words
    )
    # the write and its caching under the record's fetch lock (`_fetch_lock`), as a fetch: a fetch that read the hub
    # before this write never caches its answer after it
    async with storing(context, own=True) as held, _fetch_lock(context, owner, kind):
        before = await before_write(context, record, held)
        try:
            write = functools.partial(addresses.write, send, owner=owner)
            answer = await send_expecting(write, body_out, sig, renewed=renewed)
        except _Overtaken:
            return None
        except HubRefusal as refusal:
            if refusal.code == "version_conflict":
                held.clear()  # the hub stored nothing: a login stored again meanwhile stays (`recall`)
                return None
            raise CredentialUnavailable("refused", refusal.code) from None
        stored = answer.get("version")
        if not isinstance(stored, int) or isinstance(stored, bool) or stored < 1:
            raise CredentialUnavailable("refused", "response_invalid")
        await _written(context, owner, kind, stored, record, before=before)
    _line(context, f"stored owner={owner} kind={kind} version={stored} renewal=true")
    await _stored(context, owner, kind)
    return stored


async def newest_epoch(context: Any, owner: str) -> int | None:
    """The newest `CK` epoch of the owner this device holds and may seal under (not one only a former agent of the
    owner wrapped, `orgs.keys.FORMER_AGENT`)."""
    async with session(context.pool) as conn:
        return (await newest_held(conn, CRED)).get(owner)


async def seal(
    context: Any,
    owner: str,
    kind: str,
    record_id: str,
    *,
    version: int,
    body: Mapping[str, object],
    over: str | None = None,
) -> dict[str, Any]:
    """`body` sealed as version `version + 1` of the record `record_id` of `kind` under the newest `CK` epoch this
    device holds (author this device); `CredentialUnavailable("key_missing")` without one. Used by the writers that
    address a record by its ID (`subscriptions.seal`, `mail.oauth`). `over`: `sealer`."""
    return (await sealer(context, owner, kind, record_id, version=version, over=over))(body)


async def sealer(context: Any, owner: str, kind: str, record_id: str, *, version: int, over: str | None = None) -> Seal:
    """What seals a body as `seal` does, with the key and the identity read now: a renewal asks for it before its
    request to the provider, so nothing it needs can be missing once the answer holds the only copy of a new login.
    A subscription is never signed at a time before a login of it this device knows (`Known.signed_at`): the clock of
    that author may be ahead of this device's, and the login would then look like one stored again after this one
    (`former`).
    No subscription releases more than the newest login this device knows of it at the written version or above, in
    either cache or gone from one (`narrowed`): the hub had served a former version then, whose release its owner may
    have withdrawn. That holds for every writer, a login as well as a renewal, a mark or a new seal of the same body.
    `over`: the signature of the very login the write replaces. Only that one, signed after a login that left, proves
    that its author knew of it (`Known.replaced`); without it every login in mind binds."""
    sync, identity = _sync(context), context.identity
    epoch = await newest_epoch(context, owner)
    if epoch is None:
        raise CredentialUnavailable("key_missing")
    key = await _key(context, owner, epoch)
    signed = time_text(sync.wall())
    narrow: Callable[[Mapping[str, object]], dict[str, object]] = _as_it_is
    if kind in SUBSCRIPTION_KINDS:
        async with session(context.pool) as conn:
            known = await _known(conn, record_id, kind)
        signed = known.signed_at(signed, version + 1, over)
        binding = known.binding(version + 1, over) if version > 0 else []
        narrow = await _narrowing(context, owner, kind, known, binding) or _as_it_is
    header = credential_format.new_header(
        id=record_id,
        owner=owner,
        kind=kind,
        version=version + 1,
        epoch=epoch,
        author=identity.device.device_id,
        ts=signed,
    )
    signing = identity.keys.signing_key()

    def sealed(body: Mapping[str, object]) -> dict[str, Any]:
        plain = body_json(narrow(body))
        return cast(dict[str, Any], credential_format.seal_credential(key, header, plain, signing))

    return sealed


def _as_it_is(body: Mapping[str, object]) -> dict[str, object]:
    return dict(body)


async def _narrowing(
    context: Any, owner: str, kind: str, known: Known, binding: Sequence[Mapping[str, Any]]
) -> Callable[[Mapping[str, object]], dict[str, object]] | None:
    """What takes from a body every release a held login of `binding` does not name (`narrowed`); None without one. All
    of them count, not the one signed last alone: the author of a withdrawal may have had a clock that was behind. When
    the one signed last left without a copy, nothing is released. A body that names no use stays without one while the
    logins before the last one take nothing from what it allows."""
    if not binding:
        return None
    copies = zip(known.records, known.primary, strict=True)
    held = [(record, primary) for record, primary in copies if record["header"] in binding]
    steps = [(await _words_of(context, owner, kind, record), primary, record["header"]) for record, primary in held]
    if all(header != binding[0] for _words, _primary, header in steps):
        steps.append((None, False, binding[0]))

    def narrow(body: Mapping[str, object]) -> dict[str, object]:
        plain = dict(body)
        for words, primary, header in steps:
            found = narrowed(owner, kind, words, plain, primary=primary)
            without = allowed(owner, kind, plain, primary=primary)
            if "use" in plain or header == binding[0] or found.get("use") != common_use(without, without):
                plain = found
        return plain

    return narrow


async def _words_of(context: Any, owner: str, kind: str, record: Mapping[str, Any] | None) -> dict[str, object] | None:
    """What decides for whom a held record serves (`narrowed`): its body's `use`, name and note, each only when it is
    there; None when no copy is held or it does not open."""
    if record is None:
        return None
    try:
        body = await _open(context, owner, kind, record)
    except CredentialUnavailable:
        return None
    try:
        return {word: body[word] for word in ("use", "name", "note") if word in body}
    finally:
        body.clear()


def narrowed(
    owner: str, kind: str, newest: Mapping[str, object] | None, body: Mapping[str, object], *, primary: bool
) -> dict[str, object]:
    """`body` with no more release than the `newest` login of the record names too (`common_use`); without a copy of
    that login it releases nothing to anybody else (`own_use`). A `use` neither names stays absent: absent and null are
    not the same. Where only one of the two names none, that one says what it allows without it (`allowed`):
    `primary` tells whether the record is held as its owner's primary one."""
    if newest is None:
        return {**body, "use": own_use(owner, body["use"])} if "use" in body else dict(body)
    if "use" not in body and "use" not in newest:
        return dict(body)
    one, other = (allowed(owner, kind, words, primary=primary) for words in (body, newest))
    return {**body, "use": common_use(one, other)}


def allowed(owner: str, kind: str, body: Mapping[str, object], *, primary: bool) -> object:
    """The use `body` names. Without one a primary record serves the own sessions of its owner where
    `model.operator.serves_owner` says so, and that permission is all it allows; a further one is measured only."""
    from agent_runner.model import operator  # noqa: PLC0415 - it imports the credentials

    if "use" in body or not primary or not operator.serves_owner(owner, kind, body):
        return body.get("use")
    return {"pool": False, "orgs": [owner]}


def common_use(first: object, second: object) -> dict[str, object]:
    """What both sealed uses release; nothing where one of the two is missing, null or out of the form of its contract,
    which releases nothing by itself either (`operator.in_form`)."""
    from agent_runner.model import operator  # noqa: PLC0415 - it imports the credentials

    if not operator.in_form(first) or not operator.in_form(second):
        return {"pool": False, "orgs": []}
    one, other = cast(Mapping[str, Any], first), cast(Mapping[str, Any], second)
    return {"pool": one["pool"] and other["pool"], "orgs": [org for org in one["orgs"] if org in other["orgs"]]}


def own_use(owner: str, use: object) -> dict[str, object]:
    """What the sealed `use` allows its owner alone: no release, only the permission for the own sessions."""
    return common_use(use, {"pool": False, "orgs": [owner]})


ANOTHER_RECORD = "request_invalid"
"""The hub's refusal of a write by kind whose record is not the stored one (`agent_hub.credentials.records`)."""


@dataclass
class ReadFirst:
    """The record a write read first, over all its attempts: a later attempt that finds another record in its place is
    refused (`ANOTHER_RECORD`) and writes nothing, since this write was never meant for that one. An attempt that finds
    none creates a record."""

    read: bool = False
    id: str | None = None
    words: Mapping[str, Any] | None = None
    """The sealed login whose words this attempt keeps (`checked`), None when it keeps none."""

    def hold(self, version: int, record_id: str) -> None:
        """`version`, `record_id`: what this attempt read; version 0 without a record."""
        found = record_id if version > 0 else None
        if not self.read:
            self.read, self.id = True, found
        elif found is not None and found != self.id:
            raise CredentialUnavailable("refused", ANOTHER_RECORD)


async def current_slot(context: Any, owner: str, kind: str) -> tuple[int, str, str | None]:
    """`(version, record ID, signature)` of the hub's current record (`current_record`), `(0, new ID, None)` without
    one."""
    record = await current_record(context, owner, kind)
    if record is None:
        return 0, uuid7(), None
    header = record["header"]
    return cast(int, header["version"]), str(header["id"]), signature(record)


async def current_record(context: Any, owner: str, kind: str) -> dict[str, Any] | None:
    """The hub's current record, None without one. Only the header form is checked: its values only feed
    `expected_version` and `expected_sig` (checked by the hub) and the ID of the replacing record, so a record whose
    author can no longer be verified (e.g. a removed device) does not block a new connection. Who reads its body opens
    exactly this record (`open_record`), which verifies it."""
    # the read and the purge of a `404` under the record's fetch lock, like a fetch: a record a fetch or write cached
    # after this read is never deleted by it; the purge's listeners run after the lock
    answer: Mapping[str, Any] | None = None
    purged: list[Gone] = []
    try:
        async with _fetch_lock(context, owner, kind):
            try:
                answer = await _sync(context).client.request("GET", _target(owner, kind))
            except HubRefusal as refusal:
                if refusal.status != 404:
                    raise
                await finished(_ended(context, owner, kind, purged))
    finally:
        for gone in purged:
            await finished(_purged(context, owner, kind, gone.record_id))
    return None if answer is None else in_form(answer.get("record"))


async def replaceable(context: Any, owner: str, kind: str) -> tuple[dict[str, Any] | None, bool]:
    """The record a login of the owner replaces, None without one, and whether it is a former one: this device refused
    it, as a rollback for example, or took it into the owner's cache while it knows of a newer login from the other
    cache or from one that left (`superseded`). The login then takes over nothing on the word of that record alone,
    which may name a release its owner withdrew. A refused one is exactly the refused one, not what a second read
    brings: a record stored since then has another signature, so the hub refuses the write, and the next attempt reads
    that one. `CredentialUnavailable` for one without the form of a record (`in_form`)."""
    try:
        record = await fetch(context, owner, kind)
    except RecordRefused as refused:
        return in_form(refused.record), True
    if record is None or kind not in SUBSCRIPTION_KINDS:
        return record, False
    async with session(context.pool) as conn:
        return record, await superseded(conn, record)


def in_form(record: object) -> dict[str, Any]:
    """The `record` of the hub once its header has the form of one (`current_record`), else `CredentialUnavailable`."""
    try:
        credential_format.check_header(record.get("header") if isinstance(record, dict) else None)
    except CryptoError:
        raise CredentialUnavailable("invalid") from None
    return cast(dict[str, Any], record)


async def _transient[T](
    context: Any, call: Callable[[], Awaitable[T]], delays: Sequence[float], sleep: Sleep | None, step: str
) -> T:
    """`call()`, sent again after each of `delays` while it fails with `hub_unreachable` (module docstring)."""
    attempt = 0
    while True:
        try:
            return await call()
        except HubTransportError as error:
            if error.reason != "hub_unreachable" or sleep is None or attempt == len(delays):
                raise
            _line(context, f"store_retry step={step} attempt={attempt + 1} {error.describe()}")
            await sleep(delays[attempt])
            attempt += 1


async def _request(
    context: Any,
    owner: str,
    kind: str,
    record_id: str,
    *,
    version: int,
    body: Mapping[str, object],
    request_id: str,
    over: str | None,
) -> dict[str, Any]:
    """The request of `put` that writes `body` as version `version + 1`: a login of an agent program carries its
    account's address in the record and sealed beside it (`addresses.named`, `addresses.sealed`)."""
    from agent_runner.credentials import addresses  # noqa: PLC0415 - it imports this module

    login = kind in addresses.KINDS
    if login:
        body = await addresses.named(context, kind, body)
    record = await seal(context, owner, kind, record_id, version=version, body=body, over=over)
    out: dict[str, Any] = {"record": record, "expected_version": version, "request_id": request_id}
    if login:
        out |= await addresses.sealed(context, record, str(body["email"]), body)
    return out


async def put(
    context: Any,
    owner: str,
    kind: str,
    body: Mapping[str, object],
    request_id: str,
    *,
    delays: Sequence[float] = (),
    sleep: Sleep | None = None,
    slot: Slot | None = None,
    first: ReadFirst | None = None,
) -> int:
    """Write the owner's credential as this device (answering request `request_id`); the stored version. `delays` and
    `sleep` repeat a read or write lost in transport; `slot` reads the current record and builds the body on every
    attempt instead of `body` (module docstring). Every attempt writes over the record the first one read
    (`ReadFirst`), or that its caller read before (`first`)."""
    from agent_runner.credentials import addresses  # noqa: PLC0415 - it imports this module

    first = first or ReadFirst()
    send = functools.partial(_sync(context).client.request, "PUT", _target(owner, kind))
    if await newest_epoch(context, owner) is None:
        raise CredentialUnavailable("key_missing")
    for _attempt in range(PUT_ATTEMPTS):
        built = body
        if slot is None:
            version, record_id, sig = await _transient(
                context, lambda: current_slot(context, owner, kind), delays, sleep, "read"
            )
        else:
            version, record_id, sig, built = await _transient(context, slot, delays, sleep, "read")
        first.hold(version, record_id)
        body_out = await _request(
            context, owner, kind, record_id, version=version, body=built, request_id=request_id, over=sig
        )
        held_send = checked(context, send, body_out["record"], sig, first.words)
        # the write and its caching under the record's fetch lock (`_fetch_lock`), as a fetch: a fetch that read the
        # hub before this write never caches its answer after it; the slot's read stays outside (the lock is no
        # re-entrant one, and `slot` may fetch)
        answer: Mapping[str, Any] | None
        # the version the hub stored, an `int` once checked; None after a `version_conflict` (set inside the lock, read
        # after it: an `async with` may in principle swallow an exception, so a narrowing inside does not hold outside)
        stored: int | None = None
        async with storing(context, own=True) as held, _fetch_lock(context, owner, kind):
            before = await before_write(context, body_out["record"], held)
            try:
                write = functools.partial(addresses.write, held_send, owner=owner)
                answer = await _transient(
                    context, functools.partial(send_expecting, write, body_out, sig), delays, sleep, "write"
                )
            except _Overtaken:
                answer = None
            except HubRefusal as refusal:
                if refusal.code != "version_conflict":
                    raise CredentialUnavailable("refused", refusal.code) from None
                held.clear()  # the hub stored nothing: a login stored again meanwhile stays (`recall`)
                answer = None
            if answer is not None:
                found = answer.get("version")
                if not isinstance(found, int) or isinstance(found, bool) or found < 1:
                    raise CredentialUnavailable("refused", "response_invalid")
                stored = found
                await _written(context, owner, kind, stored, body_out["record"], before=before)
        if stored is None:
            continue  # `version_conflict`: the slot is read again, outside the lock
        _line(context, f"stored owner={owner} kind={kind} version={stored}")
        await _stored(context, owner, kind)
        return stored
    raise CredentialUnavailable("refused", "version_conflict")
