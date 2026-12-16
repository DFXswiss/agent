"""U-HUB-storage (cleanup and reclaim): the cleanup of the stored terminal output beside the running hub - a dry run by
default, removed only with `--apply --class terminal`, in batches and measured - and giving the space back (HOT-37,
ADR-111 section 1). The live checkpoints, outbox receipts and raw samples are no class: their jobs move old rows into
archives, which frees no space (the archive classes: `test_cleanup_classes.py`)."""

from __future__ import annotations

import io
import json
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any

import psycopg
import pytest
from psycopg import sql
from psycopg_pool import ConnectionPool

from agent_core.record.connection import parse_connection_string
from agent_hub.cli import main
from agent_hub.clock import system_clock
from agent_hub.db.pool import open_pool
from agent_hub.storage import cleanup, cli, contexts, reclaim
from agent_hub.storage.counts import Pruned
from tests.platform.hub.conftest import HubDatabase, hub_environ
from tests.platform.hub.storage.support import DEVICE, Store

Pool = ConnectionPool[psycopg.Connection[Any]]


def backlog(store: Store) -> dict[str, Any]:
    """Stored backlog: checkpoints of a task beyond `keep`, of a task closed long ago and of one closed recently."""
    task = store.task()
    session = store.session(task)
    old = [store.checkpoint(session, size=100) for _ in range(3)]
    newest = store.checkpoint(session, size=100)
    closed = store.checkpoint(store.session(store.task(closed_days=40)), size=50)
    recent = store.checkpoint(store.session(store.task(closed_days=10)), size=20)
    store.event(session, "session.output", size=30)
    ended = store.session()
    for _ in range(3):
        store.event(ended)
    store.execute(
        "UPDATE hub.session SET state = 'stopped', ended_at = %s WHERE id = %s", store.now() - timedelta(days=1), ended
    )
    # receipts below the device's position (3) and older than an hour go; raw samples older than 7 h go
    store.execute("INSERT INTO hub.device_stream (device_id, last_origin_seq) VALUES (%s, 3)", DEVICE)
    for seq in (1, 2, 3):
        store.receipt(seq, timedelta(hours=2))
    for age in (timedelta(hours=8), timedelta(hours=9), timedelta(hours=1)):
        store.sample(age)
    # the rollup pass folded up to the raw retention's edge (ADR-477: the samples of a bucket not folded yet stay)
    store.execute("UPDATE hub.metric_rollup_cursor SET folded_through = %s", store.now() - timedelta(hours=7))
    return {"old": old, "newest": newest, "closed": closed, "recent": recent, "session": session, "ended": ended}


PAUSES: list[float] = []


def run_of(pool: Pool, store: Store, out: io.StringIO, **settings: Any) -> cleanup.Run:
    """A run on the test hub; its pauses are noted in `PAUSES` instead of slept."""
    PAUSES.clear()
    chosen = {"batch": 2, **settings}
    return cleanup.Run(pool, store.now(), cleanup.Settings(**chosen), out, sleep=PAUSES.append)


def records(out: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in out.getvalue().splitlines()]


def kept_rows(store: Store) -> tuple[int, ...]:
    return tuple(store.count(table) for table in ("context_object", "context_chunk", "outbox_receipt", "metric_sample"))


@pytest.fixture
def owner_pool(migrated_db: HubDatabase) -> Iterator[Pool]:
    pool = open_pool(parse_connection_string(migrated_db.owner_url), min_size=1, max_size=2)
    try:
        yield pool
    finally:
        pool.close()


