"""The VM start queue of the device's admission for the hub (VM-QUEUE, `agent_runner.admission.Admission.report`;
08-monitoring.md section 4.2): every waiting request and hold with its task, size, since when and the reason of its last
refusal - one of the verdict's reasons, never a reason of its own. `since` is the wall time a ticket stored when it was
made: an unchanged queue is reported with the same entries at every sample (task 01a2699c)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from agent_runner import admission
from agent_runner.admission import (
    CI,
    REASONS,
    REFUSAL_HOLD_S,
    REPORT_MAX,
    SESSION,
    WORK,
    Admission,
    Demand,
    Device,
    Verdict,
)
from agent_runner.install.system import utc_now
from agent_runner.metrics import sampler

VM = 8192
TASK = "01930014-0000-7000-8000-0000000000a1"
OTHER = "01930014-0000-7000-8000-0000000000a2"
THIRD = "01930014-0000-7000-8000-0000000000a3"
WALL = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)


async def idle() -> float:
    return 0.0


async def busy() -> float:
    return 2.0


async def zero() -> int:
    return 0


async def one() -> int:
    return 1


def wall_at(now: list[float], at: float) -> Callable[[], datetime]:
    """A wall clock that shows `WALL` when the admission's clock shows `at`."""
    return lambda: WALL + timedelta(seconds=now[0] - at)


def test_the_reasons_are_the_verdicts_reasons() -> None:
    """One list (#396 names the same reasons): the queue reports nothing a verdict does not name."""
    assert REASONS == ("cpu", "memory", "disk", "macos", "turn")
    assert admission.known_reason("memory") == "memory"
    assert admission.known_reason("reconcile") is None
    assert admission.known_reason(None) is None


def test_an_empty_queue_is_reported_with_zero_counts() -> None:
    gate = Admission(cpu_load=idle, clock=lambda: 50.0)
    assert gate.report() == {"counts": {"session": 0, "work": 0, "ci": 0}, "entries": []}


def test_a_waiting_request_carries_task_size_since_and_the_reason_of_its_last_refusal() -> None:
    now = [100.0]
    gate = Admission(cpu_load=idle, clock=lambda: now[0], wall=wall_at(now, 130.0))

    async def body() -> list[dict[str, object]]:
        found = []
        async with gate.waits(WORK, VM, task_id=TASK, cpus=4) as ticket:
            found.append(gate.report()["entries"][0])  # before the first look: no reason
            now[0] += 30
            verdict = await gate.judge(Demand(WORK, VM), Device(free_mib=VM - 1), ticket)
            assert not verdict.admitted
            found.append(gate.report()["entries"][0])
            await gate.judge(Demand(WORK, VM), Device(free_mib=VM), ticket)  # admitted: the reason clears
            found.append(gate.report()["entries"][0])
        assert gate.report()["entries"] == []
        return found

    before, refused, admitted = asyncio.run(body())
    assert before == {
        "kind": "work",
        "task_id": TASK,
        "memory_mib": VM,
        "cpus": 4,
        "since": "2026-12-02T11:59:30.000Z",  # entered half a minute before the wall time `WALL`
        "reason": None,
        "hold": False,
    }
    assert refused["reason"] == "memory"
    assert refused["since"] == before["since"]  # 30 s later the same request: the same since
    assert admitted["reason"] is None


