"""U-HUB-capacity (ADR-1452 section 6): the balancing moves of idle work in the job `capacity.rebalance`.

The scene of the moves of ADR-631 (`test_moves.Moves`): tasks whose main sessions run on device `S`, the other
device `B`. `S` is not short here (its capacity warning is off), so only the balancing step can ask for a release; the
release itself is the protocol of ADR-631 and is tested there.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.capacity import balance, marks, rebalance, room
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.scheduler import delivery, occupancy
from agent_hub.scheduler.core import Capacity
from tests.platform.hub.capacity.test_model_move import _plan
from tests.platform.hub.capacity.test_moves import ROOM, Moves, moves
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.placement.test_placement import operator_choice

__all__ = ["moves"]

LATER = room.FRESH_SAMPLE.total_seconds() + 60
"""Seconds after which the work VM sample of `Moves.task` is no longer live and the session has been idle long."""


def calm(moves: Moves, *, later: float = LATER) -> None:
    """Time passes; both devices report again (fresh scores), `S` with room (not short)."""
    moves.desk.hub.clock.advance(later)
    moves.desk.online(moves.short, ROOM)
    moves.desk.online(moves.room, ROOM)


def tasks(moves: Moves, count: int, *, state: str = "idle") -> list[tuple[str, str]]:
    return [moves.task(state=state) for _ in range(count)]


def marked(moves: Moves, found: list[tuple[str, str]]) -> list[str]:
    """The sessions among `found` with an open mark, and their target is `B`."""
    sessions = [session for _task, session in found if moves.mark(session).open]
    assert all(moves.mark(session).target == moves.room.id for session in sessions)
    return sessions


def test_idle_work_moves_to_the_empty_device_one_at_a_time_and_stops_when_level(moves: Moves) -> None:
    """Three idle sessions on `S`, none on `B`: one is asked per round; the move in flight counts on `B`, so the next
    round asks no second one (2 against 1 is within one unit) - the moves never swing back."""
    found = tasks(moves, 3)
    calm(moves)
    assert moves.run() == 1
    assert len(marked(moves, found)) == 1
    # the next rounds: the mark in flight counts on its target, 2 against 1 improves nothing
    for _ in range(3):
        moves.desk.hub.clock.advance(16)
        moves.desk.online(moves.short, ROOM)
        moves.desk.online(moves.room, ROOM)
        assert moves.run() == 0
    assert len(marked(moves, found)) == 1


def test_an_uneven_start_converges_over_rounds(moves: Moves) -> None:
    """Four idle sessions on `S`, none on `B`. A released idle session without an undelivered prompt gets no next
    session until its next prompt (ADR-631), so after each finished move `S` holds one unit less and `B` none more:
    the rounds release one session each until `S` is within one unit of `B` (1 against 0), then nothing more. Each
    released task's next prompt goes to the stored target within the cooldown (`task.moved_at`)."""
    found = tasks(moves, 4)
    calm(moves)
    released: list[str] = []
    for _ in range(3):
        assert moves.run() == 1
        session = next(session for session in marked(moves, found) if session not in released)
        moves.answer(session, "releasing")
        moves.end(session)
        released.append(session)
        assert moves.mains(next(task for task, item in found if item == session))[-1][1] == "stopped"
        calm(moves, later=16)
    assert moves.run() == 0
    assert len(released) == 3
    assert moves.desk.rows(
        "SELECT count(*) FROM hub.task WHERE id = ANY(%s::uuid[]) AND moved_at IS NOT NULL",
        [task for task, session in found if session in released],
    ) == [(3,)]


def test_a_session_whose_device_answered_busy_is_left_alone_and_the_next_one_is_asked(moves: Moves) -> None:
    """A session that keeps files git does not hold answers `busy` every time. It is not asked again within the
    cooldown, so its prompts are not held back every round and the other idle sessions get their turn."""
    found = tasks(moves, 4)
    calm(moves)
    assert moves.run() == 1
    [first] = marked(moves, found)
    moves.answer(first, "busy")
    assert not moves.mark(first).open
    calm(moves, later=16)
    assert moves.run() == 1
    [second] = marked(moves, found)
    assert second != first
    moves.answer(second, "releasing")
    moves.end(second)
    for _task, session in found:  # only the first is left to ask
        if session not in (first, second):
            moves.desk.execute(
                "UPDATE hub.task SET moved_at = %s WHERE id = (SELECT task_id FROM hub.session WHERE id = %s)",
                moves.now() + marks.MOVE_COOLDOWN,
                session,
            )
    calm(moves, later=16)
    assert moves.run() == 0
    calm(moves, later=marks.MOVE_COOLDOWN.total_seconds())
    assert moves.run() == 1
    assert marked(moves, found) == [first]


