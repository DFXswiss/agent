"""U-HUB-outbox-part-holds (ADR-5802): a part of a push holds fewer reports when the parts before it held the audit lock
too long, and more again when they did not (`agent_hub.outbox.holds`)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest

from agent_hub.audit import chain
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


def steps(ops: Ops, count: int, **step: str) -> tuple[list[str], list[Json]]:
    session = ops.session()[1]
    names = [ops.decide(session)[0] for _ in range(count)]
    return names, [
        item(at, "operation_transition", {"operation_id": name, "at": ops.outbox.now(-0.01), "state": "executing"} | step)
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


def test_a_part_whose_time_is_up_ends_before_its_next_report_and_leaves_the_rest_to_the_next_one(
    ops: Ops, pushes: parts.Pushes, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An event belongs to the part of the report before it; every item is stored once, in the order of the queue."""
    monkeypatch.setattr(process.PACE, "items_seconds", 0.0)
    names, (first, second) = steps(ops, 2)
    session = ops.session()[1]
    later = {**second, "origin_seq": 3}
    items = [first, ops.outbox.output(2, session), later, ops.outbox.output(4, session), ops.outbox.output(5, session)]
    assert ops.outbox.statuses(*items) == [(seq, "ok", None) for seq in range(1, 6)]
    assert counted(pushes) == {2: 1}
    assert {ops.state(name) for name in names} == {"executing"}
    found = ops.outbox.desk.rows("SELECT origin_seq FROM hub.event WHERE origin_seq IS NOT NULL ORDER BY scope_seq")
    assert [seq for (seq,) in found] == [2, 4, 5]


def test_a_part_ends_behind_the_measurements_it_ran_ahead(
    ops: Ops, pushes: parts.Pushes, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What a `usage` item wrote before the lock is stored with its part, so no step before it ends the part."""
    monkeypatch.setattr(process.PACE, "items_seconds", 0.0)
    names, (first, second, third) = steps(ops, 3)
    session = ops.session()[1]
    items = [
        first,
        ops.outbox.output(2, session),
        {**second, "origin_seq": 3},
        ops.outbox.usage(4, session),
        {**third, "origin_seq": 5},
    ]
    assert ops.outbox.statuses(*items) == [(seq, "ok", None) for seq in range(1, 6)]
    assert counted(pushes) == {2: 1}
    assert {ops.state(name) for name in names} == {"executing"}


def test_the_audit_rows_of_the_steps_of_a_part_are_appended_once_in_their_order(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    appended: list[int] = []
    append = chain._append

    def counting(connection: Any, rows: Sequence[chain.AuditRow], *, wait: bool) -> Any:
        appended.extend([len(rows)] if rows else [])
        return append(connection, rows, wait=wait)

    names, items = steps(ops, 3, state="expired", error_code="timeout")  # only its end leaves a row of an operation
    monkeypatch.setattr(chain, "_append", counting)
    assert ops.outbox.ok(*items)["acked_through"] == 3
    assert appended == [3]
    rows = ops.outbox.desk.rows("SELECT target_id FROM hub.audit WHERE action = 'operation.expired' ORDER BY seq")
    assert [target for (target,) in rows] == names


def test_a_push_of_parts_without_time_ends_at_its_limit_and_names_the_last_item_it_stored(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(process.PACE, "items_seconds", 0.0)
    names, items = steps(ops, process.PARTS + 2)
    assert ops.outbox.ok(*items)["acked_through"] == process.PARTS
    assert ops.outbox.ok(*items[process.PARTS :])["acked_through"] == len(items)
    assert {ops.state(name) for name in names} == {"executing"}


def test_a_push_without_a_report_says_nothing_of_the_pace(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(process.PACE, "seconds", 1e-6)
    assert ops.outbox.ok(ops.outbox.output(1, ops.session()[1]))["acked_through"] == 1
    assert process.PACE.reports() == process.REPORTS_MOST