def test_an_unchanged_queue_is_reported_alike_whatever_the_gap_between_the_two_clocks() -> None:
    """Task 01a2699c: the sampler reads the wall time and the admission's monotonic clock at different moments, a few
    milliseconds apart and never the same gap twice. The report derived `since` from both at every sample, so every
    15 s an unchanged queue reached the hub with other bytes and `hub.row_history` kept a new version of it. A ticket
    now reads the wall clock once, when it is made: later reports give the same entries at any gap."""
    now = [100.0]
    gap = [0.0]
    gate = Admission(
        cpu_load=idle, clock=lambda: now[0], wall=lambda: WALL + timedelta(seconds=now[0] - 100.0 + gap[0])
    )

    async def body() -> list[dict[str, Any]]:
        reports = []
        async with gate.waits(WORK, VM, task_id=TASK, cpus=4), gate.waits(CI, VM):
            for step, jitter in ((15.0, 0.003), (15.0, 0.011), (15.0, -0.007), (3600.0, 2.5)):
                now[0] += step
                gap[0] = jitter  # the wall clock runs a little ahead or behind the monotonic one at each sample
                reports.append(gate.report())
        return reports

    reports = asyncio.run(body())
    assert all(report == reports[0] for report in reports)
    assert [entry["since"] for entry in reports[0]["entries"]] == ["2026-12-02T12:00:00.000Z"] * 2


def test_the_cpu_refusal_is_named() -> None:
    gate = Admission(cpu_load=busy, cpu_load_max=1.0, clock=lambda: 0.0)

    async def body() -> str | None:
        async with gate.waits(CI, VM) as ticket:
            await gate.judge(Demand(CI, VM), Device(free_mib=10 * VM), ticket)
            reason: str | None = gate.report()["entries"][0]["reason"]
            return reason

    assert asyncio.run(body()) == "cpu"


def test_a_judgement_without_an_own_ticket_names_no_reason_anywhere() -> None:
    gate = Admission(cpu_load=idle, clock=lambda: 0.0)
    assert asyncio.run(gate.judge(Demand(WORK, VM), Device(free_mib=0))).reason == "memory"
    assert gate.report()["entries"] == []


def test_every_refused_session_holds_its_own_task_size_age_and_newest_reason() -> None:
    """One hold per kind and task: a second refused task is listed with its own reason, the next attempt of a task
    keeps the age of its first refusal and takes the newest reason, and a start ends only the own hold."""
    now = [10.0]
    gate = Admission(cpu_load=idle, clock=lambda: now[0], wall=wall_at(now, 40.0))

    async def refuse(task: str, reason: str) -> None:
        with admission.requesting(task):
            await gate.refused(SESSION, VM, cpus=4, reason=reason)

    asyncio.run(refuse(TASK, "memory"))
    now[0] += 20
    asyncio.run(refuse(OTHER, "cpu"))
    now[0] += 10
    asyncio.run(refuse(TASK, "vm_start_failed"))  # its next attempt: not a reason of the verdict, not reported
    report = gate.report()
    assert report["counts"] == {"session": 2, "work": 0, "ci": 0}
    assert report["entries"] == [
        {
            "kind": "session",
            "task_id": TASK,
            "memory_mib": VM,
            "cpus": 4,
            "since": "2026-12-02T11:59:30.000Z",
            "reason": None,
            "hold": True,
        },
        {
            "kind": "session",
            "task_id": OTHER,
            "memory_mib": VM,
            "cpus": 4,
            "since": "2026-12-02T11:59:50.000Z",
            "reason": "cpu",
            "hold": True,
        },
    ]

    async def start(task: str) -> None:
        with admission.requesting(task):
            await gate.started(SESSION)

    asyncio.run(start(OTHER))  # ends only its own hold
    assert [entry["task_id"] for entry in gate.report()["entries"]] == [TASK]
    now[0] += REFUSAL_HOLD_S + 1  # the hold ran out
    assert gate.report()["counts"]["session"] == 0


