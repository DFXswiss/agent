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
  judges them (`agent_hub.capacity.room.eligible`: online, at or above the minimum runner version, with the keys of
  the workgroup's scope and the owner's credential key, paid, with a fresh load score and a free place), in one order
  for every candidate (`order`): the least strained first (`agent_hub.scheduler.core.room_key`, ADR-1284: VMs wait in
  its queue, or it has no free VM slot and no ready pool VM), then the scheduler's order among equals (the smallest
  occupancy once it takes the child, then the lowest load score - or, while the switch `placement_free_figure` is on
  and every eligible device has a free figure, that figure, the freer first, ADR-2020 D-2020-15, ML-22 - then the turn
  of the decision's round, ADR-1452);
- the child goes to the first candidate in that order that may take it (`usable`: the parent's device, or another
  device when both runners announced `capacity.move`, below) and has **room** for it - which says that it is not
  **short** either: a short device's capacity warning is on (`agent_hub.capacity.room.is_short`), and a device whose
  warning is on has no room;
- **No room**: with no usable eligible candidate that has room - all full, none eligible at all, or none that may take
  a remote child - no device is named (`Waits`, with the scheduler's typed reason): never a full or ineligible device,
  and never the parent's device for want of another. When the parent's runner announced `capacity.move` and another
  device of the workgroup did as well that the scheduler's conditions on a candidate that do not depend on the moment
  let through and that runs the program the task is pinned to (`other_mover`,
  `agent_hub.scheduler.load.other_structural`: one that could ever start the child), and while the parent's task has
  fewer than `TASK_LIVE_MAX` sessions that have not ended (`task_full`), it is created without a device, the
  registration answers `child_elsewhere` (its device is not its parent's), the parent's device lists it `requested`
  (with `reason` to a runner of `subagent.retry`, `agent_hub.operations.remote.listing`) and the sweep places it on
  the first fitting device once one has room (`agent_hub.scheduler.reschedule`,
  `agent_hub.sessions.child_retry.waiting_candidates`), or ends it `stopped` once it waited longer than
  `agent_hub.sessions.child_retry.OVERDUE` (`agent_hub.scheduler.reschedule.end_leftovers`). Otherwise - that runner
  cannot follow a child elsewhere, no device but the parent's could ever take it, or the parent's task has
  `TASK_LIVE_MAX` sessions that have not ended already - the request is denied with `workvm_unavailable`
  (`agent_hub.operations.register.CHILD_CAPACITY_REFUSAL`), so a parent never waits for a child that cannot start.
  A child of its own program never waits (ADR-1882: `other_mover` does not ask whether another device runs that
  program): with no device of that program with room now, the registration takes the reviewer's fallback model
  (`agent_hub.operations.register._review_fallback`, reason `no_device`).

**The parent's location is no condition** (rule E-92, ADR-1774 section 1 point 3, gap V5): the parent's device is one
candidate among the others, judged and ordered like each of them, with no tie-break, no check of its own and no
fallback: a child on one device with its parent and a child on another device follow the same order. What remains
tied to the parent's device is protocol or ownership, never the order:

- a child that shares its task's one VM (`_bound`, ADR-112: a second process in that VM, not an independent VM, never
  split) or of a task whose dedicated Mac its parent's device steers (ADR-325) stays with its parent;
- a parent whose runner has not announced `capacity.move` can take its child only on its own device, and only when
  the order finds that device eligible with room;
- a child placed later (`Waits` above, and the attempt after a refusal, `agent_hub.sessions.child_retry`) never goes
  to its parent's device: the parent's runner starts only a child it requested itself (`subagent_not_requested`), so
  that device is no candidate of a placement after the registration until a runner feature lets it start a child the
  hub placed there (ADR-1774 gap V5 (a), open).

**The switch `child_anywhere`** (ADR-2020 package ML-17, ADR-1774 gap V5, `agent_hub.scheduler.load.child_anywhere`):
everything above holds while the hub switch is on (`src/agent_hub/features.json` names where it is on). While it is
off, `device_for` takes the decision of before it (`_beside_parent`, its bookings read at once, below) and never
answers `Waits`:

- None first when the parent's device does not run the task's chosen model (`outdated_parent`) or, for the
  subagent setting, has not announced `model.access_order` (`outdated_for_setting`); a bound child (`_bound`) and a
  parent without `capacity.move` stay with the parent's device, except below the minimum runner version
  (`below_minimum`) or for a child of its own program (ADR-1882), both None;
- else the parent's device - never a candidate for a child of its own program - keeps the child while it is a
  candidate with room, not strained (`room_key`) and its `balance_key` (strain, occupancy once it takes the child, by
  ML-22 the free figure; a tie keeps it) is at most that of the first other candidate with room whose runner announced
  `capacity.move`, which takes it otherwise; with none the parent's device, also a full one, or None in both cases.

The sweep places a first child that waits without a device only while the switch is on
(`agent_hub.scheduler.reschedule`); off, no such child is created, and one left from a time the switch was on is
ended, never placed (`agent_hub.scheduler.reschedule.end_leftovers`).

**A child with its own program** (a review subagent of the second program, ADR-1882 decision 4, and its amendment
"the reviewer never starts on its parent's device" of 2026-12-21): never the parent's device - not in the order, not
for a bound task (test workgroup, dedicated Mac) or a parent without `capacity.move` - because the parent's runner
starts a kept child from the registration answer, which names no program. Only another candidate that announced the
program's runtime and `capacity.move`; without another candidate that runs it, and for a bound task or a parent
without `capacity.move`, `device_for` answers None; with one that runs it but none usable with room now it answers
`Waits` with `routable` False. In both cases the registration takes the reviewer's fallback model, or refuses it where
the parent's device cannot start the fallback (`agent_hub.operations.register._review_fallback`).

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

**Room** for a child (`room`, `agent_hub.capacity.room.has_room`): the device is eligible, its capacity warning is
off, and its free RAM (`Capacity.host_free_mib`, which already subtracts the work VMs waiting in its queue) covers
the child's size `CHILD_MIB` plus everything already **booked** on it (`agent_hub.capacity.room.booked_mib`, ADR-631
section 1): every child placed there that has not ended (`booked_mib`) - one kept with its parent as well as one whose
parent runs on another device -, until that device reported the child's VM and then a capacity report newer than that
(ADR-631 section 7.1: a start in flight is booked on its device) and the moves booked there (open release marks and
moved sessions without a VM). Every placement here, on or off the switch, reads the bookings of all its candidates at
once (`with_room`, `agent_hub.capacity.room.booked_many`), so its statements do not grow with the number of candidates
(ADR-1191).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from fractions import Fraction
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.capacity import room as capacity_room
from agent_hub.device import runner_version
from agent_hub.device.features import (
    CAPACITY_MOVE,
    MODEL_ACCESS_ORDER,
    TASK_MODEL,
    announced,
    outdated_devices,
)
from agent_hub.scheduler import load, occupancy
from agent_hub.scheduler.core import (
    CAPACITY_EXHAUSTED,
    DEVICE_OUTDATED,
    NOT_STRAINED,
    Candidate,
    Fit,
    NoPlacement,
    choose,
    free_key,
    free_ordered,
    room_key,
)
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
    docstring); one candidate of `with_room`."""
    return bool(with_room(connection, [item], now))


def with_room(connection: Connection, items: list[Candidate], now: datetime) -> list[Candidate]:
    """The candidates of `items` whose device has room for one more child beyond everything booked on it (`room`), in
    their order: the bookings of all of them in one read (`capacity_room.booked_many`: the same sum as
    `capacity_room.booked_mib`, with statements that grow neither with the number of candidates nor with the number of
    tasks a move books on them, ADR-1191), never one round of statements per candidate; none without a statement for
    no candidate."""
    if not items:
        return []
    booked = capacity_room.booked_many(connection, [item.device_id for item in items], now)
    return [item for item in items if capacity_room.has_room(item, CHILD_MIB, booked[str(item.device_id)])]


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
    `agent_hub.device.runner_version`): no child starts there; whether `device_for` then names another device, a
    waiting decision (`Waits`) or None is the decision of the switch `child_anywhere` (module docstring)."""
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
) -> UUID | Waits | None:
    """The device of the child of the locked task whose parent runs on `parent_device` (module docstring); `Waits`
    when no usable eligible device has room for it now (it waits without a device, or - `routable` False - the request
    is denied); None whenever the parent's device does not run the task's chosen model (`outdated_parent`), for a child
    that takes the subagent setting (`setting`) has not announced `model.access_order` (`outdated_for_setting`), or
    holds a bound child below the minimum runner version or of its own program: the request is refused.
    `runtime`: the child runs another program than its task (a review subagent of the second program, ADR-1882,
    `agent_hub.agents.review_child`) and goes only to another device that announced that program's runtime and takes a
    remote child (`capacity.move`), never to the parent's device (ADR-1882, amendment "the reviewer never starts on its
    parent's device" of 2026-12-21: the parent's runner would start it without its program); with no other candidate
    that runs it the answer is None, and such a child never waits without a device (`other_mover` asks only for another
    device of `capacity.move`, not for one that runs the child's program, so such a child could wait for a device that
    never starts it), so with candidates that run it but none usable with room the answer is `Waits` with `routable`
    False; the registration takes the reviewer's fallback for both (`agent_hub.operations.register._review_fallback`).
    That is `_by_order` while the switch `child_anywhere` is on; off, the decision is `_beside_parent`'s, never `Waits`
    (module docstring)."""
    decide = _by_order if load.child_anywhere() else _beside_parent
    return decide(connection, task, parent_device, now, online_seconds, setting=setting, runtime=runtime)


