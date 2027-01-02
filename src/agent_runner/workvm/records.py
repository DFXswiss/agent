"""Work VM rows of the runner store (docs/platform/spec/13-work-vm.md section 8, migration 0012).

`runner.workvm` holds one row per work VM the runner created (scope `task`, `session`, `run` for the fresh VM of one
test run, migration 0022, `browser` for the VM of a platform browser session, migration 0028, or `placed` for one the
hub placed here for a session of any device, migration 20261226000101); the partial unique
indexes make "one live task VM per task", "one live session VM per session" and "one VM per slot that is not stopped"
(migration 0042: a stopped VM keeps its disk but gives its slot back) database rules. `runner.workvm_wait` mirrors the
requests that wait for a slot (for `agent-runner status`).
`runner.workvm_mirror` keeps the SHA-256 manifest of the workspace files last mirrored into a VM (per VM, session and
root directory), so the next mirror sends only changed files. `runner.workvm_image` lists the work images (`ready`: the
newest one is cloned).

A work VM the hub placed on another device (`WorkVm.remote_placement`, migration `20261226224858_workvm_placed`,
`agent_runner.workvm.placed_source`) is a row of its session's device as well, without a slot (`NO_SLOT`), RAM or disk
of this device: `live` and every figure of the device's slots, memory and disk leave it out, `placed` names only such
VMs, `every` both kinds; the lookups of one VM or of a scope (`get`, `for_scope`, `for_session`) find both.
`runner.workvm_placement_end` keeps the end of a placement that has no such row until the hub took it.
`runner.workvm_unheard` keeps a failure of a VM its session did not get for the next call (`manager.UnheardStore`).
On the device that runs it, the row names the placement in `placement` (migration
`20261227194730_workvm_kept_placement`), so the disk of a stopped one is found again after a restart, and in
`kept_until` until when the hub has the disk kept (migration `20261228081500_workvm_kept_until`, `named`). `disk_proof`
says why the disk may go without that time, and `started_attempt` which start of it the hub may have counted last
(migration `20261228101500_workvm_disk_proof`). The row of its session's device keeps in `remote_resumed_at` the newest
resume the hub named.

All queries take the daemon's `psycopg_pool.AsyncConnectionPool` (`db`). Column names in `update` are keyword names
of the code, never input.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import AsyncIterator, Callable, Collection, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg
from psycopg.rows import dict_row

from agent_runner.errors import RunnerError
from agent_runner.vm.capacity import vm_footprint_mib
from agent_runner.vm.diskfit import start_gib

NO_SLOT = -1
"""`WorkVm.slot` of a VM the hub placed on another device: it holds no slot here (the column is NULL)."""
COLUMNS = (
    f"id, lima_name, coalesce(slot, {NO_SLOT}) AS slot, scope, task_id::text AS task_id,"
    " session_id::text AS session_id,"
    " requested_by::text AS requested_by, implicit, org_id::text AS org_id,"
    " wg_id::text AS wg_id, owner_id::text AS owner_id, size, cpus, memory_mib, disk_gib, image, state, created_at,"
    " last_used_at, stopped_at, triggered_by::text AS triggered_by, remote_placement::text AS remote_placement,"
    " remote_target::text AS remote_target, remote_ticket, placement::text AS placement, remote_resumed_at,"
    " kept_until, disk_proof, started_attempt"
)
INSERT = (
    "INSERT INTO runner.workvm (id, lima_name, slot, scope, task_id, session_id, requested_by, implicit, org_id, wg_id,"
    " owner_id, size, cpus, memory_mib, disk_gib, image, state, created_at, last_used_at, stopped_at, triggered_by,"
    f" remote_placement, remote_target, remote_ticket, remote_key, remote_resumed_at)"
    f" VALUES ({', '.join(['%s'] * 26)})"
    f" RETURNING {COLUMNS}"
)
"""One row of `_values`."""
HERE = "remote_placement IS NULL"
"""The rows of the VMs on this device (module docstring)."""
LIVE_STATES = ("starting", "running", "stopping", "stopped", "deleting")
MEMORY_STATES = ("starting", "running", "stopping", "deleting")
"""States in which a work VM holds its RAM (a stopped VM gives it back, 05-runner.md section 3.4)."""
SLOT_STATES = MEMORY_STATES
"""States in which a work VM holds its slot (a stopped VM gives it back, 05-runner.md section 3.7, migration 0042)."""
UNSTARTED = "unstarted"
"""`WorkVm.disk_proof`: no `started` was sent to the hub for the VM, so it never served its placement."""
ENDED = "ended"
"""`WorkVm.disk_proof`: the hub ended the placement; it never lives again."""
GONE = "gone"
"""`WorkVm.disk_proof`: Lima has the instance no more, confirmed by `manager.WorkVms.instance_held`."""


@dataclass(frozen=True)
class WorkVm:
    id: str
    lima_name: str
    slot: int
    scope: str
    task_id: str
    session_id: str | None
    requested_by: str
    implicit: bool
    org_id: str
    wg_id: str
    owner_id: str | None
    size: str | None
    """The former size name of a row from before the sizes in cores (`standard`, `large`, `xlarge`); None for every
    new row: `cpus`, `memory_mib` and `disk_gib` are the VM's size (`agent_runner.vm_size`)."""
    cpus: int
    memory_mib: int
    disk_gib: int
    image: str
    state: str
    created_at: datetime
    last_used_at: datetime
    stopped_at: datetime | None
    triggered_by: str | None = None
    """The person whose turn requested the VM (ADR-083 section 2, migration 0026); None when unknown."""
    remote_placement: str | None = None
    """The hub's placement of a VM on another device (module docstring); None: the VM is on this device."""
    remote_target: str | None = None
    """The device that holds a placed VM."""
    remote_ticket: str | None = None
    """The ticket of the start of a placed VM: its polls answer the placement (`placed_source`)."""
    placement: str | None = None
    """The placement of a VM the hub placed on this device (scope `placed`, `placed_target`)."""
    remote_resumed_at: str | None = None
    """The newest resume the hub named for a placed VM, None before the first one: what its stops and resumes name
    (`placed_source`)."""
    kept_until: datetime | None = None
    """Until when the hub has this device keep the disk of its `placement`, in the hub's own words (`named`); None: the
    hub named no time that holds now."""
    disk_proof: str | None = None
    """Why the disk of its `placement` may go whatever the time says: `UNSTARTED`, `ENDED` or `GONE`; None: no reason is
    known, so only `kept_until` ends it (`manager.WorkVms._disk_goes`)."""
    started_attempt: str | None = None
    """The newest attempt of its `placement` whose `started` was sent or that the hub called running, '' for the first
    start; None: none by a runner that knows the column."""