def test_many_refused_sessions_keep_the_ram_of_one_and_are_all_reported() -> None:
    """A refused session's next attempt often starts on another device: the holds of a kind keep one VM's RAM (the
    oldest), so a work VM is not held back by a burst of refusals while the host has room; the report lists all."""
    now = [0.0]
    gate = Admission(cpu_load=idle, clock=lambda: now[0])
    gate.counters[SESSION] = zero
    gate.counters[WORK] = one

    async def body() -> tuple[int, int, Verdict]:
        for index, task in enumerate((TASK, OTHER, THIRD)):
            now[0] = float(index)
            with admission.requesting(task):
                await gate.refused(SESSION, VM, reason="memory")
        now[0] = 10.0
        async with gate.waits(WORK, VM) as work:
            ahead = await gate.ahead_mib(Demand(WORK, VM), work)
            kept = sum(ticket.memory_mib for ticket in gate.reserving())
            # room for the work VM and one session: three holds do not make it wait
            return ahead, kept, await gate.judge(Demand(WORK, VM), Device(free_mib=2 * VM), work)

    ahead, kept, verdict = asyncio.run(body())
    assert ahead == VM  # one hold goes first (fewer sessions active), not three
    assert kept == 2 * VM  # the oldest hold and the waiting work VM
    assert verdict == Verdict(True)
    assert [entry["task_id"] for entry in gate.report()["entries"]] == [TASK, OTHER, THIRD]
    assert [ticket.task_id for ticket in gate.reserving()] == [TASK]


def test_requesting_outside_names_no_task() -> None:
    gate = Admission(cpu_load=idle, clock=lambda: 0.0)
    asyncio.run(gate.refused(SESSION, VM))
    assert gate.report()["entries"][0]["task_id"] is None
    assert gate.report()["entries"][0]["cpus"] is None


def test_the_report_is_oldest_first_and_cut_at_the_maximum_while_counts_count_all() -> None:
    now = [0.0]
    gate = Admission(cpu_load=idle, clock=lambda: now[0], wall=wall_at(now, 2000.0))

    async def body() -> dict[str, object]:
        async with gate.waits(SESSION, VM) as late:
            late.since = 1000.0  # entered last
            tickets = []
            for index in range(REPORT_MAX + 4):
                now[0] = float(index)
                entered = gate.waits(WORK, VM)
                await entered.__aenter__()  # the ticket is made on entry, at this clock
                tickets.append(entered)
            now[0] = 2000.0
            report = gate.report()
            for entered in reversed(tickets):
                await entered.__aexit__(None, None, None)
            return report

    report = asyncio.run(body())
    assert report["counts"] == {"session": 1, "work": REPORT_MAX + 4, "ci": 0}
    entries = report["entries"]
    assert isinstance(entries, list)
    assert len(entries) == REPORT_MAX
    assert all(entry["kind"] == "work" for entry in entries)  # the session entered last: cut
    assert entries[0]["since"] == "2026-12-02T11:26:40.000Z"  # 2000 s before the wall time
    assert entries[1]["since"] == "2026-12-02T11:26:41.000Z"


def test_the_sample_reports_the_queue_only_of_an_admission_that_exists() -> None:
    context = SimpleNamespace(config=SimpleNamespace(cpu_load_max_percent=80))
    assert admission.existing(context) is None
    assert sampler.queue_report(context) is None  # no area created it yet: not reported, never empty
    created = admission.of(context)
    assert admission.existing(context) is created
    assert sampler.queue_report(context) == {"counts": {"session": 0, "work": 0, "ci": 0}, "entries": []}


def test_a_kept_place_reports_its_earlier_start_and_one_ahead_of_the_clock_never_a_wait_in_the_future() -> None:
    now = [5.0]
    gate = Admission(cpu_load=idle, clock=lambda: now[0], wall=lambda: WALL)

    async def body() -> list[object]:
        async with gate.waits(WORK, VM, since=2.0), gate.waits(CI, VM, since=9.0):  # 9.0: later than the clock now
            return [entry["since"] for entry in gate.report()["entries"]]

    assert asyncio.run(body()) == ["2026-12-02T11:59:57.000Z", "2026-12-02T12:00:00.000Z"]


def test_the_default_wall_clock_is_the_runners_utc_now() -> None:
    """The admission reads the runner's one wall clock (`agent_runner.install.system.utc_now`), none of its own."""
    assert Admission().wall is utc_now
    before = datetime.now(UTC)

    async def body() -> datetime:
        async with Admission(clock=lambda: 7.0).waits(WORK, VM) as ticket:
            return ticket.since_wall

    assert before <= asyncio.run(body()) <= datetime.now(UTC)
