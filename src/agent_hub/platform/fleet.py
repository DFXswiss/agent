"""The platform overview of every device and VM for platform admins (`GET /v1/platform/fleet`, 03-api.md section
4.11, 08-monitoring.md section 6.2, 06-web.md section 7.6).

**Right** `platform:admin`: a user who holds the platform role `operator` or `inviter` (granted by the root in the
platform log and not revoked; the switch `open_platform_invites` lets everybody invite, but grants nothing here).
Anyone else is `403 forbidden`. Every read is recorded by the pipeline (`read.platform.fleet`).

**Operational data only.** IDs, kinds, states, sizes, presence, versions, samples and counts. Names of orgs,
workgroups, members and device labels are sealed and stay with the clients (the web shows a name only where the admin
decrypts it itself); `name_hint` is the hardware name the runner proposed and `host_name` the host name of a platform
device (operational metadata, ADR-3033). No title and no text of any org; a work VM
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
  that gets no work, `agent_hub.device.runner_version.state_json`), `runner_commit` (the release commit its runner
  named on its last connection, null while it named none), `start_failures` (rule E-78 point 6, task
  01a29cae: the starts that failed there in the hub's window and whether they take it out of the placement,
  `agent_hub.scheduler.health.state_json`), `operations_waiting` (the accepted operations whose start it has not
  reported for over two minutes, `agent_hub.operations.waiting.shown`), `feature_difference` (rule E-78:
  the features by which a platform device differs from the common ones of the listed platform devices,
  `agent_hub.device.parity`; null for a device that does not differ or is not compared), the capacity fields of
  the device lists (`agent_hub.scheduler.core.Capacity.fields`, `capacity_low` with `capacity_reasons` and the load
  score `load` of ADR-819; the `cpus` of
  `capacity` is the number of CPUs), `name_hint` (absent while none is known), `host_name` (the host name of a platform
  device, its own name for display, `agent_hub.device.host_name`, ADR-3033; absent while none is known and always for
  an org device), the newest device sample (`latest`) and
  `stale` (no sample or older than 60 s, `agent_hub.monitoring.read`), `cpu_share` (`cpu_ratio` of that sample over
  the CPUs, null without both, above 100 % or while the sample is stale), `cpu_split` (the cores of that sample by what
  used them, `cpu_split`; null without its parts or while it is stale), `group_counts` (its listed VMs per group) and
  `active` (the work its listed VMs carry now, `active_of`: `sessions`, the occupying sessions of its active agent
  VMs, and `vms`, its active agent and work VMs; a pool, stopped, broken or stale VM is inventory, never active
  work), `name_number` (its number among the devices of the same name, `name_numbers`), `storage_notice`
  (`agent_hub.vmswitch.held`: the stopped VMs a
  cause has held for longer than the hub's bound, with their bytes and causes, and a disk that takes no further VM
  start or no image build; null for a device with neither; no state and no reason of one) and `work_starts` (the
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
    (`vm_kind` `ci`, about every 120 s), which the hub adds up in `hub.reservation_counter` as they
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
  (contracts/changes/FLEET-HARDWARE.md); `cpu_vms_cores`, `cpu_platform_cores` and `cpu_rest_cores` the sums of the
  three parts of `cpu_split` over the `cpu_split_devices`, the online devices whose newest sample is not stale and
  whose `cpu_split` is not null (contracts/changes/HOST-CPU-SPLIT.md); a sum is null while no listed device reported
  its figure; and `pool_ready`, the ready warm pool VMs the online devices with a fresh newest sample report
  (`capacity.pool_ready`; an offline or stale device adds nothing). Never a share or a percentage.

- `free` (`agent_hub.platform.fleet_series.newest_free`, contracts/changes/FLEET-FREE-CAPACITY.md): the platform's free
  capacity now, the newest computed 300-s step of `GET /v1/platform/fleet/series` - `pct`, 100 less the platform's load
  of that step (null while no device was measured in it), its start `ts`, the `devices` that reported, those `measured`
  and their `cores` -, null while no current step is computed. Beside it `summary.usable` counts the devices usable by
  their state alone, `online` or `restricted` by `capacity_low` alone, also one whose starts keep failing
  (`agent_hub.platform.fleet_state.usable`); an operator's change counts it again with the other figures
  (`figures_after`).

Every device also carries `free_shares` (`free_shares`): the free part of its CPU, memory and disk of its newest sample,
1 less the shares of the use the row carries. Every device also carries `disk_free_bytes` (`disk_free`): the free space
of the volume its VMs write to, from its newest sample, null when the sample's `disk_share` is null. **A stale sample
gives no figure** (contracts/changes/HOST-CPU-SPLIT.md): while `stale` is true, `cpu_share`, `cpu_split`,
`disk_free_bytes` and every part of `free_shares` are null, so an old measurement never reads as the use of now; the
sample itself stays in `latest` with its time. The hub serves `disk_free_bytes`, the physical RAM of the sample and the
disk sums whatever the switch `fleet_device_hardware` says (its values: `agent_hub/features.json`), from the rows the
read already has; nothing reads the switch any more, the fleet page of the web included (06-web.md section 7.6).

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

import json
import secrets
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from itertools import accumulate
from typing import Any
from uuid import UUID

import psycopg

from agent_hub import vm_size
from agent_hub.capacity import starts
from agent_hub.crypto.encoding import format_time
from agent_hub.device import parity, runner_version
from agent_hub.device.features import CENTRAL_HOST, central_host_sql
from agent_hub.errors import HubError
from agent_hub.events import paging
from agent_hub.monitoring.read import (
    ENDED,
    FLEET_COLUMNS,
    FLOAT_COLUMNS,
    MEMORY_COLUMNS,
    PREVIOUS,
    SAMPLE_COLUMNS,
    SESSION_GRACE,
    STALE_SECONDS,
    is_stale,
    memory_alarmed,
    sample_json,
    share,
)
from agent_hub.monitoring.rollup import cores
from agent_hub.operations import waiting as backlog
from agent_hub.platform import fleet_series, fleet_state
from agent_hub.scheduler import health
from agent_hub.scheduler.core import Capacity, Load
from agent_hub.scheduler.load import (
    LOAD_COLUMNS,
    LOAD_WIDTH,
    OCCUPYING,
    load_json,
    load_use_json,
    online_after,
    stored_load,
)
from agent_hub.sessions.work_cap import WORK_CAP_SCOPES
from agent_hub.vmswitch import held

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
    "(EXISTS (SELECT 1 FROM hub.ci_vm c WHERE c.vm_id = {vm} AND c.session_id = {session} OFFSET 0)"
    " OR EXISTS (SELECT 1 FROM hub.reservation_counter r WHERE r.session_id = {session} AND r.vm_id = {vm}"
    " AND r.vm_kind = 'ci' OFFSET 0))"
)
"""The work VM `{vm}` of the session `{session}` is a CI VM (module docstring): `hub.ci_vm` records it (by its primary
key), or a `runtime` item named it `ci` (`hub.reservation_counter`, by the prefix of its primary key) before the next
rollup pass records it. By the VM ID and its session, as `agent_hub.monitoring.rollup` decides it: a later work VM
that drew the random ID of a former CI VM of another session stays a work VM. `OFFSET 0` keeps each a probe of the
listed VM's key: without it the planner may turn the `EXISTS` into a hash of the whole table (every past CI VM of
`hub.ci_vm`, 50,150 rows and 2.1 ms in the fleet's timing estate, growing with the history; rule E-87)."""
KIND_SQL = (
    "(CASE WHEN {ci} THEN 'ci' ELSE coalesce((SELECT t.purpose FROM hub.test_vm t WHERE t.vm_id = {vm}"
    " AND t.session_id = {session}), 'work') END)"
)
"""The kind of the work VM `{vm}` of the session `{session}` (module docstring): `ci` when the hub knows it as a CI VM
(`CI_SQL`), else the purpose `hub.test_vm` names for it (`ci` or `test_run`, ADR-1836, by its primary key), else
`work`. The order of `agent_hub.monitoring.rollup._HOUR_KIND`, so a VM has one kind in the fleet and in the hours."""


CENTRAL_HOSTS_MAX = paging.CAP_LARGE
CENTRAL_HOSTS_SQL = (
    f"SELECT d.id FROM hub.device d WHERE d.state <> 'removed' AND {central_host_sql('d')} ORDER BY d.id LIMIT %s"
)
"""The central executors' hosts (module docstring, "Runner devices only") that are not removed, by the shared rule
`agent_hub.device.features.central_host_sql`: a device that announced `host.central_executor`, or that a central
certificate names (a probe of the certificate's primary key, whose first column is the device). One small read per
answer; the reads of the list then leave these IDs out by `NOT (d.id =
ANY(...))` - an empty array while there is none - so their plans stay those of the reads without the rule (measured for
#1945: the rule as a predicate per VM row took the summary's read over 100 ms)."""


