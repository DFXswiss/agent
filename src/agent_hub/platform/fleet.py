"""The platform overview of every device and VM for platform admins (`GET /v1/platform/fleet`, 03-api.md section
4.11, 08-monitoring.md section 6.2, 06-web.md section 7.6).

**Right** `platform:admin`: a user who holds the platform role `operator` or `inviter` (granted by the root in the
platform log and not revoked; the switch `open_platform_invites` lets everybody invite, but grants nothing here).
Anyone else is `403 forbidden`. Every read is recorded by the pipeline (`read.platform.fleet`).

**Operational data only.** IDs, kinds, states, sizes, presence, versions, samples and counts. Names of orgs,
workgroups, members and device labels are sealed and stay with the clients (the web shows a name only where the admin
decrypts it itself); `name_hint` is the hardware name the runner proposed. No title and no text of any org; a work VM
names the ID of its session's task and a CI VM the name of its check; the head commit, repository and pull request of
that check go only to a reader who is an active member of the VM's org (`ci_pulls`, `ci_pulls_for`), never in the
shared answer; the only text is the reason a platform operator wrote for the `pause` of a device.

**Runner devices only** (`central_hosts`, `CENTRAL_HOSTS_SQL`): the central executor is no device of this list. It is a
VM on the hub host that provides no VM for sessions (ADR-538 sections 1 and 2; the owner's words of 2026-12-21: "in der
geräteliste hat eine vm nichts verloren"): a device whose runner announced `host.central_executor`
(`agent_hub.device.features.CENTRAL_HOST`, the runner's `LOGIN_SANDBOX=container`) or that a stored central certificate
names (`hub.central_certificate`, valid or not: a host named there never provides VMs, central-executor.md §2) is left
out of `devices`, `vms`, `orgs`, `summary` and `hardware_total` alike, so it counts in no total.

- `devices`: every device that is not `removed`, platform and org devices of every org, newest enrolment first, at
  most `DEVICES_MAX` (`devices_truncated: true` when cut): kind, state, `owner_org` (an org device's org), `org_ids`
  (the orgs it is an active member of), presence (`online`, `last_seen_at`), `agent_version`, `pause` (null, or
  since when, which platform operator and why the device is closed for new sessions: `agent_hub.platform.pause`;
  `online` stays the presence, the scheduler counts a closed device as offline), `vm_class` (the stored class, M6
  sold or M5 the operator's own workspace device: derived once from the chip, set by an operator,
  `agent_hub.platform.vm_class`, `agent_hub.vm_size.class_sql`; null for a device without a class),
  `runner_version` (KONZEPT E-89: the running and the expected runner version, `below_minimum_version` for a device
  that gets no work, `agent_hub.device.runner_version.state_json`), `start_failures` (rule E-78 point 6, task
  01a29cae: the starts that failed there in the hub's window and whether they take it out of the placement,
  `agent_hub.scheduler.health.state_json`), the capacity
  fields of
  the device lists (`agent_hub.scheduler.core.Capacity.fields`, `capacity_low` with `capacity_reasons` and the load
  score `load` of ADR-819; the `cpus` of
  `capacity` is the number of CPUs), `name_hint` (absent while none is known), the newest device sample (`latest`) and
  `stale` (no sample or older than 60 s, `agent_hub.monitoring.read`), `cpu_share` (`cpu_ratio` of that sample over
  the CPUs, null without both or above 100 %), `group_counts` (its listed VMs per group) and `active` (the work its
  listed VMs carry now, `active_of`: `sessions`, the occupying sessions of its active agent VMs, and `vms`, its active
  agent and work VMs; a pool, stopped, broken or stale VM is inventory, never active work) and `work_starts` (the
  central work starts that wait for it now with the age of the oldest and their reasons,
  `agent_hub.capacity.starts.waiting`; null when none waits - they never count in `capacity.vms_queued`, the device's
  own queue, which such a start never joins).
- `vms`: the VMs of the listed devices, in device order, then by kind (`agent`, `pool`, `work`, `ci`) and ID; at most
  `VMS_MAX` (`vms_truncated: true` when cut):
  - workgroup and pool VMs (`hub.vm`, not `deleted`): kind `agent` (it belongs to a workgroup) or `pool` (reserve, no
    workgroup yet); `state` as the device reported it (`vm_state`); `broken` when its newest sample carries the state
    `broken` (set aside after a failed restart, `runner.vm_broken`); the size of the row; org and workgroup; the
    occupying sessions (`sessions`);
  - work VMs (KOR-29; the hub keeps no row, so every work VM sampled within the last `SESSION_GRACE` whose newest
    sample does not say it ended): kind `work`; the state of the newest sample; the size of that sample (`cpus`, the
    memory and disk limits: the VM's actual vCPUs); the session it belongs to (`session_id`) with its org and
    workgroup; `sessions` null;
  - CI VMs (16-ci-runners.md section 17): a work VM the hub knows as a CI VM (`CI_SQL`) is kind `ci` instead of `work`,
    never both, with the same fields. The runner samples a CI VM as a work VM; its `runtime` items name it a CI VM
    (`vm_kind` `ci`, every 5 s of the runner's meter), which the hub adds up in `hub.reservation_counter` as they
    arrive and records in `hub.ci_vm` with the next rollup pass. Until its first `runtime` item has arrived, a new CI
    VM is listed as `work` - unless its metric samples named the purpose `ci` (`hub.test_vm`, ADR-1836);
  - test VMs (ADR-1836): a work VM `hub.test_vm` names with its session is of the kind `ci` (the VM of one CI check,
    "Test-VM · CI") or `test_run` (the test VM of one `test.run`, "Test-VM · Testlauf"), whatever its state
    (`KIND_SQL`); it is listed and counted once, apart from the ordinary work VMs. A work VM without such a row or a CI
    record (also one from before the purpose was reported) stays `work`: no kind is inferred from a size or a name.
  Every VM carries its newest sample (`latest`; CPU, memory footprint, disk, network, runtime, with the figures of
  `agent_hub.monitoring.read.sample_json`), `stale`, `memory_share` (the footprint of that sample over the VM's
  `size.memory_bytes`, null without both or above 100 %) and its `group` (`GROUPS`): `broken`, `stopped` for a
  stopping or stopped VM, else its kind.
- `orgs`: every org a listed device or VM names, with `private` and, for a private org, its founder (`owner_id`): the
  web names it "Private - <name>" when the admin knows that user from an org they share; at most `ORGS_MAX`
  (`orgs_truncated: true` when cut).

- `summary`: counted over the whole platform before any cap - the devices, those online, those paused (`paused`: a
  `pause` is set, whatever the presence), the VMs (workgroup, pool, work and test VMs as listed above: the whole
  inventory), the VMs whose fresh memory sample raised an alarm (`mem_alarms`, 08-monitoring.md section 1.1; a stale
  one counts no more), the active work by the rule of `active_of`: the active agent and ordinary work VMs
  (`active_vms`) and the occupying sessions of the active agent VMs (`active_sessions`); apart, the test VMs of the
  inventory (`test_vms`) and the active ones (`active_test_vms`), each per kind `ci` and `test_run` (ADR-1836); and
  `groups`, the VMs per group (`GROUPS`, the rule of `group_of`), which add up to `vms`: each VM counts in exactly one
  group, a test VM never under `work`. While no list is cut the lists hold the whole platform, and the summary is
  counted from them (`summary_of`); an answer that cuts a list has it counted by the database (`_summary`), by the
  same rules.
- `hardware_total` (function `hardware_total`): the hardware of the listed devices (after the cap, so it sums the rows
  the answer holds): `devices` the listed devices, `cpus` the sum of their logical CPUs (`capacity.cpus`) over the
  `cpus_devices` that reported a count above zero, `memory_total_mib` the sum of their installed RAM
  (`capacity.memory_total_mib`) over the `memory_devices` that reported it, `disk_total_bytes` and `disk_free_bytes`
  the sums of the volume size (`disk_limit_bytes` of the newest sample) and of `disk_free_bytes` over the
  `disk_devices`, the online devices whose newest sample is not stale and whose `disk_free_bytes` is not null
  (contracts/changes/FLEET-HARDWARE.md); a sum is null while no listed device reported its figure; and `pool_ready`,
  the ready warm pool VMs they report (`capacity.pool_ready`). Never a share or a percentage.

Every device also carries `disk_free_bytes` (`disk_free`): the free space of the volume its VMs write to, from its
newest sample, null exactly when the sample's `disk_share` is null. The web shows it, the physical RAM of the sample
and the disk sums only while the switch `fleet_device_hardware` is on (`agent_hub/features.json`); the hub serves them
whatever the switch, from the rows the read already has.

**Assignments** (contracts/changes/FLEET-ASSIGNMENT.md). Every work, CI and test VM names the task of its session
(`task_id`, an ID only) and its `assignment` (`assignment_json`): the role its runner reported and its work image (an
index into the answer's `images`, each image named once, `shared_images`), what it does now (`activity`: `starting`,
`executing`, `idle`, or `unknown` for a runner that reports none, a report older than `STALE_SECONDS` and a VM that is
not running), when it was reported where that is not the time of its newest sample, and for a CI VM the check it
carries while the report is fresh. The restriction of the cores of the ordinary work VMs is stated once
(`assignment_cap`: the cap and the roles it holds for). `ci_pulls` gives each reader, for the CI VMs of the orgs the
reader is an active member of, the head commit of the check and the open pull request with that head from the hub's
own records (`hub.core_pull` of the session's org, E-93; null while it keeps none), read once per distinct org and
head (`pull_names`), never per VM within the read of the work VMs. Every
device names its fresh VM start queue (`vm_queue`, `vm_queues`: the starts waiting on it for a VM per kind with the
reason they wait for); `work_state` counts over the listed devices and VMs the starts queued at the hub, those
waiting for a VM on a device, and per kind of VM what they do now - a test VM always under its own kind, never as work.
Every figure comes from the hub's database alone; the runner reports it in its metric samples
(`hub.workvm_assignment`), and the hub never asks a device, GitHub or any other source within the request.

A VM is **active** (`is_active`) when its newest sample is fresh (`STALE_SECONDS`) and it is neither set aside
(`broken`) nor stopping or stopped, and it carries work: an agent VM with at least one occupying session
(`agent_hub.scheduler.load.OCCUPYING`), or a work or CI VM whose newest sample is `running`. A pool VM carries no work.
The count is what the devices run now as their samples show it; it is not the scheduler's occupancy, which also counts
work reserved on a device before it has a VM.

Every read is bounded (ADR-086 section 2): the devices, each device's orgs, both VM reads and the orgs; the summary of
an answer that cuts a list counts in the database, that of an uncut answer counts its lists (`summary_of`).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub import vm_size
from agent_hub.capacity import starts
from agent_hub.crypto.encoding import format_time
from agent_hub.device import runner_version
from agent_hub.device.features import CENTRAL_HOST
from agent_hub.errors import HubError
from agent_hub.events import paging
from agent_hub.monitoring.read import (
    ENDED,
    SESSION_GRACE,
    STALE_SECONDS,
    is_stale,
    latest_samples,
    memory_alarmed,
    share,
)
from agent_hub.scheduler import health
from agent_hub.scheduler.core import Capacity
from agent_hub.scheduler.load import LOAD_COLUMNS, OCCUPYING, load_json, online_after, stored_load
from agent_hub.sessions.work_cap import WORK_CAP_SCOPES

Connection = psycopg.Connection[Any]
ADMIN_ROLES = ("operator", "inviter")
DEVICES_MAX = paging.CAP_LARGE
VMS_MAX = paging.CAP_LARGE
ORG_IDS_MAX = 100
"""The orgs listed per device (a platform device serves every org assigned to it); `org_ids_truncated: true` when
cut. Small, so that the answer stays bounded by devices times this cap."""
ORGS_MAX = 3 * paging.CAP_LARGE
"""The orgs of the answer: at most as many as the devices, their memberships and the VMs can name, cut there."""
MIB = 1024 * 1024
GIB = 1024 * MIB
BROKEN = "broken"
KIND_ORDER = {"agent": 0, "pool": 1, "work": 2, "ci": 3, "test_run": 4}
GROUPS = ("agent", "pool", "work", "ci", "test_run", "stopped", BROKEN)
"""The groups of a device's VMs (`group_of`), in display order."""
TEST_KINDS = ("ci", "test_run")
"""The kinds of the test VMs (ADR-1836): a work VM `hub.test_vm` names with the purpose `ci` (the VM of one CI check)
or `test_run` (the test VM of one `test.run`). They count apart from the ordinary work VMs (kind `work`)."""
STOPPED = frozenset({"stopping", "stopped", "deleting"})
"""The VM states of the group `stopped`."""
OCCUPYING_SQL = ", ".join(f"'{state}'" for state in OCCUPYING)
"""`OCCUPYING` as SQL literals: the predicate of the partial index `session_vm_occupying` (migration
`20261219172651_session_vm_occupying`), which the planner can prove only from literals, never from a parameter."""
SESSIONS_SQL = (
    "(SELECT count(*) FROM hub.session s WHERE s.vm_id = {vm} AND s.vm_id IS NOT NULL"
    f" AND s.state IN ({OCCUPYING_SQL}))"
)
"""The occupying sessions of the VM `{vm}`, read through `session_vm_occupying`: only the sessions on it now, never the
history of ended sessions."""
RECENT_WORKVMS = (
    "(SELECT entity_kind, entity_id, ts, device_id, session_id, state FROM hub.metric_latest"
    " WHERE entity_kind = 'workvm' AND ts > %s)"
)
"""The work VMs sampled since `%s` with the key, device, session and state of their newest sample, read from
`hub.metric_latest` (index `metric_latest_recent`) instead of every raw sample of the window (migration
`20261219175412_metric_latest`, rule E-87)."""
CI_SQL = (
    "(EXISTS (SELECT 1 FROM hub.ci_vm c WHERE c.vm_id = {vm} AND c.session_id = {session})"
    " OR EXISTS (SELECT 1 FROM hub.reservation_counter r WHERE r.session_id = {session} AND r.vm_id = {vm}"
    " AND r.vm_kind = 'ci'))"
)
"""The work VM `{vm}` of the session `{session}` is a CI VM (module docstring): `hub.ci_vm` records it (by its primary
key), or a `runtime` item named it `ci` (`hub.reservation_counter`, by the prefix of its primary key) before the next
rollup pass records it. By the VM ID and its session, as `agent_hub.monitoring.rollup` decides it: a later work VM
that drew the random ID of a former CI VM of another session stays a work VM."""
KIND_SQL = (
    "(CASE WHEN {ci} THEN 'ci' ELSE coalesce((SELECT t.purpose FROM hub.test_vm t WHERE t.vm_id = {vm}"
    " AND t.session_id = {session}), 'work') END)"
)
"""The kind of the work VM `{vm}` of the session `{session}` (module docstring): `ci` when the hub knows it as a CI VM
(`CI_SQL`), else the purpose `hub.test_vm` names for it (`ci` or `test_run`, ADR-1836, by its primary key), else
`work`. The order of `agent_hub.monitoring.rollup._HOUR_KIND`, so a VM has one kind in the fleet and in the hours."""


