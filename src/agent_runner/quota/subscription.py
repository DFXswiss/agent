"""Quota polling of Claude subscriptions (05-runner.md section 10.6, 03-api.md section 6.1 `quota` and
`quota_poll_owners`; ADR-010).

`SubscriptionPoller.tick(now)` (task `quota`) polls the usage endpoint `AGENT_RUNNER_ANTHROPIC_USAGE_URL` for every
owner that is due:

- **who**: owners named in `quota_poll_owners` of the last desired state (the hub names this device only when it is
  the online eligible device with the newest runner; the election is authoritative - the owner's sessions may run on
  another device); an owner whose `claude_subscription` record is not cached here, or was refused when it was last
  fetched, is fetched from the hub (at most once per `POLL_S`; `404` or a failed fetch of a record that is not cached
  skips the owner until then) after the desired state and the logs were refreshed (the owner may be ahead of the
  device's log copy; while the refresh fails nothing is fetched);
- **when**: every 900 s per owner, a new record version (a new login) or another record at once; after `429` not before
  `max(Retry-After, 300 s)` (a `Retry-After` above 24 h counts as 24 h);
- **how**: `GET` with `Authorization: Bearer <token>`, `anthropic-beta: oauth-2025-04-20`, `Accept:
  application/json`, 8 s timeout, no redirects (a redirect is a failure); the token is decrypted for this request
  only (`credentials.cache.open_record`) and never logged, stored or put into an error;
- **refusal**: every `401`/`403` is told to the hub with an outbox item `quota {owner_id, unavailable: true,
  fetched_at}`, which drops the owner's older windows, so the web shows "not available" instead of an old snapshot
  (KOR-05). It holds nothing back: the record is read again after `POLL_S` like every other, so a passing refusal ends
  with the next reading;
- **result**: `200` with a valid document -> `parsers.windows_snapshot` -> one outbox item `quota {owner_id, windows,
  fetched_at}` (none when the document reports no window); a malformed document, another status or a transport
  error is logged (status or error type only) and polled again after the interval;
- **failure** (`quota.outcome`): every read without a reading tells the hub its cause, so the subscription is listed
  with it and never as one nobody measured.
- **no limits** (KONZEPT E-73, ADR-818 section 6): a reading marks nothing on this device and an item carries no
  `limited` any more - the hub derives the state of the subscription from the windows it is sent and keeps the
  limits itself (`hub.access_limit`).
- **account** (HOT-39, ADR-081 section 8): towards a hub with `subscriptions.api >= 3` a `200` of the usage endpoint
  is followed by one read of the profile endpoint with the same token per record version (`quota.account`); the
  windows item then carries `account_ref`, so the hub recognises an own subscription whose account is already an
  organization's subscription. A failed read is tried again at the next poll.
- **need** (2026-12-01, `quota.need`): towards a hub with `subscriptions.api >= 4` every item of a primary record that
  is not measurable, or whose token without refresh token ends within `need.EXPIRING_S`, carries `need {cause,
  blocker}`; a `403` alone names no need (`quota.need`), so the record stays in service, and only withdraws the need of
  another version (`quota.refusals`); `need.Watch` keeps since when it cannot be measured (monitoring).
  Towards a hub that takes the write (`accepts_renewal`), the platform logs the record in by itself when it can sign in
  (`own_logins`, `login.unattended`), with the same blockers and bounds as a further record and as every record of the
  second program (`quota.further`, "need"); towards an older one the blocker is `manual`: its owner logs it in.
  A record whose token needs nothing and whose address nobody names carries `address_unknown` (`need.with_address`);
  one without a token is reported `unavailable` with it, before its failure `no_login`. A record whose login never
  completed carries `login_incomplete` instead. A version the address round has not judged yet is measured after the
  next one (`need.waits`).
- **renewal** (`renewal.Renewer`, its steps 5a and 7): by this device, the one the hub names - only a central executor
  once one is eligible for the owner (KONZEPT E-62, E-95) -, and only towards a hub that takes the write
  (`accepts_renewal`); a full login with a refresh token is renewed `renewal.RENEW_BEFORE_S` before its end and once
  after a `401`, before anything is reported, exactly as the further records and the second program's logins. While that
  renewal fails for a passing reason no refusal is reported, only the cause of the missing reading (`quota.outcome`),
  and what was reported stays; the record is read again after `renewal.EARLY_RETRY_S`, once until a reading settles,
  then with its round. A login without a refresh token, and every login towards an older hub, is reported at its first
  `401`. A renewal this device stored is written also after the hub named another device for the owner (`write_moved`):
  the row is the only copy of the rotated refresh token. A record the provider refused to renew holds no token any more:
  it is reported `unavailable` with its need, before its failure `no_login`.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

import httpx

from agent_runner.credentials import cache, subscriptions
from agent_runner.credentials.subscriptions import Login, Subscription
from agent_runner.login import unattended
from agent_runner.model.provision import owner_secret
from agent_runner.orgs.book import book_for
from agent_runner.orgs.db import session as store_session
from agent_runner.quota import account, ahead, need, outcome, reading, refusals, renewal, replaced, unopened
from agent_runner.quota.own_logins import Ended, OwnLogins
from agent_runner.quota.parsers import UsageInvalid, windows_snapshot
from agent_runner.quota.reader import (
    MAX_RETRY_AFTER_S,
    POLL_S,
    RATE_LIMIT_MIN_S,
    ClientFactory,
    backoff,
    default_client,
    retry_after,
)
from agent_runner.reconcile import logs, state, wire
from agent_runner.reconcile.engine import Run
from agent_runner.sessions.records import time_text
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

__all__ = [
    "MAX_RETRY_AFTER_S",
    "POLL_S",
    "RATE_LIMIT_MIN_S",
    "ClientFactory",
    "SubscriptionPoller",
    "default_client",
    "retry_after",
]

KIND = "claude_subscription"
OAUTH_BETA = "oauth-2025-04-20"
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def accepts_renewal(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes the renewal write of a primary record of this kind without a request
    (`subscriptions.primary_renewal` of the device state); an older one refuses it."""
    found = None if desired is None else desired.get("subscriptions")
    return isinstance(found, Mapping) and found.get("primary_renewal") is True


