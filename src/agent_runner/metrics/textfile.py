"""Sink A: `<TEXTFILE_DIR>/agent_runner.prom` for the host's node_exporter textfile collector (08-monitoring.md
section 3, ADR-018).

`metrics_of(snapshot, spend=None)` builds every metric of the table of section 3 with `# HELP` and `# TYPE`;
`render(metrics)` writes the exposition text (label values escaped: backslash, double quote, newline); `write_atomic`
writes it like the infrastructure's textfile scripts: a temp file `.agent_runner.prom.XXXXXX` (not ending in `.prom`, so
the collector never reads half a file) in the same directory, the complete body in one write, mode 0644, `rename`.

Labels are IDs or fixed values only (`vm`, `wg`, `session`, `state`, `direction`, the placement counters' `reason` and
`result`, HOT-32, the memory series' `kind`, `level` and `window`): no names, e-mails or other personal data. A VM
without a workgroup (pool) has an empty `wg`. Series of a session exist while it has not ended and for 15 min after
(`session.RETENTION_S`); a value that was not measured is left out rather than reported as 0.

The total of the VM slots is `agent_runner_device_vm_slots`, not the `agent_runner_device_vm_slots_total` of the table:
`_total` is reserved for counters and `promtool check metrics`, which section 7 runs on this file, refuses a gauge with
it (decisions/RUN-15.md).

The threads of the daemon process (`threads.count`, 2026-12-02): `agent_runner_process_threads`, left out when not
measured; the alert `agent-runner-threads-high` fires above 2048 for 5 minutes. The memory it costs now
(`procmem.memory_bytes`, 2026-12-04): `agent_runner_process_memory_bytes`, left out when not measured; the alert
`agent-runner-memory-high` fires above 2 GiB for 15 minutes. The stalls of its event loop above one second:
`agent_runner_device_loop_stalls_total` (`metrics.counters`); the alert `agent-runner-loop-stalls` fires at more than
25 within 5 minutes.

The guest services of a VM (HOT-55; only when its guest reports them, `GET /v1/metrics` `services`):
`agent_runner_vm_guest_service_memory_bytes{vm,wg,service}` and `agent_runner_vm_guest_service_threads{vm,wg,service}`
with `service` `control` or `api`. The alerts `agent-runner-guest-memory-high` (both together above 300 MB)
and `agent-runner-guest-memory-growing` (steady growth) watch them.

`agent_runner_device_model_spend_usd{window}` (platform key, daily) comes from the spend query of RUN-12
(`quota.openrouter.spend_metrics`, passed by the sampler as `spend`); without fresh spend data the metric is left out
(decisions/RUN-15.md, decisions/RUN-12.md).

The operator's subscriptions (KOR-23, ADR-052; only while `OPERATOR_SUBSCRIPTION_DIR` is set, passed by the sampler as
`operator`): `agent_runner_operator_subscription_files{state}` (usable: this device reads a token from the file;
ignored - the states blocked, exhausted and deferred ended with ADR-818 section 10: the hub keeps the limits of an
access, `hub.access_limit`), `agent_runner_operator_subscription_sessions{file}` (the label is the file name without
`.token`, chosen by the operator; never a token or an organization) and
`agent_runner_operator_subscription_newest_change_age_seconds` (left out when no file was seen).

The subscriptions this device measures that cannot be measured (2026-12-01, `quota.need.Watch`):
`agent_runner_subscription_unmeasurable_seconds{subscription,cause,blocker}` - seconds since the record (its ID, no
name) could last not be measured, with the cause and what stops the platform (`none` while it renews the login
itself); a measurable record has no series. The alert `agent-runner-subscription-unmeasurable` fires after 30 minutes.

The work VM slots (ADR-059 addendum 4; only on a device with work VMs, `Snapshot.workvm_slots`):
`agent_runner_workvm_slots{state}` (`held`, `free`), `agent_runner_workvm_requests_waiting`,
`agent_runner_workvm_stopped` and the capacity that admits new work VMs: `agent_runner_workvm_memory_free_bytes`,
`agent_runner_workvm_cpu_load_ratio`, `agent_runner_workvm_disk_used_bytes`; the device's admission (05-runner.md
section 3.8): `agent_runner_admission_active{kind}` and `agent_runner_admission_waiting{kind}` (`session`, `work`,
`ci`); the alarm of running work VMs that have not answered for 2 minutes, `agent_runner_workvm_unresponsive` (HOT-45);
`agent_runner_workvm_image_outdated` (1: the ready work image was built from other sources than the runner's, HOT-60);
whether the network boundary of the work VMs holds, `agent_runner_workvm_boundary_ok` (1/0, HOT-57); whether the
volume of the slot homes hangs at its mount point, `agent_runner_workvm_volume_ok` (1/0, HOT-25).

Memory inside the VMs (08-monitoring.md section 1.1; workgroup VMs `kind="agent"`, work VMs `kind="work"`, only
those whose memory was read): `agent_runner_vm_guest_memory_{available,total,reserve}_bytes`,
`agent_runner_vm_guest_swap_total_bytes`, `agent_runner_vm_memory_pressure_percent{level,window}` (PSI `some`/`full`,
`10s`/`60s`), `agent_runner_vm_oom_kills_total`, `agent_runner_vm_memory_state{state}` and
`agent_runner_vm_memory_alarm`, which the alert `agent-runner-vm-memory` watches.

Disk inside the workgroup VMs (ADR-539, only those whose guest answered): `agent_runner_vm_guest_disk_free_bytes`,
`agent_runner_vm_guest_disk_min_free_bytes` (`VM_DISK_FREE_MIN_MIB`) and `agent_runner_vm_disk_low`, which the alert
`agent-runner-vm-disk-low` watches.

The daemon's store connections (HOT-40, `store.pool.stats`; `pool` = `agent-runner`, `agent-runner-read`):
`agent_runner_store_connections{pool,state}` (`in_use`, `idle`), `agent_runner_store_connections_max{pool}`,
`agent_runner_store_connection_requests_waiting{pool}`, `agent_runner_store_connection_timeouts_total{pool}` and the
connections retired after a large message, `agent_runner_store_connections_retired_total{pool}` (2026-12-04); the
queue of session starts and resumes (HOT-42, `sessions.gate`, once the session service exists):
`agent_runner_device_session_starts{state}` (`running`, `waiting`) and
`agent_runner_device_session_start_wait_seconds_max`.

The lanes of the hub client (c92f3ca0, `sync.http`; `lane` = `control`, `bulk`; while the device is enrolled):
`agent_runner_hub_requests_in_flight{lane}`, `agent_runner_hub_connections_max{lane}`,
`agent_runner_hub_failure_streak{lane}`, `agent_runner_hub_unreachable_seconds{lane}` (the alert
`agent-runner-hub-unreachable` fires above 600), and the counters `agent_runner_hub_pool_timeouts_total{lane}`,
`agent_runner_hub_deadlines_total{lane}` and `agent_runner_hub_client_rebuilds_total{lane}`.

GitHub's quota (HOT-52, `github.quota`, once the daemon made a GitHub request):
`agent_runner_github_requests_total{type,endpoint,outcome}` (`type`: the operation type, `keeper`, `outcomes`,
`auto_merge` or `other` (`auto_merge_attempt` no more since RG-04: a device carries out no attempt); `endpoint`:
method and path with names, numbers and SHAs replaced; `outcome`:
`counted`, `not_modified`, `cached`, since ADR-798 `fresh` and `coalesced`, since ADR-809 `batched`),
`agent_runner_github_session_requests_total{session}` (counted requests) and, per `account` (`account:<GitHub account
ID>`) and `resource` (`core`, `graphql`, ...), `agent_runner_github_rate_limit`, `agent_runner_github_rate_remaining`
and `agent_runner_github_rate_reset_timestamp_seconds`; since ADR-798 A1
`agent_runner_github_fallback_reads_total{endpoint}` (reads that asked again only because a fresh window ran out
while the webhooks were live: the slow fallback poll; since 2026-12-23 every expiry of the window of `GET /repos/{r}`,
which no event ends, `quota.FACTS`) and
`agent_runner_github_webhook_total{what}` (`events` applied from the hub's feed, `woken_event` and `woken_poll`: waits
for checks that read again after an event or after their fallback time); since ADR-2032 S0
`agent_runner_github_owner_requests_total{type,hooked}` (the requests of a `GitHubClient` GitHub answered but a `304`,
downloads and Git fetches included, `hooked` `yes` or `no` by whether the hub's feed names the repository owner's
webhooks live, `unknown` for a request that names no repository; the central builds count as `type` `central_build`;
not the anonymous Git fetch of an external build rule, the installer or `web.request`, `github.quota`; not the plan's
figure F11, which counts by the anchor's scope: `yes` also holds reads for repositories of hooked owners outside the
scope, and `no` also holds reads for listed repositories whose owner has no live hook).
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from agent_runner.metrics.counters import DEVICE_COUNTERS, SESSION_COUNTERS
from agent_runner.metrics.memory import STATES as MEMORY_STATES
from agent_runner.metrics.snapshot import SESSION_STATES, VM_STATES, Snapshot
from agent_runner.model.operator import STATES as OPERATOR_STATES
from agent_runner.model.operator import Summary
from agent_runner.quota.need import Need

FILE_NAME = "agent_runner.prom"
TEMP_PREFIX = ".agent_runner.prom."
FILE_MODE = 0o644
MIB = 1024 * 1024

Value = int | float
Labels = tuple[tuple[str, str], ...]


@dataclass
class Metric:
    name: str
    kind: Literal["gauge", "counter"]
    help: str
    samples: list[tuple[Labels, Value]] = field(default_factory=list)

    def add(self, labels: Labels, value: Value | None) -> None:
        if value is not None:
            self.samples.append((labels, value))


def escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def escape_help(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n")


def format_value(value: Value) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    return str(value) if isinstance(value, int) else repr(float(value))


def render(metrics: Sequence[Metric]) -> str:
    """Exposition text; metrics of the same name are merged under the first one's HELP/TYPE, empty ones skipped."""
    merged: dict[str, Metric] = {}
    for metric in metrics:
        target = merged.setdefault(metric.name, Metric(metric.name, metric.kind, metric.help))
        target.samples.extend(metric.samples)
    lines: list[str] = []
    for metric in merged.values():
        if not metric.samples:
            continue
        lines.append(f"# HELP {metric.name} {escape_help(metric.help)}")
        lines.append(f"# TYPE {metric.name} {metric.kind}")
        for labels, value in metric.samples:
            text = ",".join(f'{key}="{escape_label(item)}"' for key, item in labels)
            lines.append(
                f"{metric.name}{{{text}}} {format_value(value)}" if text else f"{metric.name} {format_value(value)}"
            )
    return "\n".join(lines) + "\n"


