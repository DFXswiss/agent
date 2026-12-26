"""A dedicated Mac booked by a workgroup (ADR-1106; 17-dedicated-mac.md section 2a) against a migrated store and the
doubles of the box and the erase: the runner carries out the hub's booking order - a box for the booking, held by one
session of the workgroup, moved to another session of it without a new minimum period and without an erase, never to
another workgroup -, keeps it through idleness and the end of its holder, and ends it at the booking's end only."""

from __future__ import annotations

import asyncio
import dataclasses
import itertools
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import psycopg
import pytest

from agent_runner.errors import RunnerError
from agent_runner.github import snapshot
from agent_runner.mac import billing_vms, reconcile, records
from agent_runner.mac.manager import (
    CANCELLED_REASON,
    OTHER_WORKGROUP,
    RELEASING,
    STALE,
    TIMEOUT,
    Macs,
    Plan,
    Settings,
)
from agent_runner.operations.extensions import OperationFailed
from agent_runner.store.migrate import migrate
from agent_runner.store.pool import open_pool
from agent_runner.subagents import guest_features
from agent_runner.workvm.manager import CallFailed

from ..workvm.kit import CHILD, ORG, SESSION, START, TASK, TASK_B, Job, session
from .kit import MacWorld

PURPOSE = {"purpose": "Build the iOS app with Xcode"}
BOOKING = "0193000a-0000-7000-8000-0000000000c1"
OTHER_BOOKING = "0193000a-0000-7000-8000-0000000000c2"
OTHER_WG = "0193000a-0000-7000-8000-0000000000c3"
OTHER_ORG = "0193000a-0000-7000-8000-0000000000c4"
SECOND = "0193000a-0000-7000-8000-0000000000c5"
"""A main session of another task of the same workgroup."""


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MacWorld:
    assert migrate(runner_dsn).status == "applied"
    created = MacWorld(dsn=runner_dsn, tmp=tmp_path)

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


SEQ = itertools.count(1)
"""The hub numbers every assignment of a booking; each order of these tests is a new one."""


def stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def order(booking: str = BOOKING, *, ends_in: timedelta = timedelta(hours=1), hours: int = 24) -> dict[str, Any]:
    return {"booking_id": booking, "ends_at": stamp(START + ends_in), "minimum_hours": hours, "holder_seq": next(SEQ)}


def entry(holder: str | None, seq: int | None, **changes: Any) -> dict[str, Any]:
    """An entry of the device state's `mac_bookings` (a member's booking: the hub names its holder and number)."""
    return {
        "booking_id": BOOKING,
        "wg_id": session().wg_id,
        "minimum_hours": 24,
        "minimum_until": stamp(START + timedelta(hours=24)),
        "ends_at": stamp(START + timedelta(hours=48)),
        "holder_session_id": holder,
        "holder_seq": seq,
        **changes,
    }


def second() -> Any:
    """The session of another task of the same workgroup."""
    return session(SECOND, task_id=TASK_B)


def stranger() -> Any:
    """A session of another workgroup and organization."""
    return dataclasses.replace(session(CHILD, task_id=TASK_B), wg_id=OTHER_WG, org_id=OTHER_ORG)


async def book(macs: Macs, local: Any = None, ordered: dict[str, Any] | None = None) -> dict[str, Any]:
    return await macs.request(local or session(), PURPOSE, triggered_by=ORG, order=ordered or order())


def rows(world: MacWorld) -> list[dict[str, Any]]:
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        cursor = conn.execute(
            "SELECT id, scope, state, release_reason, booking_id::text, minimum_until, until,"
            " holder_session_id::text, holder_task_id::text, task_id::text FROM runner.mac ORDER BY created_at, id"
        )
        names = ("id", "scope", "state", "reason", "booking", "minimum_until", "until", "holder", "holder_task", "task")
        return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def test_a_booking_gets_a_box_held_by_the_session_for_the_minimum_period(world: MacWorld) -> None:
    world.add("mini-01")
    result = world.run(book)
    assert (result["created"], result["scope"], result["box"]) == (True, "workgroup", "mini-01")
    # the request asked for one hour; the booking lasts its minimum period of 24 hours
    assert result["until"] == "2026-11-24T10:00:00.000Z"
    [row] = rows(world)
    assert (row["scope"], row["state"], row["booking"], row["holder"], row["holder_task"]) == (
        "workgroup",
        "assigned",
        BOOKING,
        SESSION,
        TASK,
    )
    assert row["minimum_until"] == START + timedelta(hours=24)
    [assigned] = world.states()
    assert (assigned["state"], assigned["scope"], assigned["box"]) == ("assigned", "workgroup", "mini-01")


