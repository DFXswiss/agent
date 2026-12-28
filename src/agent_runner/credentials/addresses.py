"""The address every stored subscription login carries (ADR-1892 section 6e, 04-crypto.md section 4.4d, 05-runner.md
section 11.8).

No login of either agent program is stored without its account's address: the writers of a login
(`subscriptions.store_login`, `cache.put`) call this module themselves, so no caller can leave the address out.

- `named(context, kind, body)`: `body` with its `email`. The access token names it where the provider's do
  (`subscription_address.source_of`, `subaddress.token_address`), else the login's own `email` counts, else the
  provider's profile where it has one, asked with the new token (`quota.account.read_address`).
  `CredentialUnavailable("no_address")` when the account names none, `("address_unread")` when the provider gave no
  answer now; nothing is stored then.
- `sealed(context, record, email, body)`: the fields `address` and `addresses` of the request that writes `record`:
  the address under the owner's credential key of the record's own epoch, and once per organization the record concerns
  whose current scope key this device holds - the owning organization, the ones its `use` names and the ones the hub
  names for the owner (`GET /v1/device/subscription-addresses`; without an answer only the first two). None of both
  for a hub whose device state does not take them (`quota.need.takes_address`): an older one refuses unknown fields.
- `write(send, body, owner)`: the request. Only the owning organization's address is required of a login, so when the
  hub refuses one of `addresses` (an organization's key rotated meanwhile, or it lost the subscription) the login is
  sent once more with the owner's organization alone: a login a person just finished is not lost for another
  organization's key, and the measuring round writes the rest (`quota.addresses`). A refusal for a missing address
  (`detail.reason` `address_required`) is `CredentialUnavailable("no_address")`, for the missing one of the owning
  organization `("key_missing")`, each with the code `address_required`.
- `failure_code(reason)`: the code of a failed login for a `CredentialUnavailable` of the store.

A renewal and a re-seal change no account and send neither field. The address, the token and the keys are never logged.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from agent_runner.credentials import cache
from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.crypto.subaddress import is_address, seal_address, seal_owner_address, token_address
from agent_runner.orgs.book import book_for
from agent_runner.orgs.db import session
from agent_runner.orgs.keys import load_scope_key, newest_held
from agent_runner.quota.account import read_address
from agent_runner.quota.reader import client_of
from agent_runner.reconcile import wire
from agent_runner.subscription_address import source_of
from agent_runner.subscription_kinds import SUBSCRIPTION_KINDS
from agent_runner.sync.http import HubRefusal, HubTransportError

KINDS = SUBSCRIPTION_KINDS
"""The kinds whose records carry an address; the hub refuses the fields for every other one."""
TARGET = "/v1/device/subscription-addresses"
MAX_WRITE = 50
"""The most addresses one request names (`agent_hub.subscriptions.addresses.MAX_WRITE`)."""
NO_ADDRESS, UNREAD = "no_address", "address_unread"
REQUIRED = "address_required"
"""`detail.reason` of the hub's refusal of a login without an address (`agent_hub.credentials.given.REASON`)."""
FAILURES = {"key_missing": "credential_missing", NO_ADDRESS: "token_invalid", UNREAD: "upstream_unreachable"}
"""The code a login ends with, by the reason of `CredentialUnavailable`. `token_invalid` is what a login whose account
names no address already ended with when the automation signed in (`login.full_login.read_login`)."""

Json = dict[str, Any]
Send = Callable[[Json], Awaitable[Mapping[str, Any]]]


def failure_code(reason: str) -> str:
    """The code of a login the store did not take (module docstring); `upstream_error` for every other reason."""
    return FAILURES.get(reason, "upstream_error")


async def named(context: Any, kind: str, body: Mapping[str, object]) -> dict[str, object]:
    """`body` with the address of its account (module docstring)."""
    token, own, source = body.get("token"), body.get("email"), source_of(kind)
    email = token_address(token) if source.token else None
    if email is None and is_address(own):
        email = str(own)
    if email is None and source.profile and isinstance(token, str) and token:
        known, email = await read_address(client_of(context), context.config.anthropic_usage_url, token)
        if not known:
            raise CredentialUnavailable(UNREAD)
    if email is None:
        raise CredentialUnavailable(NO_ADDRESS)
    return {**body, "email": email}


