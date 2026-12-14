"""U-HUB-storage (cleanup classes, task 01a2699c): the named classes of `agent-hub storage-cleanup` against a migrated
hub with synthetic rows. Every class: the dry run counts exactly its rows and bytes and removes nothing, `--apply` of
that class removes exactly those rows and nothing else in any table the classes read, a second run finds nothing, and
the refuse-change trigger of the table is enabled always afterwards - also when a batch fails or does not get its
lock."""

from __future__ import annotations

import hashlib
import io
import json
import os
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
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
from tests.platform.hub.conftest import HubDatabase, hub_environ, uuid7
from tests.platform.hub.storage.support import DEVICE, ORG, WG, Store

Pool = ConnectionPool[psycopg.Connection[Any]]

SNAPSHOT = {
    "context_object": "id::text",
    "context_chunk": "object_id::text || ':' || chunk_index",
    "context_object_removed": "removed_seq::text",
    "context_chunk_removed": "removed_seq::text",
    "request_nonce": "key_id || ':' || nonce",
    "request_nonce_removed": "removed_seq::text",
    "outbox_receipt_removed": "removed_seq::text",
    "metric_sample_removed": "removed_seq::text",
    "metric_rollup": "entity_id || ':' || ts::text",
    "metric_rollup_removed": "removed_seq::text",
    "row_history": "id::text",
    "event": "scope_id::text || ':' || scope_seq",
}
"""Every table the classes read or remove from, with a key of each row."""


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

    # --- context archives -------------------------------------------------------------------------------------------

    def archived_object(
        self,
        object_id: UUID,
        session: UUID | None,
        *,
        state: str = "complete",
        kind: str = "context",
        task: UUID | None = None,
        conversation: UUID | None = None,
    ) -> None:
        """An archived object; `conversation` only on a schema with the column of #1129 (`with_conversations`)."""
        columns = "id, org_id, wg_id, task_id, session_id, author_id, state, chunks, size, kind"
        values: tuple[Any, ...] = (object_id, ORG, WG, task or uuid4(), session, DEVICE, state, kind)
        if conversation is not None:
            columns += ", conversation_id"
            values = (*values, conversation)
        marks = ", ".join(["%s"] * 6 + ["%s", "1", "10", "%s"] + (["%s"] if conversation is not None else []))
        self.owner.execute(f"INSERT INTO hub.context_object_removed ({columns}) VALUES ({marks})", values)

    def live_checkpoint(self, object_id: UUID, session: UUID, conversation: UUID | None) -> None:
        """A live complete checkpoint with this ID (a UUIDv7 of any time) and one chunk."""
        task = self.store.rows("SELECT task_id FROM hub.session WHERE id = %s", session)[0][0]
        self.owner.execute(
            "INSERT INTO hub.context_object (id, org_id, wg_id, task_id, session_id, author_id, state, chunks, size,"
            " epoch, digest, manifest_text, sig, created_at, updated_at, completed_at, kind, conversation_id)"
            " VALUES (%s, %s, %s, %s, %s, %s, 'complete', 1, 5, 1, 'digest', '{}', %s, now(), now(), now(), 'context',"
            " %s)",
            (object_id, ORG, WG, task, session, DEVICE, bytes(64), conversation),
        )
        self.owner.execute(
            "INSERT INTO hub.context_chunk (object_id, chunk_index, ct, sha256) VALUES (%s, 0, %s, %s)",
            (object_id, b"live!", hashlib.sha256(b"live!").digest()),
        )

    def archived_chunk(self, object_id: UUID, index: int = 0, content: bytes = b"chunk", *, name: str = "") -> int:
        seq = int(
            self.one(
                "INSERT INTO hub.context_chunk_removed (object_id, chunk_index, ct, sha256) VALUES (%s, %s, %s, %s)"
                " RETURNING removed_seq",
                object_id,
                index,
                content * 50,
                hashlib.sha256(content).digest(),
            )
        )
        if name:
            self.expect(name, "context_chunk_removed", str(seq))
        return seq

    # --- row_history ------------------------------------------------------------------------------------------------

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
    for part in (checkpoints, uploads, nonces_and_receipts, samples, queue_history, capacity_history, events):
        part(scene)
    return scene


AFTER = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
"""A time after `classes.NO_WORKSPACE_SINCE`: checkpoints sealed without a workspace."""
BEFORE = datetime(2026, 12, 11, 23, 59, tzinfo=UTC)
CONVERSATION, OTHER_CONVERSATION = UUID(int=101), UUID(int=102)