async def _rows(db: Any, query: str, params: tuple[Any, ...] | Mapping[str, Any] = ()) -> list[dict[str, Any]]:
    async with db.connection() as conn:
        cursor = conn.cursor(row_factory=dict_row)
        await cursor.execute(query, params)
        return list(await cursor.fetchall())


async def get(db: Any, workvm_id: str) -> WorkVm | None:
    rows = await _rows(db, f"SELECT {COLUMNS} FROM runner.workvm WHERE id = %s", (workvm_id,))
    return WorkVm(**rows[0]) if rows else None


async def for_scope(db: Any, *, task_id: str, session_id: str | None) -> WorkVm | None:
    """The live VM of the session (scope `session`) when `session_id` is given, else the live task VM."""
    if session_id is not None:
        query = (
            f"SELECT {COLUMNS} FROM runner.workvm WHERE scope = 'session' AND session_id = %s AND state <> 'deleted'"
        )
        rows = await _rows(db, query, (session_id,))
    else:
        query = f"SELECT {COLUMNS} FROM runner.workvm WHERE scope = 'task' AND task_id = %s AND state <> 'deleted'"
        rows = await _rows(db, query, (task_id,))
    return WorkVm(**rows[0]) if rows else None


async def for_session(db: Any, *, task_id: str, session_id: str) -> WorkVm | None:
    """The VM a session's commands use: its own session VM when it has one, else the task VM."""
    own = await for_scope(db, task_id=task_id, session_id=session_id)
    return own if own is not None else await for_scope(db, task_id=task_id, session_id=None)


async def keeps_own_scope(db: Any, session_id: str) -> bool:
    """Whether the session works in the scope of its own session VM although that VM may be gone: its newest own VM is
    live, or it ended by itself, not because the session gave it back (`released`, `leave_own_scope`). A start that
    failed or was cut off before its VM ran does not count; a VM of the warm pool nobody used yet does."""
    rows = await _rows(
        db,
        "SELECT state <> 'deleted' OR delete_reason IS DISTINCT FROM 'released' AS kept FROM runner.workvm"
        " WHERE scope = 'session' AND session_id = %s"
        " AND (state <> 'deleted' OR last_used_at > created_at OR delete_reason NOT IN ('failed', 'restart'))"
        " ORDER BY created_at DESC, id LIMIT 1",
        (session_id,),
    )
    return bool(rows and rows[0]["kept"])


async def leave_own_scope(db: Any, session_id: str) -> None:
    """The session chose the task VM: its own VMs that ended count as `released` from now on (`keeps_own_scope`), also
    after a restart. The log line of each deletion keeps why it ended."""
    await _rows(
        db,
        "UPDATE runner.workvm SET delete_reason = 'released' WHERE scope = 'session' AND session_id = %s"
        " AND state = 'deleted' AND delete_reason IS DISTINCT FROM 'released' RETURNING id",
        (session_id,),
    )


async def live(db: Any, *states: str) -> list[WorkVm]:
    """The work VMs on this device not deleted (only the given states when any), oldest first."""
    return await _not_deleted(db, HERE, states)


async def placed(db: Any, *states: str) -> list[WorkVm]:
    """The sessions' work VMs on other devices, as `live`."""
    return await _not_deleted(db, "remote_placement IS NOT NULL", states)


async def at_placement(db: Any, placement: str) -> WorkVm | None:
    """The newest VM on this device of a placement the hub made here, not deleted (`placed_target`)."""
    rows = await _rows(
        db,
        f"SELECT {COLUMNS} FROM runner.workvm WHERE placement = %s AND state <> 'deleted'"
        " ORDER BY created_at DESC, id LIMIT 1",
        (placement,),
    )
    return WorkVm(**rows[0]) if rows else None


async def every(db: Any, *states: str) -> list[WorkVm]:
    """The sessions' work VMs wherever they run, as `live`."""
    return await _not_deleted(db, "true", states)


async def _not_deleted(db: Any, where: str, states: tuple[str, ...]) -> list[WorkVm]:
    query = f"SELECT {COLUMNS} FROM runner.workvm WHERE state <> 'deleted' AND {where}"
    params: tuple[Any, ...] = ()
    if states:
        query += " AND state = ANY(%s)"
        params = (list(states),)
    rows = await _rows(db, query + " ORDER BY created_at, id", params)
    return [WorkVm(**row) for row in rows]


ENDED_LIMIT = 500
"""Rows `ended_since` returns at most per call (a sampling round)."""


