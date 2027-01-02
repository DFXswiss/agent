"""The section `work_placements` of `GET /v1/device/state` (ML-18 of docs/platform/runner-host-inventory.md, second
part; ADR-1774 V1 and V4).

To every device whose runner announced `work.placed`, also when the list is empty: the live placements the hub placed
on the device (`agent_hub.workplace.store.orders`) - the placement, the session and task with their organization and
workgroup the VM is billed to, the source to serve and to read the call key from, the cores, the placement's state and
its lease. The device obtains the VM of each (sized by its own class table), reports it
(`POST /v1/device/work-placements/report`) and deletes the VM of one the list no longer names. Never a command, a
workspace or a credential: those come sealed from the source. Absent for any other device. No placement
stays stopped (`store`, "No stopped VM stays"): one of a hub before ADR-5898 step 3 is in the list with `kept_until`
until the job `workplace.kept` ended it, and a resume of such a one until its VM runs.

The switch `work_vm_anywhere` gates only new placements (`agent_hub.capacity.starts.dispatch`), never this section: a
placement made while it was on lives on after it went off until its VM ends, its source gives it up or the job
`workplace.switched_off` ends it (`agent_hub.workplace.jobs`), and its target must keep seeing it, so the switch never
strands a running VM. The feature comes from the kept row of the device, and a device without a live placement
takes no statement (`Section.lists`): its placements are counted with the other lists, over the partial index of the
live placements of a target - the device state, violation V1 of the hub call inventory, must not grow slower by the
section (ADR-1191).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.device.state import OMIT, Section, StateRequest
from agent_hub.workplace import store


def provide(request: StateRequest) -> Mapping[str, Any]:
    orders = store.orders(request.connection, request.device_id)
    return {"work_placements": OMIT if orders is None else orders}


SECTION = Section(fields=("work_placements",), provide=provide, lists=lambda r: (store.orders_read(r.device_id),))
