"""Where the child of an accepted `subagent.request` starts (ADR-631 sections 1 and 7).

`device_for` chooses the child's device - always: the former hub switch `AGENT_HUB_CAPACITY_MOVE` is gone (ADR-1284,
the owner's rule of 2026-12-15 that a bug fix never sits behind a switch) - in the registration's transaction, which
already holds the global audit lock (`agent_hub.operations.register`), so two registrations never book the same room:

- a child of a test workgroup (ADR-112, `hub.wg_vm_policy.vm_per_task`) shares its parent's VM, made for their task
  alone, and always stays with its parent; so does a child of a task that holds a dedicated Mac (ADR-325: the Mac is
  in the stock of the parent's device and steered by its runner; the same condition as the release decision of
  ADR-631 section 5 uses) - except a child with its own program, which is denied there (below);
- otherwise the candidates are the scheduler's for the task (`agent_hub.scheduler.load.inputs` with its owner; a
  device chosen for the task by hand binds no child to it, rule E-78 point 6) that are eligible as the scheduler
  judges them (`agent_hub.capacity.room.eligible`: online, with the keys of the workgroup's scope and the owner's
  credential key, paid, with a fresh load score and a free place), in scheduler order (the smallest occupancy once it
  takes the child, then the lowest load score, ADR-1452);
- the parent's device is kept while it is a candidate that has **room** for the child - which says that it is not
  **short** either: a short device's capacity warning is on (`agent_hub.capacity.room.is_short`), and a device whose
  warning is on has no room - and is not strained (`agent_hub.scheduler.core.room_key`, ADR-1284: VMs wait in its
  queue, or it has no free VM slot and no ready pool VM), since every work VM of the child would start and wait there -
  and is as little occupied as the best other candidate with room (ADR-1452: `balance_key`, the strain and then the
  occupancy once it takes the child, then - while the switch `placement_free_figure` is on and every eligible device
  has a free figure - that figure, ADR-2020 D-2020-15, ML-22; a tie keeps the child with its parent);
- else the first other candidate with room, the least strained first (`room_key`) and the scheduler's order among
  equals (the smallest occupancy once it takes the child, ADR-1452); with none, the parent's device as today.

**A child with its own program** (a review subagent of the second program, ADR-1882 decision 4, and its amendment
"the reviewer never starts on its parent's device" of 2026-12-21): never the parent's device - not in the order, not
as the fallback, not for a bound task (test workgroup, dedicated Mac) or a parent without `capacity.move` - because the
parent's runner starts a kept child from the registration answer, which names no program. Only another candidate that
announced the program's runtime and `capacity.move` with room; without one, `device_for` answers None and the
registration denies the request (`model_not_allowed`). No child exists then.

**Protocol compatibility** (ADR-1284 decision 6, no switch): a child goes elsewhere only when the parent's device and
the child's both announced `capacity.move` (`agent_hub.device.features.CAPACITY_MOVE`): an older runner's parser refuses
the answer `child_elsewhere`, and an older runner does not take a remote child. A parent on a device without it keeps
its child, as before; a candidate without it is passed over.

**The task's model** (ADR-641 section 2 as amended 2026-12-12): when the task's model is chosen and the parent's
device has not announced `task.model` (`outdated_parent`; its runner would run the access default instead of the
model), a subagent of such a parent is refused until the device is updated or the model cleared: `device_for` answers
None, and `agent_hub.operations.children.child_device` does so before it, so the registration denies the
`subagent.request` (`model_not_allowed`). The child is never placed on another device for it: such a runner predates
the remote-child machinery of ADR-631 section 7. For a parent whose device runs the model, the
candidates are judged for the model (`load.for_model`), so a child placed elsewhere goes only to a device that runs
it.

**The subagent setting** (ADR-1032 section 6), by the same rule: a child that would take the model of its owner's
setting for subagents needs a runner that starts it on the model the hub names (`model.access_order`). While the
parent's device has not announced it (`outdated_for_setting`), that `subagent.request` is refused the same way
(`model_not_allowed`, no child), and for a parent whose device announced it the candidates are
judged for the feature (`_for_setting`), so such a child placed elsewhere goes only to a device that announced it.

**The minimum runner version** (KONZEPT E-89, ADR-1299): a device whose running runner is below the minimum runner
version is no candidate (`agent_hub.scheduler.load.candidates`), and a parent device below it (`below_minimum`) is
never the child's device, also not as the fallback, for a child bound to its parent or for a parent without
`capacity.move`: such a child goes only to another candidate that announced `capacity.move` (when the parent's device
announced it too), else `device_for` answers None and the registration denies the request
(`agent_hub.operations.register.CHILD_VERSION_REFUSAL`).

The terms are those of ADR-631 section 1 as ADR-819 amended it (`agent_hub.capacity.room`), never judged a second
time here:

**Room** for a child (`room`, `agent_hub.capacity.room.has_room`): the device is eligible, its capacity warning is
off, and its free RAM (`Capacity.host_free_mib`, which already subtracts the work VMs waiting in its queue) covers
the child's size `CHILD_MIB` plus everything already **booked** on it (`agent_hub.capacity.room.booked_mib`, ADR-631
section 1): every child placed there that has not ended (`booked_mib`) - one kept with its parent as well as one whose
parent runs on another device -, until that device reported the child's VM and then a capacity report newer than that
(ADR-631 section 7.1: a start in flight is booked on its device) and the moves booked there (open release marks and
moved sessions without a VM).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from fractions import Fraction
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.capacity import room as capacity_room
from agent_hub.device import runner_version
from agent_hub.device.features import CAPACITY_MOVE, MODEL_ACCESS_ORDER, TASK_MODEL, announced, outdated_devices
from agent_hub.scheduler import load, occupancy
from agent_hub.scheduler.core import NOT_STRAINED, Candidate, Fit, free_key, free_ordered, room_key
from agent_hub.sessions.taskstate import TaskRow

Connection = psycopg.Connection[Any]
CHILD_MIB = 8192
"""The size of a child: one session VM (8 GiB, ADR-075 addendum 5)."""


def booked_mib(connection: Connection, device_id: UUID | str) -> int:
    """The RAM booked on the device by children placed there while its capacity does not show them yet (module
    docstring): a child that has not ended stays booked until the device reported its VM (`vm_ready`) and then a
    capacity report (a heartbeat, `device_presence.last_heartbeat_at`) newer than that - before, the device's free RAM
    is the one without the child's VM. Wherever its parent runs: a child kept on its parent's device is a start in
    flight there as well, so many requests in a row never all fit into the room of one."""
    row = connection.execute(
        "SELECT count(*) FROM hub.session c LEFT JOIN hub.device_presence d ON d.device_id = c.device_id"
        " WHERE c.device_id = %s AND c.parent_session_id IS NOT NULL"
        " AND c.state NOT IN ('stopping', 'stopped', 'failed') AND NOT EXISTS (SELECT 1 FROM hub.session_transition t"
        " WHERE t.session_id = c.id AND t.state = 'vm_ready' AND d.last_heartbeat_at > t.received_at)",
        (device_id,),
    ).fetchone()
    return int(cast(tuple[int], row)[0]) * CHILD_MIB


def booked_many(connection: Connection, device_ids: list[str]) -> dict[str, int]:
    """`booked_mib` of several devices in one statement (`agent_hub.capacity.room.booked_many`): the same children,
    counted per device; a device without one is absent."""
    if not device_ids:
        return {}
    rows = connection.execute(
        "SELECT c.device_id::text, count(*) FROM hub.session c LEFT JOIN hub.device_presence d"
        " ON d.device_id = c.device_id WHERE c.device_id = ANY(%s::uuid[]) AND c.parent_session_id IS NOT NULL"
        " AND c.state NOT IN ('stopping', 'stopped', 'failed') AND NOT EXISTS (SELECT 1 FROM hub.session_transition t"
        " WHERE t.session_id = c.id AND t.state = 'vm_ready' AND d.last_heartbeat_at > t.received_at)"
        " GROUP BY c.device_id",
        (device_ids,),
    ).fetchall()
    return {str(row[0]): int(row[1]) * CHILD_MIB for row in rows}


def room(connection: Connection, item: Candidate, now: datetime) -> bool:
    """The eligible candidate's device has room for one more child beyond everything booked on it (module
    docstring)."""
    return capacity_room.has_room(item, CHILD_MIB, capacity_room.booked_mib(connection, item.device_id, now))


def _bound(connection: Connection, task: TaskRow) -> bool:
    """The child stays with its parent: a test workgroup (ADR-112, its VM is the task's) or a task that holds a
    dedicated Mac (a succeeded `mac.request` without a later succeeded `mac.release`, ADR-325: the Mac is steered by
    its parent's device)."""
    row = connection.execute(
        "SELECT COALESCE((SELECT vm_per_task FROM hub.wg_vm_policy WHERE wg_id = %s), false),"
        " EXISTS (SELECT 1 FROM hub.operation r WHERE r.task_id = %s AND r.type = 'mac.request'"
        " AND r.state = 'succeeded' AND NOT EXISTS (SELECT 1 FROM hub.operation x WHERE x.task_id = r.task_id"
        " AND x.type = 'mac.release' AND x.state = 'succeeded' AND x.created_at >= r.created_at))",
        (task.wg_id, task.id),
    ).fetchone()
    return bool(row is not None and (row[0] or row[1]))


def outdated_parent(connection: Connection, task: TaskRow, parent_device: UUID) -> bool:
    """The task's model is chosen and the parent's device has not announced `task.model` (module docstring): a subagent
    of such a parent is refused - an older runner would run the access default instead of the model, and it cannot
    take part in a child placed on another device."""
    return load.task_model(connection, task.id) and not announced(connection, parent_device, TASK_MODEL)


def outdated_for_setting(connection: Connection, device: UUID) -> bool:
    """The device has not announced `model.access_order` (module docstring, "The subagent setting"): its runner would
    not start a child on the model of the owner's setting for subagents, which the hub names in the registration
    answer."""
    return not announced(connection, device, MODEL_ACCESS_ORDER)


def below_minimum(connection: Connection, device: UUID) -> bool:
    """The device's running runner is below the minimum runner version or named none (KONZEPT E-89,
    `agent_hub.device.runner_version`): no child starts there; `device_for` places it on another device or answers
    None."""
    return runner_version.device_below(connection, device)


def _for_setting(connection: Connection, found: list[Candidate]) -> list[Candidate]:
    """The candidates for a child that takes the subagent setting: a device that has not announced
    `model.access_order` counts with `runs_model` False, like one without `task.model` for a task's model
    (`load.with_model`)."""
    outdated = set(outdated_devices(connection, [item.device_id for item in found], MODEL_ACCESS_ORDER))
    return [replace(item, runs_model=False) if item.device_id in outdated else item for item in found]


def device_for(
    connection: Connection,
    task: TaskRow,
    parent_device: UUID,
    now: datetime,
    online_seconds: int,
    *,
    setting: bool = False,
    runtime: str | None = None,
) -> UUID | None:
    """The device of the child of the locked task whose parent runs on `parent_device` (module docstring); None
    whenever the parent's device does not run the task's chosen model (`outdated_parent`) or, for a child that takes
    the subagent setting (`setting`), has not announced `model.access_order` (`outdated_for_setting`): the request is
    refused. `runtime`: the child runs another program than its task (a review subagent of the second program,
    ADR-1882, `agent_hub.agents.review_child`) and goes only to another device that announced that program's runtime
    and takes a remote child (`capacity.move`), never to the parent's device (ADR-1882, amendment "the reviewer never
    starts on its parent's device" of 2026-12-21: the parent's runner would start it without its program), else None."""
    if outdated_parent(connection, task, parent_device):
        return None
    if setting and outdated_for_setting(connection, parent_device):
        return None
    # KONZEPT E-89: a parent device below the minimum runner version takes no child, also not as a fallback
    old = below_minimum(connection, parent_device)
    # a child of its own program never stays with its parent (ADR-1882, amendment "the reviewer never starts on its
    # parent's device" of 2026-12-21): the parent's runner starts a child it keeps from the registration answer, which
    # names no program - it would start the task's program on the child's model; another device starts the child from
    # its entry of the device state, which names its program and model
    parent_runs = runtime is None
    if _bound(connection, task) or not announced(connection, parent_device, CAPACITY_MOVE):
        # an older parent's runner refuses `child_elsewhere` (ADR-1284 decision 6): the child stays with its parent,
        # or, on a parent below the minimum runner version or for a child of its own program, is refused
        return None if old or not parent_runs else parent_device
    # only devices that run the task's program (ADR-1027) and, for a child of its own program, that program's runtime
    # (`load.with_runtime`, ADR-1882); the parent's device is a candidate only for a child of the task's program
    found = load.for_model(
        connection,
        load.inputs(connection, task.wg_id, now, online_seconds, owner=task.owner_id, task=task.id),
        load.task_model(connection, task.id),
    )
    candidates = _for_setting(connection, found.candidates) if setting else found.candidates
    candidates = load.with_runtime(connection, candidates, runtime)  # the child's own program (ADR-1882)
    if not parent_runs:
        candidates = [item for item in candidates if item.device_id != str(parent_device)]
    # ADR-1452: the occupancy of now (the registration holds the audit lock already, so the lock costs nothing)
    candidates = load.refreshed(connection, candidates)
    # the least strained first (`room_key`, ADR-1284), the scheduler's order among equals - the smallest occupancy
    # once it takes the child (ADR-1452) - (the sort is stable)
    judged = sorted(capacity_room.eligible(candidates, now), key=lambda pair: room_key(*pair))
    weights = occupancy.weights({item.device_id: item.cores for item, _fit in judged})
    # ML-22: among equal occupancies the freer device, while every eligible one has a free figure (`core.free_ordered`)
    by_free = free_ordered(item for item, _fit in judged)
    own = str(parent_device)
    parent = next(
        (
            (item, fit)
            for item, fit in judged
            if item.device_id == own and room_key(item, fit) == NOT_STRAINED and room(connection, item, now)
        ),
        None,
    )
    # a child elsewhere only on a device whose runner takes a remote child (`capacity.move`)
    older = set(outdated_devices(connection, [item.device_id for item, _fit in judged], CAPACITY_MOVE))
    other = next(
        (
            (item, fit)
            for item, fit in judged
            if item.device_id != own and item.device_id not in older and room(connection, item, now)
        ),
        None,
    )
    if parent is not None and (
        other is None or balance_key(parent, weights, by_free=by_free) <= balance_key(other, weights, by_free=by_free)
    ):
        return parent_device  # the parent's device is as little occupied as any other: the child stays with it
    if other is not None:
        return UUID(other[0].device_id)
    return None if old or not parent_runs else parent_device


def balance_key(
    pair: tuple[Candidate, Fit], weights: Mapping[str, int], *, by_free: bool = False
) -> tuple[tuple[int, int, int], Fraction, int]:
    """How strained a device is for the child (`room_key`), its occupancy once it takes the child (ADR-1452,
    `occupancy.after`) and, when the decision orders by the free figure (`by_free`, `core.free_ordered`, ADR-2020
    D-2020-15, ML-22), that figure, the freer first: the parent's device keeps the child unless another device is less
    strained, less occupied or, at equal occupancy, freer. Without `by_free` the last place is 0 for every device, so
    the parent keeps the child at equal occupancy, as before."""
    item, fit = pair
    free = free_key(item, 0, by_free=by_free)
    return room_key(item, fit), occupancy.after(item.occupancy, weights.get(item.device_id, 1)), free
