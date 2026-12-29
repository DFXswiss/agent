"""Why the hub gave a VM start of a workgroup no VM, and which devices take its test VMs (03-api.md section 6.1).

The two views of `GET /v1/device/workgroups/{wg}/operations` (`view`), read by the session tool
`list_workgroup_operations`. They decide nothing and write nothing.

- **`refused_starts`**: the starts of work VMs and test VMs of the workgroup in the period that have no VM: ended without
  one (`closed`), given up by their runner (`lapsed`) or waiting now (`waiting`); newest first. Each names the reason of
  its last judgement (`agent_hub.capacity.starts.REASONS`) and the figures that judgement read of the device that asked
  (`hub.work_start.held`), only while they belong to that reason; everything the hub did not keep is null, as every
  figure of a start from before the column. A start on its session's own device (the kind `work`) names no operation: the
  runner does not send it, so such a row cannot tell a test VM from a work VM. Never listed: a CI check, a start that got
  a VM or a grant (the hub does not learn whether a granted VM of the caller's own device booted), and a run whose
  operation another ticket carries.
- **`devices`**: the devices of the workgroup, whether each may take a test VM of a session on the asking device now, and
  the sizes its class offers. While the switch `placed_test_runs` is off a test VM starts only on its session's own device
  (`own_device_only`); while it is on, the devices are judged as a placement judges them, without their room.

A device's free figures appear only on a refused start, as its session was told them (`held_back`); the devices carry no
load, since it would tell of the work of others there.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.capacity import starts
from agent_hub.capacity.held import RESOURCES
from agent_hub.crypto.encoding import format_time
from agent_hub.events.paging import decode_cursor, encode_cursor
from agent_hub.runplace import store as runplace
from agent_hub.scheduler import load
from agent_hub.vm_size import CLASSES, class_sql

Connection = psycopg.Connection[Any]
SCAN = 500
"""The starts one request reads at most (ADR-1191). A page ends there also when it holds fewer rows than asked, and
`next_before` goes on behind them."""
DEVICES_MAX = 200
SEQ_MAX = 2**63 - 1

STARTS_SQL = (
    "SELECT w.seq, w.created_at, w.operation_id, s.task_id, w.session_id, w.kind, w.cpus, w.caller, d.name_hint,"
    " w.closed_at, w.expires_at, w.reason, w.held, w.room_elsewhere,"
    " EXISTS (SELECT 1 FROM hub.run_placement p WHERE p.work_start = w.seq"
    " AND (p.state IN ('placed', 'accepted', 'running') OR p.started_at IS NOT NULL))"
    " OR EXISTS (SELECT 1 FROM hub.work_placement p WHERE p.work_start = w.seq"
    " AND (p.state IN ('placed', 'accepted', 'running', 'stopped') OR p.started_at IS NOT NULL))"
    f" OR (w.operation_id IS NOT NULL AND {runplace.CARRIED_SQL})"
    " FROM (SELECT * FROM hub.work_start WHERE wg_id = %(wg)s AND granted_at IS NULL AND kind IN ('work', 'run')"
    " AND created_at >= %(since)s AND created_at < %(until)s{cursor}"
    " ORDER BY created_at DESC, seq DESC LIMIT %(scan)s) w"
    " JOIN hub.session s ON s.id = w.session_id JOIN hub.device d ON d.id = w.caller"
    " ORDER BY w.created_at DESC, w.seq DESC"
)
"""The newest starts without a grant (partial index `work_start_wg`), each with whether it has or had a VM."""
CURSOR_SQL = " AND (created_at, seq) < (%(at)s, %(seq)s)"
DEVICES_SQL = (
    f"SELECT d.id::text, d.name_hint, {class_sql('d')}, p.disconnected_at IS NULL AND p.last_heartbeat_at > %s"
    f"{load.ASSIGNED} LEFT JOIN hub.device_presence p ON p.device_id = d.id"
    " WHERE a.wg_id = %s AND a.unassigned_seq IS NULL ORDER BY d.id LIMIT %s"
)


def _seq(text: str) -> int:
    value = int(text)
    if not 0 <= value <= SEQ_MAX:
        raise ValueError("not a start")
    return value


def _state(closed: datetime | None, expires: datetime, now: datetime) -> tuple[str, datetime | None]:
    """The state of a start without a VM and when it ended."""
    if closed is not None:
        return "closed", closed
    return ("lapsed", expires) if expires <= now else ("waiting", None)


def _figures(reason: str | None, held: Mapping[str, Any] | None) -> dict[str, Any]:
    """The kept figures of the judgement that gave `reason`; each null without them."""
    if held is None or reason is None or held["reason"] != reason:
        return {"judged_at": None, **dict.fromkeys(RESOURCES)}
    return {"judged_at": held["at"], **{name: held[name] for name in RESOURCES}}


def refused(
    connection: Connection, wg: UUID, since: datetime, until: datetime, *, before: str | None, limit: int, now: datetime
) -> dict[str, Any]:
    """One page of the view `refused_starts` (module docstring)."""
    params: dict[str, Any] = {"wg": wg, "since": since, "until": until, "scan": SCAN + 1}
    if before is not None:
        params["at"], params["seq"] = decode_cursor(before, _seq)
    # never `str.format`: the statement holds the driver's own placeholders
    statement = STARTS_SQL.replace("{cursor}", "" if before is None else CURSOR_SQL)
    found = connection.execute(statement, params).fetchall()
    rows: list[dict[str, Any]] = []
    last = None
    for row in found[:SCAN]:
        if len(rows) == limit:
            break
        last = row
        if row[14]:
            continue
        state, ended = _state(row[9], row[10], now)
        rows.append(
            {
                "operation_id": None if row[2] is None else str(row[2]),
                "task_id": str(row[3]),
                "session_id": str(row[4]),
                "kind": row[5],
                "state": state,
                "cpus": row[6],
                "device_id": str(row[7]),
                "device_name": row[8],
                "created_at": format_time(row[1]),
                "ended_at": None if ended is None else format_time(ended),
                "reason": row[11],
                "room_elsewhere": row[13],
                **_figures(row[11], row[12]),
            }
        )
    more = last is not None and last is not found[-1]
    return {"refused_starts": rows, "next_before": encode_cursor(last[1], str(last[0])) if more and last else None}


def devices(
    connection: Connection, wg: UUID, org: UUID, source: str, *, placed: bool, now: datetime, online_seconds: int
) -> dict[str, Any]:
    """The view `devices` (module docstring) for the asking device `source`; `placed`: the switch
    `placed_test_runs`."""
    after = load.online_after(now, online_seconds)
    found = connection.execute(DEVICES_SQL, (after, wg, DEVICES_MAX + 1)).fetchall()
    if placed:
        candidates = load.candidates(connection, wg, now, online_seconds, run=True, reserved_now=False)
        classes, _held = runplace.eligible_targets(
            connection, source, [item.device_id for item in candidates], 0, now, org=org
        )
        takes = {item.device_id for item in starts._run_ranked(candidates, now)} & {
            device for device, name in classes.items() if name in CLASSES
        }
    else:
        takes = {str(row[0]) for row in found if row[3] and row[2] in CLASSES}
    return {
        "own_device_only": not placed,
        "devices": [
            {
                "device_id": str(row[0]),
                "device_name": row[1],
                "vm_class": row[2],
                "test_vm_cpus": sorted(CLASSES[row[2]].cpus) if row[2] in CLASSES else [],
                "online": bool(row[3]),
                "session_device": str(row[0]) == source,
                "takes_test_vms": str(row[0]) in takes,
            }
            for row in found[:DEVICES_MAX]
        ],
        "truncated": len(found) > DEVICES_MAX,
    }