def central_hosts(connection: Connection) -> list[str]:
    """The IDs of `CENTRAL_HOSTS_SQL`, at most `CENTRAL_HOSTS_MAX` (there are a few at most: ADR-538 section 6)."""
    rows = connection.execute(CENTRAL_HOSTS_SQL, (CENTRAL_HOST, CENTRAL_HOSTS_MAX)).fetchall()
    return [str(row[0]) for row in rows]


def kind_sql(vm: str, session: str) -> str:
    """`KIND_SQL` for the work VM column `vm` and its session column `session`."""
    return KIND_SQL.format(ci=CI_SQL.format(vm=vm, session=session), vm=vm, session=session)


RULE_COLUMNS = frozenset(
    {
        "state",
        "reachable",
        "cpu_ratio",
        "mem_used_bytes",
        "mem_limit_bytes",
        "mem_alarms",
        "mem_state",
        "disk_used_bytes",
        "disk_limit_bytes",
    }
)
"""The sample columns the fleet's own rules and the orders and filters of its pages read (`Latest.values`, `_READ`: the
share and the free disk, `disk_free` and `hardware_total`, #1909; whether the device is reachable,
`agent_hub.platform.fleet_state.status_of`): always sent."""


def sample_select(sample: str) -> str:
    """The columns of the newest sample `sample` (an alias) and of the sample before it (`prev`, joined by `PREVIOUS`),
    in the order `sample_of` reads them: the same values `agent_hub.monitoring.read.latest_samples` reads, so the
    device and VM reads carry their samples in their own statement instead of reading them again (rule E-87), and
    last the sample's JSON text written by the database (`f.text`, joined by `written`). Where the database wrote that
    text, the columns only the hub's own writing of the sample needs (`sample_json`) are NULL: about 30 values a sample
    the database would send and the hub decode for nothing (`RULE_COLUMNS` are always sent)."""

    def column(name: str) -> str:
        expression = cores(sample) if name == "cpu_ratio" else f"{sample}.{name}"
        return expression if name in RULE_COLUMNS else f"CASE WHEN f.text IS NULL THEN {expression} END"

    previous = ", ".join(
        f"CASE WHEN f.text IS NULL THEN prev.{name} END" for name in ("ts", "net_rx_bytes", "net_tx_bytes")
    )
    return f"{sample}.ts, {', '.join(column(name) for name in FLEET_COLUMNS)}, {previous}, f.text"


def written(sample: str) -> str:
    """`LEFT JOIN LATERAL` of the JSON text of the newest sample `sample` (`fragment_sql`), as `f`, after the sample and
    the one before it (`prev`) are joined: computed once a row, read by `sample_select`. `OFFSET 0` keeps it a
    subquery: pulled up, the planner would put the whole text's expression in place of each of the about 30 references
    to `f.text` and write it that often (measured: the agent VM read from 15 to 174 ms)."""
    return f" LEFT JOIN LATERAL (SELECT {fragment_sql(sample)} AS text OFFSET 0) f ON true"


# --- the samples' JSON, written by the database ---

FLOAT_SQL = (
    "(CASE WHEN {y} IS NULL THEN 'null' WHEN {y} = 0 THEN CASE WHEN {y}::text = '0' THEN '0.0' END"
    " WHEN NOT (abs({y}) >= 1e-4 AND abs({y}) < 1e15) THEN NULL"
    " WHEN {y} = trunc({y}) THEN trunc({y})::numeric::text || '.0' ELSE {y}::text END)"
)
"""The float8 `{y}` as `json.dumps` writes the Python float of it (`repr`): `0.0`, an integral value with `.0`, else
the database's shortest text of the double, which is `repr`'s digits wherever both write the plain decimal form
(1e-4 <= |y| < 1e15; `extra_float_digits` above 0, the server's default 1, which `fragment_sql` requires). Anything
else - NaN, an infinity, -0.0, |y| below 1e-4 or from 1e15 on - is NULL, which makes the whole sample's text NULL, so
the hub writes that sample itself (`sample_of`). A `real` column is read as psycopg reads it, through its text
(`({column})::text::float8`)."""
TIME_SQL = "to_char(({t}) AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.MS\"Z\"')"
"""The moment `{t}` as `agent_hub.crypto.encoding.format_time` writes it (UTC, milliseconds cut, not rounded)."""


def _json_value(sample: str, name: str) -> str:
    """SQL of the JSON text of the sample column `name` as `sample_json` gives it and `json.dumps` writes it."""
    expression = cores(sample) if name == "cpu_ratio" else f"{sample}.{name}"
    if name in FLOAT_COLUMNS:
        return FLOAT_SQL.format(y=f"(({expression})::text)::float8")
    if name == "mem_alarms":
        return f"coalesce(array_to_json({expression})::text, '[]')"
    return f"coalesce(to_json({expression})::text, 'null')"


def _json_pairs(sample: str, names: Iterable[str]) -> str:
    return " || ".join(f"',\"{name}\":' || {_json_value(sample, name)}" for name in names)


def _json_rate(sample: str, counter: str) -> str:
    """`agent_hub.monitoring.read.rate` of `counter` since the sample before (`prev`), as JSON text."""
    now, before = f"{sample}.{counter}", f"prev.{counter}"
    seconds = f"extract(epoch FROM {sample}.ts - prev.ts)::float8"
    return (
        f"(CASE WHEN prev.ts IS NULL OR {now} IS NULL OR {before} IS NULL OR {now} < {before} THEN 'null'"
        f" ELSE {FLOAT_SQL.format(y=f'(({now} - {before})::float8 / {seconds})')} END)"
    )


def _json_share(sample: str, used: str, present: str) -> str:
    """`agent_hub.monitoring.read.share` of two sample columns, as JSON text."""
    used, present = f"{sample}.{used}", f"{sample}.{present}"
    return (
        f"(CASE WHEN {used} IS NULL OR {present} IS NULL OR {present} <= 0 OR {used} > {present} THEN 'null'"
        f" ELSE {FLOAT_SQL.format(y=f'({used}::float8 / {present}::float8)')} END)"
    )


def fragment_sql(sample: str) -> str:
    """SQL of the JSON text of the newest sample `sample` (an alias, the sample before it joined as `prev`), byte for
    byte what `json.dumps` of `agent_hub.monitoring.read.sample_json` writes for it in the fleet's answer: the same
    keys in the same order (`cpus` only when set, the memory columns only with `mem_state`), the same numbers and
    times. NULL without a sample and wherever `FLOAT_SQL` gives no text; `sample_of` then writes it in the hub.

    The database writes it in its own process, beside the hub's work and without the hub's interpreter lock (rule
    E-87: 2,552 samples took the hub about 25 ms of a 60 ms answer); test_fleet holds it equal to `sample_json` for
    every column of `FLEET_COLUMNS`, so a new column of the sample fails there instead of being left out. The disk reads
    of DISK-SERIES are no column of it (#1865): the fleet answers what it answered before them."""
    stale = f"{sample}.ts + interval '{STALE_SECONDS} seconds'"
    return (
        f"(CASE WHEN current_setting('extra_float_digits')::int > 0 THEN"
        f" '{{\"ts\":\"' || {TIME_SQL.format(t=f'{sample}.ts')} || '\"'"
        f" || CASE WHEN {sample}.cpus IS NULL THEN '' ELSE ',\"cpus\":' || {sample}.cpus::text END"
        f" || {_json_pairs(sample, SAMPLE_COLUMNS)}"
        f" || CASE WHEN {sample}.mem_state IS NULL THEN '' ELSE {_json_pairs(sample, MEMORY_COLUMNS)} END"
        f" || ',\"net_rx_rate\":' || {_json_rate(sample, 'net_rx_bytes')}"
        f" || ',\"net_tx_rate\":' || {_json_rate(sample, 'net_tx_bytes')}"
        f" || ',\"mem_share\":' || {_json_share(sample, 'mem_used_bytes', 'mem_limit_bytes')}"
        f" || ',\"disk_share\":' || {_json_share(sample, 'disk_used_bytes', 'disk_limit_bytes')}"
        f" || ',\"guest_mem_available_share\":'"
        f" || {_json_share(sample, 'guest_mem_available_bytes', 'guest_mem_total_bytes')}"
        f" || ',\"stale_at\":\"' || {TIME_SQL.format(t=stale)} || '\"}}' END)"
    )


_MARK = "\x00" + secrets.token_hex(16)
"""What a `Latest` holds as text until `encode` puts the sample's JSON in its place: a NUL and 128 random bits of this
process, which no text of the answer can name (the encoder writes every NUL of a text as `\\u0000`)."""
_MARK_JSON = json.dumps(_MARK)


class Latest(str):
    """The newest sample of a device or VM whose JSON text the database wrote (`fragment_sql`): `encode` writes `text`
    in its place. `values` holds what the fleet's own rules read of the sample (`ts` as `format_time` writes it, the
    columns of `_READ`, `mem_alarms` only with the memory inside the VM), as `sample_json` gives them (`view`); `get`
    reads them as `agent_hub.monitoring.read.memory_alarmed` reads a sample."""

    text: str
    values: dict[str, Any]

    def __new__(cls, text: str, values: dict[str, Any]) -> Latest:
        made = super().__new__(cls, _MARK)
        made.text = text
        made.values = values
        return made

    def get(self, key: str, default: Any = None) -> Any:
        return self.values.get(key, default)


