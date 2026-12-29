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
  offers it, who is weighed (`capacity.starts.run_open`). In a list that is cut a device with repeated start failures
  that none of the devices read pushes out has null: whether a sound one follows behind the cut is not known.

A device's free figures appear only on a refused start, as its session was told them (`held_back`); the devices carry no
load, since it would tell of the work of others there. What is read of a device as it is now - its name, class and
presence - is read only while it serves the workgroup (`SERVES`): it is assigned there and the platform log does not
exclude it (`PlatformState.excluded`, from the verified state the request holds for its right already). Excluded is a
platform device whose certification its membership rests on has ended, also when it was certified again with new keys
under the same ID, and one that joined by itself while the organization has no platform access; its rows may still
stand. A start keeps the ID of the device that asked, and its name is null once that device serves the workgroup no
more, since the name of today may be that of another workgroup's device; the devices view leaves such a device out. Both
answers name the workgroup they belong to, so the runner takes none of another one, and the cursor of the starts holds
only the time and the random `page_key` of a row: the row's number (`seq`) counts the starts of every organization.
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
from agent_hub.device.access import OrgView
from agent_hub.events.paging import decode_cursor, encode_cursor
from agent_hub.runplace import store as runplace
from agent_hub.scheduler import health, load
from agent_hub.scheduler.core import Candidate, Capacity
from agent_hub.vm_size import CLASSES, class_sql

Connection = psycopg.Connection[Any]
SCAN = 50
"""The starts one request reads at most (ADR-1191). A page ends there also when it holds fewer rows than asked, and
`next_before` goes on behind them."""
DEVICES_MAX = 50
"""The devices the view `devices` reads, judges and lists at most: each is up to one read of the disk per table with
empty caches, and the answer stays within 100 ms then too (ADR-1191)."""
SERVES = (
    f"{load.ASSIGNED} WHERE a.wg_id = %(wg)s AND a.unassigned_seq IS NULL"
    " AND NOT (a.device_id = ANY(%(excluded)s::uuid[]))"
)
"""The devices that serve the workgroup `wg` now (module docstring); `excluded`: `OrgView.excluded`."""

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
    "SELECT w.page_key, w.created_at, w.operation_id, w.session_id, w.task_id, w.kind, w.cpus, w.caller, w.closed_at,"
    " w.expires_at, w.reason, w.held, w.room_elsewhere,"
    " CASE WHEN w.kind = 'run' THEN (SELECT true FROM hub.run_placement p WHERE p.work_start = w.seq"
    " AND (p.state IN ('placed', 'accepted', 'running') OR p.started_at IS NOT NULL) LIMIT 1) IS TRUE"
    f" OR {runplace.CARRIED_SQL}"
    " ELSE (SELECT true FROM hub.work_placement p WHERE p.work_start = w.seq"
    " AND (p.state IN ('placed', 'accepted', 'running', 'stopped') OR p.started_at IS NOT NULL) LIMIT 1) IS TRUE"
    f" OR {UNKNOWN_SQL} END"
    " FROM (SELECT * FROM hub.work_start WHERE wg_id = %(wg)s AND granted_at IS NULL AND kind IN ('work', 'run')"
    " AND created_at >= %(since)s AND created_at < %(until)s{cursor}"
    " ORDER BY created_at DESC, page_key DESC LIMIT %(scan)s) w"
    " ORDER BY w.created_at DESC, w.page_key DESC"
)
"""The newest starts without a grant (partial index `work_start_wg`), each with whether it has, had or may have had a
VM. The placements of the ticket itself are probed with `LIMIT 1`, no `EXISTS`: the planner may answer an `EXISTS` of
the select list whose only tie to the row is an equality from a scan of the whole table (ADR-1191).
`runplace.CARRIED_SQL` is an `EXISTS` with a second tie (`<>`), which leaves the planner its two index probes alone."""
CURSOR_SQL = " AND (created_at, page_key) < (%(at)s, %(key)s)"
NAMES_SQL = f"SELECT d.id, d.name_hint{SERVES} AND a.device_id = ANY(%(devices)s)"
"""The names of the devices of a page that serve the workgroup now, by primary key (module docstring)."""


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
    connection: Connection,
    wg: UUID,
    org: OrgView,
    since: datetime,
    until: datetime,
    *,
    before: str | None,
    limit: int,
    now: datetime,
) -> dict[str, Any]:
    """One page of the view `refused_starts` (module docstring): two statements at most."""
    params: dict[str, Any] = {"wg": wg, "since": since, "until": until, "scan": SCAN + 1}
    if before is not None:
        params["at"], params["key"] = decode_cursor(before, UUID)
    # never `str.format`: the statement holds the driver's own placeholders
    statement = STARTS_SQL.replace("{cursor}", "" if before is None else CURSOR_SQL)
    found = connection.execute(statement, params).fetchall()
    page: list[tuple[Any, ...]] = []
    last = None
    for row in found[:SCAN]:
        if len(page) == limit:
            break
        last = row
        if not row[13]:
            page.append(row)
    names: dict[UUID, str | None] = {}
    if page:
        asked = {"wg": wg, "excluded": list(org.excluded), "devices": list({row[7] for row in page})}
        names = dict(connection.execute(NAMES_SQL, asked).fetchall())
    rows: list[dict[str, Any]] = []
    for row in page:
        state, ended = _state(row[8], row[9], now)
        rows.append(
            {
                "operation_id": None if row[2] is None else str(row[2]),
                "task_id": str(row[4]),
                "session_id": str(row[3]),
                "kind": row[5],
                "state": state,
                "cpus": row[6],
                "device_id": str(row[7]),
                "device_name": names.get(row[7]),
                "created_at": format_time(row[1]),
                "ended_at": None if ended is None else format_time(ended),
                "reason": row[10],
                "room_elsewhere": row[12],
                **_figures(row[10], row[11]),
            }
        )
    more = last is not None and last is not found[-1]
    following = encode_cursor(last[1], str(last[0])) if more and last else None
    return {"workgroup_id": str(wg), "refused_starts": rows, "next_before": following}


