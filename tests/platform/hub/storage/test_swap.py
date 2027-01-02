"""U-HUB-storage (swap): `hub.event` is rewritten beside the running hub and exchanged with a short lock. No event is
lost or changed but those the retention removes up to the place it is moved to, which are booked like its own; a run
that cannot finish leaves the table as it was and names what it could not remove (`agent_hub.storage.swap`, ADR-111
section 1).
"""

from __future__ import annotations

import io
import json
import operator
import os
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from functools import reduce
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.cli import main
from agent_hub.storage import cli, swap
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.storage.support import WG, Store

ROOM = 2**62
"""Free bytes of a volume that is never too small."""
RETENTION = """
CREATE OR REPLACE FUNCTION hub.event_expired(p_kind text, p_received_at timestamptz) RETURNS boolean
  LANGUAGE sql STABLE PARALLEL SAFE AS $$ SELECT p_kind IN ('session.hook', 'platform.read', 'session.tool')
    AND p_received_at < now() - interval '14 days' $$;
CREATE FUNCTION hub.operation_event_expired(p_kind text, p_ref text, p_received_at timestamptz) RETURNS boolean
  LANGUAGE sql STABLE PARALLEL SAFE AS $$ SELECT p_kind IN ('operation.params', 'operation.result')
    AND p_received_at < now() - interval '14 days' AND EXISTS (SELECT 1 FROM hub.operation o
      WHERE o.id::text = p_ref AND o.state = 'succeeded' AND o.type = 'github.get_checks'
        AND o.finished_at < now() - interval '14 days') $$;
CREATE TABLE hub.event_expiry_cursor (id smallint PRIMARY KEY, received_at timestamptz NOT NULL, scope_id uuid NOT NULL,
  scope_seq bigint NOT NULL);
INSERT INTO hub.event_expiry_cursor VALUES (1, '-infinity', '00000000-0000-0000-0000-000000000000', 0);
GRANT SELECT ON hub.event_expiry_cursor TO PUBLIC;
CREATE TABLE hub.contents_removed (id uuid PRIMARY KEY, org_id uuid NOT NULL, wg_id uuid NULL, parts text[] NOT NULL
  CHECK (parts <@ ARRAY['params', 'result'] OR parts = ARRAY['tool']), at timestamptz NOT NULL);
GRANT SELECT ON hub.contents_removed TO PUBLIC;
"""
"""The retention that keeps a place (ADR-3022), as far as the swap asks it."""
PLACE = "SELECT scope_id, scope_seq FROM hub.event_expiry_cursor WHERE id = 1"
ROWS = "SELECT scope_id, scope_seq, id, kind, ct, sig, received_at FROM {}.event ORDER BY 1, 2"


@contextmanager
def run_of(database: HubDatabase, sleep: Callable[[float], None] = time.sleep, **settings: Any) -> Iterator[swap.Swap]:
    """A run of the owner with its two connections; its lines are in `out`."""
    owner = database.owner_role
    with database.connect(owner, autocommit=True) as holder, database.connect(owner, autocommit=True) as worker:
        yield swap.Swap(
            holder,
            worker,
            io.StringIO(),
            swap.Settings(**{"pause_ms": 0, "megabytes_per_second": 0, **settings}),
            sleep,
        )


def lines(run: swap.Swap) -> list[dict[str, Any]]:
    assert isinstance(run.out, io.StringIO)
    return [json.loads(line) for line in run.out.getvalue().splitlines()]


def rows(store: Store, schema: str = "hub") -> list[tuple[Any, ...]]:
    return store.rows(ROWS.format(schema))


def owner_sees(database: HubDatabase, query: str) -> Any:
    with database.connect(database.owner_role, autocommit=True) as connection:
        row = connection.execute(query.encode()).fetchone()
    assert row is not None
    return row[0]


def as_owner(database: HubDatabase, statement: str) -> None:
    with database.connect(database.owner_role, autocommit=True) as connection:
        connection.execute(statement.encode())


@pytest.fixture
def retention(migrated_db: HubDatabase) -> None:
    """The database has the retention that keeps a place."""
    if owner_sees(migrated_db, "SELECT to_regclass('hub.event_expiry_cursor') IS NULL"):
        as_owner(migrated_db, RETENTION)


def untouched(store: Store, database: HubDatabase, before: list[tuple[Any, ...]]) -> None:
    """The table is as it was and nothing of the run is left."""
    assert rows(store) == before
    assert owner_sees(database, "SELECT count(*) FROM pg_namespace WHERE nspname LIKE 'event\\_swap%'") == 0
    assert owner_sees(database, f"SELECT count(*) FROM pg_trigger WHERE tgname = '{swap.CAPTURE}'") == 0


def doing(run: swap.Swap, statement: str) -> Callable[[float], None]:
    """A pause of the run in which `statement` runs."""

    def sleep(_seconds: float) -> None:
        run.worker.execute(statement.encode())

    return sleep


def filled(store: Store, events: int = 40) -> None:
    session = store.session()
    for number in range(events):
        store.event(session, "session.output", size=20_000 if number % 10 == 0 else 50)


