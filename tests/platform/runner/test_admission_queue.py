"""The VM start queue of the device's admission for the hub (VM-QUEUE, `agent_runner.admission.Admission.report`;
08-monitoring.md section 4.2): every waiting request and hold with its task, size, since when and the reason of its last
refusal - one of the verdict's reasons, never a reason of its own."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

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


def test_the_reasons_are_the_verdicts_reasons() -> None:
    """One list (#396 names the same reasons): the queue reports nothing a verdict does not name."""
    assert REASONS == ("cpu", "memory", "disk", "macos", "turn")
    assert admission.known_reason("memory") == "memory"
    assert admission.known_reason("reconcile") is None
    assert admission.known_reason(None) is None


def test_an_empty_queue_is_reported_with_zero_counts() -> None:
    gate = Admission(cpu_load=idle, clock=lambda: 50.0)
    assert gate.report(WALL) == {"counts": {"session": 0, "work": 0, "ci": 0}, "entries": []}


def test_a_waiting_request_carries_task_size_since_and_the_reason_of_its_last_refusal() -> None:
    now = [100.0]
    gate = Admission(cpu_load=idle, clock=lambda: now[0])

    async def body() -> list[dict[str, object]]:
        found = []
        async with gate.waits(WORK, VM, task_id=TASK, cpus=4) as ticket:
            found.append(gate.report(WALL)["entries"][0])  # before the first look: no reason
            now[0] += 30
            verdict = await gate.judge(Demand(WORK, VM), Device(free_mib=VM - 1), ticket)
            assert not verdict.admitted
            found.append(gate.report(WALL)["entries"][0])
            await gate.judge(Demand(WORK, VM), Device(free_mib=VM), ticket)  # admitted: the reason clears
            found.append(gate.report(WALL)["entries"][0])
        assert gate.report(WALL)["entries"] == []
        return found

    before, refused, admitted = asyncio.run(body())
    assert before == {
        "kind": "work",
        "task_id": TASK,
        "memory_mib": VM,
        "cpus": 4,
        "since": "2026-12-02T12:00:00.000Z",
        "reason": None,
        "hold": False,
    }
    assert refused["reason"] == "memory"
    assert refused["since"] == "2026-12-02T11:59:30.000Z"  # waits 30 s: entered half a minute before the wall time
    assert admitted["reason"] is None


def test_the_cpu_refusal_is_named() -> None:
    gate = Admission(cpu_load=busy, cpu_load_max=1.0, clock=lambda: 0.0)

    async def body() -> str | None:
        async with gate.waits(CI, VM) as ticket:
            await gate.judge(Demand(CI, VM), Device(free_mib=10 * VM), ticket)
            reason: str | None = gate.report(WALL)["entries"][0]["reason"]
            return reason

    assert asyncio.run(body()) == "cpu"


def test_a_judgement_without_an_own_ticket_names_no_reason_anywhere() -> None:
    gate = Admission(cpu_load=idle, clock=lambda: 0.0)
    assert asyncio.run(gate.judge(Demand(WORK, VM), Device(free_mib=0))).reason == "memory"
    assert gate.report(WALL)["entries"] == []


def test_every_refused_session_holds_its_own_task_size_age_and_newest_reason() -> None:
    """One hold per kind and task: a second refused task is listed with its own reason, the next attempt of a task
    keeps the age of its first refusal and takes the newest reason, and a start ends only the own hold."""
    now = [10.0]
    gate = Admission(cpu_load=idle, clock=lambda: now[0])

    async def refuse(task: str, reason: str) -> None:
        with admission.requesting(task):
            await gate.refused(SESSION, VM, cpus=4, reason=reason)

    asyncio.run(refuse(TASK, "memory"))
    now[0] += 20
    asyncio.run(refuse(OTHER, "cpu"))
    now[0] += 10
    asyncio.run(refuse(TASK, "vm_start_failed"))  # its next attempt: not a reason of the verdict, not reported
    report = gate.report(WALL)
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
    assert [entry["task_id"] for entry in gate.report(WALL)["entries"]] == [TASK]
    now[0] += REFUSAL_HOLD_S + 1  # the hold ran out
    assert gate.report(WALL)["counts"]["session"] == 0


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
    assert [entry["task_id"] for entry in gate.report(WALL)["entries"]] == [TASK, OTHER, THIRD]
    assert [ticket.task_id for ticket in gate.reserving()] == [TASK]


def test_requesting_outside_names_no_task() -> None:
    gate = Admission(cpu_load=idle, clock=lambda: 0.0)
    asyncio.run(gate.refused(SESSION, VM))
    assert gate.report(WALL)["entries"][0]["task_id"] is None
    assert gate.report(WALL)["entries"][0]["cpus"] is None


def test_the_report_is_oldest_first_and_cut_at_the_maximum_while_counts_count_all() -> None:
    now = [0.0]
    gate = Admission(cpu_load=idle, clock=lambda: now[0])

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
            report = gate.report(WALL)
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


def test_the_sample_reports_the_queue_only_of_an_admission_that_exists() -> None:
    context = SimpleNamespace(config=SimpleNamespace(cpu_load_max_percent=80))
    assert admission.existing(context) is None
    assert sampler.queue_report(context, WALL) is None  # no area created it yet: not reported, never empty
    created = admission.of(context)
    assert admission.existing(context) is created
    assert sampler.queue_report(context, WALL) == {"counts": {"session": 0, "work": 0, "ci": 0}, "entries": []}


def test_a_clock_ahead_of_the_wall_never_reports_a_wait_in_the_future() -> None:
    now = [5.0]
    gate = Admission(cpu_load=idle, clock=lambda: now[0])

    async def body() -> str:
        async with gate.waits(WORK, VM) as ticket:
            ticket.since = 9.0  # later than the clock now
            return str(gate.report(WALL)["entries"][0]["since"])

    assert asyncio.run(body()) == "2026-12-02T12:00:00.000Z"
