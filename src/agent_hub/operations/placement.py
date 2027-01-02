"""Where the child of an accepted `subagent.request` starts (ADR-631 sections 1 and 7).

`device_for` chooses the child's device - always: the former hub switch `AGENT_HUB_CAPACITY_MOVE` is gone (ADR-1284,
the owner's rule of 2026-12-15 that a bug fix never sits behind a switch) - in the registration's transaction, which
already holds the global audit lock (`agent_hub.operations.register`), so two registrations never book the same room:

- a child of a test workgroup (ADR-112, `hub.wg_vm_policy.vm_per_task`) shares its parent's VM, made for their task
  alone, and always stays with its parent; so does a child of a task that holds a dedicated Mac (ADR-325: the Mac is
  in the stock of the parent's device and steered by its runner; the same condition as the release decision of
  ADR-631 section 5 uses) - except a child of its own program, which is denied in a test workgroup, and for a dedicated
  Mac where the parent's runner does not start that program (below);
- otherwise the candidates are the scheduler's for the task (`agent_hub.scheduler.load.inputs` with its owner; a
  device chosen for the task by hand binds no child to it, rule E-78 point 6) that are eligible as the scheduler
  judges them (`agent_hub.capacity.room.eligible`: online, at or above the minimum runner version, with the keys of
  the workgroup's scope and the owner's credential key, paid, with a fresh load score and a free place), in one order
  for every candidate (`order`): a device whose runner is delayed after every other one
  (`agent_hub.scheduler.core.delayed`), the least strained first (`agent_hub.scheduler.core.room_key`, ADR-1284: VMs
  wait in its queue, or its really free RAM or its disk is short), then the scheduler's order among equals (the
  smallest occupancy once it takes the child, then the lowest load score - or, while the switch
  `placement_free_figure` is on and every eligible device has a free figure, that figure, the freer first, ADR-2020
  D-2020-15, ML-22 - then the turn of the decision's round, ADR-1452);
- the child goes to the first candidate in that order that may take it (`usable`: the parent's device, or another
  device when both runners announced `capacity.move`, below) and has **room** for it - which says that it is not
  **short** either: a short device's capacity warning is on (`agent_hub.capacity.room.is_short`), and a device whose
  warning is on has no room;
- **No room**: with no usable eligible candidate that has room - all full, none eligible at all, or none that may take
  a remote child - no device is named (`Waits`, with the scheduler's typed reason): never a full or ineligible device,
  and never the parent's device for want of another. When the parent's runner announced `capacity.move` and either
  announced `subagent.beside` too (it starts the child itself once it has room, ADR-2928) or another
  device of the workgroup did as well that the scheduler's conditions on a candidate that do not depend on the moment
  let through and that runs the program the task is pinned to (`other_mover`,
  `agent_hub.scheduler.load.other_structural`: one that could ever start the child), while the parent's task has
  fewer sessions that have not ended than the hub setting `AGENT_HUB_SUBAGENT_MAX_TASK_LIVE` (`task_full`, default
  20, `agent_hub.config.DEFAULT_SUBAGENT_MAX_TASK_LIVE`) and fewer first children of the sessions of the parent's
  device wait than the hub setting `AGENT_HUB_SUBAGENT_MAX_DEVICE_WAITING` (`device_full`, default 100,
  `agent_hub.config.DEFAULT_SUBAGENT_MAX_DEVICE_WAITING`), it is created without a device, the
  registration answers `child_elsewhere` (its device is not its parent's), the parent's device lists it `requested`
  (with `reason` to a runner of `subagent.retry`, `agent_hub.operations.remote.listing`) and the sweep places it on
  the first fitting device once one has room (`agent_hub.scheduler.reschedule`,
  `agent_hub.sessions.child_retry.waiting_candidates`), or ends it `stopped` once it waited
  `agent_hub.sessions.child_retry.OVERDUE` (`agent_hub.scheduler.reschedule._waiting`, `end_leftovers`). Otherwise -
  that runner cannot follow a child elsewhere or no device but the parent's could ever take it - the request is denied
  with `workvm_unavailable` (`agent_hub.operations.register.CHILD_CAPACITY_REFUSAL`), and with `limit_exceeded` while
  the parent's task holds that many sessions or the parent's device that many waiting first children already
  (`Waits.full`, `agent_hub.operations.register.TASK_LIVE_REFUSAL` and `DEVICE_WAITING_REFUSAL`, as the other
  subagent limits of ADR-088 section 2), so a parent never waits for a child that cannot start.
  A child of its own program (ADR-1882) waits by the same rule: `other_mover` and `waits_beside` ask for that program's
  runtime as well, so a reviewer waits for a device of its program that is closed for new sessions, offline or full
  now, and only where no device could ever run it the registration takes its fallback model
  (`agent_hub.operations.register._review_fallback`, reason `no_device`).

**The parent's location is no condition** (rule E-92, ADR-1774 section 1 point 3, gap V5): the parent's device is one
candidate among the others, judged and ordered like each of them, with no tie-break, no check of its own and no
fallback: a child on one device with its parent and a child on another device follow the same order. What remains
tied to the parent's device is protocol or ownership, never the order:

- a child that shares its task's one VM (`_bound`, ADR-112: a second process in that VM, not an independent VM, never
  split) or of a task whose dedicated Mac its parent's device steers (ADR-325) stays with its parent;
- a parent whose runner has not announced `capacity.move` can take its child only on its own device, and only when
  the order finds that device eligible with room;
- a child placed later (`Waits` above, and the attempt after a refusal, `agent_hub.sessions.child_retry`) goes to its
  parent's device like to every other one once that runner announced `subagent.beside` (ADR-2928); an older runner
  starts only a child it requested itself (`subagent_not_requested`) and is no candidate of such a placement.

**The switch `child_anywhere`** (ADR-2020 package ML-17, ADR-1774 gap V5, `agent_hub.scheduler.load.child_anywhere`):
everything above holds while the hub switch is on (`src/agent_hub/features.json` names where it is on). While it is
off, `device_for` takes the decision of before it (`_beside_parent`, its bookings read at once, below) and never
answers `Waits`:

- None first when the parent's device does not run the task's chosen model (`outdated_parent`) or, for the
  subagent setting, has not announced `model.access_order` (`outdated_for_setting`); a bound child (`_bound`) and a
  parent without `capacity.move` stay with the parent's device, except below the minimum runner version
  (`below_minimum`) or for a child whose program its runner does not start (`parent_starts`), both None;
- else the parent's device - for a child of its own program only while `parent_starts` - keeps the child while it is a
  candidate with room, not strained (`room_key`) and its `balance_key` (delayed runner, strain, occupancy
  once it takes the child, by ML-22 the free figure; a tie keeps it) is at most that of the first other candidate with
  room whose runner announced `capacity.move`, which takes it otherwise; a strained one keeps it as well where the child
  joins a session VM (ADR-3028) or while that other device's runner is delayed and its own is not; with none the
  parent's device, also a full one, or None in both cases.

The sweep places a first child that waits without a device only while the switch is on
(`agent_hub.scheduler.reschedule`); off, no such child is created, and one left from a time the switch was on is
ended, never placed (`agent_hub.scheduler.reschedule.end_leftovers`).

**The child's program** (ADR-1027 section 6, `parent_starts`): the parent's runner starts a kept child from the
registration answer, which names the child's agent program only to a device that announced `child.program`; an older
runner starts the first program whatever the child runs. So a child of another program than the first one - its task's,
or its own (`own`: a reviewer of ADR-1882, or a subagent the hub chose the program for,
`agent_hub.agents.choice.for_child`) - stays with its parent only on a device that announced the feature and, for its
own program, that program's runtime and what its access needs, by the one order; otherwise the parent's device is no
candidate, and a bound child or one of a parent without `capacity.move` is refused. A child whose own program is the
first one stays with any parent that opens its access. In a test workgroup (`one_vm`) no child of its own program
starts at all: its task's one VM holds the sessions of one program (ADR-3028).

**A reviewer with its own program** (ADR-1882 decision 4, as amended on 2026-12-29) is placed by these rules, the same
for a reviewer of either program: the parent's device is a candidate like any other. Without a candidate that runs its
program `device_for` answers None; with one that runs it but none usable with room now it answers `Waits`, which waits
like that of any child (`other_mover`, `waits_beside`): closed for new sessions, offline and full are states of the
moment and never decide the program or the model of a child. Only where no device could ever start it (`startable`:
None, or `Waits` that is neither `routable` nor `full`) the registration takes the fallback model of a reviewer of the
second program, or refuses it where the parent's device cannot start the fallback
(`agent_hub.operations.register._review_fallback`).

**Protocol compatibility** (ADR-1284 decision 6, no switch): a child goes elsewhere only when the parent's device and
the child's both announced `capacity.move` (`agent_hub.device.features.CAPACITY_MOVE`): an older runner's parser refuses
the answer `child_elsewhere`, and an older runner does not take a remote child. A parent on a device without it gets
its child only on its own device while that device is eligible with room, else the request is denied; a candidate
without it is passed over.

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
never the child's device: a bound child is refused (`device_for` answers None); a parent that announced
`capacity.move` gets its child on another candidate with room or waiting (`Waits`); one that did not is denied
(`agent_hub.operations.register.CHILD_VERSION_REFUSAL`).

The terms are those of ADR-631 section 1 as ADR-819 amended it (`agent_hub.capacity.room`), never judged a second
time here:

**A session VM that is there comes first** (ADR-3028): the candidates where the child joins a running session VM of its
workgroup and program, or one on its way, come before every device that would need a new VM (`Fit.reuse`, `order`,
`balance_key`), also while they are strained, but not while their runner is delayed: such a child
takes nothing of the device beyond what its VM holds already.

**Room** for a child (`with_room`): the device is eligible, and the child joins such a VM, whose own free room is the
whole question - or the device's free RAM (`Capacity.host_free_mib`, which already subtracts the work VMs waiting in its
queue) covers one new session VM plus everything already **booked** on it (`agent_hub.capacity.room.booked_mib`, ADR-631
section 1): the new VMs of every child placed there that has not ended and joins none (`booked_mib`) - one kept with its
parent as well as one whose parent runs on another device -, until that device reported the child's VM and then a
capacity report newer than that (ADR-631 section 7.1: a start in flight is booked on its device) and the moves booked
there (open release marks and moved sessions without a VM). Every placement here, on or off the switch, reads the
bookings of all its candidates at once (`with_room`, `agent_hub.capacity.room.booked_many`), so its statements do not
grow with the number of candidates (ADR-1191).
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from fractions import Fraction
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents.combinations import CLAUDE_CODE
from agent_hub.capacity import room as capacity_room
from agent_hub.config import DEFAULT_DEVICE_ONLINE_SECONDS
from agent_hub.db import kept
from agent_hub.device import runner_version
from agent_hub.device.features import (
    CAPACITY_MOVE,
    CHILD_PROGRAM,
    MODEL_ACCESS_ORDER,
    SUBAGENT_BESIDE,
    TASK_MODEL,
    announced,
    outdated_devices,
)
from agent_hub.scheduler import diskroom, health, load, occupancy, sessionvms
from agent_hub.scheduler.core import (
    CAPACITY_EXHAUSTED,
    DEVICE_OUTDATED,
    NOT_STRAINED,
    Candidate,
    Fit,
    NoPlacement,
    choose,
    delayed,
    free_key,
    free_ordered,
    room_key,
)
from agent_hub.scheduler.diskroom import CHILD_VM_MIB, footprint_mib, new_vms_mib
from agent_hub.sessions.taskstate import TaskRow
from agent_hub.usage import binding

Connection = psycopg.Connection[Any]
CHILD_MIB = CHILD_VM_MIB
"""The RAM of a new session VM where its size is not known (8 GiB, ADR-075 addendum 5)."""


BOOKED_SQL = (
    "SELECT q.device_id::text, w.session_vm_cpus, d.vm_class, (d.capacity->>'vm_memory_budget_mib')::bigint, q.children"
    " FROM (SELECT c.device_id, c.wg_id, count(*) AS children FROM hub.session c"
    " LEFT JOIN hub.device_presence p ON p.device_id = c.device_id"
    " LEFT JOIN hub.session_combination sc ON sc.session_id = c.id"
    " LEFT JOIN hub.task_combination tc ON tc.task_id = c.task_id"
    " WHERE c.device_id = ANY(%s::uuid[]) AND c.parent_session_id IS NOT NULL AND c.join_vm_id IS NULL"
    " AND c.state NOT IN ('stopping', 'stopped', 'failed') AND NOT EXISTS (SELECT 1 FROM hub.session_transition t"
    " WHERE t.session_id = c.id AND t.state = 'vm_ready' AND p.last_heartbeat_at > t.received_at)"
    f" GROUP BY c.device_id, c.wg_id, coalesce(sc.agent_program, tc.agent_program, '{CLAUDE_CODE}')) q"
    " JOIN hub.wg w ON w.id = q.wg_id JOIN hub.device d ON d.id = q.device_id"
)
"""Per device, workgroup and program the children `booked_many` counts, with the size of their session VM there."""


def booked_mib(connection: Connection, device_id: UUID | str) -> int:
    """`booked_many` of one device."""
    return booked_many(connection, [str(device_id)]).get(str(device_id), 0)


def booked_many(connection: Connection, device_ids: list[str]) -> dict[str, int]:
    """The RAM booked on each device by children placed there that need a new session VM (module docstring), while its
    capacity does not show that VM yet; a device without one is absent. A child that joins a running VM
    (`hub.session.join_vm_id`) books nothing: its VM is in the device's free RAM already (ADR-3028). Of the others the
    ones of one workgroup and program share the VMs they wait for (`diskroom.new_vms_mib`). Each counts until the device
    reported its VM (`vm_ready`) and then a capacity report (a heartbeat, `device_presence.last_heartbeat_at`) newer
    than that - before, the device's free RAM is the one without the child's VM -, wherever its parent runs. One
    statement for all devices (`agent_hub.capacity.room.booked_many`)."""
    if not device_ids:
        return {}
    found: dict[str, int] = {}
    for device, cpus, vm_class, budget, children in connection.execute(BOOKED_SQL, (device_ids,)).fetchall():
        found[device] = found.get(device, 0) + new_vms_mib(int(children), int(cpus), vm_class, budget)
    return found


def rehearse(connection: Connection, unknown: UUID, now: datetime) -> None:
    """The reads of `device_for` planned ahead for a task, workgroup and device nobody has
    (`agent_hub.operations.rehearsal`)."""
    from agent_hub.agents import orchestrator  # noqa: PLC0415 - as in `agent_hub.scheduler.load.preference`

    devices = [str(unknown)]
    _bound_row(connection, TaskRow(unknown, unknown, unknown, unknown, "idle", None))
    load.candidates(connection, unknown, now, DEFAULT_DEVICE_ONLINE_SECONDS, reserved_now=False)
    health.failures(connection, now, devices)
    orchestrator.parked_device(connection, unknown, unknown, now)
    occupancy.counts(connection, devices, locked=False)
    diskroom.reservations(connection, devices, now)
    capacity_room.booked_many(connection, devices, now)
    # what the child is created with right after it (`agent_hub.operations.children.create_child`, ADR-3028)
    sessionvms.program_of(connection, unknown)
    sessionvms.join(connection, unknown, unknown, CLAUDE_CODE, now)


def room(connection: Connection, item: Candidate, now: datetime) -> bool:
    """The eligible candidate's device has room for one more child beyond everything booked on it (module
    docstring); one candidate of `with_room`."""
    return bool(with_room(connection, [item], now))


def with_room(connection: Connection, items: list[Candidate], now: datetime) -> list[Candidate]:
    """The candidates of `items` whose device has room for one more child, in their order: where it joins a session VM
    of its program that runs or is on its way (`Fit.charged` false, ADR-3028) that VM's room is the whole question
    (`Candidate.fit`); where it needs a new VM the device's free RAM holds that VM (`footprint_mib`) beyond everything
    booked on it: the
    bookings of all of them in one read (`capacity_room.booked_many`: the same sum as `capacity_room.booked_mib`, with
    statements that grow neither with the number of candidates nor with the number of tasks a move books on them,
    ADR-1191), never one round of statements per candidate; none without a statement for no candidate."""
    if not items:
        return []
    booked = capacity_room.booked_many(connection, [item.device_id for item in items], now)
    return [
        item
        for item in items
        if not item.fit().charged
        or capacity_room.has_room(
            item, footprint_mib(item.session_memory_mib or CHILD_MIB), booked[str(item.device_id)]
        )
    ]


def _bound(connection: Connection, task: TaskRow) -> bool:
    """The child stays with its parent: a test workgroup (ADR-112, its VM is the task's) or a task that holds a
    dedicated Mac (a succeeded `mac.request` without a later succeeded `mac.release`, ADR-325: the Mac is steered by
    its parent's device)."""
    return any(_bound_facts(connection, task))


def one_vm(connection: Connection, task: TaskRow) -> bool:
    """Every session of the task shares its one VM (a test workgroup, ADR-112), which holds the sessions of one program
    (ADR-3028): a child of another program than the task's starts nowhere."""
    return bool(_bound_facts(connection, task)[0])


def _bound_facts(connection: Connection, task: TaskRow) -> tuple[Any, ...]:
    """The facts of `_bound_row`, read once per registration."""
    row = kept.once_registered(connection, ("placement.bound", task.id), lambda: _bound_row(connection, task))
    return cast(tuple[Any, ...], row)  # a SELECT without FROM always answers one row


def _inputs(
    connection: Connection, task: TaskRow, now: datetime, online_seconds: int, *, own: bool = False
) -> load.Inputs:
    """The scheduler's inputs for a child of the task, judged for its model (`load.for_model`), without their disk
    reservations: nothing before `load.refreshed` judges them, and it reads them after the placement lock (as
    `load.decide`). Read once per registration (`kept.once_registered`): a reviewer no device could ever start is
    placed again as an ordinary child, and only what `load.refreshed` and `with_room` read after the lock is read again
    for that second placement. `own`: for a child of its own program, whatever the task's (`load.inputs`); beside a task
    of the first program, which asks no device for a runtime, that is the same read."""
    own = own and load.runtime_of(connection, task.id) is not None
    return kept.once_registered(
        connection,
        ("placement.inputs", task.id, now, online_seconds, own),
        lambda: load.for_model(
            connection,
            load.inputs(
                connection,
                task.wg_id,
                now,
                online_seconds,
                owner=task.owner_id,
                task=task.id,
                reserved_now=False,
                own=own,
                child=True,
            ),
            load.task_model(connection, task.id),
        ),
    )


def _bound_row(connection: Connection, task: TaskRow) -> tuple[Any, ...] | None:
    """Whether the task's workgroup shares one VM per task, and whether the task holds a dedicated Mac (`_bound`)."""
    return connection.execute(
        "SELECT COALESCE((SELECT vm_per_task FROM hub.wg_vm_policy WHERE wg_id = %s), false),"
        " EXISTS (SELECT 1 FROM hub.operation r WHERE r.task_id = %s AND r.type = 'mac.request'"
        " AND r.state = 'succeeded' AND NOT EXISTS (SELECT 1 FROM hub.operation x WHERE x.task_id = r.task_id"
        " AND x.type = 'mac.release' AND x.state = 'succeeded' AND x.created_at >= r.created_at))",
        (task.wg_id, task.id),
    ).fetchone()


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
    `agent_hub.device.runner_version`): no child starts there; whether `device_for` then names another device, a
    waiting decision (`Waits`) or None is the decision of the switch `child_anywhere` (module docstring)."""
    return runner_version.device_below(connection, device)


def parent_starts(
    connection: Connection,
    task: TaskRow,
    parent_device: UUID,
    *,
    runtime: str | None,
    needs: str | None,
    own: bool,
    devices: Collection[str] | None = None,
) -> bool:
    """Whether the parent's runner can start the child itself, on the child's program (module docstring, "The child's
    program"). It starts a child it keeps from the registration answer, before any device state lists it: that answer
    names the program only to a device that announced `child.program`, and without a name the runner starts the first
    program. A child of its own program (`own`), a reviewer of either program or a subagent the hub chose the program
    for, also needs what any device of its program needs (`runtime`, `needs`), and never starts in a test workgroup
    (`one_vm`); the task's own program runs on the parent's device already. No child starts on a device that is none of
    its `devices`: a reviewer that runs its task's program (`review_child.Kept`) stays with its parent only where that
    device opens one of its accesses."""
    if devices is not None and str(parent_device) not in devices:
        return False
    if own:
        if one_vm(connection, task):
            return False
        asked = [item for item in (runtime, needs) if item is not None]
    else:
        asked = []
        runtime = load.runtime_of(connection, task.id)
    if runtime is not None:
        asked.append(CHILD_PROGRAM)
    return all(announced(connection, parent_device, feature) for feature in asked)


def waits_beside(
    connection: Connection,
    parent_device: UUID,
    *,
    runtime: str | None,
    needs: str | None,
    devices: Collection[str] | None,
) -> bool:
    """Whether a child that waits could ever start on its parent's own device: its runner takes a child placed later
    (`subagent.beside`, ADR-2928) and, for a child of its own program, runs that program (`runtime`), announced what
    its access `needs` and is one of the `devices` that open it (`device_for`; None: no condition). It starts the child
    from its entry of the device state, which names the program, so `child.program` is not asked. The question
    `other_mover` answers for the other devices."""
    if devices is not None and str(parent_device) not in devices:
        return False
    asked = [item for item in (SUBAGENT_BESIDE, runtime, needs) if item is not None]
    return all(announced(connection, parent_device, feature) for feature in asked)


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
    needs: str | None = None,
    own: bool = False,
    devices: Collection[str] | None = None,
) -> UUID | Waits | None:
    """The device of the child of the locked task whose parent runs on `parent_device` (module docstring); `Waits`
    when no usable eligible device has room for it now (it waits without a device, or - `routable` False - the request
    is denied); None whenever the parent's device does not run the task's chosen model (`outdated_parent`), for a child
    that takes the subagent setting (`setting`) has not announced `model.access_order` (`outdated_for_setting`), or
    holds a bound child below the minimum runner version or of its own program: the request is refused.
    `own`: the child runs a program of its own: a reviewer of either program beside a task of the other one (ADR-1882,
    `agent_hub.agents.review_child`), or a subagent whose program the hub chose (`agent_hub.agents.choice.for_child`).
    Its runtime is `runtime` (None: the first program). The task's program is asked of no device, and the parent's
    device is a candidate like any other while its runner starts the child on that program (`parent_starts`).
    With no candidate that runs it the answer is None; with candidates that run it but none usable with room now the
    answer is `Waits`, `routable` while a device could ever start it (`other_mover`, `waits_beside`), and a reviewer
    waits as any child. The registration takes the reviewer's fallback only where no device could (`startable`,
    `agent_hub.operations.register._review_fallback`).
    `needs`: a feature the child's access needs of its device besides that runtime (`combinations.Combination.needs`: a
    reviewer whose only usable subscription is a further record of its organization); only such a device is a candidate.
    `devices`, also for a reviewer that runs its task's program (`review_child.Kept`, without `runtime` and `own`):
    those that open one of the child's accesses (`combinations.Combination.devices`: by the key of the
    record's owner, that feature and, for one of the operator's pool alone, a platform device), and for a program the
    hub chose (`agent_hub.agents.choice.for_child`) those the access that won can be used on; no other one, the parent's
    included, is a candidate, however empty it is, since the access decision would refuse the record there. None: no
    condition.
    That is `_by_order` while the switch `child_anywhere` is on; off, the decision is `_beside_parent`'s, never `Waits`
    (module docstring)."""
    decide = _by_order if load.child_anywhere() else _beside_parent
    return decide(
        connection,
        task,
        parent_device,
        now,
        online_seconds,
        setting=setting,
        runtime=runtime,
        needs=needs,
        own=own,
        devices=devices,
    )


def _by_order(
    connection: Connection,
    task: TaskRow,
    parent_device: UUID,
    now: datetime,
    online_seconds: int,
    *,
    setting: bool,
    runtime: str | None,
    needs: str | None,
    own: bool = False,
    devices: Collection[str] | None = None,
) -> UUID | Waits | None:
    """`device_for` while the switch `child_anywhere` is on (module docstring, rule E-92)."""
    outdated = outdated_parent(connection, task, parent_device)
    if outdated or (setting and outdated_for_setting(connection, parent_device)):
        return None
    # KONZEPT E-89: a parent device below the minimum runner version takes no child (it is no eligible candidate)
    old = below_minimum(connection, parent_device)
    # the parent's device only while its runner starts the child on the child's program (`parent_starts`); another
    # device starts it from its entry of the device state, which names its program and model
    parent_runs = parent_starts(connection, task, parent_device, runtime=runtime, needs=needs, own=own, devices=devices)
    if _bound(connection, task):
        # a child in its task's one shared VM, or of a task whose dedicated Mac the parent's device steers: no
        # independent VM placed by load (module docstring, ADR-1774 gap V5 (b), open); refused below the minimum
        # runner version and for a child whose program the parent's runner does not start (above)
        return None if old or not parent_runs else parent_device
    # an older parent's runner refuses `child_elsewhere` (ADR-1284 decision 6): only its own device is usable for it
    moving = announced(connection, parent_device, CAPACITY_MOVE)
    if not moving and not parent_runs:
        return None  # its only usable device is the parent's, whose runner does not start the child's program
    # only devices that run the task's program (ADR-1027) and, for a child of its own program, that program's runtime
    # (`load.with_runtime`, ADR-1882); the parent's device is a candidate only while its runner starts that program
    found = _inputs(connection, task, now, online_seconds, own=own)
    candidates = _for_setting(connection, found.candidates) if setting else found.candidates
    candidates = load.with_runtime(connection, candidates, runtime)  # the child's own program (ADR-1882)
    if needs is not None:  # and what its access needs of the device (ADR-1882, `Combination.needs`)
        candidates = load.with_runtime(connection, candidates, needs)
    candidates = load.among(candidates, devices)  # and only those that open one of its accesses
    if not parent_runs:
        candidates = [item for item in candidates if item.device_id != str(parent_device)]
    if (own or devices is not None) and not candidates:
        return None  # no device of the workgroup runs the child on its access: refused as ADR-1882 refuses it
    # ADR-1452: the occupancy of now and the decision's round, under the placement lock (the registration holds the
    # audit lock before it already)
    candidates = load.refreshed(connection, candidates)
    eligible = order(candidates, now)
    ordered = usable(connection, eligible, parent_device, moving=moving)
    # the first usable candidate with room, in the one order (rule E-92: the parent's device is judged like any other);
    # the bookings of every usable candidate in one read (`with_room`, ADR-1191)
    chosen = next(iter(with_room(connection, ordered, now)), None)
    if chosen is not None:
        return UUID(chosen.device_id)
    # no usable eligible device with room: never a full or ineligible device, and never the parent's for want of one.
    # The child waits only where a device could ever start it: another device of the workgroup that takes a remote
    # child, runs the program the task is pinned to and the child's own one (ADR-1882) and that the scheduler could ever
    # take for it (`other_mover`), or the parent's own device by the same conditions, once its runner takes a child
    # placed later (`waits_beside`, ADR-2928); and only below the bounds of the hub settings on waiting children
    # (`waiting_full`, `Waits.full`). Else it is denied, or a reviewer of its own program that no device could ever
    # start falls back (`startable`); a child whose program the hub chose never waits for it
    # (`agent_hub.operations.register._place_chosen`)
    could = moving and (
        waits_beside(connection, parent_device, runtime=runtime, needs=needs, devices=devices)
        or other_mover(
            connection,
            task.wg_id,
            parent_device,
            None if own else task.id,
            runtime=runtime,
            needs=needs,
            devices=devices,
        )
    )
    full = waiting_full(connection, task.id, parent_device) if could else None
    reason = waiting_reason(candidates, eligible, ordered, now)
    return Waits(reason, routable=could and full is None, full=full)


def startable(found: UUID | Waits | None) -> bool:
    """Whether a device of the workgroup starts the child `device_for` answered `found` for, now or once it can: a
    device, or a wait that some device could end (`Waits.routable`, also one only a bound on waiting children refuses,
    `Waits.full`). False means no device could ever run it: only then a reviewer of its own program runs on its
    fallback model (`agent_hub.operations.register._review_fallback`, reason `no_device`)."""
    if isinstance(found, Waits):
        return found.routable or found.full is not None
    return found is not None


def other_mover(
    connection: Connection,
    wg_id: UUID,
    parent_device: UUID,
    task_id: UUID | None = None,
    *,
    runtime: str | None = None,
    needs: str | None = None,
    devices: Collection[str] | None = None,
) -> bool:
    """Whether a child that waits could ever be placed on another device than its parent's (`Waits.routable`; the
    parent's own: `waits_beside`): one of the workgroup that
    announced `capacity.move` and that the scheduler's conditions on a candidate that do not depend on the moment let
    through (`agent_hub.scheduler.load.other_structural`: active, assigned, an active member of the organization, not
    named by a central certificate, not self-joined without platform access, of a class that offers the workgroup's
    session VM size) and that runs the program the task `task_id` is pinned to (`agent_hub.scheduler.load.runtime_of`,
    the announcement `load.with_runtime` asks; none for a task without a pin) and, for a child of its own program,
    that program's `runtime`, what its access `needs` and one of its `devices` (`device_for`) - online or not, closed
    for new sessions or not, fresh or not, with room or not: the sweep places the child once it can. With none (a
    workgroup of one device, no other current runner, only devices the sweep's candidates never hold, such as an M5 for
    a session VM of 12 cores, or only devices the sweep removes for the program) the child would wait for good while its
    parent's `subagent.request` waits for it, so the request is denied instead (Review 2 of #1845, and of #2046 at
    99402563 and at 76f27565), or a reviewer of its own program falls back (`startable`)."""
    asked = (CAPACITY_MOVE, load.runtime_of(connection, task_id), runtime, needs)
    features = [item for item in asked if item is not None]
    return load.other_structural(connection, wg_id, parent_device, features, devices)


LIVE_OF_TASK_SQL = (
    "SELECT count(*) FROM (SELECT 1 FROM hub.session s WHERE s.task_id = %s"
    # the literals of the index predicate, never parameters: a generic plan matches the partial index only so
    " AND s.state NOT IN ('stopped', 'failed') LIMIT %s) w"
)
"""The sessions of a task that have not ended, counted up to a limit (`task_full`): the partial index
`session_task_live` (hub migration `20261224093000_session_task_live`, which `agent_hub.capacity.room.need_many` reads
as well) holds exactly them, keyed by the task, so the scan reads the task's own entries and stops at the limit - at
most the hub setting `AGENT_HUB_SUBAGENT_MAX_TASK_LIVE` of entries, itself at most
`agent_hub.config.MAX_SUBAGENT_TASK_LIVE`, never an ended session or a session of another task or device (ADR-1191)."""


def task_full(connection: Connection, task_id: UUID, limit: int) -> bool:
    """The task holds `limit` sessions that have not ended already (one statement, `LIVE_OF_TASK_SQL`): a first child
    of it waits for a device only below the hub setting `AGENT_HUB_SUBAGENT_MAX_TASK_LIVE` (`binding.task_live_max`;
    why a bound per task, `agent_hub.config.DEFAULT_SUBAGENT_MAX_TASK_LIVE`). The registration holds the task's row
    (`agent_hub.sessions.taskstate.lock_task`), so two requests of the task never both see the last place, and the
    count reads the task's own sessions alone, whatever other tasks and devices hold; it counts every session of the
    task that has not ended (its main session, its running and its waiting children alike), stopped at `limit`."""
    row = connection.execute(LIVE_OF_TASK_SQL, (task_id, limit)).fetchone()
    return int(cast(tuple[int], row)[0]) >= limit


WAITING_OF_DEVICE_SQL = (
    "SELECT count(*) FROM (SELECT 1 FROM hub.session s WHERE s.parent_device_id = %s"
    # the literals of the index predicate, never parameters: a generic plan matches the partial index only so
    " AND s.device_id IS NULL AND s.state = 'requested' AND s.parent_session_id IS NOT NULL AND s.retry_of IS NULL"
    " LIMIT %s) w"
)
"""The first children of the sessions of one device that wait without a device, counted up to a limit
(`device_full`): the partial index `session_waiting_parent_device` (hub migration
`20261224093004_session_waiting_parent_device`) holds exactly the first children that wait without a device, keyed by
the device their parent ran on when they were created (`hub.session.parent_device_id`, hub migration
`20261224093003_session_parent_device`; a session's device never changes once it is set, so that is its parent's device
for as long as the child waits), so the scan reads that device's own entries and stops at the limit - at most the hub
setting `AGENT_HUB_SUBAGENT_MAX_DEVICE_WAITING` of entries, itself at most
`agent_hub.config.MAX_SUBAGENT_DEVICE_WAITING`, never a child placed, ended or of another device (ADR-1191)."""


def device_full(connection: Connection, parent_device: UUID, limit: int) -> bool:
    """`limit` first children of the sessions of `parent_device` wait without a device already (one statement,
    `WAITING_OF_DEVICE_SQL`): those are the waiting children the device state of that device lists (`remote_children`,
    `agent_hub.operations.remote.listing`), so this bound - `AGENT_HUB_SUBAGENT_MAX_DEVICE_WAITING`
    (`binding.device_waiting_max`) - bounds them across the device's tasks, which the bound per task does not (the
    arithmetic: `agent_hub.config.MAX_SUBAGENT_DEVICE_WAITING`). Two registrations never both take the last place: the
    registration holds the global audit lock from before this count until its transaction, which writes the child,
    commits (`agent_hub.operations.register`), and only a registration creates a first child that waits."""
    row = connection.execute(WAITING_OF_DEVICE_SQL, (parent_device, limit)).fetchone()
    return int(cast(tuple[int], row)[0]) >= limit


TASK_LIVE = "AGENT_HUB_SUBAGENT_MAX_TASK_LIVE"
DEVICE_WAITING = "AGENT_HUB_SUBAGENT_MAX_DEVICE_WAITING"


def waiting_full(connection: Connection, task_id: UUID, parent_device: UUID) -> str | None:
    """The hub setting whose bound a new waiting first child of the task on `parent_device` would pass (`Waits.full`):
    `TASK_LIVE` when the task holds as many sessions that have not ended as it allows (`task_full`), else
    `DEVICE_WAITING` when as many first children of the device's sessions wait already (`device_full`); None below
    both. At most two statements, each stopped at its bound."""
    if task_full(connection, task_id, binding.task_live_max()):
        return TASK_LIVE
    if device_full(connection, parent_device, binding.device_waiting_max()):
        return DEVICE_WAITING
    return None


@dataclass(frozen=True)
class Waits:
    """No usable eligible device has room for the child now (module docstring, "No room"): with `routable` the child is
    created without a device and waits, listed to its parent's device with `reason`, until the sweep places it
    (`agent_hub.scheduler.reschedule`, `agent_hub.sessions.child_retry.waiting_candidates`) or ends it after
    `agent_hub.sessions.child_retry.OVERDUE`; without (the parent's runner has not announced `capacity.move` and cannot
    follow a child elsewhere, no other device of the workgroup the scheduler could ever take for the task announced it,
    `other_mover`, or `full`) the registration denies the request
    (`agent_hub.operations.register.CHILD_CAPACITY_REFUSAL`, for `full` `TASK_LIVE_REFUSAL` or
    `DEVICE_WAITING_REFUSAL`); a child of its own program (ADR-1882) that no device could ever start takes its fallback
    instead (`startable`, `agent_hub.operations.register._review_fallback`)."""

    reason: str
    """Why it waits, in the scheduler's typed reasons (03-api.md section 4.6.2): `capacity_exhausted` while usable
    devices are eligible but none has room, `device_outdated` while the eligible ones cannot take a remote child, else
    the reason of the scheduler's own decision over the candidates (`device_offline`, `load_unknown`,
    `credit_exhausted`, `keys_pending`, `device_outdated`, `capacity_exhausted`)."""
    routable: bool
    full: str | None = None
    """The child could wait, but a bound of the hub settings on waiting children is reached (`waiting_full`): the
    setting, `TASK_LIVE` (`task_full`) or `DEVICE_WAITING` (`device_full`); not `routable`, denied `limit_exceeded`."""


def waiting_reason(
    candidates: list[Candidate], eligible: list[Candidate], ordered: list[Candidate], now: datetime
) -> str:
    """The `reason` of `Waits` (its docstring): no new judgement, the scheduler's own words."""
    if ordered:
        return CAPACITY_EXHAUSTED
    if eligible:
        return DEVICE_OUTDATED
    # nothing eligible: the scheduler's decision over the same candidates is a `NoPlacement` with its reason
    return cast(NoPlacement, choose(candidates, now=now)).reason


