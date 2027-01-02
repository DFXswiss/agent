"""Renewal of the owner's subscription login of the second agent program (`openai_subscription`; owner decision of
2026-12-14: renewed exactly like the first program's logins, ADR-092 section 2 and `quota.renewal`, item MQ-51). An
owner is a user or an organization that holds the record (ADR-1882 as amended on 2026-12-21, ADR-1892 section 6 as
amended): the hub names an organization in `quota_poll_owners` to the device it elects (only central executors once
one holds the organization's credential key, `agent_hub.usage.polling`) and takes the renewal write of its record by
the rule of its first-program subscriptions (ADR-1882 amendment of 2026-12-23,
`agent_hub.credentials.renewal.may_renew`), and `cache` keys the record and its `cred` scope by the
owner's ID, so the record is opened and sealed under the organization's key.

**One renewing party.** The provider rotates the refresh token with every renewal, so two devices that renew the same
login would revoke each other's tokens. As for the first program's further subscriptions, only the device the hub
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
   `codex-rs/login/src/auth/manager.rs` line 1794), `renewal.TIMEOUT`. Neither request nor answer is logged. A `200`
   with an access token gives the next body (new `token`, the new `refresh_token` or the old one, `expires_at` from the
   token's `exp`, else the program's own renewal age, `program_login.PROGRAM_REFRESH_AGE`; `login_ends_at` when the
   answer tells it, `renewal.told_end`, whose field was not verified against a live answer; every other field stays).
   It is sealed as the next record version and kept together with the sealed record it replaces - before anything else
   happens, by the rules of `quota.renewal`, step 3 (`cache.sealer`, `renewal.to_end`, `renewal.noted`): the provider
   has rotated the refresh token, and the row is its only copy. The row of a primary record
   stands where the release before keeps it (`runner.credential_renewal`, one per owner and kind), so a rollback of the
   runner finds and writes it, and this release finds what the older one left; the row of a further record, which only
   this release knows, stands in `runner.program_renewal` under its record ID.
4. **Write.** `cache.put_renewal` (`{record, expected_version, renewal: true}` without a request, the first program's
   renewal write). As in `quota.renewal.flush`, every attempt opens the row's record and seals it again under the
   newest `CK` epoch this device holds (`_resealed`), so a key rotation since the renewal does not strand it; an
   `epoch_stale` refusal is tried again with the next seal. Written -> the row goes. `version_conflict` -> the
   current record decides, as in `quota.renewal` and by its rule (`renewal.follows`): is it still the login the renewal
   was made of - it holds the refresh token the renewal replaced (the owner or a renewal changed another field), or it
   is the mark `relogin: "renewal_refused"` that took the place of exactly the renewed version (another device lost the
   race) -, the new tokens are merged into it (its other fields win), sealed for its version and kept for the next try;
   otherwise a newer login or a logout won and the row goes, as it does when the record holds a later renewal that kept
   the refresh token (`renewal.outdated`). A gone record drops the row, a primary one
   as a further one only on proof, as in `quota.renewal`: after `forbidden` or `not_found` (for a primary
   one also `REPLACED`) the owner's list decides (`_kept`, `subscriptions.held_at_hub`), and an empty list only from a
   hub that serves the kind. A record the list names, a list that was not read, a hub below `program_records.API` (it
   lists no records of this kind), a transport error, any other refusal or a missing key keep the row for the next
   tick, logged with the reason. The row of a primary record that is a further one now goes on by its ID
   (`quota.renewal`, step 8).
5. **`invalid_grant`.** A `400`/`401` whose JSON names `error: "invalid_grant"`: the login is dead. The record is
   written as its next version without `token` and `refresh_token`, with `relogin: "renewal_refused"` and the account's
   address as `email`, the one the token named before an older stored one (`_addressed`), but only while
   the current record still holds the refused refresh token and still is the same record; another one in its place is
   left as it is, as in `quota.renewal`, and read at once, also when only the hub's refusal of the mark shows it
   (`renewal.REPLACED`). Any other answer is tried again after `renewal.RETRY_S`. The log lines name why the provider
   refused and whether an earlier request got no answer, as the first program's (`renewal.refusal_words`).

**The records by ID** (ADR-1882 as amended on 2026-12-24 and 2026-12-27). An organization and a person alike hold a
primary record and further ones; each is renewed on its own by the same steps, and no pending renewal ever takes the
place of another record's. For the further ones (`Slot.record`), only towards a hub that lists them
(`program_records.API` for an organization, `program_records.PERSONAL_API` for a person):

- pending renewals are written on every tick, also for an owner this device no longer renews for, as the first
  program's (`quota.further`); the record is read and written by its ID (`subscriptions.fetch`, `put_sealed` without a
  request, `PUT /v1/device/subscriptions/{id}`);
- the owner's list is read every `POLL_S` (and on its change notice, `credentials.reconcile`); between two lists
  the cached version decides whether a renewal is due, so a record costs no call of the hub until then; a record under
  an older key epoch is sealed again (`subscriptions.reseal`, one try per `POLL_S`);
- a device that holds the organization's key but does not renew its records reads the list every `POLL_S` as well, and
  at once after a start of the daemon, and the primary record when the list shows a change of it (`_follow`,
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
the login is renewed once before the refusal counts, as the first program's logins are; the renewed and the refused
version are kept per record (`refusals`), so a login that takes the record's place gets its own renewal and a restart
or a write the hub takes late changes nothing. While that
renewal fails and the provider did not refuse it (`_postponed`: a network error, a timeout, `429`, `5xx`, a hub that is
not reached), nothing is known of the login: no refusal is reported, what was reported stays, and the poller reads it
again soon. A `403` says nothing about the login either (`quota.need`): the need of a `401` for the same version stays,
one of another version is withdrawn, and the record stays in service. The monitoring counts both (`unread`).
Where this device reads the quota of a record (`_reads`; towards a hub below `READING_API` that is the primary record
alone), only a settled reading of the current version withdraws a need, as with the first program: a new login the
endpoint refuses as well keeps its `since`, and a restart of the daemon withdraws nothing. `need.Watch` keeps since when
each record cannot be measured, for the monitoring.

A record whose token needs nothing and whose address nobody names is reported the same way with `address_unknown`
(`need.with_address`, ADR-1892 section 6e), and one whose login never completed with `login_incomplete` instead of any
other cause. A version the address round has not judged yet is reported after the next one (`need.waits`).
One that needs nothing at all but ends soon is reported with `login_ending` (`need.with_end`), again every
`need.REPEAT_S`: the hub leaves it out while it keeps another cause without a later reading that worked.

**Central measurement** (`central.renewals`, ADR-538 step P2). As the first program's: once the hub says the measurement
runs centrally, a runner device hands every pending row of a further record to the central executors on every tick and
writes it itself only when the hub says so; a central executor writes the rows handed to it (`quota.further` takes
them for both programs) with its own ones. The row of a primary record is written here for both programs.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

import httpx
from psycopg.types.json import Jsonb

from agent_runner.central import renewals as handed
from agent_runner.config import PROGRAM_OAUTH_CLIENT_ID, PROGRAM_TOKEN_URL
from agent_runner.credentials import cache, program_records, subscriptions
from agent_runner.credentials.subscriptions import Login
from agent_runner.login import unattended
from agent_runner.login.full_login import LOGIN_END
from agent_runner.login.program_login import KIND, PROGRAM_REFRESH_AGE, TOKEN_RE
from agent_runner.login.program_login import claims as claims_of
from agent_runner.orgs.db import session as store_session
from agent_runner.quota import ahead, claims, need, program_account, reading, refusals, renewal, replaced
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
PRIMARY_READING_API = 8
"""`subscriptions.api` from which the quota of the primary record is read (`program_quota.FAMILY_API`)."""
READING_API = 10
"""`subscriptions.api` from which the quota of every record is read by its ID (`program_quota.RECORDS_API`)."""
WATCH = "program"
"""The `need.Watch` of these records."""
TOKEN_FIELDS = ("token", "refresh_token", "expires_at", LOGIN_END)
LAST_TIME = 253_402_300_799
"""The last second of the year 9999, the latest time a record can name."""


@dataclass(frozen=True)
class Slot:
    """One record this device renews: the owner's primary record (`record` None), or a further one by its ID."""

    owner: str
    record: str | None = None

    @property
    def key(self) -> str:
        return self.record or self.owner

    def __str__(self) -> str:
        return f"owner={self.owner}" + ("" if self.record is None else f" id={self.record}")


