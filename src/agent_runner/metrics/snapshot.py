"""One sample of the device, its VMs and its sessions (02-data-model.md section 2.8 entities), the input of both
sinks (`textfile`, `outbox`)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from agent_runner.github.quota import Sample
from agent_runner.metrics.device import DeviceValues
from agent_runner.metrics.parsers import GuestService
from agent_runner.metrics.session import SessionEntry
from agent_runner.metrics.workvm import WorkvmEntry
from agent_runner.sessions.gate import QueueState
from agent_runner.store.pool import PoolStats
from agent_runner.vm.capacity import Capacity
from agent_runner.workvm.manager import SlotState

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
    counters: Mapping[str, float]
    held: int = 0
    """Items in the scope queues of the outbox (KOR-08), outside the backlog (KOR-10, AUD-02 NB-09)."""
    held_scopes: int = 0
    """Scopes whose queue waits (for a key of the needed epoch or a verified log head)."""
    vms_broken: int = 0
    """Workgroup VMs set aside after a failed restart, kept for the analysis (HOT-34, `runner.vm_broken`)."""
    threads: int | None = None
    """Threads of the daemon process (`threads.count`); None when not measured."""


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
    memory: VmMemory | None = None
    """The memory inside the VM as its guest sees it (ADR-364 addendum 1); None: the guest did not answer."""
    guest_services: Mapping[str, GuestService] = field(default_factory=dict)
    """Resident memory and threads of the guest services, as the guest reported them (HOT-55); empty without."""
    cordoned: bool = False
    """Closed for new sessions by an operator (`agent-runner vm cordon`, a requested `vm replace`;
    `records.cordoned`)."""


@dataclass(frozen=True)
class VmMemory:
    """The guest's view of its memory (`vm.room.memory_state` judges it with the placement's thresholds)."""

    available_bytes: int
    """`MemAvailable` of the guest."""
    reserve_bytes: int
    """What a placement leaves available at least (`vm.room.reserve_bytes`)."""
    state: str
    """`ok`, `low` (below the reserve or under pressure: no new session) or `critical`."""
    pressure: Mapping[str, float] = field(default_factory=dict)
    """PSI `mem_pressure_{some,full}_avg{10,60}` in percent; empty from a guest without them."""
    oom_kills: int | None = None
    swap_total_bytes: int | None = None
    swap_used_bytes: int | None = None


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