def view(sample: Latest | dict[str, Any] | None) -> dict[str, Any] | None:
    """The values of a sample the fleet's rules read: a `Latest`'s `values`, else the sample itself."""
    return sample.values if isinstance(sample, Latest) else sample


_READ = {
    name: 1 + FLEET_COLUMNS.index(name)
    for name in (
        "state",
        "reachable",
        "cpu_ratio",
        "mem_used_bytes",
        "mem_limit_bytes",
        "mem_alarms",
        "disk_used_bytes",
        "disk_limit_bytes",
    )
}
"""The columns of `sample_select` (after `ts`) whose values a `Latest` gives to the fleet's rules and to the orders and
filters of its pages (`agent_hub.platform.fleet_pages`)."""
_MEM_STATE = 1 + FLEET_COLUMNS.index("mem_state")


SAMPLES_BATCH = 50
"""The devices or VMs whose rows one statement of `_devices`, `newest_samples`, `agent_details` and `work_details`
reads, so that every statement of a build stays within its maximum (ADR-1191 section 1): each row reads its sample and
the one before it by key, often each on a page of its own, and the database writes the sample's JSON (`fragment_sql`).
In one statement the 302 devices took 120 to 160 ms, the 1,500 work VMs in parts of 500 102.6 to 152.1 ms in the fleet's
timing estate (task 01a2a672). In parts of 100 the database ran a part of the samples in 1.7 ms warm and 28.7 ms with
its pages read from disk, the 304 devices' read in 3.4 ms, yet the hub measured them at 101 to 106 and 100.5 ms in a
heavy run (`tr-a1c83ecad25a`): the hub's figure grows with the rows a statement returns while other threads of its
process hold the interpreter lock (`agent_details`), so each part returns half as many. The figures of parts of 50 are
in the pull request of this change (#3020)."""
NO_SAMPLE: tuple[Any, ...] = (None,)
"""The columns `sample_of` reads as no sample (an entity without a newest sample)."""
SPLIT_COLUMNS = ("cpu_vm_ratio", "cpu_platform_ratio")
"""The columns of a device's sample `cpu_split` reads (contracts/changes/HOST-CPU-SPLIT.md). They are no columns of the
sample the answer shows (`FLEET_COLUMNS`, `fragment_sql`), which VMs share: a device's row names them as `cpu_split`
alone, so no figure is served twice and no VM carries a field it never has."""
SPLIT_AT = 5 + len(FLEET_COLUMNS)
"""Where `SPLIT_COLUMNS` begin in the columns of a device of `newest_samples`: after those of `sample_select`."""


def latest_samples_sql(kind: str) -> str:
    """The newest sample of each entity of the IDs `%s` of the kind `kind` (a literal of
    `agent_hub.monitoring.read.ENTITY_KINDS`) and the sample before it (`prev`): the entity's ID, then the columns of
    `sample_select`, and for a device `SPLIT_COLUMNS` after them. By the key `hub.metric_latest` holds for the entity
    (kept by the outbox handler in the transaction of the samples, migration `20261219175412_metric_latest`), then
    that sample by the primary key of `hub.metric_sample`: never a search for the newest among the entity's raw samples
    (a backward scan of `metric_sample_pkey` per device took the device read over 100 ms). No row for an entity
    without a sample."""
    split = "".join(f", m.{name}" for name in SPLIT_COLUMNS) if kind == "device" else ""
    return (
        f"SELECT k.id, {sample_select('m')}{split} FROM unnest(%s::text[]) AS k(id)"
        f" JOIN hub.metric_latest l ON l.entity_kind = '{kind}' AND l.entity_id = k.id"
        " JOIN hub.metric_sample m ON m.entity_kind = l.entity_kind AND m.entity_id = l.entity_id AND m.ts = l.ts"
        + PREVIOUS.format(kind="m.entity_kind", id="m.entity_id", ts="m.ts")
        + written("m")
    )


def newest_samples(connection: Connection, kind: str, ids: list[str]) -> dict[str, tuple[Any, ...]]:
    """The columns of `sample_select` of the newest sample of each entity of `ids` of the kind `kind` that has one, by
    its ID (`latest_samples_sql`), in statements of at most `SAMPLES_BATCH` entities each."""
    found: dict[str, tuple[Any, ...]] = {}
    sql = latest_samples_sql(kind)
    for start in range(0, len(ids), SAMPLES_BATCH):
        rows = connection.execute(sql, (ids[start : start + SAMPLES_BATCH],)).fetchall()
        found.update((row[0], tuple(row[1:])) for row in rows)
    return found


def sample_of(columns: tuple[Any, ...] | list[Any]) -> Latest | dict[str, Any] | None:
    """The sample of the columns of `sample_select`, None without one (as `latest_samples` lists no entity without a
    sample): a `Latest` with the JSON text the database wrote, or, where it wrote none (`FLOAT_SQL`), the sample
    `agent_hub.monitoring.read.sample_json` gives - the same JSON either way (`encode`)."""
    ts = columns[0]
    if ts is None:
        return None
    width = len(FLEET_COLUMNS)
    text = columns[4 + width]
    if text is None:
        return sample_json(ts, columns[1 : 1 + width], columns[1 + width : 4 + width], disk=False)
    values = {name: columns[index] for name, index in _READ.items()}
    if values["cpu_ratio"] is not None:
        values["cpu_ratio"] = float(values["cpu_ratio"])
    # as `sample_json`: the alarms only with the memory inside the VM (`mem_state` set)
    if columns[_MEM_STATE] is None:
        del values["mem_alarms"]
    else:
        values["mem_alarms"] = list(values["mem_alarms"] or ())
    values["ts"] = format_time(ts)
    return Latest(text, values)


_ENCODER = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":"))
"""`json.dumps` with the arguments of the answer (as FastAPI writes it: compact, UTF-8, no NaN)."""
LISTS = ("devices", "vms", "orgs")
"""The members of the answer that are lists of rows, each row written on its own (`written`)."""


def _item_json(item: dict[str, Any]) -> str:
    """One device or VM of the answer as JSON, its `Latest` replaced by the sample's JSON text."""
    written = _ENCODER.encode(item)
    latest = item.get("latest")
    parts = written.split(_MARK_JSON)
    if len(parts) != (2 if isinstance(latest, Latest) else 1):  # only a text holding this process's mark could do it
        raise RuntimeError("fleet: the samples of the answer do not match their places")
    return parts[0] + latest.text + parts[1] if isinstance(latest, Latest) else written


def encoded(body: dict[str, Any]) -> tuple[bytes, dict[str, list[int]]]:
    """The answer as JSON, byte for byte `json.dumps` of it with `_ENCODER`'s arguments, each `Latest` replaced by the
    sample's JSON text, and where each row of its `LISTS` begins: row `n` of a list is
    `answer[at[n] : at[n + 1] - 1]`, so `at` has one place more than the list rows. Written member by member and each
    row on its own: one `json.dumps` of the whole answer of a large fleet (2.7 MB) held the interpreter lock in one
    stretch of about 11 ms, which every request of the hub's process waited for while the builder wrote it (task
    01a2a672); between two rows another thread takes it."""
    out = [b"{"]
    places: dict[str, list[int]] = {}
    end = 1
    for index, (key, value) in enumerate(body.items()):
        head = ("," if index else "") + _ENCODER.encode(key) + ":"
        if key in LISTS:
            rows = [_item_json(item).encode() for item in value]
            piece = head.encode() + b"[" + b",".join(rows) + b"]"
            first = end + len(piece) - sum(map(len, rows)) - max(len(rows), 1)
            places[key] = list(accumulate((len(row) + 1 for row in rows), initial=first))
        else:
            text = _ENCODER.encode(value)
            if _MARK_JSON in text:
                raise RuntimeError("fleet: the samples of the answer do not match their places")
            piece = (head + text).encode()
        out.append(piece)
        end += len(piece)
    out.append(b"}")
    return b"".join(out), places


def encode(body: dict[str, Any]) -> bytes:
    """The answer as JSON (`encoded`)."""
    return encoded(body)[0]


ADMIN_WHERE = "user_id = %s AND role = ANY(%s) AND revoked_seq IS NULL"
"""The rows of `hub.platform_role` that make the user `%s` hold a role of `%s` (`is_admin`; the fleet's read of its
stored answer checks the right with it in the same statement, `agent_hub.platform.fleet_store.READ_SQL`)."""
READER_ORGS_SQL = (
    "SELECT org_id::text FROM hub.org_member WHERE principal_id = %s AND kind = 'user' AND removed_seq IS NULL"
)
"""The orgs the reader `%s` is an active member of (`hub.org_member`), for `ci_pulls_for`."""


