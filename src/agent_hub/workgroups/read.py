"""Workgroup and device lists (03-api.md section 4.5).

- `workgroup(wg)`: `{wg_id, org_id, is_default, epoch, devices, members, vm_per_task, session_vm_cpus}` (the route
  adds the default placement, `agent_hub.placement.service.view`; `session_vm_cpus` the size of the workgroup's session
  VM in packages, `agent_hub.workgroups.session_vm`); `epoch` is the current epoch of
  the workgroup key (`scope_epoch`), `devices` the active devices assigned to the workgroup (active org members with
  `device.state = active`; the list also names central executors, which the scheduler and the placement choice pass
  over), newest enrolment first, with presence, capacity,
  `capacity_low`, `assigned_via` (`org` for a device assigned to the whole organization, else `workgroup`; display
  data, clients decide key recipients from the verified log, ADR-075 section 5) and `vms` (the workgroup's live VMs
  on the device with their occupying sessions, their golden and the switch status `upgrade` the device reported with
  what the hub stored of it, `agent_hub.vmswitch.service.shown`, ADR-093 section 3), and their `stand`: what keeps
  each on the device and what it costs there, `agent_hub.vmswitch.stand`) and `name_hint` (the
  hardware name its runner proposed, `agent_hub.device.name_hint`; absent while none is known); `members` the users
  with access (active members, not revoked), newest grant first. With `outdated` (LISTS-ADMIN) the answer is what a
  row of the list of workgroups shows: `outdated_total`, the workgroup's outdated VMs, `devices` only those of the first
  ones with these VMs alone, each with at most as many `holds`, `sessions` and `without_state` and their numbers
  (`agent_hub.vmswitch.service.first`), `outdated_more`, whether there are more of them than `devices` names, and no
  `members`.
- `candidates(wg)`: the platform devices the browser may assign to the workgroup (03-api.md section 4.6.1 step 1):
  certified (`certified_seq` = `platform_seq` of the `device_certify` entry the browser verifies), `active`, not yet
  assigned to it, and only when the org has platform access (ADR-026; otherwise none). Order: online devices first,
  then the highest stored free figure (the scarcest of CPU, RAM and disk, ADR-2020 D-2020-15) while every online device
  has one, the most free RAM (`Capacity.free_ram_mib`), the smallest ID - the browser picks the first one, and an
  offline device would leave the first task waiting.
- `org_devices(org, user)`: every active device member of the org (org devices and assigned platform devices) with
  state, presence (`last_seen_at` = the last heartbeat, kept after the device went offline; NULL for a device
  without a stored contact, `agent_hub.stream.presence`), agent version, capacity, `capacity_low`
  with `capacity_reasons` (`scheduler.core.Capacity.warning`, also in `workgroup` and `candidates`), the workgroups it
  is assigned to, `assigned_org` (assigned to the whole organization) and `vms` (live VMs of the
  workgroups the user can read, with workgroup, occupying sessions and `stand` as above, ordered by VM ID),
  `name_hint` (as above) and
  `host_name` (the host name of a platform device, `agent_hub.device.host_name`, ADR-3033; absent while none is known
  and always for an org device); newest enrolment first. A platform device also carries `serves` (ADR-471, rule
  E-50): the number of organizations it serves (it joins every organization with platform access by itself; one
  that excludes it for lack of platform access does not count), whether it joined this one by itself
  (`agent_hub.platformjoin.sql.self_joined`), and its occupying sessions and live VMs over every organization - counts
  only, nothing about other organizations.
  Every row carries `retired` (ADR-1006, `retirement_json`): a device a platform operator retired stays in this list
  while its org membership is active, with state `removed` and `{at, by, reason}`, so that the clients, which build the
  org's device list from the verified log, leave it out and show its admins the owed removal; null for every other row.
  Every row carries `runner_version` (KONZEPT E-89, `agent_hub.device.runner_version.state_json`): the running and the
  expected runner version and the state, `below_minimum_version` for a device the hub gives no work. Every row
  carries `start_failures` (rule E-78 point 6, task 01a29cae, `agent_hub.scheduler.health.state_json`): the starts
  that failed on the device in the hub's window and whether they take it out of the placement of new sessions; and
  `operations_waiting` (`agent_hub.operations.waiting.shown`): the accepted operations whose start the device has
  not reported for over two minutes, with the age of the oldest, as a job stored them.

Every device row of these lists carries the capacity fields of `agent_hub.scheduler.core.Capacity.fields` (the reported
`capacity`, `capacity_low` with `capacity_reasons`, `memory_use` and `load`): the scheduler's own rule, served once,
which the clients show without judging the inputs again. `load` is the device's one load score with the two figures
behind it and whether it is fresh (ADR-819, `agent_hub.scheduler.load.load_json`; null for a device that never reported
a measurement), and the free figure the hub stored with the same measurement (`free`, `free_binding`, `free_shares`;
ADR-2020 D-2020-15), read from its columns, never computed here.

Both lists are bounded (ADR-086 section 2, `agent_hub.events.paging`): without `before`/`limit` at most `DEVICES_MAX`
devices (the newest enrolments; `truncated: true` when cut, the candidates are ranked within them), or one page in
the stable order `enrolled_at DESC, id DESC` with `next_before` (a page of candidates keeps that order: presence and
capacity change between two pages and would make a ranked page skip or repeat devices).

`org_devices` also takes the filters `retired` (`RETIRED`), `kind` (`KINDS`) and `device`, and `candidates` the filter
`search`, a part of the device ID (`device_search`), so a chooser asks for the few devices that match instead of reading
every page. Every page of both names the `total` of the devices the filter leaves, up to `DEVICES_TOTAL_MAX`: a client
shows the hub's figure and counts nothing (LISTS-ORG-DEVICES). The total does not depend on the cursor, but may change
between two requests. The list without `before`/`limit` names none. The VMs of `org_devices` are read for the devices of
the answer only.

These totals and `outdated_total` are stored before a page asks (KONZEPT E-101, `agent_hub.workgroups.totals`). For the
moment between a change and its count the totals of the two lists are left out, and `outdated_total` is counted from the
rows the request read (`_outdated_total`). The change writes its mark in its own transaction, and the routes
read the rows and the total in one snapshot (`agent_hub.db.snapshot`): a total an answer names is that of its rows. The
total of a `search` and of the one `device` is always counted with the rows (`COUNTED`): a search is a text a person
types, and the one device is a row of the answer or not.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.device import runner_version
from agent_hub.errors import HubError
from agent_hub.events import paging
from agent_hub.events.routes import parse_uuid
from agent_hub.operations import waiting as backlog
from agent_hub.platformjoin.sql import self_joined
from agent_hub.scheduler import health
from agent_hub.scheduler.core import Capacity
from agent_hub.scheduler.load import LOAD_COLUMNS, LOAD_WIDTH, OCCUPYING, load_json, online_after, stored_load
from agent_hub.vmswitch import stand
from agent_hub.vmswitch.service import first, shown
from agent_hub.workgroups import totals
from agent_hub.workgroups.totals import KINDS, RETIRED

Connection = psycopg.Connection[Any]
DEVICES_MAX = paging.CAP_LARGE
DEVICES_TOTAL_MAX = paging.CAP_LARGE
"""The most devices `total` of a page counts exactly: a total of `DEVICES_TOTAL_MAX` + 1 says "more than
`DEVICES_TOTAL_MAX`" (the contract's `maximum`, as `agent_hub.automation.store.RUNS_TOTAL_MAX`)."""
SEARCH_MAX = 64
"""The longest `search` of `GET /v1/workgroups/{wg}/device-candidates` in characters (a device ID has 36)."""
CURSOR_MAX = 256
"""The longest `before` of a device list (`contracts/common.json#/$defs/q_before`)."""
COUNTED = "(SELECT count(*) AS total FROM (SELECT 1 FROM listed LIMIT %(bound)s) AS c)"
"""The number of the rows a `search` or the one `device` leaves, which no table holds."""
UNCOUNTED = "(SELECT NULL::bigint AS total)"
"""In place of `COUNTED` where the total is stored, or the answer names none."""
ONE = " AND m.principal_id = %(device)s"
"""The condition of `device` of `org_devices`: the one device of that ID."""
SEARCHED = " AND strpos(d.id::text, %(search)s) > 0"
"""The condition of `search` of `candidates`: the text anywhere in the device ID, taken as it is (no pattern)."""
NO_JIT = "SET LOCAL jit = off"
"""Run before the statements of `org_devices`, in the read's transaction (`SET LOCAL` ends with it): for 2,000 devices
the planner's estimate of the reads per device passes `jit_above_cost`, and compiling took about 36 of 70 ms (ADR-1191;
as `agent_hub.pulls.read.NO_JIT` and `agent_hub.contexts.store.NO_JIT` for theirs)."""
LOAD_NAMES = "r.load_score, r.load_measured_at, r.free_milli, r.free_binding, r.load_history"
"""The `LOAD_WIDTH` columns of `LOAD_COLUMNS` by name and in their order, as the outer query of a page reads them from
its rows `r` (the last one has no name of its own: `AS load_history`)."""