@pytest.mark.usefixtures("retention")
def test_the_swap_keeps_every_event_while_the_hub_appends_and_removes(store: Store, migrated_db: HubDatabase) -> None:
    filled(store)
    session = store.session()
    old = store.now() - timedelta(days=400)
    hooks = [store.event(session, "session.hook", received_at=old) for _ in range(6)]
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        built = swap.describe(owner, "hub")
    stop, added = threading.Event(), list[int]()

    def append() -> None:
        while not stop.is_set():
            added.append(store.event(session, "session.output"))
            store.execute("SELECT * FROM hub.prune_expired_events(1, %s)", store.now())

    writer = threading.Thread(target=append)
    with run_of(migrated_db, pages=1, keys=30) as run:
        writer.start()
        try:
            swap.swap(run, ROOM)
        finally:
            stop.set()
            writer.join(20)
    found = lines(run)
    assert [line["step"] for line in found if line["step"] not in ("index", "busy")] == [
        "start",
        "rows",
        "log",
        "check",
        "swapped",
    ]
    [swapped] = [line for line in found if line["step"] == "swapped"]
    assert 0 < swapped["waited"] < 0.5
    assert added
    assert store.seqs(session, "session.output") == added
    assert not set(store.seqs(session, "session.hook")) & set(hooks[: len(added)])
    assert store.count("event") == 40 + len(added)
    # each expired event is booked once, by the retention or by the swap
    assert store.seqs(session, "session.hook") == []
    assert store.pruned() == (len(hooks), xor(hooks), 100 * len(hooks))
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        assert swap.describe(owner, "hub") == built
        # the rows of the exchanged table that nothing removed since are the same ones
        wrong = owner.execute(
            "SELECT count(*) FROM hub.event n JOIN event_swap_old.event o USING (scope_id, scope_seq)"
            " WHERE (n.id, n.ct, n.sig, n.header_text, n.received_at)"
            " IS DISTINCT FROM (o.id, o.ct, o.sig, o.header_text, o.received_at)"
        ).fetchone()
        assert wrong == (0,)
    # the writer appends to the new table and the append-only guard holds
    store.event(session, "session.output")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        store.execute("DELETE FROM hub.event")
    with (
        migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner,
        pytest.raises(psycopg.errors.RaiseException, match="append-only"),
    ):
        owner.execute("DELETE FROM hub.event")


def xor(seqs: list[int]) -> int:
    return reduce(operator.xor, seqs, 0)


@pytest.mark.usefixtures("retention")
def test_only_what_the_retention_may_remove_is_left_out(store: Store, migrated_db: HubDatabase) -> None:
    session, other = store.session(), UUID(new_id())
    old = store.now() - timedelta(days=400)
    kept = [
        store.event(session, "session.output", received_at=old),
        store.event(session, "session.hook", received_at=datetime.now(UTC)),  # not old enough by the database's clock
        store.event(session, "operation.params", received_at=old),  # its operation is not known
        store.event(session, "session.hook", received_at=datetime.now(UTC) - timedelta(days=14, minutes=30)),
    ]
    first = [store.event(session, "session.hook", received_at=old) for _ in range(2)]
    store.execute("SELECT * FROM hub.prune_expired_events(1, %s)", store.now())  # the swap adds to what is booked
    second = [store.event(session, "session.hook", received_at=old, scope=other, size=7) for _ in range(3)]
    # the audit has not counted it: the place stays in front of it, and so does what is left out
    store.event(session, "session.hook", received_at=old, scope=other, covered=False)
    before = store.count("event")
    with run_of(migrated_db, pages=1) as run:
        swap.swap(run, ROOM)
        assert owner_sees(migrated_db, "SELECT count(*) FROM event_swap_old.event") == before
        swap.drop_old(run)
    steps = {line["step"]: line for line in lines(run)}
    assert (steps["rows"]["rows"], steps["rows"]["left_out"], steps["swapped"]["left_out"]) == (5, 4, 4)
    assert store.rows(PLACE) == [(other, 3)]
    assert sorted(row[1] for row in rows(store) if row[0] == WG) == kept
    assert [row[1] for row in rows(store) if row[0] == other] == [4]
    assert store.pruned() == (2, xor(first), 200)
    assert store.pruned(other) == (3, xor(second), 21)
    # nothing is left for the retention, so nothing is booked twice
    assert steps["compare"]["gone_by_rule"] == 4
    store.execute("SELECT * FROM hub.prune_expired_events(100, %s)", store.now())
    assert store.pruned() == (3, xor([*first, kept[3]]), 300)


def operation(store: Store, session: UUID, ended: timedelta | None, kind: str = "github.get_checks") -> list[int]:
    """An operation that began 20 days ago, with its parameters and its result; None: it still runs."""
    made, begun = UUID(new_id()), datetime.now(UTC) - timedelta(days=20)
    finished = None if ended is None else datetime.now(UTC) - ended
    seqs = [
        store.event(session, "operation.params", received_at=begun, ref=str(made)),
        store.event(session, "operation.result", received_at=finished or begun, ref=str(made)),
    ]
    store.execute(
        "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
        " created_at, finished_at, params_event_id, result_event_id) SELECT %s, org_id, wg_id, task_id, id, device_id,"
        " owner_id, %s, %s, %s, %s, (SELECT id FROM hub.event WHERE scope_id = %s AND scope_seq = %s),"
        " (SELECT id FROM hub.event WHERE scope_id = %s AND scope_seq = %s) FROM hub.session WHERE id = %s",
        made,
        kind,
        "executing" if ended is None else "succeeded",
        begun,
        finished,
        WG,
        seqs[0],
        WG,
        seqs[1],
        session,
    )
    return seqs