CENTRAL_HOSTS_MAX = paging.CAP_LARGE
CENTRAL_HOSTS_SQL = (
    "SELECT d.id FROM hub.device d WHERE d.state <> 'removed' AND (%s = ANY(d.features)"
    " OR EXISTS (SELECT 1 FROM hub.central_certificate c WHERE c.device_id = d.id)) ORDER BY d.id LIMIT %s"
)
"""The central executors' hosts (module docstring, "Runner devices only"): a device that announced
`host.central_executor`, or that a central certificate names (a probe of the certificate's primary key, whose first
column is the device). One small read per answer; the reads of the list then leave these IDs out by `NOT (d.id =
ANY(...))` - an empty array while there is none - so their plans stay those of the reads without the rule (measured for
#1945: the rule as a predicate per VM row took the summary's read over 100 ms)."""


def central_hosts(connection: Connection) -> list[str]:
    """The IDs of `CENTRAL_HOSTS_SQL`, at most `CENTRAL_HOSTS_MAX` (there are a few at most: ADR-538 section 6)."""
    rows = connection.execute(CENTRAL_HOSTS_SQL, (CENTRAL_HOST, CENTRAL_HOSTS_MAX)).fetchall()
    return [str(row[0]) for row in rows]


def kind_sql(vm: str, session: str) -> str:
    """`KIND_SQL` for the work VM column `vm` and its session column `session`."""
    return KIND_SQL.format(ci=CI_SQL.format(vm=vm, session=session), vm=vm, session=session)


