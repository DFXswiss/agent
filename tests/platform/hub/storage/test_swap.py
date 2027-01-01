"""U-HUB-storage (swap): `hub.event` is rewritten beside the running hub and exchanged with a short lock. No event is
lost or changed, and a run that cannot finish leaves the table as it was (`agent_hub.storage.swap`, ADR-111 section 1).
"""

from __future__ import annotations

import io
import json
import os
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_hub.cli import main
from agent_hub.storage import cli, swap
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.storage.support import Store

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
    assert [line["step"] for line in found if line["step"] not in ("index", "busy")] == [
        "start",
        "rows",
        "log",
        "check",
        "swapped",
    ]
    assert found[-1]["appends"] >= found[-1]["reads"] >= 0
    assert added
    assert store.seqs(session, "session.output") == added
    assert not set(store.seqs(session, "session.hook")) & set(hooks[: len(added)])
    assert store.count("event") == 40 + len(added) + len(store.seqs(session, "session.hook"))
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


@pytest.mark.parametrize(
    "damage",
    [
        "DELETE FROM event_swap_new.event WHERE scope_seq = 2",
        "UPDATE event_swap_new.event SET ct = 'x' WHERE scope_seq = 2",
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
        assert [step["step"] for step in steps[-3:]] == ["swapped", "drop-old", "abort"]
        assert steps[-1]["removed"] is False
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
        swap._clean(run)  # a lost connection leaves it to the operator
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
