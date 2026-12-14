"""U-HUB-storage (cleanup classes, task 01a2699c): the named classes of `agent-hub storage-cleanup` against a migrated
hub with synthetic rows. Every class: the dry run counts exactly its rows and bytes and removes nothing, `--apply` of
that class removes exactly those rows and nothing else in any table the classes read, a second run finds nothing, and
the refuse-change trigger of every keep table is enabled always afterwards - also when a batch fails or does not get
its lock. The archives of the chunks, receipts, samples, rollups and nonces are dropped since 2026-12-14
(`20261214104832_drop_unneeded_archives`): no class names them, and checkpoints are no class."""

from __future__ import annotations

import io
import json
import os
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from agent_core.record.connection import parse_connection_string
from agent_hub.cli import main
from agent_hub.clock import system_clock
from agent_hub.db.migrate import OWNER_VARIABLE
from agent_hub.db.pool import open_pool
from agent_hub.storage import classes, cleanup, cli
from agent_hub.storage.counts import Pruned
from agent_hub.storage.history import KEEP_TABLES
from tests.platform.hub.conftest import HubDatabase, hub_environ
from tests.platform.hub.storage.support import DEVICE, ORG, WG, Store

Pool = ConnectionPool[psycopg.Connection[Any]]

SNAPSHOT = {
    "context_object": "id::text",
    "context_chunk": "object_id::text || ':' || chunk_index",
    "context_object_removed": "removed_seq::text",
    "request_nonce": "key_id || ':' || nonce",
    "row_history": "id::text",
    "event": "scope_id::text || ':' || scope_seq",
}
"""Every table the classes read or remove from, and the kept checkpoint and nonce tables next to them, with a key of
each row."""


@pytest.fixture
def owner_pool(migrated_db: HubDatabase) -> Iterator[Pool]:
    pool = open_pool(parse_connection_string(migrated_db.owner_url), min_size=1, max_size=2)
    try:
        yield pool
    finally:
        pool.close()


@dataclass
class Scene:
    """The synthetic rows and, per class, the keys of `SNAPSHOT` rows it must remove."""

    store: Store
    owner: psycopg.Connection[Any]
    expected: dict[str, set[tuple[str, str]]] = field(default_factory=lambda: {name: set() for name in classes.NAMES})

    def one(self, query: str, *params: Any) -> Any:
        row = self.owner.execute(query, params).fetchone()
        assert row is not None
        return row[0]

    def expect(self, name: str, table: str, key: str) -> None:
        self.expected[name].add((table, key))

    def version(
        self, source: str, key: str, row: str, old_values: dict[str, Any], at: datetime, *, op: str = "update"
    ) -> str:
        return str(
            self.one(
                "INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id, changed_at)"
                " VALUES (%s, %s, %s, %s, 'device', %s, %s) RETURNING id",
                source,
                op,
                Jsonb({key: row}),
                Jsonb(old_values),
                UUID(row),
                at,
            )
        )


def entries(*waits: tuple[str, str]) -> list[dict[str, Any]]:
    return [{"task_id": task, "kind": "work", "size": "standard", "since": since} for task, since in waits]


def capacity(total: int, used: int, free: int) -> dict[str, Any]:
    return {
        "vm_memory_budget_mib": 16384,
        "vm_memory_used_mib": used,
        "vm_slots_total": total,
        "vm_slots_free": free,
        "pool_ready": 0,
    }


def build(store: Store, owner: psycopg.Connection[Any]) -> Scene:
    """The synthetic hub of the module docstring: for every class rows it removes and rows next to them it keeps."""
    scene = Scene(store, owner)
    for part in (kept_rows, queue_history, capacity_history, events):
        part(scene)
    return scene


def kept_rows(scene: Scene) -> None:
    """Rows no class touches: live checkpoints, an archived checkpoint's metadata, a live nonce."""
    store, owner = scene.store, scene.owner
    session = store.session()
    store.checkpoint(session)
    store.checkpoint(session)
    owner.execute(
        "INSERT INTO hub.context_object_removed (id, org_id, wg_id, task_id, session_id, author_id, state, chunks,"
        " size, kind) VALUES (%s, %s, %s, %s, %s, %s, 'complete', 1, 10, 'context')",
        (uuid4(), ORG, WG, uuid4(), session, DEVICE),
    )
    owner.execute(
        "INSERT INTO hub.request_nonce (key_id, nonce, seen_at) VALUES ('platform-root', 'live', %s)", (store.now(),)
    )


