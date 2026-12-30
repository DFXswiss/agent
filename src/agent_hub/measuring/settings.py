"""What an administrator of an organization sets for its measuring runs (`hub.measuring_setting`, ADR-2852).

- `task_id`: the fixed task the VMs of the runs belong to, as the scheduled runs have one (16-ci-runners.md, D-12). They
  run on the runner devices that serve its workgroup and are billed to its newest main session, which need not run.
- `free_percent`: the share of every device's VM memory the measuring VMs leave free, so that the work of people always
  finds room.
- `bounds`: how many measuring VMs may run at the same time and how many cores they may have together, on one device and
  in all, by day as by night (`Bounds`, `agent_hub.measuring.place`).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.centralbuilds.store import owners

Connection = psycopg.Connection[Any]


@dataclass(frozen=True)
class Bounds:
    """The most measuring VMs that are placed at the same time and the most cores they have together: on one device,
    whichever organization they belong to, and in all for the organization the setting is of. The defaults are those of
    the table (migration `20261230110000_measuring_capacity_bound`): 4 of the 12 cores of the smallest device class, and
    in all as many cores as two such devices have, spread over six devices at least."""

    device_vms: int = 2
    device_cores: int = 4
    total_vms: int = 8
    total_cores: int = 24


@dataclass(frozen=True)
class Setting:
    task_id: UUID
    free_percent: int
    bounds: Bounds = Bounds()

    @property
    def shares(self) -> dict[str, int]:
        """The numbers of the setting."""
        return {"free_percent": self.free_percent, **asdict(self.bounds)}

    @property
    def described(self) -> dict[str, Any]:
        return {"task_id": str(self.task_id), **self.shares}


def read(connection: Connection, org_id: UUID) -> Setting | None:
    row = connection.execute(
        "SELECT task_id, free_percent, device_vms, device_cores, total_vms, total_cores FROM hub.measuring_setting"
        " WHERE org_id = %s",
        (org_id,),
    ).fetchone()
    return None if row is None else Setting(row[0], row[1], Bounds(*row[2:]))


def write(connection: Connection, org_id: UUID, setting: Setting, person: UUID, now: datetime) -> bool:
    """Keep the setting; False when its task is none of the organization or has no main session yet, so that nobody
    would bear a VM of it."""
    owner = owners(connection, [str(setting.task_id)]).get(str(setting.task_id))
    if owner is None or owner["org_id"] != str(org_id):
        return False
    connection.execute(
        "INSERT INTO hub.measuring_setting (org_id, task_id, free_percent, device_vms, device_cores, total_vms,"
        " total_cores, set_by, set_at) VALUES (%(org)s, %(task)s, %(free_percent)s, %(device_vms)s, %(device_cores)s,"
        " %(total_vms)s, %(total_cores)s, %(person)s, %(now)s) ON CONFLICT (org_id) DO UPDATE SET"
        " task_id = EXCLUDED.task_id, free_percent = EXCLUDED.free_percent, device_vms = EXCLUDED.device_vms,"
        " device_cores = EXCLUDED.device_cores, total_vms = EXCLUDED.total_vms, total_cores = EXCLUDED.total_cores,"
        " set_by = EXCLUDED.set_by, set_at = EXCLUDED.set_at",
        {"org": org_id, "task": setting.task_id, "person": person, "now": now, **setting.shares},
    )
    return True