def order(candidates: list[Candidate], now: datetime) -> list[Candidate]:
    """The eligible candidates of a child in the one order of every candidate (module docstring, `_first`), then the
    scheduler's order among equals (`agent_hub.capacity.room.eligible`: the smallest occupancy once it takes the child,
    the lowest load score, the turn of the round, ADR-1452); the sort is stable. Nothing in it names the parent's device
    (rule E-92)."""
    return [item for item, _fit in sorted(capacity_room.eligible(candidates, now), key=_first)]


def _first(pair: tuple[Candidate, Fit]) -> tuple[bool, int, tuple[int, int, int]]:
    """What orders a child's eligible candidates before the scheduler's own order: a device whose runner is delayed
    after every other one (`core.delayed`), as in `core.order`, then the ones with a session VM of its program to join
    (`Fit.reuse`, ADR-3028), then the least strained first (`room_key`, ADR-1284)."""
    return delayed(pair[0]), pair[1].reuse, room_key(*pair)


def usable(connection: Connection, ordered: list[Candidate], parent_device: UUID, *, moving: bool) -> list[Candidate]:
    """The ordered candidates that may take the child, in their order: the parent's device, and another device only
    when both runners take a remote child (`capacity.move`, ADR-1284 decision 6: `moving` is the parent's). Protocol
    compatibility only: it orders nothing and prefers nothing."""
    own = str(parent_device)
    if not moving:
        return [item for item in ordered if item.device_id == own]
    others = [item.device_id for item in ordered if item.device_id != own]
    older = set(outdated_devices(connection, others, CAPACITY_MOVE))
    return [item for item in ordered if item.device_id == own or item.device_id not in older]


