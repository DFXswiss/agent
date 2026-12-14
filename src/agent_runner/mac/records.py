"""Rows of the dedicated Macs in the runner store (migration 0052; 17-dedicated-mac.md section 7).

- `runner.mac_box`: the stock - one row per box with its place in the cycle `setup` -> `free` -> `assigned` ->
  `erasing` (-> `setup` for an erase that needs the operator) -> `free`; `failed` waits for the operator, `retired` is
  out of the stock.
- `runner.mac`: one row per dedicated Mac (allocation). `allocate` books the oldest free box and inserts the
  allocation in one transaction (`FOR UPDATE SKIP LOCKED`); the partial unique indexes refuse a second live
  allocation of a box, task or session (`mac_exists`).
- `runner.mac_mirror`: the workspace manifest last mirrored to the Mac; `runner.mac_erase`: every erase of a box.

All queries take the daemon's `psycopg_pool.AsyncConnectionPool` (`db`). Column names in updates are keyword names
of the code, never input.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg
from psycopg.rows import dict_row

from agent_runner.errors import RunnerError

BOX_STATES = ("setup", "free", "assigned", "erasing", "failed", "retired")
BOX_COLUMNS = (
    "id, name, host, ssh_port, serial, model, chip, cpus, memory_gib, disk_gib, erase_method, state, state_since,"
    " host_key, generation, problem, added_at, ecid"
)
MAC_COLUMNS = (
    "id, box_id, scope, task_id::text AS task_id, session_id::text AS session_id, requested_by::text AS requested_by,"
    " org_id::text AS org_id, wg_id::text AS wg_id, owner_id::text AS owner_id, triggered_by::text AS triggered_by,"
    " purpose, account, state, created_at, last_used_at, until, released_at, release_reason,"
    " booking_id::text AS booking_id, minimum_until, holder_session_id::text AS holder_session_id,"
    " holder_task_id::text AS holder_task_id, holder_seq"
)


@dataclass(frozen=True)
class Box:
    id: str
    name: str
    host: str
    ssh_port: int
    serial: str
    model: str
    chip: str
    cpus: int
    memory_gib: int
    disk_gib: int
    erase_method: str
    state: str
    state_since: datetime
    host_key: str | None
    generation: str | None
    problem: str | None
    added_at: datetime
    ecid: str | None = None
    """The box's ECID for the DFU restore from the controller (None: not cabled for it)."""


@dataclass(frozen=True)
class Mac:
    id: str
    box_id: str
    scope: str
    task_id: str
    session_id: str | None
    requested_by: str
    org_id: str
    wg_id: str
    owner_id: str | None
    triggered_by: str | None
    purpose: str
    account: str
    state: str
    created_at: datetime
    last_used_at: datetime
    until: datetime
    released_at: datetime | None = None
    release_reason: str | None = None
    booking_id: str | None = None
    """Scope `workgroup` (ADR-1106): the hub's booking this Mac carries out."""
    minimum_until: datetime | None = None
    """Scope `workgroup`: the end of the booking's minimum period; the Mac is never released before it."""
    holder_session_id: str | None = None
    """Scope `workgroup`: the session of the workgroup that holds the Mac now (None: nobody)."""
    holder_task_id: str | None = None
    holder_seq: int = 0
    """Scope `workgroup`: the hub's number of the last assignment carried out (0: none)."""

    @property
    def booked(self) -> bool:
        """The Mac carries out a workgroup's booking (scope `workgroup`, ADR-1106)."""
        return self.booking_id is not None