def retired_filter(text: str | None) -> str | None:
    """The value of `retired` of a request, None without it (`400 request_invalid` for any other text)."""
    if text is not None and text not in RETIRED:
        raise HubError("request_invalid", detail={"pointers": ["/retired"]})
    return text


def kind_filter(text: str | None) -> str | None:
    """The value of `kind` of a request, None without it (`400 request_invalid` for any other text)."""
    if text is not None and text not in KINDS:
        raise HubError("request_invalid", detail={"pointers": ["/kind"]})
    return text


def device_filter(text: str | None) -> str | None:
    """The value of `device` of a request, None without it (`400 request_invalid` for a text that is no ID)."""
    try:
        found = parse_uuid(text)
    except ValueError:
        raise HubError("request_invalid", detail={"pointers": ["/device"]}) from None
    return None if found is None else str(found)


def device_search(text: str | None) -> str | None:
    """The value of `search` of a request as the device IDs are written, in small letters; None without it
    (`400 request_invalid` for an empty or longer text than `SEARCH_MAX` and for a NUL, which no text of the database
    holds)."""
    if text is None:
        return None
    if not 0 < len(text) <= SEARCH_MAX or "\0" in text:
        raise HubError("request_invalid", detail={"pointers": ["/search"]})
    return text.lower()