def write_atomic(directory: Path, text: str) -> Path:
    """Write `text` to `<directory>/agent_runner.prom` atomically (module docstring); returns the target path."""
    target = directory / FILE_NAME
    descriptor, temporary = tempfile.mkstemp(prefix=TEMP_PREFIX, dir=directory)
    data = text.encode("utf-8")
    try:
        try:
            if os.write(descriptor, data) != len(data):
                raise OSError("short write to the textfile")
            os.fchmod(descriptor, FILE_MODE)
        finally:
            os.close(descriptor)
        os.replace(temporary, target)
    except BaseException:
        os.unlink(temporary)
        raise
    return target


def _gauge(name: str, help_text: str) -> Metric:
    return Metric(name, "gauge", help_text)


def _device(snapshot: Snapshot, spend: Mapping[str, float] | None) -> list[Metric]:
    device, capacity = snapshot.device, snapshot.device.capacity
    out: list[Metric] = []

    def single(name: str, help_text: str, value: Value) -> None:
        metric = _gauge(name, help_text)
        metric.add((), value)
        out.append(metric)

    single("agent_runner_textfile_timestamp_seconds", "Unix time this file was written.", round(snapshot.wall, 3))
    single("agent_runner_device_up", "1 while the runner daemon samples.", 1)
    single(
        "agent_runner_device_hub_connected", "1 while the device WebSocket to the hub is open.", device.hub_connected
    )
    single("agent_runner_device_sync_fatal", "1 when pushing to the hub stopped for an operator.", device.sync_fatal)
    single("agent_runner_device_outbox_backlog", "Outbox items not yet acknowledged by the hub.", device.backlog)
    single(
        "agent_runner_device_outbox_held", "Outbox items waiting in scope queues (no key or log head yet).", device.held
    )
    single("agent_runner_device_outbox_held_scopes", "Scopes whose outbox queue waits.", device.held_scopes)
    single(
        "agent_runner_device_vm_slots",
        "VMs of the default size the RAM above the reserve holds (from the bytes, ADR-364).",
        capacity.slots_total,
    )
    single(
        "agent_runner_device_vm_slots_free",
        "VMs of the default size that fit into the really free room now (ADR-364).",
        capacity.slots_free,
    )
    single("agent_runner_device_vm_memory_budget_bytes", "Memory budget for VMs.", capacity.budget_mib * MIB)
    single(
        "agent_runner_device_vm_memory_used_bytes",
        "Memory the host really uses (vm_stat; the promise when unmeasured).",
        capacity.used_mib * MIB,
    )
    single("agent_runner_device_pool_ready", "Warm pool VMs ready for assignment.", capacity.pool_ready)
    single(
        "agent_runner_device_capacity_low",
        "1 when a new VM is short of room: under 10 % of the RAM above the reserve free"
        " for it (really free or still to be promised).",
        capacity.capacity_low,
    )
    single(
        "agent_runner_device_vms_broken",
        "Workgroup VMs set aside after a failed restart (kept for the analysis, replaced for their sessions).",
        device.vms_broken,
    )
    if device.threads is not None:
        single(
            "agent_runner_process_threads",
            "Threads of the runner daemon process (alert above 2048; macOS refuses more than 16384).",
            device.threads,
        )
    if device.memory_bytes is not None:
        single(
            "agent_runner_process_memory_bytes",
            "Memory the runner daemon process costs now: physical footprint on macOS, resident size on Linux (alert"
            " above 2 GiB; it restarts itself above 4 GiB).",
            device.memory_bytes,
        )
    for counter in DEVICE_COUNTERS:
        metric = Metric(counter.name, "counter", counter.help)
        metric.add(counter.labels, device.counters[counter.key])
        out.append(metric)
    if spend is not None:
        metric = _gauge("agent_runner_device_model_spend_usd", "Model spend of the platform key in USD.")
        for window, value in sorted(spend.items()):
            metric.add((("window", window),), value)
        out.append(metric)
    return out