def _by_order(
    connection: Connection,
    task: TaskRow,
    parent_device: UUID,
    now: datetime,
    online_seconds: int,
    *,
    setting: bool,
    runtime: str | None,
) -> UUID | Waits | None:
    """`device_for` while the switch `child_anywhere` is on (module docstring, rule E-92)."""
    outdated = outdated_parent(connection, task, parent_device)
    if outdated or (setting and outdated_for_setting(connection, parent_device)):
        return None
    # KONZEPT E-89: a parent device below the minimum runner version takes no child (it is no eligible candidate)
    old = below_minimum(connection, parent_device)
    # a child of its own program never stays with its parent (ADR-1882, amendment "the reviewer never starts on its
    # parent's device" of 2026-12-21): the parent's runner starts a child it keeps before any device state lists it,
    # from the registration answer, which names no program - it would start the task's program on the child's model
    # and refuse it (`model_not_served`); another device starts the child from its entry of the device state, which
    # names its program and model
    parent_runs = runtime is None
    if _bound(connection, task):
        # a child in its task's one shared VM, or of a task whose dedicated Mac the parent's device steers: no
        # independent VM placed by load (module docstring, ADR-1774 gap V5 (b), open); refused below the minimum
        # runner version and for a child of its own program, which never stays with its parent (above)
        return None if old or not parent_runs else parent_device
    # an older parent's runner refuses `child_elsewhere` (ADR-1284 decision 6): only its own device is usable for it
    moving = announced(connection, parent_device, CAPACITY_MOVE)
    if not moving and not parent_runs:
        return None  # its only usable device is the parent's, which never takes a child of its own program (ADR-1882)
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
    if runtime is not None and not candidates:
        return None  # no other device of the workgroup runs the child's program: refused as ADR-1882 refuses it
    # ADR-1452: the occupancy of now and the decision's round (the registration holds the audit lock already, so the
    # lock costs nothing)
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
    # child, runs the program the task is pinned to and that the scheduler could ever take for it (`other_mover`; the
    # parent's own device never takes a child placed later, gap V5 (a)), only a child of its task's program
    # (`other_mover` does not ask whether that device runs a child's own program, ADR-1882), and only while the
    # parent's task has fewer than `TASK_LIVE_MAX` sessions that have not ended (`task_full`); else it is denied
    routable = (
        moving
        and runtime is None
        and other_mover(connection, task.wg_id, parent_device, task.id)
        and not task_full(connection, task.id)
    )
    return Waits(waiting_reason(candidates, eligible, ordered, now), routable=routable)