def is_admin(connection: Connection, user: UUID, roles: tuple[str, ...] = ADMIN_ROLES) -> bool:
    """The user holds a platform role of `roles` (granted and not revoked in the platform log; by default
    `ADMIN_ROLES`, `platform:admin`)."""
    row = connection.execute(
        f"SELECT 1 FROM hub.platform_role WHERE {ADMIN_WHERE} LIMIT 1",
        (user, list(roles)),
    ).fetchone()
    return row is not None


def require_admin(connection: Connection, user: UUID) -> None:
    """`403 forbidden` unless the user is a platform admin."""
    if not is_admin(connection, user):
        raise HubError("forbidden")


_DEVICE_LOAD = 20
"""The first column of `LOAD_COLUMNS` in the device read (`_devices`), after 20 device columns."""
DEVICE_KEYS_SQL = (
    "SELECT d.id::text FROM hub.device d WHERE d.state <> 'removed' AND NOT (d.id = ANY(%s::uuid[]))"
    " ORDER BY d.enrolled_at DESC, d.id DESC LIMIT %s"
)
"""The keys of the listed devices (`_devices`) in the answer's order, newest enrolment first, without the central
executors' hosts `%s`."""
DEVICE_DETAILS_SQL = (
    "SELECT d.id::text, d.kind, d.state, d.owner_org::text, p.last_heartbeat_at, d.agent_version, d.capacity,"
    " d.name_hint, ARRAY(SELECT o.org_id::text FROM hub.org_member o WHERE o.principal_id = d.id"
    " AND o.kind = 'device' AND o.removed_seq IS NULL ORDER BY o.org_id LIMIT %s),"
    " d.placement_paused_at, d.placement_paused_by, d.placement_pause_reason,"
    f" p.disconnected_at IS NULL, {vm_size.class_sql('d')}, d.runner_version, d.placement_paused_release,"
    f" d.runner_commit, d.host_name, d.features, p.operations_waiting, {LOAD_COLUMNS},"
    " (SELECT count(*) FROM hub.org_member o"
    " WHERE o.principal_id = d.id AND o.kind = 'device' AND o.removed_seq IS NULL)"
    " FROM unnest(%s::uuid[]) WITH ORDINALITY AS k(id, n) JOIN hub.device d ON d.id = k.id"
    " LEFT JOIN hub.device_presence p ON p.device_id = d.id"
    " WHERE d.state <> 'removed' ORDER BY k.n"
)
"""The columns of the devices of the keys `%s` (the second parameter), in their order, each device by its primary key:
one part of `_devices`. The last column counts the organizations of a device while the answer is built, so no request
counts them (KONZEPT E-101)."""


BUILDS = "takes_builds"
"""The key under which `device_rows` tells `assemble` whether the hub places image builds on a device
(`agent_hub.vmswitch.held.takes_builds`, from the features the read already has); it is left out of the answer."""


def _devices(
    connection: Connection, now: datetime, online_seconds: int, hidden: list[str] | None = None
) -> tuple[list[dict[str, Any]], bool]:
    """The listed devices; `hidden` the central executors' hosts (`central_hosts`, read here when the caller has not),
    which the list leaves out. Their keys in one statement, then their columns by those keys in parts of
    `SAMPLES_BATCH` devices (`DEVICE_DETAILS_SQL`), as `agent_vms` reads the VMs: all 304 devices of the fleet's timing
    estate in one statement took 100.5 ms at the hub in a heavy run (`tr-a1c83ecad25a`, task 01a2a672), although the
    database ran it in 3.4 ms (`SAMPLES_BATCH`)."""
    hidden = central_hosts(connection) if hidden is None else hidden
    keys, more = paging.cut(
        [row[0] for row in connection.execute(DEVICE_KEYS_SQL, (hidden, DEVICES_MAX + 1)).fetchall()], DEVICES_MAX
    )
    return device_rows(connection, now, online_seconds, keys), more


def device_rows(connection: Connection, now: datetime, online_seconds: int, keys: list[str]) -> list[dict[str, Any]]:
    """The device rows of the answer for the device keys `keys`, in their order, each with its one state (`with_state`):
    the listed devices of `_devices`, and the devices a cut answer leaves out, which `unlisted_states` judges by the
    very same rows (FLEET-STATE)."""
    # the IDs as text from the database (no UUID object per value); their newest samples by their keys in parts
    # (`newest_samples`)
    rows: list[tuple[Any, ...]] = []
    for start in range(0, len(keys), SAMPLES_BATCH):
        part = keys[start : start + SAMPLES_BATCH]
        rows.extend(connection.execute(DEVICE_DETAILS_SQL, (ORG_IDS_MAX + 1, part)).fetchall())
    ids = [row[0] for row in rows]
    # rule E-78 point 6, task 01a29cae: the start failures of the listed devices in one statement (`health.failures`)
    failed = health.failures(connection, now, ids)
    samples = newest_samples(connection, "device", ids)
    # rule E-78: the platform's runner devices announce the same features; no statement of its own
    apart = parity.differences({row[0]: row[18] for row in rows if parity.compared(row[1], row[2], row[18])})
    online = online_after(now, online_seconds)
    devices = []
    for row in rows:
        capacity = Capacity.of(row[6])
        seen = row[4]
        columns = samples.get(row[0], NO_SAMPLE)
        sample = sample_of(columns)
        stale = is_stale(view(sample), now)
        # a stale sample gives no figure (module docstring); it stays in `latest` with its time
        current = None if stale else view(sample)
        devices.append(
            {
                "device_id": row[0],
                "kind": row[1],
                "state": row[2],
                "owner_org": row[3],
                "org_ids": list(row[8][:ORG_IDS_MAX]),
                **({"org_ids_truncated": True} if len(row[8]) > ORG_IDS_MAX else {}),
                "orgs_total": int(row[-1]),
                # a row whose connection ended keeps the last contact time but is offline (agent_hub.stream.presence)
                "online": seen is not None and bool(row[12]) and seen > online,
                "last_seen_at": None if seen is None else format_time(seen),
                "agent_version": row[5],
                "pause": pause_json(row[9], row[10], row[11], row[15]),
                # the stored class (derived once from the chip, set by an operator); None for a device without one
                "vm_class": row[13],
                # KONZEPT E-89: the running and the expected runner version, `below_minimum_version` gets no work
                "runner_version": runner_version.state_json(row[14]),
                # the release commit the runner named on its last connection; None: it named none
                "runner_commit": row[16],
                # the starts that failed there in the window and whether they take it out of the placement
                "start_failures": health.state_json(failed.get(row[0], 0)),
                # the accepted operations whose start it has not reported for over two minutes, as the job stored them
                "operations_waiting": backlog.shown(row[19]),
                # the features by which the device differs from the other platform devices; None: it does not
                "feature_difference": apart.get(row[0]),
                BUILDS: held.takes_builds(row[1], row[18]),
                **capacity.fields(load_json(stored_load(*row[_DEVICE_LOAD : _DEVICE_LOAD + LOAD_WIDTH]), now)),
                **({} if row[7] is None else {"name_hint": row[7]}),
                # ADR-3033: the host name of a platform device, its own name (absent while none is known)
                **({} if row[17] is None else {"host_name": row[17]}),
                "latest": sample,
                "stale": stale,
                "cpu_share": cpu_share(current, capacity),
                "cpu_split": cpu_split(current, *columns[SPLIT_AT:]),
                "disk_free_bytes": disk_free(current),
            }
        )
        devices[-1]["free_shares"] = free_shares(devices[-1])
        with_state(devices[-1], stored_load(*row[_DEVICE_LOAD : _DEVICE_LOAD + LOAD_WIDTH]), now)
    return devices


def with_state(device: dict[str, Any], measured: Load | None, now: datetime) -> None:
    """FLEET-STATE (ADR-3035): the device row's one state with every reason (`fleet_state.status_of`, from the fields
    the row carries) and its one load figure (`load_use_json`, from the newest stored load measurement `measured`)."""
    device["status"] = fleet_state.status_of(device)
    device["load_use"] = load_use_json(measured, now)


def pause_json(
    at: datetime | None, by: UUID | None, reason: str | None, release: str | None = None
) -> dict[str, Any] | None:
    """The `pause` of a device (`agent_hub.platform.pause`): since when, which platform operator and why it is closed
    for new sessions; None while it is open. A device the platform closed for a release request
    (`agent_hub.release.rollout`) has `by` null and names the request in `release` (the constraint
    `device_placement_pause`: exactly one of the two)."""
    if at is None:
        return None
    if release is not None:
        return {"at": format_time(at), "by": None, "reason": reason, "release": release}
    return {"at": format_time(at), "by": str(by), "reason": reason}


def cpu_share(sample: dict[str, Any] | None, capacity: Capacity) -> float | None:
    """The CPU in use as a share of the device's CPUs (`cpu_ratio` 1.0 = one core); None without both or above
    100 % (`agent_hub.monitoring.read.share`)."""
    return share(None if sample is None else sample["cpu_ratio"], capacity.optional.get("cpus"))


CORE_DECIMALS = 4
"""The decimals of a figure in cores (`cpu_split` and its sums)."""