def is_admin(connection: Connection, user: UUID, roles: tuple[str, ...] = ADMIN_ROLES) -> bool:
    """The user holds a platform role of `roles` (granted and not revoked in the platform log; by default
    `ADMIN_ROLES`, `platform:admin`)."""
    row = connection.execute(
        "SELECT 1 FROM hub.platform_role WHERE user_id = %s AND role = ANY(%s) AND revoked_seq IS NULL LIMIT 1",
        (user, list(roles)),
    ).fetchone()
    return row is not None


def require_admin(connection: Connection, user: UUID) -> None:
    """`403 forbidden` unless the user is a platform admin."""
    if not is_admin(connection, user):
        raise HubError("forbidden")


def _devices(
    connection: Connection, now: datetime, online_seconds: int, hidden: list[str] | None = None
) -> tuple[list[dict[str, Any]], bool]:
    """The listed devices; `hidden` the central executors' hosts (`central_hosts`, read here when the caller has not),
    which the list leaves out."""
    hidden = central_hosts(connection) if hidden is None else hidden
    rows, more = paging.cut(
        connection.execute(
            "SELECT d.id, d.kind, d.state, d.owner_org, p.last_heartbeat_at, d.agent_version, d.capacity, d.name_hint,"
            " ARRAY(SELECT m.org_id FROM hub.org_member m WHERE m.principal_id = d.id AND m.kind = 'device'"
            " AND m.removed_seq IS NULL ORDER BY m.org_id LIMIT %s),"
            " d.placement_paused_at, d.placement_paused_by, d.placement_pause_reason,"
            f" p.disconnected_at IS NULL, {vm_size.class_sql('d')}, d.runner_version, {LOAD_COLUMNS}"
            " FROM hub.device d LEFT JOIN hub.device_presence p ON p.device_id = d.id WHERE d.state <> 'removed'"
            " AND NOT (d.id = ANY(%s::uuid[]))"
            " ORDER BY d.enrolled_at DESC, d.id DESC LIMIT %s",
            (ORG_IDS_MAX + 1, hidden, DEVICES_MAX + 1),
        ).fetchall(),
        DEVICES_MAX,
    )
    latest = latest_samples(connection, "device", (str(row[0]) for row in rows))
    # rule E-78 point 6, task 01a29cae: the start failures of the listed devices in one statement (`health.failures`)
    failed = health.failures(connection, now, [str(row[0]) for row in rows])
    online = online_after(now, online_seconds)
    devices = []
    for row in rows:
        capacity = Capacity.of(row[6])
        seen = row[4]
        sample = latest.get(str(row[0]))
        devices.append(
            {
                "device_id": str(row[0]),
                "kind": row[1],
                "state": row[2],
                "owner_org": None if row[3] is None else str(row[3]),
                "org_ids": [str(org) for org in row[8][:ORG_IDS_MAX]],
                **({"org_ids_truncated": True} if len(row[8]) > ORG_IDS_MAX else {}),
                # a row whose connection ended keeps the last contact time but is offline (agent_hub.stream.presence)
                "online": seen is not None and bool(row[12]) and seen > online,
                "last_seen_at": None if seen is None else format_time(seen),
                "agent_version": row[5],
                "pause": pause_json(row[9], row[10], row[11]),
                # the stored class (derived once from the chip, set by an operator); None for a device without one
                "vm_class": row[13],
                # KONZEPT E-89: the running and the expected runner version, `below_minimum_version` gets no work
                "runner_version": runner_version.state_json(row[14]),
                # the starts that failed there in the window and whether they take it out of the placement
                "start_failures": health.state_json(failed.get(str(row[0]), 0)),
                **capacity.fields(load_json(stored_load(*row[-4:]), now)),
                **({} if row[7] is None else {"name_hint": row[7]}),
                "latest": sample,
                "stale": is_stale(sample, now),
                "cpu_share": cpu_share(sample, capacity),
                "disk_free_bytes": disk_free(sample),
            }
        )
    return devices, more