def other_mover(connection: Connection, wg_id: UUID, parent_device: UUID, task_id: UUID | None = None) -> bool:
    """Whether a child that waits could ever be placed (`Waits.routable`): another device of the workgroup that
    announced `capacity.move` and that the scheduler's conditions on a candidate that do not depend on the moment let
    through (`agent_hub.scheduler.load.other_structural`: active, assigned, an active member of the organization, not
    named by a central certificate, not self-joined without platform access, of a class that offers the workgroup's
    session VM size) and that runs the program the task `task_id` is pinned to (`agent_hub.scheduler.load.runtime_of`,
    the announcement `load.with_runtime` asks; none for a task without a pin) - online or not, fresh or not, with room
    or not: the sweep places the child once it can. With none (a workgroup of one device, no other current runner, only
    devices the sweep's candidates never hold, such as an M5 for a session VM of 12 cores, or only devices the sweep
    removes for the task's program) the child would wait for good while its parent's `subagent.request` waits for it,
    so the request is denied instead (Review 2 of #1845, and of #2046 at 99402563 and at 76f27565)."""
    runtime = load.runtime_of(connection, task_id)
    return load.other_structural(connection, wg_id, parent_device, CAPACITY_MOVE, runtime=runtime)


TASK_LIVE_MAX = 20
"""A first child waits without a device only while its task has fewer than this many sessions that have not ended
(rule E-92, the switch `child_anywhere` on); at the bound a further child that finds no device with room is denied as
without a device that could ever take it (`task_full`, `Waits.routable` False,
`agent_hub.operations.register.CHILD_CAPACITY_REFUSAL`), so at most `TASK_LIVE_MAX` - 1 first children of one task
wait at once.

The decision (Review 1 of #2046 at f128e74b, pass 23; the other texts refer here): the bound is the task's, never its
device's. The registration holds the task's row (`agent_hub.sessions.taskstate.lock_task`), so two requests of the task
never both see the last place, and the count reads the task's own sessions alone (`LIVE_OF_TASK_SQL`), whatever other
tasks and devices hold - a bound of a device's waiting children read the waiting children of every device. It counts
every session of the task that has not ended (its main session, its running and its waiting children alike), not
only the waiting ones: no index holds the waiting first children by task, the hub bounds no number of a task's
sessions (`agent_hub.config.DEFAULT_SUBAGENT_MAX_TOTAL` is 0, no limit), and a count of the waiting ones among the
task's sessions would read every session of the task that has not ended; a count of all of them stopped at the bound
reads at most `TASK_LIVE_MAX` entries without a new index. The figure, the bound of before on the waiting first
children of a device, is one for the owner's decision."""
LIVE_OF_TASK_SQL = (
    "SELECT count(*) FROM (SELECT 1 FROM hub.session s WHERE s.task_id = %s"
    # the literals of the index predicate, never parameters: a generic plan matches the partial index only so
    " AND s.state NOT IN ('stopped', 'failed') LIMIT %s) w"
)
"""The sessions of a task that have not ended, counted up to a limit (`task_full`): the partial index
`session_task_live` (hub migration `20261224093000_session_task_live`, which `agent_hub.capacity.room.need_many` reads
as well) holds exactly them, keyed by the task, so the scan reads the task's own entries and stops at the limit - at
most `TASK_LIVE_MAX` entries, never an ended session or a session of another task or device (ADR-1191)."""