async def _rows(db: Any, query: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    async with db.connection() as conn:
        cursor = conn.cursor(row_factory=dict_row)
        await cursor.execute(query, params)
        return list(await cursor.fetchall())


# -- the stock ---------------------------------------------------------------------------------------------------


async def add_box(db: Any, box: Box) -> Box:
    """Add a box to the stock; a second box of the same name raises `mac_box_exists`."""
    try:
        rows = await _rows(
            db,
            f"INSERT INTO runner.mac_box ({BOX_COLUMNS}) VALUES ({', '.join(['%s'] * 18)}) RETURNING {BOX_COLUMNS}",
            (
                box.id,
                box.name,
                box.host,
                box.ssh_port,
                box.serial,
                box.model,
                box.chip,
                box.cpus,
                box.memory_gib,
                box.disk_gib,
                box.erase_method,
                box.state,
                box.state_since,
                box.host_key,
                box.generation,
                box.problem,
                box.added_at,
                box.ecid,
            ),
        )
    except psycopg.errors.UniqueViolation:
        raise RunnerError("mac_box_exists", box.name) from None
    return Box(**rows[0])


async def boxes(db: Any, *states: str) -> list[Box]:
    """Boxes of the stock (only the given states when any), by name."""
    query = f"SELECT {BOX_COLUMNS} FROM runner.mac_box"
    params: tuple[Any, ...] = ()
    if states:
        query += " WHERE state = ANY(%s)"
        params = (list(states),)
    return [Box(**row) for row in await _rows(db, query + " ORDER BY name", params)]


async def box(db: Any, box_id: str) -> Box | None:
    rows = await _rows(db, f"SELECT {BOX_COLUMNS} FROM runner.mac_box WHERE id = %s", (box_id,))
    return Box(**rows[0]) if rows else None


async def box_named(db: Any, name: str) -> Box | None:
    rows = await _rows(db, f"SELECT {BOX_COLUMNS} FROM runner.mac_box WHERE name = %s", (name,))
    return Box(**rows[0]) if rows else None


async def set_box(db: Any, box_id: str, *, expect: Sequence[str] | None = None, **fields: Any) -> Box | None:
    """Set columns of a box (only in one of the `expect` states, when given); None: not changed."""
    names = sorted(fields)
    query = f"UPDATE runner.mac_box SET {', '.join(f'{name} = %s' for name in names)} WHERE id = %s"
    params: tuple[Any, ...] = (*(fields[name] for name in names), box_id)
    if expect is not None:
        query += " AND state = ANY(%s)"
        params = (*params, list(expect))
    rows = await _rows(db, query + f" RETURNING {BOX_COLUMNS}", params)
    return Box(**rows[0]) if rows else None


async def stock(db: Any) -> dict[str, int]:
    """The number of boxes per state (every state of `BOX_STATES`, 0 when none)."""
    rows = await _rows(db, "SELECT state, count(*) AS n FROM runner.mac_box GROUP BY state")
    counts = dict.fromkeys(BOX_STATES, 0)
    counts.update({str(row["state"]): int(row["n"]) for row in rows})
    return counts


# -- dedicated Macs ----------------------------------------------------------------------------------------------


async def allocate(db: Any, build: Callable[[Box], Mac]) -> tuple[Box, Mac] | None:
    """Book the free box added first and insert the allocation `build(box)` in one transaction; None without a free
    box. A second live allocation of the task or session raises `mac_exists` (the box stays free)."""
    try:
        async with db.connection() as conn, conn.transaction():
            cursor = conn.cursor(row_factory=dict_row)
            await cursor.execute(
                f"SELECT {BOX_COLUMNS} FROM runner.mac_box WHERE state = 'free'"
                " ORDER BY added_at, name LIMIT 1 FOR UPDATE SKIP LOCKED"
            )
            found = await cursor.fetchone()
            if found is None:
                return None
            chosen = Box(**found)
            mac = build(chosen)
            await cursor.execute(
                "INSERT INTO runner.mac (id, box_id, scope, task_id, session_id, requested_by, org_id, wg_id,"
                " owner_id, triggered_by, purpose, account, state, created_at, last_used_at, until, booking_id,"
                " minimum_until, holder_session_id, holder_task_id, holder_seq)"
                f" VALUES ({', '.join(['%s'] * 21)}) RETURNING {MAC_COLUMNS}",
                (
                    mac.id,
                    chosen.id,
                    mac.scope,
                    mac.task_id,
                    mac.session_id,
                    mac.requested_by,
                    mac.org_id,
                    mac.wg_id,
                    mac.owner_id,
                    mac.triggered_by,
                    mac.purpose,
                    mac.account,
                    mac.state,
                    mac.created_at,
                    mac.last_used_at,
                    mac.until,
                    mac.booking_id,
                    mac.minimum_until,
                    mac.holder_session_id,
                    mac.holder_task_id,
                    mac.holder_seq,
                ),
            )
            row = await cursor.fetchone()
            await cursor.execute(
                f"UPDATE runner.mac_box SET state = 'assigned', state_since = %s WHERE id = %s RETURNING {BOX_COLUMNS}",
                (mac.created_at, chosen.id),
            )
            booked = await cursor.fetchone()
            assert row is not None
            assert booked is not None
            return Box(**booked), Mac(**row)
    except psycopg.errors.UniqueViolation:
        raise RunnerError("mac_exists") from None


async def mac(db: Any, mac_id: str) -> Mac | None:
    rows = await _rows(db, f"SELECT {MAC_COLUMNS} FROM runner.mac WHERE id = %s", (mac_id,))
    return Mac(**rows[0]) if rows else None


async def for_scope(db: Any, *, task_id: str, session_id: str | None) -> Mac | None:
    """The live Mac of the session (scope `session`) when `session_id` is given, else the live task Mac."""
    if session_id is not None:
        query, params = "scope = 'session' AND session_id = %s", (session_id,)
    else:
        query, params = "scope = 'task' AND task_id = %s", (task_id,)
    rows = await _rows(db, f"SELECT {MAC_COLUMNS} FROM runner.mac WHERE {query} AND state <> 'released'", params)
    return Mac(**rows[0]) if rows else None


async def for_booking(db: Any, booking_id: str) -> Mac | None:
    """The live Mac of a workgroup's booking (scope `workgroup`, ADR-1106)."""
    rows = await _rows(
        db,
        f"SELECT {MAC_COLUMNS} FROM runner.mac WHERE scope = 'workgroup' AND booking_id = %s AND state <> 'released'",
        (booking_id,),
    )
    return Mac(**rows[0]) if rows else None


async def last_for_booking(db: Any, booking_id: str) -> Mac | None:
    """The newest Mac of a workgroup's booking, also a released one (a replacement box takes over its minimum period,
    ADR-1106 section 2).
    A Mac whose box could not be prepared (`prepare_failed`) started nothing at the hub and is skipped."""
    rows = await _rows(
        db,
        f"SELECT {MAC_COLUMNS} FROM runner.mac WHERE scope = 'workgroup' AND booking_id = %s"
        " AND release_reason IS DISTINCT FROM 'prepare_failed' ORDER BY created_at DESC, id DESC LIMIT 1",
        (booking_id,),
    )
    return Mac(**rows[0]) if rows else None


async def held_by(db: Any, session_id: str) -> Mac | None:
    """The live booked Mac the session holds (ADR-1106)."""
    rows = await _rows(
        db,
        f"SELECT {MAC_COLUMNS} FROM runner.mac WHERE scope = 'workgroup' AND holder_session_id = %s"
        " AND state <> 'released'",
        (session_id,),
    )
    return Mac(**rows[0]) if rows else None


async def set_holder(
    db: Any,
    mac_id: str,
    *,
    wg_id: str,
    session_id: str | None,
    task_id: str | None,
    at: datetime,
    seq: int | None = None,
) -> Mac | None:
    """Give the assigned booked Mac to a session of its own workgroup, or to nobody (`session_id` None), and keep the
    hub's number of the assignment (`seq`, unchanged when None); None when the Mac is not assigned or belongs to another
    workgroup - a booked Mac never goes to another workgroup (ADR-1106 section 3). A session that holds another booked
    Mac raises `mac_exists` (`mac_holder_live`)."""
    try:
        rows = await _rows(
            db,
            "UPDATE runner.mac SET holder_session_id = %s, holder_task_id = %s, last_used_at = %s,"
            " holder_seq = COALESCE(%s, holder_seq)"
            f" WHERE id = %s AND scope = 'workgroup' AND wg_id = %s AND state = 'assigned' RETURNING {MAC_COLUMNS}",
            (session_id, task_id, at, seq, mac_id, wg_id),
        )
    except psycopg.errors.UniqueViolation:
        raise RunnerError("mac_exists") from None
    return Mac(**rows[0]) if rows else None


async def live(db: Any, *states: str) -> list[Mac]:
    """Dedicated Macs not released (only the given states when any), oldest first."""
    query = f"SELECT {MAC_COLUMNS} FROM runner.mac WHERE state <> 'released'"
    params: tuple[Any, ...] = ()
    if states:
        query += " AND state = ANY(%s)"
        params = (list(states),)
    return [Mac(**row) for row in await _rows(db, query + " ORDER BY created_at, id", params)]


async def set_mac(db: Any, mac_id: str, *, expect: Sequence[str] | None = None, **fields: Any) -> Mac | None:
    """Set columns of a dedicated Mac (only in one of the `expect` states, when given); None: not changed."""
    names = sorted(fields)
    query = f"UPDATE runner.mac SET {', '.join(f'{name} = %s' for name in names)} WHERE id = %s"
    params: tuple[Any, ...] = (*(fields[name] for name in names), mac_id)
    if expect is not None:
        query += " AND state = ANY(%s)"
        params = (*params, list(expect))
    rows = await _rows(db, query + f" RETURNING {MAC_COLUMNS}", params)
    return Mac(**rows[0]) if rows else None


async def holder(db: Any, box_id: str) -> Mac | None:
    """The live dedicated Mac of the box."""
    rows = await _rows(db, f"SELECT {MAC_COLUMNS} FROM runner.mac WHERE box_id = %s AND state <> 'released'", (box_id,))
    return Mac(**rows[0]) if rows else None


async def session_active(db: Any, session_id: str) -> bool:
    """The session is known on this device and not in a final state."""
    rows = await _rows(
        db, "SELECT 1 FROM runner.session WHERE id = %s AND state NOT IN ('stopped', 'failed')", (session_id,)
    )
    return bool(rows)


async def task_active(db: Any, task_id: str) -> bool:
    """A session of the task on this device is not in a final state."""
    rows = await _rows(
        db, "SELECT 1 FROM runner.session WHERE task_id = %s AND state NOT IN ('stopped', 'failed')", (task_id,)
    )
    return bool(rows)


# -- mirror and erasures -----------------------------------------------------------------------------------------


async def mirror(db: Any, mac_id: str, session_id: str, root: str) -> dict[str, str] | None:
    rows = await _rows(
        db,
        "SELECT manifest FROM runner.mac_mirror WHERE mac_id = %s AND session_id = %s AND root = %s",
        (mac_id, session_id, root),
    )
    return {str(path): str(sha) for path, sha in rows[0]["manifest"].items()} if rows else None


async def set_mirror(
    db: Any, mac_id: str, session_id: str, root: str, *, manifest: Mapping[str, str], at: datetime
) -> None:
    async with db.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.mac_mirror (mac_id, session_id, root, manifest, updated_at)"
            " VALUES (%s, %s, %s, %s::jsonb, %s) ON CONFLICT (mac_id, session_id, root)"
            " DO UPDATE SET manifest = excluded.manifest, updated_at = excluded.updated_at",
            (mac_id, session_id, root, json.dumps(dict(manifest), sort_keys=True), at),
        )