def pause_json(at: datetime | None, by: UUID | None, reason: str | None) -> dict[str, Any] | None:
    """The `pause` of a device (`agent_hub.platform.pause`): since when, which platform operator and why it is closed
    for new sessions; None while it is open (the three columns are set together, migration
    `0091_device_placement_pause`)."""
    if at is None:
        return None
    return {"at": format_time(at), "by": str(by), "reason": reason}


def cpu_share(sample: dict[str, Any] | None, capacity: Capacity) -> float | None:
    """The CPU in use as a share of the device's CPUs (`cpu_ratio` 1.0 = one core); None without both or above
    100 % (`agent_hub.monitoring.read.share`)."""
    return share(None if sample is None else sample["cpu_ratio"], capacity.optional.get("cpus"))


def disk_free(sample: dict[str, Any] | None) -> int | None:
    """The free space of the volume a device's VMs write to: `disk_limit_bytes` less `disk_used_bytes` of its newest
    sample (contracts/changes/FLEET-HARDWARE.md); None without both, without a positive limit or when the used value
    exceeds it - the pairs `agent_hub.monitoring.read.share` gives no `disk_share` for, so the free space and the share
    are shown together or not at all."""
    if sample is None:
        return None
    used, total = sample["disk_used_bytes"], sample["disk_limit_bytes"]
    if share(used, total) is None:
        return None
    return int(total) - int(used)


def memory_share(vm: dict[str, Any], sample: dict[str, Any] | None) -> float | None:
    """The host memory footprint of a VM as a share of its configured RAM (`size.memory_bytes`); None without both or
    when the footprint lies above the RAM (`agent_hub.monitoring.read.share`)."""
    return share(None if sample is None else sample["mem_used_bytes"], vm["size"]["memory_bytes"])


def group_of(vm: dict[str, Any]) -> str:
    """The group of a VM (module docstring): `broken`, `stopped` for a stopping or stopped one, else its kind."""
    if vm["broken"]:
        return BROKEN
    return "stopped" if vm["state"] in STOPPED else str(vm["kind"])


RUNNING = "running"
"""The state of a work or CI VM's sample that carries work (`is_active`)."""
WORKVM_KINDS = frozenset({"work", *TEST_KINDS})
"""The kinds the runner samples as work VMs (`entity_kind` `workvm`), which are also their groups while neither
stopping nor stopped: their VMs carry work while their newest sample is `running` (`is_active`)."""


def is_active(vm: dict[str, Any]) -> bool:
    """The VM carries work now (module docstring): a fresh sample, its group `agent` with an occupying session, or
    `work`, `ci` or `test_run` in the state `running`; a pool, stopped, broken or stale VM never."""
    if vm["stale"]:
        return False
    if vm["group"] == "agent":
        return int(vm["sessions"] or 0) > 0
    return bool(vm["group"] in WORKVM_KINDS and vm["state"] == RUNNING)


def active_of(vms: Iterable[dict[str, Any]]) -> dict[str, int]:
    """`active` of a device (module docstring) over its listed VMs, each with its `group`: the occupying sessions of
    its active agent VMs, its active agent and ordinary work VMs (`vms`) and, apart, its active test VMs (`tests`,
    ADR-1836) - each VM counted once."""
    found = [vm for vm in vms if is_active(vm)]
    tests = sum(1 for vm in found if vm["kind"] in TEST_KINDS)
    return {
        "sessions": sum(int(vm["sessions"] or 0) for vm in found if vm["kind"] == "agent"),
        "vms": len(found) - tests,
        "tests": tests,
    }


def _summary(
    connection: Connection, now: datetime, online_seconds: int, hidden: list[str] | None = None
) -> dict[str, Any]:
    """`summary` (module docstring): counted over the whole platform, before any cap, without the central executors'
    hosts `hidden` (`central_hosts`, read here when the caller has not)."""
    hidden = central_hosts(connection) if hidden is None else hidden
    found = connection.execute(
        "SELECT count(*), count(*) FILTER (WHERE p.disconnected_at IS NULL AND p.last_heartbeat_at > %s),"
        " count(*) FILTER (WHERE d.placement_paused_at IS NOT NULL)"
        " FROM hub.device d"
        " LEFT JOIN hub.device_presence p ON p.device_id = d.id"
        " WHERE d.state <> 'removed' AND NOT (d.id = ANY(%s::uuid[]))",
        (online_after(now, online_seconds), hidden),
    ).fetchone()
    # every listed VM with its newest sample: `kind` its listed kind (`agent`, `pool`, `work`, `ci`, `test_run`),
    # `open` an agent VM that is not stopping or stopped, or a running work or test VM (`is_active` before the
    # freshness and the state `broken` of the sample); `sessions` its occupying sessions; `grp` its group by the rule
    # of `group_of`; a test VM (ADR-1836) counts once and apart from the ordinary work VMs, and a work VM whose newest
    # sample says it ended is no VM any more
    # the central executors' hosts leave the count by their IDs (`hidden`), never by a predicate per VM row
    counted = connection.execute(
        "WITH listed AS (SELECT 'vm' AS entity, v.id,"
        " CASE WHEN v.wg_id IS NULL THEN 'pool' ELSE 'agent' END AS kind, v.state,"
        " v.wg_id IS NOT NULL AND v.state <> ALL(%(stopped)s) AS open,"
        f" {SESSIONS_SQL.format(vm='v.id')} AS sessions"
        " FROM hub.vm v JOIN hub.device d ON d.id = v.device_id"
        " WHERE v.state <> 'deleted' AND d.state <> 'removed' AND NOT (d.id = ANY(%(hidden)s::uuid[]))"
        " UNION ALL SELECT 'workvm', w.entity_id,"
        f" {kind_sql('w.entity_id', 'w.session_id')},"
        f" w.state, w.state = %(running)s, 0 FROM {RECENT_WORKVMS.replace('%s', '%(grace)s')} w"
        " JOIN hub.session s ON s.id = w.session_id JOIN hub.device d ON d.id = w.device_id"
        " WHERE d.state <> 'removed' AND NOT (d.id = ANY(%(hidden)s::uuid[])) AND w.state <> %(ended)s),"
        " sampled AS (SELECT l.entity, l.kind, l.sessions, n.ts >= %(fresh)s AS fresh, n.mem_alarms,"
        " coalesce(n.ts >= %(fresh)s AND l.open AND n.state IS DISTINCT FROM %(broken)s"
        " AND (l.entity = 'workvm' OR l.sessions > 0), false) AS busy,"
        " CASE WHEN l.entity = 'vm' AND n.state IS NOT DISTINCT FROM %(broken)s THEN %(broken)s"
        " WHEN l.state = ANY(%(stopped)s) THEN 'stopped' ELSE l.kind END AS grp"
        " FROM listed l LEFT JOIN LATERAL (SELECT m.ts, m.mem_alarms, m.state FROM hub.metric_sample m"
        " WHERE m.entity_kind = l.entity AND m.entity_id = l.id ORDER BY m.ts DESC LIMIT 1) n ON true)"
        " SELECT count(*), count(*) FILTER (WHERE fresh AND cardinality(mem_alarms) > 0),"
        " count(*) FILTER (WHERE busy AND kind <> ALL(%(tests)s)),"
        " coalesce(sum(sessions) FILTER (WHERE busy AND entity = 'vm'), 0),"
        " count(*) FILTER (WHERE kind = 'ci'), count(*) FILTER (WHERE kind = 'test_run'),"
        " count(*) FILTER (WHERE busy AND kind = 'ci'), count(*) FILTER (WHERE busy AND kind = 'test_run'), "
        + ", ".join(f"count(*) FILTER (WHERE grp = '{group}')" for group in GROUPS)
        + " FROM sampled",
        {
            "stopped": sorted(STOPPED),
            "running": RUNNING,
            "grace": now - SESSION_GRACE,
            "fresh": now - timedelta(seconds=STALE_SECONDS),
            "broken": BROKEN,
            "ended": ENDED,
            "tests": list(TEST_KINDS),
            "hidden": hidden,
        },
    ).fetchone()
    # an aggregate always answers one row
    assert found is not None
    assert counted is not None
    return {
        "devices": int(found[0]),
        "online": int(found[1]),
        "paused": int(found[2]),
        "vms": int(counted[0]),
        "memory_alarms": int(counted[1]),
        "active_vms": int(counted[2]),
        "active_sessions": int(counted[3]),
        # ADR-1836: the test VMs of the inventory (`vms` counts each once) and those active now, apart from
        # `active_vms`, which counts the agent and ordinary work VMs only
        "test_vms": {"ci": int(counted[4]), "test_run": int(counted[5])},
        "active_test_vms": {"ci": int(counted[6]), "test_run": int(counted[7])},
        "groups": {group: int(value) for group, value in zip(GROUPS, counted[8:], strict=True)},
    }


