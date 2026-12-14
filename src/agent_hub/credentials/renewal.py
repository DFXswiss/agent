"""Who may write a subscription login without a device request: the re-seal and the renewal (ADR-090 section 1,
ADR-092 section 2, ADR-538 section 6 step P2).

The one rule of both writes of a subscription login a device makes without a request: the first program's further
subscriptions (`PUT /v1/device/subscriptions/{id}`, `agent_hub.subscriptions.routes`) and - since the owner decision of
2026-12-14, which handles the second agent program's credentials exactly like the first program's - the second
program's subscription login (`PUT /v1/device/credentials/{owner}/openai_subscription` with `renewal: true`,
`agent_hub.credentials.routes`). A device may write the stored record of the owner when

1. the record lies under an older epoch than the owner's current `CK` epoch (a re-seal), or
2. the device is the one that measures the owner now (`agent_hub.usage.polling.polls_for`, the rule of the `quota`
   items: one renewing party, because the provider rotates the refresh token with every renewal), or
3. the owner is measured centrally (`polling.central_for`) and the device is a platform device: then only a central
   executor that takes the measurement (it writes a renewal handed to it, or finishes its own after the duty moved), or
4. otherwise the device wrote the stored version itself (it finishes a renewal it started before the measuring duty
   moved).

The caller checks the rest: that a stored record exists and belongs to the owner, the device's eligibility for the
owner's `CK`, and the record's form and version (`agent_hub.credentials.records`).
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.central.store import is_platform_device, measuring
from agent_hub.usage import binding
from agent_hub.usage.polling import central_for, polls_for
from agent_hub.wraps.rules import cred_epoch


def measures_owner(connection: Any, *, owner: UUID, device: UUID, now: datetime, root_key: bytes) -> bool:
    """The device is the one the hub names for the owner in `quota_poll_owners` now (rule 2 of the module docstring,
    with the central executors that take the measurement, rule 3): the one renewing party of a subscription login.
    The second agent program's renewal without a request (`renewal: true` of `PUT
    /v1/device/credentials/{owner}/openai_subscription`, `subscriptions.api` 7) takes this device only - the contract
    agreed with the runner's side; a re-seal of its record comes with the owner's rotation of `CK`
    (`agent_hub.credentials.records.rotate`), never from a device."""
    return polls_for(connection, device, owner, now, binding.online_window(), central=measuring(connection, root_key))


def may_renew(
    connection: Any, *, owner: UUID, device: UUID, epoch: int, header_text: str, now: datetime, root_key: bytes
) -> bool:
    """The device may re-seal or renew the owner's stored record of `epoch` and header `header_text` without a
    request (module docstring)."""
    current = cred_epoch(connection, str(owner))
    if current is not None and epoch < current:
        return True
    central = measuring(connection, root_key)
    window = binding.online_window()
    if polls_for(connection, device, owner, now, window, central=central):
        return True
    if is_platform_device(connection, device) and central_for(connection, owner, now, window, central):
        return device in central
    return bool(json.loads(header_text).get("author") == str(device))