def task_full(connection: Connection, task_id: UUID) -> bool:
    """The task holds `TASK_LIVE_MAX` sessions that have not ended already (one statement, `LIVE_OF_TASK_SQL`)."""
    row = connection.execute(LIVE_OF_TASK_SQL, (task_id, TASK_LIVE_MAX)).fetchone()
    return int(cast(tuple[int], row)[0]) >= TASK_LIVE_MAX


@dataclass(frozen=True)
class Waits:
    """No usable eligible device has room for the child now (module docstring, "No room"): with `routable` the child is
    created without a device and waits, listed to its parent's device with `reason`, until the sweep places it
    (`agent_hub.scheduler.reschedule`, `agent_hub.sessions.child_retry.waiting_candidates`) or ends it after
    `agent_hub.sessions.child_retry.OVERDUE`; without (the parent's runner has not announced `capacity.move` and cannot
    follow a child elsewhere, no other device of the workgroup the scheduler could ever take for the task announced it,
    `other_mover`, or the parent's task has `TASK_LIVE_MAX` sessions that have not ended already, `task_full`) the
    registration denies the request (`agent_hub.operations.register.CHILD_CAPACITY_REFUSAL`); a child of its own
    program (ADR-1882) is never routable and takes its fallback (`agent_hub.operations.register._review_fallback`)."""

    reason: str
    """Why it waits, in the scheduler's typed reasons (03-api.md section 4.6.2): `capacity_exhausted` while usable
    devices are eligible but none has room, `device_outdated` while the eligible ones cannot take a remote child, else
    the reason of the scheduler's own decision over the candidates (`device_offline`, `load_unknown`,
    `credit_exhausted`, `keys_pending`, `device_outdated`, `capacity_exhausted`)."""
    routable: bool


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
    """The eligible candidates of a child in the one order of every candidate (module docstring): the least strained
    first (`room_key`, ADR-1284), the scheduler's order among equals (`agent_hub.capacity.room.eligible`: the smallest
    occupancy once it takes the child, the lowest load score, the turn of the round, ADR-1452); the sort is stable.
    Nothing in it names the parent's device (rule E-92)."""
    return [item for item, _fit in sorted(capacity_room.eligible(candidates, now), key=lambda pair: room_key(*pair))]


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
) -> UUID | None:
    """`device_for` while the switch `child_anywhere` is off: the decision before ML-17, unchanged, with the bookings of
    every eligible candidate read at once (`with_room`) instead of once per candidate.

    The decision - when the parent's device keeps the child, when another device takes it and when the request is
    refused (None) - is stated once, in the module docstring's section "The switch" and in
    `docs/platform/spec/03-api.md` section 4.6.2; this docstring does not restate it.

    `setting`: the child takes the subagent setting (`outdated_for_setting` applies). `runtime`: the child runs another
    program than its task (a review subagent of the second program, ADR-1882, `agent_hub.agents.review_child`): only
    devices that announced that program's runtime and take a remote child (`capacity.move`) are its candidates, never
    the parent's device, whose runner would start it without its program (ADR-1882, amendment of 2026-12-21)."""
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
    # the bookings of every eligible candidate in one read (`with_room`, ADR-1191), then the decision of before ML-17
    roomy = {item.device_id for item in with_room(connection, [item for item, _fit in judged], now)}
    parent = next(
        (
            (item, fit)
            for item, fit in judged
            if item.device_id == own and room_key(item, fit) == NOT_STRAINED and item.device_id in roomy
        ),
        None,
    )
    # a child elsewhere only on a device whose runner takes a remote child (`capacity.move`)
    older = set(outdated_devices(connection, [item.device_id for item, _fit in judged], CAPACITY_MOVE))
    other = next(
        (
            (item, fit)
            for item, fit in judged
            if item.device_id != own and item.device_id not in older and item.device_id in roomy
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