@pytest.mark.usefixtures("retention")
def test_both_contents_of_an_operation_go_together(store: Store, migrated_db: HubDatabase) -> None:
    """Its result lies behind the place, within the hour the retention waits, and goes with its parameters."""
    session = store.session()
    gone = operation(store, session, timedelta(days=14, minutes=30))
    kept = [*operation(store, session, None), *operation(store, session, timedelta(days=19), "github.push")]
    with run_of(migrated_db) as run:
        swap.swap(run, ROOM)
        swap.compare_old(run)
    assert [row[1] for row in rows(store)] == kept
    assert store.pruned() == (2, xor(gone), 200)


@pytest.mark.usefixtures("retention")
def test_what_expires_while_the_copy_runs_is_left_out_too(store: Store, migrated_db: HubDatabase) -> None:
    """Nothing the rules name stays in front of the place, also when its operation ended after the row was copied."""
    gone = operation(store, store.session(), None)
    with run_of(migrated_db) as run:
        ending = "UPDATE hub.operation SET state = 'succeeded', finished_at = now() - interval '19 days'"
        run.sleep = doing(run, ending)
        swap.swap(run, ROOM)
    assert rows(store) == []
    assert store.pruned() == (2, xor(gone), 200)
    assert store.rows(PLACE) == [(WG, gone[1])]


def notes(store: Store) -> dict[UUID, tuple[list[str], datetime]]:
    """What the hub says is no longer stored."""
    return {row[0]: (row[1], row[2]) for row in store.rows("SELECT id, parts, at FROM hub.contents_removed")}


def noted(task: UUID, at: datetime) -> str:
    """The statement with which the retention writes such a note."""
    return (
        f"INSERT INTO hub.contents_removed VALUES ('{task}', '{new_id()}', '{WG}', ARRAY['tool'], '{at.isoformat()}')"
    )


@pytest.mark.usefixtures("retention")
def test_what_is_left_out_is_noted_with_the_exchange(store: Store, migrated_db: HubDatabase) -> None:
    """A row per operation, task and session, in the words of the retention, beside the notes it wrote itself."""
    task, other, began = store.task(), UUID(new_id()), datetime.now(UTC)
    session, old = store.session(task), began - timedelta(days=30)
    for at in (old - timedelta(days=1), old):
        store.event(session, "session.tool", received_at=at, task=task)
    store.event(session, "session.hook", received_at=old, task=task)
    operation(store, session, timedelta(days=19))
    [(made,)] = store.rows("SELECT id FROM hub.operation")
    operation(store, session, None)
    as_owner(migrated_db, noted(other, old))
    with run_of(migrated_db, pages=1) as run:
        swap.swap(run, ROOM)
        found = notes(store)
        assert found.pop(made)[0] == ["params", "result"]
        assert found == {task: (["tool"], old), session: (["tool"], old), other: (["tool"], old)}
        assert began <= notes(store)[made][1] <= datetime.now(UTC)
        swap.drop_old(run)
    assert owner_sees(migrated_db, "SELECT count(*) FROM pg_namespace WHERE nspname LIKE 'event\\_swap%'") == 0


