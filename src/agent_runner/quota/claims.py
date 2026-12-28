"""Whether this device may ask the provider for a renewal of a subscription login now (05-runner.md section 10.6,
ADR-092 section 2).

The provider replaces the refresh token with every renewal, so of two devices that send the same one the second is
refused or ends the login. The hub elects one device per owner, but the election can move between this device's reading
and its renewal, for example while a `401` of the usage endpoint is answered. Both renewers of this device, one per
agent program (`quota.renewal`, `quota.program_renewal`), ask `allowed` right before the request to the provider:

- a hub that announces `subscriptions.renewal_claims` decides: the device claims the renewal of exactly the version it
  opened (`POST /v1/device/renewal-claims`, `agent_hub.credentials.claims`). The hub gives the claim to the elected
  device alone and to no other one for 15 minutes, also when the election moves. A claim is used within `USE_S`: a
  device that slept in between asks again;
- an older hub has no claims. There the device reads its state from the hub anew and renews only while that answer names
  it for the owner, never on what an earlier state said (`named_now`). Two devices can still renew at once there when
  the election moves during the request itself.

Whatever is unclear - a refusal, a transport error - is a passing failure: the provider is not asked, nothing is
reported of the login, and the renewal is tried again.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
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


async def named_now(context: Any, owner: str) -> bool:
    """The hub names this device for the owner in the state it answers now (`quota_poll_owners`)."""
    sync = runtime(context)
    if sync is None:
        return False
    run = Run(context=context, sync=sync, book=book_for(context))
    await state.fetch_state(run)
    listed = None if run.halted is not None or run.desired is None else run.desired.get("quota_poll_owners")
    return isinstance(listed, list) and owner in listed


async def _claimed(context: Any, owner: str, record_id: str, version: int) -> bool:
    sync = runtime(context)
    if sync is None:
        return False
    asked = sync.wall()
    body = {"owner_id": owner, "subscription_id": record_id, "version": version}
    answer = await sync.client.request("POST", TARGET, body)
    return answer.get("claimed") is True and 0 <= sync.wall() - asked < USE_S


def _stops(context: Any) -> bool:
    """The daemon stops: a request begun now might not get the time to store its answer (`renewal.to_end`)."""
    stopping = getattr(context, "stopping", None)
    return isinstance(stopping, asyncio.Event) and stopping.is_set()


async def allowed(context: Any, desired: Mapping[str, Any] | None, *, owner: str, record_id: str, version: int) -> bool:
    """This device may ask the provider now for the renewal of the record at `version` (module docstring)."""
    try:
        if announced(desired):
            found = await _claimed(context, owner, record_id, version)
        else:
            found = await named_now(context, owner)
    except (HubRefusal, HubTransportError, ResponseInvalid) as exc:
        _line(context, f"renewal_not_claimed id={record_id} version={version} error={type(exc).__name__}")
        return False
    if not found:
        _line(context, f"renewal_not_claimed id={record_id} version={version}")
    elif _stops(context):
        _line(context, f"renewal_not_begun id={record_id} version={version} reason=stopping")
        return False
    return found
