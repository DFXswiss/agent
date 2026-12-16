"""The device's one admission for every kind of VM (`agent_runner.admission`; 05-runner.md section 3.8,
16-ci-runners.md section 6.6): only what is physically free is admitted, no fixed share for any kind, and when kinds
compete the one with the fewest active instances goes first, on a tie the older request."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner import admission
from agent_runner.admission import CI, MACOS_VMS_MAX, SESSION, WORK, Admission, Demand, Device, Ticket, Verdict

VM = 8192


async def idle() -> float:
    return 0.0


def counting(value: int) -> Callable[[], Awaitable[int]]:
    async def count() -> int:
        return value

    return count


def gate_at(now: list[float], **active: int) -> Admission:
    gate = Admission(cpu_load=idle, clock=lambda: now[0])
    for key, value in active.items():
        gate.counters[key] = counting(value)
    return gate


def judge(gate: Admission, demand: Demand, device: Device, own: Ticket | None = None) -> Verdict:
    return asyncio.run(gate.judge(demand, device, own))


def test_the_example_of_the_client_the_kind_with_fewer_active_goes_first() -> None:
    """80 % of the device run CI; a new session and a new CI runner wait for the one place that becomes free: the
    session goes first (no session is active, eight CI VMs are), even though the CI request came first."""
    now = [100.0]
    gate = gate_at(now, session=0, ci=8)

    async def body() -> tuple[Verdict, Verdict]:
        async with gate.waits(CI, VM) as ci:
            now[0] += 1
            async with gate.waits(SESSION, VM) as session:
                place = Device(free_mib=VM)  # room for one more VM
                return await gate.judge(Demand(CI, VM), place, ci), await gate.judge(
                    Demand(SESSION, VM), place, session
                )

    assert asyncio.run(body()) == (Verdict(False, "turn"), Verdict(True))


def test_one_kind_alone_may_fill_the_device() -> None:
    """No fixed share, CI included: with only CI demand, CI takes everything that is free."""
    gate = gate_at([0.0], ci=40)
    assert judge(gate, Demand(CI, 120_000), Device(free_mib=120_000)) == Verdict(True)
    assert judge(gate, Demand(WORK, 120_000), Device(free_mib=120_000)) == Verdict(True)
    assert judge(gate, Demand(CI, 120_001), Device(free_mib=120_000)) == Verdict(False, "memory")


def test_on_a_tie_the_older_request_goes_first_and_room_for_both_admits_both() -> None:
    now = [0.0]
    gate = gate_at(now, session=2, work=2)

    async def body() -> list[Verdict]:
        async with gate.waits(WORK, VM) as work:
            now[0] += 5
            async with gate.waits(SESSION, VM) as session:
                one = Device(free_mib=VM)
                two = Device(free_mib=2 * VM)
                return [
                    await gate.judge(Demand(SESSION, VM), one, session),  # the work request is older
                    await gate.judge(Demand(WORK, VM), one, work),
                    await gate.judge(Demand(SESSION, VM), two, session),  # room for both: nobody waits for nothing
                ]

    assert asyncio.run(body()) == [Verdict(False, "turn"), Verdict(True), Verdict(True)]
    assert gate.tickets == []


def test_within_ci_the_same_rule_holds_between_organisations_and_classes() -> None:
    now = [0.0]
    gate = gate_at(now, ci=5, **{"ci/org-a": 4, "ci/org-b": 1})

    async def body() -> tuple[Verdict, Verdict, Verdict]:
        async with gate.waits(CI, VM, group="ci/org-a") as first:
            now[0] += 1
            async with gate.waits(CI, VM, group="ci/org-b") as second:
                place = Device(free_mib=VM)
                return (
                    await gate.judge(Demand(CI, VM, group="ci/org-a"), place, first),
                    await gate.judge(Demand(CI, VM, group="ci/org-b"), place, second),
                    await gate.judge(Demand(CI, VM), place),  # no group: the queue of the kind keeps the order
                )

    assert asyncio.run(body()) == (Verdict(False, "turn"), Verdict(True), Verdict(True))


def test_a_refusal_names_the_disk_only_when_the_caller_measured_it() -> None:
    """dfx26001, 2026-12-15: a work VM's admission passes no disk figure (its disk quota is checked apart), and the wait
    log read `disk_free_gib=0` while 119 GiB were free. The refusal names the disk only when it was measured."""
    gate = gate_at([0.0])
    work = judge(gate, Demand(WORK, 8400), Device(free_mib=5286))
    assert (work.reason, dict(work.numbers)) == ("memory", {"free_mib": 5286, "need_mib": 8400})
    disk = judge(gate, Demand(WORK, 1, disk_gib=50), Device(free_mib=8, disk_free_gib=49))
    assert dict(disk.numbers) == {"free_mib": 8, "need_mib": 1, "disk_free_gib": 49}
    empty = judge(gate, Demand(WORK, 1, disk_gib=1), Device(free_mib=8, disk_free_gib=0))
    assert (empty.reason, dict(empty.numbers)["disk_free_gib"]) == ("disk", 0)


def test_only_what_is_physically_free_is_admitted() -> None:
    gate = gate_at([0.0])
    assert judge(gate, Demand(WORK, 1, disk_gib=50), Device(free_mib=8, disk_free_gib=49)) == Verdict(False, "disk")
    assert judge(gate, Demand(SESSION, 1, disk_gib=50), Device(free_mib=8, disk_free_gib=50)).admitted
    assert judge(gate, Demand(CI, 1, macos=True), Device(free_mib=8, macos_vms=MACOS_VMS_MAX - 1)).admitted
    full = Device(free_mib=8, macos_vms=MACOS_VMS_MAX)
    assert judge(gate, Demand(CI, 1, macos=True), full) == Verdict(False, "macos")
    assert MACOS_VMS_MAX == 2

    async def busy() -> float:
        return 0.9

    gate.cpu_load, gate.cpu_load_max = busy, 0.85
    refused = judge(gate, Demand(WORK, 1), Device(free_mib=8))
    assert (refused.admitted, refused.reason, dict(refused.numbers)) == (
        False, "cpu", {"load_pct": 90, "max_pct": 85, "source": "load"},
    )  # fmt: skip
    assert gate.refusals[WORK] == refused
    # the heartbeat no longer reports that load with a verdict of the runner's own (ADR-819 section 8)
    assert not hasattr(gate, "cpu_within")


class Store:
    """Records the statements of the mirror; `broken` makes the connection fail."""

    def __init__(self, *, broken: bool = False) -> None:
        self.statements: list[tuple[str, tuple[Any, ...]]] = []
        self.broken = broken

    @contextlib.asynccontextmanager
    async def connection(self) -> AsyncIterator[Any]:
        if self.broken:
            raise OSError("down")

        async def execute(query: str, params: tuple[Any, ...] = ()) -> None:
            self.statements.append((query.split(maxsplit=1)[0], params))

        yield SimpleNamespace(execute=execute)


def test_a_refused_session_keeps_its_age_until_it_starts_or_its_hold_ends() -> None:
    now = [10.0]
    gate = gate_at(now, session=0, work=3)
    store = Store()
    gate.store = store

    async def body() -> list[Any]:
        await gate.refused(SESSION, VM)
        first = gate.hold(SESSION)
        now[0] += 60
        await gate.refused(SESSION, VM)  # the hub's next attempt is refused again: still the first refusal's age
        held = gate.hold(SESSION)
        ahead = await gate.ahead_mib(Demand(WORK, VM))  # a new work VM leaves the session its room
        summary = await gate.summary()
        await gate.started(SESSION)
        await gate.started(SESSION)  # nothing held any more
        await gate.refused(SESSION, VM)
        now[0] += admission.REFUSAL_HOLD_S
        return [first is held, held.since if held else None, ahead, summary, gate.hold(SESSION), await gate.waiting()]

    found = asyncio.run(body())
    assert found == [True, 10.0, VM, {SESSION: (0, 1), WORK: (3, 0), CI: (0, 0)}, None, {}]
    assert [statement for statement, _params in store.statements].count("INSERT") == 3


def test_a_placement_without_a_new_vm_ends_the_hold_and_boots_nothing() -> None:
    """VM-QUEUE with Release 44: a session placed on a running VM ends its task's hold (`placed`), but holds no core
    and counts no admission - only `started` (a VM that boots) does both."""
    now = [10.0]
    gate = gate_at(now, session=0, work=0)

    async def body() -> tuple[Any, ...]:
        await gate.refused(SESSION, VM)
        held = gate.hold(SESSION) is not None
        await gate.placed(SESSION)
        return held, gate.hold(SESSION), gate.starting(), len(gate.admitted)

    assert asyncio.run(body()) == (True, None, 0.0, 0)
    gate.store = Store(broken=True)
    asyncio.run(gate.refused(SESSION, VM))  # the mirror is for display only
    asyncio.run(Admission(cpu_load=idle).mirror())  # no store: nothing to mirror


def measured(idle_cores: float, cores: int = 36) -> Callable[[], Awaitable[admission.CpuSample]]:
    """A CPU measurement with `idle_cores` idle; counts how often it is taken."""

    async def sample() -> admission.CpuSample:
        sample.calls += 1  # type: ignore[attr-defined]
        return admission.CpuSample(idle_cores, cores, "top")

    sample.calls = 0  # type: ignore[attr-defined]
    return sample


def test_the_cpu_is_judged_by_idle_cores_not_by_the_load_average() -> None:
    """Release 44, 02:18 UTC: 36 cores, load 38.1 (over the bound of 34), but 18 % idle - 6.5 cores. The load average
    refused every start; the idle cores admit them: a session needs 1 core, a work VM the host's reserve (2 cores of
    36 at the default bound) and 1 core for a session's start above that."""
    now = [0.0]
    gate = Admission(cpu_load_max=34 / 36, clock=lambda: now[0], cpu_sample=measured(6.5))
    assert asyncio.run(gate.cpu_ok(SESSION)) is True
    assert asyncio.run(gate.cpu_ok(WORK)) is True
    numbers = asyncio.run(gate.cpu_numbers(WORK))
    assert numbers == {
        "idle_cores": 6.5,
        "starting_cores": 0.0,
        "reserve_cores": 3.0,
        "need_cores": 1.0,
        "cores": 36,
        "source": "top",
    }
    gate.cpu_sample, gate.sample = measured(3.5), None
    assert (asyncio.run(gate.cpu_ok(SESSION)), asyncio.run(gate.cpu_ok(WORK))) == (True, False)  # work VMs wait first
    gate.cpu_sample, gate.sample = measured(0.5), None
    assert asyncio.run(gate.cpu_ok(SESSION)) is False  # no core idle at all