def _workvm_slots(snapshot: Snapshot) -> list[Metric]:
    """The work VM slots (ADR-059 addendum 4), only on a device with work VMs."""
    slots = snapshot.workvm_slots
    if slots is None:
        return []
    held = _gauge("agent_runner_workvm_slots", "Work VM slots by state (held by a VM that is not stopped, free).")
    held.add((("state", "held"),), slots.held)
    held.add((("state", "free"),), slots.free)
    waiting = _gauge("agent_runner_workvm_requests_waiting", "Requests waiting for a work VM slot.")
    waiting.add((), slots.waiting)
    stopped = _gauge("agent_runner_workvm_stopped", "Stopped work VMs (disk kept, no slot held).")
    stopped.add((), slots.stopped)
    memory = _gauge(
        "agent_runner_workvm_memory_free_bytes",
        "RAM a new work VM may use (above the reserve, less what every VM holds).",
    )
    memory.add((), slots.memory_free_mib * MIB)
    cpu = _gauge("agent_runner_workvm_cpu_load_ratio", "Host CPU load per core that admits new work VMs.")
    cpu.add((), round(slots.cpu_load, 3))
    disk = _gauge("agent_runner_workvm_disk_used_bytes", "Disk allocated to work VMs and their pool.")
    disk.add((), slots.disk_used_gib * 1024 * MIB)
    active = _gauge("agent_runner_admission_active", "Active instances per kind in the device's admission.")
    queued = _gauge("agent_runner_admission_waiting", "Requests waiting per kind in the device's admission.")
    for kind, (count, waits) in sorted(slots.kinds.items()):
        active.add((("kind", kind),), count)
        queued.add((("kind", kind),), waits)
    unresponsive = _gauge(
        "agent_runner_workvm_unresponsive", "Running work VMs that have not answered for more than 2 minutes."
    )
    unresponsive.add((), slots.unresponsive)
    waited = _gauge(
        "agent_runner_admission_wait_seconds",
        "Longest wait per kind of a request in the device's admission (0: none waits).",
    )
    for kind in sorted(slots.kinds):
        waited.add((("kind", kind),), slots.waited_s.get(kind, 0.0))
    idle = _gauge("agent_runner_admission_cpu_idle_cores", "Idle cores of the admission's last CPU measurement.")
    if slots.cpu_idle_cores is not None:
        idle.add((), slots.cpu_idle_cores)
    outdated = _gauge(
        "agent_runner_workvm_image_outdated",
        "1 when the ready work image was built from other sources than the runner's (rebuild the work image).",
    )
    outdated.add((), slots.image_outdated)
    boundary = _gauge(
        "agent_runner_workvm_boundary_ok",
        "1 while the network boundary of the work VMs holds (filter and its watcher), 0 otherwise.",
    )
    boundary.add((), 1 if slots.boundary_ok else 0)
    volume = _gauge(
        "agent_runner_workvm_volume_ok",
        "1 while the volume of the work VM slot homes hangs at its mount point, 0 otherwise.",
    )
    volume.add((), 1 if slots.volume_ok else 0)
    return [
        held,
        waiting,
        stopped,
        memory,
        cpu,
        disk,
        active,
        queued,
        unresponsive,
        waited,
        idle,
        outdated,
        boundary,
        volume,
    ]


