"""U-HUB-scheduler (ADR-3361): what the scheduler's worker reads for a waiting session before its turn takes any lock
(`agent_hub.scheduler.ahead`), and that the turn decides on what holds under its locks."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest

from agent_hub.db.pool import transaction
from agent_hub.models import access
from agent_hub.scheduler import ahead, occupancy, reschedule, settings
from agent_hub.sessions import child_retry, lifecycle
from tests.platform.hub.operations.conftest import ops, outbox
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_remote_children import SUBAGENT, _capacity, _short
from tests.platform.hub.scheduler.test_placement_routes_timing import _ENDED
from tests.platform.hub.scheduler.test_reschedule import waiting
from tests.platform.hub.tasks.support import Desk

__all__ = ["ops", "outbox"]
ONLINE_SECONDS = 30
ADVISORY = "SELECT count(*) FROM pg_catalog.pg_locks WHERE pid = pg_backend_pid() AND locktype = 'advisory'"


@pytest.fixture(autouse=True)
def bound(desk: Desk) -> Iterator[None]:
    settings.bind(desk.hub.config)
    yield
    settings.unbind()


@pytest.fixture
def looked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The devices the plans looked at the access for, in order."""
    found: list[str] = []
    real = access.look_ahead

    def spied(connection: Any, session: Any, device: UUID, now: Any) -> Any:
        found.append(str(device))
        return real(connection, session, device, now)

    monkeypatch.setattr(access, "look_ahead", spied)
    return found


def _online(desk: Desk) -> None:
    desk.online(desk.scene.device)
    desk.online(desk.scene.other_device)


def _planned(desk: Desk, task: str, session: str) -> ahead.Plan | None:
    with transaction(desk.hub.pool) as connection:
        found = ahead.plan(
            connection,
            UUID(session),
            UUID(task),
            UUID(desk.wg),
            now=desk.hub.clock(),
            online_seconds=ONLINE_SECONDS,
        )
        assert connection.execute(ADVISORY).fetchone() == (0,), "a plan takes no lock"
    return found


def _place(desk: Desk) -> int:
    return reschedule.reschedule(desk.hub.app.state.hub, [UUID(desk.wg)])


