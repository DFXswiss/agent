"""The section `billing` of `GET /v1/device/state` (12-billing.md section 5, ADR-062 section 6; ADR-027 section 4
`<area>/device_state.py:SECTION`).

`{"api": 1, "active": bool, "orgs": {<org_id>: {"exhausted": bool}}}` for every organization with a workgroup assigned
to the device. `api` tells a runner that this hub accepts `runtime` items and the billing fields of `usage` items;
from 2 (ADR-477 section 7) that it records the reserved capacity of every device's runtime items for the USD
equivalent, so the runner meters on every device kind, also while no price list is in force, and names the VM's
`cpus`, `memory_mib` and `disk_gib`; from 3 (the VM packages, 13-work-vm.md section 2) that it takes a `runtime` item
without a size name, which a runner of the packages leaves out (`agent_hub.outbox.bodies.RuntimeBody`); from 4
(ADR-1106, contracts/changes/MAC-BOOKING-RUNTIME.md) that it takes `names_booking` and `booking_id` on a `runtime` item
of a dedicated Mac, which the runner writes on every Mac item it meters from then on; from 5 (ADR-062 section 3,
contracts/changes/ADR-062-ticks-of-a-runtime-item.md) that it takes the `ticks` of a combined `runtime` item, without
which the runner combines none. `active` tells that a price list
is in force. The provider also binds the start credit (`agent_hub.billing.binding`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.billing import binding, credit
from agent_hub.billing.prices import in_force_read
from agent_hub.device.state import Section, StateRequest

API = 5


def provide(request: StateRequest) -> Mapping[str, Any]:
    binding.bind(request.config)
    orgs = sorted({str(org) for org, _wg in request.view.assigned()})
    active = credit.active(request.connection, request.now)
    states = credit.exhausted_orgs(request.connection, orgs, request.now, priced=active)
    return {
        "billing": {
            "api": API,
            "active": active,
            "orgs": {org: {"exhausted": states[org]} for org in orgs},
        }
    }


SECTION = Section(("billing",), provide, ahead=lambda r: (in_force_read(r.now),))