def summary_of(devices: list[dict[str, Any]], vms: list[dict[str, Any]]) -> dict[str, Any]:
    """`summary` counted from the lists of an answer that cut none of them: they hold every device and VM of the
    platform then, so each figure is the database's count by the same rules (`_summary`; `memory_alarmed` is its
    fresh alarm, `active_of` its active work, `group_of` its group) without reading them a second time."""
    groups = dict.fromkeys(GROUPS, 0)
    tests = dict.fromkeys(TEST_KINDS, 0)
    active_tests = dict.fromkeys(TEST_KINDS, 0)
    for vm in vms:
        groups[vm["group"]] += 1
        if vm["kind"] in TEST_KINDS:
            tests[vm["kind"]] += 1
            active_tests[vm["kind"]] += int(is_active(vm))
    return {
        "devices": len(devices),
        "online": sum(1 for device in devices if device["online"]),
        "paused": sum(1 for device in devices if device["pause"] is not None),
        "vms": len(vms),
        "memory_alarms": memory_alarmed(vms),
        "active_vms": sum(device["active"]["vms"] for device in devices),
        "active_sessions": sum(device["active"]["sessions"] for device in devices),
        "test_vms": tests,
        "active_test_vms": active_tests,
        "groups": groups,
    }


def hardware_total(devices: Iterable[dict[str, Any]]) -> dict[str, int | None]:
    """`hardware_total` (module docstring) over the listed `devices`, each with its `capacity` object: a figure counts
    only when the device reported it above zero (`Capacity.of` makes a malformed one 0); the disk only of a device
    with `disk_free_bytes` (then its `latest` carries the positive `disk_limit_bytes`) that is `online` and whose newest
    sample is not `stale`, so an old report is never summed as current and the count shows what is left out."""
    listed = list(devices)

    def reported(key: str) -> list[int]:
        return [value for device in listed if (value := int(device["capacity"].get(key) or 0)) > 0]

    cpus, memory = reported("cpus"), reported("memory_total_mib")
    # the disk of the online devices with a fresh free space (`disk_free`): one pass over the values they already carry
    disk_total = disk_free_sum = disk_devices = 0
    for device in listed:
        if (free := device.get("disk_free_bytes")) is not None and device["online"] and not device["stale"]:
            disk_total += int(device["latest"]["disk_limit_bytes"])
            disk_free_sum += free
            disk_devices += 1
    return {
        "devices": len(listed),
        "cpus": sum(cpus) if cpus else None,
        "cpus_devices": len(cpus),
        "memory_total_mib": sum(memory) if memory else None,
        "memory_devices": len(memory),
        # the warm reserve: the ready pool VMs the listed devices report (`capacity.pool_ready`, a count, never 0 for
        # a device that did not report it: such a device adds nothing)
        "pool_ready": sum(int(device["capacity"].get("pool_ready") or 0) for device in listed),
        "disk_total_bytes": disk_total if disk_devices else None,
        "disk_free_bytes": disk_free_sum if disk_devices else None,
        "disk_devices": disk_devices,
    }


def _size(cpus: int | None, memory: int | None, disk: int | None) -> dict[str, int | None]:
    return {"cpus": cpus, "memory_bytes": memory, "disk_bytes": disk}


