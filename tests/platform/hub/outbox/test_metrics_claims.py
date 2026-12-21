"""U-HUB-outbox (task 01a298c9): two devices that report the first samples of the same work VM at the same time
(`handlers_metrics.LATEST` is the claim, module docstring of `handlers_metrics`).

The pushes are interleaved deterministically: `Gates` holds a device's item inside its push's transaction, before its
writes (`before`) or after them and before its commit (`after`), until the test releases it; a push that waits for
another one's row is seen in `pg_locks`. The loser stores no sample, newest row or test VM row under the contested
work VM and its item still succeeds; the first reporter keeps everything; when the first one rolls back, the second
one's claim holds; a `metric_latest` row without samples (raw samples are kept 7 h, the newest row for ever) is taken
over as before; pushes of other work VMs never wait. A held push is released within milliseconds of the other one
waiting, so every statement stays inside the hub's budget (`tests/platform/hub/statement_budget.py`).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import psycopg
import pytest
from psycopg import Cursor

from agent_hub.outbox import handlers_metrics
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.outbox.support import Outbox, item, sample

ORIGINAL = handlers_metrics.store
VMS = [f"wvm-0000ab{index:02x}" for index in range(40)]
WAITING = (
    "SELECT count(*) FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid"
    " WHERE NOT l.granted AND l.locktype = 'transactionid' AND a.datname = current_database()"
)
"""A push of this test's database waiting for another transaction (the wait of `ON CONFLICT` on an uncommitted
inserter); other databases of the same server (other test workers) do not count."""


@dataclass
class Gate:
    arrived: threading.Event = field(default_factory=threading.Event)
    release: threading.Event = field(default_factory=threading.Event)


@dataclass
class Gates:
    """Holds of `handlers_metrics.store` per device (module docstring) and what each call lost."""

    before: dict[str, Gate] = field(default_factory=dict)
    after: dict[str, Gate] = field(default_factory=dict)
    fail_after: set[str] = field(default_factory=set)
    lost: dict[str, list[set[str]]] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def __call__(
        self,
        cursor: Cursor[Any],
        rows: list[tuple[Any, ...]],
        latest: list[tuple[Any, ...]],
        fresh: dict[str, handlers_metrics.Seen],
    ) -> set[str]:
        device = str(rows[0][3]) if rows else ""
        hold(self.before.get(device))
        lost = ORIGINAL(cursor, rows, latest, fresh)
        with self.lock:
            self.lost.setdefault(device, []).append(lost)
        hold(self.after.get(device))
        if device in self.fail_after:
            raise RuntimeError("the push fails after its writes (test)")
        return lost


def hold(gate: Gate | None) -> None:
    if gate is not None:
        gate.arrived.set()
        assert gate.release.wait(30)


@pytest.fixture
def gates(monkeypatch: pytest.MonkeyPatch) -> Gates:
    found = Gates()
    monkeypatch.setattr(handlers_metrics, "store", found)
    return found


@pytest.fixture
def watch(migrated_db: HubDatabase) -> Iterator[psycopg.Connection[Any]]:
    """A connection of its own to see waiting locks: the hub's pool may be held by the pushes the test holds."""
    with psycopg.connect(**{**migrated_db.admin_params, "dbname": migrated_db.name}, autocommit=True) as connection:
        yield connection


def first_samples(outbox: Outbox, session: str, seconds: float, vms: list[str] = VMS) -> list[dict[str, Any]]:
    return [sample("workvm", vm, outbox.now(seconds), session_id=session, cpus=2, purpose="ci") for vm in vms]


def in_thread(target: Any, *args: Any, **kwargs: Any) -> tuple[threading.Thread, dict[str, Any]]:
    result: dict[str, Any] = {}

    def run() -> None:
        result["value"] = target(*args, **kwargs)

    thread = threading.Thread(target=run)
    thread.start()
    return thread, result


def wait_for_a_waiter(watch: psycopg.Connection[Any]) -> None:
    """Until a statement waits for a lock (the second push at the claim), polled every 2 ms."""
    deadline = time.monotonic() + 10
    while (watch.execute(WAITING).fetchone() or (0,))[0] == 0:
        assert time.monotonic() < deadline, "no push waits for the claim"
        time.sleep(0.002)