async def ended_since(
    db: Any, since: datetime, excluded: Sequence[str] = (), limit: int = ENDED_LIMIT
) -> tuple[list[WorkVm], datetime | None]:
    """The work VMs of this device deleted after `since` of every scope but `excluded`, oldest first, at most `limit`
    (the one sample of state `deleted` of a work VM that ended, `agent_runner.metrics.workvm._ended`), and the deletion
    time of the last one returned when the list was cut there (None when it holds every such VM): the next call goes on
    from that time. A row is `deleted` only once its instance is confirmed gone: Lima deleted it or its slot account
    was retired (`WorkVms._remove`), or it was never cloned (`WorkVms._give_back`); a failed deletion stays `deleting`
    or `stopped` and is never returned."""
    query = (
        f"SELECT {COLUMNS}, deleted_at AS ended_at FROM runner.workvm WHERE state = 'deleted' AND scope <> ALL(%s)"
        f" AND deleted_at > %s AND {HERE} ORDER BY deleted_at, id LIMIT %s"
    )
    rows = await _rows(db, query, (list(excluded), since, limit + 1))
    cut = len(rows) > limit
    rows = rows[:limit]
    last = rows[-1]["ended_at"] if cut and rows else None
    return [WorkVm(**{key: value for key, value in row.items() if key != "ended_at"}) for row in rows], last


def _values(vm: WorkVm, remote_key: bytes | None = None) -> tuple[Any, ...]:
    return (
        vm.id,
        vm.lima_name,
        vm.slot if vm.remote_placement is None else None,
        vm.scope,
        vm.task_id,
        vm.session_id,
        vm.requested_by,
        vm.implicit,
        vm.org_id,
        vm.wg_id,
        vm.owner_id,
        vm.size,
        vm.cpus,
        vm.memory_mib,
        vm.disk_gib,
        vm.image,
        vm.state,
        vm.created_at,
        vm.last_used_at,
        vm.stopped_at,
        vm.triggered_by,
        vm.remote_placement,
        vm.remote_target,
        vm.remote_ticket,
        remote_key,
        vm.remote_resumed_at,
    )


async def insert(db: Any, vm: WorkVm, *, remote_key: bytes | None = None) -> WorkVm:
    """Insert a row (`remote_key`: the sealed call key of a placed VM); a second live VM of the scope or the slot
    raises `workvm_exists`."""
    try:
        rows = await _rows(db, INSERT, _values(vm, remote_key))
    except psycopg.errors.UniqueViolation:
        raise RunnerError("workvm_exists") from None
    return WorkVm(**rows[0])


async def remote_key(db: Any, workvm_id: str) -> bytes | None:
    """The sealed call key of a placed VM (`placed_source`); None once the VM is deleted."""
    rows = await _rows(db, "SELECT remote_key FROM runner.workvm WHERE id = %s", (workvm_id,))
    return bytes(rows[0]["remote_key"]) if rows and rows[0]["remote_key"] is not None else None


async def forget_placed(db: Any, workvm_id: str, state: str = "starting") -> None:
    """Remove the row of a placed VM that never started: the hub gave its placement up and grants the start to this
    device, whose VM takes the ID (`placed_source.PlacedSource.moved_here`). `state` `deleted`: the start ended there
    first, and its caller asks for this device under the same ID (`manager.WorkVms.obtain`)."""
    await _rows(
        db,
        "DELETE FROM runner.workvm WHERE id = %s AND state = %s AND remote_placement IS NOT NULL RETURNING id",
        (workvm_id, state),
    )


async def delete_reason(db: Any, workvm_id: str) -> str | None:
    """The teardown reason recorded for the VM (set when its deletion began)."""
    rows = await _rows(db, "SELECT delete_reason FROM runner.workvm WHERE id = %s", (workvm_id,))
    return str(rows[0]["delete_reason"]) if rows and rows[0]["delete_reason"] is not None else None


async def mark(db: Any, task_id: str, session_ids: Collection[str]) -> None:
    """Write on the live session VMs of the sessions and on the live VM of their task that they go with an end for a
    move (`delete_reason`), wherever they run: the row then says over a restart of the daemon that a job in it is asked
    for first (`WorkVms.end_marks`)."""
    await _rows(
        db,
        "UPDATE runner.workvm SET delete_reason = 'session_ended' WHERE task_id = %s AND (scope = 'task'"
        " OR scope = 'session' AND session_id = ANY(%s::uuid[])) AND delete_reason IS NULL"
        " AND state IN ('starting', 'running', 'stopping', 'stopped') RETURNING id",
        (task_id, sorted(session_ids)),
    )


async def unmark(db: Any, vm: WorkVm) -> bool:
    """Take the teardown reason off a live VM (`delete_reason`) only while a session that stays may use it: the VM's own
    session, else any session of its task, that neither ended nor is ending, read under its lock in the transaction that
    takes the mark off (`staying`). False: nothing changed."""
    changed = 0
    async with staying(db, vm.task_id, session_id=vm.session_id) as (conn, found):
        if found:
            cursor = await conn.execute(
                "UPDATE runner.workvm SET delete_reason = NULL WHERE id = %s AND state IN ('running', 'stopped')"
                " AND delete_reason IS NOT NULL",
                (vm.id,),
            )
            changed = cursor.rowcount
    return changed > 0