def _vms(connection: Connection, devices: list[str], now: datetime) -> tuple[list[dict[str, Any]], bool]:
    """The workgroup, pool, work and CI VMs of `devices` (module docstring), without samples, and whether a list was
    cut.

    Both reads are bounded (ADR-086 section 2): each returns at most `VMS_MAX + 1` rows in the order of the answer
    (newest enrolment first, then agent VMs before pool VMs, then the VM ID; the work and CI VMs by device and VM ID),
    so what is cut is always the end of the read's own order; the answer orders the work VMs before the CI VMs of a
    device (`KIND_ORDER`)."""
    found: list[dict[str, Any]] = []
    rows = connection.execute(
        "SELECT v.id, v.device_id, v.wg_id, w.org_id, v.state, v.cpus, v.memory_mib, v.disk_gib,"
        f" {SESSIONS_SQL.format(vm='v.id')}"
        " FROM hub.vm v JOIN hub.device d ON d.id = v.device_id LEFT JOIN hub.wg w ON w.id = v.wg_id"
        " WHERE v.state <> 'deleted' AND v.device_id = ANY(%s::uuid[])"
        " ORDER BY d.enrolled_at DESC, d.id DESC, (v.wg_id IS NULL), v.id LIMIT %s",
        (devices, VMS_MAX + 1),
    ).fetchall()
    cut = len(rows) > VMS_MAX
    for vm_id, device, wg, org, state, cpus, memory_mib, disk_gib, sessions in rows[:VMS_MAX]:
        pool = wg is None
        found.append(
            {
                "vm_id": vm_id,
                "device_id": str(device),
                "kind": "pool" if pool else "agent",
                "state": state,
                "size": _size(cpus, memory_mib * MIB, disk_gib * GIB),
                "org_id": None if pool else str(org),
                "wg_id": None if pool else str(wg),
                "sessions": int(sessions),
                "session_id": None,
                "task_id": None,
                "assignment": None,
            }
        )
    # the kind of a work VM (`kind_sql`): `ci` for a CI VM, `ci` or `test_run` when `hub.test_vm` names it with its
    # session (ADR-1836, by its key: a later work VM of another session that drew the same random ID stays `work`),
    # else `work`; a VM whose newest sample says it ended is listed no more
    work = connection.execute(
        "SELECT w.entity_id, w.device_id, w.session_id, s.org_id, s.wg_id, w.state, m.cpus, m.mem_limit_bytes,"
        f" m.disk_limit_bytes, {kind_sql('w.entity_id', 'w.session_id')}, s.task_id, w.ts"
        f" FROM {RECENT_WORKVMS} w"
        " JOIN hub.metric_sample m ON m.entity_kind = w.entity_kind AND m.entity_id = w.entity_id AND m.ts = w.ts"
        " JOIN hub.session s ON s.id = w.session_id JOIN hub.device d ON d.id = w.device_id"
        " WHERE w.device_id = ANY(%s::uuid[]) AND w.state <> %s"
        " ORDER BY d.enrolled_at DESC, d.id DESC, w.entity_id LIMIT %s",
        (now - SESSION_GRACE, devices, ENDED, VMS_MAX + 1),
    ).fetchall()
    cut = cut or len(work) > VMS_MAX
    work = work[:VMS_MAX]
    reported = assignments(connection, [(row[0], row[2]) for row in work])
    for vm_id, device, session, org, wg, state, cpus, memory, disk, kind, task, sampled in work:
        given = reported.get((vm_id, str(session)), NO_ASSIGNMENT)
        assignment = assignment_json(state, sampled, given, now)
        found.append(
            {
                "vm_id": vm_id,
                "device_id": str(device),
                "kind": kind,
                "state": state,
                "size": _size(cpus, memory, disk),
                "org_id": str(org),
                "wg_id": str(wg),
                "sessions": None,
                "session_id": str(session),
                "task_id": None if task is None else str(task),
                "assignment": assignment,
                # the head and pull request of a fresh check, only for the readers of the org (`ci_pulls`)
                **({} if assignment["ci"] is None else {PULL: pull_of(str(org), vm_id, given)}),
            }
        )
    return found, cut


PULL = "_pull"
"""The key under which `_vms` keeps the org's own part of a CI VM's check until `overview` takes it out (`ci_pulls`)."""


def pull_of(org: str, vm_id: str, given: list[Any]) -> dict[str, Any]:
    """The org's own part of the check of a CI VM (`ci_pulls`): its head commit; the repository and number of the open
    pull request with that head come from `pull_names` (null while the hub keeps none)."""
    head = given[6]
    return {"org_id": org, "vm_id": vm_id, "sha": head, "repo": None, "number": None}


PULL_NAMES_SQL = (
    "SELECT DISTINCT ON (p.org_id, p.head_sha) p.org_id::text, p.head_sha, r.full_name, p.number FROM hub.core_pull p"
    " JOIN hub.core_repo r ON r.id = p.repo_id"
    " WHERE (p.org_id, p.head_sha) IN (SELECT x.org, x.sha FROM unnest(%s::uuid[], %s::text[]) AS x(org, sha))"
    " AND p.state = 'open' AND r.full_name IS NOT NULL ORDER BY p.org_id, p.head_sha, p.updated_at DESC, p.id LIMIT %s"
)
"""The open pull request of each (org, head) pair of the listed CI checks (`pull_names`): one statement over the
distinct pairs only, by the index `core_pull_head_sha`, at most one row per pair (`LIMIT` the number of pairs) - never
a probe per VM inside the read of the work VMs, and never a pull request of another org than the VM's session's (E-93:
the hub's own record, nothing else is read)."""


