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
  the hub's `status` and `without_state`, `agent_hub.vmswitch.service.shown`, ADR-093 section 3) and `name_hint` (the
  hardware name its runner proposed, `agent_hub.device.name_hint`; absent while none is known); `members` the users
  with access (active members, not revoked), newest grant first.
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
  workgroups the user can read, with workgroup and occupying sessions, ordered by VM ID) and `name_hint` (as above);
  newest enrolment first. A platform device also carries `serves` (ADR-471, rule E-50): the number of organizations
  it serves (it joins every organization with platform access by itself; one that excludes it for lack of platform
  access does not count), whether it joined this one by itself (`agent_hub.platformjoin.sql.self_joined`), and
  its occupying sessions and live VMs over every organization - counts only, nothing about other organizations.
  Every row carries `retired` (ADR-1006, `retirement_json`): a device a platform operator retired stays in this list
  while its org membership is active, with state `removed` and `{at, by, reason}`, so that the clients, which build the
  org's device list from the verified log, leave it out and show its admins the owed removal; null for every other row.
  Every row carries `runner_version` (KONZEPT E-89, `agent_hub.device.runner_version.state_json`): the running and the
  expected runner version and the state, `below_minimum_version` for a device the hub gives no work. Every row
  carries `start_failures` (rule E-78 point 6, task 01a29cae, `agent_hub.scheduler.health.state_json`): the starts
  that failed on the device in the hub's window and whether they take it out of the placement of new sessions.

Every device row of these lists carries the capacity fields of `agent_hub.scheduler.core.Capacity.fields` (the reported
`capacity`, `capacity_low` with `capacity_reasons`, `memory_use`, `load` and `session_limit`): the scheduler's
own rule, served once, which the clients show without judging the inputs again. `load` is the device's one load
score with the two figures behind it and whether it is fresh (ADR-819, `agent_hub.scheduler.load.load_json`; null for
a device that never reported a measurement), and the free figure the hub stored with the same measurement (`free`,
`free_binding`, `free_shares`; ADR-2020 D-2020-15), read from its columns, never computed here.

Both lists are bounded (ADR-086 section 2, `agent_hub.events.paging`): without `before`/`limit` at most `DEVICES_MAX`
devices (the newest enrolments; `truncated: true` when cut, the candidates are ranked within them), or one page in
the stable order `enrolled_at DESC, id DESC` with `next_before` (a page of candidates keeps that order: presence and
capacity change between two pages and would make a ranked page skip or repeat devices).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.device import runner_version
from agent_hub.events import paging
from agent_hub.platformjoin.sql import self_joined
from agent_hub.scheduler import health
from agent_hub.scheduler.core import Capacity
from agent_hub.scheduler.load import LOAD_COLUMNS, LOAD_WIDTH, OCCUPYING, load_json, online_after, stored_load
from agent_hub.vmswitch.service import shown

Connection = psycopg.Connection[Any]
DEVICES_MAX = paging.CAP_LARGE


def device_window(before: str | None, limit: str | None) -> paging.Window:
    """The window of a device list request (device IDs are UUIDs)."""
    return paging.window(before, limit, DEVICES_MAX, UUID)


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


def _vm_rows(connection: Connection, where: str, params: tuple[Any, ...]) -> list[tuple[Any, ...]]:
    """`(device_id, vm_id, wg_id, state, occupying sessions, golden_version, upgrade)` of the live VMs matching
    `where`, ordered by VM ID."""
    return connection.execute(
        "SELECT v.device_id, v.id, v.wg_id, v.state, (SELECT count(*) FROM hub.session s WHERE s.vm_id = v.id"
        f" AND s.state = ANY(%s)), v.golden_version, v.upgrade FROM hub.vm v WHERE v.state <> 'deleted'"
        f" AND v.wg_id IS NOT NULL AND {where}"
        " ORDER BY v.id",
        (list(OCCUPYING), *params),
    ).fetchall()