def test_a_longer_booking_ends_at_its_end(world: MacWorld) -> None:
    world.add("mini-01")
    result = world.run(lambda macs: book(macs, ordered=order(ends_in=timedelta(hours=30))))
    assert result["until"] == "2026-11-24T16:00:00.000Z"


def test_a_move_keeps_the_box_its_files_and_the_minimum_and_ends_the_jobs_of_the_previous_holder(
    world: MacWorld,
) -> None:
    world.add("mini-01")
    world.add("mini-02")

    async def body(macs: Macs) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        first = await book(macs)
        world.helper.jobs["j-00000000000a"] = Job(command="sleep 100")
        await macs.call("env", session(), "workvm_output", {"job_id": "j-00000000000a", "wait_seconds": 0})
        world.now += timedelta(hours=5)
        moved = await book(macs, second(), order(ends_in=timedelta(hours=6)))
        status = await macs.call("env", second(), "workvm_status", {})
        return first, moved, status

    first, moved, status = world.run(body)
    assert (moved["created"], moved["mac_id"], moved["box"], moved["account"]) == (
        False,
        first["mac_id"],
        "mini-01",
        first["account"],
    )
    # no new minimum period: the booking still ends 24 hours after its start, not 24 hours after the move
    assert moved["until"] == first["until"] == "2026-11-24T10:00:00.000Z"
    assert status["mac"]["mac_id"] == first["mac_id"]
    # not erased: the box stays assigned with the account and /workspace of the workgroup
    assert world.box_rows()["mini-01"]["state"] == "assigned"
    assert world.erasers["mdm"].started == []
    assert world.boxes["mini-01"].workspace is True
    assert [job.state for job in world.helper.jobs.values()] == ["killed"]
    [row] = rows(world)
    assert (row["holder"], row["holder_task"], row["task"]) == (SECOND, TASK_B, TASK)
    states = [(body["state"], body["reason"]) for body in world.states()]
    assert states == [("assigned", None), ("released", "moved"), ("assigned", "moved")]
    assert any(line.startswith(f"runner.mac moved mac_id={first['mac_id']}") for line in world.logs)


def test_the_previous_holder_no_longer_reaches_the_mac(world: MacWorld) -> None:
    world.add("mini-01")

    async def body(macs: Macs) -> None:
        await book(macs)
        await book(macs, second())
        await macs.call("env", session(), "workvm_exec", {"command": "true"})

    with pytest.raises(CallFailed) as caught:
        world.run(body)
    assert caught.value.error == "not_found"


def test_the_same_holder_extends_without_an_event(world: MacWorld) -> None:
    world.add("mini-01")

    async def body(macs: Macs) -> dict[str, Any]:
        await book(macs)
        world.now += timedelta(hours=20)
        return await book(macs, ordered=order(ends_in=timedelta(hours=30)))

    again = world.run(body)
    assert (again["created"], again["until"]) == (False, "2026-11-24T16:00:00.000Z")
    assert [body["state"] for body in world.states()] == ["assigned"]


def test_release_by_the_holder_keeps_the_booking_without_a_holder(world: MacWorld) -> None:
    world.add("mini-01")

    async def body(macs: Macs) -> list[dict[str, Any]]:
        made = await book(macs)
        found = [
            await macs.release(second(), {}, order={"booking_id": BOOKING}),
            await macs.release(session(), {}, order={"booking_id": OTHER_BOOKING}),
            await macs.release(session(), {}, order={"booking_id": BOOKING}),
            await macs.release(session(), {}, order={"booking_id": BOOKING}),
        ]
        again = await book(macs, second())
        assert again["mac_id"] == made["mac_id"]
        return found

    answers = world.run(body)
    assert [answer["released"] for answer in answers] == [False, False, True, False]
    [row] = rows(world)
    assert (row["state"], row["holder"]) == ("assigned", SECOND)
    assert world.erasers["mdm"].started == []


def test_a_booked_mac_never_goes_to_another_workgroup(world: MacWorld) -> None:
    world.add("mini-01")
    world.settings = Settings(idle_seconds=600, queue_seconds=30, lost_seconds=60)

    async def body(macs: Macs) -> tuple[Exception, Any, Exception]:
        made = await book(macs)
        # an order that names the booking of another workgroup (the hub never sends it; the runner checks anyway)
        with pytest.raises(OperationFailed) as named:
            await book(macs, stranger())
        handed = await records.set_holder(
            macs.deps.db, made["mac_id"], wg_id=OTHER_WG, session_id=CHILD, task_id=TASK_B, at=world.now
        )
        # a booking of the other workgroup waits for a free box and never gets the booked one
        with pytest.raises(OperationFailed) as waited:
            await book(macs, stranger(), order(OTHER_BOOKING))
        return named.value, handed, waited.value

    named, handed, waited = world.run(body)
    assert (cast(OperationFailed, named).code, cast(OperationFailed, named).message) == (
        "rights_denied",
        OTHER_WORKGROUP,
    )
    assert handed is None
    assert (cast(OperationFailed, waited).code, cast(OperationFailed, waited).message) == ("timeout", TIMEOUT)
    [row] = rows(world)
    assert (row["holder"], row["booking"]) == (SESSION, BOOKING)


