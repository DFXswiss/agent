"""One sampling round of the `metrics` task (08-monitoring.md section 2, 05-runner.md section 14).

`Sampler.tick()`:

1. collects device values, `limactl list --json`, the host side of every running instance and the guest's
   `GET /v1/metrics` of every VM in `pool`/`assigning`/`running` (concurrently, each probe bounded by its timeout),
   the capacity (05 section 3.4), the local sessions, the sync state (WebSocket open, `sync_fatal`, backlog), the
   work VMs (KOR-29, `agent_runner.metrics.workvm`), the lanes of the hub client (c92f3ca0,
   `sync.runtime.hub_lanes`) and the store connections (HOT-40); the store is read through the
   read lane (`store.pool.reader`), so a pool full of writers does not stop the sample;
2. builds one entry per entity (`Snapshot`);
3. writes sink A (textfile, only with `AGENT_RUNNER_TEXTFILE_DIR`) and sink B (outbox, only when enrolled).

VM memory inside the VM (MemAvailable, PSI, OOM kills, swap) comes from the guest's answer and from the work VMs'
`/proc` (`agent_runner.metrics.memory`); one `memory.Watch` judges every VM's light and logs `runner.alert vm_memory`
when a VM enters an alarm. The free disk inside a workgroup VM comes from the same answer; one `vmdisk.Watch` judges it
against `VM_DISK_FREE_MIN_MIB` and logs `runner.alert vm_disk_low` when a VM falls below it (ADR-539). VM CPU: the
guest's `cpu_usage_usec` delta (exact, 1.0 = one core) when two answers exist, else the VZ process' `%cpu` from
`ps`. Uptime: the VZ process' elapsed time, else the guest's uptime. Device CPU: the mean since the round before, with
the part of the VM processes and of the platform's own (`agent_runner.metrics.hostcpu`, `self.host_cpu`). CPU health
(CPU-HEALTH, `agent_runner.metrics.cpu`) for every VM that must answer its probe: the busy share of the guest's vCPUs
between this and the previous answer of the same VM (`self.cpu`, workgroup VMs and work VMs alike; a work VM also the
share of its job limit), its CPU pressure and load; a VM that did not answer is `unavailable`, never 0. A sink that
fails is logged (`runner.metrics textfile_failed|outbox_failed error=<type>`) and the round still counts; nothing here
depends on the hub being reachable.
"""

from __future__ import annotations

import asyncio
import time
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from agent_runner import admission, procmem, threads
from agent_runner.github import client as github_client
from agent_runner.github.quota import Sample
from agent_runner.metrics import counters, cpu, device, guestdisk, hostcpu, memory, outbox, textfile, vm, vmdisk, workvm
from agent_runner.metrics.parsers import GuestMetrics, Process, parse_processes
from agent_runner.metrics.probes import Tools, probe
from agent_runner.metrics.session import SessionEntry, SessionTracker, session_rows
from agent_runner.metrics.snapshot import PROBED_STATES, DeviceEntry, Snapshot, VmEntry
from agent_runner.quota import need
from agent_runner.quota.openrouter import spend_metrics
from agent_runner.sessions.service import start_queue
from agent_runner.store.pool import reader
from agent_runner.store.pool import stats as pool_stats
from agent_runner.sync import outbox as sync_outbox
from agent_runner.sync.runtime import hub_lanes, runtime
from agent_runner.vm import records as vm_records
from agent_runner.vm.lima import Instance, LimaError
from agent_runner.vm.records import VmRow
from agent_runner.vm.tasks import manager_for
from agent_runner.workvm import work_cap

MIB = 1024 * 1024
USEC = 1_000_000


def github_sample(context: Any) -> Sample | None:
    """GitHub's quota of the daemon (HOT-52); None before its first GitHub request made the settings."""
    found = getattr(context, github_client.ATTRIBUTE, None)
    return found.sample() if isinstance(found, github_client.GitHubSettings) else None


def queue_report(context: Any) -> dict[str, Any] | None:
    """The device's VM start queue (VM-QUEUE, `admission.Admission.report`); None before an area created the
    admission (the hub then shows the queue as not available)."""
    found = admission.existing(context)
    return None if found is None else found.report()


def session_vm_disk(probed: bool, guest: GuestMetrics | None) -> guestdisk.Reading:
    """The guest disk of a workgroup VM (#1865) from its `GET /v1/metrics`: the root file system's total and used bytes
    as the guest reports them (`statvfs`); what the workload can still write and the free inodes are not in that answer
    yet, so they stay null - never derived. `not_running` for a VM that is not probed, `failed` when its guest did not
    answer."""
    if not probed:
        return guestdisk.Reading(guestdisk.NOT_RUNNING)
    if guest is None:
        return guestdisk.Reading(guestdisk.FAILED)
    total, used = guest.vm["disk_total_bytes"], guest.vm["disk_used_bytes"]
    return guestdisk.Reading(
        guestdisk.OK, guestdisk.GuestDisk(guestdisk.FileSystem("", total, used, None, None, None), None)
    )