def queue_history(scene: Scene) -> None:
    # history-queue-jitter (oldest first): r1, r2, r3 the same wait a few ms apart, r4 a new wait, r5 a counts change
    # with the new wait 3 ms later, r6 the newest. Kept: r6 (newest), r5 (two columns), r3 (differs from r5);
    # removed: r4 (= r5 but since), r2 and r1 (= r3 but since)
    queue = str(DEVICE)
    t0 = scene.store.now() - timedelta(hours=1)
    a0, a5, a9 = "2026-11-21T10:00:00.000Z", "2026-11-21T10:00:00.005Z", "2026-11-21T10:00:00.009Z"
    b0, b3, b4 = "2026-11-21T10:30:00.000Z", "2026-11-21T10:30:00.003Z", "2026-11-21T10:30:00.004Z"
    task_a, task_b = str(UUID(int=21)), str(UUID(int=22))
    scene.version("device_vm_queue", "device_id", queue, {"entries": entries((task_a, a0))}, t0, op="delete")
    rows: list[dict[str, Any]] = [
        {"entries": entries((task_a, a0))},
        {"entries": entries((task_a, a5))},
        {"entries": entries((task_a, a9))},
        {"entries": entries((task_b, b0))},
        {"counts": {"work": 1}, "entries": entries((task_b, b3))},
        {"entries": entries((task_b, b4))},
    ]
    ids = [
        scene.version("device_vm_queue", "device_id", queue, row, t0 + timedelta(minutes=i + 1))
        for i, row in enumerate(rows)
    ]
    for index in (0, 1, 3):
        scene.expect("history-queue-jitter", "row_history", ids[index])
    # kept: two seconds apart, an unreadable since, a counts-only version (no entries)
    other = str(UUID(int=11))
    for minute, since in ((1, "2026-11-21T11:00:00.000Z"), (2, "2026-11-21T11:00:02.000Z")):
        scene.version(
            "device_vm_queue", "device_id", other, {"entries": entries((task_a, since))}, t0 + timedelta(minutes=minute)
        )
    odd = str(UUID(int=12))
    for minute in (1, 2):
        scene.version(
            "device_vm_queue",
            "device_id",
            odd,
            {"entries": entries((task_a, "2026-02-31T00:00:00.000Z"))},
            t0 + timedelta(minutes=minute),
        )
    scene.version("device_vm_queue", "device_id", queue, {"counts": {"work": 2}}, t0 - timedelta(minutes=1))
    # a drifting run, 0.6 s a step: y2 goes (0.6 s from y3, the newest), y1 stays (1.2 s from y3, the kept successor -
    # never compared with the removed y2)
    drift = str(UUID(int=14))
    y_ids = [
        scene.version(
            "device_vm_queue",
            "device_id",
            drift,
            {"entries": entries((task_a, since))},
            t0 + timedelta(minutes=minute),
        )
        for minute, since in (
            (1, "2026-11-21T12:00:00.000Z"),
            (2, "2026-11-21T12:00:00.600Z"),
            (3, "2026-11-21T12:00:01.200Z"),
        )
    ]
    scene.expect("history-queue-jitter", "row_history", y_ids[1])


def capacity_history(scene: Scene) -> None:
    t0 = scene.store.now() - timedelta(hours=1)
    # history-capacity-measured (oldest first): c1 and c2 differ in the measured fields only, an agent version between,
    # c3 a new slot count, c4 = c3 measured otherwise but with a state change. Removed: c1 (= c2), c3 (= c4)
    device = str(DEVICE)
    c_ids = [
        scene.version("device", "id", device, {"capacity": capacity(8, 100, 3)}, t0 + timedelta(minutes=10)),
        scene.version("device", "id", device, {"agent_version": "1.0"}, t0 + timedelta(minutes=11)),
        scene.version("device", "id", device, {"capacity": capacity(8, 200, 2)}, t0 + timedelta(minutes=12)),
        scene.version("device", "id", device, {"capacity": capacity(10, 200, 2)}, t0 + timedelta(minutes=13)),
        scene.version(
            "device", "id", device, {"capacity": capacity(10, 400, 1), "state": "active"}, t0 + timedelta(minutes=14)
        ),
    ]
    for index in (0, 3):
        scene.expect("history-capacity-measured", "row_history", c_ids[index])
    # kept: a delete version and a version of another device that changed the budget
    scene.version("device", "id", device, {"capacity": capacity(8, 100, 3)}, t0, op="delete")
    second = str(UUID(int=13))
    scene.version("device", "id", second, {"capacity": capacity(8, 100, 3)}, t0 + timedelta(minutes=1))
    scene.version(
        "device",
        "id",
        second,
        {"capacity": {**capacity(8, 100, 3), "vm_memory_budget_mib": 1}},
        t0 + timedelta(minutes=2),
    )


