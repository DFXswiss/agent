"""Sink B: outbox items `metrics` for the hub (08-monitoring.md sections 2 and 4, 03-api.md section 6.1,
02-data-model.md section 2.8).

`samples_of(snapshot, device_id, include)` turns a snapshot into `metric sample` objects
(`contracts/outbox/objects.json#/$defs/metric_sample`):

- device: CPU from `top`, memory from `vm_stat`/`hw.memsize`, disk from `df`, network from `netstat -ib`, uptime
  from the boot time; `reachable` true, `state` `active` (`sync_fatal` while pushing is stopped); the free VM memory
  budget from the capacity; `vm_queue`, the VM start queue of the device's admission (VM-QUEUE), when the
  snapshot has it; `run_remains` and `run_remains_bytes`, what ended test runs left on the device (ADR-5898), when the
  snapshot has it and the hub takes it (`report_run_remains`).
- vm: CPU (guest delta or VZ `%cpu`), host physical footprint (VZ and hostagent) / configured memory, disk file
  blocks / disk size, hostagent bytes, VZ elapsed time, configured vCPUs (`cpus`); `reachable` = the guest answered;
  `state` = the VM state, `broken` for a VM set aside after a failed restart (`runner.vm_broken`, HOT-34); memory
  inside the VM (`guest_mem_*`, the reserve, PSI, `oom_kills`, swap) with its light `mem_state` and `mem_alarms`
  (`agent_runner.metrics.memory`) once the guest answered. CPU health measured inside the guest (CPU-HEALTH:
  `cpu_busy_ratio`, `cpu_psi_some_avg10` in percent, `cpu_psi_some_total_usec`, `load1`, `cpu_probe`;
  `agent_runner.metrics.cpu`).
- workvm (KOR-29): like a VM, plus `session_id` (the session the work VM belongs to); `uptime_seconds` is the runtime
  since the work VM was created (null while it does not run); `reachable` true, `state` the work VM state (a stopped
  work VM is reported too, with its sizes only); the CPU health measured inside the work VM over its control channel,
  with `cpu_job_busy_ratio` (the busy share of its job limit, vCPUs - 1). `purpose` (`work`, `test_run`, `ci`, by
  the VM's scope) only while the hub takes it (`report_vm_purpose`, ADR-1836 section 4); then every work VM but a
  login VM whose deletion the runner confirmed since the previous round gets one more sample of state `deleted` with
  its sizes only (`agent_runner.metrics.workvm._ended`, task 01a297b9). `assignment` (role, image, whether a job runs,
  the CI check of a CI VM; `metrics.workvm.assignment_of`) only while the hub takes it (`report_vm_assignment`,
  contracts/changes/FLEET-ASSIGNMENT.md).
- session: cgroup CPU delta, `memory.current` / `memory.max`, workspace bytes (no limit), model response / request
  bytes as received / sent, seconds since created; `reachable` = the guest reported it; `state` = the session state.

Sampling never waits for the hub. `OutboxSink.offer` stores the samples of every round in `runner.metric_pending`
(migration 0005, one row per round) and moves rows into the outbox only while the device WebSocket is open and the
outbox backlog is below `BACKLOG_LIMIT`: the newest rows first, at most `MOVE_SAMPLES` samples per round, at most
`MAX_SAMPLES` per item and at most `WORKVM_CAP` work VMs per item (`items_of`), rows deleted in the same
transaction, then the pusher is woken. So after an outage the hub gets the current samples at once and the held ones
behind them, a few per round: the outbox is one queue, and every later item of the device waits for the samples ahead
of it. A held row that does not fit goes in parts: its first samples move, the rest stays in the row, written in the
same transaction, so no row is ever too large to move, and every round moves at least `HELD_SAMPLES` of the held ones,
however many the current round has. Before that, rows older than `MAX_AGE_S` (48 h) are deleted and their
samples counted (`agent_runner_device_metrics_dropped_total`). The outbox itself cannot drop anything (its
`origin_seq` is gapless and an item may already be on the way), so the age rule acts before it. The buffer survives a
daemon restart and is bounded by the age rule; a device that is not enrolled has no hub and stores nothing.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg.types.json import Jsonb

from agent_runner.metrics import guestdisk
from agent_runner.metrics.cpu import Cpu
from agent_runner.metrics.memory import Judged
from agent_runner.metrics.session import SessionEntry
from agent_runner.metrics.snapshot import DeviceEntry, Snapshot
from agent_runner.sync.runtime import SyncRuntime
from agent_runner.vm.pool import format_time

MAX_AGE_S = 48 * 3600
MAX_SAMPLES = 1000
BACKLOG_LIMIT = 1000
MOVE_SAMPLES = 2000
"""The most samples one round moves, about 2 MiB. With 20,000 a device that came back from an outage put up to 20 MiB
ahead of its live items every 15 s, and these reached the hub up to 17 minutes late until all held samples were sent
(production, 2027-01-02)."""
HELD_SAMPLES = 500
"""The held samples a round moves at least, of however many held rounds, also when the current round alone has
`MOVE_SAMPLES` or more: the held ones become fewer in every round that moves any, so none waits until the age rule
deletes it behind rounds that are newer."""
MOVE_ROWS = 100
"""The most held rounds one round reads: each is decoded in the daemon's event loop, also one that does not go out."""
WORKVM_CAP = 256
"""The most distinct work VMs one `metrics` item names: the hub takes at most that many work VM IDs in one push
(`agent_hub.outbox.process.WORKVM_CAP`) and ends a push before an item that would exceed it, but always takes a push's
first item, so an item of more would make the hub lock and read more than its bound."""
MIB = 1024 * 1024

