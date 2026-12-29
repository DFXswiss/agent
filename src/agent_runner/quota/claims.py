"""Whether this device may ask the provider for a renewal of a subscription login now (05-runner.md section 10.6,
ADR-092 section 2).

The provider replaces the refresh token with every renewal, so of two devices that send the same one the second is
refused or ends the login. The hub elects one device per owner, but the election can move between this device's reading
and its renewal, for example while a `401` of the usage endpoint is answered. Both renewers of this device, one per
agent program (`quota.renewal`, `quota.program_renewal`), ask `allowed` right before the request to the provider:

- a hub that announces `subscriptions.renewal_claims` decides: the device claims the renewal of exactly the version it
  opened (`POST /v1/device/renewal-claims`, `agent_hub.credentials.claims`). The hub gives the claim to the elected
  device alone and to no other one while this device may hold a renewal it could not write yet, also when the election
  moves. A claim is used within `USE_S`: a device that slept in between asks again. When the request brought no new
  login, or was not made, the device gives the claim back (`give_back`), so the next elected one need not wait.
  It names the claim by the `claim_id` the hub gave it with, so a return that arrives late never ends a newer claim of
  this device; a hub from before gives none, and the return ends the claim this device holds there;
- an older hub has no claims. There the device reads its state from the hub anew and renews only while that answer names
  it for the owner, never on what an earlier state said (`named_now`). Two devices can still renew at once there when
  the election moves during the request itself. When that answer announces the claims - the hub was replaced since the
  round began - the hub decides as above.

Whatever is unclear - a refusal, a transport error - is a passing failure: the provider is not asked, nothing is
reported of the login, and the renewal is tried again.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from agent_runner.orgs.book import book_for
from agent_runner.reconcile import state
from agent_runner.reconcile.engine import Run
from agent_runner.reconcile.wire import ResponseInvalid
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

TARGET = "/v1/device/renewal-claims"
FLAG = "renewal_claims"
USE_S = 60.0
"""How long after it asked for a claim a device may begin the renewal; far below the hub's bound (`CLAIM_S`, 900 s)."""


def announced(desired: Mapping[str, Any] | None) -> bool:
    """The hub decides who renews, and takes a record this device could not open (`quota.unopened`)."""
    found = None if desired is None else desired.get("subscriptions")
    return isinstance(found, Mapping) and found.get(FLAG) is True


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.renewal {text}\n")
    context.log.flush()


async def named_now(context: Any, owner: str) -> Mapping[str, Any] | None:
    """The state the hub answers now, None unless it names this device for the owner (`quota_poll_owners`)."""
    sync = runtime(context)
    if sync is None:
        return None
    run = Run(context=context, sync=sync, book=book_for(context))
    await state.fetch_state(run)
    if run.halted is not None or run.desired is None:
        return None
    listed = run.desired.get("quota_poll_owners")
    return run.desired if isinstance(listed, list) and owner in listed else None


def _body(owner: str, record_id: str, version: int) -> dict[str, Any]:
    return {"owner_id": owner, "subscription_id": record_id, "version": version}


@dataclass(frozen=True)
class Grant:
    """This device may ask the provider now (`allowed`)."""

    claimed: bool = False
    """By a claim of the hub, which `give_back` returns; else by the state of an older hub."""
    claim_id: str | None = None
    """The identifier of that claim; None from a hub that gives none."""


async def _claimed(context: Any, owner: str, record_id: str, version: int) -> Grant | None:
    sync = runtime(context)
    if sync is None:
        return None
    asked = sync.wall()
    answer = await sync.client.request("POST", TARGET, _body(owner, record_id, version))
    if answer.get("claimed") is not True:
        return None
    named = answer.get("claim_id")
    grant = Grant(claimed=True, claim_id=named if isinstance(named, str) else None)
    if 0 <= sync.wall() - asked < USE_S:
        return grant
    await give_back(context, grant, owner=owner, record_id=record_id, version=version)
    return None


async def give_back(context: Any, grant: Grant, *, owner: str, record_id: str, version: int) -> None:
    """The request to the provider ended without a new login, so no other device need wait for this one. `grant`: what
    `allowed` answered, so exactly that claim is given back, also when the hub was replaced since the round began. A
    failure only logs: the claim then ends by its time, and a hub that takes no returned claim refuses it."""
    sync = runtime(context)
    if sync is None or not grant.claimed:
        return
    claim = {} if grant.claim_id is None else {"claim_id": grant.claim_id}
    try:
        await sync.client.request("POST", TARGET, {**_body(owner, record_id, version), "returned": True, **claim})
    except (HubRefusal, HubTransportError, ResponseInvalid) as exc:
        _line(context, f"claim_not_returned id={record_id} version={version} error={type(exc).__name__}")


def _stops(context: Any) -> bool:
    """The daemon stops: a request begun now might not get the time to store its answer (`renewal.to_end`)."""
    stopping = getattr(context, "stopping", None)
    return isinstance(stopping, asyncio.Event) and stopping.is_set()


async def allowed(
    context: Any, desired: Mapping[str, Any] | None, *, owner: str, record_id: str, version: int
) -> Grant | None:
    """This device may ask the provider now for the renewal of the record at `version` (module docstring): the grant,
    which `give_back` takes, None when it may not."""
    try:
        known = desired if announced(desired) else await named_now(context, owner)
        found = None if known is None else Grant()
        if announced(known):
            found = await _claimed(context, owner, record_id, version)
    except (HubRefusal, HubTransportError, ResponseInvalid) as exc:
        _line(context, f"renewal_not_claimed id={record_id} version={version} error={type(exc).__name__}")
        return None
    if found is None:
        _line(context, f"renewal_not_claimed id={record_id} version={version}")
        return None
    if _stops(context):
        _line(context, f"renewal_not_begun id={record_id} version={version} reason=stopping")
        await give_back(context, found, owner=owner, record_id=record_id, version=version)
        return None
    return found
