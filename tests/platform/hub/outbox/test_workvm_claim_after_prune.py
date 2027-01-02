"""ADR-1191, follow-up of #5206: two pushes of one work VM across the pruning of its last raw sample.

A push locks the work VMs it may claim before its first item, judged by their newest rows at the time of its request
(`process.claim_workvms`): a work VM with a newest row within the raw retention needs no lock, as its stored samples
decide its owner. The rollup prunes the raw samples at the edge of the retention and leaves the newest row
(`monitoring.rollup.prune_bound`), so a push that waited since its request may find such a work VM without any stored
sample: open to every device with a session of its own, and locked by none. A part with events and reports writes its
measurements before it takes the audit lock (`PushContext.before_report`, #5206), so two such pushes waited for each
other: one at the other's uncommitted newest row while it held the audit lock, the other at that lock - a deadlock.

The item now takes the lock of such a work VM itself before it writes, without waiting (`handlers_metrics.hold`).
Both orders of the two pushes are interleaved deterministically (`Gates`): neither waits at a row of the work VM, the
first writer keeps its samples, each stored once, and the other one's are dropped.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.monitoring import rollup
from agent_hub.outbox import handlers_metrics
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.outbox.support import Outbox, item, sample

VM = "wvm-0000ad01"
ALERT = {"alert": "vm_budget_exceeded", "value": 2}
WAITS = (
    "SELECT l.locktype FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid"
    " WHERE NOT l.granted AND a.datname = current_database()"
)
"""The kinds of the locks the pushes of this test's database wait for: `advisory` at the audit lock, `transactionid`
at a row an uncommitted push wrote."""
SAMPLES = "SELECT device_id::text, session_id::text, ts FROM hub.metric_sample WHERE entity_id = %s ORDER BY ts"
LATEST = "SELECT device_id::text, session_id::text FROM hub.metric_latest WHERE entity_id = %s"
OWNERS, STORE = handlers_metrics.owners, handlers_metrics.store


@dataclass
class Gate:
    arrived: threading.Event = field(default_factory=threading.Event)
    release: threading.Event = field(default_factory=threading.Event)

    def hold(self) -> None:
        self.arrived.set()
        assert self.release.wait(30)


@dataclass
class Gates:
    """Holds of a device's `metrics` item inside its push's transaction: before its owner read (`reading`) and after
    its writes, before what follows them (`written`)."""

    reading: dict[str, Gate] = field(default_factory=dict)
    written: dict[str, Gate] = field(default_factory=dict)

    def open(self) -> None:
        for gate in (*self.reading.values(), *self.written.values()):
            gate.release.set()


@pytest.fixture
def gates(monkeypatch: pytest.MonkeyPatch) -> Iterator[Gates]:
    found = Gates()

    def owners(context: Any, body: Any) -> Any:
        gate = found.reading.pop(str(context.device), None)
        if gate is not None:
            gate.hold()
        return OWNERS(context, body)

    def store(cursor: Any, rows: Any, latest: Any, fresh: Any) -> Any:
        lost = STORE(cursor, rows, latest, fresh)
        gate = found.written.pop(str(rows[0][3]), None) if rows else None
        if gate is not None:
            gate.hold()
        return lost

    monkeypatch.setattr(handlers_metrics, "owners", owners)
    monkeypatch.setattr(handlers_metrics, "store", store)
    yield found
    found.open()


@pytest.fixture
def watch(migrated_db: HubDatabase) -> Iterator[psycopg.Connection[Any]]:
    """A connection of its own to see waiting locks: the hub's pool may be held by the pushes the test holds."""
    with psycopg.connect(**{**migrated_db.admin_params, "dbname": migrated_db.name}, autocommit=True) as connection:
        yield connection


def in_thread(target: Any, *args: Any, **kwargs: Any) -> tuple[threading.Thread, dict[str, Any]]:
    result: dict[str, Any] = {}

    def run() -> None:
        result["value"] = target(*args, **kwargs)

    thread = threading.Thread(target=run)
    thread.start()
    return thread, result


def waits(watch: psycopg.Connection[Any]) -> list[str]:
    return [row[0] for row in watch.execute(WAITS).fetchall()]


def until_a_wait(watch: psycopg.Connection[Any]) -> list[str]:
    """The kinds of the locks waited for, once a push waits; polled every 2 ms."""
    deadline = time.monotonic() + 10
    while not (found := waits(watch)):
        assert time.monotonic() < deadline, "no push waits"
        time.sleep(0.002)
    return found


@dataclass
class Case:
    """Device A owns the work VM by one stored sample at the edge of the raw retention; `first` is A's push of an
    event, a `metrics` item and an audit row, `second` device B's of an event, an audit row and a `metrics` item."""

    outbox: Outbox
    mine: str
    foreign: str
    stored: datetime
    first: list[Any]

    @property
    def other(self) -> Actor:
        return self.outbox.scene.other_device

    def second(self) -> list[Any]:
        """Built when it is pushed: its event and its sample carry the time of then."""
        outbox = self.outbox
        return [
            outbox.output(2, self.foreign, device=self.other),
            outbox.audit(3, "runner.alert", ALERT, target_kind="device"),
            item(4, "metrics", {"samples": [sample("workvm", VM, outbox.now(), session_id=self.foreign, cpus=2)]}),
        ]

    def prune(self) -> None:
        """The rollup's pass half a minute later, behind the bucket boundary at the retention's edge: the stored
        sample goes, its newest row stays."""
        outbox = self.outbox
        outbox.hub.clock.advance(30)
        with outbox.hub.pool.connection() as connection:
            rollup.roll_up(connection, outbox.hub.clock())
        assert outbox.desk.rows(SAMPLES, VM) == []
        assert outbox.desk.rows(LATEST, VM) == [(outbox.device.id, self.mine)]