def _store(snapshot: Snapshot) -> list[Metric]:
    """The daemon's store connections per pool (HOT-40): in use, idle, requests waiting, size, timeouts, and those
    retired after a large message (2026-12-04, `store.pool.LARGE_MESSAGE_BYTES`)."""
    used = _gauge("agent_runner_store_connections", "Store connections of the daemon by pool and state.")
    size = _gauge("agent_runner_store_connections_max", "Largest number of store connections of the pool.")
    waiting = _gauge("agent_runner_store_connection_requests_waiting", "Requests waiting for a store connection.")
    timeouts = Metric(
        "agent_runner_store_connection_timeouts_total", "counter", "Requests that got no store connection in time."
    )
    retired = Metric(
        "agent_runner_store_connections_retired_total",
        "counter",
        "Store connections closed and replaced after they carried a message above 512 KiB.",
    )
    for found in snapshot.store:
        pool: Labels = (("pool", found.name),)
        used.add((*pool, ("state", "in_use")), found.in_use)
        used.add((*pool, ("state", "idle")), found.idle)
        size.add(pool, found.size)
        waiting.add(pool, found.waiting)
        timeouts.add(pool, found.timeouts)
        retired.add(pool, found.retired)
    return [used, size, waiting, timeouts, retired, *_starts(snapshot)]