async def update(db: Any, workvm_id: str, *, expect: Sequence[str] | None = None, **fields: Any) -> WorkVm | None:
    """Set columns of a row (only while it is in one of the `expect` states, when given); None: no such row."""
    names = sorted(fields)
    assignments = ", ".join(f"{name} = %s" for name in names)
    query = f"UPDATE runner.workvm SET {assignments} WHERE id = %s"
    params: tuple[Any, ...] = (*(fields[name] for name in names), workvm_id)
    if expect is not None:
        query += " AND state = ANY(%s)"
        params = (*params, list(expect))
    rows = await _rows(db, query + f" RETURNING {COLUMNS}", params)
    return WorkVm(**rows[0]) if rows else None


async def claim_stopped(db: Any, vm: WorkVm, reason: str) -> bool:
    """Mark a VM `deleting` only while it is still stopped since the stop `vm` names and the proof for its disk is the
    same (`claim_placed`); False: it is not any more."""
    rows = await _rows(
        db,
        "UPDATE runner.workvm SET state = 'deleting', delete_reason = %s"
        " WHERE id = %s AND state = 'stopped' AND stopped_at IS NOT DISTINCT FROM %s"
        " AND kept_until IS NOT DISTINCT FROM %s AND disk_proof IS NOT DISTINCT FROM %s RETURNING id",
        (reason, vm.id, vm.stopped_at, vm.kept_until, vm.disk_proof),
    )
    return bool(rows)


async def claim_placed(db: Any, vm: WorkVm, reason: str) -> bool:
    """Mark the VM of a placement `deleting` only while the proof `vm` was judged by still stands in its row; False: the
    hub said something else since, or its start began."""
    rows = await _rows(
        db,
        "UPDATE runner.workvm SET state = 'deleting', delete_reason = %s WHERE id = %s AND state <> 'deleted'"
        " AND kept_until IS NOT DISTINCT FROM %s AND disk_proof IS NOT DISTINCT FROM %s RETURNING id",
        (reason, vm.id, vm.kept_until, vm.disk_proof),
    )
    return bool(rows)


async def starts(db: Any, workvm_id: str, attempt: str) -> bool:
    """`started` of the attempt is about to be sent for this VM, so from now on the hub may count it as running: no
    proof and no time holds for its disk. False: the VM went meanwhile, or its placement ended."""
    rows = await _rows(
        db,
        "UPDATE runner.workvm SET kept_until = NULL, disk_proof = NULL, started_attempt = %s"
        " WHERE id = %s AND placement IS NOT NULL AND state NOT IN ('deleting', 'deleted')"
        f" AND coalesce(disk_proof, '{UNSTARTED}') = '{UNSTARTED}' RETURNING id",
        (attempt, workvm_id),
    )
    return bool(rows)


async def prove(db: Any, workvm_id: str, proof: str) -> None:
    """The disk of this one VM of a placement may go for `proof` (`UNSTARTED`, `GONE`): what was found of one VM says
    nothing of the next one of its placement, which may run already."""
    await _rows(
        db,
        "UPDATE runner.workvm SET disk_proof = %s"
        " WHERE id = %s AND placement IS NOT NULL AND state <> 'deleted' AND disk_proof IS NULL RETURNING id",
        (proof, workvm_id),
    )


async def ended(db: Any, placement: str) -> None:
    """The hub ended the placement (`ENDED`), and with it every VM of it here; that stands over every other proof."""
    await _rows(
        db,
        f"UPDATE runner.workvm SET disk_proof = '{ENDED}' WHERE placement = %s AND state <> 'deleted'"
        f" AND disk_proof IS DISTINCT FROM '{ENDED}' RETURNING id",
        (placement,),
    )


async def named(db: Any, placement: str, state: str, attempt: str, until: datetime | None) -> bool:
    """What the hub said of a living placement at `attempt`, in an order or an answer, for its disk. True only for a
    `stopped` that counts and whose time the row holds now: from then on that time may end the disk
    (`WorkVms.placed_heard`).

    - A word on an attempt before `started_attempt` is from before that start and says nothing.
    - `running`: no time and no proof counts.
    - `stopped`: that attempt is over, so its time counts.
    - Any other state names the time of the stop before the attempt. It may be older than a `started` whose answer never
      came, so it brings no time back; a time the row still has only moves on.

    Only a later time than the stored one changes the row. `started_attempt` is no more than the lower bound of what
    counts: a runner of before the column may have sent `started` of a later attempt, so no rule takes it for the last
    one. A restart leaves it, because without it a word from before an uncertain start would count again."""
    values = {"placement": placement, "attempt": attempt, "until": until}
    living = "coalesce(started_attempt, '') <= %(attempt)s"
    living += f" AND coalesce(disk_proof, '{UNSTARTED}') = '{UNSTARTED}'"
    if state == "running":
        change = "kept_until = NULL, disk_proof = NULL, started_attempt = %(attempt)s"
        rule = "(kept_until IS NOT NULL OR disk_proof IS NOT NULL OR started_attempt IS DISTINCT FROM %(attempt)s)"
    else:
        if state != "stopped" and until is None:
            return False
        time = "greatest(kept_until, %(until)s::timestamptz)"
        if state != "stopped":
            time = f"CASE WHEN kept_until IS NOT NULL THEN {time} END"
        change = f"kept_until = {time}, disk_proof = NULL"
        rule = f"(kept_until IS DISTINCT FROM {time} OR disk_proof IS NOT NULL)"
    of = f"WHERE placement = %(placement)s AND state <> 'deleted' AND {living}"
    changed = await _rows(db, f"UPDATE runner.workvm SET {change} {of} AND {rule} RETURNING id", values)
    if state != "stopped" or until is None:
        return False
    held = changed or await _rows(db, f"SELECT id FROM runner.workvm {of} AND kept_until >= %(until)s", values)
    return bool(held)