def _beside_parent(
    connection: Connection,
    task: TaskRow,
    parent_device: UUID,
    now: datetime,
    online_seconds: int,
    *,
    setting: bool,
    runtime: str | None,
    needs: str | None,
    own: bool = False,
    devices: Collection[str] | None = None,
) -> UUID | None:
    """`device_for` while the switch `child_anywhere` is off: the decision before ML-17, unchanged, with the bookings of
    every eligible candidate read at once (`with_room`) instead of once per candidate.

    The decision - when the parent's device keeps the child, when another device takes it and when the request is
    refused (None) - is stated once, in the module docstring's section "The switch" and in
    `docs/platform/spec/03-api.md` section 4.6.2; this docstring does not restate it.

    `setting`: the child takes the subagent setting (`outdated_for_setting` applies). `own`: the child runs a program of
    its own, whose runtime is `runtime` (`device_for`)."""
    if outdated_parent(connection, task, parent_device):
        return None
    if setting and outdated_for_setting(connection, parent_device):
        return None
    # KONZEPT E-89: a parent device below the minimum runner version takes no child, also not as a fallback
    old = below_minimum(connection, parent_device)
    # the parent's device only while its runner starts the child on the child's program (`parent_starts`); another
    # device starts it from its entry of the device state, which names its program and model
    parent_runs = parent_starts(connection, task, parent_device, runtime=runtime, needs=needs, own=own, devices=devices)
    if _bound(connection, task) or not announced(connection, parent_device, CAPACITY_MOVE):
        # an older parent's runner refuses `child_elsewhere` (ADR-1284 decision 6): the child stays with its parent,
        # or, on a parent below the minimum runner version or whose runner does not start its program, is refused
        return None if old or not parent_runs else parent_device
    # only devices that run the task's program (ADR-1027) and, for a child of its own program, that program's runtime
    # (`load.with_runtime`, ADR-1882); the parent's device is a candidate only while its runner starts that program
    found = _inputs(connection, task, now, online_seconds, own=own)
    candidates = _for_setting(connection, found.candidates) if setting else found.candidates
    candidates = load.with_runtime(connection, candidates, runtime)  # the child's own program (ADR-1882)
    if needs is not None:  # and what its access needs of the device (ADR-1882, `Combination.needs`)
        candidates = load.with_runtime(connection, candidates, needs)
    candidates = load.among(candidates, devices)  # and only those that open one of its accesses
    if not parent_runs:
        candidates = [item for item in candidates if item.device_id != str(parent_device)]
    # ADR-1452: the occupancy of now, under the placement lock (the registration holds the audit lock already)
    candidates = load.refreshed(connection, candidates)
    # a VM to join first, then the least strained (`_first`), the scheduler's order among equals - the smallest
    # occupancy once it takes the child (ADR-1452) - (the sort is stable)
    judged = sorted(capacity_room.eligible(candidates, now), key=_first)
    weights = occupancy.weights({item.device_id: item.cores for item, _fit in judged})
    # ML-22: among equal occupancies the freer device, while every eligible one has a free figure (`core.free_ordered`)
    by_free = free_ordered(item for item, _fit in judged)
    kept = str(parent_device)
    # the bookings of every eligible candidate in one read (`with_room`, ADR-1191), then the decision of before ML-17
    roomy = {item.device_id for item in with_room(connection, [item for item, _fit in judged], now)}
    parent = next(((item, fit) for item, fit in judged if item.device_id == kept and item.device_id in roomy), None)
    # a child elsewhere only on a device whose runner takes a remote child (`capacity.move`)
    older = set(outdated_devices(connection, [item.device_id for item, _fit in judged], CAPACITY_MOVE))
    other = next(
        (
            (item, fit)
            for item, fit in judged
            if item.device_id != kept and item.device_id not in older and item.device_id in roomy
        ),
        None,
    )
    # a strained parent's device keeps the child only while the child joins a session VM there (ADR-3028), or while the
    # best other device is delayed and it is not
    spared = other is not None and delayed(other[0]) and parent is not None and not delayed(parent[0])
    if parent is not None and parent[1].charged and room_key(*parent) != NOT_STRAINED and not spared:
        parent = None
    if parent is not None and (
        other is None or balance_key(parent, weights, by_free=by_free) <= balance_key(other, weights, by_free=by_free)
    ):
        return parent_device  # the parent's device is as little occupied as any other: the child stays with it
    if other is not None:
        return UUID(other[0].device_id)
    return None if old or not parent_runs else parent_device


def balance_key(
    pair: tuple[Candidate, Fit], weights: Mapping[str, int], *, by_free: bool = False
) -> tuple[tuple[bool, int, tuple[int, int, int]], Fraction, int]:
    """Whether the device's runner is delayed, what the child uses there and how strained the device is for it
    (`_first`), its occupancy once it takes the child (ADR-1452, `occupancy.after`) and, when the decision orders by the
    free figure (`by_free`, `core.free_ordered`, ADR-2020 D-2020-15, ML-22), that figure, the freer first. The parent's
    device keeps the child unless its runner alone is delayed, only another device has a VM to join, or another one is
    less strained, less occupied or, at equal occupancy, freer. Without `by_free` the last place is 0 for every device,
    so the parent keeps the child at equal occupancy, as before."""
    item, _fit = pair
    free = free_key(item, 0, by_free=by_free)
    return _first(pair), occupancy.after(item.occupancy, weights.get(item.device_id, 1)), free