def _starts(snapshot: Snapshot) -> list[Metric]:
    """The queue of session starts and resumes (HOT-42); without samples before the session service exists."""
    queue = snapshot.starts
    starts = _gauge(
        "agent_runner_device_session_starts", "Session starts and resumes running or waiting for their turn."
    )
    longest = _gauge(
        "agent_runner_device_session_start_wait_seconds_max",
        "Wait of the oldest session start or resume still waiting.",
    )
    if queue is not None:
        starts.add((("state", "running"),), queue.running)
        starts.add((("state", "waiting"),), queue.waiting)
        longest.add((), queue.longest_wait_s)
    return [starts, longest]


def _hub(snapshot: Snapshot) -> list[Metric]:
    """The lanes of the hub client (c92f3ca0, `sync.http.HubClient.stats`): requests in flight and the connection
    bound, the `hub_unreachable` failures in a row and since when (alert `agent-runner-hub-unreachable`), and the
    counts of pool timeouts, deadlines and rebuilt pools."""
    in_flight = _gauge("agent_runner_hub_requests_in_flight", "Hub requests of the daemon in flight by lane.")
    bound = _gauge("agent_runner_hub_connections_max", "Largest number of hub connections of the lane's pool.")
    streak = _gauge("agent_runner_hub_failure_streak", "Hub requests of the lane that failed hub_unreachable in a row.")
    unreachable = _gauge(
        "agent_runner_hub_unreachable_seconds",
        "Seconds since the lane's first hub_unreachable failure in a row (0 after an answer or 2 quiet minutes).",
    )
    timeouts = Metric(
        "agent_runner_hub_pool_timeouts_total", "counter", "Hub requests that got no connection of the lane in time."
    )
    deadlines = Metric(
        "agent_runner_hub_deadlines_total", "counter", "Hub requests of the lane ended by their deadline."
    )
    rebuilds = Metric(
        "agent_runner_hub_client_rebuilds_total",
        "counter",
        "Pools of the lane built anew because the hub answered a fresh connection while the lane failed.",
    )
    for lane in snapshot.hub:
        labels: Labels = (("lane", lane.lane),)
        in_flight.add(labels, lane.in_flight)
        bound.add(labels, lane.max_connections)
        streak.add(labels, lane.failure_streak)
        unreachable.add(labels, lane.unreachable_s)
        timeouts.add(labels, lane.pool_timeouts)
        deadlines.add(labels, lane.deadlines)
        rebuilds.add(labels, lane.rebuilds)
    return [in_flight, bound, streak, unreachable, timeouts, deadlines, rebuilds]


