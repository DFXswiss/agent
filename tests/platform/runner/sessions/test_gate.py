"""HOT-42: the queue of session starts and resumes (`sessions.gate.StartGate`)."""

from __future__ import annotations

import asyncio

import pytest

from agent_runner.sessions.gate import QueueState, StartGate


class Clock:
    now = 100.0

    def __call__(self) -> float:
        return self.now


def test_by_default_no_start_waits_for_a_turn() -> None:
    """Owner, 2026-12-01: a wait for a place while the host has reserves is a bug. The daemon's gate has no bound: 50
    starts at once all run, none is queued."""

    async def body() -> None:
        gate = StartGate()
        lines: list[str] = []
        release = asyncio.Event()
        inside: list[int] = []

        async def one(n: int) -> None:
            async with gate.turn("start", f"s{n}", lines.append):
                inside.append(n)
                await release.wait()

        tasks = [asyncio.ensure_future(one(n)) for n in range(50)]
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert len(inside) == 50
        assert gate.state() == QueueState(running=50, waiting=0, longest_wait_s=0.0)
        release.set()
        await asyncio.gather(*tasks)
        assert lines == []
        assert gate.state() == QueueState(running=0, waiting=0, longest_wait_s=0.0)

    asyncio.run(body())


def test_a_brake_lets_at_most_its_number_run_the_others_wait_in_order() -> None:
    async def body() -> None:
        clock = Clock()
        gate = StartGate(at_once=2, clock=clock)
        lines: list[str] = []
        order: list[str] = []
        release = asyncio.Event()

        async def one(name: str) -> None:
            async with gate.turn("start", name, lines.append):
                order.append(name)
                await release.wait()

        tasks = [asyncio.ensure_future(one(f"s{n}")) for n in range(5)]
        await asyncio.sleep(0)
        assert order == ["s0", "s1"]
        assert gate.state() == QueueState(running=2, waiting=3, longest_wait_s=0.0)
        assert lines == [
            "start_queued kind=start session_id=s2 position=1 running=2",
            "start_queued kind=start session_id=s3 position=2 running=2",
            "start_queued kind=start session_id=s4 position=3 running=2",
        ]
        clock.now += 1.25
        # the oldest request that still waits; it clears once nothing waits (review of HOT-42)
        assert gate.state() == QueueState(running=2, waiting=3, longest_wait_s=1.25)
        release.set()
        await asyncio.gather(*tasks)
        assert order == ["s0", "s1", "s2", "s3", "s4"]
        assert "start_admitted kind=start session_id=s2 waited_ms=1250" in lines
        assert gate.state() == QueueState(running=0, waiting=0, longest_wait_s=0.0)

    asyncio.run(body())


def test_a_waiter_that_is_cancelled_leaves_the_queue() -> None:
    async def body() -> None:
        gate = StartGate(at_once=1)
        hold = asyncio.Event()

        async def one(name: str) -> None:
            async with gate.turn("resume", name):
                await hold.wait()

        first = asyncio.ensure_future(one("a"))
        second = asyncio.ensure_future(one("b"))
        third = asyncio.ensure_future(one("c"))
        await asyncio.sleep(0)
        assert gate.waiting == 2
        second.cancel()
        await asyncio.gather(second, return_exceptions=True)
        assert gate.waiting == 1
        hold.set()
        await asyncio.gather(first, third)
        assert (gate.running, gate.waiting) == (0, 0)

    asyncio.run(body())


def test_a_turn_handed_to_a_cancelled_waiter_goes_to_the_next_one() -> None:
    async def body() -> None:
        gate = StartGate(at_once=1)
        entered: list[str] = []
        hold = asyncio.Event()

        async def one(name: str) -> None:
            async with gate.turn("start", name):
                entered.append(name)
                await hold.wait()

        async def first_one() -> None:
            await one("a")  # its release hands the turn to `b` ...
            second.cancel()  # ... which is cancelled before it ran: the turn goes on to `c`

        first = asyncio.ensure_future(first_one())
        await asyncio.sleep(0)
        second = asyncio.ensure_future(one("b"))
        third = asyncio.ensure_future(one("c"))
        await asyncio.sleep(0)
        hold.set()
        await first
        with pytest.raises(asyncio.CancelledError):
            await second
        await third
        assert entered == ["a", "c"]
        assert (gate.running, gate.waiting) == (0, 0)

    asyncio.run(body())


def test_a_waiter_passed_over_by_a_release_is_not_removed_twice() -> None:
    async def body() -> None:
        gate = StartGate(at_once=1)
        hold = asyncio.Event()

        async def one(name: str) -> None:
            async with gate.turn("start", name):
                await hold.wait()

        first = asyncio.ensure_future(one("a"))
        second = asyncio.ensure_future(one("b"))
        await asyncio.sleep(0)
        hold.set()  # `a` ends first ...
        second.cancel()  # ... and its release passes over `b`, cancelled before it could leave the queue itself
        await first
        with pytest.raises(asyncio.CancelledError):
            await second
        assert (gate.running, gate.waiting) == (0, 0)

    asyncio.run(body())