def events(scene: Scene) -> None:
    # browser-pictures and terminal: the stored events of each kind; the conversation stays
    store = scene.store
    session = store.session()
    for _ in range(2):
        seq = store.event(session)
        scene.expect("terminal", "event", f"{WG}:{seq}")
    for _ in range(3):
        seq = store.event(session, "browser.action", size=500)
        scene.expect("browser-pictures", "event", f"{WG}:{seq}")
    store.event(session, "session.output")


def snapshot(owner: psycopg.Connection[Any]) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for table, key in SNAPSHOT.items():
        found |= {(table, str(row[0])) for row in owner.execute(f"SELECT {key} FROM hub.{table}").fetchall()}
    return found


def column_bytes(owner: psycopg.Connection[Any], table: str, keys: set[str]) -> int:
    """The stored bytes of the rows of `table` with these `SNAPSHOT` keys, column by column (independent of
    `classes.size_of`)."""
    columns = [
        str(row[0])
        for row in owner.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = 'hub' AND table_name = %s",
            (table,),
        ).fetchall()
    ]
    total = " + ".join(f'COALESCE(pg_column_size("{column}"), 0)' for column in columns)
    row = owner.execute(
        f"SELECT COALESCE(sum({total}), 0) FROM hub.{table} WHERE ({SNAPSHOT[table]}) = ANY(%s)", (list(keys),)
    ).fetchone()
    assert row is not None
    return int(row[0])


def triggers_always(owner: psycopg.Connection[Any]) -> dict[str, str]:
    return {table: classes.trigger_state(owner, table, classes.guard(table)) for table in KEEP_TABLES}


def run_of(pool: Pool, store: Store, out: io.StringIO, **settings: Any) -> cleanup.Run:
    return cleanup.Run(pool, store.now(), cleanup.Settings(**{"batch": 2, "pause_ms": 0, **settings}), out)


def records(out: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in out.getvalue().splitlines()]


ALWAYS = dict.fromkeys(KEEP_TABLES, classes.ALWAYS)
EVENT_CLASSES = {"terminal", "browser-pictures"}


def test_no_class_names_a_dropped_archive() -> None:
    """The owner's decision of 2026-12-14 dropped the archives of the chunks, receipts, samples, rollups and nonces;
    every class works on a table that exists (`row_history` or `event`)."""
    assert {item.table for item in classes.CLASSES} == {"row_history", "event"}
    assert classes.NAMES == ("history-queue-jitter", "history-capacity-measured", "browser-pictures", "terminal")


@pytest.mark.parametrize("name", classes.NAMES)
def test_each_class_counts_and_removes_exactly_its_rows(
    name: str, store: Store, migrated_db: HubDatabase, owner_pool: Pool
) -> None:
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        scene = build(store, owner)
        before = snapshot(owner)
        wanted = scene.expected[name]
        assert wanted
        assert wanted <= before
        tables = {table for table, _key in wanted}
        assert len(tables) == 1
        table = tables.pop()
        wanted_bytes = column_bytes(owner, table, {key for _table, key in wanted})

        # the dry run, as the writer: exact rows and bytes of every class, nothing removed
        out = io.StringIO()
        found = cleanup.dry_run(run_of(store.hub.pool, store, out))
        assert snapshot(owner) == before
        assert {key: value.events for key, value in found.items()} == {
            key: len(value) for key, value in scene.expected.items()
        }
        lines = records(out)
        assert list(lines[0]) == ["before"]
        line = next(item for item in lines[1:] if item["class"] == name)
        assert line == {
            "class": name,
            "table": table,
            "rows": len(wanted),
            "bytes": wanted_bytes,
            "reason": classes.BY_NAME[name].reason,
        }
        assert line["bytes"] > 0

        # apply, as the owner: exactly the class's rows go
        out = io.StringIO()
        done, skipped = cleanup.apply(run_of(owner_pool, store, out), (name,))
        assert skipped == 0
        assert done[name].events == len(wanted)
        if name not in EVENT_CLASSES:
            assert done[name].bytes == wanted_bytes
        assert before - snapshot(owner) == wanted
        assert snapshot(owner) <= before
        lines = records(out)
        assert [list(lines[0]), list(lines[-1])] == [["before"], ["after"]]
        assert (lines[1]["class"], lines[1]["removed"]) == (name, len(wanted))
        assert triggers_always(owner) == ALWAYS

        # idempotent: nothing left for the class, a second apply removes nothing
        assert cleanup.dry_run(run_of(store.hub.pool, store, io.StringIO()), (name,)) == {name: Pruned()}
        again, _ = cleanup.apply(run_of(owner_pool, store, io.StringIO()), (name,))
        assert again == {name: Pruned()}
        assert before - snapshot(owner) == wanted
        assert triggers_always(owner) == ALWAYS