def with_conversations(owner: psycopg.Connection[Any]) -> None:
    """The columns of pull request #1129 (`20261214102521_superseded_chunks_kept_out`), on a schema without them."""
    for table in ("context_object", "context_object_removed"):
        owner.execute(f"ALTER TABLE hub.{table} ADD COLUMN IF NOT EXISTS conversation_id uuid NULL")


def checkpoints(scene: Scene) -> None:
    store, now = scene.store, scene.store.now()
    with_conversations(scene.owner)
    # checkpoint-superseded: A and C archived, B live and newer, all of task T1, session S1 and one conversation, made
    # after 2026-12-12 -> the chunks of A and C go
    s1 = store.session()
    t1 = store.rows("SELECT task_id FROM hub.session WHERE id = %s", s1)[0][0]
    a, c, b = (uuid7(AFTER + timedelta(seconds=n)) for n in (0, 10, 20))
    for found in (a, c):
        scene.archived_object(found, s1, task=t1, conversation=CONVERSATION)
    scene.archived_chunk(a, 0, name="checkpoint-superseded")
    scene.archived_chunk(a, 1, b"other", name="checkpoint-superseded")
    scene.archived_chunk(c, 0, name="checkpoint-superseded")
    scene.live_checkpoint(b, s1, CONVERSATION)
    # kept although B is newer: another conversation (after /clear or a resume under a new ID), sealed before
    # 2026-12-12 (it holds a workspace), no conversation known, the same conversation in another session, another task
    kept: list[tuple[datetime, UUID, UUID, UUID | None]] = [
        (AFTER + timedelta(seconds=1), s1, t1, OTHER_CONVERSATION),  # another conversation
        (BEFORE, s1, t1, CONVERSATION),  # sealed before 2026-12-12
        (AFTER + timedelta(seconds=2), s1, t1, None),  # no conversation known
        (AFTER + timedelta(seconds=3), store.session(), t1, CONVERSATION),  # the same conversation in another session
        (AFTER + timedelta(seconds=4), s1, uuid4(), CONVERSATION),  # another task
    ]
    for moment, session, task, conversation in kept:
        found = uuid7(moment)
        scene.archived_object(found, session, task=task, conversation=conversation)
        scene.archived_chunk(found)
    # kept: the newest archived checkpoint of S2, an older log of S2, a checkpoint whose newer one only uploads, one
    # whose newer complete checkpoint is another session's, and one whose newer complete checkpoint is still live under
    # the same ID as an archived copy
    s2, s3, s4, s5 = (UUID(int=index) for index in range(2, 6))
    d, e = uuid7(AFTER - timedelta(seconds=20)), uuid7(AFTER - timedelta(seconds=30))
    t2 = uuid4()
    scene.archived_object(d, s2, task=t2, conversation=CONVERSATION)
    scene.archived_object(e, s2, kind="log", task=t2, conversation=CONVERSATION)
    scene.archived_chunk(d)
    scene.archived_chunk(e)
    g, h = uuid7(AFTER - timedelta(seconds=40)), uuid7(AFTER - timedelta(seconds=35))
    t3 = uuid4()
    scene.archived_object(g, s3, task=t3, conversation=CONVERSATION)
    scene.archived_object(h, s3, state="uploading", task=t3, conversation=CONVERSATION)
    scene.archived_chunk(g)
    j, k = uuid7(AFTER - timedelta(seconds=50)), uuid7(AFTER - timedelta(seconds=45))
    t4 = uuid4()
    scene.archived_object(j, s4, task=t4, conversation=CONVERSATION)
    scene.archived_object(k, s5, task=t4, conversation=CONVERSATION)
    scene.archived_chunk(j)
    scene.archived_chunk(k)
    # kept: an archived copy of a checkpoint that is live again (a newer live one of its session exists)
    s6 = store.session()
    again, newest = uuid7(AFTER - timedelta(seconds=58)), uuid7(AFTER - timedelta(seconds=57))
    scene.live_checkpoint(again, s6, CONVERSATION)
    scene.live_checkpoint(newest, s6, CONVERSATION)
    t6 = store.rows("SELECT task_id FROM hub.session WHERE id = %s", s6)[0][0]
    scene.archived_object(again, s6, task=t6, conversation=CONVERSATION)
    scene.archived_chunk(again)

    # checkpoint-duplicate: object X (newest complete of its session): index 0 twice, index 2 three times (same bytes)
    # -> 1 + 2 go; index 1 twice with other bytes stays
    x = uuid7(now - timedelta(seconds=60))
    scene.archived_object(x, UUID(int=6))
    scene.archived_chunk(x, 0, b"x0")
    scene.archived_chunk(x, 0, b"x0", name="checkpoint-duplicate")
    scene.archived_chunk(x, 1, b"x1")
    scene.archived_chunk(x, 1, b"x1-other")
    scene.archived_chunk(x, 2, b"x2")
    scene.archived_chunk(x, 2, b"x2", name="checkpoint-duplicate")
    scene.archived_chunk(x, 2, b"x2", name="checkpoint-duplicate")


