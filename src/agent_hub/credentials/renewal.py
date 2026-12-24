"""Who may write a subscription login without a device request: the re-seal and the renewal (ADR-090 section 1,
ADR-092 section 2, ADR-538 section 6 step P2).

Two writes of a subscription login a device makes without a request, with rules of different reach:

- The further subscriptions - the first program's, and an organization's of the second program (ADR-1882 amendment of
  2026-12-24) - (`PUT /v1/device/subscriptions/{id}`, `agent_hub.subscriptions.routes`, `may_renew`): a device may
  re-seal or renew the stored record of the owner when

  1. the record lies under an older epoch than the owner's current `CK` epoch (a re-seal), or
  2. the device is the one that measures the owner now (`agent_hub.usage.polling.polls_for`, the rule of the `quota`
     items: one renewing party, because the provider rotates the refresh token with every renewal), or
  3. the owner is measured centrally (`polling.central_for`) and the device is a platform device: then only a central
     executor that takes the measurement (it writes a renewal handed to it, or finishes its own after the duty moved),
     or
  4. otherwise the device wrote the stored version itself (it finishes a renewal it started before the measuring duty
     moved).

- The second agent program's primary subscription login (`PUT /v1/device/credentials/{owner}/openai_subscription` with
  `renewal: true`, `agent_hub.credentials.routes`, `measures_owner`; the owner decision of 2026-12-14): only the
  renewal by the elected measuring device - rules 2 and 3 above. Rules 1 and 4 do not hold for it: a device never
  re-seals it under an older epoch (the owner's rotation of `CK` re-seals it, `agent_hub.credentials.records.rotate`),
  and having written the stored version admits no device that does not measure the owner now.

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
    agreed with the runner's side; rules 1 and 4 (`may_renew`) do not apply to it, and a re-seal of its record comes
    with the owner's rotation of `CK` (`agent_hub.credentials.records.rotate`), never from a device; the
    organization's record of the kind (ADR-1882 as amended on 2026-12-21) is renewed only by a central executor the hub
    elects for the organization (KONZEPT E-95, `agent_hub.credentials.routes`) and sealed again with the admin's
    rotation of the organization's key (`program_records` of `GET /v1/orgs/{org}/subscriptions`)."""
    return polls_for(connection, device, owner, now, binding.online_window(), central=measuring(connection, root_key))


def may_renew(
    connection: Any, *, owner: UUID, device: UUID, epoch: int, header_text: str, now: datetime, root_key: bytes
) -> bool:
    """The device may re-seal or renew the owner's stored further subscription, of `epoch` and header `header_text`,
    without a request (rules 1 to 4 of the module docstring; the renewal of the second program's primary login takes
    `measures_owner` only)."""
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