def test_apply_removes_only_the_named_classes_in_batches(
    store: Store, migrated_db: HubDatabase, owner_pool: Pool
) -> None:
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        scene = build(store, owner)
        before = snapshot(owner)
        pauses: list[float] = []
        run = cleanup.Run(
            owner_pool, store.now(), cleanup.Settings(batch=1, pause_ms=7), io.StringIO(), sleep=pauses.append
        )
        names = ("history-queue-jitter", "history-capacity-measured")
        done, skipped = cleanup.apply(run, names)
        assert (set(done), skipped) == (set(names), 0)
        assert before - snapshot(owner) == scene.expected[names[0]] | scene.expected[names[1]]
        # one batch per version: 4 and 2, a pause between batches of a class
        assert [run.sizes[name] for name in names] == [[1, 1, 1, 1], [1, 1]]
        assert [len(run.timings[name]) for name in names] == [4, 2]
        assert pauses == [0.007] * 4
        with pytest.raises(ValueError, match="at least one"):
            cleanup.apply(run, ())


@pytest.mark.parametrize(("batch", "sizes"), [(3, [3, 3, 3, 1]), (4, [4, 4, 2]), (25, [10])])
def test_a_history_class_deletes_at_most_batch_rows_a_batch(
    batch: int, sizes: list[int], store: Store, migrated_db: HubDatabase, owner_pool: Pool
) -> None:
    """The cap of the batch classes: `--batch` rows a batch at most, the lock of `row_history` held per batch only."""
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        scene = Scene(store, owner)
        device, t0 = str(UUID(int=30)), store.now() - timedelta(hours=1)
        for minute in range(11):  # 11 versions within 1 s of each other: the newest stays, 10 go
            since = f"2026-11-21T09:00:00.{minute * 10:03d}Z"
            scene.version(
                "device_vm_queue", "device_id", device, {"entries": entries(("t", since))}, t0 + timedelta(minutes=minute)
            )
        run = run_of(owner_pool, store, io.StringIO(), batch=batch)
        done, _skipped = cleanup.apply(run, ("history-queue-jitter",))
        assert done["history-queue-jitter"].events == 10
        assert run.sizes["history-queue-jitter"] == sizes
        assert triggers_always(owner) == ALWAYS


@pytest.mark.parametrize("name", ["history-queue-jitter", "history-capacity-measured"])
def test_a_failing_batch_restores_the_trigger_and_keeps_the_rows(
    name: str, store: Store, migrated_db: HubDatabase, owner_pool: Pool
) -> None:
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        build(store, owner)
        before = snapshot(owner)

        def fail(_name: str) -> None:
            raise RuntimeError("batch failed")

        run = run_of(owner_pool, store, io.StringIO())
        run.fault = fail
        with pytest.raises(RuntimeError, match="batch failed"):
            cleanup.apply(run, (name,))
        assert snapshot(owner) == before
        assert triggers_always(owner) == ALWAYS


def test_a_trigger_left_disabled_is_enabled_again_and_stops_the_run(
    store: Store, migrated_db: HubDatabase, owner_pool: Pool
) -> None:
    """The check after a batch: a trigger that is not enabled always (here: enabled only for the origin role, which a
    `session_replication_role = replica` would skip) is enabled always again and the run stops."""
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        build(store, owner)
        for table in KEEP_TABLES:
            owner.execute(f"ALTER TABLE hub.{table} ENABLE TRIGGER {classes.guard(table)}")
            assert classes.trigger_state(owner, table, classes.guard(table)) == "O"
            with owner_pool.connection() as connection, pytest.raises(classes.TriggerNotRestored, match=table):
                classes.restore(connection, table)
        assert triggers_always(owner) == ALWAYS
        # and a batch whose own enabling is not ENABLE ALWAYS is caught the same way
        with owner_pool.connection() as connection:
            weak = classes.Batches(batch=10)
            original = classes.ENABLE
            try:
                classes.ENABLE = "ALTER TABLE {} ENABLE TRIGGER {}"
                with pytest.raises(classes.TriggerNotRestored):
                    classes.delete_batch(
                        connection,
                        "row_history",
                        sql.SQL("DELETE FROM hub.row_history WHERE false RETURNING id"),
                        {},
                        batches=weak,
                        name="history-queue-jitter",
                    )
            finally:
                classes.ENABLE = original
        assert triggers_always(owner) == ALWAYS