def test_the_cooldown_after_busy_counts_from_the_answer_also_under_the_locks(moves: Moves) -> None:
    """Review 1 of #3095: a device that answered long after the request was asked again too early, since the cooldown
    counted from the request; and an answer that came while the job judged its list was not seen under the locks."""
    found = tasks(moves, 4)
    calm(moves)
    assert moves.run() == 1
    [first] = marked(moves, found)
    [task] = [task for task, session in found if session == first]
    for other, session in found:  # only the first is left to ask
        if session != first:
            moves.desk.execute(
                "UPDATE hub.task SET moved_at = %s WHERE id = %s", moves.now() + 2 * marks.MOVE_COOLDOWN, other
            )
    moves.desk.hub.clock.advance(40)
    moves.answer(first, "busy")

    def movable() -> bool:
        with transaction(moves.desk.hub.pool) as connection:
            return balance._movable(connection, UUID(task), UUID(first), moves.now())

    calm(moves, later=marks.MOVE_COOLDOWN.total_seconds() - 20)  # 20 s after the end of the time from the request
    assert moves.run() == 0
    assert not movable()
    calm(moves, later=21)
    assert movable()
    assert moves.run() == 1
    assert marked(moves, found) == [first]


def test_a_round_judges_only_the_longest_unused_sessions_up_to_its_bound(
    moves: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Of four idle sessions the longest unused one answered `busy` a minute ago. The balancing step lists no more than
    `TRIES_PER_DEVICE` of the others (two here), longest unused first (`balance.idle`); the list of a short device
    (`rebalance.candidates`) has no such bound and names all three."""
    monkeypatch.setattr(balance, "TRIES_PER_DEVICE", 2)
    found = []
    for _index in range(4):
        found.append(moves.task())
        moves.desk.hub.clock.advance(1)
    calm(moves)
    answered = moves.now() - timedelta(minutes=1)
    moves.desk.execute(
        "UPDATE hub.session SET release_requested_at = %s, release_closed_at = %s, release_outcome = 'busy',"
        " release_target = %s, release_cut = false, release_need_mib = 4096 WHERE id = %s",
        answered,
        answered,
        moves.room.id,
        found[0][1],
    )
    rest = [(UUID(task), UUID(session)) for task, session in found[1:]]
    with transaction(moves.desk.hub.pool) as connection:
        listed = balance.idle(connection, moves.short.id, moves.now())
        assert len(listed) == balance.TRIES_PER_DEVICE
        assert listed == rest[:2]
        assert rebalance.candidates(connection, moves.short.id, moves.now()) == rest
        assert all(balance._movable(connection, *pair, moves.now()) for pair in listed)


def test_a_session_with_a_live_work_vm_stays(moves: Moves) -> None:
    found = tasks(moves, 3)
    calm(moves)
    for _task, session in found:
        moves.workvm(session)  # a fresh sample of a running work VM
    assert moves.run() == 0
    assert marked(moves, found) == []


def test_a_session_that_ended_its_turn_lately_stays(moves: Moves) -> None:
    found = tasks(moves, 3)
    calm(moves, later=balance.IDLE_SECONDS - 60)
    moves.desk.execute("DELETE FROM hub.metric_sample")  # no live work VM: only the idle time holds it
    assert moves.run() == 0
    assert marked(moves, found) == []


@pytest.mark.parametrize("state", ["working", "resuming"])
def test_a_running_turn_is_never_interrupted(moves: Moves, state: str) -> None:
    found = tasks(moves, 3, state="working")
    if state == "resuming":
        for _task, session in found:
            moves.desk.execute("UPDATE hub.session SET state = 'resuming' WHERE id = %s", session)
    calm(moves)
    assert moves.run() == 0
    assert marked(moves, found) == []


def test_a_task_that_moved_within_the_cooldown_stays(moves: Moves) -> None:
    found = tasks(moves, 3)
    calm(moves)
    for task, _session in found:
        moves.desk.execute("UPDATE hub.task SET moved_at = %s WHERE id = %s", moves.now() - timedelta(minutes=5), task)
    assert moves.run() == 0
    for task, _session in found:
        moves.desk.execute(
            "UPDATE hub.task SET moved_at = %s WHERE id = %s",
            moves.now() - marks.MOVE_COOLDOWN - timedelta(seconds=1),
            task,
        )
    assert moves.run() == 1


def test_work_chosen_onto_its_device_by_an_operator_stays(moves: Moves) -> None:
    """Balancing is no reason to override a person's choice (unlike a device short of room, ADR-631)."""
    found = tasks(moves, 3)
    operator_choice(moves.desk, moves.fleet, found[0][0], moves.short.id)  # makes the writer an operator once
    for task, _session in found[1:]:
        response = moves.desk.scene.writer.browser.put(
            f"/v1/tasks/{task}/placement", json={"device_id": moves.short.id, "vm_id": None}
        )
        assert response.status_code == 200, response.text
    calm(moves)
    assert moves.run() == 0
    assert marked(moves, found) == []


def test_a_dedicated_mac_keeps_its_task(moves: Moves) -> None:
    found = tasks(moves, 2, state="working")
    for _task, session in found:
        operation, _answer = moves.ops.decide(session, "mac.request")
        moves.ops.finish(operation)
        moves.desk.transition(session, "idle")
    calm(moves)
    assert moves.run() == 0


def test_an_operation_in_progress_keeps_its_task(moves: Moves) -> None:
    found = tasks(moves, 2, state="working")
    for _task, session in found:
        moves.ops.decide(session, "test.run")
        moves.desk.transition(session, "idle")
    calm(moves)
    assert moves.run() == 0


def test_a_balanced_fleet_moves_nothing(moves: Moves) -> None:
    """One idle session on `S`, none on `B`: 1 against 0 is within one unit."""
    found = tasks(moves, 1)
    calm(moves)
    assert moves.run() == 0
    assert marked(moves, found) == []


def test_a_target_without_room_or_capacity_move_takes_nothing(moves: Moves) -> None:
    found = tasks(moves, 3)
    calm(moves)
    moves.desk.online(moves.room, {**ROOM, "memory_free_mib": 0})  # no free RAM: no room
    assert moves.run() == 0
    moves.desk.online(moves.room, ROOM)
    moves.desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", ["log.trust"], moves.room.id)
    assert moves.run() == 0  # `B` does not take a remote session (`capacity.move`)
    assert marked(moves, found) == []


def test_a_single_device_or_a_device_offline_balances_nothing(moves: Moves) -> None:
    tasks(moves, 3)
    calm(moves)
    moves.desk.offline(moves.room)
    assert moves.run() == 0


def test_a_release_asked_on_the_device_in_this_round_holds_the_balance(moves: Moves) -> None:
    found = tasks(moves, 4)
    calm(moves)
    moves.desk.execute(
        "UPDATE hub.session SET release_requested_at = %s, release_closed_at = %s, release_cut = false,"
        " release_need_mib = 0 WHERE id = %s",
        moves.now(),
        moves.now(),
        found[0][1],
    )
    assert moves.run() == 0


def test_the_shares_count_the_moves_in_flight(moves: Moves) -> None:
    found = tasks(moves, 3)
    calm(moves)
    with transaction(moves.desk.hub.pool) as connection:
        devices = room.devices(connection, moves.now(), 30)
        before = balance.fleet(connection, devices, locked=False)
        assert before.share(moves.short.id) > before.share(moves.room.id)
        assert balance.inflight(connection, sorted(devices)) == dict.fromkeys(devices, 0)
    assert moves.run() == 1
    with transaction(moves.desk.hub.pool) as connection:
        moving = balance.inflight(connection, sorted(devices))
        # a mark counts only on the devices asked for: its source alone, or its target alone
        assert balance.inflight(connection, [moves.short.id]) == {moves.short.id: -1}
        assert balance.inflight(connection, [moves.room.id]) == {moves.room.id: 1}
    assert (moving[moves.short.id], moving[moves.room.id]) == (-1, 1)
    # a marked session that takes no place on its source (suspended) takes no unit off it; its target still counts
    marked_session = marked(moves, found)[0]
    moves.desk.execute("UPDATE hub.session SET state = 'suspended' WHERE id = %s", marked_session)
    with transaction(moves.desk.hub.pool) as connection:
        moving = balance.inflight(connection, sorted(devices))
    assert (moving[moves.short.id], moving[moves.room.id]) == (0, 1)


def test_a_suspended_session_takes_no_place_and_is_not_balanced(moves: Moves) -> None:
    found = tasks(moves, 3)
    for _task, session in found:
        moves.desk.execute("UPDATE hub.session SET state = 'suspended' WHERE id = %s", session)
    calm(moves)
    assert moves.run() == 0
    assert marked(moves, found) == []


def test_the_targets_are_tried_by_their_share_once_they_take_the_session() -> None:
    """Reviewer's case with devices of different cores: the source holds 4 units on 4 cores; A holds 0 on 1 core
    (after the move 1 per core: no gain), B holds 1 on 8 cores (after the move a quarter: a gain). B is tried first."""
    found = balance.Fleet({"S": 4, "A": 0, "B": 1}, {"S": 4, "A": 1, "B": 8})
    ordered = sorted(["A", "B"], key=found.order_key)
    assert ordered == ["B", "A"]
    assert balance.improves(found.share("S"), found.units["B"], found.weights["B"]) is True
    assert balance.improves(found.share("S"), found.units["A"], found.weights["A"]) is False


def test_the_weights_are_those_of_the_decision_not_of_every_online_device() -> None:
    """Review 2 of #1452: a third online device that reports no cores does not turn the weights of a move between two
    devices that do into 1 each; the move is judged as the scheduler judges its candidates (A 36 cores 10 units, B 12
    cores 4 units: after a move B would hold 5/12 > 10/36 - no move)."""

    def device(key: str, cores: int | None) -> room.Device:
        optional = {} if cores is None else {"cpus": cores}
        return room.Device(key, "platform", None, Capacity(optional=optional), None)

    devices = {"A": device("A", 36), "B": device("B", 12), "C": device("C", None)}
    counted = balance.Fleet({"A": 10, "B": 4, "C": 0}, {"A": 1, "B": 1, "C": 1})
    found = balance.scoped(counted, devices, ["A", "B", "A"])
    assert (found.units, found.weights) == ({"A": 10, "B": 4}, {"A": 36, "B": 12})
    assert balance.improves(found.share("A"), found.units["B"], found.weights["B"]) is False
    # weighed over every online device it would have moved (10 > 5)
    assert balance.improves(counted.share("A"), counted.units["B"], counted.weights["B"]) is True


def test_equal_targets_keep_the_schedulers_order_never_a_device_id() -> None:
    """Two equal empty targets: the order they come in (the scheduler's, load score then turn) stays, whichever ID is
    smaller, so the leftover unit does not always fall on the smallest ID."""
    found = balance.Fleet({"S": 2, "A": 0, "B": 0}, {"S": 1, "A": 1, "B": 1})
    assert sorted(["B", "A"], key=found.order_key) == ["B", "A"]
    assert sorted(["A", "B"], key=found.order_key) == ["A", "B"]


def test_an_improving_target_without_room_beside_its_bookings_takes_nothing(moves: Moves) -> None:
    """`B` would improve the distribution, but a move booked there takes its room (`room.booked_mib`): nothing is
    asked."""
    found = tasks(moves, 4)
    calm(moves)
    moves.desk.execute(
        "UPDATE hub.session SET release_requested_at = %s, release_target = %s, release_cut = false,"
        " release_need_mib = 1000000 WHERE id = %s",
        moves.now() - timedelta(seconds=60),
        moves.room.id,
        found[0][1],
    )
    assert moves.run() == 0
    assert marked(moves, found[1:]) == []


@pytest.mark.parametrize(("cores", "asked"), [(8, 0), (16, 1)])
def test_an_image_build_placed_after_the_plan_takes_the_targets_free_cores(
    moves: Moves, monkeypatch: pytest.MonkeyPatch, cores: int, asked: int
) -> None:
    """Review 1 of #3196: `B` is half free and gets a build of four cores between the plan and the placement lock. With
    eight cores nothing is left for the session, although its RAM would hold it (the build's row names no RAM), so
    nothing is asked; with sixteen the session still fits beside the build."""
    monkeypatch.setitem(occupancy._bound, "central_images", True)
    found = tasks(moves, 4)
    calm(moves)
    for device in (moves.short, moves.room):
        moves.desk.online(device, {**ROOM, "cpus": cores}, load=(50, 10))
    planned = room.for_moves
    built: list[str] = []

    def build_after_the_plan(connection: Any, plan: room.Plan) -> room.Plan:
        chosen = planned(connection, plan)
        if not built:
            built.append(uuid7())
            moves.desk.execute(
                "INSERT INTO hub.vm_image_build (id, kind, source_commit, task_id, cpus, timeout_seconds, max_bytes,"
                " state, device_id, executor_id, placements, created_at, placed_at, ordinal)"
                " VALUES (%s, 'work', %s, %s, 4, 3600, 17179869184, 'placed', %s, %s, 1, %s, %s, 1)",
                built[0], "a" * 40, found[0][0], moves.room.id, moves.short.id, moves.now(), moves.now(),
            )  # fmt: skip
        return chosen

    monkeypatch.setattr(room, "for_moves", build_after_the_plan)
    assert moves.run() == asked
    assert len(built) == 1
    assert len(marked(moves, found)) == asked


@pytest.fixture
def late() -> Iterator[Callable[[Moves, Actor], None]]:
    """Too many prompts wait on a device: its runner is delayed (`agent_hub.scheduler.delivery`)."""

    def mark(moves: Moves, device: Actor) -> None:
        waits = delivery.Waits(delivery.DELAYED_THRESHOLD, 60.0)
        delivery.STATE.keep(delivery.Measured(moves.now(), {device.id: waits}))

    delivery.STATE.keep(None)
    yield mark
    delivery.STATE.keep(None)


@pytest.mark.parametrize("room_on_b", [True, False])
def test_no_idle_work_moves_to_a_delayed_device_although_it_holds_the_least(
    moves: Moves, late: Callable[[Moves, Actor], None], room_on_b: bool
) -> None:
    """Review 1 of #3095: `B` holds one session, `C` none but its runner is delayed. The idle work goes to `B`, and
    stays where it is when `B` has no room. Once the runner of `C` delivers again, `C` takes it."""
    third = moves.device()
    found = [moves.task(away=(third,)) for _ in range(5)]
    moves.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", moves.room.id, found[0][1])
    calm(moves)
    moves.desk.online(third, ROOM)
    if not room_on_b:
        moves.desk.online(moves.room, {**ROOM, "memory_free_mib": 0})
    late(moves, third)
    assert moves.run() == int(room_on_b)
    assert [moves.mark(session).target for _task, session in found if moves.mark(session).open] == (
        [moves.room.id] if room_on_b else []
    )
    if not room_on_b:
        delivery.STATE.keep(None)
        assert moves.run() == 1
        assert [moves.mark(session).target for _task, session in found if moves.mark(session).open] == [third.id]


def test_a_delayed_stored_target_is_taken_last(moves: Moves, late: Callable[[Moves, Actor], None]) -> None:
    """Reviews of #3095: the target stored at the release request became delayed since: the next session goes to
    another device with room."""
    third = moves.device()
    task, _session = moves.task(away=(third,))
    for expected in (third, moves.room):
        _row, plan = _plan(moves, task)
        assert {item.device_id for item in plan.candidates} == {moves.room.id, third.id}
        with moves.desk.hub.pool.connection() as connection:
            target = room.pick(connection, plan, moves.now(), prefer=third.id)
        assert target is not None
        assert target.device_id == expected.id
        late(moves, third)


def test_fewer_than_two_devices_balance_nothing(moves: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    tasks(moves, 3)
    calm(moves)
    only = room.devices
    monkeypatch.setattr(room, "devices", lambda *args: dict(list(only(*args).items())[:1]))
    assert balance.run(moves.context) == 0
