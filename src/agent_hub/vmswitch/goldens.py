"""The golden images on a device (outbox item `goldens`, `hub.device.goldens`; contracts/changes/VM-STAND.md, ADR-093
addendum VM-STAND).

A device reports the whole set of its goldens - version, state, when each was built and the written blocks of its disk -
when the set, a state or a size changes (`agent_runner.vm.golden_report`), and only to a hub whose device state says
`report_goldens`. The hub keeps the newest report and serves it in `GET /v1/platform/fleet`, each golden with the VMs
cloned from it that are still on the device: a retired golden keeps its disk until the last of them is gone (ADR-093
section 1). Which VMs those are follows from the VM rows the answer holds anyway, so no statement is added.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.outbox.bodies import GoldensBody

Connection = psycopg.Connection[Any]
KEPT_BY_MAX = 20
"""The most VMs one golden names in the answer; `kept_by_total` counts all of them."""
STORE_SQL = (
    "UPDATE hub.device SET goldens = %s WHERE id = %s"
    " AND (goldens IS NULL OR (goldens->>'at')::timestamptz <= %s) RETURNING id"
)
"""The newest report wins: an item sent again after a newer one changes nothing."""


def store(connection: Connection, device: UUID, body: GoldensBody, at: datetime) -> bool:
    """Store the report of the pushing `device`, made `at`; whether it is the newest one."""
    row = connection.execute(STORE_SQL, (Jsonb(body.model_dump(mode="json")), device, at)).fetchone()
    return row is not None


def goldens_json(stored: Mapping[str, Any] | None, vms: Iterable[Mapping[str, Any]]) -> dict[str, Any] | None:
    """`goldens` of a device row of the fleet from its stored report and the workgroup and pool VMs `vms` listed on it
    (each with its `stand`); None for a device that never reported its goldens."""
    if stored is None:
        return None
    clones: dict[str, list[str]] = {}
    for vm in vms:
        clones.setdefault(vm["stand"]["golden_version"], []).append(vm["vm_id"])
    return {
        "reported_at": stored["at"],
        "items": [
            {
                **golden,
                "kept_by": sorted(clones.get(golden["version"], ()))[:KEPT_BY_MAX],
                "kept_by_total": len(clones.get(golden["version"], ())),
            }
            for golden in stored["goldens"]
        ],
    }