def uploads(scene: Scene) -> None:
    store, now = scene.store, scene.store.now()
    # checkpoint-expired-upload: U archived only as uploading -> its chunks go; V archived as uploading and later as
    # complete, W archived as uploading but live again: kept
    u, v = uuid7(now - timedelta(seconds=70)), uuid7(now - timedelta(seconds=65))
    scene.archived_object(u, UUID(int=7), state="uploading")
    scene.archived_chunk(u, 0, name="checkpoint-expired-upload")
    scene.archived_chunk(u, 1, b"u1", name="checkpoint-expired-upload")
    scene.archived_object(v, UUID(int=8), state="uploading")
    scene.archived_object(v, UUID(int=8))
    scene.archived_chunk(v)
    live = store.checkpoint(store.session(), state="uploading")
    scene.archived_object(live, UUID(int=9), state="uploading")
    scene.archived_chunk(live)


def nonces_and_receipts(scene: Scene) -> None:
    owner, now = scene.owner, scene.store.now()
    # nonce-archive: every archived nonce; the live one stays
    for index in range(3):
        seq = scene.one(
            "INSERT INTO hub.request_nonce_removed (key_id, nonce, seen_at, owner_kind) VALUES ('platform-root', %s,"
            " %s, 'hub') RETURNING removed_seq",
            f"n{index}",
            now,
        )
        scene.expect("nonce-archive", "request_nonce_removed", str(seq))
    owner.execute("INSERT INTO hub.request_nonce (key_id, nonce, seen_at) VALUES ('platform-root', 'live', %s)", (now,))

    # receipt-archive: every archived receipt but dfx_key_state
    for index, kind in enumerate(("usage", "usage", "metrics", "dfx_key_state")):
        seq = scene.one(
            "INSERT INTO hub.outbox_receipt_removed (device_id, origin_seq, item_kind, item_sha256, status,"
            " received_at) VALUES (%s, %s, %s, %s, 'ok', %s) RETURNING removed_seq",
            DEVICE,
            index,
            kind,
            bytes(32),
            now,
        )
        if kind != "dfx_key_state":
            scene.expect("receipt-archive", "outbox_receipt_removed", str(seq))


def samples(scene: Scene) -> None:
    owner, now = scene.owner, scene.store.now()
    # sample-archive: a bucket with a live rollup, one with an archived rollup; kept: no rollup, arrived late, a work
    # VM sample that does not count, a sample of another entity in a bucket with a rollup of the first
    bucket = datetime.fromtimestamp(int((now - timedelta(days=2)).timestamp()) // 300 * 300, now.tzinfo)
    entity = str(DEVICE)
    owner.execute(
        "INSERT INTO hub.metric_rollup (entity_kind, entity_id, ts, device_id, samples, reachable, state)"
        " VALUES ('device', %s, %s, %s, 1, true, 'running')",
        (entity, bucket, DEVICE),
    )
    owner.execute(
        "INSERT INTO hub.metric_rollup_removed (entity_kind, entity_id, ts, device_id, samples)"
        " VALUES ('device', %s, %s, %s, 1), ('workvm', 'wvm-1', %s, %s, 1)",
        (entity, bucket + timedelta(minutes=5), DEVICE, bucket, DEVICE),
    )

    def sample(kind: str, entity_id: str, ts: datetime, received: datetime, state: str | None = None) -> int:
        return int(
            scene.one(
                "INSERT INTO hub.metric_sample_removed (entity_kind, entity_id, ts, device_id, received_at, state)"
                " VALUES (%s, %s, %s, %s, %s, %s) RETURNING removed_seq",
                kind,
                entity_id,
                ts,
                DEVICE,
                received,
                state,
            )
        )

    for ts in (bucket + timedelta(seconds=15), bucket + timedelta(minutes=5, seconds=30)):
        scene.expect("sample-archive", "metric_sample_removed", str(sample("device", entity, ts, ts)))
    sample("device", entity, bucket + timedelta(minutes=11), bucket + timedelta(minutes=11))
    sample("device", entity, bucket + timedelta(seconds=30), bucket + timedelta(hours=7))
    sample("workvm", "wvm-1", bucket + timedelta(seconds=45), bucket + timedelta(seconds=45), "stopped")
    sample("device", str(UUID(int=10)), bucket + timedelta(seconds=15), bucket + timedelta(seconds=15))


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
            "bytes": wanted_bytes if name not in {"terminal", "browser-pictures"} else line["bytes"],
            "reason": classes.BY_NAME[name].reason,
        }
        assert line["bytes"] > 0

        # apply, as the owner: exactly the class's rows go
        out = io.StringIO()
        done, skipped = cleanup.apply(run_of(owner_pool, store, out), (name,))
        assert skipped == 0
        assert done[name].events == len(wanted)
        if name not in {"terminal", "browser-pictures"}:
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
        names = ("receipt-archive", "history-queue-jitter")
        done, skipped = cleanup.apply(run, names)
        assert (set(done), skipped) == (set(names), 0)
        assert before - snapshot(owner) == scene.expected["receipt-archive"] | scene.expected["history-queue-jitter"]
        # one batch per row: 3 receipts (a fourth search finds none and ends it) and 4 versions, a pause between full
        # batches
        assert [len(run.timings[name]) for name in names] == [3, 4]
        assert pauses == [0.007] * 6
        with pytest.raises(ValueError, match="at least one"):
            cleanup.apply(run, ())