@pytest.mark.parametrize("percent", [100, 150, 400])
def test_a_bound_of_100_percent_or_more_keeps_no_reserve_but_the_session_core(percent: int) -> None:
    """`CPU_LOAD_MAX_PERCENT` above 100 (the host's workaround of Release 44) means no reserve - never a negative one,
    which would admit work VMs on no idle core and take the core a session's start needs."""
    gate = Admission(cpu_load_max=percent / 100, clock=lambda: 0.0, cpu_sample=measured(1.5))
    assert asyncio.run(gate.cpu_numbers(WORK))["reserve_cores"] == admission.SESSION_CORES
    assert (asyncio.run(gate.cpu_ok(SESSION)), asyncio.run(gate.cpu_ok(WORK))) == (True, False)


def test_a_vm_no_request_waited_for_holds_its_boot_cores_too() -> None:
    """A warm pool clone (`booting`) holds `START_CORES` like an admitted VM, and leaves the holds of sessions alone."""
    gate = Admission(cpu_load_max=1.0, clock=lambda: 0.0, cpu_sample=measured(2.5))

    async def body() -> tuple[bool, bool, int]:
        await gate.refused(SESSION, VM)
        before = await gate.cpu_ok(SESSION)
        gate.booting()
        gate.booting()
        return before, await gate.cpu_ok(SESSION), len(gate.live())

    assert asyncio.run(body()) == (True, False, 1)
    assert gate.starting() == 2 * admission.START_CORES