def devices_sql() -> str:
    """The first `DEVICES_MAX` devices of a workgroup with what a placed run asks of them: no session, no key and no
    capacity, which `load.candidates` reads for a new session (ADR-1774 section 1). The conditions that do not depend on
    the moment are those of the candidates (`load.device_sql`; `SERVES` leaves out the excluded ones)."""
    return (
        f"SELECT d.id::text, d.name_hint, {class_sql('d')},"
        " (SELECT p.disconnected_at IS NULL AND p.last_heartbeat_at > %(after)s FROM hub.device_presence p"
        " WHERE p.device_id = d.id), d.placement_paused_at IS NULL, d.kind,"
        f" d.load_score, d.load_measured_at, {runner_version.meets_sql('d')}, (TRUE{load.device_sql(run=True)})"
        f"{SERVES} ORDER BY a.device_id LIMIT %(most)s"
    )


def _takers(
    connection: Connection, found: Collection[tuple[Any, ...]], org: UUID, source: str, now: datetime
) -> tuple[set[str], set[str]]:
    """The devices of `found` (`devices_sql`) a placed run of some size may go to now, whatever room they have (module
    docstring), and those with repeated start failures it may go to only because `found` has no sound one of their size:
    a device out of the question for a size never pushes out one that may take it."""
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
    failing: set[str] = set()
    for cpus in {size for cls in CLASSES.values() for size in cls.cpus}:
        wanted = starts.run_classes(cpus, None)
        sized = [item for item in candidates if classes.get(item.device_id) in wanted]
        for item in starts.run_open(sized, now):
            (takers if item.start_failures < health.FAILING_THRESHOLD else failing).add(item.device_id)
    return takers, failing - takers


def devices(
    connection: Connection, wg: UUID, org: OrgView, source: str, *, placed: bool, now: datetime, online_seconds: int
) -> dict[str, Any]:
    """The view `devices` (module docstring) for the asking device `source`; `placed`: the switch
    `placed_test_runs`. A longer list is cut and says so (`truncated`); what it cannot judge then is null."""
    asked = {"wg": wg, "excluded": list(org.excluded), "after": load.online_after(now, online_seconds)}
    read = connection.execute(devices_sql(), {**asked, "most": DEVICES_MAX + 1}).fetchall()
    found = read[:DEVICES_MAX]
    cut = len(read) > DEVICES_MAX
    failing: set[str] = set()
    if placed:
        takes, failing = _takers(connection, found, org.org.id, source, now)
    else:
        takes = {str(row[0]) for row in found if row[3] and row[2] in CLASSES}
    return {
        "workgroup_id": str(wg),
        "own_device_only": not placed,
        "devices": [
            {
                "device_id": str(row[0]),
                "device_name": row[1],
                "vm_class": row[2],
                "test_vm_cpus": sorted(CLASSES[row[2]].cpus) if row[2] in CLASSES else [],
                "online": bool(row[3]),
                "session_device": str(row[0]) == source,
                "takes_test_vms": (None if cut else True) if str(row[0]) in failing else str(row[0]) in takes,
            }
            for row in found
        ],
        "truncated": cut,
    }