def test_superseded_finds_nothing_without_the_conversation_column(
    store: Store, migrated_db: HubDatabase, owner_pool: Pool
) -> None:
    """Before pull request #1129 (or with its migration taken back) the archive names no conversation: the class finds
    nothing, says why, and an apply removes nothing - whatever order the pull requests are merged in."""
    name = "checkpoint-superseded"
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        for table in ("context_object", "context_object_removed"):
            owner.execute(f"ALTER TABLE hub.{table} DROP COLUMN IF EXISTS conversation_id CASCADE")
        scene = Scene(store, owner)
        session = store.session()
        task = store.rows("SELECT task_id FROM hub.session WHERE id = %s", session)[0][0]
        older, newer = uuid7(AFTER), uuid7(AFTER + timedelta(seconds=10))
        for found in (older, newer):
            scene.archived_object(found, session, task=task)
        scene.archived_chunk(older)
        before = snapshot(owner)
        out = io.StringIO()
        assert cleanup.dry_run(run_of(store.hub.pool, store, out), (name,)) == {name: Pruned()}
        line = records(out)[1]
        assert line["rows"] == 0
        assert "hub.context_object.conversation_id" in line["blocked"]
        assert "#1129" in line["blocked"]
        out = io.StringIO()
        assert cleanup.apply(run_of(owner_pool, store, out), (name,)) == ({name: Pruned()}, 0)
        assert records(out)[1]["blocked"] == line["blocked"]
        assert snapshot(owner) == before
        assert triggers_always(owner) == ALWAYS


@pytest.mark.parametrize("name", ["checkpoint-duplicate", "checkpoint-expired-upload"])
def test_a_chunk_class_deletes_at_most_its_cap_per_batch(
    name: str, store: Store, migrated_db: HubDatabase, owner_pool: Pool
) -> None:
    """`--batch` above `CHUNK_BATCH` still deletes at most `CHUNK_BATCH` chunk rows a batch (each up to 2 MB)."""
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        scene = Scene(store, owner)
        found = uuid7(AFTER)
        if name == "checkpoint-duplicate":
            scene.archived_object(found, UUID(int=50))
            scene.archived_chunk(found, 0, b"same")
        else:
            scene.archived_object(found, UUID(int=50), state="uploading")
        for _ in range(45):
            scene.archived_chunk(found, 0, b"same")
        run = run_of(owner_pool, store, io.StringIO(), batch=1000)
        done, _skipped = cleanup.apply(run, (name,))
        assert done[name].events == 45  # the duplicates (the first copy stays), or every chunk of the upload
        assert run.sizes[name] == [classes.CHUNK_BATCH, classes.CHUNK_BATCH, 5]
        assert triggers_always(owner) == ALWAYS