def device_window(before: str | None, limit: str | None) -> paging.Window:
    """The window of a device list request (device IDs are UUIDs). `400 request_invalid` also for a cursor longer than
    `CURSOR_MAX`, before anything is decoded, and for JSON nested too deep to read."""
    malformed = HubError("request_invalid", detail={"pointers": ["/before"]})
    if before is not None and len(before) > CURSOR_MAX:
        raise malformed
    try:
        return paging.window(before, limit, DEVICES_MAX, UUID)
    except RecursionError:
        raise malformed from None


def _keyset(window: paging.Window, params: dict[str, Any]) -> str:
    """The keyset condition of a page (empty without a cursor); adds its parameters."""
    if window.before is None:
        return ""
    params["at"], params["id"] = window.before
    return " AND (d.enrolled_at, d.id) < (%(at)s, %(id)s)"


def _name_hint(stored: str | None) -> dict[str, str]:
    """`name_hint` of a device row: the hardware name its runner proposed (`agent_hub.device.name_hint`), left out
    while none is known."""
    return {} if stored is None else {"name_hint": stored}


def host_name_json(stored: str | None) -> dict[str, str]:
    """`host_name` of a device row: the host name of a platform device (`agent_hub.device.host_name`, ADR-3033), left
    out while none is known (always for an organization's own device: this change keeps no host name for it, though its
    hardware name `name_hint` may still be its host name, as before)."""
    return {} if stored is None else {"host_name": stored}


