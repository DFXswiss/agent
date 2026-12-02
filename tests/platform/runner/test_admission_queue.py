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
)
from agent_runner.metrics import sampler

VM = 8192
TASK = "01930014-0000-7000-8000-0000000000a1"
OTHER = "01930014-0000-7000-8000-0000000000a2"
WALL = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)


async def idle() -> float:
    return 0.0


async def busy() -> float:
    return 2.0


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
    }
    assert refused["reason"] == "memory"
    assert refused["since"] == "2026-12-02T11:59:30.000Z"  # waits 30 s: entered half a minute before the wall time
    assert admitted["reason"] is None


def test_the_cpu_refusal_is_named() -> None:
    gate = Admission(cpu_load=busy, cpu_load_max=1.0, clock=lambda: 0.0)

    async def body() -> str | None:
        async with gate.waits(CI, VM) as ticket:
            await gate.judge(Demand(CI, VM), Device(free_mib=10 * VM), ticket)
            return gate.report(WALL)["entries"][0]["reason"]

    assert asyncio.run(body()) == "cpu"


def test_a_judgement_without_an_own_ticket_names_no_reason_anywhere() -> None:
    gate = Admission(cpu_load=idle, clock=lambda: 0.0)
    assert asyncio.run(gate.judge(Demand(WORK, VM), Device(free_mib=0))).reason == "memory"
    assert gate.report(WALL)["entries"] == []


def test_a_refused_session_holds_its_task_size_and_reason_and_keeps_the_first_task() -> None:
    now = [10.0]
    gate = Admission(cpu_load=idle, clock=lambda: now[0])

    async def body() -> None:
        with admission.requesting(TASK):
            await gate.refused(SESSION, VM, cpus=4, reason="memory")
        now[0] += 20
        with admission.requesting(OTHER):  # the next attempt keeps the age and the task of the first
            await gate.refused(SESSION, VM, cpus=4, reason="vm_start_failed")

    asyncio.run(body())
    report = gate.report(WALL)
    assert report["counts"] == {"session": 1, "work": 0, "ci": 0}
    assert report["entries"] == [
        {
            "kind": "session",
            "task_id": TASK,
            "memory_mib": VM,
            "cpus": 4,
            "since": "2026-12-02T11:59:40.000Z",
            "reason": None,  # not a reason of the verdict: not reported as one
        }
    ]
    now[0] += REFUSAL_HOLD_S + 1  # the hold ran out
    assert gate.report(WALL)["counts"]["session"] == 0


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
