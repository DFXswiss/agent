"""The section `subscriptions` of `GET /v1/device/state` (03-api.md section 6.1, ADR-090; ADR-027 section 4
`<area>/device_state.py:SECTION`): `{api: 4, shared, duplicates}`. `api` tells the runner that this hub accepts
`quota.subscription_id` and the subscription endpoints of section 6.1 (1), `usage.subscription_id` (2, ADR-103),
`quota.account_ref` (3, HOT-39) and `quota.need` (4, 05-runner.md section 10.6a), so a runner sends them only to such a
hub;
`shared` lists the further subscriptions this device may be asked to use (`store.shared_for`: their mirrored use names
an organization the device is assigned in, or the operator's pool for a platform device, and the device holds the
owner's `CK`). The runner uses one only when the sealed `use` of the record allows the session's organization.
`duplicates` lists the owners whose `CK` the device holds and whose own subscription (the primary record) is an account
that already is a subscription of one of their organizations (`accounts.duplicate_owners`, ADR-081 section 8): the
runner skips that own subscription in the selection, so their sessions use the organization's subscription."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.credentials.eligibility import is_eligible
from agent_hub.device.state import Section, StateRequest
from agent_hub.subscriptions.accounts import duplicate_owners
from agent_hub.subscriptions.store import shared_for

API = 4


def provide(request: StateRequest) -> Mapping[str, Any]:
    """The field of this area."""
    orgs = sorted({org for org, _wg in request.view.assigned()})
    row = request.connection.execute("SELECT kind FROM hub.device WHERE id = %s", (request.device_id,)).fetchone()
    platform = row is not None and row[0] == "platform"
    duplicates = [
        str(owner)
        for owner in duplicate_owners(request.connection)
        if is_eligible(request.connection, request.device_id, owner)
    ]
    return {
        "subscriptions": {
            "api": API,
            "shared": shared_for(request.connection, request.device_id, orgs, platform),
            "duplicates": duplicates,
        }
    }


SECTION = Section(("subscriptions",), provide)
