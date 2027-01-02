"""Outbox item `metrics` (03-api.md section 6.1, 02-data-model.md section 2.8): raw `metric_sample` rows.

Every sample must describe the device itself, one of its VMs (`vm` row of the device) or a session running on it
(`device:session`); a foreign entity is `403 forbidden`, an unknown VM or session `404 not_found`, and one bad sample
refuses the whole item. A work VM sample (KOR-29) names the session the work VM belongs to (`session_id`), which must
run on the device (`device:session`) or lie in a workgroup the device is assigned to and have registered a
pull-request link (`session_of_workvm`: a CI VM of a pull request another device's session created, spec 16
section 18.6). Every work VM sample is checked with its own session, also when an earlier sample of the same work VM in
the item named another one. A work VM stays with the device and session of its newest stored sample, or, while it has
none, of its first sample in the item (body order); a sample of it that names another session, or whose newest stored
sample has another device, is dropped - never stored under another session (a device cannot write into the series of
a foreign work VM, and an ID that two devices happen to draw - 32 random bits per device - costs only the samples of
that work VM, never the whole item). Two pushes that report the first samples of the same work VM at the same time do
not both win: the second one ends before the item that names it while the first one holds its lock
(`agent_hub.outbox.process.claim_workvms`), and on its next push reads the first one's samples and drops its own; the
upsert of the newest row stays the claim behind that lock (`LATEST`), so a push that read the row before another
push changed it drops that work VM's samples, newest row and test VM row. A work VM the push did not lock, because
its newest row was recent when the push began, and that the item then finds without a stored sample that settles its
owner (the rollup pruned it meanwhile) is locked by the item itself before its first write, without waiting (`hold`).
While another push holds it, the push ends before the item (`WorkvmHeld`): whether that push stores a sample of the
work VM shows only at its commit, so nothing of the item is acknowledged before, and the runner's next push reads what
was committed. Behind the lock the item reads the owner of such a work VM again and decides by that read: what it read
before the lock may be older than the commit of the push that held the lock last.
A sample whose key (`entity_kind`, `entity_id`, `ts`) is already stored is ignored (the same sample reported twice).
The optional `cpus` of a VM or work VM sample (the configured vCPUs) is stored with it for the platform overview
(`agent_hub.platform.fleet`), and so is the optional memory inside the VM with its light (`MEMORY_COLUMNS`,
08-monitoring.md section 1.1). The CPU health of a VM or work VM (CPU-HEALTH) is stored as it came; a sample of an
older runner has none (NULL). The split of a device's CPU between its VMs and the runner's own processes
(`cpu_vm_ratio`, `cpu_platform_ratio`, HOST-CPU-SPLIT) is stored with its raw sample alone: only the platform overview
reads it, from the newest sample, so neither `hub.metric_latest` nor a rollup carries it. Every float bound for a
`real` column is rounded to 6 decimals first (`bodies.REAL_SAMPLE_FIELDS`), so a forged tiny value is stored as 0.0. The
`free_vm_slots` of an older runner's device sample is accepted and dropped (contracts/changes/VM-SLOTS.md); its column
keeps what was stored before.
Rollups and pruning belong to the monitoring area (HUB-16).

The optional `purpose` of a work VM sample (ADR-1836: `work`, `test_run` or `ci`, by the scope the runner's own
executors set) is not stored with the sample: a work VM of the purpose `test_run` or `ci` gets one row in `hub.test_vm`
(`test_vms`), written once by its VM ID and session, which the platform overview and the hourly capacity read.

The hub keeps the key, device, session and state of the newest sample of every entity in `hub.metric_latest` (`LATEST`,
migration `20261219175412_metric_latest`), in the transaction of the samples: the platform overview finds the work VMs
sampled within its window by that table instead of every raw sample of the window (rule E-87). It keeps the figures
the density order of the device state reads with them (`LATEST_VALUES`, migration
`20261223013000_metric_latest_values`), so that request reads no raw sample (V1).

The VM start queue of a device sample (`vm_queue`, VM-QUEUE) is not a series: the hub keeps the newest one per device
in `hub.device_vm_queue` (the item's newest device sample with a queue; an older sample never replaces a newer row).
Its time `ts` moves with every newer sample (the readers judge freshness by it), but the stored `entries` stay as they
are when the newer sample reports the same requests in the same order and each `since` less than `SINCE_JITTER` from
the stored one (`steady_entries`): a runner before task 01a2699c derived `since` anew at every sample from two clocks,
a few milliseconds off each time, and every such sample kept a new version of the whole queue in `hub.row_history`.

When the newest sample of the device itself says for the first time that the device is not reachable, or that it is
again, the signal `device.reachable` (`REACHABLE`) announces it after the commit (`turned`): the state of the device
follows from that sample (`agent_hub.platform.fleet_state`), and the operations page shows it at once (ADR-4753).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import partial
from typing import Any
from uuid import UUID

from psycopg import Cursor
from psycopg.types.json import Jsonb

from agent_hub import signals
from agent_hub.capacity.room import _readable_time
from agent_hub.errors import HubError
from agent_hub.monitoring.read import DISK_COLUMNS, MEMORY_COLUMNS
from agent_hub.monitoring.rollup import RAW_RETENTION
from agent_hub.outbox.base import CLAIM, ItemContext, WorkvmHeld, moment, on_device
from agent_hub.outbox.bodies import MetricSample, MetricsBody

COLUMNS = (
    "cpu_ratio",
    "mem_used_bytes",
    "mem_limit_bytes",
    "disk_used_bytes",
    "disk_limit_bytes",
    "net_rx_bytes",
    "net_tx_bytes",
    "uptime_seconds",
    "reachable",
    "state",
    "free_mem_bytes",
    "cpus",
    *MEMORY_COLUMNS,
    "cpu_busy_ratio",
    "cpu_job_busy_ratio",
    "cpu_psi_some_avg10",
    "cpu_psi_some_total_usec",
    "load1",
    "cpu_probe",
    *DISK_COLUMNS,
    "cpu_vm_ratio",
    "cpu_platform_ratio",
)

KEY_TYPES = ("text", "text", "timestamptz", "uuid", "uuid")
"""The types of `entity_kind`, `entity_id`, `ts`, `device_id` and `session_id` of `hub.metric_sample`."""
COLUMN_TYPES = {
    "cpu_ratio": "real",
    "mem_used_bytes": "bigint",
    "mem_limit_bytes": "bigint",
    "disk_used_bytes": "bigint",
    "disk_limit_bytes": "bigint",
    "net_rx_bytes": "bigint",
    "net_tx_bytes": "bigint",
    "uptime_seconds": "bigint",
    "reachable": "boolean",
    "state": "text",
    "free_mem_bytes": "bigint",
    "cpus": "smallint",
    "guest_mem_total_bytes": "bigint",
    "guest_mem_available_bytes": "bigint",
    "mem_reserve_bytes": "bigint",
    "swap_total_bytes": "bigint",
    "mem_psi_some_avg10": "real",
    "mem_psi_some_avg60": "real",
    "mem_psi_full_avg10": "real",
    "mem_psi_full_avg60": "real",
    "oom_kills": "bigint",
    "mem_state": "text",
    "mem_alarms": "text",
    "cpu_busy_ratio": "real",
    "cpu_job_busy_ratio": "real",
    "cpu_psi_some_avg10": "real",
    "cpu_psi_some_total_usec": "bigint",
    "load1": "real",
    "cpu_probe": "text",
    # DISK-SERIES (#1865, migration 20261219200000_disk_series): the two read statuses are text, the figures bigint
    **{name: "text" if name.endswith("_probe") else "bigint" for name in DISK_COLUMNS},
    # HOST-CPU-SPLIT (migration 20270102160500_host_cpu_split): device samples only
    "cpu_vm_ratio": "real",
    "cpu_platform_ratio": "real",
}
"""The column type of each of `COLUMNS` in `hub.metric_sample`, the type its array is cast to in `INSERT`; `mem_alarms`
(text[]) travels as its alarms joined by commas (`joined_alarms`), so a two-dimensional array is never needed."""
_KEYS = ("entity_kind", "entity_id", "ts", "device_id", "session_id")
_PICKED = ", ".join(
    [*_KEYS, *(f"string_to_array(u.{name}, ',')" if name == "mem_alarms" else f"u.{name}" for name in COLUMNS)]
)
INSERT = (
    f"INSERT INTO hub.metric_sample ({', '.join([*_KEYS, *COLUMNS])}) SELECT {_PICKED} FROM unnest("
    + ", ".join(f"%s::{kind}[]" for kind in [*KEY_TYPES, *(COLUMN_TYPES[name] for name in COLUMNS)])
    + f") WITH ORDINALITY AS u({', '.join([*_KEYS, *COLUMNS])}, n) ORDER BY n ON CONFLICT DO NOTHING"
)
"""Insert the kept samples of the item in one statement, one array per column, in body order (`ORDER BY n`): a sample
whose key is already stored, or repeats an earlier sample of the item, is ignored (`ON CONFLICT DO NOTHING`)."""
LATEST_VALUES = (
    "mem_used_bytes",
    "guest_mem_available_bytes",
    "mem_reserve_bytes",
    "load1",
    "mem_psi_some_avg60",
    "mem_psi_full_avg60",
)
"""The figures of the newest sample that `hub.metric_latest` keeps with its key (migration
`20261223013000_metric_latest_values`): what the density order of the device state reads
(`agent_hub.placement.density.STATEMENT`), so that request reads no raw sample (V1, rule E-87)."""
_LATEST_COLUMNS = ("entity_kind", "entity_id", "ts", "device_id", "session_id", "state", *LATEST_VALUES)
_LATEST_TYPES = (*KEY_TYPES, "text", *(COLUMN_TYPES[name] for name in LATEST_VALUES))
_NEWER = "CASE WHEN l.ts < EXCLUDED.ts THEN EXCLUDED.{0} ELSE l.{0} END"
LATEST = (
    f"INSERT INTO hub.metric_latest AS l ({', '.join(_LATEST_COLUMNS)})"
    f" SELECT {', '.join(f'u.{name}' for name in _LATEST_COLUMNS)} FROM unnest("
    + ", ".join(f"%(l{index})s::{kind}[]" for index, kind in enumerate(_LATEST_TYPES))
    + f") WITH ORDINALITY AS u({', '.join(_LATEST_COLUMNS)}, n) ORDER BY n"
    " ON CONFLICT (entity_kind, entity_id) DO UPDATE SET "
    + ", ".join(f"{name} = {_NEWER.format(name)}" for name in _LATEST_COLUMNS[2:])
    + " WHERE CASE WHEN l.entity_kind = 'workvm' AND l.entity_id IN (SELECT unnest(%(fresh)s::text[]))"
    " THEN (l.entity_id, l.xmin::text) IN (SELECT * FROM unnest(%(fresh)s::text[], %(seen)s::text[]))"
    " ELSE l.ts < EXCLUDED.ts END"
    " RETURNING l.entity_kind, l.entity_id"
)
"""Keep the newest sample of each entity of the item in `hub.metric_latest` (module docstring), one row per entity in
the order of its key (`ORDER BY n` over the sorted rows), with its figures `LATEST_VALUES`: an older sample, one
reported twice or one that arrives after a newer one changes nothing, neither the key nor a figure.