Sample = dict[str, Any]


def items_of(held: list[Sample]) -> list[list[Sample]]:
    """`held` in order, cut into items of at most `MAX_SAMPLES` samples that name at most `WORKVM_CAP` work VMs."""
    found: list[list[Sample]] = []
    current: list[Sample] = []
    workvms: set[str] = set()
    for sample in held:
        named = {sample["entity_id"]} if sample.get("entity_kind") == "workvm" else set()
        if current and (len(current) >= MAX_SAMPLES or len(workvms | named) > WORKVM_CAP):
            found.append(current)
            current, workvms = [], set()
        current.append(sample)
        workvms |= named
    if current:
        found.append(current)
    return found


def _sample(kind: str, entity_id: str, ts: str, **values: Any) -> Sample:
    base: Sample = {
        "entity_kind": kind,
        "entity_id": entity_id,
        "ts": ts,
        "cpu_ratio": None,
        "mem_used_bytes": None,
        "mem_limit_bytes": None,
        "disk_used_bytes": None,
        "disk_limit_bytes": None,
        "net_rx_bytes": None,
        "net_tx_bytes": None,
        "uptime_seconds": None,
        "reachable": True,
        "state": "active",
        "free_mem_bytes": None,
        "disk_host_probe": None,
        "disk_avail_bytes": None,
        "host_work_total_bytes": None,
        "host_work_used_bytes": None,
        "host_work_avail_bytes": None,
        **guestdisk.NONE_FIELDS,
        **NO_CPU,
    }
    base.update(values)
    return base


NO_CPU: Sample = dict.fromkeys(Cpu("").fields())
"""The CPU health fields of an entity without them (CPU-HEALTH: device, session, a VM that is not expected to run)."""


def _cpu(found: Cpu | None) -> Sample:
    """The CPU health fields of a VM or work VM sample (CPU-HEALTH), else null."""
    return dict(NO_CPU) if found is None else found.fields()


def _cpus(cpus: int | None) -> dict[str, int]:
    """The optional `cpus` of a VM or work VM sample (left out while unknown)."""
    return {} if cpus is None else {"cpus": cpus}