def _github(snapshot: Snapshot) -> list[Metric]:
    """GitHub's quota (HOT-52, `github.quota`): requests by type of work, endpoint and outcome, counted requests per
    session, and per account and resource the limit, the rest and the reset GitHub named last."""
    requests = Metric(
        "agent_runner_github_requests_total",
        "counter",
        "GitHub requests by type of work, endpoint and outcome"
        " (counted, not_modified, cached, fresh, coalesced, batched).",
    )
    sessions = Metric(
        "agent_runner_github_session_requests_total", "counter", "GitHub requests counted against a quota per session."
    )
    limit = _gauge("agent_runner_github_rate_limit", "Requests per window of a GitHub account's quota.")
    remaining = _gauge("agent_runner_github_rate_remaining", "Requests left in the window of a GitHub account's quota.")
    reset = _gauge("agent_runner_github_rate_reset_timestamp_seconds", "Unix time the quota's window ends.")
    fallbacks = Metric(
        "agent_runner_github_fallback_reads_total",
        "counter",
        "GitHub reads by endpoint that asked again only because a fresh window ran out while webhooks were live.",
    )
    webhooks = Metric(
        "agent_runner_github_webhook_total",
        "counter",
        "GitHub webhook events applied from the hub's feed and waits for checks woken by an event or by their poll.",
    )
    owners = Metric(
        "agent_runner_github_owner_requests_total",
        "counter",
        "GitHub requests GitHub answered by type of work and whether the repository's owner has live webhooks.",
    )
    found = snapshot.github
    if found is not None:
        for kind, hooked, value in found.owners:
            owners.add((("type", kind), ("hooked", hooked)), value)
        for endpoint, value in found.fallbacks:
            fallbacks.add((("endpoint", endpoint),), value)
        for what, value in found.webhooks:
            webhooks.add((("what", what),), value)
        for kind, endpoint, outcome, value in found.calls:
            requests.add((("type", kind), ("endpoint", endpoint), ("outcome", outcome)), value)
        for session, value in found.sessions:
            sessions.add((("session", session),), value)
        for account, resource, most, left, until in found.budgets:
            labels: Labels = (("account", account), ("resource", resource))
            limit.add(labels, most)
            remaining.add(labels, left)
            reset.add(labels, None if until is None else int(until))
    return [requests, sessions, limit, remaining, reset, fallbacks, webhooks, owners]


