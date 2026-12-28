"""Quota polling of Claude subscriptions towards a hub that takes a reading without a record ID (05-runner.md section
10.6, 03-api.md section 6.1 `quota` and `quota_poll_owners`; ADR-010).

A hub of `subscriptions.BY_ID_API` takes every reading by record ID: `further.FurtherPoller` measures them all, and this
poller polls nothing. Towards an older one it reads the one record of an owner the forms without an ID mean
(`credentials.own_order`), because that hub refuses its reading by ID.

`SubscriptionPoller.tick(now)` (task `quota`) polls the usage endpoint `AGENT_RUNNER_ANTHROPIC_USAGE_URL` for every
owner that is due:

- **who**: owners named in `quota_poll_owners` of the last desired state (the hub names this device only when it is
  the online eligible device with the newest runner; the election is authoritative - the owner's sessions may run on
  another device); an owner whose `claude_subscription` record is not cached here is fetched from the hub (at most
  once per `POLL_S`; `404` or a failed fetch skips the owner until then) after the desired state and the logs were
  refreshed (the owner may be ahead of the device's log copy; while the refresh fails nothing is fetched);
- **when**: every 900 s per owner, a new record version (a new login) or another record at once; after `429` not before
  `max(Retry-After, 300 s)` (a `Retry-After` above 24 h counts as 24 h);
- **how**: `GET` with `Authorization: Bearer <token>`, `anthropic-beta: oauth-2025-04-20`, `Accept:
  application/json`, 8 s timeout, no redirects (a redirect is a failure); the token is decrypted for this request
  only (`credentials.cache.opened`) and never logged, stored or put into an error;
- **feature detection**: the first `401`/`403` marks the credential `quota_unavailable`: that record version is not
  polled again for 24 h (setup tokens may not be accepted by the endpoint) and one outbox item `quota {owner_id,
  unavailable: true, fetched_at}` tells the hub, which drops the owner's older windows, so the web shows "not
  available" instead of an old snapshot (KOR-05). A new version of the credential (a new login) is polled at once;
- **result**: `200` with a valid document -> `parsers.windows_snapshot` -> one outbox item `quota {owner_id, windows,
  fetched_at}` (none when the document reports no window); a malformed document, another status or a transport
  error is logged (status or error type only) and polled again after the interval.
- **no limits** (KONZEPT E-73, ADR-818 section 6): a reading marks nothing on this device and an item carries no
  `limited` any more - the hub derives the state of the subscription from the windows it is sent and keeps the
  limits itself (`hub.access_limit`).
- **account** (HOT-39, ADR-081 section 8): towards a hub with `subscriptions.api >= 3` a `200` of the usage endpoint
  is followed by one read of the profile endpoint with the same token per record version (`quota.account`); the
  windows item then carries `account_ref`, so the hub recognises an own subscription whose account is already an
  organization's subscription. A failed read is tried again at the next poll.
- **need** (2026-12-01, `quota.need`): towards a hub with `subscriptions.api >= 4` every item of a record that
  is not measurable, or whose token without refresh token ends within `need.EXPIRING_S`, carries `need {cause,
  blocker: "manual"}` - its owner logs it in; a `403` alone names no need (`quota.need`), so the record stays in
  service, and only withdraws the need of another version (`quota.refusals`); `need.Watch` keeps since when it cannot be
  measured (monitoring).
- **renewal** (`renewal.Renewer`, its steps 5a and 7): only a central executor (`central.role.acting`; KONZEPT E-62,
  E-95) and only towards a hub that takes the write (`accepts_renewal`); a full login with a refresh token is renewed
  `renewal.RENEW_BEFORE_S` before its end and once after a `401`, before anything is reported, exactly as the records
  renewed by their ID and the second program's logins. While that renewal fails for a passing reason nothing is
  reported and what was reported stays; the record is read again after `renewal.EARLY_RETRY_S`, once until a reading
  settles, then with its round. A login without a refresh token, and every login on an ordinary runner or towards an
  older hub, is reported at its first `401`. A renewal this device stored is written whatever its role is now, and also
  after the hub named another device for the owner (`write_moved`): the row is the only copy of the rotated refresh
  token. A record the provider refused to renew holds no token any more: its need is reported once per version and day.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx

from agent_runner.central import role
from agent_runner.credentials import cache, subscriptions
from agent_runner.credentials.subscriptions import Subscription
from agent_runner.model.provision import owner_secret
from agent_runner.orgs.book import book_for
from agent_runner.orgs.db import session as store_session
from agent_runner.quota import account, need, refusals, renewal
from agent_runner.quota.parsers import UsageInvalid, windows_snapshot
from agent_runner.quota.reader import (
    MAX_RETRY_AFTER_S,
    RATE_LIMIT_MIN_S,
    ClientFactory,
    backoff,
    default_client,
    retry_after,
)

__all__ = [
    "MAX_RETRY_AFTER_S",
    "POLL_S",
    "RATE_LIMIT_MIN_S",
    "ClientFactory",
    "SubscriptionPoller",
    "default_client",
    "retry_after",
]
from agent_runner.reconcile import logs, state, wire
from agent_runner.reconcile.engine import Run
from agent_runner.sessions.records import time_text
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

KIND = "claude_subscription"
POLL_S = 900.0
UNAVAILABLE_S = 24 * 3600.0
OAUTH_BETA = "oauth-2025-04-20"
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def accepts_renewal(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes the renewal write of this kind through the form without an ID and without a request
    (`subscriptions.primary_renewal` of the device state); an older one refuses it."""
    found = None if desired is None else desired.get("subscriptions")
    return isinstance(found, Mapping) and found.get("primary_renewal") is True