def _vm_rows(
    connection: Connection, where: str, params: tuple[Any, ...], *, prepare: bool | None = None
) -> list[tuple[Any, ...]]:
    """`(device_id, vm_id, wg_id, state, sessions per state, golden_version, upgrade, upgrade_shown, stopped_at, disk,
    outdated)` of the live VMs matching `where`, ordered by VM ID; the IDs of the device and the workgroup as text, as
    the answers write them, the sessions, the disk and `outdated` as `agent_hub.vmswitch.stand` reads them. `prepare`:
    psycopg's (None: by its threshold)."""
    return connection.execute(
        f"SELECT v.device_id::text, v.id, v.wg_id::text, v.state, {stand.STATES_SQL.format(vm='v.id')},"
        f" v.golden_version, v.upgrade, v.upgrade_shown, v.stopped_at, {stand.DISK_SQL.format(vm='v.id')},"
        f" {stand.OUTDATED_SQL} FROM hub.vm v"
        f" WHERE v.state <> 'deleted' AND v.wg_id IS NOT NULL AND {where} ORDER BY v.id",
        params,
        prepare=prepare,
    ).fetchall()


def _vm_json(row: tuple[Any, ...]) -> dict[str, Any]:
    """What both lists show of a VM of `_vm_rows`: its ID, its state, its occupying sessions and its `stand`."""
    _device, vm_id, _wg, state, states, golden, upgrade, _derived, stopped_at, disk, outdated = row
    holds = None if upgrade is None else upgrade.get("holds")
    return {
        "vm_id": vm_id,
        "state": state,
        "sessions": stand.occupying(states),
        "stand": stand.stand_json(golden, states, stopped_at, holds, outdated=outdated, disk=disk),
    }


def _total(connection: Connection, listed: str, scope: UUID, name: str = totals.WHOLE) -> dict[str, int]:
    """`total` of a page from its stored number (`totals.stored`); left out while a change waits for its count."""
    found = totals.stored(connection, listed, scope, name)
    return {} if found is None else {"total": min(found, DEVICES_TOTAL_MAX + 1)}


def _outdated_total(stored: int | None, devices: list[dict[str, Any]]) -> int:
    """`outdated_total`: the stored number; while a change waits for its count, the number of the outdated VMs the
    request read anyway, all of the workgroup's in the same snapshot (`totals.COUNTS` counts the same ones). A web
    client of a release before this one leads to all of them by this number alone, so it is never left out."""
    return sum(len(device["vms"]) for device in devices) if stored is None else stored


def _first_outdated(devices: list[dict[str, Any]], most: int) -> dict[str, Any]:
    """`devices` and `outdated_more` of an answer to `outdated` from the devices with their outdated VMs."""
    found: list[dict[str, Any]] = []
    left, more = most, False
    for device in devices:
        shown_here = device["vms"][:left]
        more = more or len(device["vms"]) > left
        left -= len(shown_here)
        if shown_here:
            found.append({**device, "vms": [{**vm, "upgrade": first(vm["upgrade"], most)} for vm in shown_here]})
    return {"devices": found, "outdated_more": more}