def test_waiting_requests_are_admitted_one_by_one_with_the_ones_just_started() -> None:
    """Release 44, 02:13:54: after 13 minutes of silence four starts in three seconds. Every VM admitted holds a core
    for `START_S` (it boots), so on one measurement of 5.5 idle cores the work VMs are admitted one by one - here two,
    the third waits - and a session still gets one; after `START_S` the cores are counted free again. One measurement
    serves `CPU_SAMPLE_S`."""
    now = [0.0]
    sample = measured(5.5)
    gate = Admission(cpu_load_max=34 / 36, clock=lambda: now[0], cpu_sample=sample)

    async def body() -> list[bool]:
        found = []
        for _ in range(3):
            admitted = await gate.cpu_ok(WORK)
            found.append(admitted)
            if admitted:
                await gate.started(WORK)
        found.append(await gate.cpu_ok(SESSION))
        return found

    assert asyncio.run(body()) == [True, True, False, True]
    assert sample.calls == 1  # type: ignore[attr-defined]
    assert gate.starting() == 2 * admission.START_CORES
    now[0] += admission.START_S
    assert gate.starting() == 0.0
    assert asyncio.run(gate.cpu_ok(WORK)) is True
    assert sample.calls == 2  # type: ignore[attr-defined]


def test_a_kept_place_waits_with_its_first_age_and_the_estimate_follows_the_admissions() -> None:
    """A request that keeps the place of an earlier one of its task waits with that age (`since`); the estimate is
    the place times the mean interval of the admissions of its kind in the last half hour - over the time since the
    daemon started when that is shorter - and None when none was admitted."""
    now = [100.0]
    gate = gate_at(now)

    async def body() -> list[Any]:
        async with gate.waits(WORK, VM, since=40.0) as kept:
            ages = [now[0] - kept.since]
        await gate.started(WORK)
        await gate.started(SESSION)
        now[0] = 400.0  # 300 s since the daemon started, two admissions, one of them of `work`
        early = gate.estimate_s(WORK, 3)
        now[0] = 100.0 + admission.RATE_WINDOW_S + 1
        return [ages, early, gate.estimate_s(WORK, 1), gate.estimate_s(CI, 1)]

    assert asyncio.run(body()) == [[60.0], (900.0, 1, 300.0), (None, 0, 1800.0), (None, 0, 1800.0)]


