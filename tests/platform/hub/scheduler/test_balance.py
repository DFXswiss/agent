"""U-HUB-scheduler (balance, ADR-626): a simulation of the three platform devices of 2026-12-04 through the real
`choose`, without an operator closing VMs.

The case: device A (36 cores, CPU bound 94 %) runs 47 sessions at 97 %, device B (36 cores) 35 sessions at 72 %,
device C (12 cores, bound 92 %, 32 GiB: three session VMs of 8 GiB) none. Every session costs 0.74 cores once it works
(A's figure: 47 sessions and their work VMs at 0.97 x 36 cores) and works two ticks after its placement; until then
it is a start in flight (`Candidate.starting`) and the reported load does not hold it. Each tick one new session of the
next of 14 workgroups arrives and the oldest session ends (the churn of the afternoon: A lost about 34 sessions in
13 minutes while B gained about 33). A runner places a session on a VM of its workgroup with room (at most 9 sessions
per VM: 4 vCPUs at 85 %, 05-runner.md section 3.3.2) or starts a VM in a free slot, else it refuses the session; the
hub then counts that device refused for the workgroup until its next heartbeat (KOR-14) and places the attempt again.
A runner over its CPU bound reports no free slot (`vm.capacity.compute`). VMs without sessions stop (idle stop).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from agent_hub.scheduler.core import Candidate, Capacity, NoPlacement, Placement, Vm, choose

A, B, C = (f"01900000-0000-7000-8000-00000000000{name}" for name in "abc")
LOAD_PER_SESSION = 74
"""Centi-cores one working session costs (with its work VMs)."""
START_TICKS = 2
VM_SESSIONS = 9
VM_MIB = 8192 + 208
VM_BASE_MIB = 512
SESSION_MIB = 640
WORKGROUPS = [f"wg-{n:02d}" for n in range(14)]


@dataclass(frozen=True)
class Host:
    device_id: str
    cpus: int
    bound: int
    slots: int


HOSTS = (Host(A, 36, 94, 59), Host(B, 36, 94, 59), Host(C, 12, 92, 3))


@dataclass
class Session:
    device_id: str
    wg: str
    placed: int


@dataclass
class World:
    sessions: list[Session] = field(default_factory=list)
    refused: set[tuple[str, str]] = field(default_factory=set)
    """(device, workgroup) refused since the device's last heartbeat."""
    vm_starts: int = 0
    refusals: int = 0
    waiting: int = 0

    def on(self, device_id: str, wg: str | None = None) -> list[Session]:
        return [s for s in self.sessions if s.device_id == device_id and (wg is None or s.wg == wg)]

    def vms(self, device_id: str, wg: str) -> int:
        return -(-len(self.on(device_id, wg)) // VM_SESSIONS)

    def slots_used(self, device_id: str) -> int:
        return sum(self.vms(device_id, wg) for wg in WORKGROUPS)

    def memory_free_mib(self, host: Host) -> int:
        """The host RAM above the reserve really free: each VM uses its guest base and its sessions (about 11 GB on
        the host for a VM of about 17 sessions, 2026-12-04), not the 8 GiB it was given."""
        used = sum(
            self.vms(host.device_id, wg) * VM_BASE_MIB + len(self.on(host.device_id, wg)) * SESSION_MIB
            for wg in WORKGROUPS
        )
        return max(host.slots * VM_MIB - used, 0)

    def load_pct(self, host: Host, tick: int) -> int:
        """The reported 1-minute load per core: the sessions that work (not the starts in flight)."""
        working = sum(1 for s in self.on(host.device_id) if tick - s.placed >= START_TICKS)
        return -(-working * LOAD_PER_SESSION // host.cpus)

    def candidate(self, host: Host, wg: str, tick: int) -> Candidate:
        load = self.load_pct(host, tick)
        stale = any(device == host.device_id for device, _wg in self.refused)
        free = 0 if load > host.bound or stale else host.slots - self.slots_used(host.device_id)
        capacity = Capacity(
            vm_memory_budget_mib=host.slots * VM_MIB,
            vm_slots_total=host.slots,
            vm_slots_free=free,
            optional={
                "cpus": host.cpus,
                "cpu_load_pct": load,
                "cpu_load_max_pct": host.bound,
                "memory_free_mib": self.memory_free_mib(host),
            },
        )
        own = self.on(host.device_id, wg)
        vms = tuple(
            Vm(f"vm-{host.device_id[-1]}-{wg}-{n}", "running", len(own[n * VM_SESSIONS : (n + 1) * VM_SESSIONS]))
            for n in range(self.vms(host.device_id, wg))
        )
        return Candidate(
            device_id=host.device_id,
            online=True,
            capacity=capacity,
            vms=vms,
            refused=(host.device_id, wg) in self.refused,
            starting=sum(1 for s in self.on(host.device_id) if tick - s.placed < START_TICKS),
        )

    def accepts(self, host: Host, wg: str, tick: int) -> bool:
        """The runner's own check: a VM of the workgroup with room, else a new VM in a free slot while the CPU is
        within its bound (the device admission)."""
        own = len(self.on(host.device_id, wg))
        if self.vms(host.device_id, wg) * VM_SESSIONS > own:
            return True
        return self.slots_used(host.device_id) < host.slots and self.load_pct(host, tick) <= host.bound

    def place(self, wg: str, tick: int, decide: Callable[[list[Candidate]], object]) -> str | None:
        for _attempt in range(len(HOSTS) + 1):
            decision = decide([self.candidate(host, wg, tick) for host in HOSTS])
            if not isinstance(decision, Placement):
                assert isinstance(decision, NoPlacement)
                break
            host = next(item for item in HOSTS if item.device_id == decision.device_id)
            if self.accepts(host, wg, tick):
                if len(self.on(host.device_id, wg)) % VM_SESSIONS == 0:
                    self.vm_starts += 1
                self.sessions.append(Session(host.device_id, wg, tick))
                return host.device_id
            self.refusals += 1
            self.refused.add((host.device_id, wg))
        self.waiting += 1
        return None


@dataclass(frozen=True)
class Result:
    trace: tuple[str | None, ...]
    loads: dict[str, list[int]]
    sessions: dict[str, int]
    vm_starts: int
    refusals: int
    waiting: int

    def worst_overshoot(self, since: int) -> int:
        """The largest load over its bound of any device from tick `since` on (negative: always under)."""
        return max(load - host.bound for host in HOSTS for load in self.loads[host.device_id][since:])

    def imbalanced_ticks(self, since: int) -> int:
        """Ticks from `since` on in which a device ran over its bound while another had 20 points of headroom."""
        count = 0
        for tick in range(since, len(self.loads[A])):
            over = [self.loads[h.device_id][tick] - h.bound for h in HOSTS]
            if max(over) > 0 and min(over) <= -20:
                count += 1
        return count


def simulate(decide: Callable[[list[Candidate]], object] = choose, ticks: int = 120) -> Result:
    world = World()
    # the state of 15:39: A 47 sessions, B 35, C none, spread over the workgroups, all working
    for n in range(47):
        world.sessions.append(Session(A, WORKGROUPS[n % 14], -START_TICKS - 100 + n))
    for n in range(35):
        world.sessions.append(Session(B, WORKGROUPS[n % 10], -START_TICKS - 100 + n))
    world.sessions.sort(key=lambda s: s.placed)
    trace: list[str | None] = []
    loads: dict[str, list[int]] = {host.device_id: [] for host in HOSTS}
    for tick in range(ticks):
        world.refused.clear()  # every device reports again each tick (heartbeat)
        world.sessions.pop(0)  # the oldest session ends
        trace.append(world.place(WORKGROUPS[tick % len(WORKGROUPS)], tick, decide))
        for host in HOSTS:
            loads[host.device_id].append(world.load_pct(host, tick + START_TICKS))
    return Result(
        tuple(trace),
        loads,
        {host.device_id: len(world.on(host.device_id)) for host in HOSTS},
        world.vm_starts,
        world.refusals,
        world.waiting,
    )


def test_the_three_devices_balance_without_an_operator() -> None:
    result = simulate()
    # A starts over its bound: the first new sessions go to the idle small device, then to B, none to A
    assert result.trace[:3] == (C, C, C)
    assert A not in result.trace[:5]
    # after the first 30 ticks no device runs over its bound while another has 20 points of headroom
    assert result.imbalanced_ticks(30) == 0
    # and none runs far over its bound (the old order let one device reach 140 %)
    assert result.worst_overshoot(30) <= 2
    # the small device takes work up to its three VMs, and nothing waits
    assert result.sessions[C] > 0
    assert result.waiting == 0


def test_the_simulation_is_deterministic() -> None:
    assert simulate() == simulate()


def test_the_simulation_without_cpu_in_the_order_overloads_one_device() -> None:
    """The same world, placed by an order without any CPU input (free RAM, then the level; the CPU only through the
    runner's free slots, which it reports as 0 over its bound). It stands in for the order before ADR-626; the ADR's
    "Order before" column was measured with the `core.py` of develop at the base of the change."""

    def ram_then_level(found: list[Candidate]) -> object:
        blind = [
            Candidate(
                device_id=item.device_id,
                online=item.online,
                capacity=Capacity(
                    vm_memory_budget_mib=item.capacity.vm_memory_budget_mib,
                    vm_slots_total=item.capacity.vm_slots_total,
                    vm_slots_free=item.capacity.vm_slots_free,
                    optional={"memory_free_mib": item.capacity.host_free_mib},
                ),
                vms=item.vms,
                refused=item.refused,
            )
            for item in found
        ]
        return choose(blind)

    blind = simulate(ram_then_level)
    assert blind.imbalanced_ticks(30) > simulate().imbalanced_ticks(30)