def workgroup(
    connection: Connection, wg_id: UUID, now: datetime, online_seconds: int, outdated: int | None = None
) -> dict[str, Any]:
    """The workgroup (module docstring); the caller checked `wg:read`."""
    row = connection.execute(
        "SELECT w.org_id, w.is_default, (SELECT max(epoch) FROM hub.scope_epoch e WHERE e.scope = 'wg'"
        " AND e.scope_id = w.id), w.session_vm_cpus FROM hub.wg w WHERE w.id = %s",
        (wg_id,),
    ).fetchone()
    assert row is not None
    vms: dict[str, list[dict[str, Any]]] = {}
    where = "v.wg_id = %s" if outdated is None else "v.wg_id = %s AND v.upgrade IS NOT NULL"
    for row_vm in _vm_rows(connection, where, (wg_id,)):
        vms.setdefault(row_vm[0], []).append(
            {**_vm_json(row_vm), "golden_version": row_vm[5], "upgrade": shown(row_vm[6], row_vm[7])}
        )
    devices = []
    for found in connection.execute(
        "SELECT d.id, d.kind, p.disconnected_at IS NULL AND p.last_heartbeat_at > %s, d.capacity,"
        " EXISTS (SELECT 1 FROM hub.org_device o"
        f" WHERE o.org_id = m.org_id AND o.device_id = d.id AND o.unassigned_seq IS NULL), d.name_hint, {LOAD_COLUMNS}"
        " FROM hub.wg_device a"
        " JOIN hub.org_member m ON m.org_id = %s AND m.principal_id = a.device_id AND m.removed_seq IS NULL"
        " JOIN hub.device d ON d.id = a.device_id AND d.state = 'active'"
        " LEFT JOIN hub.device_presence p ON p.device_id = d.id"
        " WHERE a.wg_id = %s AND a.unassigned_seq IS NULL ORDER BY d.enrolled_at DESC, d.id DESC",
        (online_after(now, online_seconds), row[0], wg_id),
    ):
        devices.append(
            {
                "device_id": str(found[0]),
                "kind": found[1],
                "online": bool(found[2]),
                **Capacity.of(found[3]).fields(load_json(stored_load(*found[-LOAD_WIDTH:]), now)),
                "assigned_via": "org" if found[4] else "workgroup",
                "vms": vms.get(str(found[0]), []),
                **_name_hint(found[5]),
            }
        )
    members: list[dict[str, Any]] = []
    if outdated is None:
        members = [
            {"user_id": str(found[0]), "access": found[1]}
            for found in connection.execute(
                "SELECT a.user_id, a.access FROM hub.wg_access a JOIN hub.org_member m ON m.org_id = %s"
                " AND m.principal_id = a.user_id AND m.removed_seq IS NULL"
                " WHERE a.wg_id = %s AND a.revoked_seq IS NULL ORDER BY a.granted_seq DESC, a.user_id DESC",
                (row[0], wg_id),
            )
        ]
    answer: dict[str, Any] = {
        "wg_id": str(wg_id),
        "org_id": str(row[0]),
        "is_default": bool(row[1]),
        "epoch": int(row[2] or 1),
        "devices": devices,
        "members": members,
        "vm_per_task": vm_per_task(connection, wg_id),
        "session_vm_cpus": int(row[3]),
    }
    if outdated is None:
        return answer
    total = _outdated_total(totals.stored(connection, totals.OUTDATED, wg_id), devices)
    return {**answer, **_first_outdated(devices, outdated), "outdated_total": total}


def vm_per_task(connection: Connection, wg_id: UUID) -> bool:
    """The workgroup is a test workgroup: every task in a fresh VM of its own (ADR-112, `hub.wg_vm_policy`)."""
    row = connection.execute("SELECT vm_per_task FROM hub.wg_vm_policy WHERE wg_id = %s", (wg_id,)).fetchone()
    return row is not None and bool(row[0])


def candidates(
    connection: Connection,
    wg_id: UUID,
    now: datetime,
    online_seconds: int,
    window: paging.Window,
    *,
    search: str | None = None,
) -> dict[str, Any]:
    """The platform devices the browser may assign to the workgroup (module docstring). `search`: a value of
    `device_search`, None for every device."""
    params: dict[str, Any] = {
        "online": online_after(now, online_seconds),
        "wg": wg_id,
        "limit": window.limit + 1,
        "bound": DEVICES_TOTAL_MAX + 1,
        "search": search,
    }
    searched = window.paged and search is not None
    sql = _candidates_sql(
        _keyset(window, params), "" if search is None else SEARCHED, COUNTED if searched else UNCOUNTED
    )
    counted = connection.execute(sql, params).fetchall()
    # the one row of the total stands without a device when the page is empty
    found, more = paging.cut([row[1:] for row in counted if row[1] is not None], window.limit)
    loads = [stored_load(*row[-LOAD_WIDTH:]) for row in found]
    # the free figure orders only while no online device lacks one; the list places nothing, so it does not ask the
    # switch `placement_free_figure` of the placements (`core.free_ordered`)
    figures = [None if load is None or load.free is None else load.free.milli for load in loads]
    by_free = all(figure is not None for row, figure in zip(found, figures, strict=True) if row[4])
    items = []
    for row, load, figure in zip(found, loads, figures, strict=True):
        capacity = Capacity.of(row[5])
        items.append(
            (
                (not row[4], -(figure or 0) if by_free else 0, -capacity.free_ram_mib, str(row[0])),
                {
                    "device_id": str(row[0]),
                    "platform_seq": int(row[1]),
                    "pub": {"kem": b64u_encode(bytes(row[2])), "sig": b64u_encode(bytes(row[3]))},
                    "online": bool(row[4]),
                    **capacity.fields(load_json(load, now)),
                },
            )
        )
    if not window.paged:
        items.sort(key=lambda pair: pair[0])
    last = (found[-1][6], str(found[-1][0])) if more else None
    total = {"total": int(counted[0][0])} if searched else {}
    if window.paged and search is None:
        total = _total(connection, totals.CANDIDATES, wg_id)
    return {"candidates": [item for _key, item in items], **window.extra(last), **total}