async def used_slots(db: Any) -> set[int]:
    """Slots held now: by a work VM that is not stopped (`SLOT_STATES`) and by pool entries (migration 0042)."""
    rows = await _rows(
        db,
        f"SELECT slot FROM runner.workvm WHERE state = ANY(%s) AND {HERE} UNION SELECT slot FROM runner.workvm_pool",
        (list(SLOT_STATES),),
    )
    return {int(row["slot"]) for row in rows}


async def vm_slots(db: Any) -> set[int]:
    """Slots held by a work VM that is not stopped (without pool entries)."""
    rows = await _rows(db, f"SELECT slot FROM runner.workvm WHERE state = ANY(%s) AND {HERE}", (list(SLOT_STATES),))
    return {int(row["slot"]) for row in rows}


async def parked(db: Any) -> dict[int, int]:
    """Stopped work VMs per slot (their disks stay in the slot's Lima home; they hold no slot)."""
    rows = await _rows(
        db,
        f"SELECT slot, count(*) AS n FROM runner.workvm WHERE state = 'stopped' AND {HERE} GROUP BY slot ORDER BY slot",
    )
    return {int(row["slot"]): int(row["n"]) for row in rows}


async def disk_in_use(db: Any, pool_disk_gib: int) -> int:
    """GiB of disk allocated to live work VMs plus each pool entry's disk (`Pooled.disk_gib`; `pool_disk_gib` for an
    entry made before it was recorded)."""
    rows = await _rows(
        db,
        f"SELECT (SELECT coalesce(sum(disk_gib), 0) FROM runner.workvm WHERE state <> 'deleted' AND {HERE})"
        " + (SELECT coalesce(sum(coalesce(disk_gib, %s)), 0) FROM runner.workvm_pool) AS gib",
        (pool_disk_gib,),
    )
    return int(rows[0]["gib"])


async def disk_starting(db: Any, pool_disk_gib: int) -> int:
    """GiB the work VMs and pool entries being started are charged (`diskfit.start_gib` each; `pool_disk_gib` for an
    entry made before its disk was recorded): the measured free space does not show their disks yet (ADR-2928)."""
    rows = await _rows(
        db,
        f"SELECT disk_gib AS gib FROM runner.workvm WHERE state = 'starting' AND {HERE}"
        " UNION ALL SELECT coalesce(disk_gib, %s) FROM runner.workvm_pool WHERE state = 'starting'",
        (pool_disk_gib,),
    )
    return sum(start_gib(int(row["gib"])) for row in rows)


async def disks(db: Any) -> list[dict[str, Any]]:
    """`slot`, `lima_name`, `state`, `disk_gib` and `image` of every work VM of this device that is not deleted: the
    work VMs' disks of the device's measured figures, each beside its slot's clone base of its image
    (`service.disk_measured_of`, #1855), a `starting` one also charged as a start (`diskfit.start_gib`)."""
    return await _rows(
        db,
        f"SELECT slot, lima_name, state, disk_gib, image FROM runner.workvm WHERE state <> 'deleted' AND {HERE}"
        " ORDER BY lima_name",
    )


async def memory_in_use(db: Any) -> int:
    """MiB held by work VMs (states of `MEMORY_STATES`) and by pool entries."""
    rows = await _rows(
        db,
        f"SELECT (SELECT coalesce(sum(memory_mib), 0) FROM runner.workvm WHERE state = ANY(%s) AND {HERE})"
        " + (SELECT coalesce(sum(memory_mib), 0) FROM runner.workvm_pool) AS mib",
        (list(MEMORY_STATES),),
    )
    return int(rows[0]["mib"])


@dataclass(frozen=True)
class Pooled:
    """A warm pool entry (migration 0012 `runner.workvm_pool`)."""

    lima_name: str
    slot: int
    image: str
    memory_mib: int
    state: str
    created_at: datetime
    disk_gib: int | None = None
    """The disk its clone really got (`WorkVms._clone_gib` when it was cloned); None for an entry made before the
    runner recorded it (migration `20261219210959_workvm_pool_disk`): it is never assigned, the rotation replaces it."""


POOL_COLUMNS = "lima_name, slot, image, memory_mib, state, created_at, disk_gib"


def settling_mib(pooled: Sequence[Pooled]) -> int:
    """The memory and host share of the warm pool entries that still boot (`starting`; `vm.capacity.Usage`): the pool
    refill starts no VM through `admission.Admission.started`, so its booting entries are counted here, and a measured
    host takes them off its room (ADR-364 addendum of 2026-12-15). The VMs started for a request settle in the
    admission (`Admission.settling_mib`)."""
    return sum(vm_footprint_mib(entry.memory_mib) for entry in pooled if entry.state == "starting")


def memory_keys(live: Sequence[WorkVm], pooled: Sequence[Pooled]) -> frozenset[str]:
    """The keys of the work VMs that hold their memory (`live`, states of `MEMORY_STATES`) and of the pool entries
    (their Lima names): a settling entry of the device's admission counts only for them (`vm.capacity.Usage.keys`)."""
    return frozenset(vm.id for vm in live) | frozenset(entry.lima_name for entry in pooled)


async def pool(db: Any) -> list[Pooled]:
    """Every pool entry, oldest first."""
    rows = await _rows(db, f"SELECT {POOL_COLUMNS} FROM runner.workvm_pool ORDER BY created_at, lima_name")
    return [Pooled(**row) for row in rows]


