"""The section `run_placements` of `GET /v1/device/state` (rule E-92, ADR-1774 gaps V2 and V3, ADR-1776).

To every device whose runner announced `run.placed`, also when the list is empty: the section's presence is the hub's
word that it places the device's test runs (`agent_runner.runplace.reconcile`), so a hub without placed runs - an older
or rolled back hub, which sends no such section - leaves the runner on the path it had before, and a hub with placed
runs never does: a device it cannot use as a source (`agent_hub.runplace.store.eligible_targets`) has its runs wait
`ineligible`, never run outside the placement. The list holds the live attempts the hub placed on the device
(`agent_hub.runplace.store.device_orders`) - the attempt, the operation, the session and task with their organization
and workgroup the VM is billed to, the source to stream from and seal the result to, the cores, the attempt's state and
its lease. The device carries each out (`agent_runner.runplace.target`) and stops one the list no longer names
(cancelled, lost, ended). Never the command, the workspace or a credential: those come sealed from the source over the
stream. Absent for any other device. Two statements: the feature (`announced`) and `device_orders` over the partial
index of the live attempts of a target.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.device.features import RUN_PLACED, announced
from agent_hub.device.state import OMIT, Section, StateRequest
from agent_hub.runplace import store


def provide(request: StateRequest) -> Mapping[str, Any]:
    if not announced(request.connection, request.device_id, RUN_PLACED):
        return {"run_placements": OMIT}
    return {"run_placements": store.device_orders(request.connection, request.device_id)}


SECTION = Section(fields=("run_placements",), provide=provide)
