"""ADR-1191: the items of a part share one savepoint (`agent_hub.outbox.base.PushContext.savepoint`), and the `usage`
items of a push read their sessions and accesses once (`agent_hub.outbox.usagereads`).

- A refused item leaves nothing, whichever way it took the savepoint, and the items around it are stored.
- An item costs one round trip for the savepoint, sent with its writes where no answer is read.
- What a refused item held for the commit is dropped, what the items before it held stays.
- A push with an item that may change a session's row reads each session when its item runs."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.http import timing
from agent_hub.http.timing import TimedConnection
from agent_hub.models import limits
from agent_hub.outbox import base, handlers_metrics
from agent_hub.outbox.base import PushContext
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import NOT_CONTRACT, Outbox, item, new_vm, sample
from tests.platform.hub.outbox.test_push_start import sent

__all__ = ["sent"]  # the fixture by name, as pytest finds it here
MOVED = f"{base.UNMARK}; {base.MARK}"
WORK_VM = "wvm-0000e501"


def _stored(outbox: Outbox, table: str) -> list[str]:
    return sorted(row[0] for row in outbox.desk.rows(f"SELECT DISTINCT entity_id FROM hub.{table}"))


def test_a_refused_item_leaves_nothing_and_the_items_around_it_are_stored(outbox: Outbox, sent: list[str]) -> None:
    """The database refuses the `cpu_ratio` of two `metrics` items after it wrote the newest rows of their entities: one
    item sends its savepoint with its writes, the other, with a new work VM, takes it before them."""
    session, vm = outbox.session()[1], new_vm()
    outbox.ok(outbox.vm(1, vm))
    wrong = {"cpu_ratio": 1e300}
    pushed = outbox.push(
        outbox.usage(2, session),
        item(3, "metrics", {"samples": [sample("vm", vm, outbox.now(), **wrong)]}),
        outbox.usage(4, new_id()),
        item(5, "metrics", {"samples": [sample("workvm", WORK_VM, outbox.now(), session_id=session, **wrong)]}),
        item(6, "metrics", {"samples": [sample("session", session, outbox.now())]}),
        outbox.usage(7, session),
        extensions=NOT_CONTRACT,
    )
    assert pushed.status_code == 200, pushed.text
    results = [(found["origin_seq"], found["status"], found.get("error")) for found in pushed.json()["results"]]
    assert results == [
        (2, "ok", None),
        (3, "rejected", "request_invalid"),
        (4, "rejected", "not_found"),
        (5, "rejected", "request_invalid"),
        (6, "ok", None),
        (7, "ok", None),
    ]
    assert sent.count(handlers_metrics.LATEST) == 3
    assert _stored(outbox, "metric_sample") == _stored(outbox, "metric_latest") == [session]
    assert outbox.desk.rows("SELECT requests FROM hub.usage_counter WHERE session_id = %s", session) == [(2,)]
    assert outbox.position() == 7


def test_an_item_costs_one_round_trip_for_the_savepoint(outbox: Outbox, sent: list[str]) -> None:
    session = outbox.session()[1]
    outbox.ok(outbox.usage(1, session))
    samples = {"samples": [sample("session", session, outbox.now())]}
    outbox.ok(outbox.usage(2, session), outbox.usage(3, session), item(4, "metrics", samples), outbox.usage(5, session))
    marks = [statement for statement in sent if base.MARK in statement or base.UNMARK in statement]
    # the `metrics` item sends both commands in the pipeline of its writes; the last savepoint ends with the commit
    assert marks == [base.MARK, MOVED, base.UNMARK, base.MARK, MOVED]
    first = sent.index(base.UNMARK)
    assert sent[first : first + 5] == [
        base.UNMARK,
        base.MARK,
        handlers_metrics.LATEST,
        handlers_metrics.INSERT,
        timing.PIPELINE_WAIT,
    ]


def test_the_sessions_are_read_once_unless_an_item_may_change_them(outbox: Outbox, sent: list[str]) -> None:
    first, second = outbox.session()[1], outbox.session()[1]
    outbox.ok(outbox.usage(1, first))
    outbox.ok(outbox.usage(2, first), outbox.usage(3, second, output_tokens=0), outbox.usage(4, first))
    assert (sent.count(base.SESSION_FACTS), sent.count(limits.PLACED)) == (1, 1)
    outbox.ok(outbox.usage(5, second, output_tokens=0))  # no answered request: its access is not asked for
    assert (sent.count(base.SESSION_FACTS), sent.count(limits.PLACED)) == (1, 0)
    outbox.ok(outbox.usage(6, first), outbox.transition(7, first, "idle"), outbox.usage(8, first))
    assert (sent.count(base.SESSION_FACTS), sent.count(limits.PLACED)) == (2, 2)
    counted = "SELECT requests FROM hub.usage_counter WHERE session_id = %s"
    assert [outbox.desk.rows(counted, session) for session in (first, second)] == [[(5,)], [(2,)]]


@pytest.mark.parametrize("way", ["savepoint", "savepoint_sent"])
def test_what_a_refused_item_held_for_the_commit_is_dropped(outbox: Outbox, way: str) -> None:
    with outbox.hub.pool.connection() as connection, connection.transaction():
        assert isinstance(connection, TimedConnection)
        push = PushContext(connection=connection, device=UUID(outbox.device.id), now=outbox.hub.clock(), root_key=b"")
        block: Any = getattr(push, way)

        def refused() -> None:
            with block():
                connection.hold(["dropped"])
                raise ValueError("refused")

        with block():
            connection.hold(["kept"])
        with pytest.raises(ValueError, match="refused"):
            refused()
        assert connection.held == ("kept",)
        connection.held = ()  # a test's text never reaches the live bus