@dataclass(frozen=True)
class Step:
    """A step over all records of an owner: the walk of the further ones (`further`) or the report of the needs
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
    def owner(self) -> str:
        return self.slot.owner

    @property
    def replaces(self) -> subscriptions.State:
        """The record the renewal began with, the only one it replaces."""
        return subscriptions.state_of(self.base_version, self.base_record)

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


async def pending(context: Any, owner: str) -> Pending | None:
    """The pending renewal of the owner's primary record."""
    return next(iter(await pending_primaries(context, owner)), None)


async def pending_primaries(context: Any, owner: str | None = None) -> list[Pending]:
    """The pending renewals of the primary records of every owner (of one owner), the oldest first."""
    query = "SELECT owner_id::text, base_version, base_record, record FROM runner.credential_renewal WHERE kind = %s"
    params: tuple[object, ...] = (KIND,)
    if owner is not None:
        query, params = query + " AND owner_id = %s", (*params, owner)
    async with store_session(context.pool) as conn:
        rows = await (await conn.execute(query + " ORDER BY created_at, owner_id", params)).fetchall()
    return [Pending(Slot(row[0]), int(row[1]), row[2], row[3]) for row in rows]


async def pending_further(context: Any) -> list[Pending]:
    """The pending renewals of further records of every owner, the oldest first."""
    async with store_session(context.pool) as conn:
        cur = await conn.execute(
            "SELECT id::text, owner_id::text, base_version, base_record, record FROM runner.program_renewal"
            " ORDER BY created_at, id"
        )
        return [Pending(Slot(row[1], row[0]), int(row[2]), row[3], row[4]) for row in await cur.fetchall()]


