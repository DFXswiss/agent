"""CI checks and test runs go before the measuring runs (ADR-2852): while one of them waits for a device, no measuring
VM is placed on a device that could run it (`held`, read by `agent_hub.measuring.place` at every placement). The VMs of
the guaranteed share of an organization are the exception, one at a time and with a pause after each on such a device
(`agent_hub.measuring.place`, "A run always gets its turn"). An urgent renewal goes before the test runs on one device,
never before a CI check ("An urgent renewal goes before test runs" there), so `Held` tells the two apart.

What waits, and which devices it holds:

- **A CI check no device has room for** (`hub.ci_wait`) stays with the CI controller of its device, which asks the hub
  for room again every few seconds (`agent_hub.ciplace.store.room`). It waits for `WAIT_LEASE` after the hub last
  answered no, and holds the controller's device and every device that could take it.
- **A CI check handed to the hub** (`hub.ci_placement`, `requested`) holds every device that could take it, without
  those that refused it.
- **The VM of a CI check on its device** (`hub.work_start`, kind `ci`) holds that device. The hub does not tell which CI
  VM such a start is for, so one of a measuring VM would count too: its device gets no second one before it has room.
- **The VM of a `test.run`** (`hub.work_start`) holds every device that could take it: of kind `run` until it is placed,
  and of kind `work` while its session has a test run its device may start a VM for, there the session's device as well.
  The work VM the same session asks for meanwhile cannot be told apart and counts too. A run no device may take
  (`ineligible`) and one that needs an own device (`vault_items`, a caller that is one) hold nothing: the measuring VMs
  run on the platform's devices only.

A device could take a VM when it serves its workgroup, announced the feature of such a placement and its class offers
the cores. Whether it has room now does not matter, because the VM waits for exactly that. An organization without
credit holds nothing: no platform device runs a VM of it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg

from agent_hub import vm_size
from agent_hub.billing import credit
from agent_hub.capacity.starts import INELIGIBLE
from agent_hub.ciplace import store as ciplace
from agent_hub.device.features import RUN_PLACED, WORK_PLACED
from agent_hub.workplace.store import LIVE_WORK_PLACEMENT

Connection = psycopg.Connection[Any]

WAITS = (
    "SELECT x.device::text, g.org_id::text, x.wg_id::text, x.cpus, x.feature, x.refused::text[] FROM ("
    # the predicate of the partial index `ci_placement_open` as it stands, so the planner uses it
    "SELECT NULL::uuid AS device, p.wg_id, p.cpus,"
    " CASE WHEN p.check_id IS NULL THEN %(check)s::text ELSE %(hub_check)s::text END AS feature,"
    " p.refused FROM hub.ci_placement p"
    " WHERE p.state IN ('requested', 'placed', 'running') AND p.state = 'requested' AND p.cancel IS NULL"
    " UNION SELECT c.source_id, c.wg_id, c.cpus, %(check)s::text, '{}'::uuid[] FROM hub.ci_wait c"
    " WHERE c.asked_at > %(asked)s"
    " UNION SELECT CASE WHEN w.kind = 'run' THEN NULL ELSE w.caller END, w.wg_id, w.cpus,"
    " CASE w.kind WHEN 'run' THEN %(run)s::text WHEN 'work' THEN %(work)s::text END, '{}'::uuid[]"
    " FROM hub.work_start w JOIN hub.device d ON d.id = w.caller"
    " WHERE w.closed_at IS NULL AND w.target IS NULL AND w.expires_at > %(now)s AND CASE w.kind WHEN 'ci' THEN true"
    # a run ticket without a reason is placed (`agent_hub.capacity.starts.NOT_PLACED_RUN`)
    " WHEN 'run' THEN w.reason <> %(ineligible)s AND w.vault_items IS NULL"
    # as `agent_hub.capacity.starts.TEST_RUNNING` asks it; a scalar, so that its plan stays the index of the task
    " ELSE d.kind = 'platform' AND (SELECT true FROM hub.operation o WHERE o.task_id = w.task_id"
    " AND o.session_id = w.session_id AND o.device_id = w.caller AND o.type = 'test.run'"
    " AND o.state IN ('accepted', 'executing') LIMIT 1) IS TRUE"
    " AND " + LIVE_WORK_PLACEMENT + " END"
    ") x JOIN hub.wg g ON g.id = x.wg_id"
)
"""What waits (module docstring), each kind of wait once: the device it is bound to, its organization, workgroup, cores,
the feature of a device that could take it, and the devices that refused it."""

SERVING = (
    "SELECT d.id::text, d.vm_class, d.features, array_agg(a.wg_id::text) FROM hub.device d"
    " JOIN hub.wg_device a ON a.device_id = d.id AND a.unassigned_seq IS NULL"
    " WHERE %s = ANY(d.features) AND a.wg_id = ANY(%s::uuid[]) GROUP BY d.id"
)
"""The devices that host measuring VMs and serve one of the workgroups that wait."""
_TEST_RUNS = frozenset((RUN_PLACED, WORK_PLACED))
"""The features a wait for the VM of a `test.run` names; every other wait is one of a CI check."""


@dataclass(frozen=True)
class Held:
    """The devices something waits for (`held`), and those of them a CI check waits for."""

    devices: frozenset[str] = frozenset()
    checks: frozenset[str] = frozenset()

    @property
    def runs(self) -> frozenset[str]:
        """The devices only test runs wait for."""
        return self.devices - self.checks


def _could_take(wait: Sequence[Any], device: Sequence[Any]) -> bool:
    _bound, _org, wg_id, cpus, feature, refused = wait
    device_id, vm_class, features, wg_ids = device
    return (
        feature in features
        and wg_id in wg_ids
        and vm_class in vm_size.CLASSES
        and cpus in vm_size.CLASSES[vm_class].cpus
        and device_id not in refused
    )


def _devices(waits: Sequence[Sequence[Any]], serving: Sequence[Sequence[Any]]) -> frozenset[str]:
    """The devices these waits hold: those they are bound to and those among `serving` that could take one."""
    return frozenset(
        {wait[0] for wait in waits if wait[0] is not None}
        | {device[0] for device in serving if any(_could_take(wait, device) for wait in waits)}
    )


def held(connection: Connection, hosting: str, now: datetime) -> Held:
    """The devices that get no measuring VM beyond the guaranteed share and an urgent renewal now, because a CI check or
    a test run waits that they could run (module docstring). `hosting` is the feature of the devices that host measuring
    VMs."""
    waits = connection.execute(
        WAITS,
        {
            "check": ciplace.FEATURE,
            "hub_check": ciplace.HUB_FEATURE,
            "asked": now - ciplace.WAIT_LEASE,
            "run": RUN_PLACED,
            "work": WORK_PLACED,
            "ineligible": INELIGIBLE,
            "now": now,
        },
    ).fetchall()
    if not waits:
        return Held()
    exhausted = credit.exhausted_orgs(connection, {wait[1] for wait in waits}, now)
    waits = [wait for wait in waits if not exhausted[wait[1]]]
    serving = connection.execute(SERVING, (hosting, sorted({wait[2] for wait in waits}))).fetchall()
    return Held(_devices(waits, serving), _devices([wait for wait in waits if wait[4] not in _TEST_RUNS], serving))