@dataclass
class OwnerState:
    next_at: float = 0.0
    polled_version: int | None = None
    """The record version of the last read of `SubscriptionPoller`: another one is a new login."""
    unavailable_version: int | None = None
    unavailable_until: float = 0.0
    refused_version: int | None = None
    """The record version whose token the endpoint refused with `401`, until windows of it (`quota.need`)."""
    limited_until: float = 0.0
    """The end of the wait the usage endpoint demanded after its last `429`."""
    settled_at: float = float("-inf")
    """The time of the last read the usage endpoint answered (a document or a refused token)."""
    tries: int = 0
    """The early tries of `SubscriptionPoller` after a passing failure of a renewal, until a reading settles."""
    record_id: str | None = None
    """The record `SubscriptionPoller` keeps this state for: another one may take its place at the same version."""

    def hasten(self, now: float) -> bool:
        """Make the next read due now (`quota.after_limit`: the read after a `429` of the access); False while the
        wait after a `429` of the usage endpoint holds or the endpoint refused the token (not read again for 24 h
        unless the record changes)."""
        if self.unavailable_version is not None or now < self.limited_until:
            return False
        self.next_at = now
        return True


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.quota {text}\n")
    context.log.flush()


async def refresh_logs(context: Any) -> bool:
    """The desired state and the logs up to the hub's heads before an unprompted record is judged: a newly elected
    owner may be ahead of the device's log copy, and a record judged against a stale copy would be refused and
    audited although it is rightful (decisions/KOR-17.md, decisions/ACC-FINAL.md #10)."""
    sync = runtime(context)
    if sync is None:  # not enrolled: no hub to ask
        return False
    run = Run(context=context, sync=sync, book=book_for(context))
    try:
        await state.fetch_state(run)
        if run.halted is None:
            await logs.sync_logs(run)
    except (HubRefusal, HubTransportError, wire.ResponseInvalid) as exc:
        _line(context, f"logs_refresh_failed error={type(exc).__name__}")
        return False
    return run.halted is None