async def erase_started(db: Any, box_id: str, mac_id: str | None, method: str, at: datetime) -> None:
    """Record the start of an erase (an erase still open for the box is kept)."""
    async with db.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.mac_erase (box_id, mac_id, method, started_at) VALUES (%s, %s, %s, %s)"
            " ON CONFLICT (box_id) WHERE ended_at IS NULL DO NOTHING",
            (box_id, mac_id, method, at),
        )


async def erase_ended(db: Any, box_id: str, outcome: str, at: datetime) -> int | None:
    """Close the open erase of the box with its outcome; its duration in seconds, None when none was open."""
    rows = await _rows(
        db,
        "UPDATE runner.mac_erase SET ended_at = %s, outcome = %s WHERE box_id = %s AND ended_at IS NULL"
        " RETURNING started_at",
        (at, outcome, box_id),
    )
    return int((at - rows[0]["started_at"]).total_seconds()) if rows else None


async def erase_confirmed(db: Any, box_id: str, at: datetime) -> None:
    """Record that the source of the running erase of the box (the MDM or the DFU restore) confirmed it; the first
    confirmation is kept."""
    async with db.connection() as conn:
        await conn.execute(
            "UPDATE runner.mac_erase SET confirmed_at = %s"
            " WHERE box_id = %s AND ended_at IS NULL AND confirmed_at IS NULL",
            (at, box_id),
        )


