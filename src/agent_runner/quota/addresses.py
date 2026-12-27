"""The addresses of the subscriptions this device measures, sealed for the members of their organizations (ADR-1892
section 6c, 04-crypto.md section 4.4d, 05-runner.md section 10.6).

Every subscription shows its account's address. A member who may see a row of a subscription opens nothing of its
record, so the address is sealed once per organization under the scope key every member holds. The device that measures
the owner opens each record anyway and holds the scope key of every organization it is assigned in, so it writes them.

`AddressWriter.tick(desired, now)` runs at the start of every round of the task `quota`, before the readings, so a new
record has its address when it is first listed:

- **which owners**: those of `quota_poll_owners`, only towards a hub that takes the addresses (`outcome.accepted`);
- **when**: the hub is asked for an owner (`GET /v1/device/subscription-addresses`) when a version of one of the
  owner's records is new here - a new record, a login - and every `POLL_S` (a new organization, a new epoch of its key);
- **what**: each organization the hub names due and whose current scope key this device holds. An epoch the hub does not
  take yet, or a record another version of which was stored meanwhile, is written with the next round;
- **the address** is the one the record names (`email`), for the second program the one its access token names first
  (`subaddress.token_address`). A record of the first program without one - a setup token - is asked for at the
  provider's profile endpoint with its own token, at most once per version and `UNAVAILABLE_S`; when that names none
  either, the hub is told so (`sealed` null, the reason `absent`).

The address, the token and the keys are never logged; a failure of one owner or record never stops the others or the
readings.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx

from agent_runner.credentials import cache, subscriptions
from agent_runner.credentials.subscriptions import KIND, PROGRAM_KIND, Subscription
from agent_runner.crypto.subaddress import is_address, seal_address, token_address
from agent_runner.orgs import keys
from agent_runner.orgs.db import session as store_session
from agent_runner.quota import outcome
from agent_runner.quota.account import profile_url
from agent_runner.quota.reader import ClientFactory, default_client, headers
from agent_runner.quota.subscription import POLL_S, UNAVAILABLE_S
from agent_runner.reconcile import wire
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

ATTRIBUTE = "quota_address_writer"
TARGET = "/v1/device/subscription-addresses"
MAX_WRITE = 50
"""The most addresses one request names (`agent_hub.subscriptions.addresses.MAX_WRITE`)."""


@dataclass
class OwnerView:
    versions: dict[str, int] = field(default_factory=dict)
    next_at: float = 0.0


@dataclass
class AddressWriter:
    context: Any
    usage_url: str = ""
    client: ClientFactory = default_client
    owners: dict[str, OwnerView] = field(default_factory=dict)
    absent: dict[str, tuple[int, float]] = field(default_factory=dict)
    """Record ID -> (the version whose provider named no address, when it is asked again)."""

    def line(self, text: str) -> None:
        self.context.log.write(f"runner.quota {text}\n")
        self.context.log.flush()

    async def tick(self, desired: Mapping[str, Any] | None, polled: list[str], now: float) -> None:
        named = polled if outcome.accepted(desired) else []
        for owner in [name for name in self.owners if name not in named]:
            del self.owners[owner]
        for owner in named:
            try:
                await self._owner(owner, now)
            except (HubRefusal, HubTransportError, wire.ResponseInvalid) as exc:
                self.line(f"addresses_failed owner={owner} error={type(exc).__name__}")
            except Exception as exc:  # one owner never stops the others or the readings
                self.line(f"addresses_failed owner={owner} error={type(exc).__name__}")

    async def _held(self, owner: str) -> dict[str, Subscription]:
        """Every subscription record of the owner this device caches, by ID."""
        found: dict[str, Subscription] = {}
        async with store_session(self.context.pool) as conn:
            for kind in (KIND, PROGRAM_KIND):
                found |= {item.id: item for item in await subscriptions.cached_of(conn, owner, kind)}
                primary = await cache.cached(conn, owner, kind)
                if primary is not None:
                    version, record = primary
                    record_id = str(record["header"]["id"])
                    if record_id not in found or found[record_id].version < version:
                        found[record_id] = Subscription(record_id, owner, True, int(version), record)
        return found

    async def _owner(self, owner: str, now: float) -> None:
        held = await self._held(owner)
        versions = {record_id: item.version for record_id, item in held.items()}
        view = self.owners.setdefault(owner, OwnerView())
        if not versions or (view.versions == versions and now < view.next_at):
            return
        sync = runtime(self.context)
        if sync is None:
            return
        view.versions, view.next_at = versions, now + POLL_S
        try:
            answer = await sync.client.request("GET", f"{TARGET}?owner_id={owner}")
        except (HubRefusal, HubTransportError):
            view.versions = {}  # asked again with the next round
            raise
        for entry in wire.array(answer.get("addresses"), "addresses"):
            data = wire.obj(entry, "addresses")
            record_id = wire.uuid_text(data.get("id"), "addresses")
            due = [wire.uuid_text(org, "addresses") for org in wire.array(data.get("due"), "addresses")]
            item = held.get(record_id)
            if item is None or not due:
                continue
            try:
                await self._write(sync, item, due, now)
            except (HubRefusal, HubTransportError, cache.CredentialUnavailable) as exc:
                view.versions = {}
                self.line(f"address_failed id={record_id} error={type(exc).__name__}")

    async def _address(self, item: Subscription, now: float) -> tuple[bool, str | None]:
        """Whether the record's address is known now, and the address or None for a login that names none."""
        async with subscriptions.opened(self.context, item) as body:
            token, kept = body.get("token"), body.get("email")
        named = token_address(token) if item.kind == PROGRAM_KIND else None
        if named is not None or is_address(kept):
            return True, named or str(kept)
        if item.kind == PROGRAM_KIND or not isinstance(token, str) or not token:
            return True, None
        waits = self.absent.get(item.id)
        if waits is not None and waits[0] == item.version and now < waits[1]:
            return True, None
        known, found = await self._profile(token)
        if known and found is None:
            self.absent[item.id] = (item.version, now + UNAVAILABLE_S)
        return known, found

    async def _profile(self, token: str) -> tuple[bool, str | None]:
        """The address of the account behind a first-program token by the provider's profile; `(False, None)` when the
        provider gave no answer about it now."""
        sent = headers(token)
        try:
            async with self.client() as http:
                response = await http.get(profile_url(self.usage_url), headers=sent)
        except httpx.HTTPError:
            return False, None
        finally:
            sent.clear()
        if response.status_code in (401, 403):  # a token without the right to the profile names no address
            return True, None
        if response.status_code != 200:
            return False, None
        try:
            document = response.json()
        except ValueError:
            return False, None
        account = document.get("account") if isinstance(document, dict) else None
        found = account.get("email") if isinstance(account, dict) else None
        return True, str(found) if is_address(found) else None

    async def _put(self, sync: Any, item: Subscription, target: str, batch: list[dict[str, Any]]) -> None:
        """One write. The hub refuses it as a whole for one wrong item (a scope key rotated meanwhile), so each item of
        a refused write is sent alone: one organization never keeps the address from the others."""
        body = {"version": item.version, "sig": item.record["sig"]}
        try:
            await sync.client.request("PUT", target, {**body, "addresses": batch})
        except HubRefusal as exc:
            if exc.code != "request_invalid" or len(batch) == 1:
                raise
            refused: HubRefusal | None = None
            for single in batch:
                try:
                    await sync.client.request("PUT", target, {**body, "addresses": [single]})
                except HubRefusal as again:
                    refused = again
            if refused is not None:
                raise refused from exc  # asked again with the next round

    async def _write(self, sync: Any, item: Subscription, due: list[str], now: float) -> None:
        known, email = await self._address(item, now)
        if not known:
            return
        items: list[dict[str, Any]] = []
        async with store_session(self.context.pool) as conn:
            newest = await keys.newest_held(conn, "org")
            for org in due:
                epoch = newest.get(org)
                key = None if epoch is None else await keys.load_scope_key(conn, sync.storage_key, "org", org, epoch)
                if epoch is None or key is None:
                    continue  # an organization that keeps the platform out: a client stores the address
                sealed = None
                if email is not None:
                    sealed = seal_address(key, org_id=org, epoch=epoch, record_id=item.id, email=email)
                items.append({"org_id": org, "epoch": epoch, "sealed": sealed})
        target = f"{subscriptions.LIST_TARGET}/{item.id}/addresses"
        for start in range(0, len(items), MAX_WRITE):
            await self._put(sync, item, target, items[start : start + MAX_WRITE])
        if items:
            self.line(f"addresses_stored id={item.id} orgs={len(items)} named={'yes' if email else 'no'}")


def writer(context: Any) -> AddressWriter:
    """The writer of this daemon (one per context)."""
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, AddressWriter):
        return found
    created = AddressWriter(context=context)
    setattr(context, ATTRIBUTE, created)
    return created