def pull_names(connection: Connection, pulls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The pulls of the listed CI checks (`pull_of`) with the repository and number of the open pull request the hub
    keeps for each one's org and head (`PULL_NAMES_SQL`); no statement while no listed check names a head."""
    pairs = sorted({(pull["org_id"], pull["sha"]) for pull in pulls if pull["sha"] is not None})
    if not pairs:
        return pulls
    rows = connection.execute(
        PULL_NAMES_SQL, ([org for org, _ in pairs], [sha for _, sha in pairs], len(pairs))
    ).fetchall()
    named = {(org, sha): (repo, number) for org, sha, repo, number in rows}
    return [
        {**pull, **dict(zip(("repo", "number"), named.get((pull["org_id"], pull["sha"]), (None, None)), strict=True))}
        for pull in pulls
    ]


def ci_pulls_for(pulls: Iterable[dict[str, Any]], orgs: Iterable[str]) -> list[dict[str, Any]]:
    """`ci_pulls` of one reader (contracts/changes/FLEET-ASSIGNMENT.md): the head commit, repository and pull request of
    each listed CI VM's fresh check, only for a VM of an org the reader is an active member of. The shared answer
    names the check alone; what the org keeps of its repositories reaches no platform admin outside it."""
    mine = set(orgs)
    return [{key: pull[key] for key in ("vm_id", "sha", "repo", "number")} for pull in pulls if pull["org_id"] in mine]


def reader_orgs(connection: Connection, user: UUID) -> list[str]:
    """The orgs the reader is an active member of (`hub.org_member`), for `ci_pulls_for`."""
    rows = connection.execute(
        "SELECT org_id FROM hub.org_member WHERE principal_id = %s AND kind = 'user' AND removed_seq IS NULL",
        (user,),
    ).fetchall()
    return [str(row[0]) for row in rows]


ASSIGNMENT_COLUMNS = "a.ts, a.role, a.image, a.executing, a.check_id, a.check_name, a.head_sha"
"""The assignment of a work VM (`assignment_json`, `pull_of`)."""
NO_ASSIGNMENT: list[Any] = [None] * 7
"""The columns of `ASSIGNMENT_COLUMNS` of a work VM whose runner reported none (an older runner)."""
ASSIGNMENTS_SQL = (
    f"SELECT a.vm_id, a.session_id::text, {ASSIGNMENT_COLUMNS} FROM hub.workvm_assignment a"
    " WHERE (a.vm_id, a.session_id) IN (SELECT x.vm, x.session FROM unnest(%s::text[], %s::uuid[]) AS x(vm, session))"
    " LIMIT %s"
)
"""The newest assignment its runner reported for each listed work VM and its session (`hub.workvm_assignment`, by its
primary key): one statement over exactly the pairs the read of the work VMs listed, at most one row each (`LIMIT` the
number of pairs) - kept out of that read, so the largest statement of the route carries no join for it. The pull
request of a check's head is read apart, once per distinct head (`pull_names`)."""


def assignments(connection: Connection, pairs: list[tuple[str, Any]]) -> dict[tuple[str, str], list[Any]]:
    """The `ASSIGNMENT_COLUMNS` of each listed (work VM, session) pair that has a row (`ASSIGNMENTS_SQL`); no statement
    while none is listed."""
    if not pairs:
        return {}
    rows = connection.execute(
        ASSIGNMENTS_SQL, ([vm for vm, _ in pairs], [str(session) for _, session in pairs], len(pairs))
    ).fetchall()
    return {(vm, session): list(given) for vm, session, *given in rows}


EXECUTING, IDLE, STARTING, UNKNOWN = "executing", "idle", "starting", "unknown"
ACTIVITIES = (EXECUTING, IDLE, STARTING, UNKNOWN)
"""What a work, CI or test VM does now (`assignment_json`)."""


def activity_of(state: str, sampled: datetime, executing: bool | None, ts: datetime | None, now: datetime) -> str:
    """What the VM does now: `starting` while its fresh newest sample (`sampled`, `STALE_SECONDS`) says it starts (the
    work waits for its VM to be ready), `executing` or `idle` while it runs and a fresh assignment says whether a job
    runs in it, and `unknown` otherwise - a sample or an assignment that is not fresh (a restart, a device that went
    silent), a runner that reports no assignment (an older one) or a VM that is stopping or stopped. Never guessed from
    a size or an older sample."""
    fresh = timedelta(seconds=STALE_SECONDS)
    if now - sampled > fresh:
        return UNKNOWN
    if state == "starting":
        return STARTING
    if state != RUNNING or executing is None or ts is None or now - ts > fresh:
        return UNKNOWN
    return EXECUTING if executing else IDLE


def assignment_json(state: str, sampled: datetime, given: list[Any], now: datetime) -> dict[str, Any]:
    """The `assignment` of a work, CI or test VM (contracts/changes/FLEET-ASSIGNMENT.md): its `role` and its work
    `image` as its runner named them (null while none did; `shared_images` turns the image into its index in the
    answer's `images`), its `activity` (`activity_of`), when its runner reported it (`reported_at`: null when that is
    the time of the VM's newest sample, which the answer carries already, and while none was reported - `role` null
    tells the two apart), and the CI check it carries now (`ci`: the check's name and the runner's check ID, only while
    the report is fresh - a check of a report older than `STALE_SECONDS` is never shown as current; null for any other
    VM; its head and pull request go only to the org's readers, `ci_pulls_for`). The restriction of its cores is the
    answer's one `assignment_cap`, never repeated per VM."""
    ts, role, image, executing, check_id, check_name, _head = given
    fresh = ts is not None and now - ts <= timedelta(seconds=STALE_SECONDS)
    return {
        "role": role,
        "image": image,
        "activity": activity_of(state, sampled, executing, ts, now),
        "reported_at": None if ts is None or ts == sampled else format_time(ts),
        "ci": {"check": check_name, "check_id": check_id} if check_id is not None and fresh else None,
    }


def shared_images(vms: list[dict[str, Any]]) -> list[str]:
    """The work images the listed VMs name, each once and in ascending order (the answer's `images`): every VM's
    `assignment.image` becomes the index of its image there, so a name shared by thousands of VMs is sent once."""
    images = sorted({vm["assignment"]["image"] for vm in vms if vm["assignment"] and vm["assignment"]["image"]})
    index = {image: position for position, image in enumerate(images)}
    for vm in vms:
        given = vm["assignment"]
        if given is not None and given["image"] is not None:
            given["image"] = index[given["image"]]
    return images


def assignment_cap(work_cap: int | None) -> dict[str, Any] | None:
    """The answer's `assignment_cap`: the hub's cap of the cores of an ordinary work VM (`work_vm_one_core`) and the
    roles it holds for (`agent_hub.sessions.work_cap.WORK_CAP_SCOPES`), null while it is off - the restriction of every
    VM of such a role, stated once."""
    return None if work_cap is None else {"cpus_max": work_cap, "roles": sorted(WORK_CAP_ROLES)}


def _with_samples(connection: Connection, vms: list[dict[str, Any]], now: datetime) -> list[dict[str, Any]]:
    """Each VM with its newest sample, `stale` and `broken`."""
    latest = {
        **latest_samples(connection, "vm", (vm["vm_id"] for vm in vms if vm["kind"] not in WORKVM_KINDS)),
        **latest_samples(connection, "workvm", (vm["vm_id"] for vm in vms if vm["kind"] in WORKVM_KINDS)),
    }
    out = []
    for vm in vms:
        sample = latest.get(vm["vm_id"])
        broken = vm["kind"] not in WORKVM_KINDS and sample is not None and sample["state"] == BROKEN
        out.append(
            {
                **vm,
                "broken": broken,
                "latest": sample,
                "stale": is_stale(sample, now),
                "memory_share": memory_share(vm, sample),
            }
        )
    return out


def _orgs(connection: Connection, ids: Iterable[str | None]) -> tuple[list[dict[str, Any]], bool]:
    """The orgs named by `ids` (at most `ORGS_MAX`, ascending), and whether they were cut.

    `ids` come in the answer's order: a cut keeps the orgs of the devices and VMs listed first."""
    named = list(dict.fromkeys(org for org in ids if org is not None))
    found = [
        {"org_id": str(org), "private": bool(private), "owner_id": str(owner) if private else None}
        for org, private, owner in connection.execute(
            "SELECT id, private, created_by FROM hub.org WHERE id = ANY(%s::uuid[]) ORDER BY id", (named[:ORGS_MAX],)
        )
    ]
    return found, len(named) > ORGS_MAX


QUEUE_KINDS = ("session", "work", "ci")
"""The kinds of a device's VM start queue (VM-QUEUE, `hub.device_vm_queue`)."""
QUEUE_REASONS = ("cpu", "memory", "disk", "macos", "turn")
"""Why a start waits in a device's queue (VM-QUEUE `vm_queue_entry.reason`); an entry without one counts as `none`."""
WORK_CAP_ROLES = frozenset(WORK_CAP_SCOPES)
"""The roles the hub's cap of the ordinary work VMs holds for (`agent_hub.sessions.work_cap.WORK_CAP_SCOPES`)."""
VM_QUEUE_SQL = (
    "SELECT q.device_id::text, q.ts, q.counts, r.reasons, r.oldest FROM hub.device_vm_queue q"
    " LEFT JOIN LATERAL (SELECT jsonb_object_agg(g.reason, g.n) AS reasons, min(g.oldest) AS oldest FROM"
    " (SELECT coalesce(e->>'reason', 'none') AS reason, count(*) AS n, min(e->>'since') AS oldest"
    " FROM jsonb_array_elements(q.entries) e GROUP BY 1) g) r ON true"
    " WHERE q.device_id = ANY(%s::uuid[]) AND q.ts > %s"
)
"""The fresh VM start queue of each listed device (`hub.device_vm_queue`, one row per device by its primary key, at
most 100 entries each): its counts per kind, how many entries wait for each reason, and since when the oldest waits -
the reasons and the oldest from one pass over the entries.
A queue older than `STALE_SECONDS` is not read: its device's runner went silent or restarted, so its queue is not
known (null), never zero."""


def vm_queues(connection: Connection, devices: list[str], now: datetime) -> dict[str, dict[str, Any]]:
    """`vm_queue` of each listed device whose queue is fresh (`VM_QUEUE_SQL`): the starts that wait on the device for
    a VM (`waiting`, per kind `session`, `work`, `ci`), how many wait for each reason (`reasons`: the resource that is
    short - `cpu`, `memory`, `disk` -, `macos` or `turn`, and `none`), the oldest `since` and the time of the report
    (`reported_at`). A device that reported no queue, or none within `STALE_SECONDS`, is absent."""
    if not devices:
        return {}
    found: dict[str, dict[str, Any]] = {}
    rows = connection.execute(VM_QUEUE_SQL, (devices, now - timedelta(seconds=STALE_SECONDS))).fetchall()
    for device, ts, counts, reasons, oldest in rows:
        waiting = {kind: _count_of((counts or {}).get(kind)) for kind in QUEUE_KINDS}
        found[device] = {
            "waiting": waiting,
            "reasons": {reason: int(count) for reason, count in sorted((reasons or {}).items())},
            "oldest_since": oldest,
            "reported_at": format_time(ts),
        }
    return found


def _count_of(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def work_state_of(devices: list[dict[str, Any]], vms: list[dict[str, Any]]) -> dict[str, Any]:
    """`work_state` (contracts/changes/FLEET-ASSIGNMENT.md) over the listed devices and VMs (after any cap): the starts
    `queued` at the hub (`work_starts`, no device chosen yet), the starts `waiting_for_vm` on a device (`vm_queue` per
    kind), and per kind of VM (`work`, `ci`, `test_run`) how many are `starting`, `executing`, `idle` and `unknown`
    (`activity_of`) - a test VM is counted under its own kind and never as `work`. A device whose queue is not known
    counts in `queues_unknown`."""
    activity = {kind: dict.fromkeys(ACTIVITIES, 0) for kind in WORKVM_KIND_ORDER}
    for vm in vms:
        if vm["kind"] in activity and vm["assignment"] is not None and vm["group"] not in ("stopped", BROKEN):
            activity[vm["kind"]][vm["assignment"]["activity"]] += 1
    waiting = dict.fromkeys(QUEUE_KINDS, 0)
    for device in devices:
        for kind, count in (device["vm_queue"] or {}).get("waiting", {}).items():
            waiting[kind] += count
    return {
        "queued": sum((device["work_starts"] or {}).get("waiting", 0) for device in devices),
        "waiting_for_vm": waiting,
        "queues_unknown": sum(1 for device in devices if device["vm_queue"] is None),
        "vms": activity,
    }


WORKVM_KIND_ORDER = ("work", "ci", "test_run")
CI_PULLS = "ci_pulls"


def overview(connection: Connection, now: datetime, online_seconds: int, work_cap: int | None = None) -> dict[str, Any]:
    """The answer of `GET /v1/platform/fleet` (module docstring), the same for every platform admin; the caller has
    checked the right (`require_admin`). The route shares one computation between the requests that arrive while it
    runs (`agent_hub.platform.routes.get_fleet`). `work_cap`: the hub's cap of the ordinary work VMs now
    (`agent_hub.sessions.work_cap.work_max_cpus`), null while it is off."""
    hidden = central_hosts(connection)  # never in the list or a total (module docstring, "Runner devices only")
    devices, devices_cut = _devices(connection, now, online_seconds, hidden)
    order = {device["device_id"]: index for index, device in enumerate(devices)}
    found, vms_cut = _vms(connection, list(order), now)
    listed = sorted(found, key=lambda vm: (order[vm["device_id"]], KIND_ORDER[vm["kind"]], vm["vm_id"]))
    vms = [{**vm, "group": group_of(vm)} for vm in _with_samples(connection, listed[:VMS_MAX], now)]
    # the org's own part of each listed CI check leaves the shared answer: the route gives each reader its own orgs'
    # (named once per distinct org and head, `pull_names`)
    pulls = pull_names(connection, [vm.pop(PULL) for vm in vms if PULL in vm])
    images = shared_images(vms)
    named_by: dict[str, list[str | None]] = {device["device_id"]: [] for device in devices}
    counts = {device["device_id"]: dict.fromkeys(GROUPS, 0) for device in devices}
    mine: dict[str, list[dict[str, Any]]] = {device["device_id"]: [] for device in devices}
    for vm in vms:
        named_by[vm["device_id"]].append(vm["org_id"])
        counts[vm["device_id"]][vm["group"]] += 1
        mine[vm["device_id"]].append(vm)
    waits = starts.waiting(connection, list(order), now)
    queues = vm_queues(connection, list(order), now)
    devices = [
        {
            **device,
            "group_counts": counts[device["device_id"]],
            "active": active_of(mine[device["device_id"]]),
            "work_starts": waits.get(device["device_id"]),
            "vm_queue": queues.get(device["device_id"]),
        }
        for device in devices
    ]
    referenced = [
        org for device in devices for org in (device["owner_org"], *device["org_ids"], *named_by[device["device_id"]])
    ]
    orgs, orgs_cut = _orgs(connection, referenced)
    vms_cut = vms_cut or len(listed) > VMS_MAX
    # the lists hold the whole platform unless one was cut: then the database counts what they leave out
    cut = devices_cut or vms_cut
    summary = _summary(connection, now, online_seconds, hidden) if cut else summary_of(devices, vms)
    return {
        "devices": devices,
        "vms": vms,
        "orgs": orgs,
        "summary": summary,
        "hardware_total": hardware_total(devices),
        "work_state": work_state_of(devices, vms),
        "images": images,
        "assignment_cap": assignment_cap(work_cap),
        # every reader's own part (`ci_pulls_for`); the route takes it out before the shared answer is encoded
        CI_PULLS: pulls,
        **({"devices_truncated": True} if devices_cut else {}),
        **({"vms_truncated": True} if vms_cut else {}),
        **({"orgs_truncated": True} if orgs_cut else {}),
    }
