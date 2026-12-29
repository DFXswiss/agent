"""Why the hub gave a VM start of a workgroup no VM, and which devices take its test VMs (03-api.md section 6.1).

The two views of `GET /v1/device/workgroups/{wg}/operations` (`view`), read by the session tool
`list_workgroup_operations`. They decide nothing and write nothing.

- **`refused_starts`**: the starts of work VMs and test VMs of the workgroup in the period that have no VM: ended
  without one (`closed`), given up by their runner (`lapsed`) or waiting now (`waiting`); newest first. Each names the
  reason of its last judgement (`agent_hub.capacity.starts.REASONS`) and the figures that judgement read of the device
  that asked (`hub.work_start.held`), only while they belong to that reason; everything the hub did not keep is null,
  as every figure of a start from before the column. The reason of a start the hub places covers every device that may
  take it, its figures are those of the asking device alone. A start on its session's own device (the kind `work`) names
  no operation: the runner does not send it, so such a row cannot tell a test VM from a work VM. Never listed: a CI
  check, a start that got a VM or holds a grant (the hub does not learn whether a granted VM of the caller's own
  device booted), a run whose operation another ticket carries, and a start on its own device the hub cannot tell from
  a granted one (`UNKNOWN_SQL`).
- **`devices`**: the devices of the workgroup, whether each may take a test VM of a session on the asking device now,
  and the sizes its class offers. While the switch `placed_test_runs` is off a test VM starts only on its session's own
  device (`own_device_only`); while it is on, the devices are judged as a placement judges them, without their room:
  first who may take a placed run (`runplace.eligible_targets`), then, for each size among the devices whose class
  offers it, who is weighed (`capacity.starts.run_open`).

A device's free figures appear only on a refused start, as its session was told them (`held_back`); the devices carry no
load, since it would tell of the work of others there. What is read of a device as it is now - its name, class and
presence - is read only while it is assigned to the workgroup (`load.ASSIGNED`): a start keeps the ID of the device that
asked, and its name is null once that device left, since the name of today may be that of another workgroup's device.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.billing import credit
from agent_hub.capacity import starts
from agent_hub.capacity.held import RESOURCES
from agent_hub.crypto.encoding import format_time
from agent_hub.device import runner_version
from agent_hub.events.paging import decode_cursor, encode_cursor
from agent_hub.runplace import store as runplace
from agent_hub.scheduler import health, load
from agent_hub.scheduler.core import Candidate, Capacity
from agent_hub.vm_size import CLASSES, class_sql

Connection = psycopg.Connection[Any]
SCAN = 250
"""The starts one request reads at most (ADR-1191). A page ends there also when it holds fewer rows than asked, and
`next_before` goes on behind them."""
DEVICES_MAX = 200
"""The devices the view `devices` reads, judges and lists at most (ADR-1191)."""
SEQ_MAX = 2**63 - 1

UNKNOWN_SQL = (
    "(w.reason IS NULL AND (w.closed_at IS NOT NULL OR w.target IS NOT NULL)"
    " AND (SELECT true FROM hub.work_placement p WHERE p.work_start = w.seq LIMIT 1) IS NOT TRUE)"
)
"""A start of the kind `work` without a grant time that may have had a grant all the same. A row from before migration
`20261219213156_work_start_granted_at` has none, whatever it got; a grant clears the reason and a close keeps it, so one
that ended without a reason was granted then, or was closed before its first judgement: the hub cannot tell. One that
ended with a reason had no grant at its end: a judgement took a refused or lapsed grant back, whose VM never booted. A
placement the hub made (`hub.work_placement`) tells by itself whether its VM started."""
STARTS_SQL = (
    "SELECT w.seq, w.created_at, w.operation_id, w.session_id, w.kind, w.cpus, w.caller, w.closed_at, w.expires_at,"
    " w.reason, w.held, w.room_elsewhere,"
    " CASE WHEN w.kind = 'run' THEN (SELECT true FROM hub.run_placement p WHERE p.work_start = w.seq"
    " AND (p.state IN ('placed', 'accepted', 'running') OR p.started_at IS NOT NULL) LIMIT 1) IS TRUE"
    f" OR {runplace.CARRIED_SQL}"
    " ELSE (SELECT true FROM hub.work_placement p WHERE p.work_start = w.seq"
    " AND (p.state IN ('placed', 'accepted', 'running', 'stopped') OR p.started_at IS NOT NULL) LIMIT 1) IS TRUE"
    f" OR {UNKNOWN_SQL} END"
    " FROM (SELECT * FROM hub.work_start WHERE wg_id = %(wg)s AND granted_at IS NULL AND kind IN ('work', 'run')"
    " AND created_at >= %(since)s AND created_at < %(until)s{cursor}"
    " ORDER BY created_at DESC, seq DESC LIMIT %(scan)s) w"
    " ORDER BY w.created_at DESC, w.seq DESC"
)
"""The newest starts without a grant (partial index `work_start_wg`), each with whether it has, had or may have had a
VM. Each placement is probed with `LIMIT 1`, never `EXISTS`: the planner may answer an `EXISTS` of the select list from
a scan of the whole table (ADR-1191)."""
CURSOR_SQL = " AND (created_at, seq) < (%(at)s, %(seq)s)"
TASKS_SQL = "SELECT id, task_id FROM hub.session WHERE id = ANY(%s)"
"""The tasks of the sessions of a page, by primary key: a session never changes its task or its workgroup."""
NAMES_SQL = (
    f"SELECT d.id, d.name_hint{load.ASSIGNED} WHERE a.wg_id = %s AND a.unassigned_seq IS NULL AND a.device_id = ANY(%s)"
)
"""The names of the devices of a page that serve the workgroup now, by primary key (module docstring)."""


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
    """One page of the view `refused_starts` (module docstring): three statements at most."""
    params: dict[str, Any] = {"wg": wg, "since": since, "until": until, "scan": SCAN + 1}
    if before is not None:
        params["at"], params["seq"] = decode_cursor(before, _seq)
    # never `str.format`: the statement holds the driver's own placeholders
    statement = STARTS_SQL.replace("{cursor}", "" if before is None else CURSOR_SQL)
    found = connection.execute(statement, params).fetchall()
    page: list[tuple[Any, ...]] = []
    last = None
    for row in found[:SCAN]:
        if len(page) == limit:
            break
        last = row
        if not row[12]:
            page.append(row)
    tasks: dict[UUID, UUID] = {}
    names: dict[UUID, str | None] = {}
    if page:
        tasks = dict(connection.execute(TASKS_SQL, (list({row[3] for row in page}),)).fetchall())
        names = dict(connection.execute(NAMES_SQL, (wg, list({row[6] for row in page}))).fetchall())
    rows: list[dict[str, Any]] = []
    for row in page:
        state, ended = _state(row[7], row[8], now)
        rows.append(
            {
                "operation_id": None if row[2] is None else str(row[2]),
                "task_id": str(tasks[row[3]]),
                "session_id": str(row[3]),
                "kind": row[4],
                "state": state,
                "cpus": row[5],
                "device_id": str(row[6]),
                "device_name": names.get(row[6]),
                "created_at": format_time(row[1]),
                "ended_at": None if ended is None else format_time(ended),
                "reason": row[9],
                "room_elsewhere": row[11],
                **_figures(row[9], row[10]),
            }
        )
    more = last is not None and last is not found[-1]
    return {"refused_starts": rows, "next_before": encode_cursor(last[1], str(last[0])) if more and last else None}


def devices_sql() -> str:
    """The first `DEVICES_MAX` devices of a workgroup with what a placed run asks of them: no session, no key and no
    capacity, which `load.candidates` reads for a new session (ADR-1774 section 1). The conditions that do not depend on
    the moment are those of the candidates (`load.structural_sql`)."""
    return (
        f"SELECT d.id::text, d.name_hint, {class_sql('d')},"
        " p.disconnected_at IS NULL AND p.last_heartbeat_at > %(after)s, d.placement_paused_at IS NULL, d.kind,"
        f" d.load_score, d.load_measured_at, {runner_version.meets_sql('d')}, (TRUE{load.structural_sql(run=True)})"
        f"{load.ASSIGNED} LEFT JOIN hub.device_presence p ON p.device_id = d.id"
        " WHERE a.wg_id = %(wg)s AND a.unassigned_seq IS NULL ORDER BY a.device_id LIMIT %(most)s"
    )


def _takers(
    connection: Connection, found: Collection[tuple[Any, ...]], org: UUID, source: str, now: datetime
) -> set[str]:
    """The devices of `found` (`devices_sql`) a placed run of some size may go to now, whatever room they have (module
    docstring): a device out of the question for a size never pushes out one that may take it."""
    able = [row for row in found if row[9]]
    ids = [str(row[0]) for row in able]
    # ticket 0: no ticket, so no device is held back after its refusal
    classes, _held = runplace.eligible_targets(connection, source, ids, 0, now, org=org)
    unpaid = any(row[5] == "platform" for row in able) and credit.exhausted(connection, org, now)
    failed = health.failures(connection, now, ids)
    candidates = [
        Candidate(
            device_id=str(row[0]),
            online=bool(row[3]) and bool(row[4]),
            capacity=Capacity(),
            unpaid=unpaid and row[5] == "platform",
            load=load.stored_load(row[6], row[7]),
            start_failures=failed.get(str(row[0]), 0),
            below_minimum=not row[8],
        )
        for row in able
    ]
    takers: set[str] = set()
    for cpus in {size for cls in CLASSES.values() for size in cls.cpus}:
        wanted = starts.run_classes(cpus, None)
        sized = [item for item in candidates if classes.get(item.device_id) in wanted]
        takers.update(item.device_id for item in starts.run_open(sized, now))
    return takers


def devices(
    connection: Connection, wg: UUID, org: UUID, source: str, *, placed: bool, now: datetime, online_seconds: int
) -> dict[str, Any]:
    """The view `devices` (module docstring) for the asking device `source`; `placed`: the switch
    `placed_test_runs`. A longer list is cut and says so (`truncated`): the devices are judged among those listed."""
    after = load.online_after(now, online_seconds)
    read = connection.execute(devices_sql(), {"after": after, "wg": wg, "most": DEVICES_MAX + 1}).fetchall()
    found = read[:DEVICES_MAX]
    if placed:
        takes = _takers(connection, found, org, source, now)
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
            for row in found
        ],
        "truncated": len(read) > DEVICES_MAX,
    }