It is also the claim of every fresh work VM of the item (`fresh`: one without a stored sample, which the item keeps):
its row must still be the version `owners` read (`seen`: the row's `xmin`, NULL when there was none, which no row
equals). The version, not the values: a claim whose samples are not newer than a stored row keeps the row's values,
yet still writes a new version, so a second push loses also then. Both tests are uncorrelated subqueries over the
parameter arrays, so PostgreSQL hashes them once per statement instead of scanning the arrays for every conflicting
row. The push's lock of its work VMs (`agent_hub.outbox.process.claim_workvms`) keeps a second push from reaching
this statement while another one holds the work VM; behind it, a push that read the row before it changed finds the
row changed and gets the ID not back (`RETURNING`): its samples of that work VM are then dropped (`store`), as if it
had read the winner's samples. Row locks only, taken in key order."""


def joined_alarms(alarms: list[str] | None) -> str | None:
    """`mem_alarms` for `INSERT`: None stays NULL, `[]` becomes '' (`string_to_array` gives the empty array back), every
    alarm is a word of the contract without a comma (`MetricSample.mem_alarms`)."""
    return None if alarms is None else ",".join(alarms)


Seen = str | None
"""The version (`xmin`) of the `metric_latest` row of a fresh work VM as `owners` read it, None for no row."""


