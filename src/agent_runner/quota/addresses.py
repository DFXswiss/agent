"""The addresses of the subscriptions this device measures, sealed for their owner and for the members of their
organizations (ADR-1892 sections 6c and 6e, 04-crypto.md section 4.4d, 05-runner.md section 10.6).

Every subscription shows its account's address. A login stores it in the same step as its record
(`credentials.addresses`); this round writes what comes later: a new organization, a new epoch of its key, and a record
from before that has none. A member who may see a row of a subscription opens nothing of its record, so the address is
sealed once per organization under the scope key every member holds, and once under the owner's credential key. The
device that measures the owner holds these keys and opens each record anyway.

`AddressWriter.tick(desired, now)` runs at the start of every round of the task `quota`, before the readings, so a new
record has its address when it is first listed:

- **which owners**: those of `quota_poll_owners`, only towards a hub that takes the addresses (`outcome.accepted`);
- **when**: the hub is asked for an owner (`GET /v1/device/subscription-addresses`) when a version of one of the
  owner's records is new here - a new record, a login - and every `POLL_S` (a new organization, a new epoch of its key);
- **what**: each organization the hub names due (`due`) and whose current scope key this device holds, and the owner's
  own address (`owner_due`) under the owner's key of the record's epoch. An epoch the hub does not take yet, or a record
  another version of which was stored meanwhile, is written with the next round;
- **the address** is the one the record names (`email`), before it the one its access token names where the provider's
  do (`subscription_address.source_of`, `subaddress.token_address`). A record from before without one is asked for at
  the provider's profile endpoint, where it has one, with its own token (`account.read_address`). The address the hub
  already holds for the owner under an older epoch is opened with that epoch's key and sealed again (`_stored`): a
  rotated key never makes a record nameless, whatever became of its login. When nothing names one, nothing is written
  and the record is logged by its ID (`address_unknown id=…`), once per version, since the same login gets the same
  answer: its owner logs it in again. While the hub holds no address of such a record, the readings report it with the
  need `address_unknown` (`need.unnamed`, `need.with_address`). An address the record names is stored
  whatever became of its login;
- **before the reading**: the versions this round judged are kept (`need.judged`), and a version it has not judged is
  read only after the next round (`need.waits`). When the hub or the provider gives no answer about a new version of a
  record nobody named before, that version stays unjudged and is asked about with the next round; every other record is
  read.

The address, the token and the keys are never logged; a failure of one owner or record never stops the others or the
readings.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from agent_runner.credentials import cache, subscriptions
from agent_runner.credentials.addresses import MAX_WRITE, TARGET
from agent_runner.credentials.subscriptions import Subscription
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.subaddress import (
    is_address,
    open_owner_address,
    seal_address,
    seal_owner_address,
    token_address,
)
from agent_runner.orgs import keys
from agent_runner.orgs.db import session as store_session
from agent_runner.quota import need, outcome, replaced
from agent_runner.quota.account import read_address
from agent_runner.quota.reader import ClientFactory, default_client
from agent_runner.quota.subscription import POLL_S
from agent_runner.reconcile import wire
from agent_runner.subscription_address import source_of
from agent_runner.subscription_kinds import BY_KIND
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

ATTRIBUTE = "quota_address_writer"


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
    absent: dict[str, int] = field(default_factory=dict)
    """Record ID -> the version whose provider named no address: another login is asked about anew."""
    unread: dict[str, int] = field(default_factory=dict)
    """Record ID -> the version whose provider gave no answer."""
    signed: replaced.Signed = field(default_factory=dict)
    """The login last seen of each record (`replaced`); it stays while the record is gone."""

    def line(self, text: str) -> None:
        self.context.log.write(f"runner.quota {text}\n")
        self.context.log.flush()

    async def tick(self, desired: Mapping[str, Any] | None, polled: list[str], now: float) -> None:
        named = polled if outcome.accepted(desired) else []
        for owner in [name for name in self.owners if name not in named]:
            del self.owners[owner]
            need.unnamed(self.context).pop(owner, None)
            need.judged(self.context).pop(owner, None)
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
            for kind in BY_KIND:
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
        self._stored_again(owner, view, held)
        if versions and view.versions == versions and now < view.next_at:
            return
        before, judged = need.unnamed(self.context).get(owner, {}), need.judged(self.context)
        # until this round has its answer: a new version of a record nobody named waits, every other one is read
        judged[owner] = {name: version for name, version in versions.items() if before.get(name, version) == version}
        sync = runtime(self.context)
        if not versions or sync is None:
            return
        view.versions, view.next_at = versions, now + POLL_S
        try:
            answer = await sync.client.request("GET", f"{TARGET}?owner_id={owner}")
            listed = wire.array(answer.get("addresses"), "addresses")
        except (HubRefusal, HubTransportError, wire.ResponseInvalid):
            view.versions = {}  # asked again with the next round
            raise
        unnamed = await self._listed(sync, listed, held)
        kept = {name: before[name] for name in before if self.unread.get(name) == versions.get(name, 0)}
        need.unnamed(self.context)[owner] = {**kept, **unnamed}
        judged[owner] = {name: version for name, version in versions.items() if kept.get(name, version) == version}
        if len(judged[owner]) < len(versions):
            view.versions = {}  # a version that still waits for its reading is asked about with the next round

    def _stored_again(self, owner: str, view: OwnerView, held: dict[str, Subscription]) -> None:
        """Another login under the ID of a removed record (`replaced`) is asked about at once, and one nobody named
        before waits for the answer like a new version (`unnamed` keeps 0 for it, which is no version)."""
        for record_id in [name for name, item in held.items() if replaced.seen(self.signed, item.login)]:
            view.versions = {}
            self.absent.pop(record_id, None)
            nameless = need.unnamed(self.context).get(owner, {})
            if record_id in nameless:
                nameless[record_id] = 0

    async def _listed(self, sync: Any, listed: list[Any], held: dict[str, Subscription]) -> dict[str, int]:
        """Write what the hub's list names due; the marked records nobody names, with their versions."""
        for record_id in held:
            self.unread.pop(record_id, None)  # only an answer missing in this round counts
        unnamed: dict[str, int] = {}
        for entry in listed:
            data = wire.obj(entry, "addresses")
            record_id = wire.uuid_text(data.get("id"), "addresses")
            due = [wire.uuid_text(org, "addresses") for org in wire.array(data.get("due"), "addresses")]
            own = data.get("owner_due") is True
            item, kept = held.get(record_id), data.get("address")
            if item is None or not (due or own):
                continue
            try:
                email = await self._address(item, kept)
                if email is not None:
                    await self._write(sync, item, due, email, own=own)
            except (HubRefusal, HubTransportError, cache.CredentialUnavailable) as exc:
                self.owners[item.owner].versions = {}  # asked again with the next round
                self.line(f"address_failed id={record_id} error={type(exc).__name__}")
            if own and kept is None and self.absent.get(item.id) == item.version:
                unnamed[item.id] = item.version
        return unnamed

    async def _stored(self, item: Subscription, kept: object) -> str | None:
        """The owner's address the hub holds (`address` of its list), opened with the key of the epoch it was sealed
        under; None without one, and for one this device cannot open. A login replaces it with the record, so it
        always names the account of the stored record."""
        if not isinstance(kept, Mapping):
            return None
        epoch, sealed = kept.get("epoch"), kept.get("sealed")
        if not isinstance(epoch, int) or isinstance(epoch, bool):
            return None
        try:
            key = await cache._key(self.context, item.owner, epoch)
            return open_owner_address(key, owner_id=item.owner, epoch=epoch, record_id=item.id, sealed=sealed)
        except (cache.CredentialUnavailable, CryptoError) as exc:
            self.line(f"address_unopened id={item.id} error={type(exc).__name__}")
            return None

    async def _address(self, item: Subscription, kept: object) -> str | None:
        """The record's address (`kept`: the one the hub holds, `_stored`); None while the provider gives no answer, and
        for a record that names none (logged once per version, module docstring)."""
        async with subscriptions.opened(self.context, item) as body:
            token, email = body.get("token"), body.get("email")
        source = source_of(item.kind)
        named = token_address(token) if source.token else None
        if named is not None or is_address(email):
            return named or str(email)
        stored = await self._stored(item, kept)
        if stored is not None:
            return stored
        if self.absent.get(item.id) == item.version:
            return None
        known, found = True, None
        if source.profile and isinstance(token, str) and token:
            known, found = await read_address(self.client, self.usage_url, token)
        if not known:
            self.unread[item.id] = item.version
        if found is not None:
            self.absent.pop(item.id, None)
        elif known:
            self.absent[item.id] = item.version
            self.line(f"address_unknown id={item.id}")
        return found

    async def _put(self, sync: Any, item: Subscription, target: str, sent: dict[str, Any]) -> None:
        """One write of `sent` (`addresses`, and `address` for the owner). The hub refuses it as a whole for one wrong
        item (a scope key rotated meanwhile), so each item of a refused write is sent alone: one organization never
        keeps the address from the others or from the owner."""
        body = {"version": item.version, "sig": item.record["sig"]}
        singles: list[dict[str, Any]] = [{"addresses": [single]} for single in sent["addresses"]]
        if "address" in sent:
            singles.insert(0, {"address": sent["address"], "addresses": []})
        try:
            await sync.client.request("PUT", target, {**body, **sent})
        except HubRefusal as exc:
            if exc.code != "request_invalid" or len(singles) == 1:
                raise
            refused: HubRefusal | None = None
            for single in singles:
                try:
                    await sync.client.request("PUT", target, {**body, **single})
                except HubRefusal as again:
                    refused = again
            if refused is not None:
                raise refused from exc  # asked again with the next round

    async def _own(self, item: Subscription, email: str) -> dict[str, Any]:
        """`address`: the owner's own, under the owner's key of the record's epoch."""
        key = await cache._key(self.context, item.owner, item.epoch)
        text = seal_owner_address(key, owner_id=item.owner, epoch=item.epoch, record_id=item.id, email=email)
        return {"address": {"epoch": item.epoch, "sealed": text}}

    async def _write(self, sync: Any, item: Subscription, due: list[str], email: str, *, own: bool) -> None:
        """Seal `email` for the owner (`own`) and each organization due, and write it."""
        first = await self._own(item, email) if own else {}
        items: list[dict[str, Any]] = []
        async with store_session(self.context.pool) as conn:
            newest = await keys.newest_held(conn, "org")
            for org in due:
                epoch = newest.get(org)
                key = None if epoch is None else await keys.load_scope_key(conn, sync.storage_key, "org", org, epoch)
                if epoch is None or key is None:
                    continue  # an organization that keeps the platform out: a client stores the address
                sealed = seal_address(key, org_id=org, epoch=epoch, record_id=item.id, email=email)
                items.append({"org_id": org, "epoch": epoch, "sealed": sealed})
        if not items and not first:
            return
        target = f"{subscriptions.LIST_TARGET}/{item.id}/addresses"
        await self._put(sync, item, target, {**first, "addresses": items[:MAX_WRITE]})
        for start in range(MAX_WRITE, len(items), MAX_WRITE):
            await self._put(sync, item, target, {"addresses": items[start : start + MAX_WRITE]})
        self.line(f"addresses_stored id={item.id} orgs={len(items)} owner={'yes' if own else 'no'}")


def writer(context: Any) -> AddressWriter:
    """The writer of this daemon (one per context)."""
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, AddressWriter):
        return found
    created = AddressWriter(context=context)
    setattr(context, ATTRIBUTE, created)
    return created
