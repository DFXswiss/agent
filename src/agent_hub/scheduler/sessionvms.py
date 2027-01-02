"""The session VMs of a workgroup that can take one more session (ADR-3028, 03-api.md section 4.6.2).

A new session goes into a running session VM of its workgroup and of its program first; only a session no such VM can
take needs a new one and is charged one. This module says which VMs can:

- **the workgroup** is a boundary that never opens: `read` returns the VMs of one workgroup and no other;
- **the program** (`PROGRAM_SQL`): a VM belongs to the program of its sessions that have not ended, the suspended ones
  included, because they come back to it (`core.Vm.programs`). A VM without a session takes either program, one that
  holds two programs takes no new session of either until it holds one;
- **the room** (`agent_hub.scheduler.sessionroom.takes`): the VM's newest sample and the samples of its sessions, less
  what the sessions placed there since will use. A sample counts for `FRESH`. A VM younger than that has none yet and is
  judged by its size; any other VM without one takes nothing, because its room is not known;
- **the size**: a VM of another size than the workgroup's session VM takes no new session (ADR-1085);
- **not refused**: a VM whose device refused a session the hub named it for takes none for `REFUSED_FOR`, so a session
  never comes back at once to a VM the runner cannot use;
- a VM its device reports outdated (`hub.vm.upgrade`) drains for its replacement: it takes a session only where no new
  VM can be had (`core.Vm.outdated`);
- in a **test workgroup** (ADR-112, `hub.wg_vm_policy.vm_per_task`) every task has a VM of its own: only a child joins,
  and only its parent's VM;
- **a VM that went away** (deleted or replaced): its open sessions count on the next VM the hub named for them
  (`agent_hub.scheduler.vmnames.follow`) before their device reports them there. A suspended one gives that VM its
  program and takes room only when another such session is named (`read`, `following`), as it takes none on the VM it
  rests on: otherwise resting tasks would close a running VM that is idle. Once it resumes it takes its room.

`read` gives the placement all of them (`agent_hub.scheduler.load.candidates`); `join` names the one VM a session joins
on the device chosen for it. Its caller holds the global audit lock, as every writer of a session's device does - also
the registration of a child bound to its parent's device, which takes no placement lock
(`agent_hub.scheduler.occupancy`, "Lock order") -, and writes the answer beside the device (`hub.session.join_vm_id`),
so the next one counts the session on that VM, and no booking of the device charges it a VM. NULL: the session needs a
new or a restarted VM, which `agent_hub.scheduler.vmnames` names (`hub.session.named_vm_id`, ADR-5880).

A session placed on a device without a named VM is **awaited** there until its VM is ready, for `AWAIT` at most - the
time the runner lets another start of the workgroup wait for the VM it makes (`agent_runner.vm.lifecycle.JOIN_WAIT_S`):
the next sessions of its program join that VM instead of asking for one more (`core.Candidate.awaiting`). The time
counts from the **oldest** session of the program that waits there: a session that joins the awaited VM waits for the
same one and starts no time of its own. Otherwise each new session kept a VM on its way that never came, and starts
piled up on a full device while another one was free (2026-12-30). Once it is over the device is judged by its real
room, so the next session goes where a VM can be made or waits in the queue.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.agents.combinations import CLAUDE_CODE
from agent_hub.scheduler import occupancy, sessionroom
from agent_hub.scheduler.core import OTHER, RUNNING, STOPPED, Vm, best_vm

FRESH = timedelta(seconds=60)
"""How long a sample of a VM or a session counts: the monitoring's bound of a fresh sample (`agent_hub.monitoring.read.
STALE_SECONDS`, which imports this area; `tests/platform/hub/scheduler/test_sessionvms.py` keeps the two equal)."""
AWAIT = timedelta(seconds=30)
"""How long after the oldest session placed without a named VM a VM is taken to be on its way that others can join."""
REFUSED_FOR = timedelta(seconds=120)
"""How long a VM takes no session after its device refused one the hub named it for."""
STARTING = (
    "requested",
    "vm_assigning",
    "vm_ready",
    "sandbox_ready",
    "agent_starting",
    "prompt_delivering",
    "resuming",
)
"""The states in which a session's agent may not have loaded yet (the runner's `agent_runner.vm.room.STARTING`)."""
MIB = 1024 * 1024
_OCCUPYING = ", ".join(f"'{state}'" for state in occupancy.OCCUPYING)
UNUSABLE = ("capacity_exhausted", "vm_start_failed", "guest_unreachable", "vm_set_aside")
"""The failure reasons of a session with which its device says that the VM the hub named for it could not take it: no
room, or the VM did not start or answer. The device only reports; the hub names another VM for the next attempt."""
_UNUSABLE = ", ".join(f"'{reason}'" for reason in UNUSABLE)


def program_sql(session: str) -> str:
    """SQL: the program the session `session` runs: its own combination (ADR-1882), else its task's pin (ADR-1027), else
    the first program."""
    return (
        f"COALESCE((SELECT sc.agent_program FROM hub.session_combination sc WHERE sc.session_id = {session}.id),"
        f" (SELECT tc.agent_program FROM hub.task_combination tc WHERE tc.task_id = {session}.task_id),"
        f" '{CLAUDE_CODE}')"
    )


_PROGRAM = f"coalesce(sc.agent_program, tc.agent_program, '{CLAUDE_CODE}')"
_COMBINATIONS = (
    " LEFT JOIN hub.session_combination sc ON sc.session_id = s.id"
    " LEFT JOIN hub.task_combination tc ON tc.task_id = s.task_id"
)
"""`_PROGRAM` is `program_sql` of a session `s` joined with these two tables, for the statement that reads many."""


def foreign_sql(vm: str, session: str) -> str:
    """SQL: the VM `vm` belongs to another device or another workgroup than the session `session`, so it is never named
    for it and never served as its order."""
    return f"({vm}.device_id <> {session}.device_id OR {vm}.wg_id IS DISTINCT FROM {session}.wg_id)"


def retired_sql(vm: str) -> str:
    """SQL: the VM `vm` is deleted or replaced by another one."""
    return f"({vm}.state = 'deleted' OR {vm}.replaced_by IS NOT NULL)"


def _refused_sql(vm_id: str) -> str:
    """SQL: a session named for the VM `vm_id` failed within `REFUSED_FOR` because of it, also for a VM that does not
    exist (`session_named_failed`; `OFFSET 0` keeps it one probe per VM)."""
    return (
        f"EXISTS (SELECT 1 FROM hub.session r WHERE r.named_vm_id = {vm_id} AND r.named_vm_id IS NOT NULL"
        f" AND r.state = 'failed' AND r.ended_at > %(refused)s AND r.state_reason IN ({_UNUSABLE}) OFFSET 0)"
    )


_ON_WAY = (
    "'named', s.named_vm_id, 'task', s.task_id, 'per_task',"
    " coalesce((SELECT p.vm_per_task FROM hub.wg_vm_policy p WHERE p.wg_id = %(wg)s), false),"
    f" 'usable', NOT EXISTS (SELECT 1 FROM hub.vm g WHERE g.id = s.named_vm_id AND ({retired_sql('g')}"
    f" OR {foreign_sql('g', 's')})) AND NOT {_refused_sql('s.named_vm_id')}, 'program', " + program_sql("s")
)
"""The JSON fields of a session `s` on its way to the VM the hub named for it. `usable`: that VM takes further ones."""


def _statement(fresh: str, sample: str) -> str:
    """The statement of `read`; `sample` joins the newest fresh sample `m` of a session `s`, `fresh` is the part of the
    WITH list it needs."""
    return (
        "WITH live AS MATERIALIZED (SELECT * FROM hub.vm WHERE wg_id = %(wg)s AND state <> 'deleted'"
        f" AND (%(device)s::uuid IS NULL OR device_id = %(device)s::uuid)),{fresh}"
        # the sessions on the VMs now, each with its newest sample
        f" work AS (SELECT s.vm_id, json_agg(json_build_array(s.task_id, {_PROGRAM}, s.state, m.mem_used_bytes,"
        f" m.entity_id IS NOT NULL)) AS list FROM live JOIN hub.session s ON s.vm_id = live.id{_COMBINATIONS}{sample}"
        f" WHERE s.vm_id IS NOT NULL AND s.state IN ({_OCCUPYING}) GROUP BY s.vm_id),"
        # the programs of the suspended ones, which come back to their VM (`session_vm_suspended`)
        f" back AS (SELECT s.vm_id, array_agg(DISTINCT {_PROGRAM}) AS list"
        f" FROM live JOIN hub.session s ON s.vm_id = live.id{_COMBINATIONS}"
        " WHERE s.vm_id IS NOT NULL AND s.state = 'suspended' GROUP BY s.vm_id)"
        " SELECT v.device_id::text, v.id, json_build_object('state', v.state, 'disk', coalesce(v.disk_gib, 0),"
        " 'cpus', v.cpus, 'memory', v.memory_mib, 'outdated', v.upgrade IS NOT NULL,"
        " 'sized', v.cpus = w.session_vm_cpus, 'per_task', coalesce(p.vm_per_task, false),"
        " 'young', coalesce(v.taken_at, v.created_at) > %(fresh)s,"
        " 'available', l.guest_mem_available_bytes, 'load', l.load1, 'some', l.mem_psi_some_avg60,"
        " 'full', l.mem_psi_full_avg60, 'sessions', work.list, 'suspended', back.list,"
        # a refusal of a session named for the VM; one that is replaced already takes no session either
        f" 'refused', v.replaced_by IS NOT NULL OR {_refused_sql('v.id')})"
        " FROM live v JOIN hub.wg w ON w.id = v.wg_id LEFT JOIN hub.wg_vm_policy p ON p.wg_id = v.wg_id"
        " LEFT JOIN hub.metric_latest l ON l.entity_kind = 'vm' AND l.entity_id = v.id AND l.ts > %(fresh)s"
        " LEFT JOIN work ON work.vm_id = v.id LEFT JOIN back ON back.vm_id = v.id"
        # the sessions on their way to a VM the hub named, and the ones whose own new VM others wait for (`AWAIT`)
        " UNION ALL SELECT s.device_id::text, NULL, json_build_object('join', s.join_vm_id, 'follows', false,"
        f" 'rests', false, 'late', coalesce(s.placed_at, s.created_at) <= %(await)s, {_ON_WAY})"
        " FROM hub.session s WHERE s.device_id IS NOT NULL AND s.wg_id = %(wg)s AND s.vm_id IS NULL"
        " AND s.state IN ('requested', 'vm_assigning')"
        " AND (%(device)s::uuid IS NULL OR s.device_id = %(device)s::uuid)"
        # the sessions of a VM that went away, on their way to the next one the hub named (`session_named_next`)
        " UNION ALL SELECT s.device_id::text, NULL, json_build_object('join', NULL, 'follows', true,"
        f" 'rests', s.state = 'suspended', 'late', false, {_ON_WAY})"
        " FROM hub.session s WHERE s.ended_at IS NULL AND s.vm_id IS NOT NULL AND s.named_vm_id <> s.vm_id"
        " AND s.wg_id = %(wg)s AND s.device_id IS NOT NULL"
        " AND (%(device)s::uuid IS NULL OR s.device_id = %(device)s::uuid)"
        f" AND EXISTS (SELECT 1 FROM hub.vm o WHERE o.id = s.vm_id AND {retired_sql('o')})"
    )


STATEMENT = _statement(
    " sampled AS MATERIALIZED (SELECT jsonb_object_agg(entity_id, mem_used_bytes) AS used FROM hub.metric_latest"
    " WHERE entity_kind = 'session' AND ts > %(fresh)s AND ts <= 'infinity'),",
    " LEFT JOIN LATERAL (SELECT s.id::text AS entity_id, ((SELECT used FROM sampled) ->> s.id::text)::bigint"
    " AS mem_used_bytes WHERE (SELECT used FROM sampled) ? s.id::text) m ON true",
)
DEVICE_STATEMENT = _statement(
    "",
    " LEFT JOIN hub.metric_latest m ON m.entity_kind = 'session' AND m.entity_id = s.id::text AND m.ts > %(fresh)s",
)
"""The session VMs of a workgroup with what is known of each, and its sessions that have a device and no VM yet, in one
statement: `STATEMENT` of every device, `DEVICE_STATEMENT` of one (`device`). The VMs come by `vm_wg`, their sessions by
`session_vm_occupying` and `session_vm_suspended`, the refusals by `session_named_failed`, the pending sessions by
`session_vm_pending`, those of a VM that went away by `session_named_next`. The samples of the sessions of one device
come by the primary key of `metric_latest`, those of every device from its fresh rows read once
(`metric_latest_recent`): thousands of single probes by a text key took more than half of the statement. Their upper bound `infinity` excludes nothing: with a lower bound alone the plan for all
values, which a registration takes (`agent_hub.operations.rehearsal.KEEP_PLANS`), expects a third of the table and may
read it whole, as in `agent_hub.central.device_state.ROUTED`. They are one object by session ID, built once, and each
session looks its own sample up by the key: joined as rows, a plan that expected too few of them compared every session
with every sample (3,600 of each: 1 s), whatever the bounds said to it. The runner names a session's VM with its
transition to `vm_ready`, so only a session before that state has none."""


@dataclass(frozen=True)
class OnWay:
    """A session on its way to the VM the hub named for it (`agent_hub.scheduler.vmnames`), which is made or restarted
    for it: one placed on a device whose VM is not known yet and that joins no running one, or one whose VM went
    away."""

    vm_id: str
    program: str
    task_id: str
    late: bool = False
    """The oldest session of its program waits there for `AWAIT` or longer."""
    usable: bool = True
    """That VM takes further sessions: it is not deleted, replaced, another device's or another workgroup's, and its
    device refused no session for it within `REFUSED_FOR`, whether it exists or not."""


@dataclass(frozen=True)
class Found:
    """The answer of `read`."""

    vms: dict[str, list[Vm]] = field(default_factory=dict)
    """The live VMs of the workgroup by device, ordered by VM ID."""
    awaiting: dict[str, dict[str, int]] = field(default_factory=dict)
    """By device and program the sessions placed there that wait for a VM of their own; none of a program whose oldest
    one waits `AWAIT` or longer (module docstring)."""
    per_task: bool = False
    """The workgroup is a test workgroup: every VM belongs to one task."""
    on_way: dict[str, list[OnWay]] = field(default_factory=dict)
    """By device the sessions whose named VM is made or restarted for them, in no order."""


def _figures(body: Mapping[str, Any], joining: int) -> sessionroom.Figures | None:
    """What the hub knows of a VM's room with `joining` sessions on their way; None when nothing is known of it."""
    sessions = body["sessions"] or []
    size = (int(body["cpus"] or 0), int(body["memory"] or 0))
    if body["available"] is None:
        return sessionroom.unsampled(*size, len(sessions) + joining) if body["young"] else None
    tasks: dict[str, tuple[int, int]] = {}
    pending = joining
    for task, _program, state, used, sampled in sessions:
        mib = int(used or 0) // MIB
        if sampled:
            before = tasks.get(str(task), (0, 0))
            tasks[str(task)] = (before[0] + mib, before[1] + 1)
        if not sampled or (state in STARTING and mib < sessionroom.PENDING_MIB):
            pending += 1
    return sessionroom.Figures(
        cpus=size[0],
        memory_mib=size[1],
        available_mib=int(body["available"]) // MIB,
        load1=float(body["load"] or 0),
        pressure_some=float(body["some"] or 0),
        pressure_full=float(body["full"] or 0),
        tasks=tasks,
        pending=pending,
    )


def _vm(vm_id: str, body: Mapping[str, Any], joining: list[str], resting: list[str]) -> Vm:
    """One VM of the statement with the programs of the sessions on their way to it (`joining`) and of the suspended
    ones that come back to it although another VM was theirs (`resting`)."""
    sessions = body["sessions"] or []
    state = body["state"] if body["state"] in (RUNNING, STOPPED) else OTHER
    figures = _figures(body, len(joining))
    usable = state == RUNNING and body["sized"] and not body["refused"] and not body["per_task"]
    count = len(sessions) + len(joining)
    target = sessionroom.OPEN_TARGETS.get((int(body["cpus"] or 0), int(body["memory"] or 0)))
    return Vm(
        vm_id,
        state,
        len(sessions),
        int(body["disk"]) * 1024,
        programs=frozenset([str(row[1]) for row in sessions] + joining + resting + list(body["suspended"] or [])),
        room=bool(usable) and figures is not None and sessionroom.takes(figures),
        outdated=bool(body["outdated"]),
        restarts=state == STOPPED and bool(body["sized"]) and not body["refused"] and not body["per_task"],
        # as the hub's order of the running VMs (ADR-1872): the fullest below the soft target, then the least full
        place=(0, -count) if target is None or count < target else (1, count),
    )


def _coming(bodies: list[Mapping[str, Any]], following: bool) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """By VM the programs of the sessions on their way to it, which take its room there, and of the suspended ones that
    come back to it (`_vm`); with `following` those take room as well. `read` looks up the live VMs alone."""
    joining: dict[str, list[str]] = {}
    resting: dict[str, list[str]] = {}
    for body in bodies:
        there = resting if body["rests"] and not following else joining
        there.setdefault(body["join"] or body["named"], []).append(body["program"])
    return joining, resting


def read(
    connection: Any, wg_id: UUID | str, now: datetime, *, device: UUID | str | None = None, following: bool = False
) -> Found:
    """The live session VMs of the workgroup and what waits for one (module docstring), of every device or of
    `device`. `following`: for the next VM of a session whose VM went away, so the suspended sessions named there the
    same way take room as well."""
    rows = connection.execute(
        STATEMENT if device is None else DEVICE_STATEMENT,
        {"wg": wg_id, "device": device, "fresh": now - FRESH, "refused": now - REFUSED_FOR, "await": now - AWAIT},
    ).fetchall()
    found = Found(per_task=any(body["per_task"] for _device, _vm_id, body in rows))
    waiting = [(device_id, body) for device_id, vm_id, body in rows if vm_id is None]
    joining, resting = _coming([body for _device, body in waiting], following)
    late: set[tuple[str, str]] = set()
    for device_id, body in waiting:
        if body["follows"] or body["join"] is not None:
            continue
        programs = found.awaiting.setdefault(device_id, {})
        programs[body["program"]] = programs.get(body["program"], 0) + 1
        if body["late"]:
            late.add((device_id, body["program"]))
    for device_id, program in late:
        del found.awaiting[device_id][program]  # the VM on its way did not come: nobody joins it any more
    for device_id, body in waiting:
        if body["join"] is not None or body["named"] is None:
            continue
        overdue = not body["follows"] and (device_id, body["program"]) in late
        found.on_way.setdefault(device_id, []).append(
            OnWay(body["named"], body["program"], str(body["task"]), late=overdue, usable=bool(body["usable"]))
        )
    for device_id, vm_id, body in sorted((row for row in rows if row[1] is not None), key=lambda row: row[1]):
        found.vms.setdefault(device_id, []).append(_vm(vm_id, body, joining.get(vm_id, []), resting.get(vm_id, [])))
    if found.per_task:
        found.awaiting.clear()  # the VM on its way is the other task's own
    return found


def program_of(connection: Any, task_id: UUID | str, session_id: UUID | str | None = None) -> str:
    """The program a session of the task runs (`program_sql`), of `session_id` with its own combination."""
    row = connection.execute(
        "SELECT " + program_sql("s") + " FROM (SELECT %s::uuid AS id, %s::uuid AS task_id) s", (session_id, task_id)
    ).fetchone()
    return str(row[0])


def join(
    connection: Any,
    wg_id: UUID | str,
    device: UUID | str,
    program: str,
    now: datetime,
    *,
    parent_vm: str | None = None,
) -> str | None:
    """The running VM on `device` a new session of `program` joins (module docstring), None when it needs a new one or a
    restarted one. `parent_vm`: the VM of the parent of a child that stays on its parent's device, taken first while it
    has room; in a test workgroup the only one, whatever its room (it is the task's alone)."""
    found = read(connection, wg_id, now, device=device)
    vms = found.vms.get(str(device), [])
    if found.per_task:
        return parent_vm if any(vm.vm_id == parent_vm for vm in vms) else None
    chosen = best_vm(vms, program, first=parent_vm)
    return None if chosen is None else chosen.vm_id
