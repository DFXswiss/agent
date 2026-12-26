"""U-HUB-scheduler (balance, ADR-819): the three platform devices of 2026-12-04 through the real `choose`, placed by
their stored load score alone. It is the successor of the simulation of ADR-626 and runs the same world.

Its candidates carry no occupancy (every `Candidate.occupancy` is 0), so it shows the load-score part of the order on
its own - what decides between devices of equal occupancy since ADR-1452. The occupancy part, the spread of a burst and
the measured distributions before and after are in `test_symmetric.py`.

The case: device A (36 cores) runs 47 sessions at 97 % CPU, device B (36 cores) 35 sessions at 72 %, device C
(12 cores, 32 GiB: three session VMs of 8 GiB) none. Every session costs 0.74 cores once it works (A's figure: 47
sessions and their work VMs at 0.97 x 36 cores) and works two ticks after its placement. A tick is one heartbeat
interval of 15 seconds: at its start every device measures its CPU use and RAM use and the hub stores the score, the
larger of the two (`score`); every session placed within the tick sees these stored scores. Each tick one new session
of the next of 14 workgroups arrives and the oldest session ends. A runner places a session on a VM of its workgroup
with room (at most 9 sessions per VM) or starts a VM in a free slot, else it refuses the session - the room is
physically not there; the hub then counts that device refused for the workgroup and without a free slot until its next
heartbeat (ADR-819 section 5 point 7) and places the attempt again.

The simulation asserts the rule as it is (ADR-819 sections 4 and 7, with section 5 point 8 of ADR-910: the small device
without a free slot is not eligible while another device has one): at every placement the eligible device with the
lowest stored score takes the session, the smallest device ID among equal scores, and a burst within one interval
lands on one device because nothing corrects the stored score between two measurements.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from agent_hub.scheduler.core import Candidate, Capacity, Load, NoPlacement, Placement, Vm, choose, score

A, B, C = (f"01900000-0000-7000-8000-00000000000{name}" for name in "abc")
LOAD_PER_SESSION = 74
"""Centi-cores one working session costs (with its work VMs)."""
START_TICKS = 2
VM_SESSIONS = 9
VM_MIB = 8192 + 208
VM_BASE_MIB = 512
SESSION_MIB = 640
WORKGROUPS = [f"wg-{n:02d}" for n in range(14)]
NOW = datetime(2026, 12, 4, 15, 39, 0, tzinfo=UTC)
"""The hub's clock of every decision: each tick's scores are measured at it, so they are fresh."""


def roomy(candidates: list[Candidate]) -> tuple[str, ...]:
    """The eligibility, written out a second time: room for the session and not refused (ADR-819 section 5), and of
    those only the ones without a strain while one of them has none (ADR-910: here a device whose free RAM is short)."""
    found = [item for item in candidates if item.fit().level > 0 and not item.refused]
    free = [item for item in found if item.capacity.host_free_mib * 10 >= item.capacity.vm_memory_budget_mib]
    return tuple(item.device_id for item in (free or found))


@dataclass(frozen=True)
class Host:
    device_id: str
    cpus: int
    slots: int


HOSTS = (Host(A, 36, 59), Host(B, 36, 59), Host(C, 12, 3))


@dataclass
class Session:
    device_id: str
    wg: str
    placed: int


@dataclass(frozen=True)
class Step:
    """One decision: the stored scores it saw, the devices that were eligible and the device it chose."""

    scores: dict[str, int]
    eligible: tuple[str, ...]
    chosen: str | None


@dataclass
class World:
    sessions: list[Session] = field(default_factory=list)
    stored: dict[str, int] = field(default_factory=dict)
    """The stored score of every device: its measurement at the start of the tick."""
    refused: set[tuple[str, str]] = field(default_factory=set)
    """(device, workgroup) refused since the device's last heartbeat."""
    steps: list[Step] = field(default_factory=list)
    vm_starts: int = 0
    refusals: int = 0
    waiting: int = 0

    def on(self, device_id: str, wg: str | None = None) -> list[Session]:
        return [s for s in self.sessions if s.device_id == device_id and (wg is None or s.wg == wg)]

    def vms(self, device_id: str, wg: str) -> int:
        return -(-len(self.on(device_id, wg)) // VM_SESSIONS)

    def slots_used(self, device_id: str) -> int:
        return sum(self.vms(device_id, wg) for wg in WORKGROUPS)

    def cpu_use_pct(self, host: Host, tick: int) -> int:
        """The busy share of all cores: the sessions that work (not the ones still starting), at most 100."""
        working = sum(1 for s in self.on(host.device_id) if tick - s.placed >= START_TICKS)
        return min(-(-working * LOAD_PER_SESSION // host.cpus), 100)

    def memory_use_pct(self, host: Host) -> int:
        """The RAM in use: each VM uses its guest base and its sessions (about 11 GB on the host for a VM of about
        17 sessions, 2026-12-04), not the 8 GiB it was given."""
        used = sum(
            self.vms(host.device_id, wg) * VM_BASE_MIB + len(self.on(host.device_id, wg)) * SESSION_MIB
            for wg in WORKGROUPS
        )
        return min(used * 100 // (host.slots * VM_MIB), 100)

    def measure(self, tick: int) -> None:
        """Every device reports (heartbeat): the hub stores its score, and a refusal no longer holds."""
        self.refused.clear()
        self.stored = {host.device_id: score(self.cpu_use_pct(host, tick), self.memory_use_pct(host)) for host in HOSTS}

    def candidate(self, host: Host, wg: str) -> Candidate:
        free_mib = (host.slots - self.slots_used(host.device_id)) * VM_MIB
        capacity = Capacity(
            vm_memory_budget_mib=host.slots * VM_MIB,
            sessions_per_vm=VM_SESSIONS,
            optional={"memory_measured_free_mib": free_mib, "memory_free_mib": free_mib},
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
            refused=any(device == host.device_id for device, _wg in self.refused),
            load=Load(score=self.stored[host.device_id], measured_at=NOW),
            session_memory_mib=VM_MIB,
        )

    def accepts(self, host: Host, wg: str) -> bool:
        """The runner's own check, physical room only: a VM of the workgroup with room, else a free slot for a new
        one. It compares nothing with a bound of its own (ADR-819 section 8)."""
        own = len(self.on(host.device_id, wg))
        return self.vms(host.device_id, wg) * VM_SESSIONS > own or self.slots_used(host.device_id) < host.slots

    def place(self, wg: str, tick: int) -> str | None:
        for _attempt in range(len(HOSTS) + 1):
            candidates = [self.candidate(host, wg) for host in HOSTS]
            decision = choose(candidates, now=NOW)
            eligible = roomy(candidates)
            if not isinstance(decision, Placement):
                assert isinstance(decision, NoPlacement)
                self.steps.append(Step(dict(self.stored), eligible, None))
                break
            self.steps.append(Step(dict(self.stored), eligible, decision.device_id))
            host = next(item for item in HOSTS if item.device_id == decision.device_id)
            if self.accepts(host, wg):
                if len(self.on(host.device_id, wg)) % VM_SESSIONS == 0:
                    self.vm_starts += 1
                self.sessions.append(Session(host.device_id, wg, tick))
                return host.device_id
            self.refusals += 1
            self.refused.add((host.device_id, wg))
        self.waiting += 1
        return None


def start() -> World:
    """The state of 15:39: A 47 sessions, B 35, C none, spread over the workgroups, all working."""
    world = World()
    for n in range(47):
        world.sessions.append(Session(A, WORKGROUPS[n % 14], -START_TICKS - 100 + n))
    for n in range(35):
        world.sessions.append(Session(B, WORKGROUPS[n % 10], -START_TICKS - 100 + n))
    world.sessions.sort(key=lambda s: s.placed)
    return world


@dataclass(frozen=True)
class Result:
    trace: tuple[str | None, ...]
    steps: tuple[Step, ...]
    scores: tuple[dict[str, int], ...]
    """The stored scores of every tick."""
    sessions: dict[str, int]
    vm_starts: int
    refusals: int
    waiting: int


def simulate(ticks: int = 120, per_tick: int = 1) -> Result:
    world = start()
    trace: list[str | None] = []
    scores: list[dict[str, int]] = []
    arrived = 0
    for tick in range(ticks):
        world.measure(tick)
        scores.append(dict(world.stored))
        for _ in range(per_tick):
            world.sessions.pop(0)  # the oldest session ends
            trace.append(world.place(WORKGROUPS[arrived % len(WORKGROUPS)], tick))
            arrived += 1
    return Result(
        tuple(trace),
        tuple(world.steps),
        tuple(scores),
        {host.device_id: len(world.on(host.device_id)) for host in HOSTS},
        world.vm_starts,
        world.refusals,
        world.waiting,
    )


def lowest(step: Step) -> str:
    """The rule, written out a second time: the eligible device with the lowest stored score, then the smallest ID."""
    return min(step.eligible, key=lambda device_id: (step.scores[device_id], device_id))


def test_the_case_starts_with_the_scores_of_adr_626() -> None:
    """A 97 %, B 72 %, C 12 % in ADR-626's table; here C is still empty: 97, 72 and 0."""
    world = start()
    world.measure(0)
    assert world.stored == {A: 97, B: 72, C: 0}
    assert world.place(WORKGROUPS[0], 0) == C


def test_the_lowest_stored_score_wins_at_every_tick() -> None:
    result = simulate()
    assert len(result.steps) >= 120
    for step in result.steps:
        assert step.chosen is not None
        assert step.chosen == lowest(step)
    # every device was the least loaded one at some tick, and took sessions then
    assert set(result.trace) == {A, B, C}
    # nothing waits, and the runner refused nothing the hub could have known: the room was reported
    assert (result.waiting, result.refusals) == (0, 0)


def test_the_most_loaded_device_takes_nothing_while_another_is_lower() -> None:
    result = simulate()
    for step in result.steps:
        highest = max(step.scores[device_id] for device_id in step.eligible)
        if len({step.scores[device_id] for device_id in step.eligible}) > 1:
            assert step.chosen is not None
            assert step.scores[step.chosen] < highest
    # A at 97 % gets no session until its score is the lowest
    first_on_a = result.trace.index(A)
    assert all(step.scores[A] > step.scores[step.chosen or A] for step in result.steps[:first_on_a])


def test_the_simulation_is_deterministic() -> None:
    assert simulate() == simulate()


def test_a_burst_within_one_interval_lands_on_one_device() -> None:
    """ADR-819 section 7, as it is: the stored scores do not move between two measurements and the hub adds nothing
    for the sessions it just placed, so every session of the interval goes to the device with the lowest score - here
    17 sessions of one workgroup on the device of 12 cores, which is then at 100 %."""
    world = start()
    world.measure(0)
    wg = WORKGROUPS[0]
    placed = [world.place(wg, 0) for _ in range(17)]
    assert placed == [C] * 17
    assert {step.scores[C] for step in world.steps} == {0}  # the same stored score for every one of them
    assert world.vm_starts == 2  # nine sessions per VM: the RAM of two of its three VMs
    # the next measurement does not show them: a session adds CPU only once it works
    world.measure(1)
    assert world.stored[C] < 72
    assert world.place(wg, 1) == C
    # once they work the device of 12 cores is full; the score cannot exceed 100
    world.measure(START_TICKS)
    assert world.cpu_use_pct(HOSTS[2], START_TICKS) == 100
    assert world.stored == {A: 97, B: 72, C: 100}
    assert world.place(wg, START_TICKS) == B


def test_a_device_without_room_is_no_candidate_and_the_burst_goes_on_elsewhere() -> None:
    """What bounds a burst is the room: the small device has RAM for three VMs, so the sessions of a fourth workgroup
    go to the next lowest score - the hub knows the free RAM from the report and nothing is refused."""
    world = start()
    world.measure(0)
    placed = [world.place(wg, 0) for wg in WORKGROUPS[:5]]
    assert placed == [C, C, C, B, B]
    assert (world.refusals, world.waiting) == (0, 0)
    assert [step.eligible for step in world.steps] == [(A, B, C)] * 3 + [(A, B)] * 2


def test_a_refusal_holds_until_the_next_report() -> None:
    """A device that refuses a session for lack of room is no candidate for any workgroup
    until its next heartbeat; then it is judged from its report like every other device."""
    world = start()
    world.measure(0)
    world.refused.add((C, WORKGROUPS[0]))
    assert world.place(WORKGROUPS[0], 0) == B  # the refused workgroup: C is no candidate
    assert world.place(WORKGROUPS[1], 0) == B  # another workgroup: the same
    world.measure(1)
    assert world.place(WORKGROUPS[0], 1) == C
