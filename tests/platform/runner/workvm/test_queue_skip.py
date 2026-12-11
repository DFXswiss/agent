"""ADR-953: a work VM request too large for the free RAM or disk holds no smaller request behind it back until its
start is slow (`SLOW_QUEUE_SECONDS`, the bound of the runner's alarm); after that, and for a request of its size or
larger, the queue keeps its FIFO order.

A 32 GiB platform device, 2026-12-11: one standard request short by 10 to 130 MiB held seven behind it for up to 21
minutes (`reason=queue`)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from agent_runner.admission import Ticket
from agent_runner.github import snapshot
from agent_runner.store.migrate import migrate
from agent_runner.workvm import manager as manager_module
from agent_runner.workvm import records
from agent_runner.workvm.manager import SIZES, SLOW_QUEUE_SECONDS, Waiter, WorkVms

from .kit import TASK, World, session

STANDARD = SIZES["standard"][1]
LARGE = SIZES["large"][1]


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert migrate(runner_dsn).status == "applied"
    created = World(dsn=runner_dsn, tmp=tmp_path)

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


def polls_behind(world: World, *, memory_mib: int, reason: str | None, age_s: float) -> int:
    """A standard request comes behind an earlier one of `memory_mib` whose last look ended with `reason`, `age_s` ago;
    the earlier one leaves at the first poll. Returns how many polls the standard request waited (0: it looked past)."""

    async def body(vms: WorkVms) -> int:
        clock = vms.deps.admission.clock
        since = clock() - age_s
        earlier = Waiter("0" * 16, since=since, reason=reason)
        earlier.admit = Ticket("work", memory_mib, since)
        vms.queue.append(earlier)

        def leave(_world: World) -> None:
            if earlier in vms.queue:
                vms.queue.remove(earlier)

        world.on_sleep = leave
        created = await vms.request(session(), {"size": "standard"})
        assert created["created"] is True
        return len(world.sleeps)

    return world.run(body)


@pytest.mark.parametrize("reason", ["memory", "disk"])
def test_a_smaller_request_looks_past_a_young_one_that_does_not_fit(world: World, reason: str) -> None:
    assert polls_behind(world, memory_mib=LARGE, reason=reason, age_s=10) == 0


@pytest.mark.parametrize(("age_s", "polls"), [(SLOW_QUEUE_SECONDS - 5, 0), (SLOW_QUEUE_SECONDS + 1, 1)])
def test_a_slow_request_holds_the_smaller_ones_again(world: World, age_s: float, polls: int) -> None:
    """No starvation: once the large request's start is slow, the freed room goes to it first."""
    assert polls_behind(world, memory_mib=LARGE, reason="memory", age_s=age_s) == polls


def test_a_request_of_the_same_size_keeps_the_order(world: World) -> None:
    """It would only race the blocked request for the same room (the case of 2026-12-11 if all were standard: decision
    1 of ADR-953, the free memory as macOS counts it, is what lets the head start then)."""
    assert polls_behind(world, memory_mib=STANDARD, reason="memory", age_s=10) == 1


@pytest.mark.parametrize("reason", [None, "turn", "cpu", "slot"])
def test_a_request_that_did_not_look_or_waits_for_what_holds_every_size_keeps_the_order(
    world: World, reason: str | None
) -> None:
    assert polls_behind(world, memory_mib=LARGE, reason=reason, age_s=10) == 1


def test_a_request_without_its_admission_ticket_keeps_the_order() -> None:
    """Before a request holds its admission ticket its size is unknown: nobody looks past it."""
    vms: Any = SimpleNamespace(deps=SimpleNamespace(admission=SimpleNamespace(clock=lambda: 0.0)))
    earlier = Waiter("0" * 16, reason="memory")
    later = Waiter("1" * 16)
    later.admit = Ticket("work", STANDARD, 0.0)
    assert manager_module.WorkVms._blocked(vms, earlier, later) is False
    earlier.admit = Ticket("work", LARGE, 0.0)
    assert manager_module.WorkVms._blocked(vms, earlier, later) is True
    later.admit = None
    assert manager_module.WorkVms._blocked(vms, earlier, later) is False


def test_the_smaller_request_still_waits_when_it_does_not_fit_either(world: World) -> None:
    """Looking past is no admission: a smaller request that does not fit waits for the room like any other."""
    world.free_mib = 0

    def room(w: World) -> None:
        if len(w.sleeps) == 2:
            w.free_mib = 1_000_000

    async def body(vms: WorkVms) -> list[str]:
        since = vms.deps.admission.clock()
        earlier = Waiter("0" * 16, since=since, reason="memory")
        earlier.admit = Ticket("work", LARGE, since)
        vms.queue.append(earlier)
        world.on_sleep = room
        await vms.request(session(), {"size": "standard"})
        return [line for line in world.logs if "admission_wait" in line]

    waits = world.run(body)
    assert world.sleeps == [2.0, 2.0]
    assert " reason=memory " in waits[0]  # it looked itself; not `queue` behind the large one


def granted_at(world: World) -> list[tuple[str]]:
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        return [
            (str(row[0]),)
            for row in conn.execute("SELECT value FROM runner.sync_state WHERE key = %s", (records.GRANTED_KEY,))
        ]


def test_every_grant_of_the_queue_is_recorded_a_resume_as_well(world: World) -> None:
    """Review 1 of 7080a3e: the doctor's `workvm_queue` reads the newest grant from the queue, not the newest VM row - a
    stopped VM started again creates no row (`_resume_queued`) and must still count as the queue moving."""

    async def body(vms: WorkVms) -> tuple[list[tuple[str]], list[tuple[str]], int]:
        created = await vms.request(session(), {})
        first = granted_at(world)
        found = await records.for_scope(vms.deps.db, task_id=TASK, session_id=None)
        assert found is not None
        await vms.stop(found, reason="idle")
        with psycopg.connect(world.dsn, autocommit=True) as conn:
            conn.execute("DELETE FROM runner.sync_state WHERE key = %s", (records.GRANTED_KEY,))
        world.now += timedelta(seconds=300)
        resumed = await vms.request(session(), {})
        assert resumed["workvm_id"] == created["workvm_id"]  # the same VM: started again, no new row
        with psycopg.connect(world.dsn, autocommit=True) as conn:
            rows = conn.execute("SELECT count(*) FROM runner.workvm").fetchone()
        assert rows is not None
        return first, granted_at(world), int(rows[0])

    first, second, rows = world.run(body)
    assert (len(first), len(second), rows) == (1, 1, 1)
    assert int(second[0][0]) - int(first[0][0]) >= 300  # the resume wrote its own grant
    assert int(second[0][0]) <= int(world.now.timestamp())


def test_a_failing_record_of_a_grant_never_fails_the_start(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(db: Any, at: Any) -> None:
        raise RuntimeError("store away")

    monkeypatch.setattr(records, "granted", broken)
    created = world.run(lambda vms: vms.request(session(), {}))
    assert created["created"] is True
    assert granted_at(world) == []


def test_rows_of_the_store_stay_untouched(world: World) -> None:
    """The look past a blocked request takes only what the request itself is admitted to: one VM, one slot."""
    polls_behind(world, memory_mib=LARGE, reason="memory", age_s=1)
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        assert conn.execute("SELECT count(*), max(size) FROM runner.workvm").fetchone() == (1, "standard")