def store(
    cursor: Cursor[Any], rows: list[tuple[Any, ...]], latest: list[tuple[Any, ...]], fresh: dict[str, Seen]
) -> set[str]:
    """Store the item's kept samples: first the newest of each entity (`LATEST`, `latest` sorted by key), which claims
    the fresh work VMs (`fresh`), then the samples (`INSERT`, one array per column in row order) except those of a
    fresh work VM whose claim another push won; two statements whatever the number of samples, nothing for an item
    without a kept sample. Without a fresh work VM no claim can be lost, so the samples wait for no answer and both
    statements go out in one pipeline (ADR-1191). Returns the work VMs whose claim was lost."""
    if not rows:
        return set()
    claimed = sorted(fresh)
    names = tuple(f"l{index}" for index in range(len(_LATEST_COLUMNS)))
    params: dict[str, Any] = dict(zip(names, map(list, zip(*latest, strict=True)), strict=True))
    params |= {
        "fresh": claimed,
        "seen": [fresh[vm] for vm in claimed],
    }
    if not claimed:
        with cursor.connection.pipeline():
            cursor.execute(LATEST, params)
            _insert(cursor, rows)
        return set()
    written = {(kind, entity) for kind, entity in cursor.execute(LATEST, params).fetchall()}
    lost = {vm for vm in claimed if ("workvm", vm) not in written}
    kept = [row for row in rows if not (row[0] == "workvm" and row[1] in lost)]
    if kept:
        _insert(cursor, kept)
    return lost


def _insert(cursor: Cursor[Any], kept: list[tuple[Any, ...]]) -> None:
    """`INSERT` of the samples `kept`, at least one."""
    arrays = [list(values) for values in zip(*kept, strict=True)]
    alarms = 5 + COLUMNS.index("mem_alarms")
    arrays[alarms] = [joined_alarms(value) for value in arrays[alarms]]
    cursor.execute(INSERT, arrays)


