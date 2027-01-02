"""U-HUB-storage (swap): `hub.event` is rewritten beside the running hub and exchanged with a short lock. No event is
lost or changed but those the retention may remove at once, which are booked like its own; a run that cannot finish
leaves the table as it was (`agent_hub.storage.swap`, ADR-111 section 1).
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

ROWS = "SELECT scope_id, scope_seq, id, kind, ct, sig, received_at FROM {}.event ORDER BY 1, 2"


@contextmanager
def run_of(database: HubDatabase, sleep: Callable[[float], None] = time.sleep, **settings: Any) -> Iterator[swap.Swap]:
    """A run of the owner with its two connections; its lines are in `out`."""
    owner = database.owner_role
    with database.connect(owner, autocommit=True) as holder, database.connect(owner, autocommit=True) as worker:
        yield swap.Swap(holder, worker, io.StringIO(), swap.Settings(**{"pause_ms": 0, **settings}), sleep)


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
            swap.swap(run)
        finally:
            stop.set()
            writer.join(20)
    found = lines(run)
    assert [line["step"] for line in found if line["step"] not in ("index", "busy", "retention")] == [
        "start",
        "rows",
        "log",
        "check",
        "swapped",
    ]
    [swapped] = [line for line in found if line["step"] == "swapped"]
    assert swapped["appends"] >= swapped["reads"] >= 0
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


def test_only_what_the_retention_may_remove_is_left_out(store: Store, migrated_db: HubDatabase) -> None:
    session, other = store.session(), UUID(new_id())
    old = store.now() - timedelta(days=400)
    kept = [
        store.event(session, "session.output", received_at=old),
        store.event(session, "session.hook", received_at=datetime.now(UTC)),  # not old enough by the database's clock
        store.event(session, "operation.params", received_at=old),  # its operation is not known
    ]
    first = [store.event(session, "session.hook", received_at=old) for _ in range(2)]
    store.execute("SELECT * FROM hub.prune_expired_events(1, %s)", store.now())  # the swap adds to what is booked
    second = [store.event(session, "session.hook", received_at=old, scope=other, size=7) for _ in range(3)]
    store.event(session, "session.hook", received_at=old, scope=other, covered=False)  # the audit has not counted it
    before = store.count("event")
    with run_of(migrated_db, pages=1) as run:
        swap.swap(run)
        assert owner_sees(migrated_db, "SELECT count(*) FROM event_swap_old.event") == before
        swap.drop_old(run)
    steps = {line["step"]: line for line in lines(run)}
    assert (steps["rows"]["rows"], steps["rows"]["left_out"], steps["swapped"]["left_out"]) == (4, 4, 4)
    assert sorted(row[1] for row in rows(store) if row[0] == WG) == kept
    assert [row[1] for row in rows(store) if row[0] == other] == [4]
    assert store.pruned() == (2, xor(first), 200)
    assert store.pruned(other) == (3, xor(second), 21)
    # nothing is left for the retention, so nothing is booked twice
    store.execute("SELECT * FROM hub.prune_expired_events(100, %s)", store.now())
    assert store.pruned() == (2, xor(first), 200)


def test_the_rule_for_the_contents_of_operations_is_asked_where_it_exists(
    store: Store, migrated_db: HubDatabase
) -> None:
    session = store.session()
    old = store.now() - timedelta(days=400)
    ended = store.event(session, "operation.params", received_at=old)
    open_one = store.event(session, "operation.result", received_at=old)
    with run_of(migrated_db) as run:
        run.worker.execute(
            "CREATE OR REPLACE FUNCTION hub.operation_event_expired(p_kind text, p_ref text, p_received_at timestamptz)"
            " RETURNS boolean LANGUAGE sql STABLE AS"
            " $$ SELECT p_kind = 'operation.params' AND p_received_at < now() - interval '14 days' $$"
        )
        swap.swap(run)
    assert [row[1] for row in rows(store)] == [open_one]
    assert store.pruned() == (1, ended, 100)


def test_the_old_table_stays_until_it_is_dropped(store: Store, migrated_db: HubDatabase) -> None:
    filled(store)
    before = rows(store)
    with run_of(migrated_db) as run:
        swap.swap(run)
        assert owner_sees(migrated_db, "SELECT count(*) FROM event_swap_old.event") == len(before)
        with pytest.raises(swap.SwapError, match="--drop-old"):
            swap.swap(run)
        swap.drop_old(run)
        swap.drop_old(run)
    dropped = [line["bytes"] for line in lines(run) if line["step"] == "drop-old"]
    assert dropped[0] > 0
    assert dropped[1] == 0
    untouched(store, migrated_db, before)


def test_the_old_table_is_not_dropped_without_the_live_one(store: Store, migrated_db: HubDatabase) -> None:
    filled(store, 1)
    with run_of(migrated_db) as run:
        swap.swap(run)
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
            clean = swap.abort

            def abort(run: swap.Swap) -> None:
                reader.rollback()
                clean(run)

            monkeypatch.setattr(swap, "abort", abort)
            with pytest.raises(swap.Busy):
                swap.swap(run)
    assert [line["attempt"] for line in lines(run) if line["step"] == "busy"] == [1, 2]
    untouched(store, migrated_db, before)


def beside(other: psycopg.Connection[Any], statement: str, then: Callable[[], None]) -> Callable[[float], None]:
    """A pause of the run; in the first one `other` runs `statement` in a transaction it keeps open, then `then` runs."""
    opened = list[bool]()

    def sleep(_seconds: float) -> None:
        if not opened:
            opened.append(True)
            other.execute(statement.encode())
            then()

    return sleep


def test_a_copy_that_cannot_be_removed_is_named(store: Store, migrated_db: HubDatabase) -> None:
    """A backup that reads the table longer than the run tries keeps the cleanup out as well."""
    filled(store, 60)
    before = rows(store)
    with migrated_db.connect(migrated_db.writer_role) as reader:
        sleep = beside(reader, "LOCK TABLE hub.event IN ACCESS SHARE MODE", lambda: None)
        with run_of(migrated_db, sleep, pages=1, lock_timeout_ms=50, attempts=2) as run:
            with pytest.raises(swap.SwapError, match="stayed busy; .* run storage-swap --abort"):
                swap.swap(run)
            assert lines(run)[-1] == {"step": "left", "next": "storage-swap --abort"}
            assert rows(store) == before
            reader.rollback()
            swap.abort(run)
    untouched(store, migrated_db, before)


def test_a_vacuum_is_awaited_longer_than_a_request_may_wait(store: Store, migrated_db: HubDatabase) -> None:
    """The lock of a vacuum outlasts the lock timeout; the only attempt waits for it, and the hub appends meanwhile."""
    filled(store, 60)
    session = store.session()
    with migrated_db.connect(migrated_db.owner_role) as vacuum:
        ended = threading.Timer(2.0, vacuum.rollback)
        appended = threading.Timer(1.5, lambda: store.event(session, "session.output"))

        def started() -> None:
            ended.start()
            appended.start()

        sleep = beside(vacuum, "LOCK TABLE hub.event IN SHARE UPDATE EXCLUSIVE MODE", started)
        with run_of(migrated_db, sleep, pages=1, lock_timeout_ms=200, attempts=1) as run:
            swap.swap(run)
        ended.join()
        appended.join()
    assert [line["attempts"] for line in lines(run) if line["step"] == "swapped"] == [1]
    assert store.count("event") == 61


def test_an_attempt_ends_when_its_locks_took_too_long(
    store: Store, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The waits of an attempt add up to a bound: no time left for the last lock gives the attempt up."""
    filled(store, 5)
    before = rows(store)
    monkeypatch.setattr(swap, "ATTEMPT_LOCK_TIMEOUTS", 0)
    with run_of(migrated_db, attempts=1) as run, pytest.raises(swap.Busy):
        swap.swap(run)
    assert [line["reason"] for line in lines(run) if line["step"] == "busy"] == ["Busy"]
    untouched(store, migrated_db, before)