@pytest.fixture
def case(outbox: Outbox) -> Case:
    clock = outbox.hub.clock
    # the hub's time 20 s before a bucket of the rollup ends at the edge of the raw retention
    edge = rollup.bucket_start(clock() - rollup.RAW_RETENTION) + timedelta(seconds=2 * rollup.BUCKET_SECONDS)
    clock.advance((edge + rollup.RAW_RETENTION - clock()).total_seconds() - 20)
    other = outbox.scene.other_device
    _task, mine = outbox.session()
    _task, foreign = outbox.session(other)
    stored = edge - timedelta(seconds=1)  # the last second of that bucket
    known = sample("workvm", VM, format_time(stored), session_id=mine, cpus=2)
    assert outbox.statuses(item(1, "metrics", {"samples": [known]})) == [(1, "ok", None)]
    assert outbox.statuses(outbox.usage(1, foreign), device=other) == [(1, "ok", None)]  # B's stream row
    first = [
        outbox.output(2, mine),
        item(3, "metrics", {"samples": [sample("workvm", VM, outbox.now(), session_id=mine, cpus=2)]}),
        outbox.audit(4, "runner.alert", ALERT, target_kind="device"),
    ]
    return Case(outbox, mine, foreign, stored, first)


def test_the_push_that_writes_first_keeps_the_work_vm_and_the_other_never_waits_for_its_row(
    case: Case, gates: Gates, watch: psycopg.Connection[Any]
) -> None:
    """A's push began before the pruning and reads after it: it holds the work VM from its item on. B's push, which
    takes the audit lock first, ends before its `metrics` item while A's is not committed; before, it took the free
    lock of the work VM and waited at A's row with the audit lock in its hand, and A for that lock."""
    outbox, other = case.outbox, case.other
    reading = gates.reading[outbox.device.id] = Gate()
    written = gates.written[outbox.device.id] = Gate()
    first, first_result = in_thread(outbox.statuses, *case.first)
    assert reading.arrived.wait(30)  # its time is taken, its work VM not locked: the newest row was recent then
    case.prune()
    reading.release.set()
    assert written.arrived.wait(30)  # A's newest row is written and not committed; A has no audit lock yet
    theirs = case.second()
    second, second_result = in_thread(outbox.ok, *theirs, device=other)
    second.join(10)
    ended, waited = not second.is_alive(), waits(watch)
    written.release.set()
    first.join(30)
    second.join(30)
    assert ended, f"B's push waited for A's while A was held: {waited}"
    assert waited == []
    assert first_result["value"] == [(2, "ok", None), (3, "ok", None), (4, "ok", None)]
    assert second_result["value"] == {
        "acked_through": 3,
        "results": [{"origin_seq": 2, "status": "ok"}, {"origin_seq": 3, "status": "ok"}],
    }
    # B's next push reads A's sample and drops its own
    assert outbox.statuses(theirs[2], device=other) == [(4, "ok", None)]
    rows = outbox.desk.rows(SAMPLES, VM)
    assert [(device, session) for device, session, _ts in rows] == [(outbox.device.id, case.mine)]  # stored once
    assert rows[0][2] > case.stored
    assert outbox.desk.rows(LATEST, VM) == [(outbox.device.id, case.mine)]
    assert [status for _seq, _kind, status, _error in outbox.receipts()] == ["ok"] * 4
    assert [status for _seq, _kind, status, _error in outbox.receipts(other)] == ["ok"] * 4


def test_the_push_that_reads_behind_the_other_ones_write_drops_its_samples_without_waiting_for_the_row(
    case: Case, gates: Gates, watch: psycopg.Connection[Any]
) -> None:
    """The other order: B's push locks the work VM, takes the audit lock and writes while A's push, begun before the
    pruning, has not read yet. A's item finds the work VM held and drops its samples, so A waits only for the audit
    lock, with no row in its hand that B could ask for; before, it waited at B's uncommitted newest row."""
    outbox, other = case.outbox, case.other
    reading = gates.reading[outbox.device.id] = Gate()
    written = gates.written[other.id] = Gate()
    first, first_result = in_thread(outbox.statuses, *case.first)
    assert reading.arrived.wait(30)
    case.prune()
    second, second_result = in_thread(outbox.statuses, *case.second(), device=other)
    assert written.arrived.wait(30)  # B holds the audit lock and its uncommitted newest row
    reading.release.set()
    waited = until_a_wait(watch)
    written.release.set()
    first.join(30)
    second.join(30)
    assert waited == ["advisory"]  # the audit lock, never the row (`transactionid`)
    assert first_result["value"] == [(2, "ok", None), (3, "ok", None), (4, "ok", None)]
    assert second_result["value"] == [(2, "ok", None), (3, "ok", None), (4, "ok", None)]
    rows = outbox.desk.rows(SAMPLES, VM)
    assert [(device, session) for device, session, _ts in rows] == [(other.id, case.foreign)]  # stored once
    assert outbox.desk.rows(LATEST, VM) == [(other.id, case.foreign)]
    assert [status for _seq, _kind, status, _error in outbox.receipts()] == ["ok"] * 4
    assert [status for _seq, _kind, status, _error in outbox.receipts(other)] == ["ok"] * 4
