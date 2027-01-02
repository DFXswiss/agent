"""Quota polling of further Claude subscriptions (KOR-69, ADR-090 section 4; 05-runner.md section 10.6).

`FurtherPoller.tick(desired, now)` (task `quota`, beside `subscription.SubscriptionPoller` for the primary records)
measures every further subscription of the owners this device polls (`quota_poll_owners`), only towards a hub whose
device state carries `subscriptions.api >= 1` (an older hub would refuse the item form):

- **which**: the owner's records are listed at the hub (`credentials.subscriptions.sync_owner`) when the owner is new
  here and then every `POLL_S`; every cached non-primary record of the owner is measured. Before it is measured, a
  record under an older `CK` epoch than the newest one this device holds is re-sealed (`subscriptions.reseal`), so a
  rotation of the owner's key by a client that does not know further subscriptions leaves none behind (a try that
  wrote nothing is not repeated within `POLL_S`);
- **when**: every `POLL_S` per record, also after a refusal of its token (`401`/`403`), so a passing refusal ends with
  the next reading; after `429` not before `max(Retry-After, 300 s)`; a new record and
  one whose version changed since its last measurement (a new login by hand or by the platform, a renewal, a re-seal) is
  measured at the next tick, which a login brings forward (`quota.after_login`), so a need reported for the former
  version is withdrawn at once and not after `POLL_S`; the wait after a `429` holds for a new version as well (the next
  measurement after it ends); when that early reading of a new version fails for a passing reason (a transport error or
  timeout, a status other than 200, 401, 403 and 429, an invalid document or one without windows), it is tried again
  after `renewal.EARLY_RETRY_S` (30, 60, 120, 240 s), not after `POLL_S`, until it settles (a reading, `401`/`403`,
  `429`) or the tries are used up; then the version is read with every round, without new early tries, until a reading
  settles;
- **how**: as for the primary record (`Authorization: Bearer`, `anthropic-beta: oauth-2025-04-20`, 8 s, no redirects),
  the token decrypted for this request only and never logged; a record without a token (not logged in) or that does
  not open is skipped and logged by ID;
- **result**: `quota {owner_id, subscription_id, windows, fetched_at}` for a valid document with windows,
  `quota {owner_id, subscription_id, unavailable: true, fetched_at}` for `401`/`403`, and for every other read without
  a reading its cause (`quota.outcome`), a record that does not open once per version. The
  readings mark no limit: further subscriptions serve no session of the owner.
- **renewal** (KOR-71, ADR-092 section 2; `renewal.Renewer`): on every tick, first every renewal this device stored
  but the hub has not confirmed is written again (`renewal.flush`, also for owners this device no longer measures);
  once the hub says the measurement runs centrally, a runner device hands each of them to the central executor
  instead, and a central executor first takes the ones handed to it (`central.renewals`, ADR-538 step P2);
  then a full login (`kind: "oauth_login"` with both tokens) of a measured owner is renewed `RENEW_BEFORE_S` before
  its `expires_at`, and a `401` of the usage endpoint for such a record renews it once instead of marking it not
  readable (a record that was renewed is measured at the next tick, with the new token; a `401` for that version
  settles, also after a restart: `quota.refusals`). A refused login uses up one refresh token at most until the
  endpoint takes a token of it again, or `renewal.REFUSED_AGAIN_S` passed: it is reported with its need and read on
  every `POLL_S`. When that renewal failed for a passing reason (`renewal.Renewer.waits`), no refusal is reported, only
  the cause of the missing reading (`quota.outcome`), and what was reported stays; the record is read and renewed again
  after `renewal.EARLY_RETRY_S`, then with its round. The expiry of each record version is read once (`expiry`).
- **account** (HOT-39, ADR-081 section 8): towards a hub with `subscriptions.api >= 3` the windows item carries
  `account_ref`, read from the profile endpoint once per record version after a `200` (`quota.account`), so the hub
  can tell which own subscriptions duplicate this one.
- **need** (2026-12-01, `quota.need`; only towards a hub with `subscriptions.api >= 4`): every item of a record that
  is not measurable, or will not be soon, carries `need {cause, blocker}`, but a `403` alone names none (`quota.need`),
  so the record stays in service; a record without token that must log in again (`relogin`) is reported `unavailable`
  with its need whenever the need changes. When the platform can sign in (the record's own mailbox or the owner's
  single one), the device logs the record in again by itself (`own_logins`, `login.unattended`, in the background, one
  login per record at a time): at once for a record that is not measurable and has a need (a `403` alone starts none),
  `need.EXPIRING_S` before the end of a token without refresh token. A failed login is the blocker of the
  record (`human_check`, `login_failed`); `own_logins` says how often it is tried again at most, which a restart of
  the daemon does not change (`quota.refusals`). The
  record is measured again at once (or once the wait after a `429` ended), so the hub learns the blocker without
  waiting for the next poll. An own login that succeeded and whose token the endpoint refuses all the same counts as
  `login_failed`, so no refusal starts one login after the other (`relogged`). `need.Watch` keeps since when each
  record cannot be measured, for the monitoring (`agent_runner.metrics.textfile`). A record whose token needs nothing
  and whose address nobody names carries `address_unknown` (`need.with_address`), one without a token as well; a
  record whose login never completed carries `login_incomplete` instead of any other cause, read from the hub again
  for each report (`need.reread`) and reported again every `need.REPEAT_S`; when that read finds a login stored again
  under the same ID and version (`stored_again`), no missing login is reported for it, and it is measured as a new
  version is. A login the address round has not judged yet is attended to and measured after the next one
  (`need.waits`).
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

import httpx

from agent_runner.central import renewals as handed
from agent_runner.credentials import subscriptions
from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.login import unattended
from agent_runner.orgs.db import session as store_session
from agent_runner.quota import account, ahead, need, outcome, refusals, renewal, replaced, unopened
from agent_runner.quota import reading as read_of
from agent_runner.quota.own_logins import Ended, OwnLogins
from agent_runner.quota.parsers import UsageInvalid, windows_snapshot
from agent_runner.quota.reader import ClientFactory, default_client
from agent_runner.quota.subscription import (
    OAUTH_BETA,
    POLL_S,
    RATE_LIMIT_MIN_S,
    OwnerState,
    retry_after,
)
from agent_runner.sessions.records import time_text
from agent_runner.sync.runtime import runtime

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def api(desired: Mapping[str, Any] | None) -> bool:
    """The hub announces `subscriptions.api >= 1` in its device state."""
    found = None if desired is None else desired.get("subscriptions")
    version = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(version, int) and not isinstance(version, bool) and version >= 1


def owners(desired: Mapping[str, Any] | None) -> list[str]:
    """The well-formed owners of `quota_poll_owners`, sorted."""
    listed = [] if desired is None else desired.get("quota_poll_owners")
    if not isinstance(listed, list):
        return []
    return sorted({item for item in listed if isinstance(item, str) and _UUID_RE.fullmatch(item)})


@dataclass
class FurtherPoller(OwnLogins):
    context: Any
    url: str
    client: ClientFactory = default_client
    listed: dict[str, float] = field(default_factory=dict)
    """Owner -> time of its last list."""
    records: dict[str, OwnerState] = field(default_factory=dict)
    """Record ID -> its schedule."""
    reseal_after: dict[str, float] = field(default_factory=dict)
    """Record ID -> when a re-seal may be tried again (one try per `POLL_S` that wrote nothing)."""
    expiry: dict[str, tuple[int, float | None]] = field(default_factory=dict)
    """Record ID -> (version, expiry of its access token or None when it is no renewable full login)."""
    renewer: renewal.Renewer | None = None
    refs: dict[str, tuple[int, str]] = field(default_factory=dict)
    """Record ID -> (version, `account_ref` of its token), HOT-39."""
    desired: Mapping[str, Any] | None = None
    facts: dict[str, tuple[int, need.Facts]] = field(default_factory=dict)
    """Record ID -> (version, what the judgement of its need reads)."""
    mailboxes: dict[str, tuple[int, bool, float]] = field(default_factory=dict)
    """Record ID -> (version, the platform can sign in with a mailbox, when that was read)."""
    logins: dict[str, tuple[int, asyncio.Task[Ended]]] = field(default_factory=dict)
    """Record ID -> (version, the platform's own login running for it)."""
    broken: dict[str, Ended] = field(default_factory=dict)
    """Record ID -> the end of its login in `logins` that gave no result (`own_logins`)."""
    failed: dict[str, tuple[int, str, float]] = field(default_factory=dict)
    """Record ID -> (version, blocker of the platform's last own login, when it may be tried again); kept through a
    restart in `runner.login_refusal` (`refusals.Known.failed`)."""
    failures: dict[str, int] = field(default_factory=dict)
    """Record ID -> its failed own logins in a row (`own_logins`)."""
    given_up: dict[str, float] = field(default_factory=dict)
    """Record ID -> when its last own login ended, while the platform tries none any more (`own_logins`)."""
    relogged: dict[str, int] = field(default_factory=dict)
    """Record ID -> the version its last own login started for, while the endpoint has not taken the new token yet."""
    restored: dict[str, subscriptions.Login] = field(default_factory=dict)
    sent: dict[str, need.Told] = field(default_factory=dict)
    """Record ID -> (version, the need last reported for it without a token, when)."""
    polled: dict[str, int] = field(default_factory=dict)
    """Record ID -> the version of its last measurement (a newer version is measured at once)."""
    limited: dict[str, float] = field(default_factory=dict)
    """Record ID -> the end of the wait after its last `429` (a newer version waits for it as well)."""
    unopened: dict[str, tuple[int, bool]] = field(default_factory=dict)
    """Record ID -> the version that last did not open (`subscription_unusable` is logged once per version)."""
    early: dict[str, tuple[int, int]] = field(default_factory=dict)
    """Record ID -> (a new version whose early reading has not settled yet, its passing failures so far)."""
    spent: dict[str, int] = field(default_factory=dict)
    """Record ID -> the version whose early tries are used up and of which no reading has settled since."""
    handed: set[str] = field(default_factory=set)
    """Record ID of every renewal a central executor writes (`central.renewals.hand`), as of this tick: this device
    neither writes it nor renews the record again."""
    signed: replaced.Signed = field(default_factory=dict)
    """The login last seen of each record (`replaced`); it stays while the record is gone."""
    login: Any = unattended.login
    """The platform's own login (`login.unattended.login`; tests replace it)."""
    clock: Callable[[], float] = time.monotonic
    """What measures how long an own login took (tests replace it)."""
    began: float = field(default_factory=time.monotonic)
    """The `clock` at the start of this round, the moment its `now` names."""

    def hasten(self, record_id: str, now: float) -> bool:
        """The record is read in the next round (`quota.after_limit`: the read after a `429` of the access); False
        when this device does not measure it or a wait holds (`OwnerState.hasten`)."""
        state = self.records.get(record_id)
        return state is not None and state.hasten(now)

    def settled(self, record_id: str) -> float:
        """The time of the record's last read the usage endpoint answered, `-inf` without one."""
        state = self.records.get(record_id)
        return float("-inf") if state is None else state.settled_at

    def renewals(self) -> renewal.Renewer:
        if self.renewer is None:
            self.renewer = renewal.Renewer(context=self.context)
        self.renewer.client, self.renewer.desired = self.client, self.desired
        return self.renewer

    async def renew_due(self, item: subscriptions.Subscription, now: float, *, force: bool = False) -> bool:
        """Renew a full login when it is due (module docstring); True when a new version was written."""
        known = self.expiry.get(item.id)
        if known is None or known[0] != item.version:
            try:
                async with subscriptions.opened(self.context, item) as body:
                    known = (item.version, renewal.expires(body))
            except CredentialUnavailable:
                return False  # perhaps a key not synced yet: read again at the next tick
            self.expiry[item.id] = known
        if known[1] is None or not (force or now >= known[1] - renewal.RENEW_BEFORE_S):
            return False
        if item.id in self.handed or (not force and ahead.only_new(self.context)):
            return False
        return await self.renewals().renew(item, now, force=force)

    def renewal_waits(self, item: subscriptions.Subscription, now: float) -> bool:
        """The renewal of this full login failed and the provider did not refuse it (`renewal.Renewer.waits`)."""
        known = self.expiry.get(item.id)
        return known is not None and known[1] is not None and self.renewals().waits(item, now)

    async def tick(self, desired: Mapping[str, Any] | None, now: float) -> None:
        self.desired, self.began = desired, self.clock()
        read_of.begin_round(self.context, now)
        named = owners(desired) if api(desired) else []
        self.handed.clear()
        if api(desired):
            await handed.take(self.context, desired)  # a central executor: the renewals runner devices handed to it
            central = handed.hands(self.context, desired)
            for waiting in await renewal.pending(self.context):
                if central and await handed.hand(self.context, desired, waiting):
                    self.handed.add(waiting.id)
                    continue  # the central executor writes it (ADR-538 step P2)
                await self.renewals().write(waiting, now)
        self.listed = {owner: at for owner, at in self.listed.items() if owner in named}
        seen: set[str] = set()
        for owner in named:
            if now - self.listed.get(owner, -POLL_S) >= POLL_S:
                self.listed[owner] = now
                await subscriptions.sync_owner(self.context, owner)
            async with store_session(self.context.pool) as conn:
                found = [item for item in await subscriptions.cached_of(conn, owner) if not item.primary]
            for item in found:
                seen.add(item.id)
                read_of.begin(self.context)
                if replaced.seen(self.signed, item.login):
                    await self.anew(item)
                read = self.polled.get(item.id) == item.version or ahead.renewed(self.context, item.login)
                if read and ahead.only_new(self.context):
                    continue  # read already: a new login goes first
                if now >= self.reseal_after.get(item.id, float("-inf")):
                    if await subscriptions.reseal(self.context, item):
                        continue  # measured at the next tick, with the re-sealed version
                    self.reseal_after[item.id] = now + POLL_S
                if await self.renew_due(item, now):
                    continue  # measured at the next tick, with the new token
                if need.waits(self.context, desired, owner, item.login):
                    continue  # measured once the address round judged this login
                stands = await self.attend(item, now) if need.api(desired) else item
                await self.due(stands, now)
        self.forget(seen)

    def forget(self, seen: set[str]) -> None:
        """Drop what is kept per record for every record that is no longer listed (a running own login is
        cancelled)."""
        for per_record in (*self.per_record(), self.limited):
            for record_id in [name for name in per_record if name not in seen]:
                self.drop(record_id, per_record)
        need.watch_for(self.context, "further").keep(seen)

    def per_record(self) -> tuple[dict[str, Any], ...]:
        """Everything kept of a login by its record ID; only the wait after a `429` (`limited`) holds for the next one
        as well."""
        return (
            self.records,
            self.reseal_after,
            self.expiry,
            self.refs,
            self.facts,
            self.mailboxes,
            self.logins,
            self.broken,
            self.failed,
            self.failures,
            self.given_up,
            self.relogged,
            self.restored,
            self.sent,
            self.polled,
            self.unopened,
            self.early,
            self.spent,
        )

    def drop(self, record_id: str, per_record: dict[str, Any]) -> None:
        """Forget what `per_record` keeps of the record; an own login that still runs is cancelled."""
        known = per_record.pop(record_id, None)
        if per_record is self.logins and known is not None:
            known[1].cancel()

    async def anew(self, item: subscriptions.Subscription) -> None:
        """Another login was stored under the ID of the record known here (`replaced`): nothing known of the former one
        holds for it, and it is measured at once, or once the wait after a `429` ended."""
        for per_record in self.per_record():
            self.drop(item.id, per_record)
        until = self.limited.get(item.id, 0.0)
        self.records[item.id] = OwnerState(next_at=until, limited_until=until)
        await replaced.forget(self.context, item.id)
        self.line(f"stored_again id={item.id}")

    async def stored_again(self, item: subscriptions.Subscription, found: need.Facts) -> subscriptions.Subscription:
        """The hub holds another login (`anew`) under the ID and the version of the record judged here."""
        replaced.seen(self.signed, item.login)
        await self.anew(item)
        self.facts[item.id] = (item.version, found)
        return item

    async def facts_of(self, item: subscriptions.Subscription) -> need.Facts | None:
        """What the judgement reads of the record version, None when it does not open (logged by the poll)."""
        known = self.facts.get(item.id)
        if known is not None and known[0] == item.version:
            return known[1]
        try:
            async with subscriptions.opened(self.context, item) as body:
                found = need.facts(body, item.record)
        except CredentialUnavailable:
            return None
        self.facts[item.id] = (item.version, found)
        return found

    async def harvest(self, item: subscriptions.Subscription, now: float) -> None:
        """The outcome of the record's own login once it ended: renewed (measured with the new version) or the
        blocker of the version it started for; either way the record is measured again at once, or once the wait after
        its last `429` ended."""
        if not await self.ended(item, now):
            return
        state = self.records.setdefault(item.id, OwnerState())
        if item.id not in self.failed:
            state.refused_version = None  # the version it was refused for is replaced
        # measured again at once, but never within the wait after a `429`
        state.next_at = max(now, self.limited.get(item.id, float("-inf")))

    async def need_of(self, item: subscriptions.Subscription, now: float, *, refused: bool) -> need.Need | None:
        """The record's need now (`quota.need`), None without one or when the record does not open."""
        found = await self.facts_of(item)
        if found is None or need.cause(found, now, refused=refused) is None:
            return None
        mailbox = await self.can_sign_in(item, now)
        failed, given_up = self.blocker(item), self.gave_up(item, now)
        return need.judge(found, now, refused=refused, mailbox=mailbox, failed=failed, given_up=given_up)

    async def reported(self, item: subscriptions.Subscription, wanted: need.Need | None) -> need.Need | None:
        """The need the hub is told, given what the record's token needs (`need.with_address`)."""
        found = await self.facts_of(item)
        if found is None:
            return wanted
        return need.with_address(self.context, self.desired, item.owner, item.login, wanted, found=found)

    async def attend(self, item: subscriptions.Subscription, now: float) -> subscriptions.Subscription:
        """Start the platform's own login when it is due and possible, and report a record without token that must
        log in again (module docstring); the record to go on with, which the hub may hold anew (`stored_again`)."""
        await self.restore(item)
        await self.harvest(item, now)
        state = self.records.setdefault(item.id, OwnerState())
        refused = state.refused_version == item.version  # a `401`; a `403` starts no own login
        found = await self.facts_of(item)
        if found is None:
            return item
        wanted = await self.need_of(item, now, refused=refused)
        if wanted is not None and wanted.blocker != "mailbox_missing":
            self.start(item, now)
        if found.token:
            return item
        need.watch_for(self.context, "further").mark(item.id, wanted, now, measured=False)
        wanted = await self.reported(item, wanted)
        if need.told(self.sent.get(item.id), item.version, wanted, now):
            return item
        if wanted is not None and wanted.cause == need.LOGIN_INCOMPLETE:
            read = await need.reread(self.context, item, now)
            if read is None or not read[1].empty:
                return item if read is None else await self.stored_again(*read)
            item = read[0]
        if wanted is not None:
            base = {"owner_id": item.owner, "subscription_id": item.id, "unavailable": True}
            at = time_text(read_of.at(self.context, now))
            if not await self.enqueue(item, {**base, "fetched_at": at, "need": wanted.body()}):
                return item  # judged of a login that was replaced meanwhile: the new one is judged at the next tick
            self.line(f"need_reported id={item.id} cause={wanted.cause} blocker={wanted.blocker}")
        self.sent[item.id] = (item.version, wanted, now)  # only now: one that could not be stored is reported again
        return item

    async def due(self, item: subscriptions.Subscription, now: float) -> None:
        if need.waits(self.context, self.desired, item.owner, item.login):
            return  # the hub held another login (`stored_again`), which the address round has not judged yet
        state = self.records.setdefault(item.id, OwnerState())
        changed = self.polled.get(item.id) != item.version
        at_once = changed and now >= self.limited.get(item.id, float("-inf"))  # a new version
        if not at_once and now < state.next_at:
            return
        old = not at_once or ahead.renewed(self.context, item.login)
        if old and not ahead.takes(self.context, f"read:{item.id}"):
            return
        await self.poll(item, state, now)

    async def _token(self, item: subscriptions.Subscription, now: float) -> str | None:
        """The record's token, None without one; the version counts as measured once the record opened (a new version
        that does not open yet, e.g. its key not synced, is tried again at the next tick and logged once)."""
        try:
            async with subscriptions.opened(self.context, item) as body:
                token = body.get("token")
                self.facts[item.id] = (item.version, need.facts(body, item.record))  # an answer never lacks its need
        except CredentialUnavailable as exc:
            told = (item.version, outcome.accepted(self.desired))  # told again once the hub takes the cause
            if self.unopened.get(item.id) != told:
                self.line(f"subscription_unusable id={item.id} reason={exc.reason}")
                await self.gave_none(item, outcome.UNOPENED, now)
            self.unopened[item.id] = told
            await unopened.failed(
                self.context, self.desired, owner=item.owner, login=item.login, primary=item.primary, now=now
            )
            return None
        unopened.opened(self.context, item.login)
        self.polled[item.id] = item.version
        if not isinstance(token, str) or not token:
            self.over(item)  # settled: a record without token is not read
            self.line(f"subscription_logged_out id={item.id}")
            await self.gave_none(item, outcome.NO_LOGIN, now)
            return None
        return token

    def over(self, item: subscriptions.Subscription) -> None:
        """The early reading of the record is over: a reading settled."""
        self.early.pop(item.id, None)
        self.spent.pop(item.id, None)

    def again(self, item: subscriptions.Subscription, state: OwnerState, now: float) -> None:
        """After a passing failure: the early reading of a new version is tried again, bounded
        (`renewal.EARLY_RETRY_S`, module docstring); any other reading waits for its round (`POLL_S`)."""
        known = self.early.get(item.id)
        if known is None:
            return
        failures = known[1]
        if failures >= len(renewal.EARLY_RETRY_S):
            del self.early[item.id]
            self.spent[item.id] = item.version
            self.line(f"early_read_failed id={item.id} tries={failures + 1}")
            return
        self.early[item.id] = (item.version, failures + 1)
        state.next_at = now + renewal.EARLY_RETRY_S[failures]
        self.line(f"early_read_again id={item.id} after={renewal.EARLY_RETRY_S[failures]:.0f}")

    async def poll(self, item: subscriptions.Subscription, state: OwnerState, now: float) -> None:
        state.next_at = now + POLL_S
        read_of.begin(self.context)
        if self.polled.get(item.id) != item.version:
            self.early[item.id] = (item.version, 0)  # the early reading of a new version (module docstring)
        token = await self._token(item, now)
        if token is None:
            return
        headers = {"Authorization": f"Bearer {token}", "anthropic-beta": OAUTH_BETA, "Accept": "application/json"}
        try:
            async with self.client() as client:
                response = await client.get(self.url, headers=headers)
        except httpx.HTTPError as exc:
            self.line(f"poll_failed id={item.id} error={type(exc).__name__}")
            await self.gave_none(item, outcome.UNREACHABLE, now)
            self.again(item, state, now)
            return
        finally:
            headers.clear()
        if response.status_code == 200:
            self.taken(item)
            if account.api(self.desired):
                await self.learn(item, token)
        await self.answer(item, state, response, now)

    def taken(self, item: subscriptions.Subscription) -> None:
        """The endpoint took the record's token: the own login it may come from has not failed."""
        self.relogged.pop(item.id, None)

    async def refuse(
        self, item: subscriptions.Subscription, state: OwnerState, now: float, renewed: int | None
    ) -> None:
        """The endpoint refused the token of this version (`own_logins.OwnLogins.login_refused`)."""
        self.over(item)  # settled: the token is refused
        state.settled_at = now
        await self.login_refused(item, now, renewed)

    async def learn(self, item: subscriptions.Subscription, token: str) -> None:
        """The account behind the record's token, once per version (module docstring)."""
        known = self.refs.get(item.id)
        if known is not None and known[0] == item.version:
            return
        found = await account.read_ref(self.client, self.url, token)
        if found is None:
            self.line(f"account_unreadable id={item.id}")
            return
        self.refs[item.id] = (item.version, found)

    async def answer(
        self, item: subscriptions.Subscription, state: OwnerState, response: httpx.Response, now: float
    ) -> None:
        status = response.status_code
        base = {"owner_id": item.owner, "subscription_id": item.id}
        if status in (401, 403):
            await self.refused(item, state, status, now)
            return
        if status == 429:
            self.over(item)  # settled: the wait after a `429` decides the next reading
            state.next_at = now + max(retry_after(response.headers.get("retry-after"), now), RATE_LIMIT_MIN_S)
            self.limited[item.id] = state.limited_until = state.next_at
            self.line(f"rate_limited id={item.id}")
            await self.gave_none(item, outcome.RATE_LIMITED, now)
            return
        if status != 200:
            self.line(f"poll_failed id={item.id} status={status}")
            await self.gave_none(item, outcome.PROVIDER_ERROR, now)
            self.again(item, state, now)
            return
        try:
            windows = windows_snapshot(response.json())
        except (UsageInvalid, ValueError) as exc:
            detail = exc.field if isinstance(exc, UsageInvalid) else "json"
            self.line(f"usage_invalid id={item.id} field={detail}")
            await self.gave_none(item, outcome.INVALID_ANSWER, now)
            self.again(item, state, now)
            return
        if not windows:
            self.line(f"no_windows id={item.id}")
            await self.gave_none(item, outcome.NO_WINDOWS, now)
            self.again(item, state, now)
            return
        self.over(item)  # settled: a reading
        await self.reading_settled(item.login, await self.facts_of(item), now, refused=False, read=True)
        state.settled_at, state.refused_version = now, None
        reading: dict[str, Any] = {**base, "windows": windows}
        known = self.refs.get(item.id)
        if known is not None and known[0] == item.version and account.api(self.desired):
            reading["account_ref"] = known[1]
        if await self.enqueue(item, await self.with_need(item, reading, now, refused=False, read=True)):
            self.line(f"reported id={item.id} windows={len(windows)}")

    async def gave_none(self, item: subscriptions.Subscription, cause: str, now: float) -> None:
        """Tell a hub that takes it why this read of the record gave no reading (`quota.outcome`)."""
        if outcome.accepted(self.desired):
            base = {"owner_id": item.owner, "subscription_id": item.id}
            await self.enqueue(item, outcome.failure(base, cause, read_of.at(self.context, now)))

    async def refused(self, item: subscriptions.Subscription, state: OwnerState, status: int, now: float) -> None:
        """The endpoint refused the token (`401`) or its reading (`403`; module docstring, "renewal" and "need")."""
        known = await refusals.known(self.context, item.id)
        if status == 401 and not await self.renewals().refused(item, now):
            if await self.renew_due(item, now, force=True):
                state.next_at = now  # measured again at the next tick, with the new token
                return
            async with store_session(self.context.pool) as conn:
                stands = await subscriptions.stands(conn, item.owner, item.login, primary=item.primary)
            if not stands:  # a new login under the same ID meanwhile: measured at once at the next tick
                self.line(f"answer_dropped id={item.id} status={status}")
                return
            if self.renewal_waits(item, now):
                self.line(f"renewal_waits id={item.id}")
                await self.gave_none(item, outcome.PROVIDER_ERROR, now)
                if need.api(self.desired):
                    need.watch_for(self.context, "further").waits(item.id, now)
                if self.spent.get(item.id) != item.version:
                    self.early.setdefault(item.id, (item.version, 0))
                self.again(item, state, now)
                return
        refused = status == 401 or known.refused == item.version  # a `403` keeps the need of a `401` for this version
        state.refused_version = item.version if refused else None
        await self.reading_settled(item.login, await self.facts_of(item), now, refused=refused)
        await self.refuse(item, state, now, known.renewed)
        self.line(f"quota_unavailable id={item.id} status={status}")
        reading = {"owner_id": item.owner, "subscription_id": item.id, "unavailable": True}
        await self.enqueue(item, await self.with_need(item, reading, now, refused=refused, read=False))

    async def with_need(
        self, item: subscriptions.Subscription, reading: dict[str, Any], now: float, *, refused: bool, read: bool
    ) -> dict[str, Any]:
        """The item with its `fetched_at` and, towards a hub that takes it, the record's need (module docstring);
        `refused`: the endpoint answered `401` for this version, `read`: it answered with windows."""
        found = {**reading, "fetched_at": time_text(read_of.at(self.context, now))}
        if not need.api(self.desired):
            return found
        wanted = await self.need_of(item, now, refused=refused)
        seen = wanted
        if seen is None and not read:  # a `403`: the monitoring alone names it, with what stops the platform's login
            judged = await self.need_of(item, now, refused=True)
            seen = need.UNREADABLE if judged is None else replace(need.UNREADABLE, blocker=judged.blocker)
        need.watch_for(self.context, "further").mark(item.id, seen, now, measured=read)
        wanted = await self.reported(item, wanted)
        if wanted is not None:
            found["need"] = wanted.body()
            self.line(f"need id={item.id} cause={wanted.cause} blocker={wanted.blocker}")
        return found

    async def enqueue(self, item: subscriptions.Subscription, reading: dict[str, Any]) -> bool:
        """One `quota` outbox item about the login `item`; False once another login took its place: the hub would count
        it for that one, since it names the record alone."""
        sync = runtime(self.context)
        assert sync is not None  # the task runs on an enrolled device only
        async with store_session(self.context.pool) as conn, conn.transaction():
            if not await subscriptions.stands(conn, item.owner, item.login, primary=item.primary):
                self.line(f"item_dropped id={item.id}")
                return False
            await sync.enqueue(conn, "quota", {**reading, **read_of.copy_of(self.desired, item.record)})
        sync.pusher.notify()
        return True