async def pool_add(db: Any, entry: Pooled) -> None:
    """Insert a `starting` entry; a slot already in the pool raises `workvm_exists`."""
    try:
        async with db.connection() as conn:
            await conn.execute(
                f"INSERT INTO runner.workvm_pool ({POOL_COLUMNS}) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (
                    entry.lima_name,
                    entry.slot,
                    entry.image,
                    entry.memory_mib,
                    entry.state,
                    entry.created_at,
                    entry.disk_gib,
                ),
            )
    except psycopg.errors.UniqueViolation:
        raise RunnerError("workvm_exists") from None


async def pool_ready(db: Any, lima_name: str, at: datetime, disk_gib: int) -> bool:
    """Mark the entry `ready` with the disk its clone really got (`WorkVms._clone_disk`: a larger base's own disk);
    False when it no longer exists."""
    rows = await _rows(
        db,
        "UPDATE runner.workvm_pool SET state = 'ready', ready_at = %s, disk_gib = %s WHERE lima_name = %s"
        " RETURNING lima_name",
        (at, disk_gib, lima_name),
    )
    return bool(rows)


async def pool_remove(db: Any, lima_name: str) -> bool:
    """Delete the entry; False when it was already gone (assigned or removed by another caller)."""
    rows = await _rows(db, "DELETE FROM runner.workvm_pool WHERE lima_name = %s RETURNING lima_name", (lima_name,))
    return bool(rows)


async def pool_assign(
    db: Any, image: str, memory_mib: int, disk_gib: int, build: Callable[[str, int], WorkVm]
) -> WorkVm | None:
    """Take the oldest `ready` entry of `image` and size `memory_mib` whose recorded disk - the disk its clone really
    got - is at least `disk_gib` (a clone of today's base; an entry without a recorded disk never matches) and turn it
    into a work VM row of exactly that recorded disk in one transaction (`build(lima_name, slot)` returns the row, its
    disk set here): never booked at a smaller disk than it holds. None when the pool has none. A second live VM of the
    scope raises `workvm_exists` and leaves the entry in the pool."""
    try:
        return await _assign(db, image, memory_mib, disk_gib, build)
    except psycopg.errors.UniqueViolation:
        raise RunnerError("workvm_exists") from None


async def _assign(
    db: Any, image: str, memory_mib: int, disk_gib: int, build: Callable[[str, int], WorkVm]
) -> WorkVm | None:
    async with db.connection() as conn, conn.transaction():
        cursor = conn.cursor(row_factory=dict_row)
        await cursor.execute(
            "DELETE FROM runner.workvm_pool WHERE lima_name = (SELECT lima_name FROM runner.workvm_pool"
            " WHERE state = 'ready' AND image = %s AND memory_mib = %s AND disk_gib >= %s"
            " ORDER BY created_at, lima_name LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING lima_name, slot, disk_gib",
            (image, memory_mib, disk_gib),
        )
        taken = await cursor.fetchone()
        if taken is None:
            return None
        vm = dataclasses.replace(build(str(taken["lima_name"]), int(taken["slot"])), disk_gib=int(taken["disk_gib"]))
        await cursor.execute(INSERT, _values(vm))
        row = await cursor.fetchone()
        assert row is not None
        return WorkVm(**row)


async def mirror(db: Any, workvm_id: str, session_id: str, root: str) -> dict[str, str] | None:
    rows = await _rows(
        db,
        "SELECT manifest FROM runner.workvm_mirror WHERE workvm_id = %s AND session_id = %s AND root = %s",
        (workvm_id, session_id, root),
    )
    if not rows:
        return None
    manifest = rows[0]["manifest"]
    return {str(path): str(sha) for path, sha in manifest.items()}


async def mirrored(db: Any, workvm_id: str) -> bool:
    """Whether any session ever mirrored files into the VM, the whole workspace or a part of it."""
    rows = await _rows(db, "SELECT count(*) AS n FROM runner.workvm_mirror WHERE workvm_id = %s", (workvm_id,))
    return int(rows[0]["n"]) > 0


async def set_mirror(
    db: Any, workvm_id: str, session_id: str, root: str, *, manifest: Mapping[str, str], at: datetime
) -> None:
    async with db.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.workvm_mirror (workvm_id, session_id, root, manifest, updated_at)"
            " VALUES (%s, %s, %s, %s::jsonb, %s) ON CONFLICT (workvm_id, session_id, root)"
            " DO UPDATE SET manifest = excluded.manifest, updated_at = excluded.updated_at",
            (workvm_id, session_id, root, json.dumps(dict(manifest), sort_keys=True), at),
        )


async def ready_image(db: Any) -> str | None:
    rows = await _rows(db, "SELECT name FROM runner.workvm_image WHERE state = 'ready' ORDER BY built_at DESC LIMIT 1")
    return str(rows[0]["name"]) if rows else None


async def retired_images(db: Any) -> list[str]:
    """The work images `image.retire_superseded` retired (their slot bases are deleted by the daemon, HOT-60)."""
    rows = await _rows(db, "SELECT name FROM runner.workvm_image WHERE state = 'retired' ORDER BY name")
    return [str(row["name"]) for row in rows]


async def set_image(db: Any, name: str, state: str, at: datetime) -> None:
    """Record the work image. A name built again (the same sources a second time on one day, after another image) is the
    newest one from then on: `ready_image` and `image.retire_superseded` go by `built_at`."""
    async with db.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.workvm_image (name, state, built_at) VALUES (%s, %s, %s)"
            " ON CONFLICT (name) DO UPDATE SET state = excluded.state, built_at = excluded.built_at",
            (name, state, at),
        )