def test_the_retention_looks_past_the_rows_left_out(store: Store, migrated_db: HubDatabase) -> None:
    """Where the retention keeps a place, its own function moves it after the swap, until it looked at fewer than asked."""
    filled(store, 1)
    with run_of(migrated_db) as run:
        run.worker.execute("CREATE TABLE hub.looked (events integer)")
        run.worker.execute(
            "CREATE OR REPLACE FUNCTION hub.prune_events_onward(p_events integer, p_at timestamptz)"
            " RETURNS TABLE (seen_events bigint, pruned_events bigint, pruned_bytes bigint) LANGUAGE plpgsql AS $$"
            " BEGIN INSERT INTO hub.looked VALUES (p_events); RETURN QUERY SELECT"
            " CASE WHEN (SELECT count(*) FROM hub.looked) < 3 THEN p_events::bigint ELSE 7::bigint END,"
            " 0::bigint, 0::bigint; END $$"
        )
        swap.swap(run)
    last = lines(run)[-1]
    assert (last["step"], last["looked_at"]) == ("retention", 2 * swap.ONWARD_EVENTS + 7)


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
            swap.swap(run)
    untouched(store, migrated_db, before)


def test_wrong_sums_of_the_rows_left_out_are_never_booked(store: Store, migrated_db: HubDatabase) -> None:
    filled(store, 5)
    store.event(store.session(), "session.hook", received_at=store.now() - timedelta(days=400))
    before = rows(store)
    with run_of(migrated_db) as run:
        run.sleep = doing(run, "UPDATE event_swap_new.left_sum SET bytes = bytes + 1")
        with pytest.raises(swap.SwapError, match="sums of the rows left out are wrong in 1 scopes"):
            swap.swap(run)
    untouched(store, migrated_db, before)
    assert store.pruned() is None


