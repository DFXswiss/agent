"""Who may write a subscription login without a device request: the re-seal and the renewal (ADR-090 section 1,
ADR-092 section 2, ADR-538 section 6 step P2).

Every subscription is judged alike, of either agent program, of a person or of an organization, whichever uses it has
(the owner decision of 2026-12-27, ADR-1882): by its ID (`PUT /v1/device/subscriptions/{id}`,
`agent_hub.subscriptions.routes`) or, from an older runner, through the form that names its owner alone (`PUT
/v1/device/credentials/{owner}/{kind}` with `renewal: true`, `agent_hub.credentials.routes.RENEWABLE`). A device may
re-seal or renew the stored record of the owner (`may_renew`) when

1. the record lies under an older epoch than the owner's current `CK` epoch (a re-seal), or
2. the device is the one that measures the owner now (`agent_hub.usage.polling.polls_for`, the rule of the `quota`
   items: one renewing party, because the provider rotates the refresh token with every renewal), or
3. the owner is measured centrally (`polling.central_for`) and the device is a platform device: then only a central
   executor that takes the measurement (it writes a renewal handed to it, or finishes its own after the duty moved), or
4. otherwise the device wrote the stored version itself (it finishes a renewal it started before the measuring duty
   moved).

Rule 4 keeps a login alive when the election moves between the renewal at the provider and its write: the provider
has rotated the refresh token, and the former device holds its only copy. `expected_version` keeps a stale write out.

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
    """The device is the one the hub names for the owner in `quota_poll_owners` now, with the central executors that
    take the measurement (rules 2 and 3 of the module docstring): the one that writes the addresses of the owner's
    records (`agent_hub.subscriptions.addresses`, ADR-1892 section 6c)."""
    return polls_for(connection, device, owner, now, binding.online_window(), central=measuring(connection, root_key))


def may_renew(
    connection: Any, *, owner: UUID, device: UUID, epoch: int, header_text: str, now: datetime, root_key: bytes
) -> bool:
    """The device may re-seal or renew the owner's stored subscription, of `epoch` and header `header_text`, without a
    request (rules 1 to 4 of the module docstring)."""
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