@pytest.mark.usefixtures("retention")
def test_a_note_the_retention_writes_before_the_lock_is_kept(
    store: Store, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It moved its place after its notes were taken over: the attempt is given up, and the next one takes them."""
    old, other, attempts = datetime.now(UTC) - timedelta(days=30), UUID(new_id()), list[int]()
    session, quiet = store.session(), swap._quiet
    store.event(session, "session.tool", received_at=old)

    def late(run: swap.Swap, columns: list[str]) -> swap.Bounded | None:
        attempts.append(len(attempts))
        if len(attempts) == 1:
            as_owner(migrated_db, "UPDATE hub.event_expiry_cursor SET received_at = '2026-01-01T00:00:00Z'")
            as_owner(migrated_db, noted(other, old))
        return quiet(run, columns)

    monkeypatch.setattr(swap, "_quiet", late)
    with run_of(migrated_db, lambda _seconds: None) as run:
        swap.swap(run, ROOM)
    assert (attempts, lines(run)[-1]["attempts"]) == ([0, 1], 2)
    assert notes(store) == {session: (["tool"], old), other: (["tool"], old)}
    assert store.rows(PLACE) == [(WG, 1)]


def test_without_a_place_of_the_retention_nothing_is_left_out(store: Store, migrated_db: HubDatabase) -> None:
    as_owner(migrated_db, "DROP TABLE IF EXISTS hub.event_expiry_cursor")
    store.event(store.session(), "session.hook", received_at=store.now() - timedelta(days=400))
    before = rows(store)
    with run_of(migrated_db) as run:
        swap.swap(run, ROOM)
        # the retention removes it from the new table, by its own rule, and the comparison knows that rule
        store.execute("SELECT * FROM hub.prune_expired_events(100, %s)", store.now())
        swap.compare_old(run)
    steps = {line["step"]: line for line in lines(run)}
    assert (steps["swapped"]["left_out"], steps["swapped"]["place"]) == (0, None)
    assert store.rows(ROWS.format("hub")) == []
    assert owner_sees(migrated_db, "SELECT count(*) FROM event_swap_old.event") == len(before)
    assert steps["compare"]["gone_by_rule"] == 1


@pytest.mark.usefixtures("retention")
def test_without_an_event_that_is_old_enough_nothing_is_left_out(store: Store, migrated_db: HubDatabase) -> None:
    store.event(store.session(), "session.hook", received_at=datetime.now(UTC))
    with run_of(migrated_db) as run:
        swap.swap(run, ROOM)
    assert lines(run)[-1]["left_out"] == 0
    assert store.rows(PLACE) == [(UUID(int=0), 0)]


def test_the_old_table_stays_until_it_is_dropped(store: Store, migrated_db: HubDatabase) -> None:
    filled(store)
    before = rows(store)
    with run_of(migrated_db) as run:
        swap.swap(run, ROOM)
        assert owner_sees(migrated_db, "SELECT count(*) FROM event_swap_old.event") == len(before)
        with pytest.raises(swap.SwapError, match="--drop-old"):
            swap.swap(run, ROOM)
        swap.drop_old(run)
        swap.drop_old(run)
    dropped = [line["bytes"] for line in lines(run) if line["step"] == "drop-old"]
    assert dropped[0] > 0
    assert dropped[1] == 0
    untouched(store, migrated_db, before)


@pytest.mark.parametrize(
    ("damage", "named"),
    [
        ("DELETE FROM hub.event WHERE scope_seq = 2", "1 events of the old table are missing and no rule names them"),
        ("UPDATE hub.event SET scope_seq = 9 WHERE scope_seq = 5", "1 events of the old table are missing"),
        ("INSERT INTO hub.event_pruned SELECT scope_id, 1, 2, 3, now() FROM hub.scope_head", "1 scopes do not add up"),
        ("UPDATE hub.scope_head SET seq = seq + 1", "1 scopes do not add up"),
    ],
)
def test_the_old_table_is_not_dropped_while_the_new_one_differs(
    store: Store, migrated_db: HubDatabase, damage: str, named: str
) -> None:
    filled(store, 5)
    with run_of(migrated_db) as run:
        with pytest.raises(swap.SwapError, match="no old table"):
            swap.check_old(run)
        swap.swap(run, ROOM)
        store.event(store.session(), "session.output")  # what came since is no difference
        swap.check_old(run)
        run.worker.execute("ALTER TABLE hub.event DISABLE TRIGGER USER")
        run.worker.execute(damage.encode())
        with pytest.raises(swap.SwapError, match=named):
            swap.drop_old(run)
    assert owner_sees(migrated_db, "SELECT count(*) FROM event_swap_old.event") == 5


def test_the_old_table_is_not_dropped_without_the_live_one(store: Store, migrated_db: HubDatabase) -> None:
    filled(store, 1)
    with run_of(migrated_db) as run:
        swap.swap(run, ROOM)
        run.worker.execute("ALTER TABLE hub.event RENAME TO elsewhere")
        with pytest.raises(swap.SwapError, match="missing"):
            swap.drop_old(run)
        run.worker.execute("ALTER TABLE hub.elsewhere RENAME TO event")


@pytest.mark.parametrize(
    ("isolation", "statement"),
    [
        ("READ COMMITTED", "LOCK TABLE hub.event IN ACCESS SHARE MODE"),
        ("REPEATABLE READ", "SELECT count(*) FROM hub.task"),
    ],
    ids=["a reader of the table", "an older snapshot"],
)
def test_a_busy_table_is_left_alone(
    store: Store, migrated_db: HubDatabase, isolation: str, statement: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(swap, "SNAPSHOT_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(swap, "QUIET_SECONDS", 0.05)
    filled(store, 60)
    before = rows(store)
    with migrated_db.connect(migrated_db.writer_role) as reader:
        opened = list[bool]()

        def sleep(_seconds: float) -> None:
            # the reader begins once the copy runs, like a request that meets the swap
            if not opened:
                opened.append(True)
                reader.execute(f"SET TRANSACTION ISOLATION LEVEL {isolation}".encode())
                reader.execute(statement.encode())

        with run_of(migrated_db, sleep, pages=1, lock_timeout_ms=50, attempts=2) as run:
            # the reader goes before the cleanup, which needs the lock as well
            clean = swap._remove

            def remove(run: swap.Swap, patience: float | None = None) -> None:
                reader.rollback()
                clean(run, patience)

            monkeypatch.setattr(swap, "_remove", remove)
            with pytest.raises(swap.Busy):
                swap.swap(run, ROOM)
    assert [line["attempt"] for line in lines(run) if line["step"] == "busy"] == [1, 2]
    untouched(store, migrated_db, before)


def beside(
    other: psycopg.Connection[Any], mode: str, then: Callable[[], None] = lambda: None
) -> Callable[[float], None]:
    """A pause of the run; in the first one `other` takes the lock `mode` and keeps it, then `then` runs."""
    opened = list[bool]()

    def sleep(_seconds: float) -> None:
        if not opened:
            opened.append(True)
            other.execute(f"LOCK TABLE hub.event IN {mode} MODE".encode())
            then()
        time.sleep(0.05)

    return sleep


REMAINS = [
    "the copy event_swap_new.event",
    "the trigger event_swap_capture on hub.event",
    "the log event_swap_new.log",
]


def test_a_copy_that_cannot_be_removed_is_named(store: Store, migrated_db: HubDatabase) -> None:
    """A backup that reads the table longer than the run tries keeps the cleanup out as well."""
    filled(store, 60)
    before = rows(store)
    with migrated_db.connect(migrated_db.writer_role) as reader:
        sleep = beside(reader, "ACCESS SHARE")
        with run_of(migrated_db, sleep, pages=1, lock_timeout_ms=50, attempts=2) as run:
            with pytest.raises(swap.SwapError) as stopped:
                swap.swap(run, ROOM)
            assert str(stopped.value) == (
                "hub.event stayed busy, at last: canceling statement due to lock timeout;"
                f" not removed: {', '.join(REMAINS)}: run storage-swap --abort"
            )
            assert lines(run)[-1] == {"step": "left", "remains": REMAINS, "next": "storage-swap --abort"}
            assert rows(store) == before
            reader.rollback()
            swap.abort(run)
    untouched(store, migrated_db, before)


def test_a_vacuum_is_awaited_and_never_ended(store: Store, migrated_db: HubDatabase) -> None:
    """The copy waits beside a vacuum longer than its attempts last, follows the appends, and no append waits for it."""
    filled(store, 60)
    session, took = store.session(), list[float]()
    with migrated_db.connect(migrated_db.owner_role) as vacuum:

        def append() -> None:
            began = time.monotonic()
            store.event(session, "session.output")
            took.append(time.monotonic() - began)

        def end() -> None:
            vacuum.execute("SELECT 1")  # it was not cancelled
            vacuum.rollback()

        threads = [threading.Timer(after, what) for after, what in ((1.5, append), (2.5, end))]

        def begin() -> None:
            for thread in threads:
                thread.start()

        sleep = beside(vacuum, "SHARE UPDATE EXCLUSIVE", begin)
        with run_of(migrated_db, sleep, pages=1, attempts=1) as run:
            swap.swap(run, ROOM)
        for thread in threads:
            thread.join()
        pid = vacuum.info.backend_pid
    found = lines(run)
    assert {line["holder"] for line in found if line["step"] == "vacuum"} == {f"session {pid}"}
    assert [line["attempts"] for line in found if line["step"] == "swapped"] == [1]
    assert not [line for line in found if line["step"] == "busy"]
    assert store.count("event") == 61
    assert len(took) == 1


def test_a_vacuum_that_outlasts_the_run_is_named(
    store: Store, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    filled(store, 60)
    before = rows(store)
    monkeypatch.setattr(swap, "RETRY_SECONDS", 0.05)
    with migrated_db.connect(migrated_db.owner_role) as vacuum:
        sleep = beside(vacuum, "SHARE UPDATE EXCLUSIVE")
        with run_of(migrated_db, sleep, pages=1, attempts=2, vacuum_wait_seconds=10) as run:
            with pytest.raises(swap.SwapError, match=r"session \d+ kept hub.event for 10 s; not removed: the copy"):
                swap.swap(run, ROOM)
            vacuum.rollback()
            swap.abort(run)
    untouched(store, migrated_db, before)


def test_a_lock_timeout_that_would_end_a_vacuum_is_refused(migrated_db: HubDatabase) -> None:
    with (
        run_of(migrated_db, lock_timeout_ms=1000) as run,
        pytest.raises(swap.SwapError, match="deadlock_timeout of the server, 1000 ms"),
    ):
        swap.swap(run, ROOM)


def test_the_copy_keeps_the_storage_parameters(store: Store, migrated_db: HubDatabase) -> None:
    filled(store, 1)
    with run_of(migrated_db) as run:
        run.worker.execute("ALTER TABLE hub.event SET (autovacuum_enabled = true, fillfactor = 90)")
        built = swap.describe(run.worker, "hub")
        swap.swap(run, ROOM)
        assert swap.describe(run.worker, "hub") == built


def test_an_attempt_ends_when_its_statements_take_too_long(
    store: Store, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The waits and the work of an attempt add up to one bound, however many statements share it."""
    filled(store, 5)
    before = rows(store)
    took = list[float]()

    def slow(held: swap.Executes) -> None:
        began = time.monotonic()
        try:
            for _ in range(40):
                held.execute("SELECT pg_sleep(0.05)")
        finally:
            took.append(time.monotonic() - began)

    monkeypatch.setattr(swap, "_finish", slow)
    with run_of(migrated_db, attempts=1) as run, pytest.raises(swap.Busy):
        swap.swap(run, ROOM)
    assert next(line["reason"] for line in lines(run) if line["step"] == "busy") in ("Busy", "QueryCanceled")
    assert len(took) == 1
    assert took[0] < 1  # 0.3 s and what a loaded machine adds; the statements alone would take 2 s
    untouched(store, migrated_db, before)


def waiting(store: Store, mode: str) -> bool:
    """Whether a session waits for a lock of this mode on the table."""
    return store.rows(
        "SELECT count(*) FROM pg_locks WHERE relation = 'hub.event'::regclass AND mode = %s AND NOT granted", mode
    ) != [(0,)]


def until(what: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 20
    while not what():
        assert time.monotonic() < deadline
        time.sleep(0.001)


def test_an_append_that_has_read_the_table_goes_first(
    store: Store, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub reads the table and then appends in one transaction: one that stands between the two when the exchange
    asks for its lock is neither ended by PostgreSQL nor in the way."""
    monkeypatch.setattr(swap, "QUIET_SECONDS", 0.05)
    filled(store, 60)
    last, failed = store.rows("SELECT max(scope_seq) FROM hub.event")[0][0], list[BaseException]()
    columns = ", ".join(
        str(name)
        for (name,) in store.rows(
            "SELECT attname FROM pg_attribute WHERE attrelid = 'hub.event'::regclass AND attnum > 0"
            " AND NOT attisdropped AND attname NOT IN ('id', 'scope_seq')"
        )
    )
    with migrated_db.connect(migrated_db.writer_role) as hub:

        def append() -> None:
            try:
                until(lambda: waiting(store, "AccessExclusiveLock"))
                hub.execute(
                    f"INSERT INTO hub.event (id, scope_seq, {columns}) SELECT %s, scope_seq + 1, {columns}"
                    " FROM hub.event WHERE scope_seq = %s".encode(),
                    (UUID(new_id()), last),
                )
                hub.commit()
            except BaseException as error:
                failed.append(error)
                hub.rollback()

        thread = threading.Thread(target=append)
        with run_of(migrated_db, beside(hub, "ACCESS SHARE", thread.start), pages=1) as run:
            swap.swap(run, ROOM)
        thread.join(20)
    assert failed == []
    assert [row[1] for row in rows(store)] == list(range(1, last + 2))
    assert [line["attempts"] for line in lines(run) if line["step"] == "swapped"] == [1]


def test_a_waiting_reader_with_an_older_snapshot_misses_nothing(
    store: Store, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read of `REPEATABLE READ` that waits for the exchange keeps the snapshot it began with. An event the copy gets
    after that would be missing in its answer, so the attempt is given up."""
    filled(store, 60)
    session, seen = store.session(), list[int]()
    catch_up, apply = swap._catch_up, swap._apply
    with migrated_db.connect(migrated_db.writer_role) as reader:

        def read() -> None:
            row = reader.execute("SELECT count(*) FROM hub.event").fetchone()
            assert row is not None
            seen.append(row[0])
            reader.rollback()

        thread = threading.Thread(target=read)
        passes = list[int]()

        def caught_up(run: swap.Swap, columns: list[str]) -> int:
            done = catch_up(run, columns)
            passes.append(done)
            if len(passes) == 2:  # the one in front of the first attempt
                store.event(session, "session.output")
                reader.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                reader.execute("SELECT count(*) FROM hub.task")
            return done

        def applied(run: swap.Swap, columns: list[str], held: swap.Bounded | None = None) -> int:
            if held is not None and thread.ident is None:
                thread.start()
                until(lambda: waiting(store, "AccessShareLock"))
            return apply(run, columns, held)

        monkeypatch.setattr(swap, "QUIET_SECONDS", 0)  # this reader lets no moment be quiet
        monkeypatch.setattr(swap, "_catch_up", caught_up)
        monkeypatch.setattr(swap, "_apply", applied)
        with run_of(migrated_db) as run:
            swap.swap(run, ROOM)
        thread.join(20)
    assert seen == [61]
    assert [line["reason"] for line in lines(run) if line["step"] == "busy"] == ["Busy"]
    assert [line["attempts"] for line in lines(run) if line["step"] == "swapped"] == [2]
    assert store.count("event") == 61


@pytest.mark.parametrize("statement", ["SELECT count(*) FROM hub.task", "LOCK TABLE hub.event IN ROW EXCLUSIVE MODE"])
def test_the_exchange_asks_for_its_lock_in_a_quiet_moment(
    store: Store, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, statement: str
) -> None:
    """An older snapshot or a writer that goes away costs no attempt: no request waited for the lock meanwhile."""
    filled(store, 60)
    quiet, ended = swap._quiet, list[float]()
    with migrated_db.connect(migrated_db.writer_role) as other:

        def end() -> None:
            ended.append(time.monotonic())
            other.rollback()

        timer = threading.Timer(0.5, end)

        def awaited(run: swap.Swap, columns: list[str]) -> swap.Bounded | None:
            other.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            other.execute(statement.encode())
            store.event(store.session(), "session.output")  # so the copy gets a row the snapshot does not see
            timer.start()
            held = quiet(run, columns)
            assert ended
            return held

        monkeypatch.setattr(swap, "_quiet", awaited)
        with run_of(migrated_db) as run:
            swap.swap(run, ROOM)
        timer.join()
    assert [line["attempts"] for line in lines(run) if line["step"] == "swapped"] == [1]
    assert store.count("event") == 61


def test_an_event_right_before_the_lock_costs_no_attempt(
    store: Store, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hub that appends without a pause puts an event between the look and the lock again and again. The lock is given
    back then, and the copy gets the event while nobody waits."""
    filled(store, 60)
    session, one, apply = store.session(), swap._one, swap._apply
    came, under_the_lock = list[int](), list[int]()

    def looked(connection: swap.Executes, query: str, params: Any = None) -> Any:
        found = one(connection, query, params)
        if query == swap.QUIET and found and len(came) < 5:
            came.append(store.event(session, "session.output"))
        return found

    def applied(run: swap.Swap, columns: list[str], held: swap.Bounded | None = None) -> int:
        done = apply(run, columns, held)
        if held is not None:
            under_the_lock.append(done)
        return done

    monkeypatch.setattr(swap, "_one", looked)
    monkeypatch.setattr(swap, "_apply", applied)
    with run_of(migrated_db) as run:
        swap.swap(run, ROOM)
    assert len(came) == 5
    assert under_the_lock == [0]
    assert [line["attempts"] for line in lines(run) if line["step"] == "swapped"] == [1]
    assert store.seqs(session, "session.output") == came


def test_a_snapshot_that_ends_under_the_lock_is_seen(migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch) -> None:
    """PostgreSQL shows a transaction the sessions as it first read them; the wait has to look anew."""
    monkeypatch.setattr(swap, "SNAPSHOT_WAIT_SECONDS", 20)
    with migrated_db.connect(migrated_db.writer_role) as reader, run_of(migrated_db) as run:
        reader.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        reader.execute("SELECT count(*) FROM hub.task")
        row = run.worker.execute("SELECT pg_current_xact_id()::text").fetchone()
        assert row is not None
        run.last_xid = int(row[0])
        timer = threading.Timer(0.3, reader.rollback)
        with run.holder.transaction():
            held = swap.Bounded(run, run.holder, time.monotonic() + 30)
            timer.start()
            began = time.monotonic()
            swap._await_snapshots(run, held)
        timer.join()
    assert 0.2 < time.monotonic() - began < 15


def test_the_run_pauses_as_long_as_it_works(migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch) -> None:
    slept = list[float]()
    monkeypatch.setattr(swap, "SLOW_COMMIT_SECONDS", 60)
    with run_of(migrated_db, slept.append, megabytes_per_second=1000) as run:
        run.rest()
        time.sleep(0.2)
        run.rest()
        # a piece that wrote much rests longer: 2 MB at 1 MB a second
        run.settings = swap.Settings(pause_ms=0, megabytes_per_second=1)
        run.worker.execute("SELECT pg_logical_emit_message(true, 'x', repeat('x', 2097152))")
        run.rest()
    assert len(slept) == 3
    assert slept[0] == 0
    assert 0.2 <= slept[1] < 2
    assert slept[2] > 1


def test_the_run_waits_while_the_disk_is_slow(migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch) -> None:
    """The appends of the hub wait for the same disk. A disk that stays slow does not stop the run for good."""
    slept = list[float]()
    monkeypatch.setattr(swap, "SLOW_LOOKS", 3)
    monkeypatch.setattr(swap, "SLOW_COMMIT_SECONDS", -1)
    with run_of(migrated_db, slept.append, megabytes_per_second=1000) as run:
        run.rest()
    assert slept == [0, *[swap.SLOW_PAUSE_SECONDS] * 3]


def test_only_one_run_works_on_the_table(store: Store, migrated_db: HubDatabase) -> None:
    """A second run, and an `--abort` beside a run, are refused and take nothing from the first."""
    filled(store, 5)
    refused = list[str]()
    with run_of(migrated_db) as other:

        def sleep(_seconds: float) -> None:
            second: list[Callable[[], None]] = [
                lambda: swap.swap(other, ROOM),
                lambda: swap.abort(other),
                lambda: swap.drop_old(other),
            ]
            for what in second:
                with pytest.raises(swap.SwapError) as stopped:
                    what()
                refused.append(str(stopped.value))

        with run_of(migrated_db, sleep) as run:
            swap.swap(run, ROOM)
    assert len(refused) >= 3
    assert set(refused) == {"another storage-swap works on the table"}
    assert lines(run)[-1]["step"] == "swapped"


def test_a_log_that_cannot_be_removed_after_the_exchange_is_named(
    store: Store, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    filled(store, 5)
    before = rows(store)
    exchange = swap._exchange

    def then_lost(run: swap.Swap, columns: list[str]) -> tuple[float, int]:
        done = exchange(run, columns)
        run.worker.close()
        return done

    monkeypatch.setattr(swap, "_exchange", then_lost)
    with run_of(migrated_db) as run, pytest.raises(swap.SwapError, match=r"exchanged, but the log is left: .*--abort"):
        swap.swap(run, ROOM)
    with run_of(migrated_db) as run:
        swap.abort(run)
        swap.drop_old(run)
    untouched(store, migrated_db, before)


@pytest.mark.parametrize(
    "damage",
    [
        "DELETE FROM event_swap_new.event WHERE scope_seq = 2",
        "UPDATE event_swap_new.event SET ct = 'x' WHERE scope_seq = 2",
        # left out although no rule names it
        "WITH gone AS (DELETE FROM event_swap_new.event WHERE scope_seq = 2 RETURNING scope_id, scope_seq, size),"
        " noted AS (INSERT INTO event_swap_new.left_sum SELECT scope_id, 1, scope_seq, size FROM gone)"
        " INSERT INTO event_swap_new.left_out SELECT * FROM gone",
    ],
)
def test_a_copy_that_differs_is_never_exchanged(store: Store, migrated_db: HubDatabase, damage: str) -> None:
    filled(store, 5)
    before = rows(store)
    with run_of(migrated_db) as run:
        run.sleep = doing(run, damage)
        with pytest.raises(swap.SwapError, match="1 rows of the copy differ"):
            swap.swap(run, ROOM)
    untouched(store, migrated_db, before)


@pytest.mark.usefixtures("retention")
def test_wrong_sums_of_the_rows_left_out_are_never_booked(store: Store, migrated_db: HubDatabase) -> None:
    filled(store, 5)
    store.event(store.session(), "session.hook", received_at=store.now() - timedelta(days=400))
    before = rows(store)
    with run_of(migrated_db) as run:
        run.sleep = doing(run, "UPDATE event_swap_new.left_sum SET bytes = bytes + 1")
        with pytest.raises(swap.SwapError, match="sums of the rows left out are wrong in 1 scopes"):
            swap.swap(run, ROOM)
    untouched(store, migrated_db, before)
    assert store.pruned() is None


def test_an_attempt_ends_when_the_log_outruns_the_lock(
    store: Store, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The appends wait only for a few keys: a log that is longer under the lock gives the attempt up."""
    filled(store, 5)
    before = rows(store)
    with run_of(migrated_db, attempts=1) as run:
        monkeypatch.setattr(swap, "_apply", lambda *_args: 1)
        monkeypatch.setattr(swap, "APPLY_SECONDS", 0.01)
        with pytest.raises(swap.Busy):
            swap.swap(run, ROOM)
    assert [line["reason"] for line in lines(run) if line["step"] == "busy"] == ["Busy"]
    untouched(store, migrated_db, before)


def test_a_copy_that_is_built_otherwise_is_never_exchanged(store: Store, migrated_db: HubDatabase) -> None:
    filled(store, 5)
    before = rows(store)
    with run_of(migrated_db) as run:
        # the last pause is the one of the check, when the indexes are there
        run.sleep = doing(run, "DROP INDEX IF EXISTS event_swap_new.event_task")
        with pytest.raises(swap.SwapError, match="event_task"):
            swap.swap(run, ROOM)
    untouched(store, migrated_db, before)


def test_a_table_with_more_than_the_command_knows_is_refused(store: Store, migrated_db: HubDatabase) -> None:
    filled(store, 1)
    before = rows(store)
    with run_of(migrated_db) as run:
        run.worker.execute("CREATE VIEW hub.seen AS SELECT id FROM hub.event")
        run.worker.execute("COMMENT ON TABLE hub.event IS 'x'")
        with pytest.raises(swap.SwapError, match="comment, view"):
            swap.swap(run, ROOM)
    untouched(store, migrated_db, before)


def test_rights_for_everyone_and_disabled_triggers_go_along(store: Store, migrated_db: HubDatabase) -> None:
    filled(store, 1)
    with run_of(migrated_db) as run:
        run.worker.execute(
            "CREATE FUNCTION hub.nothing() RETURNS trigger LANGUAGE plpgsql AS 'BEGIN RETURN NULL; END';"
            "CREATE TRIGGER a_off AFTER INSERT ON hub.event EXECUTE FUNCTION hub.nothing();"
            "ALTER TABLE hub.event DISABLE TRIGGER a_off;"
            "GRANT SELECT ON hub.event TO PUBLIC"
        )
        built = swap.describe(run.worker, "hub")
        swap.swap(run, ROOM)
        assert swap.describe(run.worker, "hub") == built


def environ(migrated_db: HubDatabase, **extra: str) -> dict[str, str]:
    return {"AGENT_HUB_OWNER_DATABASE": migrated_db.owner_url, **extra}


def test_the_swap_command(
    store: Store, migrated_db: HubDatabase, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    filled(store)
    before = rows(store)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "environ", {})
        assert main(["storage-swap"]) == cli.EXIT_CONFIG
        patch.setattr(os, "environ", environ(migrated_db, AGENT_HUB_DATA_VOLUME_DIR=str(tmp_path)))
        patch.setattr(swap, "RESERVE_BYTES", 2**62)
        assert main(["storage-swap"]) == cli.EXIT_SKIPPED
        assert "free bytes" in capsys.readouterr().err
        untouched(store, migrated_db, before)
        patch.setattr(swap, "RESERVE_BYTES", 0)
        assert main(["storage-swap", "--pause-ms", "0"]) == 0
        assert main(["storage-swap", "--drop-old"]) == 0
        patch.setattr(os, "environ", environ(migrated_db))
        assert main(["storage-swap", "--abort"]) == 0
        steps = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        assert [step["step"] for step in steps][-4:] == ["swapped", "compare", "drop-old", "abort"]
        assert steps[-1]["removed"] is False
        assert main(["storage-swap", "--check-old"]) == cli.EXIT_SKIPPED
        # no copy without the measured free space; what frees space runs all the same
        for unmeasured in ({}, {"AGENT_HUB_DATA_VOLUME_DIR": str(tmp_path / "missing")}):
            patch.setattr(os, "environ", environ(migrated_db, **unmeasured))
            assert main(["storage-swap"]) == cli.EXIT_CONFIG
            assert "AGENT_HUB_DATA_VOLUME_DIR must name" in capsys.readouterr().err
    untouched(store, migrated_db, before)


def test_the_command_needs_both_connections(
    migrated_db: HubDatabase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "environ", environ(migrated_db, AGENT_HUB_DATA_VOLUME_DIR=str(tmp_path)))
    real, made = cli._owner_connection, list[int]()

    def second_fails() -> psycopg.Connection[Any] | int:
        made.append(1)
        return real() if len(made) == 1 else cli.EXIT_UNAVAILABLE

    monkeypatch.setattr(cli, "_owner_connection", second_fails)
    assert main(["storage-swap"]) == cli.EXIT_UNAVAILABLE


def test_a_failure_of_the_database_is_named(
    migrated_db: HubDatabase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def full(_run: swap.Swap, _free: int) -> None:
        raise psycopg.errors.DiskFull("no space")

    monkeypatch.setattr(os, "environ", environ(migrated_db, AGENT_HUB_DATA_VOLUME_DIR=str(tmp_path)))
    monkeypatch.setattr(swap, "swap", full)
    assert main(["storage-swap"]) == cli.EXIT_SKIPPED
    assert capsys.readouterr().err == "agent-hub: the database ended the run: DiskFull\n"


def test_what_an_interrupted_run_left_is_removed(store: Store, migrated_db: HubDatabase) -> None:
    filled(store, 5)
    before = rows(store)
    with run_of(migrated_db) as run:
        swap._prepare(run)
        # the log takes appends, and the next run refuses to start beside it
        with pytest.raises(swap.SwapError, match="--abort"):
            swap.swap(run, ROOM)
        run.worker.close()
        run.holder.close()
        swap._clean(run, KeyboardInterrupt())  # without a connection it is left to the operator
        assert lines(run)[-1]["step"] == "left"
        assert "perhaps the copy" in lines(run)[-1]["remains"][0]
    with run_of(migrated_db) as run:
        run.worker.close()
        swap._clean(run, KeyboardInterrupt())  # the other connection removes it
        assert lines(run) == [{"step": "abort", "removed": True}]
    untouched(store, migrated_db, before)


@pytest.mark.parametrize(
    "argv", [["--abort", "--drop-old"], ["--lock-timeout-ms", "151"], ["--attempts", "0"], ["--pause-ms", "x"]]
)
def test_the_arguments_are_checked(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["storage-swap", *argv])
    assert stopped.value.code == 2
