"""VM rows of the runner store and the control-token files (02-data-model.md section 4 `vm`, 05-runner.md section 3.2).

`runner.vm` holds one row per VM the runner created: `id` (`vm-<8 hex>`), `lima_name` (`<prefix>arp-<8 hex>`, an
independent random value), the golden it was cloned from, the workgroup once assigned, the state, the SHA-256 of the
control token and the size. A workgroup may have several live VMs on the device (ADR-075 section 4, migration 0018);
a VM belongs to one workgroup for its life, and the VM of a session is the `vm_id` of its `runner.session` row
(`assign_session`, written by `VmManager.ensure_vm` under the workgroup lock; how many sessions a VM takes is measured
on the VM, `vm.room`).

`runner.golden_switch` records a VM replaced by one of a newer golden while sessions on it were paused (`record_switch`,
`switched_to`; ADR-093), `sessions_on` lists the sessions on a VM that are not stopped or failed. The switch keeps its
attempts (`attempt`, `put_attempt`, `forget_attempt(s)`, `prune_attempts`: `runner.golden_switch_attempt`) and the
requests by hand it took over (`switch_requests`, `take_requests`, `request_time`: `runner.golden_switch_request`)
across restarts; `mark_reported` and `hold_reported`: which holds a hub showed, since when (HOT-24).

`runner.vm_broken` names the VMs whose restart failed (HOT-34): `mark_broken` sets one aside, `broken` lists the live
ones (a VM the reconciliation marked `deleted` no longer counts).

`runner.vm_cordon` names the workgroup VMs an operator closed for new sessions (`agent-runner vm cordon`); `cordoned`
lists them together with the VMs whose replacement was requested (`runner.vm_replace_request`), `prune_cordons` ends
the cordons of VMs that are no longer live.

The control token itself is kept in `$AGENT_RUNNER_HOME/vm/<vm_id>.token` (0600, directory 0700, written once and
atomically) and in memory; `TokenStore.read` refuses a file whose hash differs from the row (`vm_token_invalid`).

All queries take the daemon's `psycopg_pool.AsyncConnectionPool` (`db`).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row

from agent_runner import vm_size
from agent_runner.errors import RunnerError
from agent_runner.identity import ensure_private_dir, write_new_file
from agent_runner.vm.capacity import LEGACY_VM_DISK_GIB, Candidate

COLUMNS = (
    "id, lima_name, golden_version, wg_id::text AS wg_id, org_id::text AS org_id, state, control_token_hash, cpus,"
    " memory_mib, created_at, assigned_at, last_session_at, dedicated_task_id::text AS dedicated_task_id"
)
# Session states that keep a VM busy (03-api.md session states without suspended and the terminal ones).
ACTIVE_SESSION_STATES = (
    "requested",
    "vm_assigning",
    "vm_ready",
    "sandbox_ready",
    "agent_starting",
    "prompt_delivering",
    "working",
    "idle",
    "resuming",
    "stopping",
)
_VM_ID_RE = re.compile(r"^vm-[0-9a-f]{8}$")


@dataclass(frozen=True)
class VmRow:
    id: str
    lima_name: str
    golden_version: str
    wg_id: str | None
    org_id: str | None
    state: str
    control_token_hash: str
    cpus: int
    memory_mib: int
    created_at: datetime
    assigned_at: datetime | None
    last_session_at: datetime | None
    dedicated_task_id: str | None = None
    """The task this VM was made for (a test workgroup, ADR-112); None: a shared workgroup VM."""


@dataclass(frozen=True)
class GoldenRef:
    version: str
    lima_name: str


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


async def _rows(db: Any, query: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    async with db.connection() as conn:
        cursor = conn.cursor(row_factory=dict_row)
        await cursor.execute(query, params)
        return list(await cursor.fetchall())


async def _execute(db: Any, query: str, params: tuple[Any, ...] = ()) -> None:
    async with db.connection() as conn:
        await conn.execute(query, params)


async def get(db: Any, vm_id: str) -> VmRow | None:
    rows = await _rows(db, f"SELECT {COLUMNS} FROM runner.vm WHERE id = %s", (vm_id,))
    return VmRow(**rows[0]) if rows else None


async def of_workgroup(db: Any, wg_id: str) -> list[VmRow]:
    """The live VMs (state <> deleted) of the workgroup, smallest VM ID first."""
    rows = await _rows(
        db, f"SELECT {COLUMNS} FROM runner.vm WHERE wg_id = %s AND state <> 'deleted' ORDER BY id", (wg_id,)
    )
    return [VmRow(**row) for row in rows]


async def session_tasks(db: Any, vm_id: str) -> dict[str, str]:
    """The task of every session on the VM that has not ended (`vm.room` groups a task's main session and its
    subagents, HOT-32)."""
    rows = await _rows(
        db,
        "SELECT id::text AS id, task_id::text AS task_id FROM runner.session"
        " WHERE vm_id = %s AND state NOT IN ('stopped', 'failed')",
        (vm_id,),
    )
    return {row["id"]: row["task_id"] for row in rows}


async def program(db: Any, session_id: str) -> str | None:
    """The agent program the device provisioned the session for, None before that."""
    rows = await _rows(db, "SELECT agent_program FROM runner.session WHERE id = %s", (session_id,))
    return rows[0]["agent_program"] if rows else None


async def programs(db: Any, vm_id: str, held: Sequence[str]) -> dict[str, str | None]:
    """The agent program of every session on the VM that has not ended, and of the resumes `held` for it (their rows
    still name the VM they left), as the device provisioned it (`runner.session.agent_program`, None before that):
    a VM holds the sessions of one program (`vm.lifecycle`, ADR-3028)."""
    rows = await _rows(
        db,
        "SELECT id::text AS id, agent_program FROM runner.session"
        " WHERE (vm_id = %s OR id = ANY(%s::uuid[])) AND state NOT IN ('stopped', 'failed')",
        (vm_id, list(held)),
    )
    return {row["id"]: row["agent_program"] for row in rows}


async def assign_session(db: Any, session_id: str, vm_id: str) -> None:
    """Name the VM of a session on its local row (the booking of its place, ADR-075 section 4)."""
    await _execute(db, "UPDATE runner.session SET vm_id = %s WHERE id = %s", (vm_id, session_id))


async def load(db: Any) -> tuple[int, int]:
    """`(running workgroup VMs, occupying sessions)` of the device (capacity report, ADR-075 section 2)."""
    rows = await _rows(
        db,
        "SELECT (SELECT COUNT(*) FROM runner.vm WHERE state = 'running') AS vms,"
        " (SELECT COUNT(*) FROM runner.session WHERE state = ANY(%s)) AS sessions",
        (list(ACTIVE_SESSION_STATES),),
    )
    return int(rows[0]["vms"]), int(rows[0]["sessions"])


async def live(db: Any, *states: str) -> list[VmRow]:
    """VMs not deleted (only the given states when any), oldest first."""
    query = f"SELECT {COLUMNS} FROM runner.vm WHERE state <> 'deleted'"
    params: tuple[Any, ...] = ()
    if states:
        query += " AND state = ANY(%s)"
        params = (list(states),)
    rows = await _rows(db, query + " ORDER BY created_at, id", params)
    return [VmRow(**row) for row in rows]


async def insert(
    db: Any,
    *,
    vm_id: str,
    lima_name: str,
    golden_version: str,
    state: str,
    token_sha256: str,
    cpus: int,
    memory_mib: int,
    created_at: datetime,
    org_id: str | None = None,
    wg_id: str | None = None,
    disk_gib: int | None = None,
) -> VmRow:
    """Insert a row with its disk (`disk_gib`: the disk of its cores on the device's class, ADR-1085 D3; None: the
    package's 15 GiB per core) for the disk sum of the device (`disk_promised`); an ID or Lima name that exists already
    raises `vm_exists`."""
    disk_gib = vm_size.disk_gib(cpus) if disk_gib is None else disk_gib
    try:
        rows = await _rows(
            db,
            "INSERT INTO runner.vm (id, lima_name, golden_version, org_id, wg_id, state, control_token_hash, cpus,"
            " memory_mib, disk_gib, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING "
            + COLUMNS,
            (
                vm_id,
                lima_name,
                golden_version,
                org_id,
                wg_id,
                state,
                token_sha256,
                cpus,
                memory_mib,
                disk_gib,
                created_at,
            ),
        )
    except psycopg.errors.UniqueViolation:
        raise RunnerError("vm_exists") from None
    return VmRow(**rows[0])


async def update(db: Any, vm_id: str, **fields: Any) -> VmRow:
    """Set columns of a row (column names are the keyword names; never user input)."""
    names = sorted(fields)
    assignments = ", ".join(f"{name} = %s" for name in names)
    rows = await _rows(
        db,
        f"UPDATE runner.vm SET {assignments} WHERE id = %s RETURNING {COLUMNS}",
        (*(fields[name] for name in names), vm_id),
    )
    if not rows:
        raise RunnerError("vm_unknown")
    return VmRow(**rows[0])


async def transition(db: Any, vm_id: str, expect: Sequence[str], **fields: Any) -> VmRow | None:
    """Like `update`, but only while the row is in one of the `expect` states (None otherwise): a row another task
    moved meanwhile is never overwritten."""
    names = sorted(fields)
    assignments = ", ".join(f"{name} = %s" for name in names)
    rows = await _rows(
        db,
        f"UPDATE runner.vm SET {assignments} WHERE id = %s AND state = ANY(%s) RETURNING {COLUMNS}",
        (*(fields[name] for name in names), vm_id, list(expect)),
    )
    return VmRow(**rows[0]) if rows else None


async def take_pool(
    db: Any, golden_version: str, org_id: str, wg_id: str, at: datetime, *, size: tuple[int, int], disk_gib: int
) -> VmRow | None:
    """Atomically move the oldest pool VM of the golden, of `size` (`(cpus, memory_mib)`, the size of a new VM) and of
    the disk a clone of the golden gets now (`disk_gib`, `pool.clone_disk_gib`) to `assigning` for the workgroup (None:
    no such pool VM). A pool VM of another disk - one cloned before the 15 GiB per core, or from a larger golden while
    the row recorded less (a runner before #1858) - is never handed out, also with the same golden; the rotation
    replaces it (`Pool.purge`)."""
    cpus, memory_mib = size
    rows = await _rows(
        db,
        "UPDATE runner.vm SET state = 'assigning', org_id = %s, wg_id = %s, assigned_at = %s"
        " WHERE id = (SELECT id FROM runner.vm WHERE state = 'pool' AND golden_version = %s"
        " AND cpus = %s AND memory_mib = %s AND disk_gib = %s"
        " ORDER BY created_at, id LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING " + COLUMNS,
        (org_id, wg_id, at, golden_version, cpus, memory_mib, disk_gib),
    )
    return VmRow(**rows[0]) if rows else None


async def slot_rows(db: Any) -> list[tuple[str, int]]:
    rows = await _rows(db, "SELECT state, memory_mib FROM runner.vm WHERE state <> 'deleted'")
    return [(row["state"], int(row["memory_mib"])) for row in rows]


async def disks(db: Any) -> list[dict[str, Any]]:
    """`lima_name`, `state`, nominal `gib` and `golden_version` of every workgroup VM that is not deleted (a row from
    before the packages with `LEGACY_VM_DISK_GIB`): the session VMs' disks of the device's measured figures
    (`workvm.service.disk_measured_of`, `diskfit.session_disks`, #1855), where a `stopped` one
    takes nothing more until its restart books it."""
    return await _rows(
        db,
        "SELECT lima_name, state, coalesce(disk_gib, %s) AS gib, golden_version FROM runner.vm"
        " WHERE state <> 'deleted' ORDER BY lima_name",
        (LEGACY_VM_DISK_GIB,),
    )


async def golden_names(db: Any) -> dict[str, str]:
    """The Lima name of every golden by its version, whatever its state (`diskfit.session_disks`: a clone's blocks it
    shares are the golden's; a retired golden whose instance is gone measures as unknown)."""
    rows = await _rows(db, "SELECT version, lima_name FROM runner.golden")
    return {str(row["version"]): str(row["lima_name"]) for row in rows}


async def goldens(db: Any) -> list[dict[str, Any]]:
    """Every golden with its state and build time, one that is being built first, then the newest
    (`vm.golden_report`)."""
    return await _rows(
        db,
        "SELECT version, lima_name, state, built_at FROM runner.golden ORDER BY built_at DESC NULLS FIRST, version",
    )


async def disk_of(db: Any, vm_id: str) -> int:
    """The disk of an existing VM row (`disk_gib`, a row from before the packages `LEGACY_VM_DISK_GIB`); the caller read
    the row under the slot lock (`VmManager._restart_disk`), and the store deletes no row."""
    rows = await _rows(
        db, "SELECT coalesce(disk_gib, %s) AS gib FROM runner.vm WHERE id = %s", (LEGACY_VM_DISK_GIB, vm_id)
    )
    return int(rows[0]["gib"])


_USAGE = """
SELECT v.id, v.wg_id::text AS wg_id,
       GREATEST(v.created_at, v.assigned_at, v.last_session_at, MAX(s.created_at), MAX(s.last_prompt_at),
                MAX(s.ended_at)) AS last_used,
       COUNT(s.id) FILTER (WHERE s.state = ANY(%s)) AS active_sessions,
       MAX(GREATEST(s.created_at, s.last_prompt_at)) FILTER (WHERE s.state = 'suspended') AS newest_suspended
FROM runner.vm v LEFT JOIN runner.session s ON s.vm_id = v.id
WHERE v.state = 'running'
GROUP BY v.id
ORDER BY v.id
"""


async def usage(db: Any) -> list[Candidate]:
    """Running VMs with their last use, active session count and newest suspended session (05 sections 3.4, 3.5)."""
    rows = await _rows(db, _USAGE, (list(ACTIVE_SESSION_STATES),))
    return [
        Candidate(
            vm_id=row["id"],
            wg_id=row["wg_id"],
            last_used=row["last_used"],
            active_sessions=int(row["active_sessions"]),
            newest_suspended=row["newest_suspended"],
        )
        for row in rows
    ]


async def ready_golden(db: Any) -> GoldenRef | None:
    """The golden new clones start from: the newest `ready` row (VM-01)."""
    rows = await _rows(
        db,
        "SELECT version, lima_name FROM runner.golden WHERE state = 'ready'"
        " ORDER BY built_at DESC, version DESC LIMIT 1",
    )
    return GoldenRef(**rows[0]) if rows else None


async def touch(db: Any, vm_id: str, at: datetime) -> None:
    await _execute(db, "UPDATE runner.vm SET last_session_at = %s WHERE id = %s", (at, vm_id))


@dataclass(frozen=True)
class SessionOnVm:
    id: str
    depth: int
    state: str
    parent_id: str | None = None
    parent_state: str | None = None
    """The state of the parent of a child session (on any VM); None for a main session or an unknown parent."""


async def sessions_on(db: Any, vm_id: str) -> list[SessionOnVm]:
    """The sessions on the VM that are not `stopped` or `failed`, in ID order, each child with its parent's state."""
    rows = await _rows(
        db,
        "SELECT s.id::text AS id, s.depth, s.state, s.parent_id::text AS parent_id,"
        " p.state AS parent_state FROM runner.session s"
        " LEFT JOIN runner.session p ON p.id = s.parent_id"
        " WHERE s.vm_id = %s AND s.state NOT IN ('stopped', 'failed') ORDER BY s.id",
        (vm_id,),
    )
    return [SessionOnVm(**row) for row in rows]


async def task_active_on(db: Any, vm_id: str, task_id: str, other_than: str) -> bool:
    """Whether a session of the task other than `other_than` lives on the VM and may work there (neither ended nor
    suspended): a session placed for that task does not leave the VM without room (HOT-48)."""
    rows = await _rows(
        db,
        "SELECT 1 AS found FROM runner.session WHERE vm_id = %s AND task_id = %s AND id <> %s"
        " AND state NOT IN ('stopped', 'failed', 'suspended') LIMIT 1",
        (vm_id, task_id, other_than),
    )
    return bool(rows)


async def dedicated_done(db: Any, before: datetime) -> list[VmRow]:
    """The live VMs made for one task (ADR-112) on which no session lives any more (none, or all `stopped` or
    `failed`) and that were last used (made, assigned, touched) before `before` - a resume names its new VM only once
    the guest took it -, oldest first."""
    rows = await _rows(
        db,
        f"SELECT {COLUMNS} FROM runner.vm v WHERE v.state <> 'deleted' AND v.dedicated_task_id IS NOT NULL"
        " AND GREATEST(v.created_at, v.assigned_at, v.last_session_at) < %s"
        " AND NOT EXISTS (SELECT 1 FROM runner.session s WHERE s.vm_id = v.id AND s.state NOT IN ('stopped', 'failed'))"
        " ORDER BY created_at, id",
        (before,),
    )
    return [VmRow(**row) for row in rows]


async def golden_built_at(db: Any, version: str) -> datetime | None:
    rows = await _rows(db, "SELECT built_at FROM runner.golden WHERE version = %s", (version,))
    return rows[0]["built_at"] if rows else None


async def record_switch(db: Any, old_vm_id: str, new_vm_id: str, golden_version: str, at: datetime) -> None:
    await _execute(
        db,
        "INSERT INTO runner.golden_switch (old_vm_id, new_vm_id, golden_version, switched_at) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (old_vm_id) DO UPDATE SET new_vm_id = EXCLUDED.new_vm_id, golden_version ="
        " EXCLUDED.golden_version, switched_at = EXCLUDED.switched_at",
        (old_vm_id, new_vm_id, golden_version, at),
    )


async def hold_times(
    db: Any, vm_id: str, keys: Sequence[tuple[str, str]], at: datetime
) -> dict[tuple[str, str], datetime]:
    """Since when each cause `(reason, session_key)` holds the VM (`at` for a new one); the rows of causes that are
    no longer named are deleted (`runner.golden_switch_hold`)."""
    async with db.connection() as conn, conn.transaction():
        await conn.execute(
            "DELETE FROM runner.golden_switch_hold WHERE vm_id = %s AND NOT ((reason, session_key) IN"
            " (SELECT * FROM unnest(%s::text[], %s::text[])))",
            (vm_id, [key[0] for key in keys], [key[1] for key in keys]),
        )
        for reason, session_key in keys:
            await conn.execute(
                "INSERT INTO runner.golden_switch_hold (vm_id, reason, session_key, since) VALUES (%s, %s, %s, %s)"
                " ON CONFLICT DO NOTHING",
                (vm_id, reason, session_key, at),
            )
        cursor = conn.cursor(row_factory=dict_row)
        await cursor.execute(
            "SELECT reason, session_key, since FROM runner.golden_switch_hold WHERE vm_id = %s", (vm_id,)
        )
        return {(row["reason"], row["session_key"]): row["since"] for row in await cursor.fetchall()}


async def forget_holds(db: Any, vm_id: str) -> None:
    await _execute(db, "DELETE FROM runner.golden_switch_hold WHERE vm_id = %s", (vm_id,))


async def hold_causes(db: Any, vm_id: str) -> list[tuple[str, str]]:
    """The causes `(reason, session_key)` that hold the VM now, as its last status recorded them."""
    rows = await _rows(
        db,
        "SELECT reason, session_key FROM runner.golden_switch_hold WHERE vm_id = %s ORDER BY reason, session_key",
        (vm_id,),
    )
    return [(str(row["reason"]), str(row["session_key"])) for row in rows]


async def orchestrators(db: Any, session_ids: Sequence[str]) -> set[str]:
    """Those of the sessions that are or were the main orchestrator (`runner.orchestrator_session`): no checkpoint of
    them is ever taken, so a start of their VM ends no hold."""
    rows = await _rows(
        db,
        "SELECT session_id::text AS id FROM runner.orchestrator_session WHERE session_id = ANY(%s::uuid[])",
        (list(session_ids),),
    )
    return {str(row["id"]) for row in rows}


@dataclass(frozen=True)
class Attempt:
    """Attempts of one kind (`refresh`, `failure`) of the switch of a VM, with the reason and the next time."""

    count: int
    reason: str
    next_at: datetime


async def attempt(db: Any, vm_id: str, kind: str) -> Attempt | None:
    rows = await _rows(
        db,
        "SELECT count, reason, next_at FROM runner.golden_switch_attempt WHERE vm_id = %s AND kind = %s",
        (vm_id, kind),
    )
    return Attempt(**rows[0]) if rows else None


async def put_attempt(db: Any, vm_id: str, kind: str, found: Attempt) -> None:
    await _execute(
        db,
        "INSERT INTO runner.golden_switch_attempt (vm_id, kind, count, reason, next_at) VALUES (%s, %s, %s, %s, %s)"
        " ON CONFLICT (vm_id, kind) DO UPDATE SET count = EXCLUDED.count, reason = EXCLUDED.reason,"
        " next_at = EXCLUDED.next_at",
        (vm_id, kind, found.count, found.reason, found.next_at),
    )


async def forget_attempt(db: Any, vm_id: str, kind: str) -> None:
    await _execute(db, "DELETE FROM runner.golden_switch_attempt WHERE vm_id = %s AND kind = %s", (vm_id, kind))


async def forget_attempts(db: Any, vm_id: str) -> None:
    await _execute(db, "DELETE FROM runner.golden_switch_attempt WHERE vm_id = %s", (vm_id,))


async def prune_attempts(db: Any, live: Sequence[str]) -> None:
    """The attempts of VMs that are no longer live go."""
    await _execute(db, "DELETE FROM runner.golden_switch_attempt WHERE NOT (vm_id = ANY(%s))", (list(live),))


async def switch_requests(db: Any) -> list[str]:
    """The VMs requested by hand that the switch took over, oldest first."""
    rows = await _rows(db, "SELECT vm_id FROM runner.golden_switch_request ORDER BY requested_at, vm_id")
    return [str(row["vm_id"]) for row in rows]


async def take_requests(db: Any, wanted: Sequence[tuple[str, datetime | None]], now: datetime) -> list[str]:
    """Store the requested VMs with the hub's time of their request (`wanted`; the others are removed); returns the
    ones that are new or requested again (a newer time), whose attempts are forgotten (such a request tries at once).
    A request without a time (a hub before HOT-24) is stored with `now` once and never counts as new again while it
    is listed."""
    async with db.connection() as conn, conn.transaction():
        await conn.execute(
            "DELETE FROM runner.golden_switch_request WHERE NOT (vm_id = ANY(%s))", ([vm for vm, _ in wanted],)
        )
        new: list[str] = []
        for vm_id, at in wanted:
            cur = await conn.execute(
                "INSERT INTO runner.golden_switch_request (vm_id, requested_at) VALUES (%s, %s) ON CONFLICT (vm_id)"
                " DO UPDATE SET requested_at = EXCLUDED.requested_at"
                " WHERE %s AND runner.golden_switch_request.requested_at < EXCLUDED.requested_at",
                (vm_id, now if at is None else at, at is not None),
            )
            if cur.rowcount == 1:
                new.append(vm_id)
                await conn.execute("DELETE FROM runner.golden_switch_attempt WHERE vm_id = %s", (vm_id,))
        return new


async def request_time(db: Any, vm_id: str) -> datetime | None:
    """When the VM was requested by hand (the hub's time of the newest request), None when it is not."""
    rows = await _rows(db, "SELECT requested_at FROM runner.golden_switch_request WHERE vm_id = %s", (vm_id,))
    return rows[0]["requested_at"] if rows else None


async def hold_reported(db: Any, vm_id: str) -> dict[tuple[str, str], datetime]:
    """When each recorded cause of the VM was first reported to a hub that shows it as it is (`reported_at`)."""
    rows = await _rows(
        db,
        "SELECT reason, session_key, reported_at FROM runner.golden_switch_hold WHERE vm_id = %s"
        " AND reported_at IS NOT NULL",
        (vm_id,),
    )
    return {(row["reason"], row["session_key"]): row["reported_at"] for row in rows}


async def mark_reported(db: Any, vm_id: str, keys: Sequence[tuple[str, str]], at: datetime) -> None:
    """The causes `keys` of the VM were reported (the first time counts)."""
    if keys:
        await _execute(
            db,
            "UPDATE runner.golden_switch_hold SET reported_at = %s WHERE vm_id = %s AND reported_at IS NULL"
            " AND (reason, session_key) IN (SELECT * FROM unnest(%s::text[], %s::text[]))",
            (at, vm_id, [key[0] for key in keys], [key[1] for key in keys]),
        )


@dataclass(frozen=True)
class BrokenVm:
    """A VM set aside after a failed restart (HOT-34)."""

    vm_id: str
    wg_id: str | None
    code: str
    marked_at: datetime


async def mark_broken(db: Any, vm_id: str, code: str, at: datetime) -> bool:
    """Set the VM aside; True when it was not set aside before (the first time counts)."""
    async with db.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO runner.vm_broken (vm_id, code, marked_at) VALUES (%s, %s, %s) ON CONFLICT (vm_id) DO NOTHING",
            (vm_id, code, at),
        )
        return bool(cur.rowcount == 1)


async def is_broken(db: Any, vm_id: str) -> bool:
    """Whether the VM was set aside after a failed restart (read again while the caller holds the VM, HOT-34)."""
    rows = await _rows(db, "SELECT 1 FROM runner.vm_broken WHERE vm_id = %s", (vm_id,))
    return bool(rows)


async def broken(db: Any) -> list[BrokenVm]:
    """The live VMs set aside after a failed restart, oldest first."""
    rows = await _rows(
        db,
        "SELECT b.vm_id, v.wg_id::text AS wg_id, b.code, b.marked_at FROM runner.vm_broken b"
        " JOIN runner.vm v ON v.id = b.vm_id WHERE v.state <> 'deleted' ORDER BY b.marked_at, b.vm_id",
    )
    return [BrokenVm(**row) for row in rows]


async def replace_requests(db: Any) -> list[str]:
    """The VMs an operator asked to replace (`agent-runner vm replace`, HOT-38), oldest request first."""
    rows = await _rows(db, "SELECT vm_id FROM runner.vm_replace_request ORDER BY requested_at, vm_id")
    return [str(row["vm_id"]) for row in rows]


async def forget_replace(db: Any, vm_id: str) -> None:
    await _execute(db, "DELETE FROM runner.vm_replace_request WHERE vm_id = %s", (vm_id,))


CORDONED = (
    "SELECT c.vm_id, string_agg(c.why, ',' ORDER BY c.why) AS why FROM"
    " (SELECT vm_id, 'cordon' AS why FROM runner.vm_cordon"
    " UNION ALL SELECT vm_id, 'replace' FROM runner.vm_replace_request) AS c"
    " JOIN runner.vm v ON v.id = c.vm_id"
    " WHERE v.state <> 'deleted' AND v.wg_id IS NOT NULL AND v.dedicated_task_id IS NULL GROUP BY c.vm_id"
)
"""The live workgroup VMs closed for new sessions and why (`cordon`: `agent-runner vm cordon`; `replace`: a requested
replacement waits, `vm replace`; both: `cordon,replace`). A row of a VM deleted, replaced or gone counts no more. Read
by the placement (`cordoned`) and by `agent-runner status`."""


async def cordoned(db: Any) -> dict[str, str]:
    """The live workgroup VMs closed for new sessions with the reason (`CORDONED`)."""
    rows = await _rows(db, CORDONED)
    return {str(row["vm_id"]): str(row["why"]) for row in rows}


async def prune_cordons(db: Any) -> list[str]:
    """End the cordons of VMs that are no longer live workgroup VMs (deleted, replaced, gone); returns their IDs."""
    rows = await _rows(
        db,
        "DELETE FROM runner.vm_cordon c WHERE NOT EXISTS (SELECT 1 FROM runner.vm v WHERE v.id = c.vm_id"
        " AND v.state <> 'deleted' AND v.wg_id IS NOT NULL AND v.dedicated_task_id IS NULL) RETURNING c.vm_id",
    )
    return sorted(str(row["vm_id"]) for row in rows)


async def switched_to(db: Any, old_vm_id: str) -> str | None:
    """The VM that replaced `old_vm_id` at a switch to a newer golden, None when it was not switched."""
    rows = await _rows(db, "SELECT new_vm_id FROM runner.golden_switch WHERE old_vm_id = %s", (old_vm_id,))
    return str(rows[0]["new_vm_id"]) if rows else None


class TokenStore:
    """Control tokens in `<directory>/<vm_id>.token` (0600; the directory 0700)."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def path(self, vm_id: str) -> Path:
        if not _VM_ID_RE.fullmatch(vm_id):
            raise RunnerError("vm_id_invalid")
        return self.directory / f"{vm_id}.token"

    def write(self, vm_id: str, token: str) -> None:
        ensure_private_dir(self.directory)
        try:
            write_new_file(self.path(vm_id), token.encode("ascii"))
        except RunnerError:
            raise RunnerError("vm_token_exists", vm_id) from None

    def read(self, vm_id: str, expected_sha256: str) -> str:
        path = self.path(vm_id)
        try:
            if path.is_symlink():
                raise OSError
            token = path.read_text(encoding="ascii")
        except (OSError, ValueError):
            raise RunnerError("vm_token_invalid", vm_id) from None
        if token_hash(token) != expected_sha256:
            raise RunnerError("vm_token_invalid", vm_id)
        return token

    def remove(self, vm_id: str) -> None:
        self.path(vm_id).unlink(missing_ok=True)

    def known(self) -> set[str]:
        """VM IDs that have a token file."""
        if not self.directory.is_dir():
            return set()
        return {
            path.name.removesuffix(".token")
            for path in self.directory.iterdir()
            if path.name.endswith(".token") and _VM_ID_RE.fullmatch(path.name.removesuffix(".token"))
        }