@dataclass
class OwnerState:
    next_at: float = 0.0
    polled_version: int | None = None
    """The record version of the last read of `SubscriptionPoller`: another one is a new login."""
    refused_version: int | None = None
    """The record version whose token the endpoint refused with `401`, until windows of it (`quota.need`); it holds no
    read back."""
    limited_until: float = 0.0
    """The end of the wait the usage endpoint demanded after its last `429`."""
    settled_at: float = float("-inf")
    """The time of the last read the usage endpoint answered (a document or a refused token)."""
    tries: int = 0
    """The early tries of `SubscriptionPoller` after a passing failure of a renewal, until a reading settles."""
    record_id: str | None = None
    """The record `SubscriptionPoller` keeps this state for: another one may take its place at the same version."""
    sig: str | None = None
    """The signature of the login read last: another one may be stored under the same ID and version (`replaced`)."""

    def hasten(self, now: float) -> bool:
        """Make the next read due now (`quota.after_limit`: the read after a `429` of the access); False while the
        wait after a `429` of the usage endpoint holds."""
        if now < self.limited_until:
            return False
        self.next_at = now
        return True


@dataclass
class SubscriptionPoller(OwnLogins):
    context: Any
    url: str
    client: ClientFactory = default_client
    owners: dict[str, OwnerState] = field(default_factory=dict)
    # last fetch attempt of a named owner's record that was not cached (the `now` of `tick`, wall seconds)
    fetched: dict[str, float] = field(default_factory=dict)
    desired: Mapping[str, Any] | None = None
    refs: dict[str, tuple[int, str]] = field(default_factory=dict)
    """Owner -> (record version, `account_ref` of its token), HOT-39."""
    facts: dict[str, tuple[int, str, need.Facts]] = field(default_factory=dict)
    """Owner -> (record version, record ID, what the judgement of its need reads)."""
    copies: dict[str, tuple[int, Mapping[str, Any]]] = field(default_factory=dict)
    """Owner -> (record version, the sealed record the last read was made of), which every item names (`reading`)."""
    renewer: renewal.Renewer | None = None
    signed: replaced.Signed = field(default_factory=dict)
    """The login last seen of each record (`replaced`); it stays while the record is gone."""
    mailboxes: dict[str, tuple[int, bool, float]] = field(default_factory=dict)
    logins: dict[str, tuple[int, asyncio.Task[Ended]]] = field(default_factory=dict)
    broken: dict[str, Ended] = field(default_factory=dict)
    failed: dict[str, tuple[int, str, float]] = field(default_factory=dict)
    failures: dict[str, int] = field(default_factory=dict)
    given_up: dict[str, float] = field(default_factory=dict)
    relogged: dict[str, int] = field(default_factory=dict)
    restored: dict[str, Login] = field(default_factory=dict)
    login: Any = unattended.login
    clock: Callable[[], float] = time.monotonic
    began: float = field(default_factory=time.monotonic)
    """The platform's own logins (`own_logins.OwnLogins`), by record ID."""

    def hasten(self, owner: str, now: float) -> bool:
        """The owner's subscription is read in the next round (`quota.after_limit`); False when this device does
        not poll the owner or a wait holds (`OwnerState.hasten`)."""
        state = self.owners.get(owner)
        return state is not None and state.hasten(now)

    def owner_of(self, record_id: str) -> str | None:
        """The owner whose primary record this poller reads now, None for a record it does not read."""
        return next((owner for owner, state in self.owners.items() if state.record_id == record_id), None)

    def settled(self, owner: str) -> float:
        """The time of the owner's last read the usage endpoint answered, `-inf` without one."""
        state = self.owners.get(owner)
        return float("-inf") if state is None else state.settled_at

    async def eligible(self, desired: Mapping[str, Any] | None, now: float) -> list[tuple[str, int]]:
        """`(owner, cached record version)` of the owners this device polls now (module docstring)."""
        listed = [] if desired is None else desired.get("quota_poll_owners")
        named = (
            {item for item in listed if isinstance(item, str) and _UUID_RE.fullmatch(item)}
            if isinstance(listed, list)
            else set()
        )
        for owner in [name for name in self.fetched if name not in named]:
            del self.fetched[owner]
        if not named:
            return []
        polled: list[tuple[str, int]] = []
        refreshed: bool | None = None
        for owner in sorted(named):
            async with store_session(self.context.pool) as conn:
                current = await cache.cached(conn, owner, KIND)
            unread = current is None or (owner, KIND) in cache.refused(self.context)
            if unread and now - self.fetched.get(owner, -POLL_S) >= POLL_S:
                if refreshed is None:
                    refreshed = await self._refresh_logs()
                if refreshed:  # else fetched at the next tick; a version cached here is read meanwhile
                    self.fetched[owner] = now
                    try:
                        current = await cache.again(self.context, owner, KIND)
                    except Exception as exc:
                        self.line(f"credential_fetch_failed owner={owner} error={type(exc).__name__}")
            if current is not None:
                polled.append((owner, current[0]))
        return polled

    async def _refresh_logs(self) -> bool:
        """The desired state and the logs up to the hub's heads before an unprompted record is judged: a newly elected
        owner may be ahead of the device's log copy, and a record judged against a stale copy would be refused and
        audited although it is rightful (decisions/KOR-17.md, decisions/ACC-FINAL.md #10)."""
        sync = runtime(self.context)
        if sync is None:  # not enrolled: no hub to ask
            return False
        run = Run(context=self.context, sync=sync, book=book_for(self.context))
        try:
            await state.fetch_state(run)
            if run.halted is None:
                await logs.sync_logs(run)
        except (HubRefusal, HubTransportError, wire.ResponseInvalid) as exc:
            self.line(f"logs_refresh_failed error={type(exc).__name__}")
            return False
        return run.halted is None

    async def tick(self, desired: Mapping[str, Any] | None, now: float) -> None:
        self.desired, self.began = desired, self.clock()
        reading.begin_round(self.context, now)
        polled = await self.eligible(desired, now)
        for owner in [name for name in self.owners if name not in {o for o, _ in polled}]:
            del self.owners[owner]
            self.refs.pop(owner, None)
            self.facts.pop(owner, None)
            self.copies.pop(owner, None)
        need.watch_for(self.context, "primary").keep({known[1] for known in self.facts.values()})
        await self.write_moved({owner for owner, _ in polled}, now)
        for owner, version in polled:
            state = self.owners.setdefault(owner, OwnerState())
            state = await self._of_record(owner, state)
            renewed = ahead.renewed(self.context, self._read(owner, state.record_id or "", version))
            if (renewed or state.polled_version == version) and ahead.only_new(self.context):
                continue  # read already: a new login goes first
            if await self.renew_due(owner, version, now):
                continue  # read at the next tick, with the new token
            if need.waits(self.context, desired, owner, self._read(owner, state.record_id or "", version)):
                continue  # measured once the address round judged this login
            await self.attend(owner, state, version, now)
            if state.polled_version is None and now < state.limited_until:  # another record within the demanded wait
                state.polled_version, state.next_at = version, state.limited_until
                await self._begin(owner)
                await self.gave_none(owner, outcome.RATE_LIMITED, now, version)
                continue
            known = state.polled_version == version or now < state.limited_until  # else a new login: read at once
            if known and now < state.next_at:
                continue
            if (known or renewed) and not ahead.takes(self.context, f"read:{state.record_id or owner}"):
                continue
            await self.poll(owner, state, now)
        held = {state.record_id for state in self.owners.values()}
        for record_id in [name for name in {*self.restored, *self.mailboxes} if name not in held]:
            self.drop(record_id)

    def drop(self, record_id: str) -> None:
        """Forget what is kept of the platform's own logins of the record; one that still runs is cancelled."""
        running = self.logins.get(record_id)
        if running is not None:
            running[1].cancel()
        per_records: tuple[dict[str, Any], ...] = (
            self.mailboxes,
            self.logins,
            self.broken,
            self.failed,
            self.failures,
            self.given_up,
            self.relogged,
            self.restored,
        )
        for per_record in per_records:
            per_record.pop(record_id, None)

    async def attend(self, owner: str, state: OwnerState, version: int, now: float) -> None:
        """Take the outcome of the platform's own login of the record once it ended, and start one when it is due and
        possible, as `further.FurtherPoller.attend` (module docstring)."""
        if not (accepts_renewal(self.desired) and need.api(self.desired)):
            return
        item = await self._cached(owner)
        if item is None or not self._same(item.login, state, version):
            return  # replaced since this round began: attended to at the next tick
        await self.restore(item)
        if await self.ended(item, now):
            if item.id not in self.failed:
                state.refused_version = None  # the version it was refused for is replaced
            state.next_at = max(now, state.limited_until)  # read again at once, never within a demanded wait
        known = await self.facts_of(owner, version)
        if known is None:
            return
        wanted = await self.need_of(owner, known, now, refused=state.refused_version == version)
        if wanted is not None and wanted.blocker != unattended.MAILBOX_MISSING:
            self.start(item, now)

    async def need_of(
        self, owner: str, known: tuple[int, str, need.Facts], now: float, *, refused: bool
    ) -> need.Need | None:
        """What the token of the primary record (`known`, as `facts_of`) needs, judged as a further one's; `manual`
        towards a hub that takes no login of the platform for it (`accepts_renewal`). None as well when another login
        took its place: a report of the former one is not sent (`enqueue`)."""
        version, record_id, found = known
        if not accepts_renewal(self.desired):
            return need.judge_primary(found, now, refused=refused)
        if need.cause(found, now, refused=refused) is None:
            return None
        item, state = await self._cached(owner), self.owners.get(owner)
        if item is None or (item.id, item.version) != (record_id, version):
            return None
        if state is not None and not self._same(item.login, state, version):
            return None  # stored again under the same ID and version: `known` and `refused` are of the former login
        mailbox = await self.can_sign_in(item, now)
        failed, given_up = self.blocker(item), self.gave_up(item, now)
        return need.judge(found, now, refused=refused, mailbox=mailbox, failed=failed, given_up=given_up)

    async def write_moved(self, polled: set[str], now: float) -> None:
        """Write the stored renewals of the owners this device does not poll (any more), without asking the provider
        (module docstring); one that breaks waits like a failed one (`Renewer.write`) and never stops the others or the
        readings."""
        if not accepts_renewal(self.desired):
            return
        for waiting in await renewal.pending_primaries(self.context):
            if waiting.owner in polled:
                continue  # `renew_due`
            try:
                await self.renewals().write(waiting, now)
            except Exception as exc:
                self.line(f"renewal_write_failed owner={waiting.owner} error={type(exc).__name__}")

    def renewals(self) -> renewal.Renewer:
        if self.renewer is None:
            self.renewer = renewal.Renewer(context=self.context)
        self.renewer.client, self.renewer.desired = self.client, self.desired
        return self.renewer

    async def renewable(self, owner: str, version: int) -> tuple[Subscription, need.Facts] | None:
        """The owner's record at `version` with its facts when this device may renew it (module docstring); only the
        very login this round reads (`OwnerState.sig`), as one that took its place under the same ID and version has
        facts of its own."""
        if not accepts_renewal(self.desired):
            return None
        known = await self.facts_of(owner, version)
        if known is None or known[0] != version or not known[2].renewable:
            return None
        current, state = await self._cached(owner), self.owners.get(owner)
        if current is None or (current.version, current.id) != known[:2]:
            return None
        if state is not None and not self._same(current.login, state, version):
            return None
        return current, known[2]

    async def renew_due(self, owner: str, version: int, now: float) -> bool:
        """Write a renewal the hub has not confirmed, or renew the login when it is due; True when the record may have a
        new version. A renewal that ended without one leaves the login of this round, which is read now."""
        if not accepts_renewal(self.desired):
            return False
        waiting = await renewal.pending_primary(self.context, owner)
        if waiting is not None:
            state = self.owners.get(owner)
            read = self._read(owner, (state and state.record_id) or "", version)
            return await self.renewals().write(waiting, now) and await self._login(owner) != read
        found = await self.renewable(owner, version)
        if found is None:
            return False
        item, facts = found
        if facts.expires is None or now < facts.expires - renewal.RENEW_BEFORE_S or ahead.only_new(self.context):
            return False
        return await self.renewals().renew(item, now) or await self._moved(item)

    async def _moved(self, item: Subscription) -> bool:
        """Another version or record than `item` is cached now (the renewal read it at the hub)."""
        return await self._login(item.owner) != item.login

    async def _begin(self, owner: str) -> Subscription | None:
        """The read of the owner's cached record, which is answered, begins (`quota.reading`)."""
        reading.begin(self.context)
        current = await self._cached(owner)
        if current is None:
            self.copies.pop(owner, None)
        else:
            self.copies[owner] = (current.version, current.record)
        return current

    async def _token(self, owner: str, current: Subscription) -> str | None:
        """The token of `current`, the login this read goes on with (`_begin`). What the judgement of its need reads is
        taken from the same body, so an answer about this token never lacks its need."""
        try:
            body = await cache.open_record(self.context, owner, KIND, current.record)
        except cache.CredentialUnavailable as exc:
            self.line(f"credential_unusable owner={owner} reason={exc.reason}")
            raise
        try:
            self.facts[owner] = (current.version, current.id, need.facts(body, current.record))
            return owner_secret(KIND, body)
        finally:
            body.clear()

    async def _reads(self, owner: str, login: Login) -> None:
        """The read goes on with `login`, which may have been stored since this round began."""
        state = self.owners.get(owner)
        if replaced.seen(self.signed, login):
            self.refs.pop(owner, None)
            self.drop(login[0])
            self.facts.pop(owner, None)
            if state is not None:
                state.refused_version, state.tries = None, 0
            await replaced.forget(self.context, login[0])
        if state is not None and state.record_id == login[0]:
            state.sig = login[2]

    @staticmethod
    def _begins(state: OwnerState, version: int) -> None:
        """`version` is the one read now; another one than before has its own early tries."""
        if state.polled_version != version:
            state.polled_version, state.tries = version, 0

    async def poll(self, owner: str, state: OwnerState, now: float) -> None:
        """One read of the login cached now, which may have been stored since the round chose the owner: its identity is
        taken before it is opened, so a failure to open counts for that very login, never for the one before it."""
        state.next_at = now + POLL_S
        current = await self._begin(owner)
        if current is None:
            return  # gone meanwhile: `eligible` decides with the next round
        version = current.version
        self._begins(state, version)
        await self._reads(owner, current.login)
        try:
            token = await self._token(owner, current)
        except cache.CredentialUnavailable:
            # both say nothing any more once another login took its place (`enqueue`, `unopened`)
            await self.gave_none(owner, outcome.UNOPENED, now, version)
            await unopened.failed(self.context, self.desired, owner=owner, login=current.login, primary=True, now=now)
            return
        unopened.opened(self.context, current.login)
        if need.waits(self.context, self.desired, owner, current.login):
            state.next_at = now  # stored since the address round of this tick: measured once that round judged it
            return
        if token is None:
            if await self.signed_out(owner, state, now, version):
                # the hub holds another login under the same ID and version (`_reads`)
                await self.poll(owner, state, now)
                return
            again = None if state.record_id is None else need.again_at(self.context, state.record_id, version, now)
            state.next_at = state.next_at if again is None else min(state.next_at, again)
            await self.gave_none(owner, outcome.NO_LOGIN, now, version)
            return
        headers = {"Authorization": f"Bearer {token}", "anthropic-beta": OAUTH_BETA, "Accept": "application/json"}
        try:
            async with self.client() as client:
                response = await client.get(self.url, headers=headers)
        except httpx.HTTPError as exc:
            self.line(f"poll_failed owner={owner} error={type(exc).__name__}")
            await self.gave_none(owner, outcome.UNREACHABLE, now, version)
            return
        if response.status_code == 200:
            self.relogged.pop(self.facts[owner][1], None)  # the token is taken: the own login it may come from worked
            if account.api(self.desired):
                await self.learn(owner, version, token)
        await self.answer(owner, state, response, now, version)

    async def learn(self, owner: str, version: int, token: str) -> None:
        """The account behind the owner's token, once per record version (module docstring)."""
        known = self.refs.get(owner)
        if known is not None and known[0] == version:
            return
        found = await account.read_ref(self.client, self.url, token)
        if found is None:
            self.line(f"account_unreadable owner={owner}")
            return
        self.refs[owner] = (version, found)

    def ref(self, owner: str, version: int) -> str | None:
        known = self.refs.get(owner)
        return known[1] if known is not None and known[0] == version and account.api(self.desired) else None

    async def _cached(self, owner: str) -> Subscription | None:
        """The owner's cached record."""
        async with store_session(self.context.pool) as conn:
            found = await cache.cached(conn, owner, KIND)
        return None if found is None else Subscription(str(found[1]["header"]["id"]), owner, True, *found)

    async def _login(self, owner: str) -> Login | None:
        """The login of the owner's cached record."""
        async with store_session(self.context.pool) as conn:
            return await cache.login_of(conn, owner, KIND)

    def _read(self, owner: str, record_id: str, version: int) -> Login:
        """The login of the owner's record this round reads at `version`; without a signature while this poller reads
        another record, or none."""
        state = self.owners.get(owner)
        return record_id, version, None if state is None or state.record_id != record_id else state.sig

    @staticmethod
    def _same(login: Login | None, state: OwnerState, version: int) -> bool:
        """`login` is the one `state` read at `version`."""
        return login is not None and login[:2] == (state.record_id, version) and state.sig in (None, login[2])

    async def _of_record(self, owner: str, state: OwnerState) -> OwnerState:
        """The state of the owner's cached record. Nothing known of a former record holds for another one, which is read
        at once; only a wait the usage endpoint demanded stays."""
        login = await self._login(owner)
        record_id = None if login is None else login[0]
        again = login is not None and replaced.seen(self.signed, login)
        if login is not None and again:
            self.drop(login[0])
            await replaced.forget(self.context, login[0])
        if again or state.record_id not in (None, record_id):
            state = OwnerState(next_at=state.limited_until, limited_until=state.limited_until)
            self.owners[owner] = state
            self.refs.pop(owner, None)
            self.facts.pop(owner, None)
        state.record_id, state.sig = record_id, None if login is None else login[2]
        return state

    async def answer(self, owner: str, state: OwnerState, response: httpx.Response, now: float, version: int) -> None:
        """Act on the endpoint's answer (module docstring); `version` is the record version whose token was sent."""
        status = response.status_code
        # an answer for a login that was replaced meanwhile says nothing about the one in its place, which the next tick
        # reads at once; the wait a `429` demands holds for that one too
        if status != 429 and not self._same(await self._login(owner), state, version):
            self.line(f"answer_dropped owner={owner} status={status}")
            return
        if status in (401, 403):
            await self.refused(owner, state, status, now, version=version)
            return
        if status == 429:
            state.next_at = state.limited_until = now + backoff(response, now)
            self.line(f"rate_limited owner={owner}")
            await self.gave_none(owner, outcome.RATE_LIMITED, now, version)
            return
        if status != 200:
            self.line(f"poll_failed owner={owner} status={status}")
            await self.gave_none(owner, outcome.PROVIDER_ERROR, now, version)
            return
        try:
            windows = windows_snapshot(response.json())
        except (UsageInvalid, ValueError) as exc:
            detail = exc.field if isinstance(exc, UsageInvalid) else "json"
            self.line(f"usage_invalid owner={owner} field={detail}")
            await self.gave_none(owner, outcome.INVALID_ANSWER, now, version)
            return
        state.settled_at, state.tries = now, 0
        if not windows:  # reported nowhere, so it ends no mark either (`quota.refusals`)
            self.line(f"no_windows owner={owner}")
            await self.gave_none(owner, outcome.NO_WINDOWS, now, version)
            return
        state.refused_version = None
        if state.record_id is not None:  # the marks of the record that was read, whichever is cached by now
            known = self.facts.get(owner)
            facts = known[2] if known is not None and known[:2] == (version, state.record_id) else None
            await self.reading_settled((state.record_id, version, state.sig), facts, now, refused=False, read=True)
        await self.report(owner, windows, now, self.ref(owner, version), version)

    async def gave_none(self, owner: str, cause: str, now: float, version: int) -> None:
        """Tell a hub that takes it why this read of the record at `version` gave no reading (`quota.outcome`)."""
        if outcome.accepted(self.desired):
            at = reading.at(self.context, now)
            await self.enqueue(outcome.failure({"owner_id": owner}, cause, at), version)

    async def refused(self, owner: str, state: OwnerState, status: int, now: float, *, version: int) -> None:
        """The endpoint refused the token (`401`) or its reading (`403`; module docstring, "need" and "renewal")."""
        found = await self.renewable(owner, version) if status == 401 else None
        item = None if found is None or await self.renewals().refused(found[0], now) else found[0]
        if item is not None and await self.renewals().renew(item, now, force=True):
            state.next_at = now  # read at the next tick, with the new token
            return
        known = await self.facts_of(owner, version)
        if not self._same(await self._login(owner), state, version):
            # replaced since `answer` compared them, for example while the renewal was under way: neither the refusal
            # nor the failed renewal says anything about the login in its place
            self.line(f"answer_dropped owner={owner} status={status}")
            return
        if item is not None and self.renewals().waits(item, now):
            self.line(f"renewal_waits owner={owner}")
            await self.gave_none(owner, outcome.PROVIDER_ERROR, now, version)
            if need.api(self.desired):
                need.watch_for(self.context, "primary").waits(item.id, now)
            if state.tries < len(renewal.EARLY_RETRY_S):
                state.next_at = now + renewal.EARLY_RETRY_S[state.tries]
                state.tries += 1
            return
        before = refusals.Known() if known is None else await refusals.known(self.context, known[1])
        refused = status == 401 or before.refused == version  # a `403` keeps the need of a `401` for this version
        state.refused_version = version if refused else None
        if known is not None:
            await self.reading_settled(self._read(owner, known[1], version), known[2], now, refused=refused)
            current = await self._cached(owner) if known[1] in self.relogged else None
            if current is not None and self._same(current.login, state, version):  # else the refusal is not its own
                await self.login_refused(current, now, before.renewed)
        self.line(f"quota_unavailable owner={owner} status={status}")
        await self.unavailable(owner, state, now, version, refused=refused)

    async def signed_out(self, owner: str, state: OwnerState, now: float, version: int) -> bool:
        """A record without a token: one the provider refused to renew is reported with its need (module docstring), one
        its owner logged out needs nothing but its address (`nameless`); True as there."""
        known = await self.facts_of(owner, version)
        if known is not None and known[2].relogin and not known[2].token and need.api(self.desired):
            await self.unavailable(owner, state, now, version, refused=False)
            return False
        return await self.nameless(owner, version, now)

    async def unavailable(self, owner: str, state: OwnerState, now: float, version: int, *, refused: bool) -> None:
        state.settled_at, state.tries = now, 0
        at = time_text(reading.at(self.context, now))
        item = {"owner_id": owner, "unavailable": True, "fetched_at": at}
        await self.enqueue(await self.with_need(owner, version, item, now, refused=refused, read=False), version)

    async def report(
        self,
        owner: str,
        windows: list[dict[str, Any]],
        now: float,
        account_ref: str | None = None,
        version: int | None = None,
    ) -> None:
        at = time_text(reading.at(self.context, now))
        item: dict[str, Any] = {"owner_id": owner, "windows": windows, "fetched_at": at}
        if account_ref is not None:
            item["account_ref"] = account_ref
        if version is not None:
            item = await self.with_need(owner, version, item, now, refused=False, read=True)
        if await self.enqueue(item, version):
            self.line(f"reported owner={owner} windows={len(windows)}")

    async def facts_of(self, owner: str, version: int) -> tuple[int, str, need.Facts] | None:
        """The primary record's version, its ID and what the judgement of its need reads, once per version (None when it
        does not open). All of it is of the one cached row whose body is opened, which a login may have made newer than
        `version`, the one this read began with: the hub removes a record by the version a need names. None as well
        when another record took the place of the one this tick reads."""
        known = self.facts.get(owner)
        if known is not None and known[0] == version:
            return known
        current = await self._cached(owner)
        state = self.owners.get(owner)
        if current is None:
            return None
        if state is not None and state.record_id not in (None, current.id):
            return None
        try:
            body = await cache.open_record(self.context, owner, current.kind, current.record)
        except cache.CredentialUnavailable:
            return None
        try:
            known = (current.version, current.id, need.facts(body, current.record))
        finally:
            body.clear()
        self.facts[owner] = known
        return known

    async def nameless(self, owner: str, version: int, now: float) -> bool:
        """Report a record without a token whose login never completed or whose address nobody names (module
        docstring); True, with nothing reported, when the hub holds another login in its place, under the same ID and
        version and cached here by now."""
        known = await self.facts_of(owner, version) if need.takes_address(self.desired) else None
        if known is None:
            return False
        opened, record_id, found = known
        login = self._read(owner, record_id, opened)
        wanted = need.with_address(self.context, self.desired, owner, login, None, found=found)
        if wanted is not None and wanted.cause == need.LOGIN_INCOMPLETE:
            item = await self._cached(owner)
            if item is None or (item.version, item.id) != (opened, record_id):
                return False  # replaced since: judged with the next reading
            read = await need.reread(self.context, item, now)
            if read is None:
                return False
            if not read[1].empty:
                self.facts[owner] = (opened, record_id, read[1])
                return True
            self.copies[owner] = (opened, read[0].record)
        if wanted is not None:
            at = time_text(reading.at(self.context, now))
            report = {"owner_id": owner, "unavailable": True, "fetched_at": at}
            if await self.enqueue(report | self._named(wanted, record_id), opened):
                self.line(f"need owner={owner} cause={wanted.cause} blocker={wanted.blocker}")
        return False

    async def with_need(
        self, owner: str, version: int, item: dict[str, Any], now: float, *, refused: bool, read: bool
    ) -> dict[str, Any]:
        """The item with the primary record's need towards a hub that takes it (`quota.need`, module docstring);
        `refused`: the endpoint answered `401` for this version, `read`: it answered with windows."""
        if not need.api(self.desired):
            return item
        known = await self.facts_of(owner, version)
        if known is None:
            return item
        opened, record_id, found = known
        seen = wanted = await self.need_of(owner, known, now, refused=refused)
        if seen is None and not read:  # a `403`: the monitoring alone names it, with what stops the platform's login
            judged = await self.need_of(owner, known, now, refused=True)
            seen = need.UNREADABLE if judged is None else replace(need.UNREADABLE, blocker=judged.blocker)
        need.watch_for(self.context, "primary").mark(record_id, seen, now, measured=read)
        login = self._read(owner, record_id, opened)
        wanted = need.with_address(self.context, self.desired, owner, login, wanted, found=found)
        if wanted is None:
            return item
        self.line(f"need owner={owner} cause={wanted.cause} blocker={wanted.blocker}")
        return {**item, **self._named(wanted, record_id)}

    @staticmethod
    def _named(wanted: need.Need, record_id: str) -> dict[str, Any]:
        """`need` of an item; `login_incomplete` with the ID of its record, which the hub removes by it alone."""
        named = {"subscription_id": record_id} if wanted.cause == need.LOGIN_INCOMPLETE else {}
        return {**named, "need": wanted.body()}

    async def enqueue(self, item: dict[str, Any], version: int | None = None) -> bool:
        """One `quota` outbox item; False without a sync runtime (not enrolled). The item names the owner alone, so the
        hub counts it for the login it holds: nothing is sent of a `version` whose login was replaced meanwhile, under
        the owner or by its ID (`subscriptions.stands`), and no login takes its place between the comparison and the end
        of the transaction that stores the item."""
        sync = runtime(self.context)
        if sync is None:
            return False
        owner = str(item["owner_id"])
        copied = self.copies.get(owner)
        if copied is not None and version in (None, copied[0]):
            item = {**item, **reading.copy_of(self.desired, copied[1])}
        state = self.owners.get(owner)
        async with store_session(self.context.pool) as conn, conn.transaction():
            if (
                version is not None
                and state is not None
                and state.record_id is not None
                and not (
                    await subscriptions.stands(conn, owner, (state.record_id, version, state.sig), primary=True)
                    and self._same(await cache.login_of(conn, owner, KIND, hold=True), state, version)
                )
            ):
                self.line(f"item_dropped owner={owner}")
                return False
            await sync.enqueue(conn, "quota", item)
        sync.pusher.notify()
        return True