def test_a_booking_without_stock_or_credit(world: MacWorld) -> None:
    with pytest.raises(OperationFailed) as caught:
        world.run(book)
    assert caught.value.code == "workvm_unavailable"
    world.add("mini-01")
    world.exhausted.add(ORG)
    with pytest.raises(OperationFailed) as refused:
        world.run(book)
    assert refused.value.code == "credit_exhausted"


def test_a_booking_is_not_ended_by_idleness_or_by_credit_within_its_minimum(world: MacWorld) -> None:
    world.add("mini-01")

    async def body(macs: Macs) -> list[list[str]]:
        await book(macs)
        world.now += timedelta(hours=3)
        world.exhausted.add(ORG)
        idle = await macs.idle_pass()
        world.now += timedelta(hours=22)
        after = await macs.idle_pass()
        return [idle, after]

    idle, after = world.run(body)
    assert idle == []
    assert len(after) == 1
    [row] = rows(world)
    assert (row["state"], row["reason"]) == ("released", "credit_exhausted")


def test_a_booking_ends_at_its_end_and_only_then_the_box_is_erased(world: MacWorld) -> None:
    world.add("mini-01")

    async def body(macs: Macs) -> list[list[str]]:
        await book(macs)
        world.now += timedelta(hours=23)
        before = await macs.idle_pass()
        world.now += timedelta(hours=1)
        return [before, await macs.idle_pass()]

    before, ended = world.run(body)
    assert before == []
    assert len(ended) == 1
    assert rows(world)[0]["reason"] == "expired"
    assert world.erasers["mdm"].started == ["mini-01"]


def test_a_lost_box_ends_the_booked_mac(world: MacWorld) -> None:
    world.add("mini-01")

    async def body(macs: Macs) -> list[list[str]]:
        await book(macs)
        world.dead.add("mini-01")
        first = await macs.idle_pass()
        world.now += timedelta(seconds=61)
        return [first, await macs.idle_pass()]

    first, ended = world.run(body)
    assert first == []
    assert len(ended) == 1
    assert rows(world)[0]["reason"] == "failed"


def test_the_end_of_the_holder_session_or_task_only_lets_the_mac_go(world: MacWorld) -> None:
    world.add("mini-01")
    world.session_row(SESSION, TASK)
    world.session_row(SECOND, TASK_B)

    async def body(macs: Macs) -> list[tuple[str | None, str]]:
        found = []
        await book(macs)
        await macs.session_ended(session())
        found.append((rows(world)[0]["holder"], rows(world)[0]["state"]))
        await book(macs, second())
        await macs.close_task(TASK)  # the task that booked it: the booking belongs to the workgroup
        found.append((rows(world)[0]["holder"], rows(world)[0]["state"]))
        await macs.close_task(TASK_B)
        found.append((rows(world)[0]["holder"], rows(world)[0]["state"]))
        return found

    assert world.run(body) == [(None, "assigned"), (SECOND, "assigned"), (None, "assigned")]
    assert [(body["state"], body["reason"]) for body in world.states()][-1] == ("released", "task_closed")
    assert world.erasers["mdm"].started == []


def test_reconcile_after_a_restart_lets_an_inactive_holder_go(world: MacWorld) -> None:
    world.add("mini-01")
    world.session_row(SECOND, TASK_B)

    async def body(macs: Macs) -> None:
        await book(macs)
        await macs.reconcile()  # the holder SESSION is not active on this device
        await book(macs, second())
        await macs.reconcile()

    world.run(body)
    [row] = rows(world)
    assert (row["state"], row["holder"]) == ("assigned", SECOND)


def test_the_meter_charges_the_holder_else_the_session_that_booked(world: MacWorld) -> None:
    world.add("mini-01")

    async def body(macs: Macs) -> list[tuple[str, ...]]:
        await book(macs)
        held = await _metered(world)
        await book(macs, second())
        moved = await _metered(world)
        await macs.release(second(), {}, order={"booking_id": BOOKING})
        return [held, moved, await _metered(world)]

    assert world.run(body) == [(SESSION,), (SECOND,), (SESSION,)]


