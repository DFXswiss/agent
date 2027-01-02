"""The refused starts of session VMs (ADR-5880 sections 2 and 4, `hub.vm_refusal`, contracts/changes/VM-REFUSAL.md).

For want of room a device refuses only the order to make or start a VM for which memory or disk is short at that moment.
Its `failed` transition then carries the refusal: the resource, what the VM needs and what the device measured. The
order is the start of the session the transition names. Only this refusal is stored here: an incomplete order and one
that fails the checks against a dishonest hub are refused as such, without figures (ADR-820 sections 3 and 4).

- `record` stores it in the transaction of that transition (`agent_hub.sessions.transitions.apply`), before the next
  attempt is placed, with the figure the hub judged the device by then (`reported_mib`).
- `settle` runs with every capacity a heartbeat changes (`agent_hub.stream.presence.heartbeat`): a refusal ends
  (`changed_at`) once that figure moved by what was missing, at most by `CHANGE_MIB`; less is the noise of a
  measurement. It ends once and for good, so a later figure that happens to be the old one holds nothing back.
- `standing` is read with the candidates of a placement (`OPEN_SQL`, `agent_hub.scheduler.load.candidates_sql`): while a
  refusal stands, no VM that needs as much or more is ordered there (`holds`); a session that joins a running VM, and a
  smaller VM, are judged as ever.
- `newest` serves the newest refusal of each device with its cause (`GET /v1/orgs/{org}/devices`).
- `frames` carries the same value to the open pages of the organizations that list the device, after the commit that
  stored a refusal or its end (the frame `device_refusal`, KONZEPT E-105): no page waits for its next read.

A runner from before the change sends no refusal: nothing is stored, and the device takes nothing until its next
heartbeat, as for every refusal (`Candidate.refused`). Rows are never removed (rule E-66).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.db.arrays import uuid_array
from agent_hub.scheduler import counters
from agent_hub.scheduler.diskroom import CONTAINER_FREE, CONTAINER_STARTING, VM_HOST_MIB
from agent_hub.stream.publish import Audience, publish

Connection = psycopg.Connection[Any]
Frames = tuple[tuple[UUID, dict[str, Any]], ...]
"""The data of the frame `FRAME` for each organization (`frames`)."""
REPORTS = "refusal_reports"
"""The device state field that tells a runner that this hub reads `refusal` of a failed transition and the counter
`disk_container_starting_mib` of a heartbeat; an older hub refuses both."""
FRAME = "device_refusal"
"""The frame of `GET /v1/stream` that carries the newest refusal of one device."""
REASON = "capacity_exhausted"
"""The failure reason of a refused start."""
MEMORY, DISK = "memory", "disk"
"""What was short: the free RAM or the free disk."""
CHANGE_MIB = VM_HOST_MIB
"""The largest change of the reported figure a refusal waits for (`settle`): the host share of one VM."""


@dataclass(frozen=True)
class Refused:
    """What a device reported with a refused start: the resource, what the VM needs and what the device had free."""

    resource: str
    need_mib: int
    free_mib: int


def reported_mib(resource: str, capacity: Mapping[str, Any]) -> int | None:
    """The figure of a stored capacity the hub judges `resource` by; None when the device does not report it: the free
    RAM less the queue (`agent_hub.scheduler.core.Capacity.host_free_mib`), or the free disk of the container less the
    VMs being started (`diskroom.session_room_mib`, before its reserve and the hub's promises)."""
    if resource == DISK:
        free = capacity.get(CONTAINER_FREE, capacity.get("disk_free_mib"))
        return None if free is None else max(counters.count(free) - counters.count(capacity.get(CONTAINER_STARTING)), 0)
    free = capacity.get("memory_measured_free_mib", capacity.get("memory_free_mib"))
    return None if free is None else max(counters.count(free) - counters.count(capacity.get("memory_queued_mib")), 0)


def record(connection: Connection, session_id: UUID | str, refused: Refused | None, now: datetime) -> Frames:
    """Store the refusal of the start of `session_id` by its device; the `frames` to send after the commit, none when no
    row was written. A device that does not report the figure can show no change of it: its refusal is stored as ended,
    so it holds nothing back."""
    if refused is None:
        return ()
    row = connection.execute(
        "SELECT s.device_id, d.capacity FROM hub.session s JOIN hub.device d ON d.id = s.device_id WHERE s.id = %s",
        (session_id,),
    ).fetchone()
    if row is None:
        return ()
    reported = reported_mib(refused.resource, row[1] or {})
    written = connection.execute(
        "INSERT INTO hub.vm_refusal (session_id, device_id, resource, need_mib, free_mib, reported_mib, refused_at,"
        " changed_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (session_id) DO NOTHING RETURNING 1",
        (
            session_id,
            row[0],
            refused.resource,
            refused.need_mib,
            refused.free_mib,
            reported,
            now,
            now if reported is None else None,
        ),
    ).fetchone()
    return () if written is None else frames(connection, row[0])


SETTLE_SQL = (
    "UPDATE hub.vm_refusal SET changed_at = %(now)s WHERE device_id = %(device)s AND changed_at IS NULL"
    " AND coalesce(abs(reported_mib - CASE WHEN resource = 'disk' THEN %(disk)s::bigint ELSE %(memory)s::bigint END)"
    f" >= least({CHANGE_MIB}, greatest(need_mib - free_mib, 1)), true) RETURNING 1"
)
"""The refusals of a device its newly reported figures end (module docstring), by the partial index `vm_refusal_open`,
which holds only the ones that stand."""


def settle(connection: Connection, device_id: UUID, capacity: Mapping[str, Any], now: datetime) -> bool:
    """End the refusals of the device that the capacity it reports now changed (`SETTLE_SQL`); a figure it no longer
    reports ends them as well. Whether one ended."""
    params = {
        "now": now,
        "device": device_id,
        "disk": reported_mib(DISK, capacity),
        "memory": reported_mib(MEMORY, capacity),
    }
    return bool(connection.execute(SETTLE_SQL, params).fetchall())


OPEN_SQL = (
    "ARRAY(SELECT f.resource || ':' || f.need_mib || ':' || f.free_mib FROM hub.vm_refusal f"
    " WHERE f.device_id = d.id AND f.changed_at IS NULL)"
)
"""The refusals that stand of a device `d`, for the candidates' statement (`standing` reads them)."""


def standing(found: Iterable[str] | None) -> tuple[Refused, ...]:
    """The refusals of a candidate's column `OPEN_SQL`."""
    rows = [item.split(":") for item in found or ()]
    return tuple(Refused(resource, int(need), int(free)) for resource, need, free in sorted(rows))


def holds(refusals: Iterable[Refused], memory_mib: int, disk_mib: int) -> str:
    """What a standing refusal says against a new VM that takes `memory_mib` (`diskroom.footprint_mib`) and `disk_mib`
    (`diskroom.start_mib`) on the device, as `Fit.short` names it; empty when none of them was for a VM of its size or a
    smaller one."""
    for item in refusals:
        need = disk_mib if item.resource == DISK else memory_mib
        if need >= item.need_mib:
            return f"{item.resource} need_mib={need} free_mib={item.free_mib} refused=unchanged"
    return ""


NEWEST_SQL = (
    "SELECT i.id::text, f.resource, f.need_mib, f.free_mib, f.refused_at, f.changed_at"
    " FROM unnest(%s::uuid[]) AS i (id) CROSS JOIN LATERAL (SELECT * FROM hub.vm_refusal r WHERE r.device_id = i.id"
    " ORDER BY r.refused_at DESC, r.session_id DESC LIMIT 1) f"
)
"""The newest refusal of every named device, one probe of the index `vm_refusal_device` each."""


def newest(connection: Connection, devices: Sequence[str]) -> dict[str, dict[str, Any]]:
    """`vm_refusal` of the rows of a device list, by device ID: what was short, what the VM needed, what the device had
    free, when, and when its figures changed (null while they have not, so it gets no such order). Nothing about the
    session: a platform device refuses starts of every organization it serves."""
    if not devices:
        return {}
    rows = connection.execute(NEWEST_SQL, (uuid_array(devices),)).fetchall()
    return {
        str(row[0]): {
            "resource": row[1],
            "need_mib": int(row[2]),
            "free_mib": int(row[3]),
            "refused_at": format_time(row[4]),
            "changed_at": None if row[5] is None else format_time(row[5]),
        }
        for row in rows
    }


def frames(connection: Connection, device_id: UUID | str) -> Frames:
    """The frame `FRAME` with the newest refusal of the device for each organization that lists the device; the caller
    sends them after its commit."""
    from agent_hub.operations.waiting import ORGS_SQL  # noqa: PLC0415 - that package places with this one

    device = str(device_id)
    data = {"device_id": device, "vm_refusal": newest(connection, [device])[device]}
    return tuple((org, data) for _device, org in connection.execute(ORGS_SQL, ([device],)).fetchall())


def announce(found: Iterable[tuple[UUID, dict[str, Any]]]) -> None:
    """Send the `frames` of a committed change."""
    for org, data in found:
        publish(Audience("org", org), FRAME, data)