def test_an_attempt_ends_when_the_log_outruns_the_lock(
    store: Store, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The appends wait only for a few keys: a log that is longer under the lock gives the attempt up."""
    filled(store, 5)
    before = rows(store)
    with run_of(migrated_db, attempts=1) as run:
        monkeypatch.setattr(swap, "_apply", lambda _run, _columns: 1)
        monkeypatch.setattr(swap, "APPLY_SECONDS", 0.01)
        with pytest.raises(swap.Busy):
            swap.swap(run)
    assert [line["reason"] for line in lines(run) if line["step"] == "busy"] == ["Busy"]
    untouched(store, migrated_db, before)


def test_a_copy_that_is_built_otherwise_is_never_exchanged(store: Store, migrated_db: HubDatabase) -> None:
    filled(store, 5)
    before = rows(store)
    with run_of(migrated_db) as run:
        # the last pause is the one of the check, when the indexes are there
        run.sleep = doing(run, "DROP INDEX IF EXISTS event_swap_new.event_task")
        with pytest.raises(swap.SwapError, match="event_task"):
            swap.swap(run)
    untouched(store, migrated_db, before)


def test_a_table_with_more_than_the_command_knows_is_refused(store: Store, migrated_db: HubDatabase) -> None:
    filled(store, 1)
    before = rows(store)
    with run_of(migrated_db) as run:
        run.worker.execute("CREATE VIEW hub.seen AS SELECT id FROM hub.event")
        run.worker.execute("COMMENT ON TABLE hub.event IS 'x'")
        with pytest.raises(swap.SwapError, match="comment, view"):
            swap.swap(run)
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
        swap.swap(run)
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
        assert [step["step"] for step in steps if step["step"] != "retention"][-3:] == ["swapped", "drop-old", "abort"]
        assert steps[-1]["removed"] is False
        # a volume that is named but cannot be measured starts no copy; what frees space runs all the same
        patch.setattr(os, "environ", environ(migrated_db, AGENT_HUB_DATA_VOLUME_DIR=str(tmp_path / "missing")))
        assert main(["storage-swap"]) == cli.EXIT_CONFIG
        assert "cannot be measured" in capsys.readouterr().err
        assert main(["storage-swap", "--abort"]) == 0
    untouched(store, migrated_db, before)


def test_the_command_needs_both_connections(migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "environ", environ(migrated_db))
    real, made = cli._owner_connection, list[int]()

    def second_fails() -> psycopg.Connection[Any] | int:
        made.append(1)
        return real() if len(made) == 1 else cli.EXIT_UNAVAILABLE

    monkeypatch.setattr(cli, "_owner_connection", second_fails)
    assert main(["storage-swap"]) == cli.EXIT_UNAVAILABLE


def test_what_an_interrupted_run_left_is_removed(store: Store, migrated_db: HubDatabase) -> None:
    filled(store, 5)
    before = rows(store)
    with run_of(migrated_db) as run:
        swap._prepare(run)
        # the log takes appends, and the next run refuses to start beside it
        with pytest.raises(swap.SwapError, match="--abort"):
            swap.swap(run)
        run.worker.close()
        swap._clean(run, KeyboardInterrupt())  # a lost connection leaves it to the operator
        assert lines(run)[-1]["step"] == "left"
    with run_of(migrated_db) as run:
        swap.abort(run)
        assert lines(run) == [{"step": "abort", "removed": True}]
    untouched(store, migrated_db, before)


@pytest.mark.parametrize(
    "argv", [["--abort", "--drop-old"], ["--lock-timeout-ms", "901"], ["--attempts", "0"], ["--pause-ms", "x"]]
)
def test_the_arguments_are_checked(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["storage-swap", *argv])
    assert stopped.value.code == 2