def _vms(snapshot: Snapshot) -> list[Metric]:
    gauges = {
        "probe_ok": _gauge("agent_runner_vm_probe_ok", "1 when the guest of a VM that should run answered."),
        "state": _gauge("agent_runner_vm_state", "1 for the current state of the VM."),
        "cpu": _gauge("agent_runner_vm_cpu_ratio", "CPU of the VM in cores."),
        "mem": _gauge("agent_runner_vm_memory_bytes", "Host memory of the VM (VZ and hostagent physical footprint)."),
        "mem_limit": _gauge("agent_runner_vm_memory_limit_bytes", "Memory configured for the VM."),
        "disk": _gauge("agent_runner_vm_disk_used_bytes", "Allocated bytes of the VM disk file."),
        "disk_limit": _gauge("agent_runner_vm_disk_limit_bytes", "Size of the VM disk."),
        "uptime": _gauge("agent_runner_vm_uptime_seconds", "Seconds since the VM process started."),
        "cordoned": _gauge(
            "agent_runner_vm_cordoned", "1 while the workgroup VM is closed for new sessions (vm cordon, vm replace)."
        ),
        "rx": Metric("agent_runner_vm_network_receive_bytes_total", "counter", "Bytes received by the VM."),
        "tx": Metric("agent_runner_vm_network_transmit_bytes_total", "counter", "Bytes sent by the VM."),
        "sessions": _gauge("agent_runner_vm_sessions", "Sessions of the VM by state."),
        "service_mem": _gauge(
            "agent_runner_vm_guest_service_memory_bytes", "Resident memory of a guest service inside the VM."
        ),
        "service_threads": _gauge("agent_runner_vm_guest_service_threads", "Threads of a guest service inside the VM."),
        "disk_free": _gauge(
            "agent_runner_vm_guest_disk_free_bytes", "Free bytes of the root file system inside the VM (its guest)."
        ),
        "disk_min": _gauge(
            "agent_runner_vm_guest_disk_min_free_bytes", "Free disk a VM keeps to take sessions (VM_DISK_FREE_MIN_MIB)."
        ),
        "disk_low": _gauge(
            "agent_runner_vm_disk_low", "1 while the free disk inside the VM is below its minimum: it takes no session."
        ),
    }
    for vm in snapshot.vms:
        labels: Labels = (("vm", vm.vm_id), ("wg", vm.wg_id or ""))
        if vm.probe_ok is not None:
            gauges["probe_ok"].add(labels, vm.probe_ok)
        for state in VM_STATES:
            gauges["state"].add((*labels, ("state", state)), state == vm.state)
        gauges["cpu"].add(labels, vm.cpu_ratio)
        gauges["mem"].add(labels, vm.memory_bytes)
        gauges["mem_limit"].add(labels, vm.memory_limit_bytes)
        gauges["disk"].add(labels, vm.disk_used_bytes)
        gauges["disk_limit"].add(labels, vm.disk_limit_bytes)
        gauges["uptime"].add(labels, vm.uptime_seconds)
        gauges["cordoned"].add(labels, vm.cordoned)
        gauges["rx"].add(labels, vm.net_rx_bytes)
        gauges["tx"].add(labels, vm.net_tx_bytes)
        for state in SESSION_STATES:
            gauges["sessions"].add((*labels, ("state", state)), vm.sessions.get(state, 0))
        for service, values in sorted(vm.guest_services.items()):
            gauges["service_mem"].add((*labels, ("service", service)), values.rss_bytes)
            gauges["service_threads"].add((*labels, ("service", service)), values.threads)
        if vm.disk is not None:
            gauges["disk_free"].add(labels, vm.disk.free_bytes)
            gauges["disk_min"].add(labels, vm.disk.min_bytes)
            gauges["disk_low"].add(labels, vm.disk.low)
    return list(gauges.values())


def _sessions(snapshot: Snapshot) -> list[Metric]:
    gauges = {
        "cpu": _gauge("agent_runner_session_cpu_ratio", "CPU of the session unit in cores."),
        "mem": _gauge("agent_runner_session_memory_bytes", "Memory of the session unit (cgroup memory.current)."),
        "mem_limit": _gauge("agent_runner_session_memory_limit_bytes", "Memory limit of the session unit."),
        "workspace": _gauge("agent_runner_session_workspace_bytes", "Bytes of the files in the session workspace."),
        "runtime": _gauge("agent_runner_session_runtime_seconds", "Seconds since the session was created."),
    }
    counters = [Metric(counter.name, "counter", counter.help) for counter in SESSION_COUNTERS]
    for session in snapshot.sessions:
        labels: Labels = (("vm", session.vm_id), ("session", session.session_id))
        values = session.values or {}
        gauges["cpu"].add(labels, session.cpu_ratio)
        gauges["mem"].add(labels, values.get("mem_current_bytes"))
        gauges["mem_limit"].add(labels, values.get("mem_max_bytes"))
        gauges["workspace"].add(labels, values.get("workspace_bytes"))
        gauges["runtime"].add(labels, session.runtime_seconds)
        for spec, metric in zip(SESSION_COUNTERS, counters, strict=True):
            metric.add((*labels, *spec.labels), values.get(spec.field))
    return [*gauges.values(), *counters]


def _operator(summary: Summary) -> list[Metric]:
    files = _gauge("agent_runner_operator_subscription_files", "Token files of the operator's subscriptions by state.")
    for state in OPERATOR_STATES:
        files.add((("state", state),), summary.states[state])
    sessions = _gauge(
        "agent_runner_operator_subscription_sessions", "Sessions bound to a token file of the operator's subscriptions."
    )
    for name, count in sorted(summary.sessions.items()):
        sessions.add((("file", name),), count)
    age = _gauge(
        "agent_runner_operator_subscription_newest_change_age_seconds",
        "Seconds since the newest change of a token file of the operator's subscriptions.",
    )
    age.add((), None if summary.newest_age_s is None else round(summary.newest_age_s, 3))
    return [files, sessions, age]


