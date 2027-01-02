"""U-HUB-outbox (task 01a298c9): two devices that report the first samples of the same work VM at the same time.

A push locks the work VM IDs of its metrics items without waiting before any other step (`process.claim_workvms`,
WORKVM-CAP): a second push ends before the item that names a held work VM and writes nothing, and its next push drops
what the first one stored; two pushes of the same new work VMs in opposite item order neither wait nor deadlock; a
push ends before an item that takes it over 256 work VMs. Behind
the lock the upsert of the newest rows still claims every fresh work VM (`handlers_metrics.LATEST`); the tests marked
`no_claim` take the lock away to show what that claim decides alone.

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

from agent_hub.outbox import handlers_metrics, process
from agent_hub.outbox.bodies import RawItem
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.outbox.support import NOT_CONTRACT, Outbox, item, sample

ORIGINAL = handlers_metrics.store
WORKVM_IDS = process.workvm_ids
VMS = [f"wvm-0000ab{index:02x}" for index in range(40)]
WAITING = (
    "SELECT count(*) FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid"
    " WHERE NOT l.granted AND l.locktype IN ('transactionid', 'advisory') AND a.datname = current_database()"
)
"""A push of this test's database waiting for another one: at the claim of its work VMs (`process.CLAIM`, an advisory
lock) or at a row an uncommitted push wrote (`ON CONFLICT`); other databases of the same server (other test workers)
do not count."""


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
def no_claim(monkeypatch: pytest.MonkeyPatch) -> None:
    """The push without its lock of the work VMs (`process.CLAIM`, and `handlers_metrics.CLAIM` of an item that finds
    a work VM open only at its own read), so two pushes can check before either writes: what the upsert's claim
    (`handlers_metrics.LATEST`) decides alone, the second guard behind the lock."""
    monkeypatch.setattr(process, "CLAIM", "SELECT id FROM unnest(%s::text[]) AS id WHERE false")
    monkeypatch.setattr(handlers_metrics, "CLAIM", "SELECT id FROM unnest(%s::text[]) AS id WHERE false")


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


@pytest.mark.usefixtures("no_claim")
def test_both_checked_before_either_writes(outbox: Outbox, gates: Gates) -> None:
    """Without the lock: both pushes read no stored sample and keep their samples by the checks; the first one to
    write wins at the upsert."""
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


def test_the_second_push_ends_at_the_held_work_vms_and_its_next_push_drops_them(
    outbox: Outbox, gates: Gates, watch: psycopg.Connection[Any]
) -> None:
    """With the lock: while the first push holds the work VMs, the second one ends before its item without waiting
    (`acked_through` 0, no result) and writes nothing; its next push after the first one's commit reads the first
    one's samples and drops its own."""
    other = outbox.scene.other_device
    _task, mine = outbox.session()
    _task, foreign = outbox.session(other)
    gates.after[outbox.device.id] = Gate()
    first, first_result = in_thread(outbox.statuses, item(1, "metrics", {"samples": first_samples(outbox, mine, 0)}))
    assert gates.after[outbox.device.id].arrived.wait(30)  # written, not committed
    theirs = item(1, "metrics", {"samples": first_samples(outbox, foreign, 1)})
    assert outbox.ok(theirs, device=other) == {"acked_through": 0, "results": []}  # answered while the first is held
    assert (watch.execute(WAITING).fetchone() or (0,))[0] == 0  # nothing waits
    gates.after[outbox.device.id].release.set()
    first.join(30)
    assert first_result["value"] == [(1, "ok", None)]
    assert outbox.statuses(theirs, device=other) == [(1, "ok", None)]  # the next push
    expected = {(outbox.device.id, mine)}
    assert owners_of(outbox) == {"metric_sample": expected, "metric_latest": expected, "test_vm": expected}


@pytest.mark.usefixtures("no_claim")
def test_the_second_claim_waits_for_the_first_and_loses(
    outbox: Outbox, gates: Gates, watch: psycopg.Connection[Any]
) -> None:
    """Without the lock: the second push waits at the first one's row in the upsert and loses its claim."""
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
    """The first push fails after its writes (its transaction rolls back and frees its locks); the other device's push
    during it ended early, its next push then claims the work VMs, and the first device's retry of the same item is
    dropped as the work VMs are the other's now."""
    other = outbox.scene.other_device
    _task, mine = outbox.session()
    _task, foreign = outbox.session(other)
    gates.after[outbox.device.id] = Gate()
    gates.fail_after.add(outbox.device.id)
    mine_item = item(1, "metrics", {"samples": first_samples(outbox, mine, 0)})
    first, first_result = in_thread(outbox.push, mine_item)
    assert gates.after[outbox.device.id].arrived.wait(30)
    theirs = item(1, "metrics", {"samples": first_samples(outbox, foreign, 1)})
    assert outbox.ok(theirs, device=other) == {"acked_through": 0, "results": []}
    gates.after[outbox.device.id].release.set()
    first.join(30)
    assert first_result["value"].status_code != 200  # the failed push wrote nothing; its runner retries it
    assert outbox.statuses(theirs, device=other) == [(1, "ok", None)]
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