async def _unfile(conn: Any, owner: str) -> None:
    """The pending row of the owner's primary record goes."""
    await conn.execute(renewal.UNFILE_PRIMARY, (owner, KIND))


async def _keep(context: Any, item: Pending, *, instead_of: int | None = None, moved: bool = False) -> None:
    """Store the row of the record, in the table of its slot (module docstring, step 3); `instead_of` and `moved` as in
    `quota.renewal._keep`."""
    values = (item.base_version, Jsonb(dict(item.base_record)), Jsonb(dict(item.record)))
    async with store_session(context.pool) as conn, conn.transaction():
        if item.slot.record is None:
            await conn.execute(
                "INSERT INTO runner.credential_renewal (owner_id, kind, base_version, base_record, record)"
                " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (owner_id, kind) DO UPDATE SET base_version ="
                " EXCLUDED.base_version, base_record = EXCLUDED.base_record, record = EXCLUDED.record",
                (item.slot.owner, KIND, *values),
            )
        else:
            await conn.execute(
                "INSERT INTO runner.program_renewal (id, owner_id, base_version, base_record, record)"
                " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (id) DO UPDATE SET owner_id = EXCLUDED.owner_id,"
                " base_version = EXCLUDED.base_version, base_record = EXCLUDED.base_record, record = EXCLUDED.record",
                (item.slot.record, item.slot.owner, *values),
            )
        if moved:
            await _unfile(conn, item.slot.owner)
        if instead_of is not None:
            await refusals.moved(conn, item.id, instead_of, item.writes)


async def _drop(context: Any, item: Pending, reason: str, *, stands: int | None = None) -> None:
    """Delete the row; `stands` as in `quota.renewal._end`."""
    slot = item.slot
    async with store_session(context.pool) as conn, conn.transaction():
        if stands is not None:
            await refusals.moved(conn, item.id, item.writes, stands)
        elif reason != renewal.WRITTEN:
            await refusals.dropped(conn, item.id, item.writes)
        if slot.record is None:
            await _unfile(conn, slot.owner)
        else:
            await conn.execute("DELETE FROM runner.program_renewal WHERE id = %s", (slot.record,))
    if slot.record is not None:
        renewal.went(context, slot.record, reason)
    _line(context, f"program_pending_dropped {slot} reason={reason}")


async def _waiting_for(context: Any, owner: str) -> dict[str, Pending]:
    """The pending renewals of the owner's further records by ID, also one made while its record was the primary one
    (`quota.renewal`, step 8)."""
    rows = [*await pending_primaries(context, owner), *await pending_further(context)]
    return {row.id: row for row in rows if row.slot.owner == owner}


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
    # the provider has replaced the refresh token by now, so a time out of form never discards the answer
    try:
        expiry = claims_of(token).get("exp")
    except RecursionError:
        expiry = None
    if isinstance(expiry, bool) or not isinstance(expiry, (int, float)) or not now < expiry <= LAST_TIME:
        expiry = now + PROGRAM_REFRESH_AGE
    found = {name: value for name, value in body.items() if name != "relogin"}
    found.update({"token": token, "expires_at": time_text(float(expiry))})
    if refresh is not None:
        found["refresh_token"] = refresh
    found |= renewal.told_end(answer, now, known=LOGIN_END in body)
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


def _login(record: Mapping[str, Any]) -> Login:
    """The login a sealed record holds. A primary record's slot names its owner, and another record may take its place
    at the same version, also under the same ID."""
    return _record_id(record), int(record["header"]["version"]), record.get("sig")