def _candidates_sql(page: str, searched: str, total: str) -> str:
    """The statement of `candidates`: the `total` and one page, as `_org_devices_sql`. `listed` holds the sort key
    of every device the workgroup may take that the search leaves; every other column is read for the page only."""
    return (
        "WITH listed AS MATERIALIZED (SELECT d.id, d.enrolled_at FROM hub.device d"
        " WHERE d.kind = 'platform' AND d.state = 'active' AND d.certified_seq IS NOT NULL"
        " AND EXISTS (SELECT 1 FROM hub.wg w JOIN hub.org o ON o.id = w.org_id WHERE w.id = %(wg)s"
        " AND o.platform_access) AND NOT EXISTS (SELECT 1 FROM hub.wg_device a WHERE a.wg_id = %(wg)s"
        f" AND a.device_id = d.id AND a.unassigned_seq IS NULL){searched}),"
        " page AS MATERIALIZED (SELECT d.id, d.enrolled_at FROM listed d WHERE true"
        f"{page} ORDER BY d.enrolled_at DESC, d.id DESC LIMIT %(limit)s)"
        " SELECT t.total, r.device, r.certified_seq, r.kem_pub, r.sig_pub, r.online, r.capacity, r.enrolled,"
        f" {LOAD_NAMES} FROM {total} AS t"
        " LEFT JOIN (SELECT d.id AS device, d.certified_seq, d.kem_pub, d.sig_pub,"
        " COALESCE(p.disconnected_at IS NULL AND p.last_heartbeat_at > %(online)s, false) AS online,"
        f" d.capacity, d.enrolled_at AS enrolled, {LOAD_COLUMNS} AS load_history"
        " FROM page q JOIN hub.device d ON d.id = q.id LEFT JOIN hub.device_presence p ON p.device_id = d.id"
        ") AS r ON true ORDER BY r.enrolled DESC, r.device DESC"
    )