def test_the_cleanup_removes_the_terminal_output_once_and_reports_it(store: Store, owner_pool: Pool) -> None:
    found = backlog(store)
    before_rows = kept_rows(store)
    # the dry run (the default) only counts, as the writer
    out = io.StringIO()
    counted = cleanup.dry_run(run_of(store.hub.pool, store, out), ("terminal",))
    assert counted["terminal"].events == 3
    assert len(store.seqs(found["ended"])) == 3
    assert [line.get("class") for line in records(out)] == [None, "terminal"]
    out = io.StringIO()
    done, skipped = cleanup.apply(run_of(owner_pool, store, out), ("terminal",), kinds=True)
    assert (done, skipped) == ({"terminal": Pruned(3, 300)}, 0)
    assert store.seqs(found["ended"]) == []
    # rule E-66: the checkpoints, receipts and samples are no part of the class - the run leaves them, archives nothing
    assert kept_rows(store) == before_rows == (6, 6, 3, 3)
    assert store.count("context_object_removed") == store.count("outbox_receipt_removed") == 0
    lines = records(out)
    assert (list(lines[0]), list(lines[-1])) == (["before"], ["after"])
    assert [line["class"] for line in lines[1:-1]] == ["terminal"]
    assert (lines[1]["removed"], lines[1]["bytes"]) == (3, 300)
    assert lines[1]["seconds"] >= 0
    before, after = lines[0]["before"], lines[-1]["after"]
    assert before["kinds"]["session.output"] == [1, 30]
    assert before["kinds"]["session.terminal"] == [3, 300]
    assert "session.terminal" not in after["kinds"]
    # the sizes name every table, the keep tables as well
    assert set(before["tables"]) == set(after["tables"]) >= {"event", "context_chunk", "row_history"}
    assert before["database"] > 0
    # gently: a pause after each full batch of terminal events (3 at batch 2)
    assert PAUSES == [0.05]
    # a second run finds nothing
    again = io.StringIO()
    assert cleanup.apply(run_of(owner_pool, store, again, pause_ms=0), ("terminal",)) == ({"terminal": Pruned()}, 0)
    assert "kinds" not in records(again)[0]["before"]
    assert PAUSES == []
    assert cleanup.PHASES == {"terminal": "terminal", "browser": "browser-pictures"}


def environ(migrated_db: HubDatabase, **extra: str) -> dict[str, str]:
    return {**hub_environ(migrated_db), **extra}