async def _asked(context: Any, owner: str) -> set[str]:
    """The organizations the hub names for the owner's records; none without a usable answer."""
    try:
        answer = await cache._sync(context).client.request("GET", f"{TARGET}?owner_id={owner}")
        found: set[str] = set()
        for entry in wire.array(answer.get("addresses"), "addresses"):
            data = wire.obj(entry, "addresses")
            found |= {wire.uuid_text(org, "addresses") for org in wire.array(data.get("due"), "addresses")}
            for item in wire.array(data.get("sealed"), "addresses"):
                found.add(wire.uuid_text(wire.obj(item, "addresses").get("org_id"), "addresses"))
        return found
    except (HubRefusal, HubTransportError, wire.ResponseInvalid):
        return set()


def _used(body: Mapping[str, object]) -> set[str]:
    """The organizations the record's `use` names."""
    use = body.get("use")
    orgs = use.get("orgs") if isinstance(use, Mapping) else None
    return {org for org in orgs if isinstance(org, str)} if isinstance(orgs, list) else set()


async def sealed(context: Any, record: Mapping[str, Any], email: str, body: Mapping[str, object]) -> Json:
    """`address` and `addresses` of the request that writes `record`, whose opened body is `body` (module docstring);
    `CredentialUnavailable("key_missing")` for an organization's record without that organization's scope key."""
    from agent_runner.model.gateways import running_service  # noqa: PLC0415 - the session service imports this area
    from agent_runner.quota.need import takes_address  # noqa: PLC0415 - it imports the login, which imports this area

    service = running_service(context)
    if service is not None and service.env.desired is not None and not takes_address(service.env.desired):
        return {}
    header = record["header"]
    owner, record_id, epoch = str(header["owner"]), str(header["id"]), int(header["epoch"])
    key = await cache._key(context, owner, epoch)
    address = seal_owner_address(key, owner_id=owner, epoch=epoch, record_id=record_id, email=email)
    wanted = _used(body) | await _asked(context, owner)
    found: list[Json] = []
    storage = cache._sync(context).storage_key
    async with session(context.pool) as conn:
        await book_for(context).ensure_loaded(conn)
        newest = await newest_held(conn, "org")
        owning = {owner} if owner in newest or owner in book_for(context).acting_orgs() else set()
        for org in [*sorted(owning), *sorted((wanted - owning) & set(newest))][:MAX_WRITE]:
            held = newest.get(org)
            org_key = None if held is None else await load_scope_key(conn, storage, "org", org, held)
            if held is None or org_key is None:
                if org in owning:
                    raise CredentialUnavailable("key_missing")
                continue
            text = seal_address(org_key, org_id=org, epoch=held, record_id=record_id, email=email)
            found.append({"org_id": org, "epoch": held, "sealed": text})
    return {"address": {"epoch": epoch, "sealed": address}, "addresses": found}


def _of_an_organization(refusal: HubRefusal) -> bool:
    """The hub refused one of `addresses`."""
    pointers = refusal.detail.get("pointers")
    return (
        refusal.code == "request_invalid"
        and isinstance(pointers, list)
        and any(str(pointer).startswith("/addresses") for pointer in pointers)
    )


async def _sent(send: Send, body: Json) -> Mapping[str, Any]:
    """`send(body)`; the hub's refusal of a login without an address is `CredentialUnavailable` (module docstring)."""
    try:
        return await send(body)
    except HubRefusal as refusal:
        if refusal.code != "request_invalid" or refusal.detail.get("reason") != REQUIRED:
            raise
        raise CredentialUnavailable("key_missing" if _of_an_organization(refusal) else NO_ADDRESS, REQUIRED) from None


async def write(send: Send, body: Json, owner: str) -> Mapping[str, Any]:
    """`send(body)`, once more with the owner's organization alone after a refusal of `addresses` (module docstring)."""
    try:
        return await _sent(send, body)
    except HubRefusal as refusal:
        given = body.get("addresses") or []
        required = [item for item in given if item["org_id"] == owner]
        if not _of_an_organization(refusal) or len(required) == len(given):
            raise
    return await _sent(send, {**body, "addresses": required})