def org_devices(
    connection: Connection,
    org_id: UUID,
    now: datetime,
    online_seconds: int,
    *,
    user: UUID,
    window: paging.Window,
    retired: str | None = None,
    kind: str | None = None,
    device: str | None = None,
) -> dict[str, Any]:
    """The devices of the org (module docstring); the caller checked `org:member`. `retired`: a value of `RETIRED`,
    None for every device; `kind`: one of `KINDS`; `device`: the ID of the one device to read. The rows and the total
    are those of the devices all of them leave."""
    params: dict[str, Any] = {
        "org": org_id,
        "limit": window.limit + 1,
        "bound": DEVICES_TOTAL_MAX + 1,
        "occupying": list(OCCUPYING),
        "device": device,
    }
    kept = RETIRED.get(retired or "", "") + KINDS.get(kind or "", "") + ("" if device is None else ONE)
    connection.execute(NO_JIT)
    single = window.paged and device is not None
    sql = _org_devices_sql(_keyset(window, params), kept, COUNTED if single else UNCOUNTED)
    counted = connection.execute(sql, params).fetchall()
    # the one row of the total stands without a device when the page is empty
    rows, more = paging.cut([row[1:] for row in counted if row[1] is not None], window.limit)
    ids = [str(row[0]) for row in rows]
    vms = _readable_vms(connection, org_id, user, ids)
    # rule E-78 point 6, task 01a29cae: the start failures of the page's devices in one statement (`health.failures`)
    failed = health.failures(connection, now, ids)
    online = online_after(now, online_seconds)
    devices = []
    for device_id, row in zip(ids, rows, strict=True):
        seen = row[3]
        devices.append(
            {
                "device_id": device_id,
                "kind": row[1],
                "state": row[2],
                "online": seen is not None and bool(row[14]) and seen > online,
                "last_seen_at": None if seen is None else format_time(seen),
                "agent_version": row[4],
                **Capacity.of(row[5]).fields(load_json(stored_load(*row[-LOAD_WIDTH:]), now)),
                "assigned_wgs": sorted(row[6]),  # the text of the IDs sorts as the IDs do
                "assigned_org": bool(row[7]),
                "vms": vms.get(device_id, []),
                **_name_hint(row[9]),
                **host_name_json(row[19]),
                **_serves(row),
                "retired": retirement_json(row[15], row[16], row[17]),
                # KONZEPT E-89: the running and the expected runner version, `below_minimum_version` gets no work
                "runner_version": runner_version.state_json(row[18]),
                # the starts that failed there in the window and whether they take it out of the placement
                "start_failures": health.state_json(failed.get(device_id, 0)),
                # the accepted operations whose start it has not reported for over two minutes, as the job stored them
                "operations_waiting": backlog.shown(row[20]),
            }
        )
    total = {"total": int(counted[0][0])} if single else {}
    if window.paged and device is None:
        total = _total(connection, totals.DEVICES, org_id, totals.choice(retired, kind))
    return {"devices": devices, **window.extra((rows[-1][8], ids[-1]) if more else None), **total}


def _readable_vms(
    connection: Connection, org_id: UUID, user: UUID, devices: list[str]
) -> dict[str, list[dict[str, Any]]]:
    """`vms` of the rows of `org_devices` by device ID: the live VMs of the named devices in the workgroups the user
    can read. Only the page's devices are asked for, by the partial index `vm_device_counted` (live VMs by device), so
    the read grows neither with the other devices' VMs nor with the deleted ones, whose rows stay. Never prepared
    (`prepare=False`, as `agent_hub.scheduler.reach`): the one plan PostgreSQL may keep for all values reads the VMs by
    their workgroup, the deleted ones too - about 800 ms for 200,000 VMs, where the plan for the values takes 11 ms."""
    readable = (
        "v.device_id = ANY(%s::uuid[]) AND v.wg_id IN (SELECT a.wg_id FROM hub.wg_access a"
        " JOIN hub.wg w ON w.id = a.wg_id WHERE w.org_id = %s AND a.user_id = %s AND a.revoked_seq IS NULL)"
    )
    vms: dict[str, list[dict[str, Any]]] = {}
    for row in _vm_rows(connection, readable, (devices, org_id, user), prepare=False):
        vms.setdefault(row[0], []).append({**_vm_json(row), "wg_id": row[2]})
    return vms