def test_the_longest_wait_per_kind() -> None:
    now = [100.0]
    gate = gate_at(now)

    async def body() -> dict[str, float]:
        async with gate.waits(WORK, VM), gate.waits(WORK, VM):
            await gate.refused(SESSION, VM)
            now[0] += 100
            async with gate.waits(CI, VM):
                return gate.oldest_wait()

    assert asyncio.run(body()) == {WORK: 100.0, SESSION: 100.0, CI: 0.0}
    assert gate.oldest_wait() == {SESSION: 100.0}  # the session's hold stays until its next attempt


def test_the_host_cpu_sample_from_top_or_the_load_average() -> None:
    """`top -l 2`: the idle share of the last sample times the cores; without it - another system, a failing or slow
    probe, an output it does not know - the cores less the 1-minute load."""
    top = ("sh", "-c", "printf 'CPU usage: 9.0%% user, 9.0%% sys, 50.00%% idle\\nCPU usage: 45.0%% user, "
           "37.0%% sys, 18.00%% idle\\n'")  # fmt: skip
    cores, load = (lambda: 36), (lambda: (38.1, 30.0, 20.0))
    assert asyncio.run(admission.host_cpu_sample(top, cores, load)) == admission.CpuSample(6.48, 36, "top")
    fallback = admission.CpuSample(0.0, 36, "load")
    assert asyncio.run(admission.host_cpu_sample(("false",), cores, load)) == fallback
    assert asyncio.run(admission.host_cpu_sample(("/nonexistent/top",), cores, load)) == fallback
    assert asyncio.run(admission.host_cpu_sample(("sleep", "5"), cores, load, timeout=0.1)) == fallback
    assert asyncio.run(admission.host_cpu_sample(("echo", "nothing"), lambda: None, lambda: (0.5, 0, 0))) == (
        admission.CpuSample(0.5, 1, "load")
    )


def test_one_admission_per_device_with_its_cpu_bound() -> None:
    context = SimpleNamespace(config=SimpleNamespace(cpu_load_max_percent=70))
    gate = admission.of(context)
    assert admission.of(context) is gate
    assert gate.cpu_load_max == 0.7
    assert gate.pending() == 0
    # without the setting about 1-2 cores stay free for macOS, the runner and the VMs' input and output
    assert admission.cpu_load_max(None, lambda: 16) == 14 / 16
    assert admission.of(SimpleNamespace(config=SimpleNamespace(cpu_load_max_percent=None))).cpu_load_max < 1
    assert asyncio.run(admission.host_cpu_load()) >= 0.0