@dataclass
class ProgramRenewer(OwnLogins):
    """The renewals of the second program's subscription logins on this device (module docstring)."""

    context: Any
    client: ClientFactory = default_client
    retry_at: dict[str, float] = field(default_factory=dict)
    """`Slot.key` (the owner of a primary record, the ID of a further one) or `Step.key` -> when what failed may be
    tried again."""
    listed: dict[str, float] = field(default_factory=dict)
    """Owner -> the time of its last list."""
    reseal_after: dict[str, float] = field(default_factory=dict)
    """Record ID -> when a re-seal may be tried again."""
    facts: dict[str, tuple[int, need.Facts]] = field(default_factory=dict)
    """Record ID -> (version, what its renewal and the judgement of its need read)."""
    primary: dict[str, str] = field(default_factory=dict)
    """Owner -> the ID of its primary record as last read."""
    further: dict[str, list[str]] = field(default_factory=dict)
    """Owner -> the IDs of its further records as last read."""
    items: dict[str, subscriptions.Subscription] = field(default_factory=dict)
    """Record ID -> the record as last read: the platform's own login of it starts from here."""
    mailboxes: dict[str, tuple[int, bool, float]] = field(default_factory=dict)
    logins: dict[str, tuple[int, asyncio.Task[Ended]]] = field(default_factory=dict)
    broken: dict[str, Ended] = field(default_factory=dict)
    failed: dict[str, tuple[int, str, float]] = field(default_factory=dict)
    relogged: dict[str, int] = field(default_factory=dict)
    restored: dict[str, bool] = field(default_factory=dict)
    login: Any = unattended.login
    clock: Callable[[], float] = time.monotonic
    began: float = field(default_factory=time.monotonic)
    """The platform's own logins (`own_logins.OwnLogins`)."""
    sent: dict[str, need.Told] = field(default_factory=dict)
    """Record ID -> (version, the need last reported for it, when)."""
    readings: dict[str, tuple[int, bool]] = field(default_factory=dict)
    """Record ID -> (version, the usage endpoint refused it with a `401`) of its last settled reading
    (`usage_settled`)."""
    unread: dict[str, need.Need] = field(default_factory=dict)
    """Record ID -> what the monitoring names since readings of it tell nothing about its login (`usage_settled`)."""
    signed: replaced.Signed = field(default_factory=dict)
    """The login last seen of each record (`replaced`); it stays while the record is gone."""
    tried: dict[str, Login] = field(default_factory=dict)
    """`Slot.key` -> the login whose refresh token the failed renewal of `retry_at` used; without one it holds back
    every login of the slot (`quota.renewal.Renewer.tried`)."""
    denied: dict[str, tuple[Login, float]] = field(default_factory=dict)
    """`Slot.key` -> (the login, its `retry_at`) that an answer of `renewal.REFUSALS` set."""
    unanswered: dict[str, Login] = field(default_factory=dict)
    """`Slot.key` -> the login a renewal was sent for that got no answer (`quota.renewal.Renewer.unanswered`)."""
    central: Callable[[Any, Mapping[str, Any] | None], bool] = here
    """Whether this device reads the quota of the owners the hub names it for (`program_quota.here`)."""
    measures: int = 0
    """`subscriptions.api` of the last tick while this device reads the quota of these records, else 0 (`_reads`)."""
    desired: Mapping[str, Any] | None = None
    """The desired state of the last tick: how this device asks for a renewal (`claims.allowed`)."""
    by_id: bool = False
    """The hub of the last tick lists the records of this kind (`program_records.API`), so its list can prove one gone
    (`_kept`)."""

    async def tick(self, desired: Mapping[str, Any] | None, now: float) -> None:
        self.desired = desired
        reading.begin_round(self.context, now)
        if not accepted(desired):
            need.watch_for(self.context, WATCH).keep(set())
            return  # no write path: never rotate at the provider (module docstring)
        self.began = self.clock()
        by_id = self.by_id = program_records.api(desired)
        self.measures = _level(desired) if self.central(self.context, desired) else 0
        if self.unread and not self.central(self.context, desired):
            self.unread.clear()  # another installation reads the quota now
        if by_id:
            central = handed.hands(self.context, desired)
            for waiting in await pending_further(self.context):
                await self._guarded(waiting.slot, now, self._settle(waiting, now, central))
        personal = program_records.api(desired, program_records.PERSONAL_API)
        named = owners(desired)
        seen: set[str] = set()
        for waiting in await pending_primaries(self.context):
            if waiting.slot.owner not in named:  # the duty moved before this device wrote its renewal
                await self._guarded(waiting.slot, now, self._flush_due(waiting, now))
        for owner in named:
            await self._guarded(Slot(owner), now, self.renew(owner, now))
            if not by_id:
                continue
            walk, report = Step(owner, "further"), Step(owner, "need")
            listed = personal or await program_records.is_org(self.context, owner)
            if listed and not self._waits(walk, now):
                await self._guarded(walk, now, self._further(owner, now))
            primary, further = self.primary.get(owner), self.further.get(owner, [])
            records = further if primary is None else [primary, *further]
            if not self._waits(report, now):
                await self._guarded(report, now, self._report(owner, records, now))
            seen.update(records)
        others = [org for org in await program_records.holding(self.context) if org not in named] if by_id else []
        for org in others:
            await self._guarded(Step(org, "records"), now, self._follow(org, now))
        self._forget(set(named), seen, set(others))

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
        per_owners: tuple[dict[str, Any], ...] = (self.primary, self.further)
        for per_owner in per_owners:
            for owner in [name for name in per_owner if name not in named]:
                del per_owner[owner]
        need.watch_for(self.context, WATCH).keep(seen)
        for record_id in {name for per_record in self._per_record() for name in per_record if name not in seen}:
            self._drop(record_id)

    def _per_record(self) -> tuple[dict[str, Any], ...]:
        """Everything kept of a login by its record ID."""
        return (
            self.reseal_after,
            self.facts,
            self.sent,
            self.readings,
            self.unread,
            self.items,
            self.mailboxes,
            self.logins,
            self.broken,
            self.failed,
            self.relogged,
            self.restored,
        )

    def _drop(self, record_id: str) -> None:
        """Forget what is kept of the record; an own login that still runs is cancelled."""
        running = self.logins.get(record_id)
        if running is not None:
            running[1].cancel()
        for per_record in self._per_record():
            per_record.pop(record_id, None)

    async def _seen(self, login: Login) -> None:
        """The record holds `login` now: nothing known of a login before it under the same ID holds for it
        (`replaced`)."""
        if replaced.seen(self.signed, login):
            self._drop(login[0])
            await replaced.forget(self.context, login[0])
            _line(self.context, f"program_stored_again id={login[0]}")

    async def renew(self, owner: str, now: float, *, force: bool = False) -> bool:
        """Renew the owner's primary login when it is due (module docstring); True when a new version was written."""
        slot = Slot(owner)
        # the cached login is read only while a wait runs: one made for a login before it does not hold it back
        if self._waits(slot, now) and self._waits(slot, now, await self._cached_login(owner)):
            return False
        waiting = await pending(self.context, owner)
        if waiting is not None:
            return await self._flush(waiting, now)
        return await self._renew(slot, now, force=force)

    async def _cached_login(self, owner: str) -> Login | None:
        """The login of the owner's cached primary record."""
        async with store_session(self.context.pool) as conn:
            return await cache.login_of(conn, owner, KIND)

    def _waits(self, slot: Slot | Step, now: float, login: Login | None = None) -> bool:
        """A failed try holds the next one back; one at the token endpoint not for another `login` than it was for."""
        if now >= self.retry_at.get(slot.key, float("-inf")):
            return False
        return login is None or self.tried.get(slot.key, login) == login

    def _hold(self, slot: Slot | Step, now: float, login: Login | None = None) -> None:
        self.retry_at[slot.key] = now + renewal.RETRY_S
        if login is None:
            self.tried.pop(slot.key, None)
        else:
            self.tried[slot.key] = login

    def _reads(self, owner: str, record_id: str) -> bool:
        """This device reads the quota of the record: of each towards a hub that takes its reading by ID, of the primary
        one alone towards an older hub (`program_quota.ProgramQuotaPoller._held`)."""
        level = PRIMARY_READING_API if record_id == self.primary.get(owner) else READING_API
        return self.measures >= level

    async def _settle(self, item: Pending, now: float, central: bool) -> None:
        """Hand the row of a further record to the central executors, or write it here (module docstring). While the
        row stands, nothing renews its record (`_further`, `_renew_now`)."""
        if not (central and await handed.hand(self.context, self.desired, item, _drop)):
            await self._flush_due(item, now)

    async def _flush_due(self, item: Pending, now: float) -> None:
        if not self._waits(item.slot, now):
            await self._flush(item, now)

    async def _further(self, owner: str, now: float) -> None:
        """The further records of an owner (module docstring): list, seal again, renew when due."""
        if now - self.listed.get(owner, float("-inf")) >= POLL_S:
            self.listed[owner] = now
            await subscriptions.sync_owner(self.context, owner, KIND)
        async with store_session(self.context.pool) as conn:
            items = [item for item in await subscriptions.cached_of(conn, owner, KIND) if not item.primary]
        self.further[owner] = [item.id for item in items]
        waiting = await _waiting_for(self.context, owner)
        for item in items:
            slot = Slot(owner, item.id)
            await self._seen(item.login)
            if item.id not in waiting and not self._waits(slot, now, item.login):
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

    @staticmethod
    def _login_judged(record: subscriptions.Subscription, version: int) -> Login:
        """The login the facts of `version` are of. They may be of a newer version than the `record` last read: then
        the version alone tells the login."""
        return record.id, version, record.login[2] if record.version == version else None

    def _judged(
        self, owner: str, login: Login, found: need.Facts, token: need.Need | None, now: float
    ) -> need.Need | None:
        """What the record needs (`login` with its facts `found`), marked for the monitoring (`need.Watch`): what its
        `token` needs (`_need`), else its address (`need.with_address`), else the end of the login (`need.with_end`),
        once the usage endpoint took the token of this version here, or where this device does not read the quota of the
        record. A renewal that is tried again takes nothing of that back."""
        record_id, version, _sig = login
        refused = self.readings.get(record_id) == (version, True)
        unread = self.unread.get(record_id) if found.token else None
        measured = found.token and not refused and unread is None
        need.watch_for(self.context, WATCH).mark(record_id, token or unread, now, measured=measured)
        wanted = need.with_address(self.context, self.desired, owner, login, token, found=found)
        taken = self.readings.get(record_id) == (version, False) and unread != need.UNREADABLE
        read = taken or not self._reads(owner, record_id)
        return need.with_end(self.desired, wanted, now, found=found, read=read)

    async def _report(self, owner: str, records: list[str], now: float) -> None:
        """Report what each record of an owner needs, and log in again what the platform can (module docstring)."""
        for record_id in records:
            known, record = self.facts.get(record_id), self.items.get(record_id)
            if known is None or record is None:
                continue
            at = reading.current(self.context, now)
            login = self._login_judged(record, known[0])
            if need.waits(self.context, self.desired, owner, login):
                continue
            await self.restore(record)
            # after a login that worked, `known` may still be the version before it: no second login in this round
            renewed = await self.ended(record, now) and record_id not in self.failed
            version, found = known
            token = await self._need(record, found, now, refused=self.readings.get(record_id) == (version, True))
            if token is not None and token.blocker != unattended.MAILBOX_MISSING and not renewed:
                self.start(record, now)
            wanted = self._judged(owner, login, found, token, now)
            if need.told(self.sent.get(record_id), version, wanted, now):
                continue
            read = self.readings.get(record_id)
            settled = read is not None and read[0] == version
            if wanted is None and found.token and not settled and self._reads(owner, record_id):
                continue  # only a settled reading of this version withdraws a need
            if wanted is not None and wanted.cause == need.LOGIN_INCOMPLETE:
                anew = await need.reread(self.context, record, now) if record.version == version else None
                if anew is None:
                    continue
                if not anew[1].empty:  # another login under the same ID and version: judged at the next tick
                    await self._seen(anew[0].login)
                    self.items[record_id], self.facts[record_id] = anew[0], (version, anew[1])
                    continue
                record = anew[0]
            item: dict[str, Any] = {"owner_id": owner, "subscription_id": record_id, "unavailable": True}
            item["fetched_at"] = time_text(at)
            item |= reading.copy_of(self.desired, record.record)
            if wanted is not None:
                item["need"] = wanted.body()
            if not await self._enqueue(item, self._login_judged(record, version), primary=record.primary):
                continue  # judged of a login that was replaced meanwhile: the new one is judged at the next tick
            self.sent[record_id] = (version, wanted, now)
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
        usage endpoint refused the login with, None when it did not. Only what is `SETTLED` counts and is reported, so
        nothing of a refused login that was `REPLACED` meanwhile; a `403` names no need, keeps the one of a `401` for
        the same version and withdraws one of another version, also after a restart (`refusals`); nothing towards a hub
        that keeps no need of these records by ID."""
        if not self.by_id:
            return renewal.Outcome.SETTLED
        await self._seen(item.login)
        watch = need.watch_for(self.context, WATCH)
        known = await refusals.known(self.context, item.id)
        renews = refusal == 401 and self._renewable(item) and not await self._settles(item, known, now)
        if renews and await self._renew_now(item, now):
            return renewal.Outcome.RENEWED
        if refusal is not None and not await self._stands(item):
            # replaced while it was read or renewed: what is known by now is of the login in its place, also under the
            # same ID and version, and the refusal says nothing about that one
            _line(self.context, f"program_answer_dropped id={item.id} status={refusal}")
            return renewal.Outcome.REPLACED
        if renews and self._postponed(item, now):
            self.unread.setdefault(item.id, need.WAITING)  # a `403` before stays until a reading settles otherwise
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
            await self.login_refused(item, now, known.renewed)
        await self._guarded(Step(item.owner, "need"), now, self._report(item.owner, [item.id], now))
        return renewal.Outcome.SETTLED

    async def _stands(self, item: subscriptions.Subscription) -> bool:
        """The record still holds the very login `item` (`subscriptions.stands`)."""
        async with store_session(self.context.pool) as conn:
            return await subscriptions.stands(conn, item.owner, item.login, primary=item.primary)

    async def _pending(self, item: subscriptions.Subscription) -> Pending | None:
        """The pending renewal of the record."""
        if item.primary:
            return await pending(self.context, item.owner)
        return (await _waiting_for(self.context, item.owner)).get(item.id)

    async def _settles(self, item: subscriptions.Subscription, known: refusals.Known, now: float) -> bool:
        """A `401` for this version settles that its login is refused, as `quota.renewal.Renewer.refused`."""
        return known.settles(item.version, now) and await self._pending(item) is None

    def _renewable(self, item: subscriptions.Subscription) -> bool:
        """The login may have a refresh token: it has one, or this version was not opened here yet."""
        known = self.facts.get(item.id)
        return known is None or known[0] != item.version or known[1].renewable

    def _postponed(self, item: subscriptions.Subscription, now: float) -> bool:
        """The renewal that just failed was not refused by the provider (`renewal.Renewer.waits`): it is tried again,
        or its new login is not written to the hub yet. False as well for a login that turned out to have no refresh
        token."""
        slot = Slot(item.owner, None if item.primary else item.id)
        denied = self._waits(slot, now) and self.denied.get(slot.key) == (item.login, self.retry_at[slot.key])
        return not denied and self._renewable(item)

    async def _renew_now(self, item: subscriptions.Subscription, now: float) -> bool:
        """Renew the record although it is not due; True when a new version was written. While one still waits for
        its write the provider is not asked again: the primary record's is written now, a further one's with the next
        tick."""
        slot = Slot(item.owner, None if item.primary else item.id)
        if self._waits(slot, now, item.login):
            return False
        waiting = await self._pending(item)
        if waiting is None:
            return await self._renew(slot, now, refused=item.login)
        return item.primary and await self._flush(waiting, now)

    async def _enqueue(self, item: dict[str, Any], login: Login, *, primary: bool) -> bool:
        """One `quota` outbox item; False when it was judged of another `login` than the cached one: an older hub counts
        it for the record it names, so for the login that took the place of the judged one."""
        sync = runtime(self.context)
        assert sync is not None  # the task runs on an enrolled device only
        async with store_session(self.context.pool) as conn, conn.transaction():
            if not await subscriptions.stands(conn, str(item["owner_id"]), login, primary=primary):
                _line(self.context, f"program_need_dropped id={login[0]}")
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
        if found.primary:
            raise cache.CredentialUnavailable("refused", "primary")  # never written by its ID: the row is kept
        return found.record

    async def _write(
        self, slot: Slot, sealed: Mapping[str, Any], base: Mapping[str, Any], *, renewed: bool = False
    ) -> int | None:
        """Write `sealed` as the renewal of exactly the record `base`; None after a `version_conflict`. `renewed`:
        it holds the login the provider gave (`cache.send_expecting`), no mark of a refused renewal."""
        version, sig = subscriptions.state_of(int(base["header"]["version"]), base)
        if renewed:
            ahead.stored(self.context, _login(sealed))
        if slot.record is None:
            return await cache.put_renewal(
                self.context, slot.owner, KIND, sealed, version, sig=sig, renewed=renewed, words=base
            )
        return await subscriptions.put_sealed(
            self.context, slot.owner, slot.record, version, sealed, sig=sig, kind=KIND, renewed=renewed, words=base
        )

    async def _renew(self, slot: Slot, now: float, *, force: bool = False, refused: Login | None = None) -> bool:
        """`refused`: the login a `401` was for; only that one is renewed before its time, no login that replaced it."""
        try:
            record = await self._fetch(slot)
            if record is None:
                if slot.record is None:
                    self.primary.pop(slot.owner, None)
                return False
            await self._seen(_login(record))
            self._replaced(_record_id(record), int(record["header"]["version"]))
            body = await cache.open_record(self.context, slot.owner, KIND, record)
        except (cache.CredentialUnavailable, cache.RecordRefused, HubRefusal, HubTransportError) as exc:
            _line(self.context, f"program_renew_failed {slot} stage=record error={type(exc).__name__}")
            self._hold(slot, now)
            return False
        try:
            version = int(record["header"]["version"])
            if slot.record is None:
                self.primary[slot.owner] = _record_id(record)
            record_id = _record_id(record)
            self.facts[record_id] = (version, need.facts(body, record))
            if slot.record is None:
                self.items[record_id] = subscriptions.Subscription(record_id, slot.owner, True, version, record)
            expiry = renewal.expires(body)
            force = force or refused == _login(record)
            if expiry is None or not (force or now >= expiry - renewal.RENEW_BEFORE_S):
                return False
            # only due: a new login is read first
            made = force or ahead.takes(self.context, f"renewal:{record_id}")
            return made and await self._exchange(slot, record, body, now, forced=force)
        finally:
            body.clear()

    async def _exchange(
        self, slot: Slot, record: Mapping[str, Any], body: dict[str, Any], now: float, *, forced: bool
    ) -> bool:
        login, url = _login(record), PROGRAM_TOKEN_URL
        version = login[1]
        try:
            seal = await cache.sealer(self.context, slot.owner, KIND, login[0], version=version, over=login[2])
        except cache.CredentialUnavailable as exc:
            _line(self.context, f"program_renew_failed {slot} stage=key reason={exc.reason}")
            self._hold(slot, now)
            return False
        grant = await claims.allowed(self.context, self.desired, owner=slot.owner, record_id=login[0], version=version)
        if grant is None:
            self._hold(slot, now, login)  # a passing failure: nothing is known of the login
            return False
        request = {
            "grant_type": "refresh_token",
            "client_id": PROGRAM_OAUTH_CLIENT_ID,
            "refresh_token": body["refresh_token"],
        }
        answer: dict[str, Any] = {}

        async def asked() -> tuple[int, Pending | None]:
            at = reading.current(self.context, now)  # what the answer counts from, not the start of the round
            async with self.client() as client:
                response = await client.post(url, json=request, timeout=renewal.TIMEOUT)
                answer.update(_answer(response))
                found = renewed(body, answer, at) if response.status_code == 200 else None
                if found is None:
                    return response.status_code, None
                stored = Pending(slot, version, record, seal(found))
                found.clear()
                await _keep(self.context, stored)  # store first: the row is the only copy of the new login
                return response.status_code, stored

        try:
            before = renewal.sent_before(self.unanswered, slot.key, login)
            status, item = await renewal.to_end(self.context, asked())
            if item is not None:
                _line(self.context, f"program_renewal_stored {slot} base={version}")
                self.unanswered.pop(slot.key, None)
                if forced:
                    await renewal.noted(self.context, item.id, item.writes, now)
                return await self._flush(item, now)
            words = renewal.refusal_words(status, answer, unanswered=before)
            if status in renewal.REFUSALS and answer.get("error") == "invalid_grant":
                _line(self.context, f"program_renew_refused {slot} {words}")
                marked = await self._refused(slot, login[0], body["refresh_token"], now)
                await self._give_back(slot, login, grant)
                return marked
            _line(self.context, f"program_renew_failed {slot} {words}")
            self._hold(slot, now, login)
            await self._give_back(slot, login, grant)
            if status in renewal.REFUSALS:
                self.denied[slot.key] = (login, self.retry_at[slot.key])
            return False
        except httpx.HTTPError as exc:
            _line(self.context, f"program_renew_failed {slot} error={type(exc).__name__}")
            if renewal.was_sent(exc):
                self.unanswered[slot.key] = login
            self._hold(slot, now, login)
            await self._give_back(slot, login, grant)
            return False
        finally:
            request.clear()
            answer.clear()

    async def _give_back(self, slot: Slot, login: Login, grant: claims.Grant) -> None:
        record_id, version, _sig = login
        await claims.give_back(self.context, grant, owner=slot.owner, record_id=record_id, version=version)

    async def _resealed(self, item: Pending) -> dict[str, Any]:
        """The pending record sealed again under the newest `CK` epoch this device holds, as `quota.renewal.flush`
        does on every attempt: a key rotation since the renewal (the hub refuses an older epoch with `epoch_stale`,
        before it compares the version) never strands the rotated refresh token in the row."""
        owner, (version, sig) = item.slot.owner, item.replaces
        body = await cache.open_record(self.context, owner, KIND, item.record)
        try:
            return await cache.seal(self.context, owner, KIND, item.id, version=version, body=body, over=sig)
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
                    stored = None  # never over a base from before the record was stored again: rebased or kept
                    if not await renewal.ended(self.context, item.base_record):
                        stored = await self._write(slot, sealed, item.base_record, renewed=True)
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
                if isinstance(detail, Pending):
                    self.retry_at.pop(slot.key, None)
                    return await self._flush(detail, now)
                _line(self.context, f"program_pending_kept {slot} error={type(exc).__name__}{detail}")
                self._hold(slot, now)
                return False
            if rebased is None:
                return False
            item = rebased
        self._hold(slot, now)
        _line(self.context, f"program_pending_kept {slot} error=attempts")
        return False

    async def _kept(self, item: Pending, exc: Exception) -> str | Pending | None:
        """None when the record a write failed for is provably gone (module docstring, step 4), else what the log line
        of the kept row says about it. A hub below `program_records.API` lists no records of this kind, so its list is
        not asked: it would prove nothing. The write of a primary record names no ID: when another record took its
        place, the hub refuses it as `renewal.REPLACED`. The moved row of a primary record that is a further one now
        (`quota.renewal`, step 8), which is written by its ID."""
        primary = item.slot.record is None
        asked = (*subscriptions.NOT_HELD, renewal.REPLACED) if primary else subscriptions.NOT_HELD
        if getattr(exc, "code", None) not in asked:
            return ""
        if not self.by_id:
            return f" record={subscriptions.UNPROVEN} reason=hub_api"
        held = await subscriptions.held_at_hub(self.context, item.slot.owner, item.id, KIND, primary=primary)
        if held == subscriptions.FURTHER:
            moved = replace(item, slot=Slot(item.slot.owner, item.id))
            await _keep(self.context, moved, moved=True)
            _line(self.context, f"program_pending_moved {moved.slot}")
            await subscriptions.read_primary(self.context, item.slot.owner, item.base_record)
            return moved
        return None if held is None else f" record={held}"

    async def _rebase(self, item: Pending) -> Pending | None:
        """After a `version_conflict`: the row merged into the current record (kept), or None (dropped) when the
        current record is no longer the login the renewal was made of (`renewal.follows`): a newer login or a logout
        won, a later renewal of the same login did (`renewal.outdated`), or it holds the renewed login already (an
        earlier write arrived, only its answer was lost), which only both
        tokens prove, as in `quota.renewal._rebase`. A record the hub does not
        answer is no proof that it is gone, and neither is another record in its place, which never takes these tokens:
        `_kept` decides."""
        slot = item.slot
        current = await self._fetch(slot)
        if current is None:
            raise cache.CredentialUnavailable("refused", "not_found")
        if _record_id(current) != item.id:
            raise cache.CredentialUnavailable("refused", renewal.REPLACED)
        base, now_body, new = [
            await cache.open_record(self.context, slot.owner, KIND, record)
            for record in (item.base_record, current, item.record)
        ]
        try:
            version = int(current["header"]["version"])
            if all(now_body.get(name) == new.get(name) for name in renewal.LOGIN_FIELDS):
                await _drop(self.context, item, renewal.WRITTEN, stands=version)
                return None
            reset = await renewal.ended(self.context, item.base_record)
            follows = renewal.follows(base, item.base_version, now_body, version, reset=reset)
            if renewal.outdated(base, new, now_body) or not follows:
                await _drop(self.context, item, "newer_login")
                return None
            merged = {name: value for name, value in now_body.items() if name != "relogin"}
            merged.update({name: new[name] for name in TOKEN_FIELDS if name in new})
            _addressed(merged, now_body)
            _addressed(merged, new)
            sealed = await cache.seal(
                self.context, slot.owner, KIND, item.id, version=version, body=merged, over=cache.signature(current)
            )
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
                over = cache.signature(current)
                sealed = await cache.seal(
                    self.context, slot.owner, KIND, record_id, version=version, body=marked, over=over
                )
                marked.clear()
                try:
                    stored = await self._write(slot, sealed, current)
                except cache.CredentialUnavailable as exc:
                    if not (slot.record is None and exc.code == renewal.REPLACED):
                        raise
                    stored = None  # another record in its place: the next read caches it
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