def test_the_cleanup_command(store: Store, migrated_db: HubDatabase, capsys: pytest.CaptureFixture[str]) -> None:
    found = backlog(store)
    cli.CLOCK[0] = store.hub.clock
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(os, "environ", environ(migrated_db))
            argv = ["storage-cleanup", "--batch", "3", "--pause-ms", "0", "--phase", "terminal"]
            assert main(argv) == 0  # a dry run
            assert len(store.seqs(found["ended"])) == 3
            patch.setattr(os, "environ", {"AGENT_HUB_OWNER_DATABASE": migrated_db.owner_url})
            assert main([*argv, "--apply"]) == 0
    finally:
        cli.CLOCK[0] = system_clock
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [line.get("class") for line in lines] == [None, "terminal", None, "terminal", None]
    assert (lines[1]["rows"], lines[3]["removed"]) == (3, 3)
    assert store.seqs(found["ended"]) == []
    assert len(store.objects()) == 6  # the checkpoints stay


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["storage-cleanup", "--batch", "0"], "from 1 to 100000"),
        (["storage-cleanup", "--pause-ms", "x"], "from 0 to 60000"),
        (["storage-cleanup", "--phase", "audit"], "invalid choice"),
        (["storage-cleanup", "--class", "audit"], "invalid choice"),
        (["storage-cleanup", "--lock-timeout-ms", "0"], "from 1 to 600000"),
        # rule E-66: the phases that only moved rows are gone, and with them the retention of the run
        (["storage-cleanup", "--phase", "contexts"], "invalid choice"),
        (["storage-cleanup", "--phase", "receipts"], "invalid choice"),
        (["storage-cleanup", "--phase", "samples"], "invalid choice"),
        (["storage-cleanup", "--closed-days", "5"], "unrecognized arguments"),
        (["storage-reclaim", "--lock-timeout-ms", "600001"], "from 1 to 600000"),
        # `audit` is a choice since the owner's decision of 2026-12-15 (ADR-063 addendum); its checkpoints never shrink
        (["storage-reclaim", "--table", "audit_checkpoint"], "invalid choice"),
    ],
)
def test_arguments_are_checked(argv: list[str], message: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(argv)
    assert stopped.value.code == 2
    assert message in capsys.readouterr().err


def test_the_cleanup_command_refusals(migrated_db: HubDatabase, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "environ", environ(migrated_db, AGENT_HUB_CONTEXT_CLOSED_DAYS="0"))
        assert main(["storage-cleanup"]) == cli.EXIT_CONFIG
        assert "AGENT_HUB_CONTEXT_CLOSED_DAYS" in capsys.readouterr().err
        unreachable = migrated_db.writer_url.replace(f":{migrated_db.port}/", ":1/")
        patch.setattr(os, "environ", {**environ(migrated_db), "AGENT_HUB_DATABASE": unreachable})
        patch.setattr(cli, "CONNECT_TIMEOUT_SECONDS", 0.5)
        assert main(["storage-cleanup"]) == cli.EXIT_UNAVAILABLE
        assert capsys.readouterr().err == "agent-hub: the hub database is not reachable\n"


def test_reclaim_gives_the_space_back(store: Store, migrated_db: HubDatabase) -> None:
    session = store.session()
    kept = store.checkpoint(session, size=4000)
    for _ in range(30):
        store.checkpoint(store.session(store.task(closed_days=40)), size=40_000)
    # the retention moves them out of the live tables (rule E-66: into the archives)
    rule = contexts.closed(store.now() - timedelta(days=30))
    with store.hub.pool.connection() as connection:
        found = contexts.find(connection, rule, 100)
    assert contexts.delete(store.hub.pool, rule, found).events == 30
    out = io.StringIO()
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as connection:
        assert reclaim.reclaim(connection, out) == 0
        assert reclaim.reclaim(connection, out, tables=("context_object",), full=False) == 0
    lines = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [line["table"] for line in lines] == [*reclaim.TABLES, "context_object"]
    chunks = lines[reclaim.TABLES.index("context_chunk")]
    assert chunks["after"] <= chunks["before"]
    assert lines[-1]["seconds"] >= 0
    assert store.objects() == {kept}  # the live rows stay


KEEP_SHARED_DEPENDENCIES = "LOCK TABLE pg_catalog.pg_shdepend IN ACCESS SHARE MODE"
"""Every `VACUUM FULL` takes `ROW EXCLUSIVE` on the cluster-wide catalog `pg_shdepend` (its new heap records its
owner there), and an autovacuum worker that truncates `pg_shdepend` holds `ACCESS EXCLUSIVE` on it for a while. On the
shared test server the parallel test workers create and drop roles and databases all the time, so that truncation is
frequent, and a `VACUUM FULL` waiting for it beyond a 100 ms lock timeout was reported as a busy table (`platform tests
42/60` of run 49758868584; 2 of 300 runs of the busy-table test under load). A holder of `ACCESS SHARE` on it blocks
no one's `ROW EXCLUSIVE`, but autovacuum takes its truncation lock only when it is free at once, and otherwise leaves
the truncation for later: the tables under test then wait for no other session's lock than the one the test means."""


@contextmanager
def held(migrated_db: HubDatabase, statement: str | sql.Composed) -> Iterator[None]:
    """`statement` and `KEEP_SHARED_DEPENDENCIES` in an owner's transaction that another thread keeps open for the
    block."""
    holding, release = threading.Event(), threading.Event()

    def hold() -> None:
        with migrated_db.connect(migrated_db.owner_role) as connection, connection.transaction():
            connection.execute(KEEP_SHARED_DEPENDENCIES)
            connection.execute(statement)
            holding.set()
            release.wait(20)

    thread = threading.Thread(target=hold)
    thread.start()
    try:
        assert holding.wait(20)
        yield
    finally:
        release.set()
        thread.join(20)


def test_reclaim_skips_a_busy_table(migrated_db: HubDatabase) -> None:
    with held(migrated_db, "LOCK TABLE hub.context_object IN ACCESS SHARE MODE"):
        out = io.StringIO()
        with migrated_db.connect(migrated_db.owner_role, autocommit=True) as connection:
            skipped = reclaim.reclaim(connection, out, tables=("context_object", "context_chunk"), lock_timeout_ms=100)
        lines = [json.loads(line) for line in out.getvalue().splitlines()]
        assert skipped == 1, lines
        assert lines[0] == {"table": "context_object", "skipped": "lock_timeout"}
        assert lines[1]["table"] == "context_chunk"


def test_reclaim_skips_no_table_for_the_databases_frozen_id_step(migrated_db: HubDatabase) -> None:
    """The database-wide step after a table's `VACUUM` waits for whoever holds the database's row of `pg_database`
    (an autovacuum worker updating it, here a `GRANT ON DATABASE` in an open transaction): a table that is not busy is
    vacuumed and reported, the step's lock timeout is reported on its own and skips no table (`reclaim`'s module
    docstring). Red before 2026-12-16: `context_chunk` was reported `skipped`."""
    grant = sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
        sql.Identifier(migrated_db.name), sql.Identifier(migrated_db.writer_role)
    )
    with held(migrated_db, grant):
        out = io.StringIO()
        with migrated_db.connect(migrated_db.owner_role, autocommit=True) as connection:
            skipped = reclaim.reclaim(connection, out, tables=("context_chunk",), lock_timeout_ms=100)
        lines = [json.loads(line) for line in out.getvalue().splitlines()]
        assert skipped == 0, lines
        assert [line.get("table") for line in lines] == ["context_chunk", None]
        assert "after" in lines[0]
        assert lines[1] == {"step": "database_stats", "skipped": "lock_timeout"}