def test_the_plan_is_read_before_the_turn_and_the_turn_takes_it(
    desk: Desk, looked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _task, session = waiting(desk)
    _online(desk)
    seen: list[tuple[str, Any]] = []
    real_plan, real_turn, real_place = ahead.plan, reschedule._turn, lifecycle.place

    def plan(*args: Any, **options: Any) -> Any:
        found = real_plan(*args, **options)
        seen.append(("plan", found))
        return found

    def turn(*args: Any, **options: Any) -> int:
        seen.append(("turn", ahead.of(UUID(session))))
        return real_turn(*args, **options)

    def place(*args: Any, **options: Any) -> Any:
        seen.append(("place", options["ahead"]))
        return real_place(*args, **options)

    monkeypatch.setattr(ahead, "plan", plan)
    monkeypatch.setattr(reschedule, "_turn", turn)
    monkeypatch.setattr(reschedule, "place", place)
    assert _place(desk) == 1
    [(_, planned), (_, current), (_, given)] = seen
    assert [name for name, _found in seen] == ["plan", "turn", "place"]
    assert planned is not None
    assert current is planned
    assert given is planned.access is not None
    assert ahead.of(UUID(session)) is None, "the plan ends with the pass"


def test_the_plan_looks_at_the_device_the_turn_takes_also_among_equal_ones(desk: Desk, looked: list[str]) -> None:
    """Equal devices take turns (ADR-1452): the plan knows the coming one, whichever it is. Each session ends before the
    next one waits, else that one joins its VM and goes to its device (ADR-3028)."""
    taken = []
    for _ in range(4):
        task, session = waiting(desk)
        _online(desk)
        looked.clear()
        assert _place(desk) == 1
        taken.append(str(desk.session(session)["device_id"]))
        assert looked == [taken[-1]]
        desk.execute(_ENDED, desk.hub.clock(), task)
    assert set(taken) == {desk.scene.device.id, desk.scene.other_device.id}


def test_a_device_that_left_after_the_plan_takes_no_session(
    desk: Desk, looked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The turn reads the candidates under its locks: the plan's device is gone, so the other one takes the session."""
    _task, session = waiting(desk)
    _online(desk)
    both = {device.id: device for device in (desk.scene.device, desk.scene.other_device)}
    real = reschedule._turn

    def turn(*args: Any, **options: Any) -> int:
        desk.offline(both[looked[-1]])
        return real(*args, **options)

    monkeypatch.setattr(reschedule, "_turn", turn)
    assert _place(desk) == 1
    [other] = set(both) - set(looked)
    assert str(desk.session(session)["device_id"]) == other


def test_there_is_no_plan_for_a_session_that_no_longer_waits_or_without_a_candidate(
    desk: Desk, looked: list[str]
) -> None:
    task, session = waiting(desk)
    found = _planned(desk, task, session)
    assert found is not None
    assert (found.access, found.reached.judged) == (None, frozenset()), "no device would take it now"
    desk.execute("UPDATE hub.wg_device SET unassigned_seq = 99 WHERE wg_id = %s", desk.wg)
    assert _planned(desk, task, session) is None
    desk.execute("UPDATE hub.wg_device SET unassigned_seq = NULL WHERE wg_id = %s", desk.wg)
    _online(desk)
    assert _planned(desk, task, session) is not None
    assert _place(desk) == 1
    assert _planned(desk, task, session) is None


def test_a_session_has_its_plan_only_during_its_own_turn(desk: Desk, looked: list[str]) -> None:
    sessions = [waiting(desk) for _ in range(2)]
    _online(desk)
    rows = [(UUID(session), UUID(task), UUID(desk.wg), False) for task, session in sessions]
    planned = ahead.Planned(desk.hub.app.state.hub, rows, ONLINE_SECONDS)
    first, second = (row[0] for row in rows)
    kept = []
    for row in planned:
        other = second if row[0] == first else first
        assert ahead.of(other) is None
        kept.append(ahead.of(row[0]))
    assert [None if plan is None else plan.session for plan in kept] == [first, second]
    assert ahead.of(second) is None


def test_a_session_whose_turn_met_a_held_lock_is_planned_again_in_the_next_round(
    desk: Desk, looked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _task, session = waiting(desk)
    _online(desk)
    plans: list[Any] = []
    real = reschedule._turn

    def turn(*args: Any, **options: Any) -> int:
        plans.append(ahead.of(UUID(session)))
        if len(plans) == 1:
            raise occupancy.PlacementHeld
        return real(*args, **options)

    monkeypatch.setattr(reschedule, "_turn", turn)
    monkeypatch.setattr(reschedule, "ROUND_PAUSE_SECONDS", 0)
    assert _place(desk) == 1
    assert len(plans) == 2
    assert None not in plans
    assert plans[0] is not plans[1]


def test_the_coming_turn_is_the_one_the_next_decision_gets(desk: Desk) -> None:
    with transaction(desk.hub.pool) as connection:
        assert occupancy.coming_turn(connection) == 0, "no decision was made yet"
        for _ in range(3):
            coming = occupancy.coming_turn(connection)
            assert occupancy.coming_turn(connection) == coming, "asking takes no turn"
            assert occupancy.next_turn(connection) == coming


def test_a_waiting_child_is_planned_on_a_device_its_filter_lets_through(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A first child that waits for room: its plan asks only the devices the sweep may place it on - here not its
    parent's, which announced no `subagent.beside` -, and its placement gets the look."""
    task, parent = ops.session()
    _short(ops, ops.device)
    _capacity(ops, ops.scene.other_device, children=0.5, low=True)
    child = str(ops.decide(parent, SUBAGENT)[1]["child_session_id"])
    ops.desk.execute("DELETE FROM hub.device_vm_queue")
    for device in (ops.device, ops.scene.other_device):
        _capacity(ops, device, children=3)
    found = _planned(ops.desk, task, child)
    assert found is not None
    assert found.reached.judged == {ops.scene.other_device.id}
    given: list[Any] = []
    real = child_retry.place

    def place(*args: Any, **options: Any) -> None:
        given.append(options["ahead"])
        real(*args, **options)

    monkeypatch.setattr(child_retry, "place", place)
    assert _place(ops.desk) == 1
    assert ops.desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", child) == [
        (ops.scene.other_device.id,)
    ]
    assert len(given) == 1
    assert given[0] is not None