QUEUE = (
    "INSERT INTO hub.device_vm_queue (device_id, ts, counts, entries) VALUES (%s, %s, %s, %s)"
    " ON CONFLICT (device_id) DO UPDATE SET ts = EXCLUDED.ts, counts = EXCLUDED.counts, entries = EXCLUDED.entries"
    " WHERE hub.device_vm_queue.ts < EXCLUDED.ts"
)
STORED_QUEUE = "SELECT entries FROM hub.device_vm_queue WHERE device_id = %s"
TEST_PURPOSES = frozenset({"test_run", "ci"})
"""The purposes of a work VM that make it a test VM (ADR-1836): the test VM of one `test.run`, the VM of one CI
check."""
TEST_VM = (
    "INSERT INTO hub.test_vm (vm_id, session_id, purpose, device_id, cpus, first_seen_at)"
    " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (vm_id, session_id) DO NOTHING"
)
"""Record a test VM once (migration `20261219183000_test_vm`): its key is the VM ID and the session."""
ASSIGNMENT = (
    "INSERT INTO hub.workvm_assignment AS a (vm_id, session_id, device_id, ts, role, image, executing, check_id,"
    " check_name, head_sha) SELECT x.vm_id, x.session_id, x.device_id, x.ts, x.role, x.image, x.executing, x.check_id,"
    " x.check_name, x.head_sha FROM unnest(%s::text[], %s::uuid[], %s::uuid[], %s::timestamptz[], %s::text[],"
    " %s::text[], %s::boolean[], %s::text[], %s::text[], %s::text[]) WITH ORDINALITY AS x(vm_id, session_id,"
    " device_id, ts, role, image, executing, check_id, check_name, head_sha, n) ORDER BY x.n"
    " ON CONFLICT (vm_id, session_id) DO UPDATE"
    " SET device_id = EXCLUDED.device_id, ts = EXCLUDED.ts, role = EXCLUDED.role, image = EXCLUDED.image,"
    " executing = EXCLUDED.executing, check_id = EXCLUDED.check_id, check_name = EXCLUDED.check_name,"
    " head_sha = EXCLUDED.head_sha WHERE a.ts < EXCLUDED.ts"
)
"""Keep the newest assignment of each work VM and session (migration `20261221090000_workvm_assignment`): an older
sample, one reported twice or one that arrives after a newer one changes nothing. One statement for every row of the
item (`assignments`, one row per key, in key order: `ORDER BY` the arrays' order, so two items of one device lock the
rows in the same order), each column an array - a set operation instead of a statement per row; the history trigger
still keeps every changed row."""
CheckKey = tuple[str, str, str | None]
"""What `check_entity` decides once per item: the entity kind and ID, and for a work VM the session its sample names
(None for every other kind)."""
SINCE_JITTER = timedelta(seconds=1)
"""How far a reported `since` may lie from the stored one and still be the same wait (module docstring)."""


def _without_since(entry: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in entry.items() if key != "since"}