@pytest.mark.usefixtures("no_claim")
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


def test_two_items_in_opposite_order_neither_wait_nor_deadlock(
    outbox: Outbox, gates: Gates, watch: psycopg.Connection[Any]
) -> None:
    """The deadlock of develop: two devices push two metrics items each, the same new work VMs in opposite item order.
    The first push holds after its first item's writes; the second one ends before its first item without waiting
    (`process.CLAIM`), and its next push after the first one's commit drops everything of them."""
    other = outbox.scene.other_device
    _task, mine = outbox.session()
    _task, foreign = outbox.session(other)
    x, y = VMS[:20], VMS[20:]

    def items(session: str, seconds: float, order: list[list[str]]) -> list[dict[str, Any]]:
        return [
            item(seq, "metrics", {"samples": first_samples(outbox, session, seconds, vms)})
            for seq, vms in enumerate(order, 1)
        ]

    gates.after[outbox.device.id] = Gate()
    first, first_result = in_thread(outbox.ok, *items(mine, 0, [x, y]))
    assert gates.after[outbox.device.id].arrived.wait(30)  # first item written, not committed
    theirs = items(foreign, 1, [y, x])
    assert outbox.ok(*theirs, device=other) == {"acked_through": 0, "results": []}  # while the first is held
    assert (watch.execute(WAITING).fetchone() or (0,))[0] == 0  # nothing waits
    gates.after[outbox.device.id].release.set()
    first.join(30)
    assert first_result["value"]["acked_through"] == 2
    second = outbox.ok(*theirs, device=other)  # the next push
    assert second["acked_through"] == 2
    assert [r["status"] for r in second["results"]] == ["ok", "ok"]
    expected = {(outbox.device.id, mine)}
    assert owners_of(outbox) == {"metric_sample": expected, "metric_latest": expected, "test_vm": expected}
    assert outbox.desk.rows("SELECT count(*) FROM hub.metric_sample") == [(40,)]


def test_naming_another_devices_work_vms_never_holds_its_pushes_back(outbox: Outbox, gates: Gates) -> None:
    """Device A's work VMs are established; device B names them in a push that is held after its writes. B locks
    none of them (their newest rows are A's and recent), so A's next push takes all its items and B's samples are
    dropped."""
    other = outbox.scene.other_device
    _task, mine = outbox.session()
    _task, foreign = outbox.session(other)
    assert outbox.statuses(item(1, "metrics", {"samples": first_samples(outbox, mine, -10)})) == [(1, "ok", None)]
    gate = gates.after[""] = Gate()  # B's samples are all dropped, so its store gets no row (`Gates` keys it "")
    stolen = item(1, "metrics", {"samples": first_samples(outbox, foreign, 0)})
    held, held_result = in_thread(outbox.statuses, stolen, device=other)
    assert gate.arrived.wait(30)  # B's push is in its transaction
    later = item(2, "metrics", {"samples": first_samples(outbox, mine, 1)})
    assert outbox.ok(later) == {"acked_through": 2, "results": [{"origin_seq": 2, "status": "ok"}]}
    gate.release.set()
    held.join(30)
    assert held_result["value"] == [(1, "ok", None)]
    expected = {(outbox.device.id, mine)}
    assert owners_of(outbox) == {"metric_sample": expected, "metric_latest": expected, "test_vm": expected}
    assert outbox.desk.rows("SELECT count(*) FROM hub.metric_sample") == [(80,)]