def _org_devices_sql(page: str, kept: str, total: str) -> str:
    """The statement of `org_devices`: the `total` (`COUNTED` or `UNCOUNTED`) and one page of the org's devices, the
    total a single row the page is joined to, so an empty page still answers it.

    `listed` holds the sort key of every active device member the condition `kept` leaves: the list's order is the
    enrolment, which no index holds per organization, so a page reads these keys whatever its size. `COUNTED` counts
    those same rows, at most `%(bound)s` of them, and reads nothing more. Every other column, the correlated reads
    among them, is read for the devices of the page only."""
    return (
        "WITH listed AS MATERIALIZED (SELECT d.id, d.enrolled_at FROM hub.org_member m"
        " JOIN hub.device d ON d.id = m.principal_id"
        f" WHERE m.org_id = %(org)s AND m.kind = 'device' AND m.removed_seq IS NULL{kept}),"
        " page AS MATERIALIZED (SELECT d.id, d.enrolled_at FROM listed d WHERE true"
        f"{page} ORDER BY d.enrolled_at DESC, d.id DESC LIMIT %(limit)s)"
        " SELECT t.total, r.device, r.kind, r.state, r.last_heartbeat_at, r.agent_version, r.capacity, r.wgs,"
        " r.assigned_org, r.enrolled, r.name_hint, r.serves_orgs, r.joined, r.sessions, r.vms, r.connected,"
        " r.retired_at, r.retired_by, r.retire_reason, r.runner_version, r.host_name, r.operations_waiting,"
        f" {LOAD_NAMES}"
        f" FROM {total} AS t"
        " LEFT JOIN (SELECT d.id AS device, d.kind, d.state, p.last_heartbeat_at, d.agent_version, d.capacity,"
        " ARRAY(SELECT a.wg_id::text FROM hub.wg_device a JOIN hub.wg w ON w.id = a.wg_id WHERE w.org_id = %(org)s"
        " AND a.device_id = d.id AND a.unassigned_seq IS NULL) AS wgs,"
        " EXISTS (SELECT 1 FROM hub.org_device o WHERE o.org_id = %(org)s AND o.device_id = d.id"
        " AND o.unassigned_seq IS NULL) AS assigned_org, d.enrolled_at AS enrolled, d.name_hint,"
        # `serves` (ADR-471) is of platform devices only, so its four reads run for those alone (`_serves`)
        # an org that excludes a device that joined it by itself (no platform access) is not served
        " CASE WHEN d.kind = 'platform' THEN"
        " (SELECT count(DISTINCT x.org_id) FROM hub.wg_device a JOIN hub.wg x ON x.id = a.wg_id"
        " JOIN hub.org g ON g.id = x.org_id WHERE a.device_id = d.id AND a.unassigned_seq IS NULL"
        f" AND (g.platform_access OR NOT {self_joined('x.org_id', 'd.id')})) END AS serves_orgs,"
        " d.kind = 'platform' AND EXISTS (SELECT 1 FROM hub.org_device o WHERE o.org_id = %(org)s"
        f" AND o.device_id = d.id AND o.unassigned_seq IS NULL) AND {self_joined('%(org)s', 'd.id')} AS joined,"
        " CASE WHEN d.kind = 'platform' THEN"
        " (SELECT count(*) FROM hub.session s WHERE s.device_id = d.id AND s.state = ANY(%(occupying)s)) END"
        " AS sessions,"
        " CASE WHEN d.kind = 'platform' THEN"
        " (SELECT count(*) FROM hub.vm v WHERE v.device_id = d.id AND v.state <> 'deleted') END AS vms,"
        # a row whose connection ended keeps the last contact time but is offline (agent_hub.stream.presence)
        " p.disconnected_at IS NULL AS connected, d.retired_at, d.retired_by, d.retire_reason, d.runner_version,"
        f" d.host_name, p.operations_waiting, {LOAD_COLUMNS} AS load_history"
        " FROM page q JOIN hub.device d ON d.id = q.id LEFT JOIN hub.device_presence p ON p.device_id = d.id"
        ") AS r ON true ORDER BY r.enrolled DESC, r.device DESC"
    )


def retirement_json(at: datetime | None, by: UUID | None, reason: str | None) -> dict[str, str] | None:
    """`retired` of a device row (ADR-1006, `common.json#/$defs/device_retirement`): None while it is not retired."""
    if at is None:
        return None
    return {"at": format_time(at), "by": str(by), "reason": str(reason)}


def _serves(row: tuple[Any, ...]) -> dict[str, Any]:
    """`serves` of a platform device of `org_devices` (ADR-471): the organizations it serves, whether it joined this
    one by itself, and its occupying sessions and live VMs over every organization; left out for an org device."""
    if row[1] != "platform":
        return {}
    return {
        "serves": {
            "orgs": int(row[10]),
            "joined_by_itself": bool(row[11]),
            "sessions": int(row[12]),
            "vms": int(row[13]),
        }
    }