def cpu_split(
    sample: dict[str, Any] | None, vms: float | None = None, platform: float | None = None
) -> dict[str, float] | None:
    """`cpu_split` of a device (contracts/changes/HOST-CPU-SPLIT.md): the cores its host used in the interval of the
    newest sample by what used them - `vms` the processes of its VMs (`cpu_vm_ratio`), `platform` the runner's own
    processes (`cpu_platform_ratio`) and `rest` what is left of `cpu_ratio`: the operating system and everything else.
    The three come from different counters read one after the other, so the two parts may add up to a little more than
    the whole: `rest` is then 0, never below. None without the whole or one part (an older runner, its first round, a
    source that gave nothing), never a part shown as 0."""
    if sample is None or sample["cpu_ratio"] is None or vms is None or platform is None:
        return None
    parts = {"vms": vms, "platform": platform, "rest": max(sample["cpu_ratio"] - vms - platform, 0.0)}
    return {name: round(value, CORE_DECIMALS) for name, value in parts.items()}


def free_shares(device: dict[str, Any]) -> dict[str, float | None]:
    """`free_shares` of a device row (contracts/changes/FLEET-FREE-CAPACITY.md): the free part 0 to 1 of its `cpu`,
    `memory` and `disk`, each 1 less the share of the use the row carries (`cpu_share`, and `mem_share` and `disk_share`
    of the newest sample, by the same `agent_hub.monitoring.read.share`) and null with it. While the newest sample
    measured no CPU, `cpu` is 1 less the CPU use of the newest load measurement (`load.cpu_pct`), the value the page of
    the device shows then with its own time. All three are null while the newest sample is `stale`."""
    if device["stale"]:
        return {"cpu": None, "memory": None, "disk": None}
    sample, load = view(device["latest"]) or {}, device["load"]
    cpu = device["cpu_share"]
    if sample.get("cpu_ratio") is None and load is not None and load["cpu_pct"] is not None:
        cpu = load["cpu_pct"] / 100
    used = {
        "cpu": cpu,
        "memory": share(sample.get("mem_used_bytes"), sample.get("mem_limit_bytes")),
        "disk": share(sample.get("disk_used_bytes"), sample.get("disk_limit_bytes")),
    }
    return {name: None if value is None else round(1 - value, 4) for name, value in used.items()}


def disk_free(sample: dict[str, Any] | None) -> int | None:
    """The free space of the volume a device's VMs write to: `disk_limit_bytes` less `disk_used_bytes` of its newest
    sample (contracts/changes/FLEET-HARDWARE.md); None without both, without a positive limit or when the used value
    exceeds it - the pairs `agent_hub.monitoring.read.share` gives no `disk_share` for. The caller gives None for a
    stale sample, which has no free space (HOST-CPU-SPLIT)."""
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


def name_numbers(devices: Sequence[Mapping[str, Any]]) -> list[int | None]:
    """`name_number` of the listed devices, which come the newest enrolment first: the number of a device among those of
    the same name the hub knows (the host name, else the hardware name, without regard to case), the oldest first, so a
    page that lists a few devices tells two of one name apart as the whole list does. Null while its name is its own; a
    device without a name is numbered among those without one. A label is sealed: the client that opens it knows better.
    """
    names = [str(device.get("host_name") or device.get("name_hint") or "").strip().casefold() for device in devices]
    held = Counter(names)
    left = dict(held)
    numbers: list[int | None] = []
    for name in names:
        numbers.append(left[name] if name == "" or held[name] > 1 else None)
        left[name] -= 1
    return numbers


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


UNLISTED_KEYS_SQL = (
    "SELECT d.id::text FROM hub.device d WHERE d.state <> 'removed' AND NOT (d.id = ANY(%(hidden)s::uuid[]))"
    " AND NOT (d.id = ANY(%(listed)s::uuid[])) AND d.id > %(after)s::uuid ORDER BY d.id LIMIT %(limit)s"
)
"""One page of the keys of the devices an answer that cut its device list does not list (`unlisted_states`): not
removed, not a central executor's host of `hidden`, not one of the `listed`, by the primary key after `after`."""
NO_KEY = "00000000-0000-0000-0000-000000000000"
"""The key before every device key (`UNLISTED_KEYS_SQL`'s first page)."""


def unlisted_states(
    connection: Connection, now: datetime, online_seconds: int, hidden: list[str], listed: list[str]
) -> tuple[dict[str, int], int, int]:
    """`summary.states` of the devices an answer that cut its device list does not list (`_summary`, FLEET-STATE), by
    the same classification as the listed ones: their device rows from the data the hub stores (`device_rows`: the
    capacity, the runner version, the device state, the pause, the presence and the newest sample; never the start
    failures, which are no reason of a state), read page by page of at most `DEVICES_MAX` keys and each page in the
    parts of `device_rows`, so every statement stays as bounded as the device read of the answer. Each device counts
    in exactly one state, so with the listed devices' states the four add up to `summary.devices`. Read from the same
    rows, the second value counts the devices the hub flags as low on capacity (`summary.capacity_low`,
    `fleet_state.capacity_low_of`), the third those usable by their state (`summary.usable`,
    `fleet_state.usable_of`)."""
    found = dict.fromkeys(fleet_state.STATES, 0)
    low = usable = 0
    after = NO_KEY
    while True:
        keys = [
            row[0]
            for row in connection.execute(
                UNLISTED_KEYS_SQL, {"hidden": hidden, "listed": listed, "after": after, "limit": DEVICES_MAX}
            ).fetchall()
        ]
        rows = device_rows(connection, now, online_seconds, keys)
        for name, value in fleet_state.counts_of(rows).items():
            found[name] += value
        low += fleet_state.capacity_low_of(rows)
        usable += fleet_state.usable_of(rows)
        if len(keys) < DEVICES_MAX:
            return found, low, usable
        after = keys[-1]


def _summary(
    connection: Connection,
    now: datetime,
    online_seconds: int,
    hidden: list[str] | None = None,
    listed: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """`summary` (module docstring): counted over the whole platform, before any cap, without the central executors'
    hosts `hidden` (`central_hosts`, read here when the caller has not); `summary.states` of the `listed` device rows
    from their own `status`, of every other device by the same classification (`unlisted_states`)."""
    hidden = central_hosts(connection) if hidden is None else hidden
    listed = [] if listed is None else listed
    found = connection.execute(
        "SELECT count(*), count(*) FILTER (WHERE p.disconnected_at IS NULL AND p.last_heartbeat_at > %s),"
        " count(*) FILTER (WHERE d.placement_paused_at IS NOT NULL)"
        " FROM hub.device d"
        " LEFT JOIN hub.device_presence p ON p.device_id = d.id"
        " WHERE d.state <> 'removed' AND NOT (d.id = ANY(%s::uuid[]))",
        (online_after(now, online_seconds), hidden),
    ).fetchone()
    unlisted, unlisted_low, unlisted_usable = unlisted_states(
        connection, now, online_seconds, hidden, [device["device_id"] for device in listed]
    )
    counted_listed = fleet_state.counts_of(listed)
    states = {name: counted_listed[name] + unlisted[name] for name in counted_listed}
    low = fleet_state.capacity_low_of(listed) + unlisted_low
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
        "states": states,
        # FLEET-SUMMARY-TOTALS: the devices the hub flags as low on capacity, whatever their state
        "capacity_low": low,
        # FLEET-FREE-CAPACITY: the devices usable by their state
        "usable": fleet_state.usable_of(listed) + unlisted_usable,
        "vms": int(counted[0]),
        "memory_alarms": int(counted[1]),
        "active_vms": int(counted[2]),
        "active_sessions": int(counted[3]),
        # ADR-1836: the test VMs of the inventory (`vms` counts each once) and those active now, apart from
        # `active_vms`, which counts the agent and ordinary work VMs only
        "test_vms": {"ci": int(counted[4]), "test_run": int(counted[5])},
        # FLEET-SUMMARY-TOTALS: the test VMs of both kinds together, so no client adds them up
        "test_vms_total": int(counted[4]) + int(counted[5]),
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
        # FLEET-STATE: each device in exactly one state, so the four add up to `devices`
        "states": fleet_state.counts_of(devices),
        "capacity_low": fleet_state.capacity_low_of(devices),
        "usable": fleet_state.usable_of(devices),
        "vms": len(vms),
        "memory_alarms": memory_alarmed(vms),
        "active_vms": sum(device["active"]["vms"] for device in devices),
        "active_sessions": sum(device["active"]["sessions"] for device in devices),
        "test_vms": tests,
        "test_vms_total": sum(tests.values()),
        "active_test_vms": active_tests,
        "groups": groups,
    }


SPLIT_SUMS = {"vms": "cpu_vms_cores", "platform": "cpu_platform_cores", "rest": "cpu_rest_cores"}
"""The parts of `cpu_split` and the name of each one's sum in `hardware_total`."""