def test_a_push_ends_at_its_first_item_with_a_held_work_vm(outbox: Outbox, gates: Gates) -> None:
    """While device A's push holds new work VMs, device B pushes a resend, a free item and an item naming a held work
    VM: the resend is replayed, the free item taken, and the push ends before the contested one (`acked_through` 2)."""
    other = outbox.scene.other_device
    _task, mine = outbox.session()
    _task, foreign = outbox.session(other)
    free = [f"wvm-0004{index:04x}" for index in range(10)]
    first = item(1, "metrics", {"samples": first_samples(outbox, foreign, 0, free[:5])})
    assert outbox.statuses(first, device=other) == [(1, "ok", None)]
    gates.after[outbox.device.id] = Gate()
    held, held_result = in_thread(outbox.statuses, item(1, "metrics", {"samples": first_samples(outbox, mine, 0)}))
    assert gates.after[outbox.device.id].arrived.wait(30)
    pushed = outbox.ok(
        first,
        item(2, "metrics", {"samples": first_samples(outbox, foreign, 1, free[5:])}),
        item(3, "metrics", {"samples": first_samples(outbox, foreign, 1, VMS[:1])}),
        device=other,
    )
    assert pushed == {
        "acked_through": 2,
        "results": [{"origin_seq": 1, "status": "replayed"}, {"origin_seq": 2, "status": "ok"}],
    }
    gates.after[outbox.device.id].release.set()
    held.join(30)
    assert held_result["value"] == [(1, "ok", None)]
    assert outbox.desk.rows("SELECT count(*) FROM hub.metric_sample WHERE device_id = %s", other.id) == [(10,)]


def test_a_push_ends_before_the_item_that_takes_it_over_the_cap(outbox: Outbox, gates: Gates) -> None:
    """WORKVM-CAP: items of 200 distinct work VMs each; the second would take the push to 400 of 256, so the push ends
    after the first (`acked_through` 1) and the next push carries it. An item of 257 work VMs is refused."""
    _task, session = outbox.session()
    one = [f"wvm-0001{index:04x}" for index in range(200)]
    two = [f"wvm-0002{index:04x}" for index in range(200)]
    pushed = outbox.ok(
        item(1, "metrics", {"samples": first_samples(outbox, session, 0, one)}),
        item(2, "metrics", {"samples": first_samples(outbox, session, 0, two)}),
    )
    assert pushed == {"acked_through": 1, "results": [{"origin_seq": 1, "status": "ok"}]}
    assert outbox.statuses(item(2, "metrics", {"samples": first_samples(outbox, session, 0, two)})) == [(2, "ok", None)]
    assert outbox.desk.rows("SELECT count(DISTINCT entity_id) FROM hub.metric_sample") == [(400,)]
    many = [f"wvm-0003{index:04x}" for index in range(257)]
    response = outbox.push(
        item(3, "metrics", {"samples": first_samples(outbox, session, 0, many)}), extensions=NOT_CONTRACT
    )
    assert response.json()["results"] == [{"origin_seq": 3, "status": "rejected", "error": "request_invalid"}]


def test_a_metrics_item_without_a_list_of_samples_locks_nothing_and_is_refused(
    outbox: Outbox, gates: Gates, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new `metrics` item without `samples`, or whose `samples` is no list, names no work VM: it locks nothing, is
    refused by its body's model, and the push goes on with the next item."""
    _task, session = outbox.session()
    named: list[set[str]] = []

    def spy(raw: RawItem) -> set[str]:
        found = WORKVM_IDS(raw)
        named.append(found)
        return found

    monkeypatch.setattr(process, "workvm_ids", spy)
    response = outbox.push(
        item(1, "metrics", {}),
        item(2, "metrics", {"samples": "wvm-00050000"}),
        item(3, "metrics", {"samples": first_samples(outbox, session, 0, ["wvm-00050001"])}),
        extensions=NOT_CONTRACT,
    )
    assert response.json() == {
        "acked_through": 3,
        "results": [
            {"origin_seq": 1, "status": "rejected", "error": "request_invalid"},
            {"origin_seq": 2, "status": "rejected", "error": "request_invalid"},
            {"origin_seq": 3, "status": "ok"},
        ],
    }
    assert named == [set(), set(), {"wvm-00050001"}]  # only the third item's work VM is locked
    assert gates.lost == {outbox.device.id: [set()]}
    assert outbox.desk.rows("SELECT DISTINCT entity_id FROM hub.metric_sample") == [("wvm-00050001",)]


def test_workvm_ids_reads_only_work_vm_ids_of_the_contracts_form() -> None:
    """`workvm_ids` leaves out samples that are no object, other entity kinds, IDs that are no text or not of the form
    `wvm-` and 8 characters, and every item that is no `metrics` item."""
    samples: list[Any] = [
        "wvm-00060000",
        {"entity_kind": "vm", "entity_id": "wvm-00060001"},
        {"entity_kind": "workvm", "entity_id": 60002},
        {"entity_kind": "workvm", "entity_id": "vm-000060003"},
        {"entity_kind": "workvm", "entity_id": "wvm-0006000"},
        {"entity_kind": "workvm", "entity_id": "wvm-00060004"},
    ]
    raw = RawItem(origin_seq=1, item_kind="metrics", body={"samples": samples})
    assert process.workvm_ids(raw) == {"wvm-00060004"}
    assert process.workvm_ids(RawItem(origin_seq=1, item_kind="job_memory", body={"samples": samples})) == set()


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