async def placement_end_add(db: Any, placement: str, reason: str, at: datetime) -> None:
    """Keep the end of a placement that has no row in `runner.workvm`, until the hub took it (migration
    `20261227132219_workvm_placement_end`, `placed_source.PlacedSource`); the first reason stays."""
    async with db.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.workvm_placement_end (placement, reason, given_up_at) VALUES (%s, %s, %s)"
            " ON CONFLICT (placement) DO NOTHING",
            (placement, reason, at),
        )


async def placement_ends(db: Any) -> list[tuple[str, str]]:
    """The kept ends, oldest first: the placement and its reason."""
    rows = await _rows(
        db,
        "SELECT placement::text AS placement, reason FROM runner.workvm_placement_end ORDER BY given_up_at, placement",
    )
    return [(row["placement"], row["reason"]) for row in rows]


async def placement_end_remove(db: Any, placement: str) -> None:
    async with db.connection() as conn:
        await conn.execute("DELETE FROM runner.workvm_placement_end WHERE placement = %s", (placement,))


async def unheard_read(db: Any, *, since: datetime, until: datetime) -> dict[tuple[str, str], tuple[str, datetime]]:
    """The failures no session got (migration `20261231221100_workvm_unheard`, `manager.UnheardStore`) per VM and kind:
    the message and when it failed. Those from outside the time are deleted; one from after `until` was written under
    another clock, so its age is not known. So are those of a deleted VM, whose row stays and takes none along: only the
    VMs with a failure are looked up, by their key, however many were deleted."""
    async with db.connection() as conn:
        await conn.execute(
            "DELETE FROM runner.workvm_unheard WHERE failed_at < %s OR failed_at > %s"
            " OR workvm_id IN (SELECT id FROM runner.workvm WHERE state = 'deleted'"
            " AND id = ANY (ARRAY(SELECT workvm_id FROM runner.workvm_unheard)))",
            (since, until),
        )
        cursor = await conn.execute("SELECT workvm_id, kind, message, failed_at FROM runner.workvm_unheard")
        return {(row[0], row[1]): (row[2], row[3]) for row in await cursor.fetchall()}


async def unheard_write(
    db: Any, gone: Sequence[tuple[str, str]], kept: Mapping[tuple[str, str], tuple[str, datetime]]
) -> None:
    """Delete the failures `gone` and store the `kept` ones, in one transaction; one of a VM without a row is left
    out."""
    async with db.connection() as conn:
        for key in gone:
            await conn.execute("DELETE FROM runner.workvm_unheard WHERE workvm_id = %s AND kind = %s", key)
        for (workvm_id, kind), (message, failed_at) in kept.items():
            await conn.execute(
                "INSERT INTO runner.workvm_unheard (workvm_id, kind, message, failed_at)"
                " SELECT id, %s::text, %s::text, %s::timestamptz FROM runner.workvm WHERE id = %s"
                " ON CONFLICT (workvm_id, kind)"
                " DO UPDATE SET message = excluded.message, failed_at = excluded.failed_at",
                (kind, message, failed_at, workvm_id),
            )


async def wait_add(db: Any, ticket: str, slot: int | None, at: datetime) -> None:
    """Record a request that waits for a slot (`slot`: the own slot a stopped VM waits for)."""
    async with db.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.workvm_wait (ticket, slot, since) VALUES (%s, %s, %s)", (ticket, slot, at)
        )


GRANTED_KEY = "workvm_granted"
"""The `runner.sync_state` key of the newest grant from the work VM queue (ADR-953): Unix seconds of the wall clock."""


async def granted(db: Any, at: datetime) -> None:
    """A request of the queue got its VM at `at` - a new VM, a pool entry or a stopped VM started again: a measurement
    (`GRANTED_KEY`) the doctor's `workvm_queue` reports as `granted_s`; the runner release's preflight, not the device,
    judges by it whether a failed queue moves (`scripts/release/runner_update.py` `queue_moves`)."""
    async with db.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.sync_state (key, value) VALUES (%s, %s)"
            " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
            (GRANTED_KEY, str(int(at.timestamp()))),
        )


async def wait_remove(db: Any, ticket: str) -> None:
    async with db.connection() as conn:
        await conn.execute("DELETE FROM runner.workvm_wait WHERE ticket = %s", (ticket,))


async def wait_clear(db: Any, *, keep: Sequence[str] = ()) -> int:
    """Remove the waiting requests except `keep` (the ones of this daemon); returns how many were left over."""
    rows = await _rows(db, "DELETE FROM runner.workvm_wait WHERE ticket <> ALL(%s) RETURNING ticket", (list(keep),))
    return len(rows)


async def session_live(db: Any, session_id: str) -> bool:
    """The session exists on this device and is not final (`stopped`, `failed`)."""
    rows = await _rows(
        db,
        "SELECT count(*) AS n FROM runner.session WHERE id = %s AND state NOT IN ('stopped', 'failed')",
        (session_id,),
    )
    return int(rows[0]["n"]) > 0


async def working_sessions(db: Any, task_id: str, *, session_id: str | None = None) -> int:
    """Sessions of the task on this device (only `session_id` when given) that are neither final (`stopped`,
    `failed`) nor `suspended`: their work may still use a work VM of the task (`give_way`, HOT-32)."""
    rows = await _rows(
        db,
        "SELECT count(*) AS n FROM runner.session WHERE task_id = %s"
        " AND state NOT IN ('stopped', 'failed', 'suspended') AND (%s::uuid IS NULL OR id = %s::uuid)",
        (task_id, session_id, session_id),
    )
    return int(rows[0]["n"])