def steady_entries(stored: list[dict[str, Any]] | None, reported: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The entries to store (module docstring): the stored ones when `reported` names the same waiting requests in the
    same order, each `since` less than `SINCE_JITTER` from the stored one; else the reported ones. A `since` that
    cannot be read (it has the contract's form but is no real date, such as 02-31) proves no jitter: the reported
    entries are stored, and the item is never refused for it (`_readable_time`, as the capacity rules read it)."""
    if stored is None or len(stored) != len(reported):
        return reported
    for old, new in zip(stored, reported, strict=True):
        if _without_since(old) != _without_since(new):
            return reported
        was, now = _readable_time(old.get("since")), _readable_time(new.get("since"))
        if was is None or now is None or abs(was - now) >= SINCE_JITTER:
            return reported
    return stored


SESSION_OF_WORKVM = (
    "SELECT wg_id, device_id, EXISTS (SELECT 1 FROM hub.pr_link l WHERE l.session_id = s.id)"
    " FROM hub.session s WHERE s.id = %s"
)
"""The session of a work VM sample with its workgroup, device and pull-request link (`session_of_workvm`)."""
_PLACED = " OR ".join(
    f"(SELECT p.session_id = {{0}} AND p.target = %(device)s FROM hub.{table} p"
    " WHERE (p.session_id, p.target) >= ({0}, %(device)s) ORDER BY p.session_id, p.target LIMIT 1)"
    for table in ("run_placement", "work_placement")
)
"""Whether a row of the session `{0}` on the device exists in either table: the first entry of the index over (session,
target) from that pair on (`run_placement_session_target`, `work_placement_session`) is that pair or there is none, so
each probe reads one entry, however many rows the session or the device has. `EXISTS` would not hold that: where the
statistics call the pair common, the planner reads the table row by row for every session it asks for (measured with
200,000 rows of one session in each table: 20 s for 1000 sessions)."""
PLACED_ON = "SELECT 1 WHERE " + _PLACED.format("%(session)s::uuid")
"""Whether the hub placed a test run (ADR-1776) or a work VM (ML-18) of the session on the device, read only for a
sample the first statement would refuse (`_PLACED`)."""


def session_of_workvm(item: ItemContext, session_id: str) -> None:
    """The session a work VM sample names: one that runs on the pushing device, one of a workgroup the device is
    assigned to that registered a pull-request link (a CI VM runs on the controller's device under the session that
    created the pull request, wherever that session runs; spec 16 section 18.6), or one whose test run or work VM the
    hub placed on the pushing device (`PLACED_ON`, ADR-1776 and ML-18: the target holds the VM under its session, also
    while it goes after the placement ended). An unknown session is `404 not_found`, any other `403 forbidden`. The
    common path is one statement over primary keys; only a sample it would refuse reads the placements as well."""
    row = item.connection.execute(SESSION_OF_WORKVM, (session_id,)).fetchone()
    if row is None:
        raise HubError("not_found")
    if _allowed(item, row[1], row[0], row[2]):
        return
    found = item.connection.execute(PLACED_ON, {"session": session_id, "device": item.device}).fetchone()
    placed = found is not None
    workvm_session_allowed(item, row[1], row[0], row[2], placed=placed)


def _allowed(item: ItemContext, device: UUID | None, wg: UUID, linked: bool) -> bool:
    """The session runs on the pushing device, or lies in a workgroup the device is assigned to and registered a link.
    The device's view is read only for a session of another device."""
    return device == item.device or (item.view().reads_wg(wg) and linked)


def workvm_session_allowed(
    item: ItemContext, device: UUID | None, wg: UUID, linked: bool, *, placed: bool = False
) -> None:
    """The rule of `session_of_workvm` over the session's device, workgroup and pull-request link as read: the session
    runs on the pushing device, or lies in a workgroup the device is assigned to and registered a link, or the hub
    placed a test run or a work VM of it on the pushing device (`placed`, read by `PLACED_ON` or `PLACED_MANY` only for
    a session the other two refuse, ADR-1776 and ML-18); else `403 forbidden`."""
    if not placed and not _allowed(item, device, wg, linked):
        raise HubError("forbidden")


VMS = "SELECT id, device_id FROM hub.vm WHERE id = ANY(%s::text[])"
"""The device of each VM the item samples (`Owners`): one read by the primary key for at most 1000 IDs."""
SESSIONS = (
    "SELECT s.id, s.device_id, s.wg_id, EXISTS (SELECT 1 FROM hub.pr_link l WHERE l.session_id = s.id)"
    " FROM hub.session s WHERE s.id = ANY(%s::uuid[])"
)
"""Device, workgroup and pull-request link of each session the item names (`Owners`), as `session_on_device` and
`session_of_workvm` read them one by one: one read by the primary key and `pr_link_session` for at most 1000 IDs."""
NEWEST_WORKVM = (
    "SELECT e.id, n.device_id, n.session_id, l.xmin::text, n.ts FROM unnest(%s::text[]) AS e(id)"
    " LEFT JOIN LATERAL (SELECT m.device_id, m.session_id, m.ts FROM hub.metric_sample m"
    " WHERE m.entity_kind = 'workvm' AND m.entity_id = e.id ORDER BY m.ts DESC LIMIT 1) n ON true"
    " LEFT JOIN hub.metric_latest l ON l.entity_kind = 'workvm' AND l.entity_id = e.id"
)
"""Per work VM the item samples (`Owners`): device, session and time of its newest stored sample (per ID a backward
primary key probe with `LIMIT 1`), and the version (`xmin`) of its `metric_latest` row (by its primary key), which the
claim of a work VM without a stored sample compares against (`LATEST`); one statement for at most 256 IDs
(WORKVM-CAP)."""
SETTLED = RAW_RETENTION - timedelta(hours=1)
"""How old the newest stored sample of a work VM may be and still settle its owner for a push (`hold`): the rollup
prunes a raw sample no earlier than `RAW_RETENTION` after its time (`agent_hub.monitoring.rollup.prune_bound`), so a
sample younger than this stays for an hour more, far longer than a part of a push lives, and every other push reads
it while this one runs."""
PLACED_MANY = "SELECT e.id FROM unnest(%(sessions)s::uuid[]) AS e(id) WHERE " + _PLACED.format("e.id")
"""`PLACED_ON` for every session of the item's work VM samples the rule of `session_of_workvm` would refuse (`Owners`,
ADR-1776, ML-18), each once: at most two index probes per session (`_PLACED`) for at most 1000 IDs, none when no session
is refused."""


@dataclass(frozen=True)
class Owners:
    """What `check_entity` needs to know about the entities of one item, read in three bounded statements before the
    item's checks (`owners`; task 01a298c9, ADR-1191), and a fourth (`PLACED_MANY`) only for work VM samples of a
    session the rule would refuse, the samples the target of a placed run or work VM pushes (ADR-1776, ML-18).

    Every read is by key, has no side effect and happens in the item's transaction before any of its writes; the checks
    then run over the samples in their order with the rules of `session_on_device` (`on_device`) and `session_of_workvm`
    (`workvm_session_allowed`), so the first sample that fails decides the error (`forbidden`, `not_found` or
    `request_invalid` of its time), and the samples of a work VM of another device or session are dropped. An entity
    missing from a map is one the read did not find."""

    vms: dict[str, UUID]
    sessions: dict[UUID, tuple[UUID | None, UUID, bool]]
    newest: dict[str, tuple[UUID, UUID | None]]
    seen: dict[str, Seen]
    """The version of the `metric_latest` row of each work VM of the item without a stored sample (None for no row)."""
    placed: frozenset[UUID] = frozenset()
    """The sessions of work VM samples the rule would refuse whose test run or work VM the hub placed on the pushing
    device."""
    unsettled: frozenset[str] = frozenset()
    """The work VMs of the item whose owner no stored sample settles (`SETTLED`): one without a stored sample, and one
    whose newest stored sample the rollup may prune while the push runs. Another device's push may claim such an ID at
    the same time, so the item writes its rows only behind the lock of the work VM (`hold`)."""


def owners(item: ItemContext, body: MetricsBody) -> Owners:
    """The `Owners` of the entities `handle` checks, at most the 1000 samples of the item (`MetricsBody`): every VM,
    every session a sample is of or names, and the newest stored sample of every work VM; a kind the item does not
    sample reads nothing."""
    vms: set[str] = set()
    sessions: set[UUID] = set()
    workvms: set[str] = set()
    workvm_sessions: set[UUID] = set()
    seen: set[CheckKey] = set()
    for sample in body.samples:
        key = (sample.entity_kind, sample.entity_id, sample.session_id)
        if key in seen:
            continue
        seen.add(key)
        if sample.entity_kind == "vm":
            vms.add(sample.entity_id)
        elif sample.entity_kind == "workvm":
            assert sample.session_id is not None  # `MetricSample` requires it for a work VM
            sessions.add(UUID(sample.session_id))
            workvm_sessions.add(UUID(sample.session_id))
            workvms.add(sample.entity_id)
        elif sample.entity_kind == "session":
            sessions.add(UUID(sample.entity_id))
    connection = item.connection
    found_vms = {row[0]: row[1] for row in connection.execute(VMS, (sorted(vms),))} if vms else {}
    found_sessions = (
        {row[0]: (row[1], row[2], row[3]) for row in connection.execute(SESSIONS, (sorted(sessions),))}
        if sessions
        else {}
    )
    read = connection.execute(NEWEST_WORKVM, (sorted(workvms),)) if workvms else ()
    newest, latest, unsettled = _newest(read, _edge(item))
    refused = sorted(
        session
        for session in workvm_sessions
        if (row := found_sessions.get(session)) is not None and not _allowed(item, *row)
    )
    placed: frozenset[UUID] = frozenset()
    if refused:
        rows = connection.execute(PLACED_MANY, {"sessions": refused, "device": item.device})
        placed = frozenset(row[0] for row in rows)
    return Owners(found_vms, found_sessions, newest, latest, placed, frozenset(unsettled))


def _edge(item: ItemContext) -> datetime:
    """The time a stored sample must reach to settle its work VM's owner now (`SETTLED`), by the hub's clock where the
    push has one: `now` is from before the push waited for a lock."""
    return (item.now if item.push.clock is None else item.push.clock()) - SETTLED


def _newest(
    read: Iterable[tuple[Any, ...]], edge: datetime
) -> tuple[dict[str, tuple[UUID, UUID | None]], dict[str, Seen], set[str]]:
    """`Owners.newest`, `Owners.seen` and `Owners.unsettled` of the work VMs of one read of `NEWEST_WORKVM`."""
    newest: dict[str, tuple[UUID, UUID | None]] = {}
    latest: dict[str, Seen] = {}
    unsettled: set[str] = set()
    for vm, device, session, version, ts in read:
        if device is not None:
            newest[vm] = (device, session)
            if ts < edge:
                unsettled.add(vm)
        else:
            latest[vm] = version
            unsettled.add(vm)
    return newest, latest, unsettled


def hold(item: ItemContext, known: Owners, checked: dict[CheckKey, bool]) -> Owners:
    """Before the item's first write: take the lock of every work VM it keeps whose owner no stored sample settles
    (`Owners.unsettled`) and that its push did not lock before its first item (`PushContext.claimed`), without
    waiting (`CLAIM`), and read the owner of each of them again behind the lock (`NEWEST_WORKVM`); both statements go
    out in one pipeline, so the item waits once (ADR-1191). The server runs them one after the other, each with a
    snapshot of its own: the read sees what every push that held one of the locks before committed. Returns `known`
    with that read in the place of the first one for these work VMs, by which the caller decides its samples again;
    `known` itself when the item has no such work VM.

    While another push holds one of them, the item raises `WorkvmHeld`: its part is rolled back and the push ends
    before it. Whether that push stores a sample of the work VM shows only at its commit - it may drop its own samples
    in its checks, be refused or be rolled back -, so a sample dropped here could be acknowledged and stored by
    nobody. The runner pushes the item again, and it then reads what was committed.

    The read before the lock (`owners`) may be older than a commit: another push may have claimed the work VM and
    committed between that read and the lock, which is free again then. Its stored sample settles the owner for its
    next pushes, which write the work VM's rows without a lock; an item that went on by its old read would write the
    same newest row, one of them while it holds the audit lock the other one asks for next. The read behind the lock
    shows that sample, and the item drops its own in its checks without a write.

    The push locks the work VMs it may claim before its first item, judged by their newest rows at the time of the
    request (`agent_hub.outbox.process.claim_workvms`). The rollup may prune the last raw sample behind such a row
    before the item reads (`agent_hub.monitoring.rollup.prune_bound`): the ID is then open to every device with a
    session of its own, and none of them holds its lock. Without the lock here two such pushes wait for each other's
    uncommitted newest row, one of them while it holds the audit lock the other one asks for next (a part with events
    takes that lock only before its first report, `PushContext.before_report`): a deadlock. Behind the lock no push
    of another device waits for a row of a work VM: either the stored samples settle the owner for every push that
    reads them, or exactly one push holds the ID until its commit. The ordinary item - work VMs with a recent sample
    of the pushing device, or new ones its push locked - runs no statement here."""
    open_ = {
        entity
        for (kind, entity, _session), kept in checked.items()
        if kept and kind == "workvm" and entity in known.unsettled and entity not in item.push.claimed
    }
    if not open_:
        return known
    ids = sorted(open_)
    connection = item.connection
    with connection.pipeline():
        claiming = connection.execute(CLAIM, (ids,))
        reading = connection.execute(NEWEST_WORKVM, (ids,))
    # the answers are here: the block's end waited for both
    if claiming.fetchall():
        raise WorkvmHeld(item.origin_seq)
    newest, latest, unsettled = _newest(reading.fetchall(), _edge(item))
    return replace(
        known,
        newest={**{vm: owner for vm, owner in known.newest.items() if vm not in open_}, **newest},
        seen={**{vm: version for vm, version in known.seen.items() if vm not in open_}, **latest},
        unsettled=frozenset((known.unsettled - open_) | unsettled),
    )


def check_samples(
    item: ItemContext, body: MetricsBody, known: Owners
) -> tuple[dict[CheckKey, bool], list[tuple[Any, ...]]]:
    """The checks of the item's samples over `known`, in body order (`check_entity`): what each entity, for a work VM
    each of its sessions, was decided, and the rows of the kept samples. It only reads `known`."""
    claims: dict[str, tuple[UUID, str]] = {}
    checked: dict[CheckKey, bool] = {}
    rows = []
    for sample in body.samples:
        pair = (sample.entity_kind, sample.entity_id, sample.session_id)
        if pair not in checked:
            checked[pair] = check_entity(item, sample, known, claims)
        if not checked[pair]:
            continue
        rows.append(
            (
                sample.entity_kind,
                sample.entity_id,
                moment(sample.ts),
                item.device,
                sample.session_id,
                *(getattr(sample, name) for name in COLUMNS),
            )
        )
    return checked, rows


def check_entity(item: ItemContext, sample: MetricSample, known: Owners, claims: dict[str, tuple[UUID, str]]) -> bool:
    """The sampled entity belongs to the pushing device (module docstring); False: drop the samples of the entity, for
    a work VM those of the sample's session. Decided over `known` by the rules `session_on_device` and
    `session_of_workvm` apply to the rows they read; `claims` holds the device and session each work VM of the item
    stays with, set by its first checked sample."""
    if sample.entity_kind == "device":
        if sample.entity_id != str(item.device):
            raise HubError("forbidden")
    elif sample.entity_kind == "vm":
        device = known.vms.get(sample.entity_id)
        if device is None:
            raise HubError("not_found")
        if device != item.device:
            raise HubError("forbidden")
    elif sample.entity_kind == "workvm":
        assert sample.session_id is not None  # `MetricSample` requires it for a work VM
        session = known.sessions.get(UUID(sample.session_id))
        if session is None:
            raise HubError("not_found")
        workvm_session_allowed(item, *session, placed=UUID(sample.session_id) in known.placed)
        owner = claims.get(sample.entity_id)
        if owner is None:
            newest = known.newest.get(sample.entity_id)
            owner = (item.device, sample.session_id) if newest is None else (newest[0], str(newest[1]))
            claims[sample.entity_id] = owner
        return owner == (item.device, sample.session_id)
    else:
        session = known.sessions.get(UUID(sample.entity_id))
        if session is None:
            raise HubError("not_found")
        on_device(item, session[0])
    return True


REACHABLE = "device.reachable"
"""The internal signal of a device whose newest sample changed whether it is reachable (module docstring)."""
NEWEST_DEVICE = (
    "SELECT ts, reachable FROM hub.metric_sample WHERE entity_kind = 'device' AND entity_id = %s"
    " ORDER BY ts DESC LIMIT 1"
)
"""The newest stored sample of the device: one backward probe of the primary key."""


def turned(item: ItemContext, row: tuple[Any, ...] | None) -> bool:
    """Whether `row`, the item's newest sample of the pushing device (None: it has none), becomes the newest one and
    changes whether the device is reachable; read before the samples are stored. Without a stored sample the device
    counted as reachable, as in its state."""
    if row is None:
        return False
    stored = item.connection.execute(NEWEST_DEVICE, (str(item.device),)).fetchone()
    now = bool(row[5 + COLUMNS.index("reachable")])
    if stored is None:
        return not now
    return bool(row[2] > stored[0]) and now != (stored[1] is not False)


def _tell_reachable(device: UUID) -> None:
    signals.emit(REACHABLE, device_id=device)


def handle(item: ItemContext, body: MetricsBody) -> None:
    """Insert the samples."""
    item.unwritten = True  # the checks of `owners` and `check_entity` only read, and `hold` writes no row
    known = owners(item, body)
    checked, rows = check_samples(item, body, known)
    behind = hold(item, known, checked)
    if behind is not known:
        # the owners read again behind the locks decide: a sample kept by the first read alone is never written
        known = behind
        checked, rows = check_samples(item, body, known)
    item.unwritten = False
    newest: dict[tuple[str, str], tuple[Any, ...]] = {}
    for row in rows:
        key = (row[0], row[1])
        if key not in newest or row[2] > newest[key][2]:
            newest[key] = row
    if turned(item, newest.get(("device", str(item.device)))):
        item.after.append(partial(_tell_reachable, item.device))
    kept = [5 + COLUMNS.index(name) for name in ("state", *LATEST_VALUES)]
    # a fresh work VM the item keeps: its claim is the upsert of its newest row (`LATEST`)
    fresh = {entity: known.seen[entity] for kind, entity in newest if kind == "workvm" and entity in known.seen}
    with item.connection.cursor() as cursor:
        # sorted by key: two items of one device in parallel lock the rows in the same order
        latest = [(*row[:5], *(row[index] for index in kept)) for _, row in sorted(newest.items())]
        lost = store(cursor, rows, latest, fresh)
        for decided in checked:
            if decided[0] == "workvm" and decided[1] in lost:
                checked[decided] = False  # a claim another push won: nothing else of the item under that work VM
        tested = test_vms(item, body, checked)
        if tested:
            cursor.executemany(TEST_VM, tested)
        assigned = assignments(item, body, checked)
        if assigned:
            cursor.execute(ASSIGNMENT, [list(column) for column in zip(*assigned, strict=True)])
    store_queue(item, body)


def assignments(item: ItemContext, body: MetricsBody, checked: dict[CheckKey, bool]) -> list[tuple[Any, ...]]:
    """The rows of `hub.workvm_assignment` the item names (migration `20261221090000_workvm_assignment`): per work VM
    and session the newest sample of the item that carries an `assignment` and passed `check_entity` with its own
    session (the check key of the sample's kind, ID and session), sorted by key (two items of one device lock the rows
    in the same order). A sample without one (an older runner) records nothing; the table keeps the newest
    (`ASSIGNMENT`)."""
    found: dict[tuple[str, str], tuple[Any, ...]] = {}
    for sample in body.samples:
        given = sample.assignment
        if given is None or not checked.get((sample.entity_kind, sample.entity_id, sample.session_id), False):
            continue
        key = (sample.entity_id, str(sample.session_id))
        at = moment(sample.ts)
        if key in found and found[key][3] >= at:
            continue
        check = given.ci
        found[key] = (
            sample.entity_id,
            sample.session_id,
            item.device,
            at,
            given.role,
            given.image,
            given.executing,
            None if check is None else check.check_id,
            None if check is None else check.check,
            None if check is None else check.sha,
        )
    return [found[key] for key in sorted(found)]


def test_vms(item: ItemContext, body: MetricsBody, checked: dict[CheckKey, bool]) -> list[tuple[Any, ...]]:
    """The rows of `hub.test_vm` the item names (ADR-1836 section 4): one per work VM and session whose sample named
    the purpose `test_run` or `ci` and passed `check_entity`, with the first such sample's time; the table keeps the
    first row (`TEST_VM`), so a repeated, replayed or late sample adds nothing. A sample of the purpose `work`, or
    without one (an older runner), records nothing: no purpose is ever inferred from a size or a name."""
    found: dict[tuple[str, str], tuple[Any, ...]] = {}
    for sample in sorted(body.samples, key=lambda sample: moment(sample.ts)):
        if sample.purpose not in TEST_PURPOSES or not checked.get(
            (sample.entity_kind, sample.entity_id, sample.session_id), False
        ):
            continue
        key = (sample.entity_id, str(sample.session_id))
        found.setdefault(
            key, (sample.entity_id, sample.session_id, sample.purpose, item.device, sample.cpus, moment(sample.ts))
        )
    return list(found.values())


def store_queue(item: ItemContext, body: MetricsBody) -> None:
    """Keep the VM start queue of the item's newest device sample that carries one (module docstring)."""
    queued = [sample for sample in body.samples if sample.vm_queue is not None]
    if not queued:
        return
    newest = max(queued, key=lambda sample: moment(sample.ts))
    assert newest.vm_queue is not None
    queue = newest.vm_queue.model_dump(mode="json")
    row = item.connection.execute(STORED_QUEUE, (item.device,)).fetchone()
    entries = steady_entries(None if row is None else row[0], queue["entries"])
    item.connection.execute(QUEUE, (item.device, moment(newest.ts), Jsonb(queue["counts"]), Jsonb(entries)))
