"""The section `run_placements` of `GET /v1/device/state` (rule E-92, ADR-1774 gaps V2 and V3, ADR-1776).

To every device whose runner announced `run.placed`, also when the list is empty: the section's presence is the hub's
word that it places the device's test runs (`agent_runner.runplace.reconcile`), so a hub without placed runs - an older
or rolled back hub, which sends no such section - leaves the runner on the path it had before, and a hub with placed
runs never does: a device it cannot use as a source (`agent_hub.runplace.store.eligible_targets`) has its runs wait
`ineligible`, never run outside the placement. The list holds the live attempts the hub placed on the device
(`agent_hub.runplace.store.announced_orders`) - the attempt, the operation, the session and task with their organization
and workgroup the VM is billed to, the source to stream from and seal the result to, the cores, the attempt's state and
its lease. The device carries each out (`agent_runner.runplace.target`) and stops one the list no longer names
(cancelled, lost, ended). Never the command, the workspace or a credential: those come sealed from the source over the
stream. Absent for any other device. The feature comes from the kept row of the device, and a device without a live
attempt takes no statement (`Section.lists`): its attempts are counted with the other lists, over the partial index of
the live attempts of a target - the device state, violation V1 of the hub call inventory, must not grow slower by the
section (ADR-1191).

Only while the switch `placed_test_runs` is on (`agent_hub.features.PLACED_TEST_RUNS`): off, the section is absent
for every device and no statement runs, so every runner keeps its test runs on its own path, as with a hub before it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.db.kept import Read
from agent_hub.device.state import OMIT, Section, StateRequest
from agent_hub.features import PLACED_TEST_RUNS
from agent_hub.runplace import store


def provide(request: StateRequest) -> Mapping[str, Any]:
    if not request.config.features.enabled(PLACED_TEST_RUNS):
        return {"run_placements": OMIT}
    orders = store.announced_orders(request.connection, request.device_id)
    return {"run_placements": OMIT if orders is None else orders}


def lists(request: StateRequest) -> tuple[Read, ...]:
    """The read of the field, while the hub gives it."""
    return (store.orders_read(request.device_id),) if request.config.features.enabled(PLACED_TEST_RUNS) else ()


SECTION = Section(fields=("run_placements",), provide=provide, lists=lists)