async def suspended_users(db: Any, task_id: str, *, session_id: str | None = None) -> dict[str, str | None]:
    """The suspended main sessions that work in the VM - `session_id` for its own session VM, else those of the task -
    when every session that may use it and has not ended is suspended, each with the session VM its workspace lies on
    (None: deleted); empty when one is not suspended, or none is left. A subagent is never named: it has no checkpoint
    of its own, so nothing saves its VM."""
    rows = await _rows(
        db,
        "SELECT s.id::text AS id, s.state, s.parent_id IS NULL AS main, v.id AS vm_id FROM runner.session s"
        " LEFT JOIN runner.vm v ON v.id = s.vm_id AND v.state <> 'deleted' WHERE s.task_id = %s"
        " AND s.state NOT IN ('stopped', 'failed') AND (%s::uuid IS NULL OR s.id = %s::uuid) ORDER BY s.id",
        (task_id, session_id, session_id),
    )
    if any(row["state"] != "suspended" for row in rows):
        return {}
    return {str(row["id"]): row["vm_id"] for row in rows if row["main"]}


async def ended_sessions(db: Any, session_ids: Sequence[str]) -> list[str]:
    """Those of `session_ids` this device holds in a final state (`stopped`, `failed`)."""
    rows = await _rows(
        db,
        "SELECT id::text AS id FROM runner.session WHERE id = ANY(%s::uuid[]) AND state IN ('stopped', 'failed')",
        (list(session_ids),),
    )
    return [str(row["id"]) for row in rows]


async def session_states(db: Any, session_ids: Sequence[str]) -> dict[str, str]:
    """The state of each of `session_ids` this device has a row of."""
    rows = await _rows(
        db, "SELECT id::text AS id, state FROM runner.session WHERE id = ANY(%s::uuid[])", (list(session_ids),)
    )
    return {str(row["id"]): str(row["state"]) for row in rows}


async def live_main_sessions(db: Any, task_id: str, *, except_id: str) -> int:
    """Main sessions (no parent) of the task on this device, other than `except_id`, that are not final: only they can
    work in the task VM (a subagent works in its own session VM)."""
    rows = await _rows(
        db,
        "SELECT count(*) AS n FROM runner.session WHERE task_id = %s AND parent_id IS NULL"
        " AND state NOT IN ('stopped', 'failed') AND id <> %s",
        (task_id, except_id),
    )
    return int(rows[0]["n"])


async def active_sessions(db: Any, task_id: str, *, except_id: str | None = None) -> int:
    """Sessions of the task on this device that are not final (`stopped`, `failed`)."""
    rows = await _rows(
        db,
        "SELECT count(*) AS n FROM runner.session WHERE task_id = %s AND state NOT IN ('stopped', 'failed')"
        " AND id IS DISTINCT FROM %s",
        (task_id, except_id),
    )
    return int(rows[0]["n"])


@asynccontextmanager
async def staying(
    db: Any,
    task_id: str | None,
    *,
    session_id: str | None = None,
    without: Sequence[str] = (),
    ending: bool = False,
    working: bool = False,
) -> AsyncIterator[tuple[Any, bool]]:
    """Whether a session stays: `session_id` alone when given (`task_id` is not read then), else any session of the
    task on this device other than those of `without`. One that is `stopping` does not stay, it may end at any moment;
    with `ending` it still counts until it ended (`stopped`, `failed`). With `working` one that is `suspended` does not
    count either (the VM of a paused session, `WorkVms.pause`). The one read for every decision that drops a
    hold (`WorkVms.ending`), takes a mark off or lets a teardown delete a VM: the caller acts on the answer inside the
    block, with the transaction's connection when it changes a row.

    The row of the session that stays is locked (`FOR SHARE`) until the block ends and judged again under the lock, so a
    change of its state under way is waited for and none begins meanwhile. A row that left while its lock was waited for
    is given back before the next one is asked for: the read never waits while it holds the lock of another session, so
    two ends cannot wait for each other. The wait has no time limit of its own, like every other row lock of the runner:
    a change of a session's state holds the row for a few statements of one transaction. The answer False holds no lock
    and needs none: no session leaves `stopping` but for its end, and none leaves `stopped` or `failed`
    (`sessions.records.allowed`). With `working` it says only what was so at the read: a suspended session may come
    back."""
    gone = ["stopped", "failed"] if ending else ["stopping", "stopped", "failed"]
    if working:
        gone.append("suspended")
    asked = "id = %s" if session_id is not None else "task_id = %s"
    async with db.connection() as conn, conn.transaction():
        stays = False
        while not stays:
            cursor = await conn.execute(
                f"SELECT id FROM runner.session WHERE {asked} AND state <> ALL(%s) AND id <> ALL(%s::uuid[])"
                " ORDER BY id LIMIT 1",
                (session_id or task_id, gone, list(without)),
            )
            found = await cursor.fetchone()
            if found is None:
                break
            async with conn.transaction():
                cursor = await conn.execute(
                    "SELECT id FROM runner.session WHERE id = %s AND state <> ALL(%s) FOR SHARE", (found[0], gone)
                )
                stays = await cursor.fetchone() is not None
                if not stays:
                    raise psycopg.Rollback  # gives the lock of this row back
        yield conn, stays


async def stays(
    db: Any,
    task_id: str,
    *,
    session_id: str | None = None,
    without: Sequence[str] = (),
    ending: bool = False,
    working: bool = False,
) -> bool:
    """The answer of `staying` for a caller that needs no lock: it acts only on False, which stays true (with `working`
    as of the read), and an answer True that is no longer true when it is used changes nothing it does."""
    answer = False
    asked = staying(db, task_id, session_id=session_id, without=without, ending=ending, working=working)
    async with asked as (_conn, found):
        answer = found
    return answer
