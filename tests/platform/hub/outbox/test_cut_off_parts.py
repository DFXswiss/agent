"""U-HUB-outbox-cut-off-parts (ADR-1191): the end of a start that a restart of the runner cut off ends its part of a
push (`agent_hub.outbox.process.part_of`, `_cut_off`, rule 2a).

A runner that comes back fails every start it finds without a start task with `device_shutdown`, all of them in one
push, and each end may create the session's next attempt in its transaction. So a transaction stores at most one of
them and a push at most `PARTS`; the runner's next push brings the others.
"""

from __future__ import annotations

import pytest

from agent_hub.outbox import parts, process
from agent_hub.outbox.bodies import RawItem
from tests.platform.hub.events.support import Json
from tests.platform.hub.outbox.support import Outbox

SESSION = "01930000-0000-7000-8000-000000000001"


@pytest.fixture(autouse=True)
def pushes(monkeypatch: pytest.MonkeyPatch) -> parts.Pushes:
    """The figures from zero on, as after a start of the hub."""
    found = parts.Pushes()
    monkeypatch.setattr(parts, "PUSHES", found)
    return found


def counted(pushes: parts.Pushes) -> tuple[dict[int, int], int]:
    """The numbers of parts that occurred with their pushes, and the pushes that ended at the limit."""
    counts, limited = pushes.snapshot()
    return {number: count for number, count in counts.items() if count}, limited


def ended(seq: int, state: str = "failed", reason: str | None = "device_shutdown") -> RawItem:
    """A `session_transition` as the push carries it, unchecked."""
    body = {"session_id": SESSION, "state": state, "reason": reason, "at": "2027-01-01T00:00:00.000Z"}
    return RawItem(origin_seq=seq, item_kind="session_transition", body=body)


def size(items: list[RawItem], last: int = 0) -> int:
    """`part_of` for a push without events, where no item is asked whether it is free and none is unlogged."""
    return process.part_of(items, last, lambda _item: True, lambda _item: False)


def test_a_cut_off_start_is_the_last_item_of_its_part() -> None:
    usage = RawItem(origin_seq=4, item_kind="usage", body={})
    assert size([ended(1), ended(2), ended(3), usage]) == 1
    # the items before it share its part, the ones behind it begin the next
    assert size([ended(1, "vm_ready", None), ended(2, "failed", "agent_exited"), ended(3), ended(4)]) == 3
    # a resend takes no part: the first new one ends it
    assert size([ended(1), ended(2), ended(3)], last=1) == 2
    assert size([ended(1), ended(2)], last=2) == 2


@pytest.mark.parametrize(
    ("state", "reason"),
    [
        ("failed", "capacity_exhausted"),
        ("failed", "guest_unreachable"),
        ("failed", None),
        ("stopped", "device_shutdown"),
        ("stopping", "device_shutdown"),
    ],
)
def test_every_other_end_shares_its_part_as_before(state: str, reason: str | None) -> None:
    assert size([ended(1, state, reason), ended(2, state, reason), ended(3, state, reason)]) == 3


def test_an_item_of_another_kind_with_the_same_words_ends_no_part() -> None:
    body = {"state": "failed", "reason": "device_shutdown"}
    items = [RawItem(origin_seq=seq, item_kind="operation_transition", body=body) for seq in (1, 2)]
    assert size(items) == 2


def burst(outbox: Outbox, count: int) -> list[Json]:
    """`count` sessions of the device, each reported `failed` with `device_shutdown` in one push."""
    sessions = [outbox.session()[1] for _ in range(count)]
    return [outbox.transition(seq, session, "failed", "device_shutdown") for seq, session in enumerate(sessions, 1)]


def test_a_push_stores_each_cut_off_start_in_a_transaction_of_its_own(outbox: Outbox, pushes: parts.Pushes) -> None:
    items = burst(outbox, 2)
    assert outbox.ok(*items)["acked_through"] == 2
    assert counted(pushes) == ({2: 1}, 0)
    assert outbox.position() == 2


def test_a_burst_beyond_the_parts_of_a_push_comes_with_the_next_push(outbox: Outbox, pushes: parts.Pushes) -> None:
    """One more than a push stores: it ends at the limit with the last one left, which the next push stores."""
    items = burst(outbox, process.PARTS + 1)
    assert outbox.ok(*items)["acked_through"] == process.PARTS
    assert counted(pushes) == ({process.PARTS: 1}, 1)
    assert outbox.statuses(*items[process.PARTS :]) == [(process.PARTS + 1, "ok", None)]
    assert counted(pushes) == ({1: 1, process.PARTS: 1}, 1)