def workgroup(connection: Connection, wg_id: UUID, now: datetime, online_seconds: int) -> dict[str, Any]:
    """The workgroup (module docstring); the caller checked `wg:read`."""
    row = connection.execute(
        "SELECT w.org_id, w.is_default, (SELECT max(epoch) FROM hub.scope_epoch e WHERE e.scope = 'wg'"
        " AND e.scope_id = w.id), w.session_vm_cpus FROM hub.wg w WHERE w.id = %s",
        (wg_id,),
    ).fetchone()
    assert row is not None
    vms: dict[str, list[dict[str, Any]]] = {}
    for device, vm_id, _wg, state, sessions, golden, upgrade in _vm_rows(connection, "v.wg_id = %s", (wg_id,)):
        vms.setdefault(str(device), []).append(
            {
                "vm_id": vm_id,
                "state": state,
                "sessions": int(sessions),
                "golden_version": golden,
                "upgrade": shown(upgrade),
            }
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
    members = [
        {"user_id": str(found[0]), "access": found[1]}
        for found in connection.execute(
            "SELECT a.user_id, a.access FROM hub.wg_access a JOIN hub.org_member m ON m.org_id = %s"
            " AND m.principal_id = a.user_id AND m.removed_seq IS NULL"
            " WHERE a.wg_id = %s AND a.revoked_seq IS NULL ORDER BY a.granted_seq DESC, a.user_id DESC",
            (row[0], wg_id),
        )
    ]
    return {
        "wg_id": str(wg_id),
        "org_id": str(row[0]),
        "is_default": bool(row[1]),
        "epoch": int(row[2] or 1),
        "devices": devices,
        "members": members,
        "vm_per_task": vm_per_task(connection, wg_id),
        "session_vm_cpus": int(row[3]),
    }


def vm_per_task(connection: Connection, wg_id: UUID) -> bool:
    """The workgroup is a test workgroup: every task in a fresh VM of its own (ADR-112, `hub.wg_vm_policy`)."""
    row = connection.execute("SELECT vm_per_task FROM hub.wg_vm_policy WHERE wg_id = %s", (wg_id,)).fetchone()
    return row is not None and bool(row[0])


def candidates(
    connection: Connection, wg_id: UUID, now: datetime, online_seconds: int, window: paging.Window
) -> dict[str, Any]:
    """The platform devices the browser may assign to the workgroup (module docstring)."""
    params: dict[str, Any] = {"online": online_after(now, online_seconds), "wg": wg_id, "limit": window.limit + 1}
    found, more = paging.cut(
        connection.execute(
            "SELECT d.id, d.certified_seq, d.kem_pub, d.sig_pub, COALESCE(p.disconnected_at IS NULL"
            " AND p.last_heartbeat_at > %(online)s, false),"
            f" d.capacity, d.enrolled_at, {LOAD_COLUMNS}"
            " FROM hub.device d LEFT JOIN hub.device_presence p ON p.device_id = d.id"
            " WHERE d.kind = 'platform' AND d.state = 'active' AND d.certified_seq IS NOT NULL"
            " AND EXISTS (SELECT 1 FROM hub.wg w JOIN hub.org o ON o.id = w.org_id WHERE w.id = %(wg)s"
            " AND o.platform_access) AND NOT EXISTS (SELECT 1 FROM hub.wg_device a WHERE a.wg_id = %(wg)s"
            f" AND a.device_id = d.id AND a.unassigned_seq IS NULL){_keyset(window, params)}"
            " ORDER BY d.enrolled_at DESC, d.id DESC LIMIT %(limit)s",
            params,
        ).fetchall(),
        window.limit,
    )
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
    return {"candidates": [item for _key, item in items], **window.extra(last)}


def org_devices(
    connection: Connection, org_id: UUID, now: datetime, online_seconds: int, *, user: UUID, window: paging.Window
) -> dict[str, Any]:
    """The devices of the org (module docstring); the caller checked `org:member`."""
    vms: dict[str, list[dict[str, Any]]] = {}
    readable = (
        "v.wg_id IN (SELECT a.wg_id FROM hub.wg_access a JOIN hub.wg w ON w.id = a.wg_id WHERE w.org_id = %s"
        " AND a.user_id = %s AND a.revoked_seq IS NULL)"
    )
    for device, vm_id, wg, state, sessions, _golden, _upgrade in _vm_rows(connection, readable, (org_id, user)):
        vms.setdefault(str(device), []).append(
            {"vm_id": vm_id, "wg_id": str(wg), "state": state, "sessions": int(sessions)}
        )
    params: dict[str, Any] = {"org": org_id, "limit": window.limit + 1, "occupying": list(OCCUPYING)}
    rows, more = paging.cut(
        connection.execute(
            "SELECT d.id, d.kind, d.state, p.last_heartbeat_at, d.agent_version, d.capacity,"
            " ARRAY(SELECT a.wg_id FROM hub.wg_device a JOIN hub.wg w ON w.id = a.wg_id WHERE w.org_id = m.org_id"
            " AND a.device_id = d.id AND a.unassigned_seq IS NULL ORDER BY a.wg_id),"
            " EXISTS (SELECT 1 FROM hub.org_device o WHERE o.org_id = m.org_id AND o.device_id = d.id"
            " AND o.unassigned_seq IS NULL), d.enrolled_at, d.name_hint,"
            # ADR-471: an org that excludes a device that joined it by itself (no platform access) is not served
            " (SELECT count(DISTINCT x.org_id) FROM hub.wg_device a JOIN hub.wg x ON x.id = a.wg_id"
            " JOIN hub.org g ON g.id = x.org_id WHERE a.device_id = d.id AND a.unassigned_seq IS NULL"
            f" AND (g.platform_access OR NOT {self_joined('x.org_id', 'd.id')})),"
            " EXISTS (SELECT 1 FROM hub.org_device o WHERE o.org_id = m.org_id AND o.device_id = d.id"
            f" AND o.unassigned_seq IS NULL) AND {self_joined('m.org_id', 'd.id')},"
            " (SELECT count(*) FROM hub.session s WHERE s.device_id = d.id AND s.state = ANY(%(occupying)s)),"
            " (SELECT count(*) FROM hub.vm v WHERE v.device_id = d.id AND v.state <> 'deleted'),"
            # a row whose connection ended keeps the last contact time but is offline (agent_hub.stream.presence)
            f" p.disconnected_at IS NULL, d.retired_at, d.retired_by, d.retire_reason, d.runner_version, {LOAD_COLUMNS}"
            " FROM hub.org_member m JOIN hub.device d ON d.id = m.principal_id"
            " LEFT JOIN hub.device_presence p ON p.device_id = d.id"
            f" WHERE m.org_id = %(org)s AND m.kind = 'device' AND m.removed_seq IS NULL{_keyset(window, params)}"
            " ORDER BY d.enrolled_at DESC, d.id DESC LIMIT %(limit)s",
            params,
        ).fetchall(),
        window.limit,
    )
    # rule E-78 point 6, task 01a29cae: the start failures of the page's devices in one statement (`health.failures`)
    failed = health.failures(connection, now, [str(row[0]) for row in rows])
    devices = []
    for row in rows:
        seen = row[3]
        devices.append(
            {
                "device_id": str(row[0]),
                "kind": row[1],
                "state": row[2],
                "online": seen is not None and bool(row[14]) and seen > online_after(now, online_seconds),
                "last_seen_at": None if seen is None else format_time(seen),
                "agent_version": row[4],
                **Capacity.of(row[5]).fields(load_json(stored_load(*row[-LOAD_WIDTH:]), now)),
                "assigned_wgs": [str(wg) for wg in row[6]],
                "assigned_org": bool(row[7]),
                "vms": vms.get(str(row[0]), []),
                **_name_hint(row[9]),
                **_serves(row),
                "retired": retirement_json(row[15], row[16], row[17]),
                # KONZEPT E-89: the running and the expected runner version, `below_minimum_version` gets no work
                "runner_version": runner_version.state_json(row[18]),
                # the starts that failed there in the window and whether they take it out of the placement
                "start_failures": health.state_json(failed.get(str(row[0]), 0)),
            }
        )
    return {"devices": devices, **window.extra((rows[-1][8], str(rows[-1][0])) if more else None)}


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
