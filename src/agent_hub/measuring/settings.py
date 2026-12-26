"""What an administrator of an organization sets for its measuring runs (`hub.measuring_setting`, ADR-2852).

- `task_id`: the fixed task the VMs of the runs belong to, as the scheduled runs have one (16-ci-runners.md, D-12). They
  run on the runner devices that serve its workgroup and are billed to its newest main session, which need not run.
- `free_percent`: the share of every device's VM memory the measuring VMs leave free, so that the work of people always
  finds room.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.centralbuilds.store import owners

Connection = psycopg.Connection[Any]


@dataclass(frozen=True)
class Setting:
    task_id: UUID
    free_percent: int

    @property
    def described(self) -> dict[str, Any]:
        return {"task_id": str(self.task_id), "free_percent": self.free_percent}


def read(connection: Connection, org_id: UUID) -> Setting | None:
    row = connection.execute(
        "SELECT task_id, free_percent FROM hub.measuring_setting WHERE org_id = %s", (org_id,)
    ).fetchone()
    return None if row is None else Setting(row[0], row[1])


def write(connection: Connection, org_id: UUID, setting: Setting, person: UUID, now: datetime) -> bool:
    """Keep the setting; False when its task is none of the organization or has no main session yet, so that nobody
    would bear a VM of it."""
    owner = owners(connection, [str(setting.task_id)]).get(str(setting.task_id))
    if owner is None or owner["org_id"] != str(org_id):
        return False
    connection.execute(
        "INSERT INTO hub.measuring_setting (org_id, task_id, free_percent, set_by, set_at) VALUES (%s, %s, %s, %s, %s)"
        " ON CONFLICT (org_id) DO UPDATE SET task_id = EXCLUDED.task_id, free_percent = EXCLUDED.free_percent,"
        " set_by = EXCLUDED.set_by, set_at = EXCLUDED.set_at",
        (org_id, setting.task_id, setting.free_percent, person, now),
    )
    return True
