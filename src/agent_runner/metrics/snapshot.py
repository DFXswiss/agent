"""One sample of the device, its VMs and its sessions (02-data-model.md section 2.8 entities), the input of both
sinks (`textfile`, `outbox`)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from agent_runner.github.quota import Sample
from agent_runner.metrics import guestdisk, vmdisk
from agent_runner.metrics.cpu import Cpu
from agent_runner.metrics.device import DeviceValues
from agent_runner.metrics.memory import Judged
from agent_runner.metrics.parsers import GuestService
from agent_runner.metrics.session import SessionEntry
from agent_runner.metrics.workvm import WorkvmEntry
from agent_runner.sessions.gate import QueueState
from agent_runner.store.pool import PoolStats
from agent_runner.sync.http import LaneStats
from agent_runner.vm.capacity import Capacity
from agent_runner.workvm.manager import SlotState
from agent_runner.workvm.runremains import Reading

# VM states (02-data-model.md section 2.4 without `deleted`) and the ones in which the VM must answer its guest probe.
VM_STATES = ("pool", "assigning", "running", "stopping", "stopped")
PROBED_STATES = frozenset({"pool", "assigning", "running"})
SESSION_STATES = (
    "requested",
    "vm_assigning",
    "vm_ready",
    "sandbox_ready",
    "agent_starting",
    "prompt_delivering",
    "working",
    "idle",
    "suspended",
    "resuming",
    "stopping",
    "stopped",
    "failed",
)


@dataclass(frozen=True)
class DeviceEntry:
    values: DeviceValues
    capacity: Capacity
    hub_connected: bool
    sync_fatal: bool
    backlog: int
    counters: Mapping[str, float | None]
    """The device counters (`metrics.counters`); None for one whose value is not known yet (left out)."""
    held: int = 0
    """Items in the scope queues of the outbox (KOR-08), outside the backlog (KOR-10, AUD-02 NB-09)."""
    held_scopes: int = 0
    """Scopes whose queue waits (for a key of the needed epoch or a verified log head)."""
    vms_broken: int = 0
    """Workgroup VMs set aside after a failed restart, kept for the analysis (HOT-34, `runner.vm_broken`)."""
    threads: int | None = None
    """Threads of the daemon process (`threads.count`); None when not measured."""
    memory_bytes: int | None = None
    """Memory the daemon process costs its device now (`procmem.memory_bytes`); None when not measured."""
    run_remains: Reading | None = None
    """What ended test runs left on the device (`workvm.runremains`, ADR-5898); None while not known."""
    reports_run_remains: bool = False
    """The hub takes that reading in the device's sample (`report_run_remains`)."""


@dataclass(frozen=True)
class VmEntry:
    vm_id: str
    wg_id: str | None
    state: str
    probe_ok: bool | None  # None: not expected to run (stopping, stopped), no probe series
    cpu_ratio: float | None
    memory_bytes: int | None
    memory_limit_bytes: int
    disk_used_bytes: int | None
    disk_limit_bytes: int | None
    uptime_seconds: int | None
    net_rx_bytes: int | None
    net_tx_bytes: int | None
    sessions: Mapping[str, int]
    cpus: int | None = None
    """The vCPUs configured for the VM."""
    broken: bool = False
    """The VM was set aside after a failed restart (`runner.vm_broken`, HOT-34); its samples carry state `broken`."""
    memory: Judged | None = None
    """Memory inside the VM and its light (`agent_runner.metrics.memory`); None while the guest did not answer."""
    cpu: Cpu | None = None
    """CPU health inside the guest (CPU-HEALTH, `cpu.Tracker`): `unavailable` when a VM that must answer did not; None
    for a VM that is not expected to run (stopping, stopped)."""
    guest_services: Mapping[str, GuestService] = field(default_factory=dict)
    """Resident memory and threads of the guest services, as the guest reported them (HOT-55); empty without."""
    cordoned: bool = False
    """Closed for new sessions by an operator (`agent-runner vm cordon`, a requested `vm replace`;
    `records.cordoned`)."""
    disk: vmdisk.Judged | None = None
    """Free disk inside the VM against `VM_DISK_FREE_MIN_MIB` (`agent_runner.metrics.vmdisk`, ADR-539); None while
    the guest did not answer."""
    guest_disk: guestdisk.Reading = guestdisk.NOT_RUNNING_READING
    """The guest's root file system as its `GET /v1/metrics` reported it (#1865), or why there is none."""
    disk_host_probe: str = guestdisk.HOST_NOT_RUNNING
    """The status of the host's read of the VM's backing disk (`disk_used_bytes`)."""


@dataclass(frozen=True)
class Snapshot:
    wall: float
    at: datetime
    device: DeviceEntry
    vms: tuple[VmEntry, ...]
    sessions: tuple[SessionEntry, ...]
    workvms: tuple[WorkvmEntry, ...] = ()
    """The work VMs of the device (KOR-29, `agent_runner.metrics.workvm`)."""
    workvm_slots: SlotState | None = None
    """The work VM slots (ADR-059 addendum 4); None on a device without work VMs."""
    store: tuple[PoolStats, ...] = ()
    """The daemon's store connections per pool (HOT-40, `store.pool.stats`)."""
    starts: QueueState | None = None
    """The queue of session starts and resumes (HOT-42, `sessions.gate`); None before the session service exists."""
    github: Sample | None = None
    """GitHub's quota: requests by type of work, endpoint and outcome, per session, and the budgets per account
    (HOT-52, `github.quota`); None before the daemon's first GitHub request."""
    vm_queue: Mapping[str, Any] | None = None
    """The device's VM start queue (`admission.Admission.report`, VM-QUEUE); None when not read."""
    hub: tuple[LaneStats, ...] = ()
    """The lanes of the hub client (`sync.http.HubClient.stats`, c92f3ca0); empty while the device has none."""