def test_reclaim_reports_a_missing_table(migrated_db: HubDatabase, capsys: pytest.CaptureFixture[str]) -> None:
    """A cleaned table this hub does not have (an archive dropped by `20261214104832_drop_unneeded_archives`) is
    reported as missing and the run goes on: no skip, exit 0."""
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        owner.execute("DROP TABLE IF EXISTS hub.request_nonce_removed CASCADE")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "environ", {"AGENT_HUB_OWNER_DATABASE": migrated_db.owner_url})
        argv = ["storage-reclaim", "--plain", "--table", "request_nonce_removed", "--table", "context_object"]
        assert main(argv) == 0
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert lines[0] == {"table": "request_nonce_removed", "skipped": "missing"}
    assert lines[1]["table"] == "context_object"
    assert "after" in lines[1]


def test_the_reclaim_command(migrated_db: HubDatabase, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "environ", {})
        assert main(["storage-reclaim"]) == cli.EXIT_CONFIG
        assert "AGENT_HUB_OWNER_DATABASE" in capsys.readouterr().err
        unreachable = migrated_db.owner_url.replace(f":{migrated_db.port}/", ":1/")
        patch.setattr(os, "environ", {"AGENT_HUB_OWNER_DATABASE": unreachable})
        assert main(["storage-reclaim"]) == cli.EXIT_UNAVAILABLE
        assert capsys.readouterr().err == "agent-hub: the hub database is not reachable\n"
        patch.setattr(os, "environ", {"AGENT_HUB_OWNER_DATABASE": migrated_db.owner_url})
        assert main(["storage-reclaim", "--plain", "--table", "context_object"]) == 0
        assert json.loads(capsys.readouterr().out)["table"] == "context_object"
        holding, release = threading.Event(), threading.Event()

        def hold() -> None:
            with migrated_db.connect(migrated_db.owner_role) as connection, connection.transaction():
                connection.execute("LOCK TABLE hub.context_chunk IN ACCESS SHARE MODE")
                holding.set()
                release.wait(20)

        thread = threading.Thread(target=hold)
        thread.start()
        try:
            assert holding.wait(20)
            assert main(["storage-reclaim", "--table", "context_chunk", "--lock-timeout-ms", "100"]) == 1
        finally:
            release.set()
            thread.join(20)