def owners_of(outbox: Outbox) -> dict[str, set[tuple[str, str]]]:
    tables = {
        "metric_sample": "SELECT DISTINCT device_id::text, session_id::text FROM hub.metric_sample",
        "metric_latest": "SELECT DISTINCT device_id::text, session_id::text FROM hub.metric_latest",
        "test_vm": "SELECT DISTINCT device_id::text, session_id::text FROM hub.test_vm",
    }
    return {table: set(outbox.desk.rows(query)) for table, query in tables.items()}


def test_both_checked_before_either_writes(outbox: Outbox, gates: Gates) -> None:
    """Both pushes read no stored sample and keep their samples by the checks; the first one to write wins."""
    other = outbox.scene.other_device
    _task, mine = outbox.session()
    _task, foreign = outbox.session(other)
    gates.before[outbox.device.id], gates.before[other.id] = Gate(), Gate()
    first, first_result = in_thread(outbox.statuses, item(1, "metrics", {"samples": first_samples(outbox, mine, 0)}))
    second, second_result = in_thread(
        outbox.statuses, item(1, "metrics", {"samples": first_samples(outbox, foreign, 1)}), device=other
    )
    assert gates.before[outbox.device.id].arrived.wait(30)
    assert gates.before[other.id].arrived.wait(30)
    gates.before[outbox.device.id].release.set()
    first.join(30)
    gates.before[other.id].release.set()
    second.join(30)
    assert first_result["value"] == [(1, "ok", None)]
    assert second_result["value"] == [(1, "ok", None)]  # the loser's item still succeeds
    assert gates.lost == {outbox.device.id: [set()], other.id: [set(VMS)]}
    expected = {(outbox.device.id, mine)}
    assert owners_of(outbox) == {"metric_sample": expected, "metric_latest": expected, "test_vm": expected}
    assert outbox.desk.rows("SELECT count(*) FROM hub.metric_sample") == [(40,)]


def test_the_second_claim_waits_for_the_first_and_loses(
    outbox: Outbox, gates: Gates, watch: psycopg.Connection[Any]
) -> None:
    other = outbox.scene.other_device
    _task, mine = outbox.session()
    _task, foreign = outbox.session(other)
    gates.after[outbox.device.id] = Gate()
    first, first_result = in_thread(outbox.statuses, item(1, "metrics", {"samples": first_samples(outbox, mine, 0)}))
    assert gates.after[outbox.device.id].arrived.wait(30)  # written, not committed
    second, second_result = in_thread(
        outbox.statuses, item(1, "metrics", {"samples": first_samples(outbox, foreign, 1)}), device=other
    )
    wait_for_a_waiter(watch)
    gates.after[outbox.device.id].release.set()
    first.join(30)
    second.join(30)
    assert first_result["value"] == [(1, "ok", None)]
    assert second_result["value"] == [(1, "ok", None)]
    assert gates.lost == {outbox.device.id: [set()], other.id: [set(VMS)]}
    expected = {(outbox.device.id, mine)}
    assert owners_of(outbox) == {"metric_sample": expected, "metric_latest": expected, "test_vm": expected}


def test_when_the_first_rolls_back_the_second_claim_holds(
    outbox: Outbox, gates: Gates, watch: psycopg.Connection[Any]
) -> None:
    """The first push fails after its writes (its transaction rolls back); the waiting push then claims the work VMs,
    and the first device's retry of the same item is dropped as the work VMs are the other's now."""
    other = outbox.scene.other_device
    _task, mine = outbox.session()
    _task, foreign = outbox.session(other)
    gates.after[outbox.device.id] = Gate()
    gates.fail_after.add(outbox.device.id)
    mine_item = item(1, "metrics", {"samples": first_samples(outbox, mine, 0)})
    first, first_result = in_thread(outbox.push, mine_item)
    assert gates.after[outbox.device.id].arrived.wait(30)
    second, second_result = in_thread(
        outbox.statuses, item(1, "metrics", {"samples": first_samples(outbox, foreign, 1)}), device=other
    )
    wait_for_a_waiter(watch)
    gates.after[outbox.device.id].release.set()
    first.join(30)
    second.join(30)
    assert first_result["value"].status_code != 200  # the failed push wrote nothing; its runner retries it
    assert second_result["value"] == [(1, "ok", None)]
    assert gates.lost[other.id] == [set()]
    expected = {(other.id, foreign)}
    assert owners_of(outbox) == {"metric_sample": expected, "metric_latest": expected, "test_vm": expected}
    # the retry
    gates.after.clear()
    gates.fail_after.clear()
    assert outbox.statuses(mine_item) == [(1, "ok", None)]
    assert owners_of(outbox) == {"metric_sample": expected, "metric_latest": expected, "test_vm": expected}


