"""The scheduler's inputs from the database (03-api.md section 4.6.2, ADR-075).

Candidates are the devices assigned to the workgroup (`wg_device` without `unassigned_seq`: explicit assignments and
assignments through the organization) that are active members of its org and whose `device.state` is `active`; a
device is online while its `device_presence` row belongs to a connection that has not ended (`disconnected_at` NULL)
and its `last_heartbeat_at` is less than `AGENT_HUB_DEVICE_ONLINE_SECONDS` before the hub clock (the presence rule of
HUB-07, `agent_hub.stream.presence`; the row of an ended connection stays with the last contact time) and
neither a platform operator nor a production release closed it for new sessions (`device.placement_paused_at`, read
here on every placement; ADR-075 addenda 11 and 12: a closed device counts exactly as an offline one, also as a chosen
device). The workgroup's VMs on a
device come from `hub.vm` (rows reported by the runner; every state but `deleted`: `running`, `stopped`, any other
counts as `other`), each with its occupying sessions (`hub.session` with that `vm_id` in a state of `OCCUPYING`), the
programs of its sessions and whether it has room for one more (`agent_hub.scheduler.sessionvms`, ADR-3028);
the sessions of the workgroup placed on the
device without a VM yet are its *pending* sessions. A device assigned only through the organization (`org_device`, no
explicit assignment batch delivered its keys) needs the wraps of the workgroup's and the org's current keys for itself
(`key_wrap`) and, for a task, of its owner's current credential key (`with_owner`), else it counts with `keys`
False. No fixed number bounds the workgroup's VMs (ADR-075 addendum 2): the devices' free resources decide. A platform
device that joined the org by itself (ADR-471, `agent_hub.platformjoin.sql.self_joined`) is no candidate while the
org has no platform access: every verifier excludes it then (`PlatformState.excluded`). A device a central certificate
names (`hub.central_certificate`, rule E-62, ADR-538 section 1) is never a candidate: a central executor runs no session
VM. A device is a candidate only when its stored class (`agent_hub.vm_size.class_sql`, ADR-1085 D15) offers the
workgroup's session VM size, and a device without a class is none (`SIZE_ALLOWS`); while the switch `vm_classes` is on,
a device of class M5 is moreover a candidate only for a workgroup of the organization that owns it (`CLASS_ALLOWS`,
`class_allows`). Every
path that places work on a device - a session, a subagent, a move, a handed test run or CI check - takes its candidates
here.

Refusals for lack of capacity (KOR-14, ADR-049, ADR-819 section 5 point 7, ADR-2928; a session the device ended
`failed` with `capacity_exhausted`): a device that refused a session of any workgroup at or after its last heartbeat is
no candidate (`Candidate.refused`) until it reports again - the stored capacity is older than the refusal -, then it is
judged from its report like every other device. The same for every workgroup, so a refusal never makes two devices
differ by whose VM runs there (KONZEPT E-78). There is no last resort: when no other device is eligible the session
waits for the device's next report. A (re)connect writes the heartbeat time without a capacity report, so until the
first heartbeat after it a refusal within the online window before the connect counts. A heartbeat measured before the
refusal but received after it still clears the rule (the refusal limit bounds that race); a heartbeat with unchanged
capacity emits no capacity signal, so a waiting attempt is then placed by the 15 s sweep.

Occupancy (ADR-1452, KONZEPT E-71 as changed on 2026-12-16): every candidate carries its active and reserved work
units across every organization (`Candidate.occupancy`, `agent_hub.scheduler.occupancy.counts`, read after the
placement lock in the placing transaction by `refreshed`, right before each decision) and its reported CPU cores
(`Candidate.cores`), which the order balances.

Load (ADR-819): the device's newest stored load measurement (`hub.device.load_score`, `load_measured_at`, written by
`agent_hub.stream.presence.heartbeat` with every heartbeat that carries one) counts as `Candidate.load`; the placement
reads only the CPU use of that one measurement from the history. A device list serves it as `load` (`load_json`, with
the two figures of the newest history row, `LOAD_COLUMNS`): `fresh` is judged here, by the hub's clock, so no client
judges the age a second time. With it the device list serves the free figure the hub stored with the same measurement
(ADR-2020 D-2020-15: `free`, `free_binding`, `free_shares`), read from the stored columns and never computed in the
request. While the switch `placement_free_figure` is on, every placement reads the stored figure too
(`hub.device.free_milli`, ADR-2020 D-2020-15, package ML-22): the order takes it in the place of the score among devices
of equal occupancy. The room of a session is the same with and without the switch (ADR-2928); its CPU is read from the
history row of the same measurement (`Load.cpu_use_pct`, one probe of the primary key of `hub.device_load` per
candidate).

The minimum runner version (KONZEPT E-89, ADR-1299): every candidate carries whether its running runner is below the
version this hub release expects (`Candidate.below_minimum`, from `hub.device.runner_version`; a runner that named
none is below it, `agent_hub.device.runner_version`). Such a device stays a candidate, so the placement log names it
(`below_minimum_version`) and a task whose only online devices are below it waits `device_outdated`, but it is never
eligible: no path that takes its candidates here gives it work, and a session waiting for a device moves to one that
meets the minimum (`agent_hub.scheduler.reschedule`).

A chosen device (`Pin`, ADR-075 section 6, placed by a platform operator, rule E-78 point 6) is a preference among the
candidates while it is one (`Inputs.preferred`, `agent_hub.scheduler.core.choose`), never the only candidate; a chosen
VM that is no longer a live VM there counts as not chosen. Without a chosen device and while the switch `mac_booking` is
on (the switches a caller passes, else those the app bound, `bind`), the device that steers the workgroup's booked
dedicated Mac (ADR-1106, `agent_hub.macbooking.store.device_of_live`) is that preference, so the workgroup's sessions
start where every one of them can take the Mac. Before that, the device that keeps the state of the task's parked
hosted orchestrator is the preference (`preference`, ADR-940 section 7), so the next main session takes it over
without a new approval of the owner. Without any candidate the decision is
`no_device`, or `platform_access_required` when the org has no access to the operator's devices and no device of its
own.

Credit (KOR-31, ADR-062): while the org of the workgroup is exhausted (`agent_hub.billing.credit.exhausted`), its
platform devices are `Candidate.unpaid`.

The agent program of a task (ADR-1027, `agent_hub.agents.pinning`): a task pinned to a program that not every runner
runs (`agent_hub.agents.combinations.RUNTIME_FEATURES`) has as candidates only the devices that announced its runtime
(`device.features`, `with_runtime`), on every path that places one of its sessions - the first start, a follow-up, a
refusal attempt, the successor after a device failure, a move, a subagent elsewhere and the rescheduling of a waiting
session (`inputs`, `decide`, `elsewhere` with `task`, and `agent_hub.scheduler.reschedule`). When the workgroup has
candidates but none announces the runtime, the session waits with `combination_unavailable` (`no_runtime`, detail
`device_runtime` in the placement log) until a device that runs the program is there: it never runs on another
program. A window of the agent tool and the hosted orchestrator on the second program need besides the feature
`program.sessions` (`with_type`, `agent_hub.agents.session_types`). A task without a pin, and one pinned to the first
program, places as before; so does every task while the switch `multi_agent` is off (`runtime_of`).

The task's model (KONZEPT E-65, ADR-641 section 2 as amended 2026-12-12): for a task whose model is chosen
(`hub.task.model_id`, `task_model`) a device that has not announced `task.model` (`agent_hub.device.features`) counts
with `Candidate.runs_model` False (`with_model`): an older runner reads past `model_required` and would run the access
default. So the hub places, moves (`elsewhere`) and resumes such a task only on a device that runs its model, and the
task waits `device_outdated` while none does; one outdated device no longer holds back the choice of a model in the
whole organization.

A monitor's keys (ADR-940 section 2): for a task whose monitor may run and has a check, a device without a wrap of
every workgroup key epoch the sealed check and the newest sealed state name counts with `keys` False
(`with_monitor_keys`, `agent_hub.monitor.keys`) while a candidate the scheduler can choose holds them all (`usable`): a
device assigned later holds only the epochs from its assignment on and would end every run with `key_missing`
(monitor #1635 on 2026-12-18). Every decision of a session of a task (`decide` with `task`, `elsewhere`) applies it
after the runtime and model filters; the monitor's own placement (`agent_hub.monitorops.placement`) passes its task
too.

A canary task (ADR-1821 section 13, `agent_hub.scheduler.canary`): until it ended, every device counts as offline
for it except the one its operator command named, and that one, closed for the release, counts as online for this task
alone (`held`, in `inputs` and in `agent_hub.scheduler.reschedule`).
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub import vm_size
from agent_hub.agents import session_types
from agent_hub.agents.combinations import DEVICE_RUNTIME, RUNTIME_FEATURES, UNAVAILABLE
from agent_hub.billing import credit
from agent_hub.crypto.encoding import format_time
from agent_hub.db import kept as kept_reads
from agent_hub.db.arrays import uuid_array
from agent_hub.device import runner_version
from agent_hub.device.features import AGENT_CODEX, PROGRAM_SESSIONS, TASK_MODEL, outdated_devices
from agent_hub.features import (
    ADMIN_PRIVATE_ACCESSES,
    CHILD_ANYWHERE,
    MAC_BOOKING,
    MULTI_AGENT,
    PLACEMENT_FREE_FIGURE,
    VM_CLASSES,
    Switches,
)
from agent_hub.macbooking import store as mac_store
from agent_hub.monitor import keys as monitor_keys
from agent_hub.orgs.logs import platform_state
from agent_hub.platformjoin.sql import not_excluded
from agent_hub.scheduler import delivery, diskroom, health, occupancy, reach, sessionvms, settings
from agent_hub.scheduler.canary import with_canary
from agent_hub.scheduler.core import (
    FREE_CPU,
    FREE_DISK,
    FREE_FULL_MILLI,
    FREE_MEMORY,
    NO_DEVICE,
    PLATFORM_ACCESS_REQUIRED,
    Candidate,
    Capacity,
    Decision,
    Free,
    Load,
    NoPlacement,
    Placement,
    choose,
)

Connection = psycopg.Connection[Any]
_bound: dict[str, bool] = {
    "mac_booking": False,
    "vm_classes": False,
    "placement_free_figure": False,
    "child_anywhere": False,
}


def bind(switches: Switches) -> None:
    """Keep whether this hub process serves the booking of a dedicated Mac (ADR-1106): only then is the device of a
    workgroup's live booking the preference of `inputs`; whether it places by device class (`class_allows`,
    ADR-1085 D15); whether it places by the free figure (`free_placement`, ML-22); and whether a child is placed by the
    one order of every candidate (`child_anywhere`, ML-17). The app binds its switches when it is built
    (`agent_hub.app.create_app`); code that runs without an app places as a hub with all four off."""
    _bound["mac_booking"] = switches.enabled(MAC_BOOKING)
    _bound["vm_classes"] = switches.enabled(VM_CLASSES)
    _bound["placement_free_figure"] = switches.enabled(PLACEMENT_FREE_FIGURE)
    _bound["child_anywhere"] = switches.enabled(CHILD_ANYWHERE)


def free_placement() -> bool:
    """Whether the placement goes by the free figure (the switch `placement_free_figure`, ADR-2020 D-2020-15, ML-22):
    `candidates` then gives every device with a stored figure that figure (`Candidate.free_milli`), which only orders
    devices of equal occupancy. Off, every candidate is as before."""
    return _bound["placement_free_figure"]


def child_anywhere() -> bool:
    """Whether the child of a `subagent.request` is placed by the one order of every candidate, its parent's device
    judged like any other, and waits without a device when none has room (the switch `child_anywhere`, ADR-2020
    package ML-17, ADR-1774 gap V5, `agent_hub.operations.placement`). Off, the decision of before
    (`agent_hub.operations.placement._beside_parent`, `docs/platform/spec/03-api.md` section 4.6.2)."""
    return _bound["child_anywhere"]


OCCUPYING = occupancy.OCCUPYING
"""Session states that take a place on a VM (the runner's `ACTIVE_SESSION_STATES`; not `suspended`)."""
_PENDING_STATES = ", ".join(f"'{state}'" for state in OCCUPYING)
"""`OCCUPYING` as the SQL literal list of the partial index `session_device_pending` (migration
`20261218125813_admission_pending_and_release_marks`): written into `_rows` as literals, so the planner proves the
index's predicate; `test_the_pending_count_of_the_candidates_names_the_states_of_its_index`
(`tests/platform/hub/scheduler/test_symmetric.py`) keeps the two equal."""
_SOLD_CLASSES = ", ".join(f"'{name}'" for name, found in vm_size.CLASSES.items() if found.sold)
SIZE_ALLOWS = vm_size.offered_sql("d", "w.session_vm_cpus")
"""SQL over a device `d` and the workgroup `w` of the work, whatever the switch `vm_classes`: the stored class of the
device offers the size of the workgroup's session VM (`session_vm_cpus`: 12 cores only on M6, 16 only on M5); a device
without a class offers none and takes nothing (`agent_hub.vm_size.class_sql`). It moves no organization."""
CLASS_ALLOWS = (
    f"({vm_size.class_sql('d')} IN ({_SOLD_CLASSES}) OR (d.kind = 'org' AND d.owner_org = w.org_id)) AND {SIZE_ALLOWS}"
)
"""`SIZE_ALLOWS`, and while the switch `vm_classes` is on also the organization rule of the classes (ADR-1085 D15): a
device of a class sold (M6) takes every workgroup assigned to it; a device of a class that is not sold (M5) - the
operator's own workspace device - only a workgroup of the organization that owns it, so a workgroup of another
organization never gets an M5 VM, whatever is assigned; a platform device of such a class belongs to no organization
and takes none (fail closed). The assignments are never touched."""


RUN_CLASS_ALLOWS = f"({vm_size.class_sql('d')} IN ({_SOLD_CLASSES}) OR (d.kind = 'org' AND d.owner_org = w.org_id))"
"""The organization rule of the classes alone (ADR-1085 D15), for the targets of a placed test run (ADR-1776): its test
VM is sized in the target's own class (`agent_hub.runplace.store.eligible_targets`, `starts.run_classes`), so the size
of the workgroup's session VM (`SIZE_ALLOWS`) decides nothing for it (ADR-1774 section 1)."""


def class_allows(switches: Switches | None = None, *, run: bool = False) -> str:
    """The SQL condition of the device class of every placement (`CLASS_ALLOWS` while the switch `vm_classes` is on,
    else `SIZE_ALLOWS`); `switches` the hub's feature switches (absent: those the app bound, `bind`). Moving the other
    organizations off the devices of class M5 is the owner's step on the live hub; until the switch is on, an M5 device
    serves every workgroup assigned to it as before (ADR-1085 D12, D15). `run`: the targets of a placed test run, never
    judged by the session VM's size (`RUN_CLASS_ALLOWS` while the switch is on, else no condition)."""
    on = _bound["vm_classes"] if switches is None else switches.enabled(VM_CLASSES)
    if run:
        return RUN_CLASS_ALLOWS if on else "TRUE"
    return CLASS_ALLOWS if on else SIZE_ALLOWS


LOAD_COLUMNS = (
    "d.load_score, d.load_measured_at, d.free_milli, d.free_binding,"
    " (SELECT ARRAY[l.cpu_use_pct, l.memory_use_pct, l.free_cpu_milli, l.free_memory_milli, l.free_disk_milli]"
    " FROM hub.device_load l WHERE l.device_id = d.id AND l.measured_at = d.load_measured_at)"
)
"""`LOAD_WIDTH` columns of a device list's query over `hub.device d`: the current score, its time and the free figure
with its binding resource (the copy on the device), and the two figures and the three free shares of the same
measurement, read from its history row by the primary key in one probe (`stored_load`). The request reads the stored
figure only and never computes it (ADR-2020 D-2020-15, E-87, ADR-1191)."""
LOAD_WIDTH = 5
"""The number of columns of `LOAD_COLUMNS`, which close a device list's row (`row[-LOAD_WIDTH:]`)."""


def stored_load(
    score_pct: Any,
    measured_at: Any,
    free_milli: Any = None,
    free_binding: Any = None,
    history: Any = None,
    *,
    cpu_use_pct: Any = None,
) -> Load | None:
    """The stored load of a device from its columns (`LOAD_COLUMNS`, or the first two with the measurement's
    `cpu_use_pct` alone, which a placement reads); None for a device that never reported a measurement. `history`: the
    measurement's history row as `[cpu, memory, cpu share, memory share, disk share]` (None while it is not readable,
    each share None for a row from before the free figure)."""
    if score_pct is None or measured_at is None:
        return None
    cpu, memory, cpu_milli, memory_milli, disk_milli = [cpu_use_pct, *[None] * 4] if history is None else list(history)
    free = None
    if cpu_milli is not None and memory_milli is not None:
        free = Free(
            milli=None if free_milli is None else int(free_milli),
            binding=None if free_binding is None else str(free_binding),
            cpu_milli=int(cpu_milli),
            memory_milli=int(memory_milli),
            disk_milli=None if disk_milli is None else int(disk_milli),
        )
    return Load(
        score=int(score_pct),
        measured_at=measured_at,
        cpu_use_pct=None if cpu is None else int(cpu),
        memory_use_pct=None if memory is None else int(memory),
        free=free,
    )


def _fraction(milli: int | None) -> float | None:
    """A share in thousandths as the API's number from 0 to 1 with three decimals."""
    return None if milli is None else round(milli / FREE_FULL_MILLI, 3)


def load_json(found: Load | None, now: datetime) -> dict[str, Any] | None:
    """`load` of a device row of the API (03-api.md section 4.5, ADR-819 section 9, ADR-2020 D-2020-15): the score, the
    two figures it was computed from, the hub's time of the measurement, whether it is fresh at `now`, and the free
    figure of the same measurement - `free` (0 to 1, three decimals), the resource that binds it (`free_binding`:
    `cpu`, `memory` or `disk`) and the three shares (`free_shares`), each null where it is not known (a device that
    reports no disk figures or no container size, a measurement from before the figure); None (null) for a device that
    never reported a measurement."""
    if found is None:
        return None
    free = found.free
    return {
        "score_pct": found.score,
        "cpu_pct": found.cpu_use_pct,
        "memory_pct": found.memory_use_pct,
        "measured_at": format_time(found.measured_at),
        "fresh": found.fresh(now),
        "free": None if free is None else _fraction(free.milli),
        "free_binding": None if free is None else free.binding,
        "free_shares": {
            FREE_CPU: None if free is None else _fraction(free.cpu_milli),
            FREE_MEMORY: None if free is None else _fraction(free.memory_milli),
            FREE_DISK: None if free is None else _fraction(free.disk_milli),
        },
    }


PCT_MILLI = FREE_FULL_MILLI // 100
"""Thousandths per percent."""


def use_pct(free_milli: int) -> int:
    """The use of a device as a whole percent from its free figure in thousandths (ADR-3035): 100 less the free figure,
    rounded up, so no rounding calls a device less loaded than its figure says (the free figure itself is rounded down,
    `agent_hub.scheduler.core.free_share`)."""
    return -(-(FREE_FULL_MILLI - free_milli) // PCT_MILLI)


def load_use_json(found: Load | None, now: datetime) -> dict[str, Any] | None:
    """`load_use` of a device row of `GET /v1/platform/fleet` (contracts/changes/FLEET-STATE.md, ADR-3035): the one
    load figure of the device, `pct` = 100 less the free figure of its newest stored measurement (`use_pct`), so the use
    of the resource that binds the free figure - CPU, memory or the room of a new VM on the disk (`binding`) -, with the
    time of that measurement and whether it is fresh at `now`, as `load_json` gives them. The same stored figure as
    `load.free` of every device list: `pct` is `100 * (1 - free)` rounded up. None (null) for a device that never
    reported a measurement and for a measurement without a free figure - a device that reports no disk figures or no
    container size has none, and the hub never falls back to the CPU and memory alone (ADR-2020 D-2020-15). `free_pct`
    is what the pages show: 100 less `pct`, so the free figure in whole percent, rounded down
    (contracts/changes/FLEET-FREE-CAPACITY.md)."""
    if found is None or found.free is None or found.free.milli is None or found.free.binding is None:
        return None
    used = use_pct(found.free.milli)
    return {
        "pct": used,
        "free_pct": 100 - used,
        "binding": found.free.binding,
        "measured_at": format_time(found.measured_at),
        "fresh": found.fresh(now),
    }


@dataclass(frozen=True)
class Pin:
    """A chosen device and optionally one of its VMs."""

    device_id: str
    vm_id: str | None = None


@dataclass(frozen=True)
class Inputs:
    """The candidates and the chosen device among them (None without a choice, or when the chosen device is no
    candidate)."""

    candidates: list[Candidate]
    preferred: str | None = None
    runtime: str | None = None
    """The device feature of the task's program that left no candidate (`with_type`), None otherwise."""


def online_after(now: datetime, online_seconds: int) -> datetime:
    """The oldest heartbeat time that still counts as online."""
    return now - timedelta(seconds=online_seconds)


def _rows(
    connection: Connection,
    wg_id: UUID | str,
    now: datetime,
    online_seconds: int,
    *,
    by_free: bool = False,
    run: bool = False,
) -> list[tuple[Any, ...]]:
    """The candidates' rows (`candidates_sql`); with `by_free` (the switch `placement_free_figure`, ML-22) also the
    stored free figure as the last column, else the statement of before, byte for byte; with `run` the targets of a
    placed test run (`class_allows`, ADR-1776)."""
    return connection.execute(
        candidates_sql(by_free=by_free, run=run),
        {"after": online_after(now, online_seconds), "secs": online_seconds, "wg": wg_id},
    ).fetchall()


def candidates_sql(*, by_free: bool, run: bool = False) -> str:
    """The statement of `_rows`: the one before ML-22 while the switch `placement_free_figure` is off (`by_free`
    False), else with `d.free_milli` appended to its columns (ADR-2020 D-2020-15, the copy on the device); `run`: the
    targets of a placed test run, whose class need not offer the workgroup's session VM size (ADR-1776)."""
    return (
        # a device a platform operator or a production release closed for new sessions counts as offline
        # (`placement_paused_at`, ADR-075 addenda 11 and 12)
        "SELECT d.id, d.capacity, p.disconnected_at IS NULL AND p.last_heartbeat_at > %(after)s"
        " AND d.placement_paused_at IS NULL,"
        # a refusal for lack of capacity since the device's last report, of any workgroup (ADR-2928)
        " EXISTS (SELECT 1 FROM hub.session r WHERE r.device_id = d.id AND r.state = 'failed'"
        " AND r.state_reason = 'capacity_exhausted' AND r.ended_at >= CASE WHEN p.last_heartbeat_at > p.connected_at"
        " THEN p.last_heartbeat_at ELSE p.connected_at - make_interval(secs => %(secs)s) END),"
        # the pending sessions: an index probe of `session_device_pending`, whose predicate these literals match
        " (SELECT count(*) FROM hub.session s WHERE s.device_id = d.id AND s.wg_id = a.wg_id AND s.vm_id IS NULL"
        f" AND s.state IN ({_PENDING_STATES})),"
        " EXISTS (SELECT 1 FROM hub.org_device o WHERE o.org_id = w.org_id AND o.device_id = d.id"
        " AND o.unassigned_seq IS NULL),"
        # the current key epochs of the workgroup and of its org, read once for every candidate (V7: named by the
        # workgroup's ID, not by the row's, so each is an initial plan and not a subquery per device)
        " EXISTS (SELECT 1 FROM hub.key_wrap k WHERE k.scope = 'wg' AND k.scope_id = a.wg_id"
        " AND k.recipient_id = d.id AND k.epoch = (SELECT max(e.epoch) FROM hub.scope_epoch e WHERE e.scope = 'wg'"
        " AND e.scope_id = %(wg)s))"
        " AND EXISTS (SELECT 1 FROM hub.key_wrap k WHERE k.scope = 'org' AND k.scope_id = w.org_id"
        " AND k.recipient_id = d.id AND k.epoch = (SELECT max(e.epoch) FROM hub.scope_epoch e WHERE e.scope = 'org'"
        " AND e.scope_id = (SELECT g.org_id FROM hub.wg g WHERE g.id = %(wg)s))),"
        " d.kind, w.org_id, d.load_score, d.load_measured_at,"
        # KONZEPT E-89: the device's runner meets the minimum runner version (unknown does not)
        f" {runner_version.meets_sql('d')},"
        # the size and class of a new session VM there (its CPU, RAM and disk, `Candidate.fit`)
        f" w.session_vm_cpus, {vm_size.class_sql('d')},"
        # the CPU use of the newest measurement (`Candidate.cpu_short`): one probe of the history's primary key
        " (SELECT l.cpu_use_pct FROM hub.device_load l WHERE l.device_id = d.id AND l.measured_at = d.load_measured_at)"
        # the stored free figure of the newest measurement (ADR-2020 D-2020-15, the copy on the device; ML-22), only
        # while the switch is on
        + (", d.free_milli" if by_free else "")
        + ASSIGNED
        + " LEFT JOIN hub.device_presence p ON p.device_id = d.id"
        " WHERE a.wg_id = %(wg)s AND a.unassigned_seq IS NULL" + structural_sql(run=run) + " ORDER BY d.id"
    )


ASSIGNED = (
    " FROM hub.wg_device a JOIN hub.wg w ON w.id = a.wg_id"
    " JOIN hub.org_member m ON m.org_id = w.org_id AND m.principal_id = a.device_id AND m.removed_seq IS NULL"
    " JOIN hub.device d ON d.id = a.device_id AND d.state = 'active'"
)
"""The devices of `candidates_sql` (module docstring): every assignment `a` of a workgroup `w` to an active device `d`
that is an active member of its organization (`m`); the caller names the workgroup and leaves out ended assignments."""


def structural_sql(*, run: bool = False) -> str:
    """The conditions of `candidates_sql` on a device `d` of the workgroup `w` that do not depend on the moment - not on
    its presence, its capacity, its load, its keys or its refusals -, each with its rule: no platform device that joined
    by itself while the org has no platform access (ADR-471), no device a central certificate names (ADR-538), and the
    device class (`class_allows`). `run` as `candidates_sql` takes it. A device outside them is never a candidate of a
    placement of the workgroup, however long it waits (`agent_hub.operations.placement.other_mover`)."""
    return (
        # ADR-471: a platform device that joined by itself is no candidate while the org has no platform access (every
        # verifier excludes it then, `PlatformState.excluded`)
        f" AND {not_excluded('w.org_id', 'd.id')}"
        # ADR-538 section 1: a device a central certificate names runs no session VM, so no session is placed on it
        " AND NOT EXISTS (SELECT 1 FROM hub.central_certificate c WHERE c.device_id = d.id)"
        # the device classes (ADR-1085 D15, switch `vm_classes`): an M5 device serves only its own organization, the
        # class offers the session VM's size, a device without a class takes nothing; a placed test run's targets only
        # by the organization rule (`RUN_CLASS_ALLOWS`)
        f" AND {class_allows(run=run)}"
    )


def other_structural_sql(*, among: bool = False) -> str:
    """The statement of `other_structural`: named parameters `wg`, `device` and `features`, with `among` also `among`.
    One probe of the workgroup's assignments with the joins and conditions of `candidates_sql` (`ASSIGNED`,
    `structural_sql`), stopped at the first device found (`EXISTS`) that announced every one of `features`."""
    return (
        "SELECT EXISTS (SELECT 1"
        + ASSIGNED
        + " WHERE a.wg_id = %(wg)s AND a.unassigned_seq IS NULL AND a.device_id <> %(device)s"
        + (" AND a.device_id = ANY(%(among)s::uuid[])" if among else "")
        + " AND d.features @> %(features)s::text[]"
        + structural_sql()
        + ")"
    )


def other_structural(
    connection: Connection,
    wg_id: UUID | str,
    device_id: UUID | str,
    features: Iterable[str],
    among: Collection[str] | None = None,
) -> bool:
    """Whether the workgroup has a device other than `device_id` that announced every one of `features` - the protocol
    feature the child needs, the runtime of the program its task is pinned to (`runtime_of`) and of its own program, as
    `with_runtime` and `inputs` ask them - and that the conditions of `candidates` that do not depend on the moment let
    through (`structural_sql`): it may be offline, closed for new sessions, stale, below the minimum runner version,
    without keys or full now and still take work once that passes, while a device those conditions leave out never does
    (a class that does not offer the workgroup's session VM size, a central certificate, a self-joined device without
    platform access, a device that does not run the program). `among`: only one of these devices counts, those that
    open an access of the child (`agent_hub.agents.combinations.Combination.devices`; None: every one). One statement
    (`other_structural_sql`)."""
    params: dict[str, Any] = {"wg": wg_id, "device": device_id, "features": list(features)}
    if among is not None:
        params["among"] = sorted(among)
    row = connection.execute(other_structural_sql(among=among is not None), params).fetchone()
    return bool(row is not None and row[0])


def structural_devices(connection: Connection, wgs: Iterable[UUID]) -> dict[UUID, dict[str, frozenset[str]]]:
    """By workgroup of `wgs` the devices a session of it may ever run on, by ID, each with the features it announced:
    those `candidates` finds by the conditions that do not depend on the moment (`structural_sql`), so one that is
    offline or full now counts, as for `other_structural`. One statement for all of them, none without a workgroup."""
    wanted = sorted(set(wgs))
    found: dict[UUID, dict[str, frozenset[str]]] = {wg: {} for wg in wanted}
    if not wanted:
        return found
    rows = connection.execute(
        "SELECT a.wg_id, d.id::text, d.features"
        + ASSIGNED
        + " WHERE a.wg_id = ANY(%s::uuid[]) AND a.unassigned_seq IS NULL"
        + structural_sql()
        + " ORDER BY d.id",
        (uuid_array(wanted),),
    ).fetchall()
    for wg, device, features in rows:
        found[wg][device] = frozenset(features or ())
    return found


def among(found: list[Candidate], devices: Collection[str] | None) -> list[Candidate]:
    """The candidates among `devices`, those that open an access of the child
    (`agent_hub.agents.combinations.Combination.devices`); all of them for None."""
    return found if devices is None else [item for item in found if item.device_id in devices]


def current_sql(*, run: bool = False) -> str:
    """The statement of `current`: named parameters `wg`, `ids` and `after`. The devices of `ids` that `candidates_sql`
    still lets through as online candidates of the workgroup: assigned to it (`a.unassigned_seq` NULL), active and an
    active member of its organization (`ASSIGNED`), connected with a heartbeat after `after`, not closed for new
    sessions (`placement_paused_at`, ADR-075 addenda 11 and 12), and inside the conditions that do not depend on the
    moment (`structural_sql`). Bounded by `ids` (the primary keys of `hub.wg_device`, `hub.device` and
    `hub.device_presence`)."""
    return (
        "SELECT a.device_id::text" + ASSIGNED + " LEFT JOIN hub.device_presence p ON p.device_id = d.id"
        " WHERE a.wg_id = %(wg)s AND a.unassigned_seq IS NULL AND a.device_id = ANY(%(ids)s::uuid[])"
        " AND p.disconnected_at IS NULL AND p.last_heartbeat_at > %(after)s AND d.placement_paused_at IS NULL"
        + structural_sql(run=run)
    )


def current(
    connection: Connection,
    wg_id: UUID | str,
    found: list[Candidate],
    now: datetime,
    online_seconds: int,
    *,
    run: bool = False,
) -> list[Candidate]:
    """Of `found`, a plan of `candidates` read before the caller's placement lock, the candidates that are still online
    candidates of the workgroup after it (`current_sql`, one statement): a device paused, retired, removed from the
    organization, unassigned from the workgroup or disconnected between the plan and the lock is left out, as a read of
    `candidates` now would leave it out or count it offline (`agent_hub.images.store.place_pass`, which ranks only plans
    with candidates)."""
    params = {"wg": wg_id, "ids": [item.device_id for item in found], "after": online_after(now, online_seconds)}
    kept = {str(row[0]) for row in connection.execute(current_sql(run=run), params).fetchall()}
    return [item for item in found if item.device_id in kept]


def candidates(
    connection: Connection,
    wg_id: UUID | str,
    now: datetime,
    online_seconds: int,
    *,
    run: bool = False,
    reserved_now: bool = True,
    reads: diskroom.Reads | None = None,
) -> list[Candidate]:
    """The active devices assigned to the workgroup with presence, capacity, VMs, pending sessions, their stored load
    and their start failures in the window of `agent_hub.scheduler.health` (module docstring), and the prompts that wait
    too long there and the delay of its reports by the hub's newest measurement (`agent_hub.scheduler.delivery`, no
    statement). `run`: the targets
    of a placed test run, whose class need not offer the workgroup's session VM size (`class_allows`, ADR-1776).
    `reserved_now` false: the disk reservations are not read here, every candidate carries none, for a caller that
    reads them after the placement lock (`refreshed`, at the same hub clock) before anything judges them - `decide`:
    the read here was its slowest statement and its result was always replaced (V7 of the hub call inventory).
    `reads`: the reservations of a caller that holds the placement lock already and reads each device's once per call
    (`diskroom.Reads` at `now`, the work start's judgement; V23 of the hub call inventory)."""
    # ML-22: only while the switch `placement_free_figure` is on does the statement read the free figure
    # (`free_placement`), and never for a placed test run's targets (`starts._run_ranked`, ADR-1776)
    by_free = free_placement() and not run
    session_vms = sessionvms.read(connection, wg_id, now)
    found = _rows(connection, wg_id, now, online_seconds, by_free=by_free, run=run)
    unpaid = bool(found) and credit.exhausted(connection, found[0][8], now)
    failed = health.failures(connection, now, [str(row[0]) for row in found])
    late, behind = delivery.STATE.counts(now), delivery.STATE.behind(now)
    reserved = (
        _reservations(connection, [str(row[0]) for row in found], now, reads=reads)  # #1855
        if reserved_now
        else {}
    )
    # ADR-1452: the occupancy is not read here (every candidate counts 0): the decision reads it once, after the
    # placement lock (`refreshed`), and a plan made without a lock reads it unlocked (`refreshed(locked=False)`), so a
    # placement runs the count once
    return [
        Candidate(
            device_id=str(row[0]),
            online=bool(row[2]),
            capacity=capacity,
            vms=tuple(session_vms.vms.get(str(row[0]), ())),
            awaiting=session_vms.awaiting.get(str(row[0]), {}),
            pending=int(row[4]),
            refused=bool(row[3]),
            keys=not row[5] or bool(row[6]),
            org_only=bool(row[5]),
            unpaid=unpaid and row[7] == "platform",
            load=stored_load(row[9], row[10], cpu_use_pct=row[14]),
            start_failures=failed.get(str(row[0]), 0),
            prompts_waiting=late.get(str(row[0]), 0),
            reports_behind=behind.get(str(row[0]), 0.0),
            below_minimum=not row[11],
            cores=occupancy.cores(row[1]),
            session_cpus=int(row[12] or 0),
            session_disk_mib=_session_disk_mib(row[12], row[13]),
            session_memory_mib=_session_memory_mib(row[12], row[13], capacity),
            reserved=reserved.get(str(row[0]), diskroom.NONE),
            free_milli=int(row[15]) if by_free and row[15] is not None else None,
            read_at=now,
        )
        for row, capacity in ((row, Capacity.of(row[1])) for row in found)  # each stored capacity read once
    ]


def _session_disk_mib(cpus: Any, vm_class: Any) -> int:
    """The disk of a new session VM of `cpus` cores on a device of `vm_class` in MiB (`vm_size.disk_gib`); 0 when
    either is unknown (a device without a class takes no placement anyway, `class_allows`)."""
    if not cpus or vm_class not in vm_size.CLASSES:
        return 0
    return vm_size.disk_gib(int(cpus), str(vm_class)) * 1024


def _session_memory_mib(cpus: Any, vm_class: Any, capacity: Capacity) -> int:
    """The RAM of a new session VM of `cpus` cores on a device of `vm_class` and `capacity`
    (`vm_size.memory_mib` with its VM memory budget); 0 when either is unknown (`_session_disk_mib`)."""
    if not cpus or vm_class not in vm_size.CLASSES:
        return 0
    return vm_size.memory_mib(int(cpus), str(vm_class), capacity.vm_memory_budget_mib or None)


def _reservations(
    connection: Connection, devices: list[str], now: datetime, *, reads: diskroom.Reads | None
) -> dict[str, diskroom.Reserved]:
    """The disk reservations of `devices` at `now` (`diskroom.reservations`, one statement), or from `reads`, the
    reservations of the call read after its placement lock at the same clock, which reads only the devices it has not
    read yet (V23 of the hub call inventory)."""
    if reads is not None and reads.now == now:
        return reads.of(devices)
    return diskroom.reservations(connection, devices, now)


def refreshed(
    connection: Connection,
    found: list[Candidate],
    *,
    locked: bool = True,
    reads: diskroom.Reads | None = None,
) -> list[Candidate]:
    """`found` with the occupancy and the disk reservations (`diskroom.reservations`, #1855) of every candidate read
    after the placement lock (ADR-1452,
    `agent_hub.scheduler.occupancy.lock`): every automatic decision calls it right before it chooses, after the row
    locks of its work, so the work placed meanwhile by any path - also in an earlier transaction of the same round
    (`agent_hub.scheduler.reschedule`) - counts. `locked` false: a plan made before the row locks
    (`agent_hub.capacity.room.plan`), which orders its candidates by it and decides nothing yet. A decision also takes
    its round (`occupancy.next_turn`, the tie key of equal devices); a plan takes none. `reads`: a caller that took the
    placement lock before its `candidates` read them (the work start's judgement, `diskroom.Reads`): what they read
    already is not read again, as nothing could have been promised meanwhile (V23 of the hub call inventory)."""
    if not found:
        return found
    units = occupancy.counts(connection, [item.device_id for item in found], locked=locked)
    round_ = occupancy.next_turn(connection) if locked else -1
    # the disk promised meanwhile counts too: read again after the lock (#1855), so a session or a work start another
    # transaction placed since `candidates` read them is never promised the same disk again
    at = found[0].read_at
    reserved = {} if at is None else _reservations(connection, [item.device_id for item in found], at, reads=reads)
    return [
        replace(
            item,
            occupancy=units.get(item.device_id, 0),
            turn=round_,
            reserved=item.reserved if item.read_at is None else reserved.get(item.device_id, diskroom.NONE),
        )
        for item in found
    ]


def with_owner(connection: Connection, found: list[Candidate], owner: UUID | str | None) -> list[Candidate]:
    """The candidates for a task of `owner`: a device assigned only through the organization also needs the wrap of
    the owner's current credential key (its subscription or API key), else it counts with `keys` False."""
    if owner is None:
        return found
    devices = [item.device_id for item in found if item.org_only and item.keys]
    if not devices:
        return found
    ready = {
        str(row[0])
        for row in connection.execute(
            "SELECT k.recipient_id FROM hub.key_wrap k WHERE k.scope = 'cred' AND k.scope_id = %s"
            " AND k.recipient_id = ANY(%s::uuid[]) AND k.epoch = (SELECT max(c.epoch) FROM hub.key_wrap c"
            " WHERE c.scope = 'cred' AND c.scope_id = %s)",
            (owner, devices, owner),
        )
    }
    return [
        replace(item, keys=False) if item.org_only and item.keys and item.device_id not in ready else item
        for item in found
    ]


def with_monitor_keys(
    connection: Connection, found: list[Candidate], wg_id: UUID | str, task: UUID | str | None
) -> list[Candidate]:
    """The candidates for a session of `task`: when the task is an active monitor with a check, a device without a
    wrap of every workgroup key epoch its sealed check and newest state name counts with `keys` False
    (`agent_hub.monitor.keys`): it would end every run with `key_missing`. Only while a candidate the scheduler can
    choose (`usable`: online, with the keys, at the minimum runner version, paid, running the task's model) holds them
    all - else the candidates stay as they are, so the monitor never waits for a device that may never come. Called on
    the candidates after the runtime and model filters (`decide`, `elsewhere`). Unchanged for any other task."""
    if task is None:
        return found
    missing = _monitor_missing(connection, found, wg_id, task)
    if not missing or not any(usable(item) and item.device_id not in missing for item in found):
        return found
    return [replace(item, keys=False) if item.device_id in missing else item for item in found]


def usable(item: Candidate) -> bool:
    """Whether the scheduler may choose the candidate on the points that do not depend on its room: online, with the
    keys, opening a subscription the session may run on, at the minimum runner version, paid and running the task's
    model (`agent_hub.scheduler.core`, points 1-3)."""
    return item.online and item.keys and item.reaches and not item.below_minimum and not item.unpaid and item.runs_model


def with_reach(
    connection: Connection,
    found: list[Candidate],
    wg_id: UUID | str,
    owner: UUID | str | None,
    *,
    task: UUID | str | None,
    now: datetime,
) -> list[Candidate]:
    """The candidates for a new session of `owner` (of `task`, None before the task is stored): when the session may
    run on a subscription, of either agent program, a device that opens none of the subscriptions it may run on counts
    with `reaches` False (`agent_hub.scheduler.reach`, point 2a of `agent_hub.scheduler.core`, task 01a29cae) - only
    while a candidate the scheduler can choose (`usable`) opens one; else the candidates stay as they are, so the
    session never waits for a device that may never come (it may wait for room on the devices that open one, which
    `usable` does not judge). Unchanged without an owner and for a single candidate (there is nothing to choose).

    A session of an admin's private organization is judged by device as its decision is (`_reached`, ADR-1907): a
    device of the private organization only, on which the decision would find none of the admin organizations'
    subscriptions, is not taken while a usable candidate that serves them opens one. When no usable candidate opens
    one, the candidates stay as they are, as for every session: the session is placed as before and its decision there
    may find no access (`combination_unavailable` or `model_access_unavailable`) - the placement waits for no device
    that may never come, and the start failure names the reason."""
    subscriptions = _reached(connection, found, wg_id, owner, task, now=now)
    return found if subscriptions is None else _marked(connection, found, subscriptions, now)


def _reached(
    connection: Connection,
    found: list[Candidate],
    wg_id: UUID | str,
    owner: UUID | str | None,
    task: UUID | str | None,
    *,
    now: datetime,
    session: UUID | str | None = None,
) -> reach.Subscriptions | None:
    """What a new session of `owner` may run on (`reach.subscriptions`), None when the reach is not judged: without an
    owner, for a single candidate, or for a session whose access needs no subscription (`reach.Walk.reaches`).
    `session`: the stored session that is placed, whose own combination holds before its task's (`reach.walked`).

    While the switch `admin_private_accesses` of the hub's configuration is on (`settings.access`, as the decision
    reads it, `agent_hub.models.access.facts_of`), the workgroup's organization is read with whether it is private, in
    the same one statement (`PRIVATE_ORG_OF`), and a session of a private organization is judged by device as its
    decision is, with the organizations its owner is an admin of (ADR-1907); while the switch is off the organization
    alone is read (`ORG_OF`). The operator's pool counts by the verified platform state, as in the decision; the records
    that may serve a hosted orchestrator of either program are verified by it as well (`reach._hosted`)."""
    if owner is None or len(found) < 2:
        return None
    walk = reach.walked(connection, task, owner, session)
    if not walk.reaches():
        return None
    known = settings.access()
    private = False
    if known is not None and known.features.enabled(ADMIN_PRIVATE_ACCESSES):
        [(org, private)] = connection.execute(PRIVATE_ORG_OF, (wg_id,)).fetchall()
    else:
        [(org,)] = connection.execute(ORG_OF, (wg_id,)).fetchall()
    devices = [item.device_id for item in found if usable(item)]
    # the operator's pool releases subscriptions of both programs, and the verdict of a hosted orchestrator's asks it
    platform = None if known is None else platform_state(connection, known.root_key)
    return reach.subscriptions(
        connection,
        org,
        owner,
        walk,
        devices,
        now=now,
        private=bool(private),
        task=task,
        session=session,
        platform=platform,
    )


ORG_OF = "SELECT org_id FROM hub.wg WHERE id = %s"
"""The organization of the workgroup (`_reached`)."""
PRIVATE_ORG_OF = "SELECT w.org_id, o.private FROM hub.wg w JOIN hub.org o ON o.id = w.org_id WHERE w.id = %s"
"""The organization of the workgroup and whether it is private (`_reached` while the switch `admin_private_accesses`
is on): two probes of primary keys, the one statement `ORG_OF` makes otherwise."""


def _marked(
    connection: Connection, found: list[Candidate], subscriptions: reach.Subscriptions, now: datetime
) -> list[Candidate]:
    """`found` with `reaches` False for every usable candidate that opens none of `subscriptions`, while a usable
    candidate opens one (`with_reach`)."""
    lacking = reach.lacking(connection, [item.device_id for item in found if usable(item)], subscriptions, now)
    if not lacking or not any(usable(item) and item.device_id not in lacking for item in found):
        return found
    return [replace(item, reaches=False) if item.device_id in lacking else item for item in found]


def choose_reaching(
    connection: Connection,
    found: list[Candidate],
    wg_id: UUID | str,
    owner: UUID | str | None,
    *,
    task: UUID | str | None,
    now: datetime,
    preferred: str | None = None,
    avoid: str | None = None,
    session: UUID | str | None = None,
) -> Decision:
    """The placement of a new session (`agent_hub.scheduler.core.choose`) with point 2a judged as `with_reach` judges
    it, but only where it can change the choice: the device chosen without it is asked alone whether it opens a
    subscription the session may run on; only when it opens none are all usable candidates judged at once
    (`_marked`) and the choice made again. So a placement among devices that open one reads the rows of one device
    (review 1 of #1992 at 7b2fefb2: the judgment of every candidate in every placement made `POST /v1/tasks` about 10 ms
    slower at the volume of `tests/platform/hub/scheduler/test_placement_routes_timing.py`). The chosen device opens a
    subscription whenever a usable candidate does, as over `with_reach`'s candidates; only the turn among equal devices
    (`occupancy.turn`, ranked over the eligible devices) may fall on another of them. `session`: the stored session
    that is placed, judged by its own combination when it has one (`_reached`)."""
    decision = choose(found, now=now, preferred=preferred, avoid=avoid)
    if not isinstance(decision, Placement):
        return decision
    subscriptions = _reached(connection, found, wg_id, owner, task, now=now, session=session)
    if subscriptions is None or not reach.lacking(connection, [decision.device_id], subscriptions, now):
        return decision
    return choose(_marked(connection, found, subscriptions, now), now=now, preferred=preferred, avoid=avoid)


def _monitor_missing(connection: Connection, found: list[Candidate], wg_id: UUID | str, task: UUID | str) -> set[str]:
    """The candidates with the keys that lack an epoch the task's monitor needs (`agent_hub.monitor.keys`)."""
    epochs = monitor_keys.needed(connection, task)
    return monitor_keys.lacking(connection, wg_id, [item.device_id for item in found if item.keys], epochs)


@dataclass(frozen=True)
class MonitorTask:
    """The task of a monitor whose holders `monitor_holder` judges."""

    task_id: UUID | str
    wg_id: UUID | str
    owner: UUID | str


def monitor_holder(
    connection: Connection, task: MonitorTask, source: Source, now: datetime, online_seconds: int
) -> bool:
    """Whether a usable candidate the task's session may move to off `source` holds every key epoch its monitor needs,
    judged exactly as the move judges it (`elsewhere` with the task's model, as `agent_hub.failover.outdated.decision`
    does): what `agent_hub.failover.keyless` checks before it takes a lock."""
    rest = elsewhere(
        connection,
        task.wg_id,
        source,
        now,
        task_id=task.task_id,
        owner=task.owner,
        online_seconds=online_seconds,
        model=task_model(connection, task.task_id),
    ).candidates
    missing = _monitor_missing(connection, rest, task.wg_id, task.task_id)
    return any(usable(item) and item.device_id not in missing for item in rest)


_PROGRAM_OF = {feature: program for program, feature in RUNTIME_FEATURES.items()}
"""The agent program of each runtime feature (`with_runtime`)."""
PROGRAM = (
    "SELECT COALESCE((SELECT sc.agent_program FROM hub.session_combination sc WHERE sc.session_id = %s),"
    " (SELECT c.agent_program FROM hub.task_combination c WHERE c.task_id = %s))"
)


def runtime_of(connection: Connection, task_id: UUID | str | None, session_id: UUID | str | None = None) -> str | None:
    """The device feature a device needs to run the program the task is pinned to (module docstring); None for no
    task, a task without a pin, the first program - and every task while the switch `multi_agent` is off: then no
    device is asked for a runtime feature, the session is placed as any other and its access order fails it with
    `combination_unavailable` `feature_off` (ADR-1027 section 8, `agent_hub.agents.pinning.effective`). `session_id`:
    a session of the task; the program of its own combination takes the place of the task's (`hub.session_combination`).
    Read once per registration of a `subagent.request`, which writes no task's pin (`kept.once_registered`)."""
    known = settings.access()
    if task_id is None or known is None or not known.features.enabled(MULTI_AGENT):
        return None
    params = (session_id, task_id)
    row = kept_reads.once_registered(
        connection, (PROGRAM, *map(str, params)), lambda: connection.execute(PROGRAM, params).fetchone()
    )
    return None if row is None else RUNTIME_FEATURES.get(row[0])


def with_runtime(connection: Connection, found: list[Candidate], runtime: str | None) -> list[Candidate]:
    """The candidates that announced `runtime` (all of them for None): the devices that run the task's program, or the
    child's own. Each then stands for a session of that program, which decides the VMs it may join
    (`Candidate.program`, ADR-3028); a feature that is no program's runtime leaves the program as it is."""
    if runtime is None or not found:
        return found
    announced = {
        str(row[0])
        for row in connection.execute(
            "SELECT id FROM hub.device WHERE id = ANY(%s::uuid[]) AND %s = ANY(features)",
            ([item.device_id for item in found], runtime),
        )
    }
    program = _PROGRAM_OF.get(runtime)
    kept = [item for item in found if item.device_id in announced]
    return kept if program is None else [replace(item, program=program) for item in kept]


def with_type(
    connection: Connection, found: list[Candidate], runtime: str | None, task: UUID | str | None
) -> tuple[list[Candidate], str | None]:
    """The candidates for a main session of `task` whose program needs `runtime` (`with_runtime`), and the feature that
    left none of `found` (None while one is left, or `found` had none). A session of the second program of a type that
    needs `PROGRAM_SESSIONS` (`agent_hub.agents.session_types`) goes only to a device that announced it as well; no
    other task is read for it."""
    kept = with_runtime(connection, found, runtime)
    if not kept:
        return kept, runtime if found else None
    if runtime != AGENT_CODEX or task is None or not session_types.types(connection, [task]):
        return kept, None
    typed = with_runtime(connection, kept, PROGRAM_SESSIONS)
    return typed, None if typed else PROGRAM_SESSIONS


def no_runtime(runtime: str) -> NoPlacement:
    """The decision for a session whose workgroup has candidates of which none runs the task's program."""
    return NoPlacement(UNAVAILABLE, f"detail={DEVICE_RUNTIME} runtime={runtime}")


def with_model(connection: Connection, found: list[Candidate], model: bool) -> list[Candidate]:
    """The candidates for a task whose model is chosen (`model`, module docstring): a device that has not announced
    `task.model` counts with `runs_model` False; for a task without a chosen model the candidates as they are."""
    if not model:
        return found
    outdated = set(outdated_devices(connection, [item.device_id for item in found], TASK_MODEL))
    return [replace(item, runs_model=False) if item.device_id in outdated else item for item in found]


def for_model(connection: Connection, found: Inputs, model: bool) -> Inputs:
    """`found` with its candidates judged for the task's model (`with_model`)."""
    return replace(found, candidates=with_model(connection, found.candidates, model))


TASK_MODEL_SQL = "SELECT model_id IS NOT NULL AND NOT model_by_role FROM hub.task WHERE id = %s"
"""The statement of `task_model`: a probe of the task's primary key."""


def task_model(connection: Connection, task_id: UUID | str) -> bool:
    """The task's model is chosen (`hub.task.model_id`, ADR-641 section 1) by a person; False for an unknown task and
    for a role model the hub stored (`model_by_role`, ADR-1012 section 4): a preference, which any device may serve."""
    row = kept_reads.once_registered(  # the registration of a `subagent.request` holds the task's row
        connection, (TASK_MODEL_SQL, str(task_id)), lambda: connection.execute(TASK_MODEL_SQL, (task_id,)).fetchone()
    )
    return row is not None and bool(row[0])


def pinned(found: list[Candidate], pin: Pin | None) -> tuple[list[Candidate], str | None]:
    """All candidates, the chosen device among them marked as preferred while it is one (a chosen VM only while it is
    live there); never only the chosen device (rule E-78 point 6, `agent_hub.scheduler.core.choose`)."""
    if pin is None:
        return found, None
    for index, item in enumerate(found):
        if item.device_id == pin.device_id:
            vm = pin.vm_id if any(vm.vm_id == pin.vm_id for vm in item.vms) else None
            return [*found[:index], replace(item, pinned_vm=vm), *found[index + 1 :]], item.device_id
    return found, None


def inputs(
    connection: Connection,
    wg_id: UUID | str,
    now: datetime,
    online_seconds: int,
    *,
    pin: Pin | None = None,
    owner: UUID | str | None = None,
    task: UUID | str | None = None,
    runtime: str | None = None,
    switches: Switches | None = None,
    read: list[Candidate] | None = None,
    reserved_now: bool = True,
    own: bool = False,
    child: bool = False,
) -> Inputs:
    """The scheduler's inputs for a new session of the workgroup (module docstring): for a session of `task` only the
    devices that run its program (`runtime_of`; `runtime` names that feature for a task that is not stored yet), or
    every device for a session with a program of its own (`own`), whose caller asks for that one (`with_runtime`).
    `child`: a subagent of the task, which is of no session type, so it needs no more of a device than the program's
    runtime, whatever its task's main sessions need (`with_type`).
    `switches`: the hub's feature switches (absent: those the app bound, `bind`). `read`: the workgroup's
    `candidates` for the same `now` and `online_seconds` that the caller read already in this transaction and has
    written nothing since (the work start admission, `agent_hub.capacity.starts`), so they are not read a second time;
    absent: read here. `reserved_now` as `candidates` takes it."""
    found = with_owner(
        connection,
        candidates(connection, wg_id, now, online_seconds, reserved_now=reserved_now) if read is None else read,
        owner,
    )
    found = held(connection, found, task, now, online_seconds)
    needed = runtime if runtime is not None or own else runtime_of(connection, task)
    kept, missing = with_type(connection, found, needed, None if own or child else task)
    if missing is not None:
        return Inputs([], None, missing)
    if task is not None:
        pin = preference(connection, task, pin, owner, now)
    kept, preferred = pinned(kept, mac_preference(connection, wg_id, pin, now, switches))
    return Inputs(kept, preferred)


def mac_preference(
    connection: Connection, wg_id: UUID | str, pin: Pin | None, now: datetime, switches: Switches | None = None
) -> Pin | None:
    """`pin`, or without one, while the switch `mac_booking` is on (`switches`, absent: those the app bound), the device
    that steers the workgroup's live booking of a dedicated Mac (ADR-1106): its sessions start there, so every agent of
    the workgroup can take the Mac - a preference like a chosen device, never the only one. Read by `inputs` and by the
    placement of a waiting main session (`agent_hub.scheduler.reschedule`, ADR-2431 decision 9 as amended: the main
    session of a new task and of a follow-up keeps the preference it had when the request placed it)."""
    booking_on = _bound["mac_booking"] if switches is None else switches.enabled(MAC_BOOKING)
    if pin is not None or not booking_on:
        return pin
    booked = mac_store.device_of_live(connection, wg_id, now)
    return None if booked is None else Pin(booked, None)


def held(
    connection: Connection, found: list[Candidate], task: UUID | str | None, now: datetime, online_seconds: int
) -> list[Candidate]:
    """The candidates for a session of `task` under the hold of a canary task (`agent_hub.scheduler.canary`); every
    other task's candidates are unchanged."""
    return with_canary(connection, found, task, now=now, online_seconds=online_seconds)


@dataclass(frozen=True)
class Source:
    """The device a task leaves: its ID, its kind and the organization that owns it (an org device)."""

    device_id: str
    kind: str
    owner_org: str | None


def elsewhere(
    connection: Connection,
    wg_id: UUID | str,
    source: Source,
    now: datetime,
    *,
    task_id: UUID | str,
    owner: UUID | str,
    online_seconds: int,
    session: bool = True,
    model: bool = False,
    read: list[Candidate] | None = None,
) -> Inputs:
    """The scheduler's candidates for a task of `owner` without the `source` device (with the task's chosen device as
    the preference while it is not the source), only devices of the same organization when the source is an
    organization's own: the devices a task may move to off a failed device (ADR-087 section 3, points 1-2) or off a
    device short of room (ADR-631 section 1). A task chosen onto the source moves as well (rule E-78 point 6).
    `session`: the candidates take a session of the task, so only the devices that run its program count (`runtime_of`;
    without a candidate left `Inputs.runtime` names the feature of a task that needs one: no other device runs its
    program, which the failover sweep reports); false for a placement that runs no agent program (the test runs and
    CI checks once handed off the device; none is handed since the ADR-631 addendum of 2026-12-12).
    `model`: a session of the task is placed and the task's model is chosen (`task_model`, `with_model`) - not for the
    test runs and CI checks once handed to another device, which never ran the task's model (no run is handed since
    the ADR-631 addendum of 2026-12-12). `read`: the workgroup's `candidates` the caller read already (`inputs`)."""
    found = for_model(
        connection,
        inputs(
            connection,
            wg_id,
            now,
            online_seconds,
            pin=task_pin(connection, task_id),
            owner=owner,
            task=task_id if session else None,
            read=read,
        ),
        model,
    )
    rest = [item for item in found.candidates if item.device_id != source.device_id]
    preferred = None if found.preferred == source.device_id else found.preferred
    if source.kind == "org" and rest:
        own = {
            str(row[0])
            for row in connection.execute(
                "SELECT id FROM hub.device WHERE id = ANY(%s::uuid[]) AND kind = 'org' AND owner_org = %s",
                ([item.device_id for item in rest], source.owner_org),
            )
        }
        rest = [item for item in rest if item.device_id in own]
    # ADR-940 section 5: a monitor's session only where its check's key epochs are held (`with_monitor_keys`)
    rest = with_monitor_keys(connection, rest, wg_id, task_id if session else None)
    if session:
        # task 01a29cae: a session only where it can open a subscription it may run on, while a device can
        rest = with_reach(connection, rest, wg_id, owner, task=task_id, now=now)
    # a task whose program not every runner runs and that has no candidate left: no other device runs the program, or
    # the session's type on it (`with_type`)
    runtime = (found.runtime or runtime_of(connection, task_id)) if session and not rest else None
    return Inputs(rest, preferred if any(item.device_id == preferred for item in rest) else None, runtime)


def without_device(connection: Connection, wg_id: UUID | str) -> NoPlacement:
    """The reason of a workgroup without an active assigned device: `platform_access_required` when its org has no
    access to the operator's devices and no device of its own, else `no_device`."""
    row = connection.execute(
        "SELECT o.platform_access, EXISTS (SELECT 1 FROM hub.org_member m JOIN hub.device d ON d.id = m.principal_id"
        " WHERE m.org_id = o.id AND m.kind = 'device' AND m.removed_seq IS NULL AND d.kind = 'org'"
        " AND d.state = 'active') FROM hub.wg w JOIN hub.org o ON o.id = w.org_id WHERE w.id = %s",
        (wg_id,),
    ).fetchone()
    if row is not None and not row[0] and not row[1]:
        return NoPlacement(PLATFORM_ACCESS_REQUIRED)
    return NoPlacement(NO_DEVICE)


TASK_PIN_SQL = (
    "SELECT t.placement_device_id, t.placement_vm_id, (SELECT a.actor_id FROM hub.audit a WHERE a.task_id = t.id"
    " AND a.action = 'task.placement' AND a.result = 'ok' ORDER BY a.seq DESC LIMIT 1) FROM hub.task t"
    " WHERE t.id = %s"
)
"""The statement of `task_pin`: the task's stored device and VM and who stored them. The newest `task.placement` row
is read through `audit_task_action` (migration `20261214164819_routing_indexes`), with the action a literal so a
generic plan chooses it too; through `audit_task` the read walked every audit row of the task newer than that row, or
all of them when there is none (the device state reads it for each main session with a stored VM)."""


def task_pin(connection: Connection, task_id: UUID | str) -> Pin | None:
    """The chosen device and VM of a task while a platform operator made the choice (rule E-78 point 6): the newest
    `task.placement` audit row of the task (written by `PUT /v1/tasks/{task}/placement` and, since rule E-78, by a
    `POST /v1/tasks` that names a device) names the person who stored it, and that person holds the platform role
    `operator` now. A choice a member stored before rule E-78 (with the task's creation, which wrote no such row, or by
    a member's own `PUT`), or one of an operator whose role is revoked, counts as none (the stored row stays, KONZEPT
    E-66). The role is the one that places by hand (`agent_hub.platform.pause.OPERATOR_ROLES`, checked by
    `agent_hub.platform.fleet.is_admin`, imported here because that module imports this one)."""
    from agent_hub.platform.fleet import is_admin  # noqa: PLC0415 - fleet imports this module
    from agent_hub.platform.pause import OPERATOR_ROLES  # noqa: PLC0415 - pause imports fleet

    row = connection.execute(TASK_PIN_SQL, (task_id,)).fetchone()
    if row is None or row[0] is None or row[2] is None or not is_admin(connection, row[2], OPERATOR_ROLES):
        return None
    return Pin(str(row[0]), None if row[1] is None else str(row[1]))


def pinned_tasks(connection: Connection, tasks: Iterable[UUID]) -> set[UUID]:
    """The tasks among `tasks` with a `task_pin`, in one statement (ADR-1191: `GET /v1/device/state` read two per main
    session with a stored VM)."""
    wanted = set(tasks)
    return {row[0] for row in kept_reads.rows(connection, pinned_tasks_read(wanted))} if wanted else set()


def pinned_tasks_read(tasks: Iterable[UUID]) -> kept_reads.Read:
    """The read of `pinned_tasks`."""
    return kept_reads.Read(PINNED_TASKS_SQL, (uuid_array(sorted(set(tasks))), pin_roles()))


def pin_roles() -> list[str]:
    """The parameter of `PINNED`: the platform roles whose choice of a device and VM counts."""
    from agent_hub.platform.pause import OPERATOR_ROLES  # noqa: PLC0415 - pause imports fleet

    return list(OPERATOR_ROLES)


PINNED_FROM = (
    "hub.task t CROSS JOIN LATERAL (SELECT a.actor_id FROM hub.audit a WHERE a.task_id = t.id"
    " AND a.action = 'task.placement' AND a.result = 'ok' ORDER BY a.seq DESC LIMIT 1) a"
)
PINNED = (
    "t.placement_device_id IS NOT NULL"
    " AND EXISTS (SELECT 1 FROM hub.platform_role r WHERE r.user_id = a.actor_id AND r.role = ANY(%s)"
    " AND r.revoked_seq IS NULL)"
)
"""The condition of `task_pin` over `PINNED_FROM`, with the parameter `pin_roles`; also for the VM a device reports
(`agent_hub.outbox.handlers_session`)."""
PINNED_TASKS_SQL = f"SELECT t.id FROM {PINNED_FROM} WHERE t.id = ANY(%s::uuid[]) AND {PINNED}"
"""`TASK_PIN_SQL` with the role of `task_pin` for many tasks (`pinned_tasks`): per task the same probe of
`audit_task_action`."""


def preference(
    connection: Connection, task: UUID | str, pin: Pin | None, owner: UUID | str | None, now: datetime
) -> Pin | None:
    """The device a session of `task` prefers: the operator's choice `pin` when there is one, else the device that
    keeps the sealed state of the task's parked hosted orchestrator (ADR-940 section 7, `agents.orchestrator` step 7):
    only there the next main session is connected again without the owner. A preference like every chosen device,
    never the only candidate (rule E-78 point 6)."""
    if pin is not None or owner is None:
        return pin
    from agent_hub.agents import orchestrator  # noqa: PLC0415 - it reads the session modules, which place here

    kept = orchestrator.parked_device(connection, UUID(str(task)), UUID(str(owner)), now)
    return None if kept is None else Pin(str(kept), None)


def decide(
    connection: Connection,
    wg_id: UUID | str,
    now: datetime,
    online_seconds: int,
    *,
    pin: Pin | None = None,
    owner: UUID | str | None = None,
    task: UUID | str | None = None,
    runtime: str | None = None,
    model: bool = False,
) -> Decision:
    """The scheduler's decision for a new session of the workgroup (module docstring); `task` and `runtime` as for
    `inputs`; `model`: the task's model is chosen (`task_model`, `with_model`). The disk reservations are read once,
    after the placement lock (`refreshed`): nothing before it judges them (`reserved_now`)."""
    found = for_model(
        connection,
        inputs(
            connection, wg_id, now, online_seconds, pin=pin, owner=owner, task=task, runtime=runtime, reserved_now=False
        ),
        model,
    )
    if found.runtime is not None:
        return no_runtime(found.runtime)
    if not found.candidates:
        return without_device(connection, wg_id)
    # ADR-940 section 5: a monitor's session only where its check's key epochs are held (`with_monitor_keys`)
    keyed = with_monitor_keys(connection, found.candidates, wg_id, task)
    # task 01a29cae: only where the session can open a subscription it may run on, while a device can
    return choose_reaching(
        connection, refreshed(connection, keyed), wg_id, owner, task=task, now=now, preferred=found.preferred
    )
