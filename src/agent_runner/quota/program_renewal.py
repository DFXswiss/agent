"""Renewal of the owner's subscription login of the second agent program (`openai_subscription`; owner decision of
2026-12-14: renewed exactly like the first program's logins, ADR-092 section 2 and `quota.renewal`, item MQ-51). An
owner is a user or an organization that holds the record (ADR-1882 as amended on 2026-12-21, ADR-1892 section 6 as
amended): the hub names an organization in `quota_poll_owners` to the device it elects (only central executors once
one holds the organization's credential key, `agent_hub.usage.polling`) and takes the renewal write of its record by
the rule of its first-program subscriptions (ADR-1882 amendment of 2026-12-23,
`agent_hub.credentials.renewal.may_renew`), and `cache` keys the record and its `cred` scope by the
owner's ID, so the record is opened and sealed under the organization's key.

**One renewing party.** The provider rotates the refresh token with every renewal, so two devices that renew the same
login would revoke each other's tokens. As for the first program's subscriptions, only the device the hub
names for the owner in `quota_poll_owners` renews (`further.owners`; task `quota`, `ProgramRenewer.tick`), and only
towards a hub that accepts the renewal write (`subscriptions.api >= RENEWAL_API`): **the provider is never asked to
rotate a token while the write path does not exist.** That device is an ordinary runner until a central executor
measures the owner (ADR-538 step P2), then the central executor alone: the hub names no other one.

For each such owner, the steps of `quota.renewal`, applied to the owner record `PUT /v1/device/credentials/{owner}/
openai_subscription`:

1. **Pending first.** A renewal this device stored but the hub has not confirmed (the row of step 3) is
   written (step 4) before anything else; the token endpoint is not called for the record meanwhile. The row of an
   owner the hub no longer names this device for is written as well, as the first program's (`quota.further`): it
   holds the only copy of the login, and the hub takes it from the device that wrote the stored version.
2. **Fresh record.** The record is fetched anew (`cache.fetch`). A record that is no renewable login
   (`renewal.renewable`: `kind: "oauth_login"`, `token`, `refresh_token`, `expires_at`; `login.program_login`) or
   whose access token is not due (`renewal.RENEW_BEFORE_S` before `expires_at`, at once with `force`) is left alone.
3. **Token endpoint, store first.** `POST https://auth.openai.com/oauth/token` (`config.PROGRAM_TOKEN_URL`, fixed in
   the code, no device setting) with JSON
   `{grant_type: "refresh_token", client_id, refresh_token}` - the request the pinned program renews with
   (openai/codex tag `rust-v0.166.0`, `codex-rs/login/src/oauth/client.rs` lines 97-112, client ID
   `codex-rs/login/src/auth/manager.rs` line 1794), `renewal.TIMEOUT_S`. Neither request nor answer is logged. A `200`
   with an access token gives the next body (new `token`, the new `refresh_token` or the old one, `expires_at` from the
   token's `exp`, else the program's own renewal age, `program_login.PROGRAM_REFRESH_AGE`; every other field stays).
   It is sealed as the next record version and kept together with the sealed record it replaces - before anything else
   happens: the provider has rotated the refresh token, and the row is its only copy. Every row stands
   under its record ID in `runner.subscription_renewal`, as the first program's; `Slot` says by which endpoint it is
   written (`_unnamed`). A record with a row is never renewed again before that row went, whatever slot asks (`_renew`).
4. **Write.** `cache.put_renewal` (`{record, expected_version, renewal: true}` without a request, the first program's
   renewal write). As in `quota.renewal.flush`, every attempt opens the row's record and seals it again under the
   newest `CK` epoch this device holds (`_resealed`), so a key rotation since the renewal does not strand it; an
   `epoch_stale` refusal is tried again with the next seal. Written -> the row goes. `version_conflict` -> the
   current record decides, as in `quota.renewal`: does it still hold the refresh token the renewal replaced (the
   owner or a renewal changed another field), or was it refused meanwhile (`relogin: "renewal_refused"`, a renewal of
   another device that lost the race), the new tokens are merged into it (its other fields win), sealed for its version
   and kept for the next try; otherwise a newer login won and the row goes. A gone record drops the row, but
   only on proof, as in `quota.renewal`: after `forbidden` or `not_found` (for a write without an ID
   also `renewal.REPLACED`) the owner's list decides (`_kept`, `subscriptions.held_at_hub`), and an empty list only from
   a hub that serves the kind. A record the list names, a list that was not read, a hub below `program_records.API` (it
   lists no records of this kind), a transport error, any other refusal or a missing key keep the row for the next
   tick, logged with the reason.
5. **`invalid_grant`.** A `400`/`401` whose JSON names `error: "invalid_grant"`: the login is dead. The record is
   written as its next version without `token` and `refresh_token`, with `relogin: "renewal_refused"` and the account's
   address as `email`, the one the token named before an older stored one (`_addressed`), but only while
   the current record still holds the refused refresh token and still is the same record; another one in its place is
   left as it is, as in `quota.renewal`. Any other answer is tried again after `renewal.RETRY_S`.

**Every record by ID** (ADR-1882 as amended on 2026-12-24 and 2026-12-27). Every record is renewed on its own by the
same steps, and no pending renewal ever takes the place of another record's. By its ID (`Slot.record`) is renewed:
towards a hub of `subscriptions.BY_ID_API` every record of a person and of an organization; towards an older one that
lists them (`program_records.API` for an organization, `program_records.PERSONAL_API` for a person) every record but
the one the form without an ID means, which that hub takes only through that form (`Slot.record` None); towards one that
lists none, that one alone. For those by ID:

- pending renewals are written on every tick, also for an owner this device no longer renews for, as the first
  program's (`quota.further`); the record is read and written by its ID (`subscriptions.fetch`, `put_sealed` without a
  request, `PUT /v1/device/subscriptions/{id}`);
- the owner's list is read every `POLL_S` (and on its change notice, `credentials.reconcile`); between two lists
  the cached version decides whether a renewal is due, so a record costs no call of the hub until then; a record under
  an older key epoch is sealed again (`subscriptions.reseal`, one try per `POLL_S`);
- a device that holds the organization's key but does not renew its records reads the list every `POLL_S` as well, and
  at once after a start of the daemon (`_follow`,
  `program_records.reread_regularly`): its sessions open the cached records, and a change whose notice it missed
  reaches it no other way. It only reads.

**What a record needs** (`quota.need`; ADR-1882, sections "Built: the need of every login" and "one login for both
programs"): for every record of every owner, a person's as an organization's, this device judges by its ID when it
needs a login, by the rule of the first program: the renewal was refused (`renewal_failed`), a login without a refresh
token ends or has ended (`token_expiring`, `token_expired`), or the usage endpoint refused the login with a `401`
(`token_refused`, `token_expired`, `renewal_failed`). Then it does what `quota.further` does for the first program:
where the platform holds a mailbox to sign in with, it logs the record in again by itself (`own_logins`,
`login.unattended`), and the need carries the blocker of its last try, also after a restart;
without a mailbox the blocker is `mailbox_missing`: a person logs it in. A `403` names no need and starts no login.
The item is `quota {owner_id, subscription_id, unavailable: true, fetched_at, need}`; it is sent when the need changes
and for each new version while there is one, and once without `need` when the record needs nothing (also at first sight
after a start of the daemon), which clears it at the hub.

The poller of the same logins (`program_quota`) hands over every reading that settled (`usage_settled`). After a `401`
the login is renewed once before the refusal counts, as a login of the first program is; the renewed and the refused
version are kept per record (`refusals`), so a login that takes the record's place gets its own renewal and a restart
or a write the hub takes late changes nothing. While that
renewal fails and the provider did not refuse it (`_postponed`: a network error, a timeout, `429`, `5xx`, a hub that is
not reached), nothing is known of the login: no refusal is reported, what was reported stays, and the poller reads it
again soon. A `403` says nothing about the login either (`quota.need`): the need of a `401` for the same version stays,
one of another version is withdrawn, and the record stays in service. The monitoring counts both (`unread`).
Where this device reads the quota of a record (`_reads`; towards a hub below `READING_API` that is the record the form
without an ID means alone), only a settled reading of the current version withdraws a need, as with the first program:
a new login the endpoint refuses as well keeps its `since`, and a restart of the daemon withdraws nothing. `need.Watch`
keeps since when each record cannot be measured, for the monitoring.

A record whose token needs nothing and whose address nobody names is reported the same way with `address_unknown`
(`need.with_address`, ADR-1892 section 6e), and one whose login never completed with `login_incomplete` instead of any
other cause. A version the address round has not judged yet is reported after the next one (`need.waits`).

Unlike the first program's subscriptions (`central.renewals`, ADR-538 step P2) a pending row is not handed to
the central executor yet: this login's record is an owner record of the device's cache, whose central measurement the
hub has not announced (an open point of PR-A/B).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

import httpx
from psycopg.types.json import Jsonb

from agent_runner.config import PROGRAM_OAUTH_CLIENT_ID, PROGRAM_TOKEN_URL
from agent_runner.credentials import cache, program_records, subscriptions
from agent_runner.login import unattended
from agent_runner.login.program_login import KIND, PROGRAM_REFRESH_AGE, TOKEN_RE, claims
from agent_runner.orgs.db import session as store_session
from agent_runner.quota import need, program_account, refusals, renewal
from agent_runner.quota.further import owners
from agent_runner.quota.own_logins import Ended, OwnLogins
from agent_runner.quota.program_quota import here
from agent_runner.quota.reader import ClientFactory, default_client
from agent_runner.quota.subscription import POLL_S
from agent_runner.sessions.records import time_text
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

ATTRIBUTE = "quota_program_renewer"
RENEWAL_API = 7
"""`subscriptions.api` from which the hub accepts the renewal write of an owner's subscription login without a request
(`contracts/api/device-state.response.json`, `contracts/changes/second-program-direct-access.md`)."""
UNNAMED_READING_API = 8
"""`subscriptions.api` from which the quota of the record the form without an ID means is read
(`program_quota.FAMILY_API`)."""
READING_API = 10
"""`subscriptions.api` from which the quota of every record is read by its ID (`program_quota.RECORDS_API`)."""
WATCH = "program"
"""The `need.Watch` of these records."""
TOKEN_FIELDS = ("token", "refresh_token", "expires_at")
Version = tuple[str, int]
"""One login: the record ID and the version. A slot without a record ID names its owner, and another record may take the
place of the one it means at the same version."""


@dataclass(frozen=True)
class Slot:
    """One record this device renews, by the endpoint that reads and writes it: the one without an ID (`record` None),
    or the one by record ID."""

    owner: str
    record: str | None = None

    @property
    def key(self) -> str:
        return self.record or self.owner

    def __str__(self) -> str:
        return f"owner={self.owner}" + ("" if self.record is None else f" id={self.record}")


@dataclass(frozen=True)
class Step:
    """A step over all records of an owner: the walk of those by ID (`records`) or the report of the needs
    (`need`). Its failure has a retry time of its own, so it never pauses the renewal of a record."""

    owner: str
    name: str

    @property
    def key(self) -> str:
        return f"{self.owner}/{self.name}"

    def __str__(self) -> str:
        return f"owner={self.owner} step={self.name}"


@dataclass(frozen=True)
class Pending:
    """A renewal not yet confirmed by the hub (a row of `_keep`): the sealed record it replaces (version
    `base_version`) and the sealed next version."""

    slot: Slot
    base_version: int
    base_record: Mapping[str, Any]
    record: Mapping[str, Any]

    @property
    def id(self) -> str:
        return _record_id(self.record)

    @property
    def writes(self) -> int:
        """The version the renewal is to write."""
        return self.base_version + 1


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.renewal {text}\n")
    context.log.flush()


def _level(desired: Mapping[str, Any] | None) -> int:
    """`subscriptions.api` of the desired state, 0 without one."""
    found = None if desired is None else desired.get("subscriptions")
    version = found.get("api") if isinstance(found, Mapping) else None
    return version if isinstance(version, int) and not isinstance(version, bool) else 0


def accepted(desired: Mapping[str, Any] | None) -> bool:
    """The hub accepts the renewal write (`subscriptions.api >= RENEWAL_API`, module docstring)."""
    return _level(desired) >= RENEWAL_API


async def _rows(context: Any) -> list[tuple[Pending, bool]]:
    """Every pending renewal by its record ID, the oldest first, and whether the form without an ID means its record
    (`credentials.own_order`)."""
    async with store_session(context.pool) as conn:
        cur = await conn.execute(
            "SELECT r.id::text, r.owner_id::text, r.base_version, r.base_record, r.record,"
            " EXISTS (SELECT 1 FROM runner.own_order o WHERE o.id = r.id AND o.owner_id = r.owner_id)"
            " FROM runner.subscription_renewal r WHERE r.kind = %s ORDER BY r.created_at, r.id",
            (KIND,),
        )
        found = await cur.fetchall()
    return [(Pending(Slot(row[1], row[0]), int(row[2]), row[3], row[4]), bool(row[5])) for row in found]


async def _unnamed(context: Any, item: Pending, own: bool, *, personal: bool) -> bool:
    """The record is written by the endpoint without an ID: the one that endpoint means, and towards a hub that lists
    no records of persons (`personal`) every one of a person."""
    return own or not (personal or await program_records.is_org(context, item.slot.owner))


async def pending(context: Any, owner: str, *, personal: bool) -> Pending | None:
    """The pending renewal of the record the endpoint without an ID means for `owner`."""
    found = await pending_unnamed(context, personal=personal)
    return next((item for item in found if item.slot.owner == owner), None)


async def pending_unnamed(context: Any, *, personal: bool) -> list[Pending]:
    """The pending renewals written by the endpoint without an ID towards a hub that takes them only there, of every
    owner, the oldest first."""
    return [
        replace(item, slot=Slot(item.slot.owner))
        for item, own in await _rows(context)
        if await _unnamed(context, item, own, personal=personal)
    ]


async def pending_by_id(context: Any, *, every: bool, personal: bool) -> list[Pending]:
    """The pending renewals written by record ID, the oldest first: all of them towards a hub that takes `every` record
    by its ID, else those of the records the form without an ID does not mean."""
    return [
        item for item, own in await _rows(context) if every or not await _unnamed(context, item, own, personal=personal)
    ]


async def _keep(context: Any, item: Pending, *, forced: float | None = None, instead_of: int | None = None) -> None:
    """Store the row of the record under its ID (module docstring, step 3); `forced` and `instead_of` as in
    `quota.renewal._keep`."""
    async with store_session(context.pool) as conn, conn.transaction():
        await conn.execute(
            "INSERT INTO runner.subscription_renewal (id, owner_id, kind, base_version, base_record, record)"
            " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO UPDATE SET owner_id = EXCLUDED.owner_id,"
            " base_version = EXCLUDED.base_version, base_record = EXCLUDED.base_record, record = EXCLUDED.record",
            (
                item.id,
                item.slot.owner,
                KIND,
                item.base_version,
                Jsonb(dict(item.base_record)),
                Jsonb(dict(item.record)),
            ),
        )
        if forced is not None:
            await refusals.note_renewed(conn, item.id, item.writes, forced)
        elif instead_of is not None:
            await refusals.moved(conn, item.id, instead_of, item.writes)


async def _drop(context: Any, item: Pending, reason: str, *, stands: int | None = None) -> None:
    """Delete the row; `stands` as in `quota.renewal._end`."""
    async with store_session(context.pool) as conn, conn.transaction():
        if stands is not None:
            await refusals.moved(conn, item.id, item.writes, stands)
        elif reason != renewal.WRITTEN:
            await refusals.dropped(conn, item.id, item.writes)
        await conn.execute("DELETE FROM runner.subscription_renewal WHERE id = %s", (item.id,))
    _line(context, f"program_pending_dropped {item.slot} reason={reason}")


def _answer(response: httpx.Response) -> dict[str, Any]:
    try:
        found = response.json()
    except ValueError:
        return {}
    return dict(found) if isinstance(found, dict) else {}


def renewed(body: Mapping[str, Any], answer: Mapping[str, Any], now: float) -> dict[str, Any] | None:
    """The next body from a `200` of the token endpoint (module docstring, step 3); None without a usable access
    token or with a malformed refresh token."""
    token, refresh = answer.get("access_token"), answer.get("refresh_token")
    if not isinstance(token, str) or not TOKEN_RE.fullmatch(token):
        return None
    if refresh is not None and not (isinstance(refresh, str) and TOKEN_RE.fullmatch(refresh)):
        return None
    expiry = claims(token).get("exp")
    if isinstance(expiry, bool) or not isinstance(expiry, (int, float)) or expiry <= now:
        expiry = now + PROGRAM_REFRESH_AGE
    found = {name: value for name, value in body.items() if name != "relogin"}
    found.update({"token": token, "expires_at": time_text(float(expiry))})
    if refresh is not None:
        found["refresh_token"] = refresh
    return _addressed(found, body)


def _addressed(found: dict[str, Any], before: Mapping[str, Any]) -> dict[str, Any]:
    """`found`, the next body of the same login, with the address `before` named, also where only its token did: without
    it nobody could say later which account the login is of (`program_account.was_logged_in`). An older `email` that
    `found` took over gives way to it; only an address the token of `found` names goes before."""
    if program_account.token_address(found.get("token")) is not None:
        return found
    address = program_account.address_of(before)
    if address is not None:
        found["email"] = address
    return found


def _record_id(record: Mapping[str, Any]) -> str:
    header = record.get("header")
    assert isinstance(header, Mapping)  # a record the cache verified
    return str(header["id"])


@dataclass
class ProgramRenewer(OwnLogins):
    """The renewals of the second program's subscription logins on this device (module docstring)."""

    context: Any
    client: ClientFactory = default_client
    retry_at: dict[str, float] = field(default_factory=dict)
    """`Slot.key` (the record ID, for the form without one the owner) or `Step.key` -> when what failed may be
    tried again."""
    listed: dict[str, float] = field(default_factory=dict)
    """Owner -> the time of its last list."""
    reseal_after: dict[str, float] = field(default_factory=dict)
    """Record ID -> when a re-seal may be tried again."""
    facts: dict[str, tuple[int, need.Facts]] = field(default_factory=dict)
    """Record ID -> (version, what its renewal and the judgement of its need read)."""
    unnamed: dict[str, str] = field(default_factory=dict)
    """Owner -> the ID of the record renewed through the form without an ID, as last read."""
    named: dict[str, list[str]] = field(default_factory=dict)
    """Owner -> the IDs of its records renewed by ID, as last read."""
    items: dict[str, subscriptions.Subscription] = field(default_factory=dict)
    """Record ID -> the record as last read: the platform's own login of it starts from here."""
    mailboxes: dict[str, tuple[int, bool, float]] = field(default_factory=dict)
    logins: dict[str, tuple[int, asyncio.Task[Ended]]] = field(default_factory=dict)
    failed: dict[str, tuple[int, str, float]] = field(default_factory=dict)
    relogged: dict[str, int] = field(default_factory=dict)
    restored: dict[str, bool] = field(default_factory=dict)
    login: Any = unattended.login
    clock: Callable[[], float] = time.monotonic
    began: float = field(default_factory=time.monotonic)
    """The platform's own logins (`own_logins.OwnLogins`)."""
    sent: dict[str, tuple[int, need.Need | None]] = field(default_factory=dict)
    """Record ID -> (version, the need last reported for it)."""
    readings: dict[str, tuple[int, bool]] = field(default_factory=dict)
    """Record ID -> (version, the usage endpoint refused it with a `401`) of its last settled reading
    (`usage_settled`)."""
    unread: dict[str, need.Need] = field(default_factory=dict)
    """Record ID -> what the monitoring names since readings of it tell nothing about its login (`usage_settled`)."""
    tried: dict[str, Version] = field(default_factory=dict)
    """`Slot.key` -> the login whose refresh token the failed renewal of `retry_at` used; without one it holds back
    every login of the slot (`quota.renewal.Renewer.tried`)."""
    denied: dict[str, tuple[Version, float]] = field(default_factory=dict)
    """`Slot.key` -> (the login, its `retry_at`) that an answer of `renewal.REFUSALS` set."""
    central: Callable[[Any, Mapping[str, Any] | None], bool] = here
    """Whether this device reads the quota of the owners the hub names it for (`program_quota.here`)."""
    measures: int = 0
    """`subscriptions.api` of the last tick while this device reads the quota of these records, else 0 (`_reads`)."""
    by_id: bool = False
    """The hub of the last tick lists the records of this kind (`program_records.API`), so its list can prove one gone
    (`_kept`)."""
    every: bool = False
    """The hub of the last tick takes the renewal of every record by its ID (`subscriptions.every`)."""
    personal: bool = False
    """The hub of the last tick lists a person's records of this kind too (`program_records.PERSONAL_API`)."""
    desired: Mapping[str, Any] | None = None

    async def tick(self, desired: Mapping[str, Any] | None, now: float) -> None:
        self.desired = desired
        if not accepted(desired):
            need.watch_for(self.context, WATCH).keep(set())
            return  # no write path: never rotate at the provider (module docstring)
        self.began = self.clock()
        by_id = self.by_id = program_records.api(desired)
        self.every = subscriptions.every(desired)
        self.personal = program_records.api(desired, program_records.PERSONAL_API)
        self.measures = _level(desired) if self.central(self.context, desired) else 0
        if self.unread and not self.central(self.context, desired):
            self.unread.clear()  # another installation reads the quota now
        if by_id:
            for waiting in await pending_by_id(self.context, every=self.every, personal=self.personal):
                await self._guarded(waiting.slot, now, self._flush_due(waiting, now))
        named = owners(desired)
        seen: set[str] = set()
        for waiting in [] if self.every else await pending_unnamed(self.context, personal=self.personal):
            if waiting.slot.owner not in named:  # the duty moved before this device wrote its renewal
                await self._guarded(waiting.slot, now, self._flush_due(waiting, now))
        for owner in named:
            if not self.every:
                await self._guarded(Slot(owner), now, self.renew(owner, now))
            if by_id:
                seen.update(await self._records(owner, now))
        others = [org for org in await program_records.holding(self.context) if org not in named] if by_id else []
        for org in others:
            await self._guarded(Step(org, "list"), now, self._follow(org, now))
        self._forget(set(named), seen, set(others))

    async def _records(self, owner: str, now: float) -> list[str]:
        """Renew the owner's records by ID (of a person only towards a hub that lists them, `personal`) and report what
        each record of the owner needs; their IDs."""
        walk, report = Step(owner, "records"), Step(owner, "need")
        listed = self.personal or await program_records.is_org(self.context, owner)
        if listed and not self._waits(walk, now):
            await self._guarded(walk, now, self._walk(owner, now))
        unnamed, named = None if self.every else self.unnamed.get(owner), self.named.get(owner, [])
        records = named if unnamed is None else [unnamed, *named]
        if not self._waits(report, now):
            await self._guarded(report, now, self._report(owner, records, now))
        return records

    async def _follow(self, org: str, now: float) -> None:
        """The records of an organization this device does not renew, read again every `POLL_S` (module docstring)."""
        if now - self.listed.get(org, float("-inf")) >= POLL_S:
            self.listed[org] = now
            await program_records.reread_regularly(self.context, org)

    async def _guarded(self, slot: Slot | Step, now: float, step: Awaitable[Any]) -> None:
        """One record, step or owner never stops the others."""
        try:
            await step
        except Exception as exc:
            _line(self.context, f"program_renew_failed {slot} error={type(exc).__name__}")
            self._hold(slot, now)

    def _forget(self, named: set[str], seen: set[str], others: set[str]) -> None:
        """Drop what is kept for owners this device no longer renews for and for records that are gone; the time of the
        last list stays for the organizations it only follows (`others`)."""
        for org in [name for name in self.listed if name not in named | others]:
            del self.listed[org]
        per_owners: tuple[dict[str, Any], ...] = (self.unnamed, self.named)
        for per_owner in per_owners:
            for owner in [name for name in per_owner if name not in named]:
                del per_owner[owner]
        need.watch_for(self.context, WATCH).keep(seen)
        for record_id, (_version, task) in self.logins.items():
            if record_id not in seen:
                task.cancel()
        kept: tuple[dict[str, Any], ...] = (
            self.reseal_after,
            self.facts,
            self.sent,
            self.readings,
            self.unread,
            self.items,
            self.mailboxes,
            self.logins,
            self.failed,
            self.relogged,
            self.restored,
        )
        for per_record in kept:
            for record_id in [name for name in per_record if name not in seen]:
                del per_record[record_id]

    async def renew(self, owner: str, now: float, *, force: bool = False) -> bool:
        """Renew the login of the form without an ID when it is due (module docstring); True when a new version was
        written."""
        slot = Slot(owner)
        if self._waits(slot, now):
            return False
        waiting = await pending(self.context, owner, personal=self.personal)
        if waiting is not None:
            return await self._flush(waiting, now)
        return await self._renew(slot, now, force=force)

    def _waits(self, slot: Slot | Step, now: float, login: Version | None = None) -> bool:
        """A failed try holds the next one back; one at the token endpoint not for another `login` than it was for."""
        if now >= self.retry_at.get(slot.key, float("-inf")):
            return False
        return login is None or self.tried.get(slot.key, login) == login

    def _hold(self, slot: Slot | Step, now: float, login: Version | None = None) -> None:
        self.retry_at[slot.key] = now + renewal.RETRY_S
        if login is None:
            self.tried.pop(slot.key, None)
        else:
            self.tried[slot.key] = login

    def _reads(self, owner: str, record_id: str) -> bool:
        """This device reads the quota of the record: of each towards a hub that takes its reading by ID, of the one the
        form without an ID means alone towards an older hub (`program_quota.ProgramQuotaPoller._held`)."""
        level = UNNAMED_READING_API if record_id == self.unnamed.get(owner) else READING_API
        return self.measures >= level

    async def _flush_due(self, item: Pending, now: float) -> None:
        if not self._waits(item.slot, now):
            await self._flush(item, now)

    async def _walk(self, owner: str, now: float) -> None:
        """The owner's records renewed by ID (module docstring): list, seal again, renew when due."""
        if now - self.listed.get(owner, float("-inf")) >= POLL_S:
            self.listed[owner] = now
            await subscriptions.sync_owner(self.context, owner, KIND)
        async with store_session(self.context.pool) as conn:
            held = await subscriptions.cached_of(conn, owner, KIND)
        items = [item for item in held if self.every or not item.unnamed]
        self.named[owner] = [item.id for item in items]
        found = await pending_by_id(self.context, every=self.every, personal=self.personal)
        waiting = {item.id for item in found}
        for item in items:
            slot = Slot(owner, item.id)
            if item.id not in waiting and not self._waits(slot, now, (item.id, item.version)):
                await self._guarded(slot, now, self._attend(slot, item, now))

    async def _attend(self, slot: Slot, item: subscriptions.Subscription, now: float) -> None:
        if now >= self.reseal_after.get(item.id, float("-inf")):
            if await subscriptions.reseal(self.context, item):
                return  # looked at again at the next tick, with the re-sealed version
            self.reseal_after[item.id] = now + POLL_S
        known = self.facts.get(item.id)
        if known is None or known[0] != item.version:
            try:
                async with subscriptions.opened(self.context, item) as body:
                    known = (item.version, need.facts(body, item.record))
            except cache.CredentialUnavailable:
                self._replaced(item.id, item.version)
                return  # perhaps a key not synced yet: read again at the next tick
            self.facts[item.id] = known
        self.items[item.id] = item
        found = known[1]
        if found.renewable and found.expires is not None and now >= found.expires - renewal.RENEW_BEFORE_S:
            await self._renew(slot, now)

    def _replaced(self, record_id: str, version: int) -> None:
        """Forget what was judged of another version of the record than the stored one, also when that one does not open
        here: a need of the login before, reported after the new one was stored, would count for the new one. The first
        program's pollers judge no record that does not open either (`subscription.facts_of`, `further.facts_of`)."""
        known = self.facts.get(record_id)
        if known is not None and known[0] != version:
            del self.facts[record_id]

    def _judged(
        self, owner: str, record_id: str, known: tuple[int, need.Facts], token: need.Need | None, now: float
    ) -> need.Need | None:
        """What the record needs (`known`: its version and facts), marked for the monitoring (`need.Watch`): what its
        `token` needs (`_need`), else its address (`need.with_address`)."""
        version, found = known
        refused = self.readings.get(record_id) == (version, True)
        unread = self.unread.get(record_id) if found.token else None
        measured = found.token and not refused and unread is None
        need.watch_for(self.context, WATCH).mark(record_id, token or unread, now, measured=measured)
        return need.with_address(self.context, self.desired, (owner, record_id, version), token, found=found)

    async def _report(self, owner: str, records: list[str], now: float) -> None:
        """Report what each record of an owner needs, and log in again what the platform can (module docstring)."""
        for record_id in records:
            known, record = self.facts.get(record_id), self.items.get(record_id)
            if known is None or record is None:
                continue
            if need.waits(self.context, self.desired, (owner, record_id, known[0])):
                continue
            await self.restore(record)
            # after a login that worked, `known` may still be the version before it: no second login in this round
            renewed = await self.ended(record, now) and record_id not in self.failed
            version, found = known
            token = await self._need(record, found, now, refused=self.readings.get(record_id) == (version, True))
            if token is not None and token.blocker != unattended.MAILBOX_MISSING and not renewed:
                self.start(record, now)
            wanted = self._judged(owner, record_id, known, token, now)
            before = self.sent.get(record_id)
            if before is not None and before[1] == wanted and (wanted is None or before[0] == version):
                continue
            read = self.readings.get(record_id)
            settled = read is not None and read[0] == version
            if wanted is None and found.token and not settled and self._reads(owner, record_id):
                continue  # only a settled reading of this version withdraws a need
            item: dict[str, Any] = {"owner_id": owner, "subscription_id": record_id, "unavailable": True}
            item["fetched_at"] = time_text(now)
            if wanted is not None:
                item["need"] = wanted.body()
            if not await self._enqueue(item, version):
                continue  # judged of a login that was replaced meanwhile: the new one is judged at the next tick
            self.sent[record_id] = (version, wanted)
            if wanted is not None:
                _line(self.context, f"program_need_reported id={record_id} cause={wanted.cause}")

    async def _need(
        self, item: subscriptions.Subscription, found: need.Facts, now: float, *, refused: bool
    ) -> need.Need | None:
        """The record's need now, judged as `further.FurtherPoller.need_of`."""
        if need.cause(found, now, refused=refused) is None:
            return None
        mailbox = await self.can_sign_in(item, now)
        return need.judge(found, now, refused=refused, mailbox=mailbox, failed=self.blocker(item))

    async def usage_settled(self, item: subscriptions.Subscription, now: float, refusal: int | None) -> renewal.Outcome:
        """A reading of the record's quota settled (`program_quota`; module docstring): `refusal` is the status the
        usage endpoint refused the login with, None when it did not. Only what is `SETTLED` counts and is reported; a
        `403` names no need, keeps the one of a `401` for the same version and withdraws one of another version, also
        after a restart (`refusals`); nothing towards a hub that keeps no need of these records by ID."""
        if not self.by_id:
            return renewal.Outcome.SETTLED
        watch = need.watch_for(self.context, WATCH)
        known = await refusals.known(self.context, item.id)
        if refusal == 401 and self._renewable(item) and not await self._settles(item, known, now):
            if await self._renew_now(item, now):
                return renewal.Outcome.RENEWED
            if self._postponed(item, now):
                self.unread[item.id] = need.WAITING
                watch.waits(item.id, now)
                return renewal.Outcome.WAITS
        refused = refusal == 401 or (refusal == 403 and known.refused == item.version)
        await refusals.settled(self.context, item.id, item.version, now, refused=refused)
        if refusal == 403 and not refused:
            self.unread[item.id] = need.UNREADABLE
            watch.mark(item.id, need.UNREADABLE, now, measured=False)
        else:
            self.unread.pop(item.id, None)
        self.readings[item.id] = (item.version, refused)
        if refusal is None:
            self.relogged.pop(item.id, None)  # the endpoint took the token: the own login it may come from has worked
        else:
            await self.login_refused(item, now)
        await self._guarded(Step(item.owner, "need"), now, self._report(item.owner, [item.id], now))
        return renewal.Outcome.SETTLED

    async def _pending(self, item: subscriptions.Subscription) -> Pending | None:
        """The pending renewal of the record."""
        if self._slot(item).record is None:
            return await pending(self.context, item.owner, personal=self.personal)
        found = [waiting for waiting, _own in await _rows(self.context) if waiting.id == item.id]
        return found[0] if found else None

    async def _settles(self, item: subscriptions.Subscription, known: refusals.Known, now: float) -> bool:
        """A `401` for this version settles that its login is refused, as `quota.renewal.Renewer.refused`."""
        return known.settles(item.version, now) and await self._pending(item) is None

    def _renewable(self, item: subscriptions.Subscription) -> bool:
        """The login may have a refresh token: it has one, or this version was not opened here yet."""
        known = self.facts.get(item.id)
        return known is None or known[0] != item.version or known[1].renewable

    def _slot(self, item: subscriptions.Subscription) -> Slot:
        """The endpoint that takes the record's renewal: by its ID, or for the one an older hub takes only so the form
        without an ID."""
        return Slot(item.owner, None if item.unnamed and not self.every else item.id)

    def _postponed(self, item: subscriptions.Subscription, now: float) -> bool:
        """The renewal that just failed was not refused by the provider (`renewal.Renewer.waits`): it is tried again,
        its new login is not written to the hub yet, or a newer login won. False as well for a login that turned out to
        have no refresh token."""
        slot, login = self._slot(item), (item.id, item.version)
        denied = self._waits(slot, now) and self.denied.get(slot.key) == (login, self.retry_at[slot.key])
        return not denied and self._renewable(item)

    async def _renew_now(self, item: subscriptions.Subscription, now: float) -> bool:
        """Renew the record although it is not due; True when a new version was written. While one still waits for
        its write the provider is not asked again: one written through the form without an ID is written now, any other
        with the next tick."""
        slot = self._slot(item)
        if self._waits(slot, now, (item.id, item.version)):
            return False
        waiting = await self._pending(item)
        if waiting is None:
            return await self._renew(slot, now, refused=(item.id, item.version))
        return slot.record is None and await self._flush(waiting, now)

    async def _enqueue(self, item: dict[str, Any], version: int) -> bool:
        """One `quota` outbox item; False when it was judged of another `version` than the cached one: the item names
        the record alone, so the hub would count it for the login that took the place of the judged one."""
        sync = runtime(self.context)
        assert sync is not None  # the task runs on an enrolled device only
        owner, record_id = str(item["owner_id"]), str(item["subscription_id"])
        async with store_session(self.context.pool) as conn, conn.transaction():
            if not await subscriptions.stands(conn, owner, record_id, version):
                _line(self.context, f"program_need_dropped id={record_id}")
                return False
            await sync.enqueue(conn, "quota", item)
        sync.pusher.notify()
        return True

    async def _fetch(self, slot: Slot) -> Mapping[str, Any] | None:
        """The current record of the slot at the hub, None when it is gone."""
        if slot.record is None:
            return await cache.fetch(self.context, slot.owner, KIND)
        found = await subscriptions.fetch(self.context, slot.record, KIND)
        if found is None or found.owner != slot.owner:
            return None
        if found.unnamed and not self.every:
            # this hub takes it through the form without an ID only: the row is kept
            raise cache.CredentialUnavailable("refused", subscriptions.UNNAMED)
        return found.record

    async def _write(self, slot: Slot, sealed: Mapping[str, Any], version: int) -> int | None:
        """Write `sealed` as the renewal of the record at `version`; None after a `version_conflict`."""
        if slot.record is None:
            return await cache.put_renewal(self.context, slot.owner, KIND, sealed, version)
        return await subscriptions.put_sealed(self.context, slot.owner, slot.record, version, sealed, kind=KIND)

    async def _renew(self, slot: Slot, now: float, *, force: bool = False, refused: Version | None = None) -> bool:
        """`refused`: the login a `401` was for; only that one is renewed before its time, no login that replaced it."""
        try:
            record = await self._fetch(slot)
            if record is None:
                if slot.record is None:
                    self.unnamed.pop(slot.owner, None)
                return False
            self._replaced(_record_id(record), int(record["header"]["version"]))
            for waiting, _own in await _rows(self.context):
                if waiting.id == _record_id(record):  # stored under another slot: its token is used up at the provider
                    return await self._flush(replace(waiting, slot=slot), now)
            body = await cache.open_record(self.context, slot.owner, KIND, record)
        except (cache.CredentialUnavailable, cache.RecordRefused, HubRefusal, HubTransportError) as exc:
            _line(self.context, f"program_renew_failed {slot} stage=record error={type(exc).__name__}")
            self._hold(slot, now)
            return False
        try:
            version = int(record["header"]["version"])
            if slot.record is None:
                self.unnamed[slot.owner] = _record_id(record)
            record_id = _record_id(record)
            self.facts[record_id] = (version, need.facts(body, record))
            if slot.record is None:
                self.items[record_id] = subscriptions.Subscription(record_id, slot.owner, True, version, record)
            expiry = renewal.expires(body)
            force = force or refused == (_record_id(record), version)
            if expiry is None or not (force or now >= expiry - renewal.RENEW_BEFORE_S):
                return False
            return await self._exchange(slot, record, body, now, forced=force)
        finally:
            body.clear()

    async def _exchange(
        self, slot: Slot, record: Mapping[str, Any], body: dict[str, Any], now: float, *, forced: bool
    ) -> bool:
        version = int(record["header"]["version"])
        login, url = (_record_id(record), version), PROGRAM_TOKEN_URL
        request = {
            "grant_type": "refresh_token",
            "client_id": PROGRAM_OAUTH_CLIENT_ID,
            "refresh_token": body["refresh_token"],
        }
        try:
            async with self.client() as client:
                response = await client.post(url, json=request, timeout=renewal.TIMEOUT_S)
        except httpx.HTTPError as exc:
            _line(self.context, f"program_renew_failed {slot} error={type(exc).__name__}")
            self._hold(slot, now, login)
            return False
        finally:
            request.clear()
        answer = _answer(response)
        try:
            if response.status_code in (400, 401) and answer.get("error") == "invalid_grant":
                return await self._refused(slot, login[0], body["refresh_token"], now)
            found = renewed(body, answer, now) if response.status_code == 200 else None
            if found is None:
                _line(self.context, f"program_renew_failed {slot} status={response.status_code}")
                self._hold(slot, now, login)
                if response.status_code in renewal.REFUSALS:
                    self.denied[slot.key] = (login, self.retry_at[slot.key])
                return False
            try:  # the epoch the body was just opened with exists: sealing cannot miss a key
                sealed = await cache.seal(
                    self.context, slot.owner, KIND, _record_id(record), version=version, body=found
                )
            finally:
                found.clear()
            item = Pending(slot, version, record, sealed)
            # store first: the row is the rotated token's only copy
            await _keep(self.context, item, forced=now if forced else None)
            _line(self.context, f"program_renewal_stored {slot} base={version}")
            return await self._flush(item, now)
        finally:
            answer.clear()

    async def _resealed(self, item: Pending) -> dict[str, Any]:
        """The pending record sealed again under the newest `CK` epoch this device holds, as `quota.renewal.flush`
        does on every attempt: a key rotation since the renewal (the hub refuses an older epoch with `epoch_stale`,
        before it compares the version) never strands the rotated refresh token in the row."""
        owner = item.slot.owner
        body = await cache.open_record(self.context, owner, KIND, item.record)
        try:
            return await cache.seal(self.context, owner, KIND, item.id, version=item.base_version, body=body)
        finally:
            body.clear()

    async def _flush(self, item: Pending, now: float) -> bool:
        """Write the pending renewal (module docstring, step 4), sealed anew under the newest epoch on every attempt
        (`_resealed`; an `epoch_stale` refusal is tried again at once with the next seal); True when it was written."""
        slot = item.slot
        for _attempt in range(cache.PUT_ATTEMPTS):
            try:
                sealed = await self._resealed(item)
                try:
                    stored = await self._write(slot, sealed, item.base_version)
                except cache.CredentialUnavailable as refused:
                    if refused.code != "epoch_stale":
                        raise
                    _line(self.context, f"program_pending_resealed {slot} reason=epoch_stale")
                    continue
                if stored is not None:
                    await _drop(self.context, item, renewal.WRITTEN)
                    self.retry_at.pop(slot.key, None)
                    _line(self.context, f"program_renewed {slot} version={stored}")
                    return True
                rebased = await self._rebase(item)
            except (cache.CredentialUnavailable, cache.RecordRefused, HubRefusal, HubTransportError) as exc:
                detail = await self._kept(item, exc)
                if detail is None:
                    await _drop(self.context, item, "gone")
                    self.retry_at.pop(slot.key, None)
                    return False
                _line(self.context, f"program_pending_kept {slot} error={type(exc).__name__}{detail}")
                self._hold(slot, now)
                return False
            if rebased is None:
                return False
            item = rebased
        self._hold(slot, now)
        _line(self.context, f"program_pending_kept {slot} error=attempts")
        return False

    async def _kept(self, item: Pending, exc: Exception) -> str | None:
        """None when the record a write failed for is provably gone (module docstring, step 4), else what the log line
        of the kept row says about it. A hub below `program_records.API` lists no records of this kind, so its list is
        not asked: it would prove nothing. The write of the form without an ID names no ID: when another record took its
        place, the hub refuses it as `renewal.REPLACED`."""
        unnamed = item.slot.record is None
        asked = (*subscriptions.NOT_HELD, renewal.REPLACED) if unnamed else subscriptions.NOT_HELD
        if getattr(exc, "code", None) not in asked:
            return ""
        if not self.by_id:
            return f" record={subscriptions.UNPROVEN} reason=hub_api"
        held = await subscriptions.held_at_hub(self.context, item.slot.owner, item.id, KIND)
        return None if held is None else f" record={held}"

    async def _rebase(self, item: Pending) -> Pending | None:
        """After a `version_conflict`: the row merged into the current record (kept), or None (dropped) when the
        current record no longer holds the refresh token the renewal replaced: a newer login won, or it holds the
        renewed login already (an earlier write arrived, only its answer was lost), which only both tokens prove, as in
        `quota.renewal._rebase`. A record another device marked
        `renewal_refused` meanwhile holds none: that device lost the race, the renewal wins. A record the hub does not
        answer is no proof that it is gone, and neither is another record in its place, which never takes these tokens:
        `_kept` decides."""
        slot = item.slot
        current = await self._fetch(slot)
        if current is None:
            raise cache.CredentialUnavailable("refused", "not_found")
        if _record_id(current) != item.id:
            raise cache.CredentialUnavailable("refused", renewal.REPLACED)
        base = await cache.open_record(self.context, slot.owner, KIND, item.base_record)
        now_body = await cache.open_record(self.context, slot.owner, KIND, current)
        new = await cache.open_record(self.context, slot.owner, KIND, item.record)
        try:
            version = int(current["header"]["version"])
            if all(now_body.get(name) == new.get(name) for name in renewal.LOGIN_FIELDS):
                await _drop(self.context, item, renewal.WRITTEN, stands=version)
                return None
            refused = now_body.get("relogin") == renewal.RELOGIN and "refresh_token" not in now_body
            if now_body.get("refresh_token") != base.get("refresh_token") and not refused:
                await _drop(self.context, item, "newer_login")
                return None
            merged = {name: value for name, value in now_body.items() if name != "relogin"}
            merged.update({name: new[name] for name in TOKEN_FIELDS if name in new})
            _addressed(merged, now_body)
            _addressed(merged, new)
            sealed = await cache.seal(self.context, slot.owner, KIND, _record_id(current), version=version, body=merged)
            merged.clear()
            rebased = Pending(slot, version, current, sealed)
            await _keep(self.context, rebased, instead_of=item.writes)
            return rebased
        finally:
            base.clear()
            now_body.clear()
            new.clear()

    async def _refused(self, slot: Slot, record_id: str, refused: str, now: float) -> bool:
        """Mark the record `record_id` "log in again" while it still holds the refused refresh token (module docstring,
        step 5)."""
        _line(self.context, f"program_renew_refused {slot}")
        for _attempt in range(cache.PUT_ATTEMPTS):
            try:
                current = await self._fetch(slot)
                if current is None or _record_id(current) != record_id:
                    return False  # gone, or another record in its place, which gets its own answer
                body = await cache.open_record(self.context, slot.owner, KIND, current)
                try:
                    if body.get("refresh_token") != refused:
                        return False  # a newer login or renewal won
                    marked = {name: value for name, value in body.items() if name not in ("token", "refresh_token")}
                    _addressed(marked, body)
                finally:
                    body.clear()
                marked["relogin"] = renewal.RELOGIN
                version = int(current["header"]["version"])
                sealed = await cache.seal(
                    self.context, slot.owner, KIND, _record_id(current), version=version, body=marked
                )
                marked.clear()
                stored = await self._write(slot, sealed, version)
            except (cache.CredentialUnavailable, cache.RecordRefused, HubRefusal, HubTransportError) as exc:
                _line(self.context, f"program_relogin_failed {slot} error={type(exc).__name__}")
                self._hold(slot, now)
                return False
            if stored is not None:
                _line(self.context, f"program_relogin {slot} version={stored}")
                return True
        return False


def renewer(context: Any) -> ProgramRenewer:
    """The renewer of this daemon (one per context)."""
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, ProgramRenewer):
        return found
    created = ProgramRenewer(context=context)
    setattr(context, ATTRIBUTE, created)
    return created