async def erased_since_use(db: Any, box_id: str) -> bool:
    """True when every allocation of the box was followed by an erase its source confirmed (migration
    `0074_mac_erase_confirmed`): an erase started at or after the allocation's release with `confirmed_at` set. A box
    that was never assigned is True; a box with a live allocation is False."""
    rows = await _rows(
        db,
        "SELECT NOT EXISTS (SELECT 1 FROM runner.mac m WHERE m.box_id = %s AND NOT EXISTS ("
        "SELECT 1 FROM runner.mac_erase e WHERE e.box_id = m.box_id AND e.confirmed_at IS NOT NULL"
        " AND e.started_at >= m.released_at)) AS erased",
        (box_id,),
    )
    return bool(rows[0]["erased"])


async def open_erase(db: Any, box_id: str) -> dict[str, Any] | None:
    """The running erase of the box (`method`, `started_at`, `mdm_command`, `mdm_sent_at`, `package_command`,
    `confirmed_at`)."""
    rows = await _rows(
        db,
        "SELECT method, started_at, mdm_command, mdm_sent_at, package_command, confirmed_at FROM runner.mac_erase"
        " WHERE box_id = %s AND ended_at IS NULL",
        (box_id,),
    )
    return rows[0] if rows else None


async def set_erase_method(db: Any, box_id: str, method: str) -> None:
    """Switch the running erase of the box to another method (the DFU restore after a failed MDM erase), or start it
    again under its method. The erase that starts now is confirmed only by its own source: an earlier confirmation of
    the row (`confirmed_at`) is cleared with the commands of the old one."""
    async with db.connection() as conn:
        await conn.execute(
            "UPDATE runner.mac_erase SET method = %s, mdm_command = NULL, mdm_sent_at = NULL, package_command = NULL,"
            " confirmed_at = NULL WHERE box_id = %s AND ended_at IS NULL",
            (method, box_id),
        )


async def set_erase_mdm(db: Any, box_id: str, *, command: str, sent_at: datetime, package_command: str | None) -> None:
    """Keep the MDM state of the running erase of the box (`mdm.MdmEraser`)."""
    async with db.connection() as conn:
        await conn.execute(
            "UPDATE runner.mac_erase SET mdm_command = %s, mdm_sent_at = %s, package_command = %s"
            " WHERE box_id = %s AND ended_at IS NULL",
            (command, sent_at, package_command, box_id),
        )


async def last_erase(db: Any, box_id: str) -> dict[str, Any] | None:
    """The newest erase of the box (`method`, `started_at`, `ended_at`, `outcome`)."""
    rows = await _rows(
        db,
        "SELECT method, started_at, ended_at, outcome FROM runner.mac_erase WHERE box_id = %s"
        " ORDER BY started_at DESC, id DESC LIMIT 1",
        (box_id,),
    )
    return rows[0] if rows else None