class Sampler:
    def __init__(self, context: Any, tools: Tools, wall: Callable[[], float] = time.time) -> None:
        self.context = context
        self.tools = tools
        self.wall = wall
        self.sessions = SessionTracker()
        self.sink = outbox.OutboxSink()
        self.vm_cpu: dict[str, tuple[int, float]] = {}
        self.cpu = cpu.Tracker()
        self.host_cpu = hostcpu.HostCpu()
        self.final_sent: set[str] = set()
        self.memory = memory.Watch(self._clock, self.runner_line)
        self.disk = vmdisk.Watch(self.runner_line)

    def _clock(self) -> float:
        """The host's monotonic clock (read at each call: tests replace the context's clock)."""
        clock: float = self.context.host.clock()
        return clock

    def runner_line(self, text: str) -> None:
        self.context.log.write(f"runner.{text}\n")
        self.context.log.flush()

    def line(self, text: str) -> None:
        self.runner_line(f"metrics {text}")

    async def _instances(self, manager: Any) -> dict[str, Instance]:
        try:
            listed: list[Instance] = await manager.env.blocking(manager.env.lima.list)
        except LimaError as exc:
            self.line(f"lima_list_failed code={exc.code}")
            return {}
        for instance in listed:
            manager.env.dirs.setdefault(instance.name, instance.dir)
        return {instance.name: instance for instance in listed}

    def _vm_cpu(self, row: VmRow, guest: GuestMetrics | None, host: vm.HostVm | None, clock: float) -> float | None:
        ratio: float | None = None
        if guest is not None:
            usage = guest.vm["cpu_usage_usec"]
            previous = self.vm_cpu.get(row.id)
            if previous is not None and usage >= previous[0] and clock > previous[1]:
                ratio = round((usage - previous[0]) / USEC / (clock - previous[1]), 4)
            self.vm_cpu[row.id] = (usage, clock)
        if ratio is None and host is not None:
            ratio = host.cpu_ratio
        return ratio

    def _vm_entry(
        self,
        *,
        row: VmRow,
        instance: Instance | None,
        host: vm.HostVm | None,
        guest: GuestMetrics | None,
        clock: float,
        states: Mapping[str, int],
        broken: bool,
        cordoned: bool = False,
    ) -> VmEntry:
        uptime = host.uptime_seconds if host is not None else None
        if uptime is None and guest is not None:
            uptime = guest.vm["uptime_seconds"]
        return VmEntry(
            vm_id=row.id,
            wg_id=row.wg_id,
            state=row.state,
            probe_ok=(guest is not None) if row.state in PROBED_STATES else None,
            cpu_ratio=self._vm_cpu(row, guest, host, clock),
            memory_bytes=host.memory_bytes if host is not None else None,
            memory_limit_bytes=row.memory_mib * MIB,
            disk_used_bytes=host.disk_used_bytes if host is not None else None,
            disk_limit_bytes=instance.disk_bytes if instance is not None else None,
            uptime_seconds=uptime,
            net_rx_bytes=host.net_rx_bytes if host is not None else None,
            net_tx_bytes=host.net_tx_bytes if host is not None else None,
            sessions=dict(states),
            cpus=row.cpus,
            broken=broken,
            memory=self.memory.judge(row.id, guest.memory if guest is not None else None),
            cpu=self.cpu.sample(row.id, None if guest is None else guest.cpu) if row.state in PROBED_STATES else None,
            guest_services=dict(guest.services) if guest is not None else {},
            cordoned=cordoned,
            disk=self.disk.judge(
                row.id, row.wg_id, guest.vm if guest is not None else None, self.context.config.vm_disk_free_min_mib
            ),
            guest_disk=session_vm_disk(row.state in PROBED_STATES, guest),
            disk_host_probe=workvm.host_disk_status(host, row.state in PROBED_STATES),
        )

    def _workvm_cpu(self, entries: tuple[workvm.WorkvmEntry, ...]) -> tuple[workvm.WorkvmEntry, ...]:
        """The CPU health of every running work VM from its probe's reading (CPU-HEALTH, `cpu.Tracker`)."""
        return tuple(
            replace(entry, cpu=self.cpu.sample(entry.workvm_id, entry.cpu_reading, workvm=True))
            if entry.probed
            else entry
            for entry in entries
        )

    async def _reading(self, reads: Any) -> hostcpu.Reading:
        """The cumulative CPU counters of this round (`metrics.hostcpu`), the ones of this process together right after
        the process table. Whatever fails at the table costs only the split of the CPU by process, never the round."""
        started = self._clock()
        table: dict[int, Process] | None = None
        backend: int | None = None
        if self.tools.mac:
            try:
                async with reads.connection() as conn:
                    backend = conn.info.backend_pid
                table = await probe(self.tools, hostcpu.PS_ARGV, parse_processes)
            except Exception as exc:
                self.line(f"processes_failed error={type(exc).__name__}")
        return hostcpu.Reading(
            started, self._clock(), self.tools.cpu_ticks(), self.host_cpu.usage(), self.tools.cpus, table, backend
        )

    async def snapshot(self) -> Snapshot:
        context = self.context
        wall = self.wall()
        at = datetime.fromtimestamp(wall, UTC)
        manager = manager_for(context)
        store = tuple(pool_stats(context.pool))  # before the reads below wait for a connection
        reads = reader(context.pool)  # the read lane: the sample still works while the writers fill the pool
        rows = await vm_records.live(reads)
        instances = await self._instances(manager)
        probed = [
            row
            for row in rows
            if row.state in PROBED_STATES and row.lima_name in instances and instances[row.lima_name].running
        ]
        own = [instances[row.lima_name] for row in rows if row.lima_name in instances]
        reading = await self._reading(reads)
        values, host, answers = await asyncio.gather(
            device.sample(self.tools, context.host.env, wall, self.host_cpu.measure(reading)),
            vm.host_values(self.tools, own, reading.processes),
            asyncio.gather(*(vm.guest_metrics(manager, row) for row in probed)),
        )
        clock = context.host.clock()
        guests = {row.id: answer for row, answer in zip(probed, answers, strict=True)}
        local = await session_rows(reads, at)
        entries = self.sessions.entries(local, guests, at, clock)
        by_vm: dict[str, Counter[str]] = {}
        for entry in entries:
            by_vm.setdefault(entry.vm_id, Counter())[entry.state] += 1
        broken = {item.vm_id for item in await manager.broken()}
        closed = await vm_records.cordoned(reads)  # closed for new sessions (`vm cordon`, `vm replace`)
        vms = tuple(
            self._vm_entry(
                row=row,
                instance=instances.get(row.lima_name),
                host=host.get(row.lima_name),
                guest=guests.get(row.id),
                clock=clock,
                states=by_vm.get(row.id, Counter()),
                broken=row.id in broken,
                cordoned=row.id in closed,
            )
            for row in rows
        )
        async with reads.connection() as conn:
            fatal = await sync_outbox.sync_fatal(conn)
            backlog = await sync_outbox.backlog(conn)
            # the scope queues of KOR-08 (KOR-10, AUD-02 NB-09): items and scopes, one indexed count
            cur = await conn.execute("SELECT count(*), count(DISTINCT (scope, scope_id)) FROM runner.outbox_held")
            held = await cur.fetchone()
            assert held is not None
        sync = runtime(context)
        workvms = self._workvm_cpu(await workvm.entries(context, self.tools, at, self.line, self.memory))
        self.cpu.forget({row.id for row in rows} | {entry.workvm_id for entry in workvms})
        self.memory.forget({row.id for row in rows} | {entry.workvm_id for entry in workvms})
        self.disk.forget({row.id for row in rows})
        summary = DeviceEntry(
            values=values,
            capacity=await manager.capacity(),
            hub_connected=sync is not None and sync.ws.connected,
            sync_fatal=fatal is not None,
            backlog=backlog,
            counters=counters.device_values(context, self.sink.dropped),
            held=int(held[0]),
            held_scopes=int(held[1]),
            vms_broken=len(broken),
            threads=threads.count(),
            memory_bytes=procmem.memory_bytes(),
            reports_host_cpu=work_cap.reports_host_cpu(manager.env.desired()),
        )
        return Snapshot(
            wall=wall,
            at=at,
            device=summary,
            vms=vms,
            sessions=tuple(entries),
            workvms=workvms,
            workvm_slots=await workvm.slots(context),
            store=store,
            starts=start_queue(context),
            github=github_sample(context),
            vm_queue=queue_report(context),
            hub=hub_lanes(context),
        )

    def hub_sessions(self, entries: tuple[SessionEntry, ...]) -> list[SessionEntry]:
        """Sessions for the hub: running ones every round, an ended one once (its final values)."""
        chosen = [entry for entry in entries if not entry.ended or entry.session_id not in self.final_sent]
        self.final_sent = {entry.session_id for entry in entries if entry.ended}
        return chosen

    async def tick(self) -> Snapshot:
        snap = await self.snapshot()
        directory = self.context.config.textfile_dir
        if directory is not None:
            try:
                await self.tools.blocking(
                    textfile.write_atomic,
                    directory,
                    textfile.render(
                        textfile.metrics_of(
                            snap,
                            spend=spend_metrics(self.context),
                            unmeasurable=need.unmeasurable(self.context),
                        )
                    ),
                )
            except OSError as exc:
                self.line(f"textfile_failed error={type(exc).__name__}")
        sync = runtime(self.context)
        identity = self.context.identity
        chosen = self.hub_sessions(snap.sessions)
        if sync is not None and identity is not None:
            samples = outbox.samples_of(snap, identity.device.device_id, chosen)
            try:
                await self.sink.offer(
                    self.context.pool,
                    sync,
                    snap.wall,
                    samples,
                    connected=snap.device.hub_connected,
                    backlog=snap.device.backlog,
                )
            except Exception as exc:
                self.line(f"outbox_failed error={type(exc).__name__}")
        return snap