@dataclass
class SubscriptionPoller:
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
    renewer: renewal.Renewer | None = None
    central: Callable[[Any, Mapping[str, Any] | None], bool] = role.acting
    """Whether this installation is a central executor now, the only device that renews (module docstring)."""

    def line(self, text: str) -> None:
        _line(self.context, text)

    def hasten(self, owner: str, now: float) -> bool:
        """The owner's subscription is read in the next round (`quota.after_limit`); False when this device does
        not poll the owner or a wait holds (`OwnerState.hasten`)."""
        state = self.owners.get(owner)
        return state is not None and state.hasten(now)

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
        if not named or subscriptions.every(desired):  # every record is measured by its ID (module docstring)
            return []
        polled: list[tuple[str, int]] = []
        refreshed: bool | None = None
        for owner in sorted(named):
            async with store_session(self.context.pool) as conn:
                current = await cache.cached(conn, owner, KIND)
            if current is None and now - self.fetched.get(owner, -POLL_S) >= POLL_S:
                if refreshed is None:
                    refreshed = await refresh_logs(self.context)
                if not refreshed:
                    continue
                self.fetched[owner] = now
                try:
                    if await cache.fetch(self.context, owner, KIND) is not None:
                        async with store_session(self.context.pool) as conn:
                            current = await cache.cached(conn, owner, KIND)
                except Exception as exc:
                    self.line(f"credential_fetch_failed owner={owner} error={type(exc).__name__}")
            if current is not None:
                polled.append((owner, current[0]))
        return polled

    async def tick(self, desired: Mapping[str, Any] | None, now: float) -> None:
        self.desired = desired
        polled = await self.eligible(desired, now)
        for owner in [name for name in self.owners if name not in {o for o, _ in polled}]:
            del self.owners[owner]
            self.refs.pop(owner, None)
            self.facts.pop(owner, None)
        need.watch_for(self.context, "unnamed").keep({known[1] for known in self.facts.values()})
        await self.write_moved({owner for owner, _ in polled}, now)
        for owner, version in polled:
            state = self.owners.setdefault(owner, OwnerState())
            state = await self._of_record(owner, state)
            if await self.renew_due(owner, version, now):
                continue  # read at the next tick, with the new token
            if state.polled_version == version or now < state.limited_until:  # else a new login: read at once
                if state.unavailable_version is not None:
                    if state.unavailable_version == version and now < state.unavailable_until:
                        continue
                    # the 24 h are over: detect the feature again now
                elif now < state.next_at:
                    continue
            await self.poll(owner, state, now, version)

    async def write_moved(self, polled: set[str], now: float) -> None:
        """Write the stored renewals of the owners this device does not poll (any more), without asking the provider
        (module docstring); one that breaks waits like a failed one (`Renewer.write`) and never stops the others or the
        readings. Towards a hub that takes every record by its ID `further.FurtherPoller` writes them all."""
        if not accepts_renewal(self.desired) or subscriptions.every(self.desired):
            return
        for waiting in await renewal.every_unnamed(self.context):
            if waiting.owner in polled:
                continue  # `renew_due`
            try:
                await self.renewals().write(waiting, now)
            except Exception as exc:
                self.line(f"renewal_write_failed owner={waiting.owner} error={type(exc).__name__}")

    def renewals(self) -> renewal.Renewer:
        if self.renewer is None:
            self.renewer = renewal.Renewer(context=self.context, every=False)  # the form without an ID
        self.renewer.client = self.client
        return self.renewer

    async def renewable(self, owner: str, version: int) -> tuple[Subscription, need.Facts] | None:
        """The owner's record at `version` with its facts when this device may renew it (module docstring)."""
        if not accepts_renewal(self.desired) or not self.central(self.context, self.desired):
            return None
        known = await self.facts_of(owner, version)
        if known is None or not known[1].renewable:
            return None
        async with store_session(self.context.pool) as conn:
            current = await cache.cached(conn, owner, KIND)
        if current is None or (current[1]["header"]["id"], current[0]) != (known[0], version):
            return None
        return Subscription(known[0], owner, True, version, current[1]), known[1]

    async def renew_due(self, owner: str, version: int, now: float) -> bool:
        """Write a renewal the hub has not confirmed, or renew the login when it is due; True when the owner's record
        may have a new version or be another one."""
        if not accepts_renewal(self.desired):
            return False
        waiting = await renewal.pending_unnamed(self.context, owner)
        if waiting is not None:
            written = await self.renewals().write(waiting, now)
            return written or await renewal.pending_unnamed(self.context, owner) is None
        found = await self.renewable(owner, version)
        if found is None:
            return False
        item, facts = found
        if facts.expires is None or now < facts.expires - renewal.RENEW_BEFORE_S:
            return False
        return await self.renewals().renew(item, now) or await self._moved(item)

    async def _moved(self, item: Subscription) -> bool:
        """Another version or record than `item` is cached now (the renewal read it at the hub)."""
        return await self._login(item.owner) != (item.id, item.version)

    async def _token(self, owner: str) -> str | None:
        try:
            async with cache.opened(self.context, owner, KIND) as body:
                return owner_secret(KIND, body)
        except cache.CredentialUnavailable as exc:
            self.line(f"credential_unusable owner={owner} reason={exc.reason}")
            return None

    async def poll(self, owner: str, state: OwnerState, now: float, version: int) -> None:
        state.next_at = now + POLL_S
        if state.polled_version != version:
            state.polled_version, state.tries = version, 0
        state.unavailable_version = None
        token = await self._token(owner)
        if token is None:
            await self.signed_out(owner, state, now, version)
            return
        headers = {"Authorization": f"Bearer {token}", "anthropic-beta": OAUTH_BETA, "Accept": "application/json"}
        try:
            async with self.client() as client:
                response = await client.get(self.url, headers=headers)
        except httpx.HTTPError as exc:
            self.line(f"poll_failed owner={owner} error={type(exc).__name__}")
            return
        if response.status_code == 200 and account.api(self.desired):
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

    async def _login(self, owner: str) -> tuple[str, int] | None:
        """The ID and the version of the owner's cached record."""
        async with store_session(self.context.pool) as conn:
            return await cache.login_of(conn, owner, KIND)

    async def _of_record(self, owner: str, state: OwnerState) -> OwnerState:
        """The state of the owner's cached record. Nothing known of a former record holds for another one, which is read
        at once; only a wait the usage endpoint demanded stays."""
        login = await self._login(owner)
        record_id = None if login is None else login[0]
        if state.record_id not in (None, record_id):
            state = OwnerState(next_at=state.limited_until, limited_until=state.limited_until)
            self.owners[owner] = state
            self.refs.pop(owner, None)
            self.facts.pop(owner, None)
        state.record_id = record_id
        return state

    async def answer(self, owner: str, state: OwnerState, response: httpx.Response, now: float, version: int) -> None:
        """Act on the endpoint's answer (module docstring); `version` is the record version whose token was sent."""
        status = response.status_code
        # an answer for a login that was replaced meanwhile says nothing about the one in its place, which the next tick
        # reads at once; the wait a `429` demands holds for that one too
        if status != 429 and await self._login(owner) != (state.record_id, version):
            self.line(f"answer_dropped owner={owner} status={status}")
            return
        if status in (401, 403):
            await self.refused(owner, state, status, now, version=version)
            return
        if status == 429:
            state.next_at = state.limited_until = now + backoff(response, now)
            self.line(f"rate_limited owner={owner}")
            return
        if status != 200:
            self.line(f"poll_failed owner={owner} status={status}")
            return
        try:
            windows = windows_snapshot(response.json())
        except (UsageInvalid, ValueError) as exc:
            detail = exc.field if isinstance(exc, UsageInvalid) else "json"
            self.line(f"usage_invalid owner={owner} field={detail}")
            return
        state.settled_at, state.tries = now, 0
        if not windows:  # reported nowhere, so it ends no mark either (`quota.refusals`)
            self.line(f"no_windows owner={owner}")
            return
        state.refused_version = None
        if state.record_id is not None:  # the marks of the record that was read, whichever is cached by now
            await refusals.settled(self.context, state.record_id, version, now, refused=False)
        await self.report(owner, windows, now, self.ref(owner, version), version)

    async def refused(self, owner: str, state: OwnerState, status: int, now: float, *, version: int) -> None:
        """The endpoint refused the token (`401`) or its reading (`403`; module docstring, "need" and "renewal")."""
        found = await self.renewable(owner, version) if status == 401 else None
        item = None if found is None or await self.renewals().refused(found[0], now) else found[0]
        if item is not None and await self.renewals().renew(item, now, force=True):
            state.next_at = now  # read at the next tick, with the new token
            return
        known = await self.facts_of(owner, version)
        if await self._login(owner) != (state.record_id, version):
            # replaced since `answer` compared them, for example while the renewal was under way: neither the refusal
            # nor the failed renewal says anything about the login in its place
            self.line(f"answer_dropped owner={owner} status={status}")
            return
        if item is not None and self.renewals().waits(item, now):
            self.line(f"renewal_waits owner={owner}")
            if need.api(self.desired):
                need.watch_for(self.context, "unnamed").waits(item.id, now)
            if state.tries < len(renewal.EARLY_RETRY_S):
                state.next_at = now + renewal.EARLY_RETRY_S[state.tries]
                state.tries += 1
            return
        before = refusals.Known() if known is None else await refusals.known(self.context, known[0])
        refused = status == 401 or before.refused == version  # a `403` keeps the need of a `401` for this version
        state.refused_version = version if refused else None
        if known is not None:
            await refusals.settled(self.context, known[0], version, now, refused=refused)
        self.line(f"quota_unavailable owner={owner} status={status}")
        await self.unavailable(owner, state, now, version, refused=refused)

    async def signed_out(self, owner: str, state: OwnerState, now: float, version: int) -> None:
        """A record without a token: one the provider refused to renew is reported with its need (module docstring), one
        its owner logged out needs nothing."""
        known = await self.facts_of(owner, version)
        if known is not None and known[1].relogin and not known[1].token and need.api(self.desired):
            await self.unavailable(owner, state, now, version, refused=False)

    async def unavailable(self, owner: str, state: OwnerState, now: float, version: int, *, refused: bool) -> None:
        state.unavailable_version = version
        state.unavailable_until = now + UNAVAILABLE_S
        state.settled_at, state.tries = now, 0
        item = {"owner_id": owner, "unavailable": True, "fetched_at": time_text(now)}
        await self.enqueue(await self.with_need(owner, version, item, now, refused=refused, read=False), version)

    async def report(
        self,
        owner: str,
        windows: list[dict[str, Any]],
        now: float,
        account_ref: str | None = None,
        version: int | None = None,
    ) -> None:
        item: dict[str, Any] = {"owner_id": owner, "windows": windows, "fetched_at": time_text(now)}
        if account_ref is not None:
            item["account_ref"] = account_ref
        if version is not None:
            item = await self.with_need(owner, version, item, now, refused=False, read=True)
        if await self.enqueue(item, version):
            self.line(f"reported owner={owner} windows={len(windows)}")

    async def facts_of(self, owner: str, version: int) -> tuple[str, need.Facts] | None:
        """The record's ID and what the judgement of its need reads, opened once per record and version (None when it
        does not open or took the place of the record this tick reads)."""
        async with store_session(self.context.pool) as conn:
            current = await cache.cached(conn, owner, KIND)
        header = None if current is None else current[1].get("header")
        record_id = header.get("id") if isinstance(header, Mapping) else None
        state = self.owners.get(owner)
        if not isinstance(record_id, str) or (state is not None and state.record_id not in (None, record_id)):
            return None
        known = self.facts.get(owner)
        if known is not None and known[:2] == (version, record_id):
            return known[1], known[2]
        try:
            async with cache.opened(self.context, owner, KIND) as body:
                found = need.facts(body)
        except cache.CredentialUnavailable:
            return None
        self.facts[owner] = (version, record_id, found)
        return record_id, found

    async def with_need(
        self, owner: str, version: int, item: dict[str, Any], now: float, *, refused: bool, read: bool
    ) -> dict[str, Any]:
        """The item with the record's need towards a hub that takes it (`quota.need`, module docstring);
        `refused`: the endpoint answered `401` for this version, `read`: it answered with windows."""
        if not need.api(self.desired):
            return item
        known = await self.facts_of(owner, version)
        if known is None:
            return item
        record_id, found = known
        wanted = need.judge_manual(found, now, refused=refused)
        need.watch_for(self.context, "unnamed").mark(record_id, wanted or need.UNREADABLE, now, measured=read)
        if wanted is None:
            return item
        self.line(f"need owner={owner} cause={wanted.cause} blocker={wanted.blocker}")
        return {**item, "need": wanted.body()}

    async def enqueue(self, item: dict[str, Any], version: int | None = None) -> bool:
        """One `quota` outbox item; False without a sync runtime (not enrolled). The item names the owner alone, so the
        hub counts it for the login it holds: nothing is sent of a `version` whose login was replaced meanwhile."""
        sync = runtime(self.context)
        if sync is None:
            return False
        owner = str(item["owner_id"])
        state = self.owners.get(owner)
        read = None if version is None or state is None or state.record_id is None else (state.record_id, version)
        async with store_session(self.context.pool) as conn, conn.transaction():
            if read is not None and await cache.login_of(conn, owner, KIND) != read:
                self.line(f"item_dropped owner={owner}")
                return False
            await sync.enqueue(conn, "quota", item)
        sync.pusher.notify()
        return True