def test_the_meter_names_the_booking_of_a_booked_mac_only(world: MacWorld) -> None:
    """ADR-1106, contracts/changes/MAC-BOOKING-RUNTIME.md: the booked Mac's metered VM names its booking, a task Mac
    of ADR-325 none (Review 2 of #1106, finding 15)."""
    world.add("mini-01")
    world.add("mini-02")

    async def body(macs: Macs) -> set[tuple[str, str | None]]:
        await book(macs)
        await macs.request(session(), PURPOSE, triggered_by=ORG)
        db = await open_pool(world.dsn)
        try:
            async with db.connection() as conn:
                found = await billing_vms.macs(None, conn)
        finally:
            await db.close()
        return {(vm.vm_kind, vm.booking_id) for vm in found}

    assert world.run(body) == {("mac", BOOKING), ("mac", None)}


async def _metered(world: MacWorld) -> tuple[str, ...]:
    db = await open_pool(world.dsn)
    try:
        async with db.connection() as conn:
            [found] = await billing_vms.macs(None, conn)
    finally:
        await db.close()
    return tuple(found.sessions)


def test_the_reconcile_step_ends_a_booked_mac_at_the_booking_end_never_before_its_minimum(
    world: MacWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.add("mini-01")
    world.add("mini-02")
    held: dict[str, Macs] = {}

    async def body(macs: Macs) -> list[Any]:
        held["macs"] = macs
        monkeypatch.setattr(reconcile, "existing", lambda context: held["macs"])
        await book(macs, ordered=order(ends_in=timedelta(hours=40)))
        await macs.request(session(), PURPOSE, triggered_by=ORG)  # a task Mac of ADR-325 is not touched
        found = []

        async def step(desired: Any) -> None:
            await reconcile.step(cast(Any, SimpleNamespace(context=None, desired=desired)))
            found.append(booked(world)["until"])

        await step({})  # the hub decides no bookings: nothing changes
        await step({"mac_bookings": [entry(None, None, ends_at="2026-11-24T20:00:00.000Z"), 7, {}]})
        await step({"mac_bookings": [entry(None, None, ends_at="2026-11-23T12:00:00.000Z")]})
        await step({"mac_bookings": [entry(None, None, ends_at="not a time")]})
        found.append(await macs.idle_pass())
        world.now += timedelta(hours=30)
        found.append(len(await macs.idle_pass()))
        return found

    found = world.run(body)
    day = START + timedelta(hours=24)
    assert found == [
        START + timedelta(hours=40),
        START + timedelta(hours=34),
        day,  # an earlier end is never before the end of the minimum period
        day,  # not a time: the booking counts as no longer listed, and ends with its minimum period
        [],
        2,  # after it, the next pass ends it (and the task Mac of ADR-325, whose 240 minutes passed)
    ]
    [task_mac] = [row for row in rows(world) if row["booking"] is None]
    assert task_mac["until"] == START + timedelta(minutes=240)
    assert reconcile.booking_ends({"mac_bookings": "x"}) is None


def test_the_device_state_books_a_box_for_a_members_booking_and_moves_it_by_number(world: MacWorld) -> None:
    world.add("mini-01")
    world.add("mini-02")
    world.session_row(SESSION, TASK)
    world.session_row(SECOND, TASK_B)

    async def body(macs: Macs) -> list[tuple[str | None, int]]:
        found = []

        async def follow(item: dict[str, Any]) -> None:
            await macs.follow(item)
            [row] = rows(world)
            [(seq,)] = _holder_seq(world)
            found.append((row["holder"], seq))

        await follow(entry(SESSION, 1))  # a box for the booking, held by the agent the member booked it for
        await follow(entry(SESSION, 1))  # the same order again changes nothing
        await follow(entry(SECOND, 2))  # a member gave it to another agent
        await follow(entry(SESSION, 1))  # a stale order never moves it back
        await follow(entry(SESSION, 3, wg_id=OTHER_WG))  # the holder is no session of the booking's workgroup
        await follow(entry(CHILD, 4))  # no session of this device
        await follow(entry(None, None))  # nobody holds it
        return found

    found = world.run(body)
    assert found == [(SESSION, 1), (SESSION, 1), (SECOND, 2), (SECOND, 2), (SECOND, 2), (SECOND, 2), (SECOND, 2)]
    [row] = rows(world)
    assert (row["scope"], row["state"], row["booking"], row["minimum_until"]) == (
        "workgroup",
        "assigned",
        BOOKING,
        START + timedelta(hours=24),
    )
    assert row["until"] == START + timedelta(hours=48)
    assert world.box_rows()["mini-02"]["state"] == "free"
    assert [(body["state"], body["reason"]) for body in world.states()] == [
        ("assigned", None),
        ("released", "moved"),
        ("assigned", "moved"),
    ]


def test_the_device_state_books_nothing_without_a_free_box_or_credit(world: MacWorld) -> None:
    world.session_row(SESSION, TASK)

    async def body(macs: Macs) -> None:
        await macs.follow(entry(SESSION, 1))  # no box: it waits for the next desired state, never blocks
        world.add("mini-01")
        world.exhausted.add(ORG)
        await macs.follow(entry(SESSION, 1))

    world.run(body)
    assert rows(world) == []


def test_a_guest_before_the_booking_reads_a_booked_mac_as_one_of_its_task(
    world: MacWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.add("mini-01")
    current = {"value": True}

    async def current_guest(_db: Any, _vm: Any, version: Any = None) -> bool:
        return current["value"] if version is guest_features.MAC_BOOKING else True

    monkeypatch.setattr(guest_features, "current_guest", current_guest)

    async def body(macs: Macs) -> list[str]:
        await book(macs)
        found = [(await macs.call("env", session(), "workvm_status", {}))["mac"]["scope"]]
        current["value"] = False  # a guest without the change ADR-1106 knows no scope `workgroup`
        found.append((await macs.call("env", session(), "workvm_status", {}))["mac"]["scope"])
        return found

    assert world.run(body) == ["workgroup", "task"]


def _holder_seq(world: MacWorld) -> list[tuple[int]]:
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        return [(int(row[0]),) for row in conn.execute("SELECT holder_seq FROM runner.mac").fetchall()]


def booked(world: MacWorld) -> dict[str, Any]:
    [found] = [row for row in rows(world) if row["booking"] is not None]
    return found


def test_two_sessions_of_the_workgroup_asking_at_once_share_one_box(world: MacWorld) -> None:
    world.add("mini-01")
    world.add("mini-02")

    async def body(macs: Macs) -> list[dict[str, Any]]:
        first = await book(macs)
        return [first, *await asyncio.gather(book(macs, second()), book(macs))]

    first, *rest = world.run(body)
    assert {item["mac_id"] for item in rest} == {first["mac_id"]}
    assert world.box_rows()["mini-02"]["state"] == "free"


def test_calls_of_a_mac_being_released_are_refused(world: MacWorld) -> None:
    world.add("mini-01")

    async def body(macs: Macs) -> None:
        made = await book(macs)
        await records.set_mac(macs.deps.db, made["mac_id"], state="releasing")
        await book(macs, second())

    with pytest.raises(OperationFailed) as caught:
        world.run(body)
    assert caught.value.code == "timeout"


def test_a_session_holds_one_booked_mac_at_most(world: MacWorld) -> None:
    world.add("mini-01")
    world.add("mini-02")
    world.add("mini-03")

    async def body(macs: Macs) -> tuple[OperationFailed, RunnerError]:
        await book(macs)
        # a second booking for the same session: the database rule refuses the allocation, the box stays free
        with pytest.raises(OperationFailed) as twice:
            await book(macs, ordered=order(OTHER_BOOKING))
        other = await book(macs, second(), order(OTHER_BOOKING))
        with pytest.raises(RunnerError) as held:
            await records.set_holder(
                macs.deps.db, other["mac_id"], wg_id=session().wg_id, session_id=SESSION, task_id=TASK, at=world.now
            )
        return twice.value, held.value

    twice, held = world.run(body)
    assert twice.code == "timeout"
    assert held.code == "mac_exists"
    assert sorted(row["state"] for row in world.box_rows().values()) == ["assigned", "assigned", "free"]


def test_a_hold_that_cannot_be_taken_and_an_unhold_without_holder(
    world: MacWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.add("mini-01")

    async def nobody(*_args: Any, **_kwargs: Any) -> None:
        return None

    async def body(macs: Macs) -> OperationFailed:
        made = await book(macs)
        await macs.release(session(), {}, order={"booking_id": BOOKING})
        released = await records.mac(macs.deps.db, made["mac_id"])
        assert released is not None
        await macs._unhold(released, reason="released")  # nobody holds it: nothing happens
        monkeypatch.setattr(records, "set_holder", nobody)
        with pytest.raises(OperationFailed) as caught:
            await book(macs, second())
        return caught.value

    caught = world.run(body)
    assert (caught.code, caught.message) == ("timeout", RELEASING)
    assert [body["reason"] for body in world.states()].count("released") == 1


def test_a_stale_request_order_never_moves_the_mac_back(world: MacWorld) -> None:
    world.add("mini-01")

    async def body(macs: Macs) -> tuple[OperationFailed, dict[str, Any]]:
        stale = order()  # decided first, carried out last
        await book(macs, second())
        with pytest.raises(OperationFailed) as caught:
            await book(macs, session(), stale)
        # the holder's own older order and a newer order of the other session are carried out
        kept = await book(macs, second(), stale)
        await book(macs, session())
        return caught.value, kept

    caught, kept = world.run(body)
    assert (caught.code, caught.retryable, caught.message) == ("timeout", True, STALE)
    assert kept["created"] is False
    [row] = rows(world)
    assert row["holder"] == SESSION
    states = [(body["state"], body["reason"]) for body in world.states()]
    assert states == [("assigned", None), ("released", "moved"), ("assigned", "moved")]


def test_a_stale_request_order_never_takes_a_mac_nobody_holds(world: MacWorld) -> None:
    world.add("mini-01")

    async def body(macs: Macs) -> OperationFailed:
        stale = order()  # decided before the holder's assignment and release
        await book(macs, second())
        await macs.release(second(), {}, order={"booking_id": BOOKING})
        with pytest.raises(OperationFailed) as caught:
            await book(macs, session(), stale)
        return caught.value

    caught = world.run(body)
    assert (caught.code, caught.retryable, caught.message) == ("timeout", True, STALE)
    [row] = rows(world)
    assert (row["state"], row["holder"]) == ("assigned", None)


def test_a_replacement_box_takes_over_the_minimum_period_and_ends_with_the_booking(world: MacWorld) -> None:
    world.add("mini-01")
    world.add("mini-02")
    world.add("mini-03")
    world.session_row(SESSION, TASK)

    async def body(macs: Macs) -> None:
        first = await book(macs, ordered=order(ends_in=timedelta(hours=30)))
        lost = await records.mac(macs.deps.db, first["mac_id"])
        assert lost is not None
        await macs.end(lost, reason="failed")  # the box was lost
        world.now += timedelta(hours=5)
        await book(macs, ordered=order(ends_in=timedelta(hours=30)))
        await macs.end(cast(Any, await records.for_booking(macs.deps.db, BOOKING)), reason="failed")
        world.now += timedelta(hours=1)
        # the device state's entry gets a replacement too, with the same minimum period, never past the end
        await macs.follow(entry(SESSION, 9, ends_at=stamp(START + timedelta(hours=20))))

    world.run(body)
    first, request, follow = [row for row in rows(world) if row["booking"] == BOOKING]
    assert (first["minimum_until"], first["until"]) == (START + timedelta(hours=24), START + timedelta(hours=30))
    assert (request["minimum_until"], request["until"]) == (START + timedelta(hours=24), START + timedelta(hours=30))
    assert (follow["minimum_until"], follow["until"]) == (START + timedelta(hours=20), START + timedelta(hours=20))


def test_a_box_that_could_not_be_prepared_hands_no_minimum_period_to_the_next_box(world: MacWorld) -> None:
    world.add("mini-01")
    world.add("mini-02")
    world.session_row(SESSION, TASK)

    async def body(macs: Macs) -> None:
        world.account_error = OSError("ssh")
        await macs.follow(entry(SESSION, 1))  # the box cannot be prepared: it is erased, the booking never started
        world.account_error = None
        world.now += timedelta(hours=3)
        await macs.follow(entry(SESSION, 2))

    world.run(body)
    failed, booked_box = [row for row in rows(world) if row["booking"] == BOOKING]
    assert (failed["state"], failed["reason"]) == ("released", "prepare_failed")
    # the box that was prepared starts the booking: its minimum period counts from its start, not from the failed one
    assert (booked_box["state"], booked_box["minimum_until"]) == ("assigned", START + timedelta(hours=27))
    assert booked_box["until"] == START + timedelta(hours=48)
    assert world.box_rows()["mini-01"]["state"] == "erasing"
    assert [(body["state"], body["reason"]) for body in world.states()] == [("released", "failed"), ("assigned", None)]


def test_a_failed_prepare_of_a_members_booking_lets_the_reconcile_step_go_on(
    world: MacWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.add("mini-01")
    world.add("mini-02")
    world.session_row(SESSION, TASK)
    held: dict[str, Macs] = {}

    async def body(macs: Macs) -> None:
        held["macs"] = macs
        monkeypatch.setattr(reconcile, "existing", lambda context: held["macs"])
        await book(macs, second(), order(OTHER_BOOKING, ends_in=timedelta(hours=30)))
        world.account_error = OSError("ssh")
        desired = {
            "mac_bookings": [
                entry(SESSION, 1),  # a member's booking: its box cannot be prepared
                entry(None, None, booking_id=OTHER_BOOKING, ends_at=stamp(START + timedelta(hours=40))),
            ]
        }
        await reconcile.step(cast(Any, SimpleNamespace(context=None, desired=desired)))

    world.run(body)
    other = [row for row in rows(world) if row["booking"] == OTHER_BOOKING]
    # the step went on after the failed box: the other booking's end follows the hub
    assert [(row["state"], row["until"]) for row in other] == [("assigned", START + timedelta(hours=40))]
    [failed] = [row for row in rows(world) if row["booking"] == BOOKING]
    assert (failed["state"], failed["reason"]) == ("released", "prepare_failed")
    assert any(line.startswith("runner.mac prepare_failed") for line in world.logs)


def test_a_stale_request_order_books_no_replacement_for_a_lost_box(world: MacWorld) -> None:
    world.add("mini-01")
    world.add("mini-02")
    world.add("mini-03")

    async def body(macs: Macs) -> tuple[OperationFailed, dict[str, Any]]:
        stale = order()  # decided before the assignment the lost box carried out
        newer = order()
        first = await book(macs, ordered=newer)
        lost = await records.mac(macs.deps.db, first["mac_id"])
        assert lost is not None
        await macs.end(lost, reason="failed")  # the box was lost
        world.now += timedelta(hours=1)
        with pytest.raises(OperationFailed) as caught:
            await book(macs, second(), stale)
        # the same number books the replacement (the hub's number is unchanged after the loss)
        return caught.value, await book(macs, ordered=newer)

    caught, replacement = world.run(body)
    assert (caught.code, caught.retryable, caught.message) == ("timeout", True, STALE)
    assert replacement["created"] is True
    assert [row["state"] for row in rows(world)] == ["released", "assigned"]


def test_the_device_state_books_nothing_past_the_queue_or_the_end(world: MacWorld) -> None:
    world.add("mini-01")
    world.session_row(SESSION, TASK)

    async def body(macs: Macs) -> None:
        macs.queue.append("waiting")  # a mac.request waits for a box, maybe the one that created this booking
        await macs.follow(entry(SESSION, 1))
        macs.queue.clear()
        await macs.follow(entry(SESSION, 1, ends_at=stamp(START)))  # the booking ended

    world.run(body)
    assert rows(world) == []
    assert world.box_rows()["mini-01"]["state"] == "free"


def test_the_first_box_starts_the_booking_and_its_end_moves_with_the_start() -> None:
    thirty = timedelta(hours=30)
    plan = Plan(BOOKING, START + thirty, timedelta(hours=24), 1, "x", duration=thirty)
    later = START + timedelta(hours=2)
    # the order waited two hours for a box: the minimum period and the requested duration count from the start
    assert plan.period(later) == (later + timedelta(hours=24), START + timedelta(hours=32))
    short = dataclasses.replace(plan, ends=START + timedelta(hours=1), duration=timedelta(hours=1))
    assert short.period(later) == (later + timedelta(hours=24), later + timedelta(hours=24))
    # a member's booking names no duration to the runner: its end stands until the hub's next desired state
    member = dataclasses.replace(plan, duration=None)
    assert member.period(later) == (later + timedelta(hours=24), START + thirty)
    # a replacement starts nothing and never lasts past the booking's end
    again = dataclasses.replace(plan, taken_over=START + timedelta(hours=24))
    assert again.period(later) == (START + timedelta(hours=24), START + timedelta(hours=30))


def test_the_reconcile_step_follows_the_booking_end_the_hub_moved_with_the_start(
    world: MacWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.add("mini-01")
    held: dict[str, Macs] = {}

    async def body(macs: Macs) -> list[datetime]:
        held["macs"] = macs
        monkeypatch.setattr(reconcile, "existing", lambda context: held["macs"])
        await book(macs, ordered=order(ends_in=timedelta(hours=30)))
        found = []
        for ends in (START + timedelta(hours=31), START + timedelta(hours=26)):
            desired = {"mac_bookings": [entry(None, None, ends_at=stamp(ends))]}
            await reconcile.step(cast(Any, SimpleNamespace(context=None, desired=desired)))
            found.append(booked(world)["until"])
        return found

    assert world.run(body) == [START + timedelta(hours=31), START + timedelta(hours=26)]


def test_a_holder_with_a_running_job_on_an_unreachable_box_settles_it_lost(world: MacWorld) -> None:
    world.add("mini-01")

    async def body(macs: Macs) -> None:
        await book(macs)
        world.helper.jobs["j-00000000000a"] = Job(command="sleep 100")
        world.dead.add("mini-01")
        await macs.release(session(), {}, order={"booking_id": BOOKING})

    world.run(body)
    assert any(line.startswith("runner.mac hand_over_kill_failed") for line in world.logs)
    assert rows(world)[0]["holder"] is None


# -- a booking a member cancelled before it started (contracts/changes/MAC-BOOKING-CANCELLED.md) ----------------------


async def _step(desired: Any) -> None:
    await reconcile.step(cast(Any, SimpleNamespace(context=None, desired=desired)))


def _use(macs: Macs, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reconcile, "existing", lambda context: macs)


def test_a_cancelled_booking_ends_its_box_at_once(world: MacWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    """The device booked the box of a member's booking before the member's cancel reached it: the device state names
    the booking `cancelled`, and the reconcile step ends the box at once (`expired`) and erases it, not at the end of
    its own minimum period - the booking never started, and the hub charges its runtime nothing (ADR-1106 section 2)."""
    world.add("mini-01")
    world.session_row(SESSION, TASK)

    async def body(macs: Macs) -> list[list[dict[str, Any]]]:
        _use(macs, monkeypatch)
        seen = []
        await _step({"mac_bookings": [entry(SESSION, 1)]})  # the member's booking gets its box here
        seen.append(rows(world))
        world.now += timedelta(minutes=2)
        cancelled = entry(None, None, ends_at=stamp(world.now), cancelled=True)
        await _step({"mac_bookings": [cancelled]})
        seen.append(rows(world))
        await _step({"mac_bookings": [cancelled]})  # the same entry again changes nothing
        seen.append(rows(world))
        return seen

    booked_rows, ended, again = world.run(body)
    [row] = booked_rows
    assert (row["state"], row["booking"], row["holder"]) == ("assigned", BOOKING, SESSION)
    assert row["minimum_until"] == START + timedelta(hours=24)
    [row] = ended
    assert (row["state"], row["reason"]) == ("released", CANCELLED_REASON)
    assert CANCELLED_REASON == "expired"
    assert again == ended
    assert world.erasers["mdm"].started == ["mini-01"]
    assert [(state["state"], state["reason"]) for state in world.states()] == [
        ("assigned", None),
        ("released", "expired"),
    ]


def test_a_cancelled_entry_books_no_box(world: MacWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    world.add("mini-01")
    world.session_row(SESSION, TASK)

    async def body(macs: Macs) -> None:
        _use(macs, monkeypatch)
        # also with a holder named (the hub names none), a cancelled entry books nothing
        await _step({"mac_bookings": [entry(SESSION, 1, cancelled=True)]})

    world.run(body)
    assert rows(world) == []
    assert world.box_rows()["mini-01"]["state"] == "free"
    assert reconcile.booking_ends({"mac_bookings": [entry(SESSION, 1, cancelled=True)]}) == {}


def test_a_cancelled_entry_of_another_workgroup_ends_nothing(world: MacWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    world.add("mini-01")
    world.session_row(SESSION, TASK)

    async def body(macs: Macs) -> None:
        _use(macs, monkeypatch)
        await _step({"mac_bookings": [entry(SESSION, 1)]})
        await _step({"mac_bookings": [entry(None, None, wg_id=OTHER_WG, cancelled=True)]})

    world.run(body)
    [row] = rows(world)
    # no live entry names it now: kept until its minimum period passed, as for a booking the list no longer names
    assert (row["state"], row["until"]) == ("assigned", START + timedelta(hours=24))
    assert world.erasers["mdm"].started == []


def test_a_hub_that_only_stops_listing_the_booking_keeps_the_box_for_its_minimum(
    world: MacWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An older hub names no cancelled entry: the runner cannot tell a cancel from a booking pending on its request,
    so the box is kept until its own minimum period passed, as before."""
    world.add("mini-01")
    world.session_row(SESSION, TASK)

    async def body(macs: Macs) -> None:
        _use(macs, monkeypatch)
        await _step({"mac_bookings": [entry(SESSION, 1)]})
        await _step({"mac_bookings": []})

    world.run(body)
    [row] = rows(world)
    assert (row["state"], row["until"]) == ("assigned", START + timedelta(hours=24))
    assert world.erasers["mdm"].started == []


def test_only_a_true_cancelled_marks_an_entry() -> None:
    assert reconcile.cancelled({"cancelled": True}) is True
    for value in (False, None, "true", 1):
        assert reconcile.cancelled({"cancelled": value}) is False
    assert reconcile.cancelled({}) is False
