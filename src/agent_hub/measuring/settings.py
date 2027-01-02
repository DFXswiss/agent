"""What an administrator of an organization sets for its measuring runs (`hub.measuring_setting`, ADR-2852).

- `task_id`: the fixed task the VMs of the runs belong to, as the scheduled runs have one (16-ci-runners.md, D-12). They
  run on the runner devices that serve its workgroup and are billed to its newest main session, which need not run.
- `free_percent`: the share of every device's VM memory the measuring VMs leave free, so that the work of people always
  finds room.
- `bounds`: how many measuring VMs may run at the same time and how many cores they may have together, on one device and
  in all, by day as by night (`Bounds`, `agent_hub.measuring.place`).
- `renew_hours`: how many hours before a row of develop is too old the hub starts a run for it
  (`agent_hub.measuring.renewal`).

The columns `given_up` and `given_up_at` of the table are no setting: the hub keeps the rows there that need a person,
and when it last looked at them (`agent_hub.measuring.waits`).

A change names only what it sets (`write`): the rest keeps its value, also beside another change at the same time.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub import vm_size
from agent_hub.centralbuilds.store import owners

Connection = psycopg.Connection[Any]

FREE_PERCENT = 30
"""The free share of a first setting that names none."""
LEAST_TOTAL_CORES = vm_size.ALL_SIZES[-1]
"""The least cores in all an organization can set: those of the largest VM a run may need (`plan.vms`). Its VMs never
have more together than the setting says, so with fewer the rows of such a VM would never be renewed. The table refuses
less as well (migration `20261230130300_measuring_bounds_hold`)."""
RENEW_HOURS = 24
"""The lead time of a first setting, and of the table. A run of a few rows and its pull request take about two hours by
the bounds of a set-up, a long test run and the entry of the results, and then a person has to merge it (ADR-2852 point
16): with 24 hours the greater part of a working day lies in between, whatever the hour at which the row is too old.
With half of it the pull request for a row of the morning is ready late in the evening. The pages call a row about to be
too old only later (`agent_hub.pulls.owner.SOON`), when its renewal should be merged."""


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

    @property
    def guaranteed(self) -> int:
        """How many measuring VMs of the organization are placed also while CI checks and test runs wait
        (`agent_hub.measuring.place`): half of those it may have in all, rounded up, so never none."""
        return (self.total_vms + 1) // 2


@dataclass(frozen=True)
class Setting:
    task_id: UUID
    free_percent: int
    bounds: Bounds = Bounds()
    renew_hours: int = RENEW_HOURS

    @property
    def lead(self) -> timedelta:
        return timedelta(hours=self.renew_hours)

    @property
    def shares(self) -> dict[str, int]:
        """The numbers of the setting."""
        return {"free_percent": self.free_percent, **asdict(self.bounds), "renew_hours": self.renew_hours}

    @property
    def described(self) -> dict[str, Any]:
        return {"task_id": str(self.task_id), **self.shares}


_FIRST = {"free_percent": FREE_PERCENT, **asdict(Bounds()), "renew_hours": RENEW_HOURS}
"""The numbers of a first setting that names none, by their columns."""
_COLUMNS = ", ".join(("task_id", *_FIRST))
_WRITE = (
    f"INSERT INTO hub.measuring_setting AS m (org_id, set_by, set_at, {_COLUMNS})"
    " VALUES (%(org)s, %(person)s, %(now)s, %(task)s,"
    f" {', '.join(f'coalesce(%({name})s::integer, {first})' for name, first in _FIRST.items())})"
    " ON CONFLICT (org_id) DO UPDATE SET set_by = EXCLUDED.set_by, set_at = EXCLUDED.set_at,"
    " task_id = EXCLUDED.task_id,"
    f" {', '.join(f'{name} = coalesce(%({name})s::integer, m.{name})' for name in _FIRST)}"
    " WHERE m.task_id <> EXCLUDED.task_id"
    f" OR {' OR '.join(f'm.{name} <> coalesce(%({name})s::integer, m.{name})' for name in _FIRST)}"
    f" RETURNING {_COLUMNS}"
)
"""One statement, so that a number nobody named is the one of the row as it is now, whoever changed it meanwhile. A
setting that changes nothing gives no row."""


def _setting(row: tuple[Any, ...]) -> Setting:
    return Setting(row[0], row[1], Bounds(*row[2:-1]), row[-1])


def read(connection: Connection, org_id: UUID) -> Setting | None:
    row = connection.execute(
        f"SELECT {_COLUMNS} FROM hub.measuring_setting WHERE org_id = %s",
        (org_id,),
    ).fetchone()
    return None if row is None else _setting(row)


def bounds(connection: Connection, orgs: Collection[UUID]) -> dict[UUID, Bounds]:
    """The bounds of those of these organizations that have a setting."""
    if not orgs:
        return {}
    rows = connection.execute(
        f"SELECT org_id, {_COLUMNS} FROM hub.measuring_setting WHERE org_id = ANY(%s)", (list(orgs),)
    ).fetchall()
    return {row[0]: _setting(row[1:]).bounds for row in rows}


def write(
    connection: Connection, org_id: UUID, task_id: UUID, named: Mapping[str, int], *, person: UUID, now: datetime
) -> tuple[Setting, bool] | None:
    """Set the task and the `named` numbers (the names of `Setting.shares`); the others keep their value, or get the one
    of a first setting. The setting as it is now, and whether this changed it; None when the task is none of the
    organization or has no main session yet, so that nobody would bear a VM of it."""
    owner = owners(connection, [str(task_id)]).get(str(task_id))
    if owner is None or owner["org_id"] != str(org_id):
        return None
    given = {name: named.get(name) for name in _FIRST}
    row = connection.execute(_WRITE, {"org": org_id, "task": task_id, "person": person, "now": now, **given}).fetchone()
    if row is not None:
        return _setting(row), True
    kept = read(connection, org_id)  # the statement holds its row, so it is the one that needed no change
    assert kept is not None
    return kept, False
