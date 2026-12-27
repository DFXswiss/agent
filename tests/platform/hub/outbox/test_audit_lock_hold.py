"""U-HUB-outbox-audit-lock-hold (ADR-1191): a push of many audited items gives the global audit lock back between them
(`agent_hub.outbox.process`, rule 2c), and a transaction that holds the lock for long writes its line
(`agent_hub.http.timing.lock_held`).

Before, the first transition of a push took the lock and kept it through all items behind it, up to 500, so every other
audited write of the hub waited for the whole push.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

import pytest

from agent_hub.audit.chain import wait_audit_lock
from agent_hub.db.pool import transaction
from agent_hub.http import timing
from agent_hub.outbox import process, routes
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.outbox.support import Outbox, item

OPERATIONS = 60
BOUND_S = 0.1


@pytest.fixture
def ops(outbox: Outbox, fleet: Fleet) -> Ops:
    return Ops(outbox, fleet)


def _transitions(ops: Ops, count: int) -> tuple[list[str], list[Any]]:
    """`count` accepted operations of one session and the push items that report each as `executing`."""
    session = ops.session()[1]
    operations = [ops.decide(session)[0] for _ in range(count)]
    first = ops.outbox.position() + 1
    at = ops.outbox.now(-0.01)
    return operations, [
        item(first + index, "operation_transition", {"operation_id": operation, "state": "executing", "at": at})
        for index, operation in enumerate(operations)
    ]


def test_a_part_ends_once_it_held_the_audit_lock_for_its_bound(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """With a bound of nothing each part takes one transition, so a push ends after `PARTS` of them; the pushes behind
    it take the rest, each item exactly once."""
    monkeypatch.setattr(process, "HOLD_SECONDS", 0.0, raising=False)
    monkeypatch.setattr(routes, "CUT_PUSH_SECONDS", 60.0, raising=False)
    operations, items = _transitions(ops, process.PARTS + 2)
    body = ops.outbox.ok(*items)
    first = items[0]["origin_seq"]
    taken = [{"origin_seq": first + index, "status": "ok"} for index in range(process.PARTS)]
    assert body == {"acked_through": first + process.PARTS - 1, "results": taken}
    assert ops.outbox.position() == body["acked_through"]
    states = [ops.state(operation) for operation in operations]
    assert states == ["executing"] * process.PARTS + ["accepted"] * 2
    # the runner pushes the rest from there; a push of all of them again finds the receipts of the first ones
    again = ops.outbox.statuses(*items)
    assert again[: process.PARTS] == [(entry["origin_seq"], "replayed", None) for entry in taken]
    assert [status for _seq, status, _error in again[process.PARTS :]] == ["ok", "ok"]
    for operation in operations:
        assert ops.state(operation) == "executing"
        assert [row[0] for row in ops.audit(operation)].count("operation.executing") == 1


def test_a_push_over_its_time_ends_behind_a_part_that_ended_for_its_hold(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The time of a push stays bounded too: after `CUT_PUSH_SECONDS` it answers what it stored and begins no other
    part, and the runner's next push takes the rest."""
    monkeypatch.setattr(process, "HOLD_SECONDS", 0.0, raising=False)
    monkeypatch.setattr(routes, "CUT_PUSH_SECONDS", 0.0, raising=False)
    operations, items = _transitions(ops, 2)
    first = items[0]["origin_seq"]
    assert ops.outbox.ok(*items) == {"acked_through": first, "results": [{"origin_seq": first, "status": "ok"}]}
    assert [ops.state(operation) for operation in operations] == ["executing", "accepted"]
    assert ops.outbox.statuses(items[1]) == [(first + 1, "ok", None)]
    assert ops.state(operations[1]) == "executing"


def test_items_without_the_audit_lock_share_one_part(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """The bound counts only the hold of the lock: usage items, which take none, all stay in one part."""
    monkeypatch.setattr(process, "HOLD_SECONDS", 0.0, raising=False)
    outbox = ops.outbox
    session = outbox.session()[1]
    count = process.PARTS + 3
    statuses = outbox.statuses(*(outbox.usage(seq, session) for seq in range(1, count + 1)))
    assert statuses == [(seq, "ok", None) for seq in range(1, count + 1)]


def test_a_long_hold_of_the_audit_lock_names_its_holder(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    lines: list[str] = []

    def kept(record: logging.LogRecord) -> None:
        lines.append(record.getMessage())

    monkeypatch.setattr(timing.LOG, "handle", kept)
    pool = ops.hub.pool
    with transaction(pool) as connection:
        wait_audit_lock(connection)
        with connection.transaction():  # a savepoint's end does not end the hold
            connection.execute("SELECT 1")
        time.sleep(timing.LOCK_HELD_SECONDS + 0.01)
        assert timing.audit_lock_held(connection) > timing.LOCK_HELD_SECONDS
    assert timing.audit_lock_held(connection) == 0.0
    held = [line for line in lines if line.startswith("hub.audit_lock ")]
    assert len(held) == 1
    assert "owner=" in held[0]
    lines.clear()
    with transaction(pool) as connection:
        wait_audit_lock(connection)
    with pool.connection() as connection:
        with connection.transaction(force_rollback=True):
            wait_audit_lock(connection)
            assert timing.audit_lock_held(connection) > 0.0
        assert timing.audit_lock_held(connection) == 0.0
    assert [line for line in lines if line.startswith("hub.audit_lock ")] == []


@pytest.mark.timing
def test_another_writer_waits_a_bounded_time_beside_a_push_of_many_transitions(ops: Ops) -> None:
    """A device reports `OPERATIONS` transitions at once, pushed from the acknowledged item on until all are stored,
    while another writer takes the audit lock again and again: every one of its waits and every push stays below
    100 ms, the push measured at its client, which is never less than at the hub."""
    operations, items = _transitions(ops, OPERATIONS)
    waits: list[float] = []
    done = threading.Event()

    def writer() -> None:
        while not done.is_set():
            with transaction(ops.hub.pool) as connection:
                begun = time.perf_counter()
                wait_audit_lock(connection)
                waits.append(time.perf_counter() - begun)
            time.sleep(0.001)

    beside = threading.Thread(target=writer)
    beside.start()
    requests: list[float] = []
    try:
        left = items
        while left:
            begun = time.perf_counter()
            body = ops.outbox.ok(*left)
            requests.append(time.perf_counter() - begun)
            assert body["acked_through"] >= left[0]["origin_seq"]
            left = [entry for entry in left if entry["origin_seq"] > body["acked_through"]]
    finally:
        done.set()
        beside.join(30)
    print(
        f"\naudit-lock-hold transitions={OPERATIONS} pushes={len(requests)} request_max_ms={max(requests) * 1000:.1f}"
        f" waits={len(waits)} wait_max_ms={max(waits) * 1000:.1f}"
    )
    assert {ops.state(operation) for operation in operations} == {"executing"}
    assert max(waits) < BOUND_S
    assert max(requests) < BOUND_S