MEMORY_KINDS = (("agent", "vms"), ("work", "workvms"))


def _vm_memory(snapshot: Snapshot) -> list[Metric]:
    """Memory inside every workgroup VM (`kind="agent"`) and work VM (`kind="work"`) whose memory was read
    (08-monitoring.md section 1.1): what is available, the reserve, PSI, OOM kills, swap, the light and the alarm the
    alert rule `agent-runner-vm-memory` watches."""
    gauges = {
        "available": _gauge("agent_runner_vm_guest_memory_available_bytes", "MemAvailable inside the VM."),
        "total": _gauge("agent_runner_vm_guest_memory_total_bytes", "MemTotal inside the VM."),
        "reserve": _gauge("agent_runner_vm_guest_memory_reserve_bytes", "RAM the VM always keeps free (placement)."),
        "swap": _gauge("agent_runner_vm_guest_swap_total_bytes", "Swap set up inside the VM (0: none)."),
        "pressure": _gauge(
            "agent_runner_vm_memory_pressure_percent", "Memory pressure inside the VM (PSI, percent of wall time)."
        ),
        "oom": Metric(
            "agent_runner_vm_oom_kills_total", "counter", "Processes the VM's kernel ended for lack of memory."
        ),
        "state": _gauge("agent_runner_vm_memory_state", "1 for the current memory light of the VM (ok, tight, full)."),
        "alarm": _gauge(
            "agent_runner_vm_memory_alarm", "1 while the VM is below its reserve, under pressure or lost a process."
        ),
    }
    for kind, attribute in MEMORY_KINDS:
        for entry in getattr(snapshot, attribute):
            judged = entry.memory
            if judged is None:
                continue
            entity = entry.vm_id if kind == "agent" else entry.workvm_id
            labels: Labels = (("vm", entity), ("kind", kind))
            memory = judged.memory
            gauges["available"].add(labels, memory.available_bytes)
            gauges["total"].add(labels, memory.total_bytes)
            gauges["reserve"].add(labels, judged.reserve_bytes)
            gauges["swap"].add(labels, memory.swap_total_bytes)
            for level, window, value in (
                ("some", "10s", memory.psi_some_avg10),
                ("some", "60s", memory.psi_some_avg60),
                ("full", "10s", memory.psi_full_avg10),
                ("full", "60s", memory.psi_full_avg60),
            ):
                gauges["pressure"].add((*labels, ("level", level), ("window", window)), value)
            gauges["oom"].add(labels, memory.oom_kills)
            for state in MEMORY_STATES:
                gauges["state"].add((*labels, ("state", state)), state == judged.state)
            gauges["alarm"].add(labels, bool(judged.alarms))
    return list(gauges.values())


def _unmeasurable(entries: Sequence[tuple[str, float, Need]], wall: float) -> list[Metric]:
    """The subscriptions this device measures that cannot be measured (`quota.need.Watch`)."""
    metric = _gauge(
        "agent_runner_subscription_unmeasurable_seconds",
        "Seconds since a subscription this device measures could last not be measured, by cause and blocker.",
    )
    for record, since, need in entries:
        labels = (("subscription", record), ("cause", need.cause), ("blocker", need.blocker or "none"))
        metric.add(labels, round(max(wall - since, 0.0), 3))
    return [metric]


def metrics_of(
    snapshot: Snapshot,
    spend: Mapping[str, float] | None = None,
    operator: Summary | None = None,
    unmeasurable: Sequence[tuple[str, float, Need]] = (),
) -> list[Metric]:
    """Every metric of 08-monitoring.md section 3 for `snapshot` (device, store connections, work VM slots, VMs,
    sessions in that order), then the operator's subscriptions when they are configured and the subscriptions that
    cannot be measured."""
    found = [
        *_device(snapshot, spend),
        *_store(snapshot),
        *_hub(snapshot),
        *_github(snapshot),
        *_workvm_slots(snapshot),
        *_vms(snapshot),
        *_vm_memory(snapshot),
        *_sessions(snapshot),
    ]
    if operator is not None:
        found += _operator(operator)
    return [*found, *_unmeasurable(unmeasurable, snapshot.wall)]