def test_a_busy_history_is_skipped(store: Store, migrated_db: HubDatabase, owner_pool: Pool) -> None:
    holding, release = threading.Event(), threading.Event()

    def hold() -> None:
        with migrated_db.connect(migrated_db.owner_role) as connection, connection.transaction():
            connection.execute("LOCK TABLE hub.row_history IN ROW EXCLUSIVE MODE")
            holding.set()
            release.wait(20)

    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        scene = build(store, owner)
        before = snapshot(owner)
        thread = threading.Thread(target=hold)
        thread.start()
        try:
            assert holding.wait(20)
            out = io.StringIO()
            done, skipped = cleanup.apply(
                run_of(owner_pool, store, out, lock_timeout_ms=100), ("history-queue-jitter", "terminal")
            )
        finally:
            release.set()
            thread.join(20)
        assert skipped == 1
        assert set(done) == {"terminal"}
        assert {"class": "history-queue-jitter", "table": "row_history", "skipped": "lock_timeout"} in records(out)
        assert before - snapshot(owner) == scene.expected["terminal"]
        assert triggers_always(owner) == ALWAYS


def test_measure_prints_the_figures(store: Store, migrated_db: HubDatabase, capsys: pytest.CaptureFixture[str]) -> None:
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        build(store, owner)
        chunks = int(owner.execute("SELECT count(*) FROM hub.context_chunk").fetchone()[0])  # type: ignore[index]
    cli.CLOCK[0] = store.hub.clock
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(os, "environ", hub_environ(migrated_db))
            assert main(["storage-cleanup", "--measure"]) == 0
    finally:
        cli.CLOCK[0] = system_clock
    lines = {line["measure"]: line for line in map(json.loads, capsys.readouterr().out.splitlines())}
    assert list(lines) == ["tables", "chunks", "growth", "history", "events", "audit", "indexes"]
    by_table = {item["table"]: item for item in lines["tables"]["tables"]}
    assert set(by_table["context_chunk"]) == {"table", "heap", "toast", "indexes", "total", "rows"}
    assert by_table["context_chunk"]["total"] >= by_table["context_chunk"]["heap"]
    assert set(lines["chunks"]["chunks"]) == {"context_chunk"}
    assert lines["chunks"]["chunks"]["context_chunk"]["rows"] == chunks > 0
    assert lines["chunks"]["chunks"]["context_chunk"]["live_bytes"] > 0
    assert set(lines["growth"]["growth"]) == set(KEEP_TABLES)
    assert sum(rows for _day, rows, _bytes in lines["growth"]["growth"]["context_object_removed"]) == 1
    assert {table for _day, table, _rows, _bytes in lines["history"]["history"]} >= {"device", "device_vm_queue"}
    assert lines["events"]["events"]["browser.action"] == [3, 1500]
    assert any(item["index"] == "context_object_removed_export" for item in lines["indexes"]["indexes"])


def test_the_cleanup_command_dry_run_apply_and_refusals(
    store: Store, migrated_db: HubDatabase, capsys: pytest.CaptureFixture[str]
) -> None:
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        scene = build(store, owner)
        before = snapshot(owner)
        cli.CLOCK[0] = store.hub.clock
        try:
            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(os, "environ", hub_environ(migrated_db))
                assert main(["storage-cleanup", "--pause-ms", "0"]) == 0
                lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
                assert [line.get("class") for line in lines] == [None, *classes.NAMES]
                assert snapshot(owner) == before
                # --apply needs a class, the owner's connection string and no --measure
                assert main(["storage-cleanup", "--apply"]) == cli.EXIT_CONFIG
                assert "--class" in capsys.readouterr().err
                assert main(["storage-cleanup", "--apply", "--class", "terminal"]) == cli.EXIT_CONFIG
                assert OWNER_VARIABLE in capsys.readouterr().err
                patch.setattr(os, "environ", {OWNER_VARIABLE: migrated_db.owner_url})
                assert main(["storage-cleanup", "--apply", "--measure", "--class", "terminal"]) == cli.EXIT_CONFIG
                capsys.readouterr()
                argv = [
                    "storage-cleanup",
                    "--apply",
                    "--class",
                    "history-capacity-measured",
                    "--phase",
                    "terminal",
                    "--pause-ms",
                    "0",
                ]
                assert main(argv) == 0
        finally:
            cli.CLOCK[0] = system_clock
        lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        assert [line.get("class") for line in lines] == [None, "history-capacity-measured", "terminal", None]
        assert before - snapshot(owner) == scene.expected["history-capacity-measured"] | scene.expected["terminal"]
        assert triggers_always(owner) == ALWAYS