@pytest.mark.parametrize("name", ["nonce-archive", "checkpoint-duplicate", "history-capacity-measured"])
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
        for table in ("request_nonce_removed", "row_history"):
            owner.execute(f"ALTER TABLE hub.{table} ENABLE TRIGGER {classes.guard(table)}")
            assert classes.trigger_state(owner, table, classes.guard(table)) == "O"
            with owner_pool.connection() as connection, pytest.raises(classes.TriggerNotRestored, match=table):
                classes.restore(connection, table)
        assert triggers_always(owner) == ALWAYS
        # and a batch whose own enabling is not ENABLE ALWAYS is caught the same way
        with owner_pool.connection() as connection:
            weak = classes.Batches(batch=10)
            weak.fault = lambda _name: None
            original = classes.ENABLE
            try:
                classes.ENABLE = "ALTER TABLE {} ENABLE TRIGGER {}"
                with pytest.raises(classes.TriggerNotRestored):
                    classes.delete_batch(
                        connection,
                        "request_nonce_removed",
                        sql.SQL("DELETE FROM hub.request_nonce_removed WHERE false RETURNING removed_seq"),
                        {},
                        batches=weak,
                        name="nonce-archive",
                    )
            finally:
                classes.ENABLE = original
        assert triggers_always(owner) == ALWAYS


def test_a_busy_archive_is_skipped(store: Store, migrated_db: HubDatabase, owner_pool: Pool) -> None:
    holding, release = threading.Event(), threading.Event()

    def hold() -> None:
        with migrated_db.connect(migrated_db.owner_role) as connection, connection.transaction():
            connection.execute("LOCK TABLE hub.request_nonce_removed IN ROW EXCLUSIVE MODE")
            holding.set()
            release.wait(20)

    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        build(store, owner)
        before = snapshot(owner)
        thread = threading.Thread(target=hold)
        thread.start()
        try:
            assert holding.wait(20)
            out = io.StringIO()
            done, skipped = cleanup.apply(
                run_of(owner_pool, store, out, lock_timeout_ms=100), ("nonce-archive", "receipt-archive")
            )
        finally:
            release.set()
            thread.join(20)
        assert skipped == 1
        assert set(done) == {"receipt-archive"}
        assert {"class": "nonce-archive", "table": "request_nonce_removed", "skipped": "lock_timeout"} in records(out)
        removed = before - snapshot(owner)
        assert {table for table, _key in removed} == {"outbox_receipt_removed"}
        assert triggers_always(owner) == ALWAYS


def test_measure_prints_the_figures(store: Store, migrated_db: HubDatabase, capsys: pytest.CaptureFixture[str]) -> None:
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        build(store, owner)
        chunks = int(owner.execute("SELECT count(*) FROM hub.context_chunk_removed").fetchone()[0])  # type: ignore[index]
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
    assert set(by_table["context_chunk_removed"]) == {"table", "heap", "toast", "indexes", "total", "rows"}
    assert by_table["context_chunk_removed"]["total"] >= by_table["context_chunk_removed"]["heap"]
    assert lines["chunks"]["chunks"]["context_chunk_removed"]["rows"] == chunks
    assert lines["chunks"]["chunks"]["context_chunk_removed"]["live_bytes"] > 0
    assert set(lines["growth"]["growth"]) == set(KEEP_TABLES)
    assert sum(rows for _day, rows, _bytes in lines["growth"]["growth"]["context_chunk_removed"]) >= chunks
    assert {table for _day, table, _rows, _bytes in lines["history"]["history"]} >= {"device", "device_vm_queue"}
    assert lines["events"]["events"]["browser.action"] == [3, 1500]
    assert any(item["index"] == "context_chunk_removed_export" for item in lines["indexes"]["indexes"])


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
                assert main(["storage-cleanup", "--apply", "--class", "nonce-archive"]) == cli.EXIT_CONFIG
                assert OWNER_VARIABLE in capsys.readouterr().err
                patch.setattr(os, "environ", {OWNER_VARIABLE: migrated_db.owner_url})
                assert main(["storage-cleanup", "--apply", "--measure", "--class", "terminal"]) == cli.EXIT_CONFIG
                capsys.readouterr()
                argv = [
                    "storage-cleanup",
                    "--apply",
                    "--class",
                    "nonce-archive",
                    "--phase",
                    "terminal",
                    "--pause-ms",
                    "0",
                ]
                assert main(argv) == 0
        finally:
            cli.CLOCK[0] = system_clock
        lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        assert [line.get("class") for line in lines] == [None, "nonce-archive", "terminal", None]
        assert before - snapshot(owner) == scene.expected["nonce-archive"] | scene.expected["terminal"]
        assert triggers_always(owner) == ALWAYS