def _run_remains(device: DeviceEntry) -> dict[str, int]:
    """The two fields of what ended test runs left on the device, only while the hub takes them
    (`report_run_remains`); left out while not known, never 0."""
    found = device.run_remains
    if found is None or not device.reports_run_remains:
        return {}
    return {"run_remains": found.count, "run_remains_bytes": found.bytes}


def _memory(judged: Judged | None) -> dict[str, Any]:
    """The optional memory inside a VM or work VM and its light (left out while not read; 08-monitoring.md section
    1.1): an unreported part (no PSI, no `oom_kill`) is null."""
    if judged is None:
        return {}
    memory = judged.memory
    return {
        "guest_mem_total_bytes": memory.total_bytes,
        "guest_mem_available_bytes": memory.available_bytes,
        "mem_reserve_bytes": judged.reserve_bytes,
        "swap_total_bytes": memory.swap_total_bytes,
        "mem_psi_some_avg10": memory.psi_some_avg10,
        "mem_psi_some_avg60": memory.psi_some_avg60,
        "mem_psi_full_avg10": memory.psi_full_avg10,
        "mem_psi_full_avg60": memory.psi_full_avg60,
        "oom_kills": memory.oom_kills,
        "mem_state": judged.state,
        "mem_alarms": list(judged.alarms),
    }


def _session(entry: SessionEntry, ts: str) -> Sample:
    values = entry.values or {}
    return _sample(
        "session",
        entry.session_id,
        ts,
        cpu_ratio=entry.cpu_ratio,
        mem_used_bytes=values.get("mem_current_bytes"),
        mem_limit_bytes=values.get("mem_max_bytes"),
        disk_used_bytes=values.get("workspace_bytes"),
        net_rx_bytes=values.get("model_response_bytes"),
        net_tx_bytes=values.get("model_request_bytes"),
        uptime_seconds=entry.runtime_seconds,
        reachable=entry.reachable,
        state=entry.state,
    )


def samples_of(snapshot: Snapshot, device_id: str, sessions: Iterable[SessionEntry]) -> list[Sample]:
    ts = format_time(snapshot.at)
    device, capacity = snapshot.device, snapshot.device.capacity
    values = device.values
    found = [
        _sample(
            "device",
            device_id,
            ts,
            cpu_ratio=values.cpu_ratio,
            mem_used_bytes=values.mem_used_bytes,
            mem_limit_bytes=values.mem_total_bytes,
            disk_used_bytes=values.disk_used_bytes,
            disk_limit_bytes=values.disk_total_bytes,
            net_rx_bytes=values.net_rx_bytes,
            net_tx_bytes=values.net_tx_bytes,
            uptime_seconds=values.uptime_seconds,
            state="sync_fatal" if device.sync_fatal else "active",
            # the device's own volume (`device.values`): read or not, never a silent gap (#1865)
            disk_host_probe=guestdisk.HOST_FAILED if values.disk_used_bytes is None else guestdisk.HOST_OK,
            disk_avail_bytes=values.disk_avail_bytes,
            host_work_total_bytes=None if values.work is None else values.work.total_bytes,
            host_work_used_bytes=None if values.work is None else values.work.used_bytes,
            host_work_avail_bytes=None if values.work is None else values.work.avail_bytes,
            free_mem_bytes=max(capacity.budget_mib - capacity.used_mib, 0) * MIB,
            **({} if snapshot.vm_queue is None else {"vm_queue": snapshot.vm_queue}),
            **_run_remains(device),
        )
    ]
    for vm in snapshot.vms:
        found.append(
            _sample(
                "vm",
                vm.vm_id,
                ts,
                cpu_ratio=vm.cpu_ratio,
                mem_used_bytes=vm.memory_bytes,
                **_cpu(vm.cpu),
                mem_limit_bytes=vm.memory_limit_bytes,
                disk_used_bytes=vm.disk_used_bytes,
                disk_limit_bytes=vm.disk_limit_bytes,
                net_rx_bytes=vm.net_rx_bytes,
                net_tx_bytes=vm.net_tx_bytes,
                uptime_seconds=vm.uptime_seconds,
                reachable=vm.probe_ok is True,
                state="broken" if vm.broken else vm.state,
                **_cpus(vm.cpus),
                **_memory(vm.memory),
                disk_host_probe=vm.disk_host_probe,
                **vm.guest_disk.fields(),
            )
        )
    for entry in snapshot.workvms:
        found.append(
            _sample(
                "workvm",
                entry.workvm_id,
                ts,
                session_id=entry.session_id,
                cpu_ratio=entry.cpu_ratio,
                mem_used_bytes=entry.memory_bytes,
                **_cpu(entry.cpu),
                mem_limit_bytes=entry.memory_limit_bytes,
                disk_used_bytes=entry.disk_used_bytes,
                disk_limit_bytes=entry.disk_limit_bytes,
                net_rx_bytes=entry.net_rx_bytes,
                net_tx_bytes=entry.net_tx_bytes,
                uptime_seconds=entry.uptime_seconds,
                state=entry.state,
                **_cpus(entry.cpus),
                **_memory(entry.memory),
                disk_host_probe=entry.disk_host_probe,
                **entry.disk.fields(),
                **({} if entry.purpose is None else {"purpose": entry.purpose}),
                **({} if entry.assignment is None else {"assignment": entry.assignment}),
            )
        )
    found.extend(_session(entry, ts) for entry in sessions)
    return found