def test_a_newest_row_without_samples_is_taken_over_as_before(outbox: Outbox, gates: Gates) -> None:
    """A work VM ID whose raw samples are gone (kept 7 h) but whose newest row is another device's: the checks find no
    stored sample, so the item keeps its samples, and the claim holds against the row it read."""
    other = outbox.scene.other_device
    _task, mine = outbox.session()
    _task, foreign = outbox.session(other)
    outbox.desk.execute(
        "INSERT INTO hub.metric_latest (entity_kind, entity_id, ts, device_id, session_id, state)"
        " VALUES ('workvm', %s, %s, %s, %s, 'deleted')",
        VMS[0],
        outbox.hub.clock() - timedelta(days=1),
        other.id,
        foreign,
    )
    assert outbox.statuses(item(1, "metrics", {"samples": first_samples(outbox, mine, 0, VMS[:2])})) == [
        (1, "ok", None)
    ]
    assert gates.lost == {outbox.device.id: [set()]}
    assert outbox.desk.rows("SELECT count(*) FROM hub.metric_sample WHERE device_id = %s", outbox.device.id) == [(2,)]
    assert outbox.desk.rows(
        "SELECT entity_id, device_id::text, session_id::text FROM hub.metric_latest ORDER BY entity_id"
    ) == [(VMS[0], outbox.device.id, mine), (VMS[1], outbox.device.id, mine)]


def test_two_claims_of_a_row_newer_than_their_samples(
    outbox: Outbox, gates: Gates, watch: psycopg.Connection[Any]
) -> None:
    """A newest row without samples that is newer than both pushes' samples (a runner reporting a backlog): the first
    claim keeps the row's values (the newest rule) but writes a new version of it, so the waiting second push still
    loses and stores nothing under those work VMs."""
    other = outbox.scene.other_device
    _task, mine = outbox.session()
    _task, foreign = outbox.session(other)
    _task, stale = outbox.session(other)
    for vm in VMS:
        outbox.desk.execute(
            "INSERT INTO hub.metric_latest (entity_kind, entity_id, ts, device_id, session_id, state)"
            " VALUES ('workvm', %s, %s, %s, %s, 'deleted')",
            vm,
            outbox.hub.clock() + timedelta(days=1),
            other.id,
            stale,
        )
    gates.after[outbox.device.id] = Gate()
    first, first_result = in_thread(outbox.statuses, item(1, "metrics", {"samples": first_samples(outbox, mine, 0)}))
    assert gates.after[outbox.device.id].arrived.wait(30)  # written, not committed
    second, second_result = in_thread(
        outbox.statuses, item(1, "metrics", {"samples": first_samples(outbox, foreign, 1)}), device=other
    )
    wait_for_a_waiter(watch)
    gates.after[outbox.device.id].release.set()
    first.join(30)
    second.join(30)
    assert first_result["value"] == [(1, "ok", None)]
    assert second_result["value"] == [(1, "ok", None)]
    assert gates.lost == {outbox.device.id: [set()], other.id: [set(VMS)]}
    claimed = {(outbox.device.id, mine)}
    assert owners_of(outbox) == {
        "metric_sample": claimed,
        "metric_latest": {(other.id, stale)},  # the newer row keeps its values, as the newest rule says
        "test_vm": claimed,
    }


def test_pushes_of_other_work_vms_never_wait(outbox: Outbox, gates: Gates) -> None:
    """While one push holds its uncommitted claims, another device's push of other new work VMs completes."""
    other = outbox.scene.other_device
    _task, mine = outbox.session()
    _task, foreign = outbox.session(other)
    gates.after[outbox.device.id] = Gate()
    first, first_result = in_thread(outbox.statuses, item(1, "metrics", {"samples": first_samples(outbox, mine, 0)}))
    assert gates.after[outbox.device.id].arrived.wait(30)
    others = [f"wvm-0000ac{index:02x}" for index in range(40)]
    second = item(1, "metrics", {"samples": first_samples(outbox, foreign, 1, others)})
    assert outbox.statuses(second, device=other) == [(1, "ok", None)]  # done while the first one is held
    gates.after[outbox.device.id].release.set()
    first.join(30)
    assert first_result["value"] == [(1, "ok", None)]
    assert gates.lost == {outbox.device.id: [set()], other.id: [set()]}
    assert outbox.desk.rows("SELECT count(*) FROM hub.metric_sample") == [(80,)]
