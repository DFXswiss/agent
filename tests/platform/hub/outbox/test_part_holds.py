"""U-HUB-outbox-part-holds (ADR-5802): a part of a push holds fewer reports when the parts before it held the audit lock
too long, and more again when they did not (`agent_hub.outbox.holds`)."""

from __future__ import annotations

import pytest

from agent_hub.outbox import parts, process
from agent_hub.outbox.holds import BEGIN, HOLD_SECONDS, Pace
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.events.support import Json
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.outbox.support import Outbox, item


def test_a_pace_begins_small_and_grows_by_one_with_every_short_full_part() -> None:
    pace = Pace(6)
    assert pace.reports() == BEGIN == 4
    for expected in (5, 6, 6):
        pace.held(pace.reports(), HOLD_SECONDS / 4)
        assert pace.reports() == expected


def test_a_part_that_was_not_full_or_not_short_lets_the_next_one_grow_by_none() -> None:
    pace = Pace(16)
    pace.held(pace.reports() - 1, HOLD_SECONDS / 4)
    pace.held(pace.reports(), HOLD_SECONDS * 0.9)
    assert pace.reports() == BEGIN


def test_a_long_hold_cuts_the_next_part_in_its_proportion_and_never_below_one() -> None:
    pace = Pace(16, begin=16)
    pace.held(16, HOLD_SECONDS * 4)
    assert pace.reports() == 4
    pace.held(2, HOLD_SECONDS * 1.1)  # a small part that was slow says more than the figure
    assert pace.reports() == 1
    pace.held(1, HOLD_SECONDS * 50)
    assert pace.reports() == 1


def test_a_long_hold_of_a_large_part_raises_no_smaller_figure() -> None:
    """Two pushes run at a time: the one that began before the cut ends after it."""
    pace = Pace(16, begin=2)
    pace.held(16, HOLD_SECONDS * 1.1)
    assert pace.reports() == 2


@pytest.fixture
def ops(outbox: Outbox, fleet: Fleet) -> Ops:
    return Ops(outbox, fleet)


@pytest.fixture
def pushes(monkeypatch: pytest.MonkeyPatch) -> parts.Pushes:
    found = parts.Pushes()
    monkeypatch.setattr(parts, "PUSHES", found)
    return found


def counted(pushes: parts.Pushes) -> dict[int, int]:
    return {number: count for number, count in pushes.snapshot()[0].items() if count}


def steps(ops: Ops, count: int) -> tuple[list[str], list[Json]]:
    session = ops.session()[1]
    names = [ops.decide(session)[0] for _ in range(count)]
    return names, [
        item(
            at, "operation_transition", {"operation_id": name, "state": "executing", "at": ops.outbox.now(-0.01)}
        )
        for at, name in enumerate(names, 1)
    ]


@pytest.mark.parametrize("events", [True, False])
def test_a_push_stores_its_steps_in_parts_of_the_pace(
    ops: Ops, pushes: parts.Pushes, monkeypatch: pytest.MonkeyPatch, events: bool
) -> None:
    """With and without an event beside them: every step is stored once, in the order of the queue."""
    monkeypatch.setattr(process.PACE, "_now", 2)
    names, items = steps(ops, 5)
    if events:
        items.append(ops.outbox.output(6, ops.session()[1]))
    monkeypatch.setattr(process.PACE, "most", 2)
    assert ops.outbox.statuses(*items) == [(seq, "ok", None) for seq in range(1, len(items) + 1)]
    assert counted(pushes) == {3: 1}
    assert {ops.state(name) for name in names} == {"executing"}


def test_the_time_a_part_held_the_lock_cuts_the_next_one(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(process.PACE, "seconds", 1e-6)
    _names, items = steps(ops, 2)
    assert ops.outbox.ok(*items, ops.outbox.output(3, ops.session()[1]))["acked_through"] == 3
    assert process.PACE.reports() == 1


def test_a_push_without_a_report_says_nothing_of_the_pace(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(process.PACE, "seconds", 1e-6)
    assert ops.outbox.ok(ops.outbox.output(1, ops.session()[1]))["acked_through"] == 1
    assert process.PACE.reports() == process.REPORTS_MOST