class OutboxSink:
    """Samples waiting for the hub (module docstring); `dropped` counts since the daemon started."""

    def __init__(self) -> None:
        self.dropped = 0

    async def offer(
        self, pool: Any, sync: SyncRuntime | None, wall: float, samples: list[Sample], *, connected: bool, backlog: int
    ) -> int:
        """Store `samples` (taken at `wall`); move held rows to the outbox when the hub is reachable. Returns the number
        of samples written to the outbox."""
        if sync is None:
            return 0
        taken = datetime.fromtimestamp(wall, UTC)
        async with pool.connection() as conn, conn.transaction():
            await conn.execute(
                "INSERT INTO runner.metric_pending (taken_at, samples) VALUES (%s, %s)", (taken, Jsonb(samples))
            )
            cur = await conn.execute(
                "DELETE FROM runner.metric_pending WHERE taken_at < %s RETURNING jsonb_array_length(samples)",
                (taken - timedelta(seconds=MAX_AGE_S),),
            )
            self.dropped += sum(int(row[0]) for row in await cur.fetchall())
        if not connected or backlog >= BACKLOG_LIMIT:
            return 0
        async with pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "SELECT id, samples FROM runner.metric_pending ORDER BY id DESC LIMIT %s FOR UPDATE SKIP LOCKED",
                (MOVE_ROWS,),
            )
            rounds: list[list[Sample]] = []
            moved: list[int] = []
            room = 0
            for index, (row_id, batch) in enumerate(await cur.fetchall()):
                if index == 0:  # the newest round goes as a whole; of the held ones what still fits, the last in part
                    room = len(batch) + max(MOVE_SAMPLES - len(batch), HELD_SAMPLES)
                if room <= 0:
                    break
                rounds.append(batch[:room])
                if len(batch) > room:
                    await conn.execute(
                        "UPDATE runner.metric_pending SET samples = %s WHERE id = %s", (Jsonb(batch[room:]), row_id)
                    )
                    break
                room -= len(batch)
                moved.append(row_id)
            held = [sample for batch in reversed(rounds) for sample in batch]  # in the order they were taken
            for chunk in items_of(held):
                await sync.enqueue(conn, "metrics", {"samples": chunk})
            await conn.execute("DELETE FROM runner.metric_pending WHERE id = ANY(%s)", (moved,))
        sync.pusher.notify()
        return len(held)
