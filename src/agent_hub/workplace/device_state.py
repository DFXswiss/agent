"""The section `work_placements` of `GET /v1/device/state` (ML-18 of docs/platform/runner-host-inventory.md, second
part; ADR-1774 V1 and V4).

Only while the switch `work_vm_anywhere` is on, to every device whose runner announced `work.placed`, also when the
list is empty: the live placements the hub placed on the device (`agent_hub.workplace.store.orders`) - the placement,
the session and task with their organization and workgroup the VM is billed to, the source to serve and to read the
call key from, the cores, the placement's state and its lease. The device obtains the VM of each (sized by its own
class table), reports it (`POST /v1/device/work-placements/report`) and deletes the VM of one the list no longer names.
Never a command, a workspace or a credential: those come sealed from the source. Absent for any other device.

While the switch is off the section is absent and costs no statement (the hub's configuration is read in memory). While
it is on, one statement (`store.orders`): the device's feature by its primary key and its live placements over the
partial index of the live placements of a target - the device state, violation V1 of the hub call inventory, must not
grow slower by the section (ADR-1191).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.device.state import OMIT, Section, StateRequest
from agent_hub.features import WORK_VM_ANYWHERE
from agent_hub.workplace import store


def provide(request: StateRequest) -> Mapping[str, Any]:
    if not request.config.features.enabled(WORK_VM_ANYWHERE):
        return {"work_placements": OMIT}
    orders = store.orders(request.connection, request.device_id)
    return {"work_placements": OMIT if orders is None else orders}


SECTION = Section(fields=("work_placements",), provide=provide)