def hardware_total(devices: Iterable[dict[str, Any]]) -> dict[str, int | float | None]:
    """`hardware_total` (module docstring) over the listed `devices`, each with its `capacity` object: a figure counts
    only when the device reported it above zero (`Capacity.of` makes a malformed one 0); the disk only of a device
    with `disk_free_bytes` (then its `latest` carries the positive `disk_limit_bytes`) that is `online` and whose newest
    sample is not `stale`, so an old report is never summed as current and the count shows what is left out; the parts
    of `cpu_split` by the same rule, each rounded to `CORE_DECIMALS`; the ready warm pool VMs (`capacity.pool_ready`) by
    the same rule, since a device's capacity is the one of its last heartbeat and an offline device or a stale one keeps
    none ready now."""
    listed = list(devices)

    def reported(key: str) -> list[int]:
        return [value for device in listed if (value := int(device["capacity"].get(key) or 0)) > 0]

    cpus, memory = reported("cpus"), reported("memory_total_mib")
    # the disk of the online devices with a fresh free space (`disk_free`): one pass over the values they already carry
    disk_total = disk_free_sum = disk_devices = 0
    for device in listed:
        if (free := device.get("disk_free_bytes")) is not None and device["online"] and not device["stale"]:
            latest = view(device["latest"])
            assert latest is not None  # `disk_free_bytes` is set only from a sample
            disk_total += int(latest["disk_limit_bytes"])
            disk_free_sum += free
            disk_devices += 1
    splits = [
        split
        for device in listed
        if (split := device.get("cpu_split")) is not None and device["online"] and not device["stale"]
    ]
    return {
        "devices": len(listed),
        "cpus": sum(cpus) if cpus else None,
        "cpus_devices": len(cpus),
        "memory_total_mib": sum(memory) if memory else None,
        "memory_devices": len(memory),
        # the warm reserve: the ready pool VMs the online devices with a fresh newest sample report
        # (`capacity.pool_ready`; a device without the figure, an offline one and a stale one add nothing)
        "pool_ready": sum(
            ready
            for device in listed
            if (ready := int(device["capacity"].get("pool_ready") or 0)) > 0
            and device["online"]
            and not device["stale"]
        ),
        "disk_total_bytes": disk_total if disk_devices else None,
        "disk_free_bytes": disk_free_sum if disk_devices else None,
        "disk_devices": disk_devices,
        **{
            name: round(sum(split[part] for split in splits), CORE_DECIMALS) if splits else None
            for part, name in SPLIT_SUMS.items()
        },
        "cpu_split_devices": len(splits),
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
    agent, agent_cut = agent_vms(connection, devices)
    work, work_cut = work_vms(connection, devices, now)
    return [*agent, *work], agent_cut or work_cut


def of_devices(column: str, devices: list[str] | None, hidden: list[str] | None = None) -> tuple[str, list[Any]]:
    """SQL and parameters: the device `column` is one of `devices`, or, for None, one of the devices `_devices` lists
    (not removed, not a central executor's host of `hidden`, newest enrolment first, at most `DEVICES_MAX`), so a VM
    read need not wait for the device read (`agent_hub.platform.routes`); `assemble` keeps only the VMs of the devices
    the answer lists."""
    if devices is not None:
        return f"{column} = ANY(%s::uuid[])", [devices]
    return (
        f"{column} IN (SELECT x.id FROM hub.device x WHERE x.state <> 'removed' AND NOT (x.id = ANY(%s::uuid[]))"
        f" ORDER BY x.enrolled_at DESC, x.id DESC LIMIT {int(DEVICES_MAX)})",
        [hidden or []],
    )


AGENT_DETAILS_SQL = (
    "SELECT v.id, v.device_id::text, v.wg_id::text, w.org_id::text, v.state, v.cpus, v.memory_mib, v.disk_gib,"
    f" {SESSIONS_SQL.format(vm='v.id')}, CASE WHEN v.state = '{held.STOPPED}' THEN v.upgrade->'holds' END"
    " FROM unnest(%s::text[]) WITH ORDINALITY AS k(id, n) JOIN hub.vm v ON v.id = k.id"
    " LEFT JOIN hub.wg w ON w.id = v.wg_id"
    " WHERE v.state <> 'deleted' ORDER BY k.n"
)
"""The columns and the count of occupying sessions of the workgroup and pool VMs of the keys `%s`, in their order, each
VM by its primary key: one part of `agent_details`. Last, of a stopped VM alone, what holds it on its golden."""
HOLDS = "holds"
"""The key under which `agent_vms` gives `assemble` the holds of a stopped VM; it leaves the VM before the answer."""


def agent_details(connection: Connection, keys: list[str]) -> list[tuple[Any, ...]]:
    """The rows of `AGENT_DETAILS_SQL` of the VMs `keys`, in their order, in statements of at most `SAMPLES_BATCH` VMs
    each. All 750 VMs of the fleet's timing estate in one statement took up to 107.0 ms at the hub (run
    `tr-163051f84d93`, task 01a2a672) although the database ran it in about 1.3 ms: the hub's figure of a statement
    grows with the rows it waits for while other threads of its process run, so each part returns few of them, as the
    samples' parts do."""
    found: list[tuple[Any, ...]] = []
    for start in range(0, len(keys), SAMPLES_BATCH):
        found.extend(connection.execute(AGENT_DETAILS_SQL, (keys[start : start + SAMPLES_BATCH],)).fetchall())
    return found


def agent_vms(
    connection: Connection, devices: list[str] | None, hidden: list[str] | None = None
) -> tuple[list[dict[str, Any]], bool]:
    """The workgroup and pool VMs of `devices` (`of_devices`, with the hosts `hidden` left out) with their newest
    samples (`_vms`), and whether the read was cut: the keys of the VMs in one statement, then each VM's columns and
    occupying sessions by those keys in parts (`agent_details`) and their newest samples by the same keys in parts
    (`newest_samples`), as `work_vms` reads the work VMs."""
    found: list[dict[str, Any]] = []
    listed, params = of_devices("v.device_id", devices, hidden)
    keys = [
        str(row[0])
        for row in connection.execute(
            "SELECT v.id FROM hub.vm v JOIN hub.device d ON d.id = v.device_id"
            f" WHERE v.state <> 'deleted' AND {listed}"
            " ORDER BY d.enrolled_at DESC, d.id DESC, (v.wg_id IS NULL), v.id LIMIT %s",
            (*params, VMS_MAX + 1),
        ).fetchall()
    ]
    cut = len(keys) > VMS_MAX
    rows = agent_details(connection, keys[:VMS_MAX])
    samples = newest_samples(connection, "vm", [row[0] for row in rows])
    for row in rows:
        vm_id, device, wg, org, state, cpus, memory_mib, disk_gib, sessions = row[:9]
        pool = wg is None
        found.append(
            {
                "vm_id": vm_id,
                "device_id": device,
                "kind": "pool" if pool else "agent",
                "state": state,
                "size": _size(cpus, memory_mib * MIB, disk_gib * GIB),
                "org_id": None if pool else org,
                "wg_id": None if pool else wg,
                "sessions": int(sessions),
                "session_id": None,
                "task_id": None,
                "assignment": None,
                "latest": sample_of(samples.get(vm_id, NO_SAMPLE)),
                **({HOLDS: row[9]} if row[9] else {}),
            }
        )
    return found, cut


def work_details_sql() -> str:
    """The session's org, workgroup and task, the kind (`kind_sql`), the size and, with the sample before it (`prev`),
    the newest sample of each work VM of the keys `%s` (its ID, its session and the time of its newest sample as
    `hub.metric_latest` names them): the session and the sample each by its primary key, no row for a work VM whose
    session or newest sample is gone."""
    return (
        f"SELECT k.id, s.org_id::text, s.wg_id::text, s.task_id::text, {kind_sql('k.id', 'k.session')},"
        f" m.cpus, m.mem_limit_bytes, m.disk_limit_bytes, {sample_select('m')}"
        " FROM unnest(%s::text[], %s::uuid[], %s::timestamptz[]) AS k(id, session, ts)"
        " JOIN hub.session s ON s.id = k.session"
        " JOIN hub.metric_sample m ON m.entity_kind = 'workvm' AND m.entity_id = k.id AND m.ts = k.ts"
        + PREVIOUS.format(kind="m.entity_kind", id="m.entity_id", ts="m.ts")
        + written("m")
    )


def work_details(connection: Connection, keys: list[tuple[str, str, datetime]]) -> dict[str, tuple[Any, ...]]:
    """The columns of `work_details_sql` after the ID of each work VM of `keys` (ID, session, time of its newest
    sample), by its ID, in statements of at most `SAMPLES_BATCH` work VMs each."""
    found: dict[str, tuple[Any, ...]] = {}
    sql = work_details_sql()
    for start in range(0, len(keys), SAMPLES_BATCH):
        part = keys[start : start + SAMPLES_BATCH]
        rows = connection.execute(sql, [[key[index] for key in part] for index in range(3)]).fetchall()
        found.update((row[0], tuple(row[1:])) for row in rows)
    return found


def work_vms(
    connection: Connection, devices: list[str] | None, now: datetime, hidden: list[str] | None = None
) -> tuple[list[dict[str, Any]], bool]:
    """The work, CI and test VMs of `devices` (`of_devices`, with the hosts `hidden` left out) with their newest
    samples (`_vms`), their sessions' tasks and their assignments, and whether the read was cut. The keys of the work
    VMs in one statement, from the newest samples `hub.metric_latest` keeps, then each VM's session, kind and newest
    sample by those keys in parts (`work_details`); a work VM whose session or newest sample is gone is not listed. Then
    the listed VMs' assignments (`assignments`, by their keys) and the pull requests of their CI checks (`pull_names`,
    once per distinct org and head), never a probe per VM."""
    found: list[dict[str, Any]] = []
    listed, params = of_devices("w.device_id", devices, hidden)
    # a VM whose newest sample says it ended is listed no more
    keys = connection.execute(
        "SELECT w.entity_id, w.device_id::text, w.session_id::text, w.state, w.ts"
        f" FROM {RECENT_WORKVMS} w JOIN hub.device d ON d.id = w.device_id"
        f" WHERE {listed} AND w.state <> %s AND w.session_id IS NOT NULL"
        " ORDER BY d.enrolled_at DESC, d.id DESC, w.entity_id LIMIT %s",
        (now - SESSION_GRACE, *params, ENDED, VMS_MAX + 1),
    ).fetchall()
    cut = len(keys) > VMS_MAX
    keys = keys[:VMS_MAX]
    # the kind of a work VM (`kind_sql`): `ci` for a CI VM, `ci` or `test_run` when `hub.test_vm` names it with its
    # session (ADR-1836, by its key: a later work VM of another session that drew the same random ID stays `work`),
    # else `work`
    details = work_details(connection, [(row[0], row[2], row[4]) for row in keys])
    # the columns in the order below: key, device, session, org, workgroup, state, the size, kind, task, time, sample
    work = [
        (*row[:3], *detail[:2], row[3], *detail[4:7], detail[3], detail[2], row[4], *detail[7:])
        for row in keys
        if (detail := details.get(row[0])) is not None
    ]
    reported = assignments(connection, [(row[0], row[2]) for row in work])
    for row in work:
        vm_id, device, session, org, wg, state, cpus, memory, disk, kind, task, sampled = row[:12]
        given = reported.get((vm_id, session), NO_ASSIGNMENT)
        assignment = assignment_json(state, sampled, given, now)
        found.append(
            {
                "vm_id": vm_id,
                "device_id": device,
                "kind": kind,
                "state": state,
                "size": _size(cpus, memory, disk),
                "org_id": org,
                "wg_id": wg,
                "sessions": None,
                "session_id": session,
                "task_id": task,
                "assignment": assignment,
                "latest": sample_of(row[12:]),
                # the head and pull request of a fresh check, only for the readers of the org (`ci_pulls`)
                **({} if assignment["ci"] is None else {PULL: pull_of(org, vm_id, session, given)}),
            }
        )
    # the repository and number of each listed check's head, once per distinct org and head on this side's own
    # connection (`pull_names`)
    named = iter(pull_names(connection, [vm[PULL] for vm in found if PULL in vm]))
    for vm in found:
        if PULL in vm:
            vm[PULL] = next(named)
    return found, cut


PULL = "_pull"
"""The key under which `_vms` keeps the org's own part of a CI VM's check until `overview` takes it out (`ci_pulls`)."""


def pull_of(org: str, vm_id: str, session: str, given: list[Any]) -> dict[str, Any]:
    """The org's own part of the check of a CI VM (`ci_pulls`): the VM and session it belongs to (a random VM ID may
    repeat, so the pair, as `hub.workvm_assignment` keys it), its head commit; the repository and number of the open
    pull request with that head come from `pull_names` (null while the hub keeps none)."""
    head = given[6]
    return {"org_id": org, "vm_id": vm_id, "session_id": session, "sha": head, "repo": None, "number": None}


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
    return [{key: pull[key] for key in CI_PULL_KEYS} for pull in pulls if pull["org_id"] in mine]


CI_PULL_KEYS = ("vm_id", "session_id", "sha", "repo", "number")
"""The fields of a `ci_pulls` entry (`ci_pulls_for`)."""


def ci_pull_parts(pulls: Iterable[dict[str, Any]]) -> list[tuple[str, bytes]]:
    """The entries of `ci_pulls` of every org, each encoded once by the build as the answer writes it, with its org: a
    reader's `ci_pulls` are those of its orgs (`agent_hub.platform.fleet_pages.Index.pulls`), the same as
    `ci_pulls_for` encoded, without encoding an entry per request."""
    return [
        (
            str(pull["org_id"]),
            json.dumps(
                {key: pull[key] for key in CI_PULL_KEYS}, ensure_ascii=False, allow_nan=False, separators=(",", ":")
            ).encode(),
        )
        for pull in pulls
    ]


Marks = dict[str, tuple[str, dict[str, Any] | None, str | None]]
"""Per device ID what the database holds of the fields an operator's change through the hub sets: its `state`
(`removed` after a retirement, `agent_hub.platform.retire`), its `pause` (`pause_json`: `agent_hub.platform.pause`, also
a release's) and its `vm_class` (`agent_hub.platform.vm_class`). The decisions of the devices (ADR-820) are no field of
the answer. The hub reads those of the devices alone that changed since the build
(`agent_hub.platform.fleet_store.CHANGED_SQL`)."""
MARK_COLUMNS = (
    "d.id::text, d.state, d.placement_paused_at, d.placement_paused_by, d.placement_pause_reason,"
    f" d.placement_paused_release, {vm_size.class_sql('d')}"
)
"""The columns of a device row `d` its `Marks` come from (`marks_of`)."""
MARK_SQL = (
    "jsonb_build_array(d.state, d.placement_paused_at, d.placement_paused_by, d.placement_pause_reason,"
    f" d.placement_paused_release, {vm_size.class_sql('d')})"
)
"""The columns of `MARK_COLUMNS` of a device row `d` as the database writes them, one JSON array: the database compares
what a device holds now with what it held in the build of an answer (`RAW_MARKS_SQL`) after a change
(`agent_hub.platform.fleet_store.CHANGED_SQL`), so the hub decodes the `Marks` of the changed devices alone."""
RAW_MARKS_SQL = (
    f"SELECT coalesce(jsonb_object_agg(d.id::text, {MARK_SQL}), '{{}}')::text FROM hub.device d"
    " WHERE d.id = ANY(%s::uuid[])"
)
"""`MARK_SQL` of each listed device by its ID (by the primary key, in the build's snapshot); a device without a row is
not named, so its absence counts as a change."""


def raw_marks(connection: Connection, devices: Iterable[dict[str, Any]]) -> str:
    """`RAW_MARKS_SQL` of the listed `devices` of an answer, as JSON text, read in the snapshot the answer was built
    in (stored with the answer, `agent_hub.platform.fleet_store`)."""
    row = connection.execute(RAW_MARKS_SQL, ([device["device_id"] for device in devices],)).fetchone()
    return "{}" if row is None else str(row[0])


def marks_of(rows: Iterable[tuple[Any, ...]]) -> Marks:
    """The `Marks` of the device rows of `MARK_COLUMNS`."""
    return {row[0]: (row[1], pause_json(row[2], row[3], row[4], row[5]), row[6]) for row in rows}


def _less(total: dict[str, Any], part: dict[str, Any]) -> dict[str, Any]:
    """`total` less `part`, figure by figure (their nested counts as well); a figure without a value keeps none, and one
    in cores keeps its `CORE_DECIMALS` and is never below 0, nor the `-0.0` the noise of a subtraction rounds to."""
    left: dict[str, Any] = {}
    for key, value in total.items():
        if isinstance(value, dict):
            left[key] = _less(value, part[key])
        else:
            rest = None if value is None else value - (part[key] or 0)
            left[key] = max(0.0, round(rest, CORE_DECIMALS)) if isinstance(rest, float) else rest
    return left


_COUNTED_BY = {
    "cpus": "cpus_devices",
    "memory_total_mib": "memory_devices",
    "disk_total_bytes": "disk_devices",
    "disk_free_bytes": "disk_devices",
    **dict.fromkeys(SPLIT_SUMS.values(), "cpu_split_devices"),
}
"""The sums of `hardware_total` that are null while no device counts in them, and the number of those devices."""


def figures_after(
    figures: dict[str, Any],
    devices: list[dict[str, Any]],
    vms: list[dict[str, Any]],
    changed: list[tuple[dict[str, Any], dict[str, Any]]],
) -> dict[str, Any]:
    """`summary`, `hardware_total` and `work_state` of an answer after an operator's changes: `figures` as the build
    counted them, less those of the `devices` and `vms` that left it (a retired device leaves with its VMs), and with
    each `changed` device (its row before and now) counted as it stands now. Each figure is a sum over devices or VMs,
    so what is left is what the lists count then (`summary_of`, `hardware_total`, `work_state_of`); a changed `Marks`
    moves only the `summary`: its `paused`, its `states` and its `usable`. The hub counts this when the change is made
    and stores it (`agent_hub.platform.fleet_store.lay`), never in a request that reads the answer (KONZEPT E-101)."""
    before = [*devices, *(row for row, _ in changed)]
    now = [row for _, row in changed]
    summary = _less(figures["summary"], _less(summary_of(before, vms), summary_of(now, [])))
    hardware = _less(figures["hardware_total"], hardware_total(devices))
    for name, count in _COUNTED_BY.items():
        hardware[name] = hardware[name] if hardware[count] else None
    return {
        "summary": summary,
        "hardware_total": hardware,
        "work_state": _less(figures["work_state"], work_state_of(devices, vms)),
    }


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


def _with_samples(vms: list[dict[str, Any]], now: datetime) -> list[dict[str, Any]]:
    """Each VM with its newest sample (`latest`, read with the VM by `_vms`), `stale` and `broken`, the fields in the
    order of the answer."""
    out = []
    for listed in vms:
        vm = dict(listed)
        sample = vm.pop("latest")
        values = view(sample)
        broken = vm["kind"] not in WORKVM_KINDS and values is not None and values["state"] == BROKEN
        out.append(
            {
                **vm,
                "broken": broken,
                "latest": sample,
                "stale": is_stale(values, now),
                "memory_share": memory_share(vm, values),
            }
        )
    return out


def named_orgs(ids: Iterable[str | None]) -> list[str]:
    """The distinct orgs of `ids` in their first order (`ids` in the answer's order)."""
    return list(dict.fromkeys(org for org in ids if org is not None))


def org_rows(connection: Connection, ids: Iterable[str | None]) -> dict[str, dict[str, Any] | None]:
    """The org of each of the first `ORGS_MAX` distinct orgs `ids` name (`named_orgs`), by ID; None for an ID the
    database holds no org of. One bounded statement, read beside the devices or VMs that name them."""
    asked = named_orgs(ids)[:ORGS_MAX]
    found: dict[str, dict[str, Any] | None] = dict.fromkeys(asked)
    if asked:
        for org, private, owner in connection.execute(
            "SELECT id::text, private, created_by::text FROM hub.org WHERE id = ANY(%s::uuid[])", (asked,)
        ):
            found[org] = {"org_id": org, "private": bool(private), "owner_id": owner if private else None}
    return found


def _orgs(connection: Connection, ids: Iterable[str | None]) -> tuple[list[dict[str, Any]], bool]:
    """The orgs named by `ids` (at most `ORGS_MAX`, ascending), and whether they were cut.

    `ids` come in the answer's order: a cut keeps the orgs of the devices and VMs listed first."""
    named = named_orgs(ids)
    return orgs_of(named, org_rows(connection, named))


def orgs_of(named: list[str], rows: dict[str, dict[str, Any] | None]) -> tuple[list[dict[str, Any]], bool]:
    """The answer's `orgs` from the orgs `rows` holds for the first `ORGS_MAX` of `named`, ascending by ID (the
    order of the database's `uuid`, which is the order of their text), and whether `named` was cut."""
    found = [row for org in sorted(named[:ORGS_MAX]) if (row := rows[org]) is not None]
    return found, len(named) > ORGS_MAX


def device_refs(devices: list[dict[str, Any]]) -> list[str | None]:
    """The orgs the listed devices name themselves, in the answer's order (owner, then memberships)."""
    return [org for device in devices for org in (device["owner_org"], *device["org_ids"])]


QUEUE_KINDS = ("session", "work", "ci")
"""The kinds of a device's VM start queue (VM-QUEUE, `hub.device_vm_queue`)."""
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
    """The answer of `GET /v1/platform/fleet` (module docstring), the same for every platform admin, with the orgs'
    own parts of the CI checks under `CI_PULLS` (`ci_pulls_for`). The hub builds it outside the request and stores it
    (`agent_hub.platform.fleet_store`); the route reads the stored answer and checks the right there. `work_cap`: the
    hub's cap of the ordinary work VMs now (`agent_hub.sessions.work_cap.work_max_cpus`), null while it is off."""
    hidden = central_hosts(connection)  # never in the list or a total (module docstring, "Runner devices only")
    devices, devices_cut = _devices(connection, now, online_seconds, hidden)
    ids = [device["device_id"] for device in devices]
    found, vms_cut = _vms(connection, ids, now)
    answer = assemble(
        lambda work: work(connection),
        now,
        online_seconds,
        listed_devices=(devices, devices_cut),
        listed_vms=(found, vms_cut),
        waits=starts.waiting(connection, ids, now),
        queues=vm_queues(connection, ids, now),
        orgs=org_rows(connection, [*device_refs(devices), *(vm["org_id"] for vm in found)]),
        hidden=hidden,
        work_cap=work_cap,
    )
    return {**answer, "free": fleet_series.newest_free(connection, now)}


def devices_of(
    connection: Connection, now: datetime, online_seconds: int, hidden: list[str]
) -> tuple[list[dict[str, Any]], bool]:
    """The listed devices with their newest samples and whether the list was cut (`overview`), without the central
    executors' hosts `hidden` (`central_hosts`)."""
    return _devices(connection, now, online_seconds, hidden)


def assemble(
    read: Callable[[Callable[[Connection], Any]], Any],
    now: datetime,
    online_seconds: int,
    *,
    listed_devices: tuple[list[dict[str, Any]], bool],
    listed_vms: tuple[list[dict[str, Any]], bool],
    waits: dict[str, dict[str, Any]],
    queues: dict[str, dict[str, Any]],
    orgs: dict[str, dict[str, Any] | None],
    hidden: list[str],
    work_cap: int | None = None,
) -> dict[str, Any]:
    """The answer (`overview`) from the listed devices and their VMs with samples (`_vms`, or `agent_vms` and
    `work_vms` together), the devices' waiting work starts (`starts.waiting`) and the orgs the reads named
    (`org_rows`), read beside them. `read` runs a read on a connection, only where the answer needs one more: the
    summary of a cut list (`_summary`, without the central executors' hosts `hidden`), and an org of the answer's
    first `ORGS_MAX` the reads did not ask for (a read names its orgs in its own order, which may put one beyond its
    cap). A VM of a device the answer does not list is left out: a VM read that did not wait for the device read
    (`of_devices`) may name a device enrolled or removed between the two statements, and a central executor's host is
    never listed."""
    devices, devices_cut = listed_devices
    order = {device["device_id"]: index for index, device in enumerate(devices)}
    found = [vm for vm in listed_vms[0] if vm["device_id"] in order]
    vms_cut = listed_vms[1]
    listed = sorted(found, key=lambda vm: (order[vm["device_id"]], KIND_ORDER[vm["kind"]], vm["vm_id"]))
    vms = [{**vm, "group": group_of(vm)} for vm in _with_samples(listed[:VMS_MAX], now)]
    # the org's own part of each listed CI check leaves the shared answer: the route gives each reader its own orgs'
    # (named by the work side once per distinct org and head, `pull_names`)
    pulls = [vm.pop(PULL) for vm in vms if PULL in vm]
    stopped: dict[str, list[held.Held]] = {device["device_id"]: [] for device in devices}
    for vm in vms:
        if HOLDS in vm:
            measured = view(vm["latest"])
            size = None if measured is None else measured["disk_used_bytes"]
            stopped[vm["device_id"]].append((vm.pop(HOLDS), size))
    images = shared_images(vms)
    named_by: dict[str, list[str | None]] = {device["device_id"]: [] for device in devices}
    counts = {device["device_id"]: dict.fromkeys(GROUPS, 0) for device in devices}
    mine: dict[str, list[dict[str, Any]]] = {device["device_id"]: [] for device in devices}
    for vm in vms:
        named_by[vm["device_id"]].append(vm["org_id"])
        counts[vm["device_id"]][vm["group"]] += 1
        mine[vm["device_id"]].append(vm)
    devices = [
        {
            **{key: value for key, value in device.items() if key != BUILDS},
            "group_counts": counts[device["device_id"]],
            "active": active_of(mine[device["device_id"]]),
            "work_starts": waits.get(device["device_id"]),
            "vm_queue": queues.get(device["device_id"]),
            "storage_notice": held.notice(
                device["capacity"], device["vm_class"], stopped[device["device_id"]], now, builds=device[BUILDS]
            ),
            "name_number": number,
        }
        for device, number in zip(devices, name_numbers(devices), strict=True)
    ]
    named = named_orgs(
        org for device in devices for org in (device["owner_org"], *device["org_ids"], *named_by[device["device_id"]])
    )
    missing = [org for org in named[:ORGS_MAX] if org not in orgs]
    rows = {**orgs, **read(lambda connection: org_rows(connection, missing))} if missing else orgs
    answer_orgs, orgs_cut = orgs_of(named, rows)
    vms_cut = vms_cut or len(listed) > VMS_MAX
    # the lists hold the whole platform unless one was cut: then the database counts what they leave out
    if devices_cut or vms_cut:
        summary = read(lambda connection: _summary(connection, now, online_seconds, hidden, devices))
    else:
        summary = summary_of(devices, vms)
    return {
        "devices": devices,
        "vms": vms,
        "orgs": answer_orgs,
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
