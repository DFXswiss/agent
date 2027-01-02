"""U-HUB-storage (cleanup classes, task 01a2699c): the named classes of `agent-hub storage-cleanup` against a migrated
hub with synthetic rows. Every class: the dry run counts exactly its rows and bytes and removes nothing, `--apply` of
that class removes exactly those rows and nothing else in any table the classes read, a second run finds nothing, and
the refuse-change trigger of every keep table is enabled always afterwards - also when a batch fails or does not get
its lock.

The archive classes follow the owner's decision of 2026-12-14 (delete superseded checkpoint chunks of the same session,
receipts, nonces, samples with a rollup; keep the last checkpoint of each session, attachments, rollups, samples without
a rollup for 90 days). The migrated test hub has the archives (`20261214151831_restore_archives`, pull request #1182);
`with_archives` creates one from `20261210092541_removed_archives` only where a test dropped it. Without them every
archive class finds nothing and says why. A sample counts as taken into its rollup only up to the rollup's
`received_through` (migration `20261214164822_narrow_archives`); a rollup without it counts as not known."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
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
from agent_hub.monitoring.rollup import bucket_start, roll_up
from agent_hub.storage import classes, cleanup, cli
from agent_hub.storage.counts import Pruned
from agent_hub.storage.history import KEEP_TABLES
from tests.platform.hub.conftest import HubDatabase, hub_environ, uuid7
from tests.platform.hub.monitoring.support import insert_sample
from tests.platform.hub.storage.support import DEVICE, ORG, WG, Store

Pool = ConnectionPool[psycopg.Connection[Any]]

ARCHIVES = (
    "context_chunk_removed",
    "outbox_receipt_removed",
    "request_nonce_removed",
    "metric_sample_removed",
    "metric_rollup_removed",
)
"""The archives the classes read (the rollups' archive only as a rollup that exists)."""
MIGRATION = (
    Path(__file__).resolve().parents[4] / "src/agent_hub/db/migrations/20261210092541_removed_archives.sql"
).read_text(encoding="utf-8")
ARCHIVE_CLASSES = tuple(item.name for item in classes.CLASSES if isinstance(item, classes.ArchiveClass))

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
"""Every table the classes read or remove from, and the kept tables next to them, with a key of each row (a table
missing on the hub is left out)."""


def with_archives(owner: psycopg.Connection[Any], writer_role: str, tables: tuple[str, ...] = ARCHIVES) -> None:
    """The archives as `20261210092541_removed_archives` created them (table, refuse-change trigger, the writer's
    SELECT), each only where it is missing - as after the revert of the drop (pull request #1182)."""
    for table in tables:
        if classes.exists(owner, table):
            continue
        create = re.search(rf"CREATE TABLE hub\.{table} \(.*?\n\);", MIGRATION, re.DOTALL)
        assert create is not None, table
        owner.execute(create.group(0))
        owner.execute(
            f"CREATE TRIGGER {table}_no_change BEFORE UPDATE OR DELETE ON hub.{table}"
            " FOR EACH ROW EXECUTE FUNCTION hub.refuse_change()"
        )
        owner.execute(f"ALTER TABLE hub.{table} ENABLE ALWAYS TRIGGER {table}_no_change")
        owner.execute(
            sql.SQL("GRANT SELECT ON {} TO {}").format(sql.Identifier("hub", table), sql.Identifier(writer_role))
        )


def without_archives(owner: psycopg.Connection[Any]) -> None:
    """The schema of develop with `20261214104832_drop_unneeded_archives`: the archives are gone."""
    for table in ARCHIVES:
        owner.execute(f"DROP TABLE IF EXISTS hub.{table} CASCADE")


def keep_tables(owner: psycopg.Connection[Any]) -> tuple[str, ...]:
    return tuple(table for table in dict.fromkeys((*KEEP_TABLES, *ARCHIVES)) if classes.exists(owner, table))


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

    def archived_object(
        self,
        object_id: UUID,
        session: UUID | None,
        *,
        state: str = "complete",
        kind: str = "context",
        size: int = 10,
        sealed: datetime | None = None,
    ) -> None:
        """An archived object of `session`, with the session's task as the hub writes it (`contexts.store`): every
        object of a session carries the session's one task; a session without a row gets a task of its own. `sealed`
        is its `created_at` and, when complete, its `completed_at` (the hub clock when None)."""
        task = self.owner.execute("SELECT task_id FROM hub.session WHERE id = %s", (session,)).fetchone()
        at = sealed or self.store.now()
        self.owner.execute(
            "INSERT INTO hub.context_object_removed (id, org_id, wg_id, task_id, session_id, author_id, state, chunks,"
            " size, kind, created_at, completed_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, %s, %s, %s, %s)",
            (
                object_id,
                ORG,
                WG,
                task[0] if task else uuid4(),
                session,
                DEVICE,
                state,
                size,
                kind,
                at,
                at if state == "complete" else None,
            ),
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

    def sample(
        self, kind: str, entity_id: str, ts: datetime, received: datetime | None, state: str | None = None
    ) -> str:
        return str(
            self.one(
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


def build(store: Store, owner: psycopg.Connection[Any], writer_role: str) -> Scene:
    """The synthetic hub of the module docstring: for every class rows it removes and rows next to them it keeps."""
    with_archives(owner, writer_role)
    scene = Scene(store, owner)
    for part in (checkpoints, receipts_and_nonces, samples, queue_history, capacity_history, events, legacy):
        part(scene)
    return scene


def checkpoints(scene: Scene) -> None:
    store, now = scene.store, scene.store.now()
    # checkpoint-superseded: A and C archived, B live and newer, all of session S1 -> the chunks of A and C go
    s1 = store.session()
    a, c = uuid7(now - timedelta(seconds=10)), uuid7(now - timedelta(seconds=5))
    for found in (a, c):
        scene.archived_object(found, s1)
    scene.archived_chunk(a, 0, name="checkpoint-superseded")
    scene.archived_chunk(a, 1, b"other", name="checkpoint-superseded")
    scene.archived_chunk(c, 0, name="checkpoint-superseded")
    store.checkpoint(s1)  # B, live: the newest of S1
    # superseded by a newer archived checkpoint of the same session, which is the newest of that session and stays;
    # the owner's "within the same session" sets no condition on the date or the conversation
    s7 = UUID(int=7)
    p, q = uuid7(datetime(2026, 12, 1, tzinfo=UTC)), uuid7(datetime(2026, 12, 13, tzinfo=UTC))
    for found in (p, q):
        scene.archived_object(found, s7)
    scene.archived_chunk(p, 0, name="checkpoint-superseded")
    scene.archived_chunk(q)
    # kept: the newest archived checkpoint of S2 (and a second copy of its chunk: no class takes duplicates), an older
    # log of S2, a checkpoint whose newer one only uploads, one whose newer complete checkpoint is another session's,
    # an upload never committed, and an archived copy of a checkpoint that is live again
    s2, s3, s4, s5 = (UUID(int=index) for index in range(2, 6))
    d, e = uuid7(now - timedelta(seconds=20)), uuid7(now - timedelta(seconds=30))
    scene.archived_object(d, s2)
    scene.archived_object(e, s2, kind="log")
    scene.archived_chunk(d)
    scene.archived_chunk(d)
    scene.archived_chunk(e, name="log-archive")
    g, h = uuid7(now - timedelta(seconds=40)), uuid7(now - timedelta(seconds=35))
    scene.archived_object(g, s3)
    scene.archived_object(h, s3, state="uploading")
    scene.archived_chunk(g)
    scene.archived_chunk(h)
    j, k = uuid7(now - timedelta(seconds=50)), uuid7(now - timedelta(seconds=45))
    scene.archived_object(j, s4)
    scene.archived_object(k, s5)
    scene.archived_chunk(j)
    scene.archived_chunk(k)
    s6 = store.session()
    again = store.checkpoint(s6)
    store.checkpoint(s6)
    scene.archived_object(again, s6)
    scene.archived_chunk(again)
    # kept: the newest context checkpoint of a session followed by a newer complete log of that session, archived (S8)
    # or live (S9) - a log supersedes no checkpoint (the log's own chunks are no checkpoint's either)
    s8 = UUID(int=8)
    m, n = uuid7(now - timedelta(seconds=60)), uuid7(now - timedelta(seconds=55))
    scene.archived_object(m, s8)
    scene.archived_object(n, s8, kind="log")
    scene.archived_chunk(m)
    scene.archived_chunk(n, name="log-archive")
    s9 = store.session()
    w = uuid7(now - timedelta(seconds=65))
    scene.archived_object(w, s9)
    scene.archived_chunk(w)
    store.checkpoint(s9, kind="log")


def receipts_and_nonces(scene: Scene) -> None:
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
    # receipt-archive: every archived receipt, dfx_key_state included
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
        scene.expect("receipt-archive", "outbox_receipt_removed", str(seq))


def bucket_of(moment: datetime) -> datetime:
    return datetime.fromtimestamp(int(moment.timestamp()) // 300 * 300, UTC)


TOOK_IN = timedelta(seconds=40)
"""`received_through` of the rollups below: the newest receipt the rollup pass took in, 40 s after the bucket starts."""


def rollup(
    scene: Scene,
    entity_kind: str,
    entity_id: str,
    bucket: datetime,
    *,
    archived: bool = False,
    through: datetime | bool | None = True,
) -> None:
    """A rollup of the bucket; `through` its `received_through` (True: `bucket + TOOK_IN`, None: written before the
    column, migration `20261214164822_narrow_archives`). An archived one was pruned after the raw samples of its bucket,
    as the rollup pass does (90 days against 7 h), so its `removed_at` is after theirs (`classes.folded` judges a sample
    against the rollup pruned at or after it)."""
    received_through = bucket + TOOK_IN if through is True else through
    if archived:
        scene.owner.execute(
            "INSERT INTO hub.metric_rollup_removed (entity_kind, entity_id, ts, device_id, samples, received_through,"
            " removed_at) VALUES (%s, %s, %s, %s, 1, %s, now() + interval '1 day')",
            (entity_kind, entity_id, bucket, DEVICE, received_through),
        )
        return
    scene.owner.execute(
        "INSERT INTO hub.metric_rollup (entity_kind, entity_id, ts, device_id, samples, reachable, state,"
        " received_through) VALUES (%s, %s, %s, %s, 1, true, 'running', %s)",
        (entity_kind, entity_id, bucket, DEVICE, received_through),
    )


def samples(scene: Scene) -> None:
    now = scene.store.now()
    entity = str(DEVICE)
    # sample-archive: a sample received no later than `received_through` of its bucket's rollup, live or archived.
    # Kept: no rollup; arrived late; a work VM sample that does not count; a sample of another entity in a bucket with a
    # rollup of the first; the stall case of Review 1 (received 5 h 30 after the bucket's start, within the former 6 h
    # margin, while the pass ran only 7 h 30 after it, so the rollup was final at `received_through` without it); and
    # a sample whose rollup, live or archived, was written before `received_through` existed (not known)
    bucket = bucket_of(now - timedelta(days=2))
    rollup(scene, "device", entity, bucket)
    rollup(scene, "device", entity, bucket + timedelta(minutes=5), archived=True)
    rollup(scene, "workvm", "wvm-1", bucket, archived=True)
    for ts in (bucket + timedelta(seconds=15), bucket + timedelta(minutes=5, seconds=30)):
        scene.expect("sample-archive", "metric_sample_removed", scene.sample("device", entity, ts, ts))
    scene.expect(  # received exactly at `received_through`: taken in
        "sample-archive",
        "metric_sample_removed",
        scene.sample("device", entity, bucket + timedelta(seconds=20), bucket + TOOK_IN),
    )
    scene.expect(  # received exactly at its archived rollup's `received_through`: taken in
        "sample-archive",
        "metric_sample_removed",
        scene.sample(
            "device", entity, bucket + timedelta(minutes=5, seconds=20), bucket + timedelta(minutes=5) + TOOK_IN
        ),
    )
    scene.sample("device", entity, bucket + timedelta(minutes=11), bucket + timedelta(minutes=11))
    scene.sample("device", entity, bucket + timedelta(seconds=30), bucket + timedelta(hours=7))
    scene.sample("device", entity, bucket + timedelta(seconds=25), bucket + timedelta(hours=5, minutes=30))
    scene.sample("device", entity, bucket + timedelta(seconds=35), bucket + TOOK_IN + timedelta(microseconds=1))
    # a work VM that did not run, received within its archived rollup's `received_through`: kept by `ran` alone
    scene.sample("workvm", "wvm-1", bucket + timedelta(seconds=30), bucket + timedelta(seconds=30), "stopped")
    scene.sample("device", str(UUID(int=10)), bucket + timedelta(seconds=15), bucket + timedelta(seconds=15))
    before_column = str(UUID(int=11))
    rollup(scene, "device", before_column, bucket, through=None)
    rollup(scene, "device", before_column, bucket + timedelta(minutes=5), archived=True, through=None)
    for ts in (bucket + timedelta(seconds=15), bucket + timedelta(minutes=5, seconds=15)):
        scene.sample("device", before_column, ts, ts)
    # sample-unrolled-expired: older than 90 days and taken into no rollup - none at all, a late arrival in a bucket
    # with a rollup, the stall case, a work VM sample that does not count, and one whose rollup has no
    # `received_through`; kept: one of 89 days, and one with a rollup (sample-archive)
    old = bucket_of(now - timedelta(days=100))
    rollup(scene, "device", entity, old)
    rollup(scene, "device", before_column, old, through=None)
    rollup(scene, "workvm", "wvm-1", old)  # the stopped sample below is within it: not taken in by `ran` alone
    scene.expect("sample-archive", "metric_sample_removed", scene.sample("device", entity, old, old))
    for ts, received, kind, entity_id, state in (
        (old + timedelta(minutes=20), old + timedelta(minutes=20), "device", entity, None),
        (old + timedelta(seconds=30), old + timedelta(hours=8), "device", entity, None),
        (old + timedelta(seconds=25), old + timedelta(hours=5, minutes=30), "device", entity, None),
        (old + timedelta(seconds=30), old + timedelta(seconds=30), "workvm", "wvm-1", "stopped"),
        (old + timedelta(seconds=15), old + timedelta(seconds=15), "device", before_column, None),
    ):
        found = scene.sample(kind, entity_id, ts, received, state)
        scene.expect("sample-unrolled-expired", "metric_sample_removed", found)
    young = now - timedelta(days=89)
    scene.sample("device", entity, young, young)
    scene.sample("device", before_column, young, young)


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
    # event-contents-2026-12: the four kinds stored before 2026-12-14 above 8192 bytes (the hub clock of the tests is
    # 2026-11-21); at the cap, a later day and another kind stay
    for kind in ("session.tool", "operation.result", "workvm.run", "session.file"):
        seq = store.event(session, kind, size=8193)
        scene.expect("event-contents-2026-12", "event", f"{WG}:{seq}")
        store.event(session, kind, size=8192)
        store.event(session, kind, size=9000, received_at=datetime(2026, 12, 14, tzinfo=UTC))
    store.event(session, "session.output", size=9000)


def legacy(scene: Scene) -> None:
    """The classes of the owner's decision of 2026-12-15: live checkpoints above the bound by the state of their task,
    stored logs, and the archived chunks of both. The hub clock (2026-11-21) is before both cutoffs; the rows sealed or
    taken after a cutoff are kept. A checkpoint above the bound records its size without writing it (a chunk of 40
    bytes)."""
    store, now, big = scene.store, scene.store.now(), classes.OVERSIZED + 1
    late = datetime.fromisoformat(classes.OVERSIZED_SEALED_BEFORE)
    late_log = datetime.fromisoformat(classes.LOG_CREATED_BEFORE)
    for state, name in (("closed", "checkpoint-oversized"), ("failed", "checkpoint-oversized"), ("idle", "")):
        closed_days = 1 if state == "closed" else None
        session = store.session(store.task(state=state, closed_days=closed_days))
        found = store.checkpoint(session, size=big, chunk=40)
        scene.expect(name or "checkpoint-oversized-idle", "context_object", str(found))
        store.checkpoint(store.session(store.task(state=state, closed_days=closed_days)))
        # kept: a checkpoint exactly at the bound
        store.checkpoint(
            store.session(store.task(state=state, closed_days=closed_days)), size=classes.OVERSIZED, chunk=40
        )
        log = store.checkpoint(session, kind="log")
        scene.expect("log-stored", "context_object", str(log))
        # kept: above the bound but sealed at the cutoff, and a log taken at its cutoff
        later = store.session(store.task(state=state, closed_days=closed_days))
        store.checkpoint(later, size=big, chunk=40, sealed=late)
        store.checkpoint(later, kind="log", sealed=late_log)
    # kept: a checkpoint above the bound still uploading in a closed task
    store.checkpoint(store.session(store.task(closed_days=1)), state="uploading", size=big, chunk=40)
    # kept: a complete workspace copy above the bound, sealed before the cutoff, of a closed task (E-66 keeps them)
    store.checkpoint(store.session(store.task(closed_days=1)), kind="workspace", size=big, chunk=40)
    # kept: a checkpoint above the bound and a log of a task a session works on, a log still uploading
    working = store.session(store.task(state="working"))
    working_checkpoint = store.checkpoint(working, size=big, chunk=40)
    working_log = store.checkpoint(working, kind="log")
    store.checkpoint(store.session(store.task(state="idle")), kind="log", state="uploading")
    # the archive: chunks of an archived checkpoint above the bound go, the object's row stays; one at the bound, one
    # sealed at the cutoff and a log taken at its cutoff stay
    s10, s11, s12, s13 = UUID(int=10), UUID(int=11), UUID(int=12), UUID(int=13)
    x, y = uuid7(now - timedelta(seconds=70)), uuid7(now - timedelta(seconds=75))
    z, v = uuid7(now - timedelta(seconds=80)), uuid7(now - timedelta(seconds=85))
    scene.archived_object(x, s10, size=big)
    scene.archived_object(y, s11, size=classes.OVERSIZED)
    scene.archived_object(z, s12, size=big, sealed=late)
    scene.archived_object(v, s13, kind="log", sealed=late_log)
    scene.archived_chunk(x, 0, name="checkpoint-oversized-archive")
    scene.archived_chunk(x, 1, b"more", name="checkpoint-oversized-archive")
    scene.archived_chunk(y)
    scene.archived_chunk(z)
    scene.archived_chunk(v)
    # kept in the archive: the chunk of an archived workspace copy above the bound, and the chunks of a checkpoint above
    # the bound and of a log archived once and live again (the same ID in both tables)
    w = uuid7(now - timedelta(seconds=90))
    scene.archived_object(w, UUID(int=14), kind="workspace", size=big)
    scene.archived_chunk(w)
    scene.archived_object(working_checkpoint, working, size=big)
    scene.archived_chunk(working_checkpoint)
    scene.archived_object(working_log, working, kind="log")
    scene.archived_chunk(working_log)


def snapshot(owner: psycopg.Connection[Any]) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for table, key in SNAPSHOT.items():
        if not classes.exists(owner, table):
            continue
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
    return {table: classes.trigger_state(owner, table, classes.guard(table)) for table in keep_tables(owner)}


def always(owner: psycopg.Connection[Any]) -> dict[str, str]:
    return dict.fromkeys(keep_tables(owner), classes.ALWAYS)


def run_of(pool: Pool, store: Store, out: io.StringIO, **settings: Any) -> cleanup.Run:
    return cleanup.Run(pool, store.now(), cleanup.Settings(**{"batch": 2, "pause_ms": 0, **settings}), out)


def records(out: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in out.getvalue().splitlines()]


EVENT_CLASSES = {"terminal", "browser-pictures", "event-contents-2026-12"}
"""The event classes: their apply reports the sealed bytes (`size`), not `pg_column_size`."""
LIVE_CLASSES = tuple(item.name for item in classes.CLASSES if isinstance(item, classes.LiveObjectClass))


def test_the_classes_follow_the_owners_decision_of_2026_12_14() -> None:
    """Delete: superseded chunks of the same session, receipts, nonces, samples with a rollup (and those without one
    after 90 days); no class for attachments or rollups."""
    assert classes.NAMES == (
        "checkpoint-superseded",
        "receipt-archive",
        "nonce-archive",
        "sample-archive",
        "sample-unrolled-expired",
        "history-queue-jitter",
        "history-capacity-measured",
        "browser-pictures",
        "terminal",
        "event-contents-2026-12",
        "checkpoint-oversized",
        "checkpoint-oversized-idle",
        "log-stored",
        "checkpoint-oversized-archive",
        "log-archive",
    )
    assert LIVE_CLASSES == ("checkpoint-oversized", "checkpoint-oversized-idle", "log-stored")
    assert classes.OVERSIZED == 32 * 1024 * 1024
    assert datetime.fromisoformat(classes.OVERSIZED_SEALED_BEFORE) == datetime(2026, 12, 11, tzinfo=UTC)
    assert datetime.fromisoformat(classes.LOG_CREATED_BEFORE) == datetime(2026, 12, 13, tzinfo=UTC)
    tables = {item.table for item in classes.CLASSES}
    assert not {table for table in tables if "attachment" in table or "rollup" in table}
    assert timedelta(days=90) == classes.UNROLLED_KEEP
    # every class says how it finds and removes: the base class alone is no class
    with pytest.raises(TypeError, match="abstract"):
        classes.Class("x", "event", "y")  # type: ignore[abstract]


@pytest.mark.parametrize(
    ("newer", "older"),
    [
        (None, entries(("t", "2026-11-21T10:00:00.000Z"))),
        (entries(("t", "2026-11-21T10:00:00.000Z")), {"entries": []}),
        (entries(("t", "2026-11-21T10:00:00.000Z")), []),
        (["t"], entries(("t", "2026-11-21T10:00:00.000Z"))),
        (entries(("t", "2026-11-21T10:00:00.000Z")), [None]),
    ],
)
def test_queue_values_of_another_shape_are_a_change(newer: Any, older: Any) -> None:
    """A kept `entries` value that is no list of the same length, or an entry that is no object, never counts as the
    same queue (it is kept)."""
    assert classes._same_queue(newer, older) is False


@pytest.mark.parametrize(
    ("newer", "older", "same"),
    [
        (capacity(8, 100, 3), capacity(8, 200, 2), True),
        (capacity(8, 100, 3), capacity(10, 100, 3), False),
        (None, capacity(8, 100, 3), False),
        (capacity(8, 100, 3), [capacity(8, 100, 3)], False),
    ],
)
def test_capacity_values_of_another_shape_are_a_change(newer: Any, older: Any, same: bool) -> None:
    assert classes._same_capacity(newer, older) is same


@pytest.mark.parametrize("name", [name for name in classes.NAMES if name not in LIVE_CLASSES])
def test_each_class_counts_and_removes_exactly_its_rows(
    name: str, store: Store, migrated_db: HubDatabase, owner_pool: Pool
) -> None:
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        scene = build(store, owner, migrated_db.writer_role)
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
        if name == "event-contents-2026-12":
            # the sealed bytes per kind, the bytes its apply reports (`test_event_contents.py`)
            assert line.pop("kinds") == {
                kind: [1, 8193] for kind in ("session.tool", "operation.result", "workvm.run", "session.file")
            }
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
        assert triggers_always(owner) == always(owner)

        # idempotent: nothing left for the class, a second apply removes nothing
        assert cleanup.dry_run(run_of(store.hub.pool, store, io.StringIO()), (name,)) == {name: Pruned()}
        again, _ = cleanup.apply(run_of(owner_pool, store, io.StringIO()), (name,))
        assert again == {name: Pruned()}
        assert before - snapshot(owner) == wanted
        assert triggers_always(owner) == always(owner)


def test_without_the_archives_the_archive_classes_find_nothing_and_say_why(
    store: Store, migrated_db: HubDatabase, owner_pool: Pool
) -> None:
    """The schema of develop with `20261214104832_drop_unneeded_archives`: 0 rows, the reason, nothing removed - and
    the other classes work as before."""
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        without_archives(owner)
        scene = Scene(store, owner)
        events(scene)
        before = snapshot(owner)
        out = io.StringIO()
        found = cleanup.dry_run(run_of(store.hub.pool, store, out))
        assert {name: found[name] for name in ARCHIVE_CLASSES} == dict.fromkeys(ARCHIVE_CLASSES, Pruned())
        lines = {line["class"]: line for line in records(out)[1:]}
        for name in ARCHIVE_CLASSES:
            item = classes.BY_NAME[name]
            assert f"hub.{item.table} does not exist" in lines[name]["blocked"]
            assert "#1182" in lines[name]["blocked"]
        assert "blocked" not in lines["terminal"]
        out = io.StringIO()
        done, skipped = cleanup.apply(run_of(owner_pool, store, out), (*ARCHIVE_CLASSES, "terminal"))
        assert skipped == 0
        assert {name: done[name] for name in ARCHIVE_CLASSES} == dict.fromkeys(ARCHIVE_CLASSES, Pruned())
        assert all("blocked" in line for line in records(out)[1:-1] if line["class"] in ARCHIVE_CLASSES)
        assert before - snapshot(owner) == scene.expected["terminal"]
        # a checkpoint archive with its objects but no chunk archive, and the reverse: blocked as well
        with_archives(owner, migrated_db.writer_role, ("context_chunk_removed",))
        owner.execute("ALTER TABLE hub.context_object_removed RENAME TO context_object_removed_aside")
        with owner_pool.connection() as connection:
            reason = classes.BY_NAME["checkpoint-superseded"].blocked(connection)
        owner.execute("ALTER TABLE hub.context_object_removed_aside RENAME TO context_object_removed")
        assert reason is not None
        assert "hub.context_object_removed does not exist" in reason


def test_samples_count_live_rollups_when_the_rollup_archive_is_missing(
    store: Store, migrated_db: HubDatabase, owner_pool: Pool
) -> None:
    """A narrower migration may keep the rollups without an archive: then only the live rollups count."""
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        without_archives(owner)
        with_archives(owner, migrated_db.writer_role, ("metric_sample_removed",))
        scene = Scene(store, owner)
        bucket = bucket_of(store.now() - timedelta(days=2))
        rollup(scene, "device", str(DEVICE), bucket)
        scene.sample("device", str(DEVICE), bucket + timedelta(seconds=5), bucket + timedelta(seconds=5))
        unrolled = scene.sample("device", str(DEVICE), bucket + timedelta(minutes=5), bucket + timedelta(minutes=5))
        out = io.StringIO()
        done, _ = cleanup.apply(run_of(owner_pool, store, out), ("sample-archive",))
        assert done["sample-archive"].events == 1
        assert "blocked" not in records(out)[1]
        left = {str(row[0]) for row in owner.execute("SELECT removed_seq FROM hub.metric_sample_removed")}
        assert left == {unrolled}


@pytest.mark.usefixtures("sample_copies")
@pytest.mark.parametrize("archived", [False, True])
def test_a_rollup_built_after_the_prune_does_not_take_the_sample_in(
    archived: bool, store: Store, migrated_db: HubDatabase, owner_pool: Pool
) -> None:
    """Review 2 of c8c4d73d: a counted sample of a bucket without a rollup is deleted and copied; a later sample of the
    bucket arrives and the pass builds a rollup of it alone, live or (`archived`) pruned since. That rollup was built
    after the prune (`classes._BUILT_BEFORE`), so `sample-archive` keeps the copy; a copy that a rollup of the pass took
    in before its prune goes. The passes run on the database clock, which also sets `received_at` and `removed_at`."""
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        scene = Scene(store, owner)
        [(clock,)] = store.rows("SELECT statement_timestamp()")
        bucket = bucket_start(clock - timedelta(days=2))
        alone, taken = str(UUID(int=60)), str(UUID(int=61))
        received = clock - timedelta(minutes=10)  # below the pass's late-commit bound
        insert_sample(store.hub, "device", alone, bucket + timedelta(seconds=30), str(DEVICE), received_at=received)
        insert_sample(store.hub, "device", taken, bucket + timedelta(seconds=30), str(DEVICE), received_at=received)
        store.execute("DELETE FROM hub.metric_sample WHERE entity_id = %s", alone)
        [(pruned,)] = store.rows("SELECT removed_seq FROM hub.metric_sample_removed WHERE entity_id = %s", alone)
        insert_sample(store.hub, "device", alone, bucket + timedelta(seconds=45), str(DEVICE))  # received after it
        with store.hub.pool.connection() as connection:
            roll_up(connection, clock)  # a rollup of each bucket; both are final, so their samples are pruned
        assert store.rows("SELECT samples FROM hub.metric_rollup WHERE entity_id = %s", alone) == [(1,)]
        if archived:
            store.execute("DELETE FROM hub.metric_rollup WHERE entity_id = %s", alone)
        # the copy of a sample its rollup took in before the prune, as the full-copy trigger made it
        copied = scene.sample("device", taken, bucket + timedelta(seconds=30), received)
        left = {str(row[0]) for row in owner.execute("SELECT removed_seq FROM hub.metric_sample_removed")}
        assert {str(pruned), copied} <= left
        done, _ = cleanup.apply(run_of(owner_pool, store, io.StringIO()), ("sample-archive",))
        assert done["sample-archive"].events == 1
        assert left - {str(row[0]) for row in owner.execute("SELECT removed_seq FROM hub.metric_sample_removed")} == {
            copied
        }


@pytest.mark.usefixtures("sample_copies")
def test_a_sample_that_does_not_count_builds_no_rollup_that_takes_an_archived_sample_in(
    store: Store, owner_pool: Pool
) -> None:
    """Review 1 of #1279: a counted sample `t` of a work VM's bucket without a rollup is deleted and copied; a counted
    sample `left` of the same bucket stays raw with an old receipt that no pass will touch (a transaction longer than
    `LATE_COMMIT_SECONDS`, or the `PRUNE_BATCH` cap); then a sample of the stopped work VM arrives in that bucket. The
    pass touches a bucket only for a sample that counts (`rollup.ROLLUP`), so it builds no rollup from `left` whose
    `received_through` lies between `t.received_at` and `t.removed_at` less the late-commit bound, and `sample-archive`
    keeps the copy of `t`. Before the fix the stopped sample made the pass build that rollup and the class removed it.
    """
    [(clock,)] = store.rows("SELECT statement_timestamp()")
    bucket = bucket_start(clock - timedelta(days=2))
    workvm, session = "wvm-0e0e0e0e", str(store.session())
    # the cursor of a pass a minute ago: the next pass touches only what was received after it, less 300 s
    store.execute(
        "INSERT INTO hub.metric_rollup_cursor (id, received_through) VALUES (1, %s)"
        " ON CONFLICT (id) DO UPDATE SET received_through = EXCLUDED.received_through",
        clock - timedelta(minutes=1),
    )
    at = bucket + timedelta(seconds=30)
    received = clock - timedelta(minutes=20)
    insert_sample(store.hub, "workvm", workvm, at, str(DEVICE), received_at=received, session_id=session)
    store.execute("DELETE FROM hub.metric_sample WHERE entity_id = %s", workvm)  # `t`: no rollup, so it is copied
    [(pruned,)] = store.rows("SELECT removed_seq FROM hub.metric_sample_removed WHERE entity_id = %s", workvm)
    left = clock - timedelta(minutes=15)  # between `t.received_at` and `t.removed_at` less 300 s, below the cursor
    insert_sample(
        store.hub, "workvm", workvm, at + timedelta(seconds=30), str(DEVICE), received_at=left, session_id=session
    )
    stopped = at + timedelta(seconds=60)  # received now, after the cursor: it touches the bucket unless only counted do
    insert_sample(store.hub, "workvm", workvm, stopped, str(DEVICE), session_id=session, state="stopped")
    with store.hub.pool.connection() as connection:
        roll_up(connection, clock)  # the bucket is final: both raw samples are pruned
    assert store.rows("SELECT count(*) FROM hub.metric_rollup WHERE entity_id = %s", workvm) == [(0,)]
    assert store.rows("SELECT count(*) FROM hub.metric_sample WHERE entity_id = %s", workvm) == [(0,)]
    archived = {row[0] for row in store.rows("SELECT removed_seq FROM hub.metric_sample_removed")}
    assert pruned in archived
    assert len(archived) == 3  # `t`, `left` and the stopped sample: none was taken in
    done, _ = cleanup.apply(run_of(owner_pool, store, io.StringIO()), ("sample-archive",))
    assert done["sample-archive"].events == 0
    assert {row[0] for row in store.rows("SELECT removed_seq FROM hub.metric_sample_removed")} == archived


def test_apply_removes_only_the_named_classes_in_batches(
    store: Store, migrated_db: HubDatabase, owner_pool: Pool
) -> None:
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        scene = build(store, owner, migrated_db.writer_role)
        before = snapshot(owner)
        pauses: list[float] = []
        run = cleanup.Run(
            owner_pool, store.now(), cleanup.Settings(batch=1, pause_ms=7), io.StringIO(), sleep=pauses.append
        )
        names = ("receipt-archive", "history-queue-jitter")
        done, skipped = cleanup.apply(run, names)
        assert (set(done), skipped) == (set(names), 0)
        assert before - snapshot(owner) == scene.expected[names[0]] | scene.expected[names[1]]
        # one row a batch: 4 receipts and 4 versions, a pause after each full archive batch and between history batches
        assert [run.sizes[name] for name in names] == [[1, 1, 1, 1], [1, 1, 1, 1]]
        assert pauses == [0.007] * 7
        with pytest.raises(ValueError, match="at least one"):
            cleanup.apply(run, ())


def test_the_chunk_class_deletes_at_most_its_cap_per_batch(
    store: Store, migrated_db: HubDatabase, owner_pool: Pool
) -> None:
    """`--batch` above `CHUNK_BATCH` still deletes at most `CHUNK_BATCH` chunk rows a batch (each up to 2 MB)."""
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        with_archives(owner, migrated_db.writer_role)
        scene = Scene(store, owner)
        older, newer = uuid7(store.now() - timedelta(seconds=10)), uuid7(store.now())
        for found in (older, newer):
            scene.archived_object(found, UUID(int=50))
        for index in range(45):
            scene.archived_chunk(older, index)
        run = run_of(owner_pool, store, io.StringIO(), batch=1000)
        done, _skipped = cleanup.apply(run, ("checkpoint-superseded",))
        assert done["checkpoint-superseded"].events == 45
        assert run.sizes["checkpoint-superseded"] == [classes.CHUNK_BATCH, classes.CHUNK_BATCH, 5]
        assert triggers_always(owner) == always(owner)


@pytest.mark.parametrize(("batch", "sizes"), [(3, [3, 3, 3, 1]), (4, [4, 4, 2]), (25, [10])])
def test_a_history_class_deletes_at_most_batch_rows_a_batch(
    batch: int, sizes: list[int], store: Store, migrated_db: HubDatabase, owner_pool: Pool
) -> None:
    """The cap of the history classes: `--batch` rows a batch at most, the lock of `row_history` held per batch only."""
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        scene = Scene(store, owner)
        device, t0 = str(UUID(int=30)), store.now() - timedelta(hours=1)
        for minute in range(11):  # 11 versions within 1 s of each other: the newest stays, 10 go
            since = f"2026-11-21T09:00:00.{minute * 10:03d}Z"
            scene.version(
                "device_vm_queue",
                "device_id",
                device,
                {"entries": entries(("t", since))},
                t0 + timedelta(minutes=minute),
            )
        run = run_of(owner_pool, store, io.StringIO(), batch=batch)
        done, _skipped = cleanup.apply(run, ("history-queue-jitter",))
        assert done["history-queue-jitter"].events == 10
        assert run.sizes["history-queue-jitter"] == sizes
        assert triggers_always(owner) == always(owner)


@pytest.mark.parametrize("name", ["nonce-archive", "checkpoint-superseded", "history-capacity-measured"])
def test_a_failing_batch_restores_the_trigger_and_keeps_the_rows(
    name: str, store: Store, migrated_db: HubDatabase, owner_pool: Pool
) -> None:
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        build(store, owner, migrated_db.writer_role)
        before = snapshot(owner)

        def fail(_name: str) -> None:
            raise RuntimeError("batch failed")

        run = run_of(owner_pool, store, io.StringIO())
        run.fault = fail
        with pytest.raises(RuntimeError, match="batch failed"):
            cleanup.apply(run, (name,))
        assert snapshot(owner) == before
        assert triggers_always(owner) == always(owner)


@pytest.mark.parametrize("refused", [True, False])
def test_a_failing_batch_inside_an_open_transaction_rolls_it_back(
    refused: bool, store: Store, migrated_db: HubDatabase, owner_pool: Pool
) -> None:
    """A batch on a connection that is inside a transaction runs in a savepoint; when it fails, the open transaction
    is rolled back too (nothing of it is committed with the trigger check) and the connection is left idle - with the
    refuse-change trigger and on an archive without it."""
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        build(store, owner, migrated_db.writer_role)
        if not refused:
            owner.execute("DROP TRIGGER request_nonce_removed_no_change ON hub.request_nonce_removed")
        before = snapshot(owner)

        def fail(_name: str) -> None:
            raise RuntimeError("batch failed")

        with owner_pool.connection() as connection:
            connection.execute(
                "INSERT INTO hub.request_nonce (key_id, nonce, seen_at) VALUES ('platform-root', 'open', now())"
            )
            assert connection.info.transaction_status.name == "INTRANS"
            with pytest.raises(RuntimeError, match="batch failed"):
                classes.delete_batch(
                    connection,
                    "request_nonce_removed",
                    sql.SQL("DELETE FROM hub.request_nonce_removed t RETURNING t.removed_seq"),
                    {},
                    batches=classes.Batches(batch=10, fault=fail),
                    name="nonce-archive",
                    refused=refused,
                )
            assert connection.info.transaction_status.name == "IDLE"
        assert snapshot(owner) == before
        if refused:
            assert triggers_always(owner) == always(owner)


def test_an_archive_without_its_trigger_is_deleted_from_directly(
    store: Store, migrated_db: HubDatabase, owner_pool: Pool
) -> None:
    """A narrower migration may bring an archive back without the refuse-change trigger: no ALTER TABLE then."""
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        scene = build(store, owner, migrated_db.writer_role)
        owner.execute("DROP TRIGGER request_nonce_removed_no_change ON hub.request_nonce_removed")
        before = snapshot(owner)
        done, _ = cleanup.apply(run_of(owner_pool, store, io.StringIO()), ("nonce-archive",))
        assert done["nonce-archive"].events == 3
        assert before - snapshot(owner) == scene.expected["nonce-archive"]


def test_a_trigger_left_disabled_is_enabled_again_and_stops_the_run(
    store: Store, migrated_db: HubDatabase, owner_pool: Pool
) -> None:
    """The check after a batch: a trigger that is not enabled always (here: enabled only for the origin role, which a
    `session_replication_role = replica` would skip) is enabled always again and the run stops."""
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        build(store, owner, migrated_db.writer_role)
        for table in keep_tables(owner):
            owner.execute(f"ALTER TABLE hub.{table} ENABLE TRIGGER {classes.guard(table)}")
            assert classes.trigger_state(owner, table, classes.guard(table)) == "O"
            with owner_pool.connection() as connection, pytest.raises(classes.TriggerNotRestored, match=table):
                classes.restore(connection, table)
        assert triggers_always(owner) == always(owner)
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
        assert triggers_always(owner) == always(owner)


def test_a_busy_table_is_skipped(store: Store, migrated_db: HubDatabase, owner_pool: Pool) -> None:
    holding, release = threading.Event(), threading.Event()

    def hold() -> None:
        with migrated_db.connect(migrated_db.owner_role) as connection, connection.transaction():
            connection.execute("LOCK TABLE hub.request_nonce_removed IN ROW EXCLUSIVE MODE")
            holding.set()
            release.wait(20)

    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        scene = build(store, owner, migrated_db.writer_role)
        before = snapshot(owner)
        thread = threading.Thread(target=hold)
        thread.start()
        try:
            assert holding.wait(20)
            out = io.StringIO()
            done, skipped = cleanup.apply(
                # 50 ms: the skipped table's ALTER TABLE waits that long, within the statement budget
                run_of(owner_pool, store, out, lock_timeout_ms=50),
                ("nonce-archive", "receipt-archive"),
            )
        finally:
            release.set()
            thread.join(20)
        assert skipped == 1
        assert set(done) == {"receipt-archive"}
        assert {"class": "nonce-archive", "table": "request_nonce_removed", "skipped": "lock_timeout"} in records(out)
        assert before - snapshot(owner) == scene.expected["receipt-archive"]
        assert triggers_always(owner) == always(owner)


def test_measure_prints_the_figures(store: Store, migrated_db: HubDatabase, capsys: pytest.CaptureFixture[str]) -> None:
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        build(store, owner, migrated_db.writer_role)
        chunks = int(owner.execute("SELECT count(*) FROM hub.context_chunk_removed").fetchone()[0])  # type: ignore[index]
    cli.CLOCK[0] = store.hub.clock
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(os, "environ", hub_environ(migrated_db))
            assert main(["storage-cleanup", "--measure"]) == 0
            with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
                without_archives(owner)
            assert main(["storage-cleanup", "--measure"]) == 0
    finally:
        cli.CLOCK[0] = system_clock
    out = capsys.readouterr().out.splitlines()
    first = {line["measure"]: line for line in map(json.loads, out[:7])}
    assert list(first) == ["tables", "chunks", "growth", "history", "events", "audit", "indexes"]
    by_table = {item["table"]: item for item in first["tables"]["tables"]}
    assert set(by_table["context_chunk_removed"]) == {"table", "heap", "toast", "indexes", "total", "rows"}
    assert first["chunks"]["chunks"]["context_chunk_removed"]["rows"] == chunks
    assert first["chunks"]["chunks"]["context_chunk"]["rows"] > 0
    assert set(first["growth"]["growth"]) >= {*KEEP_TABLES, "context_chunk_removed", "metric_sample_removed"}
    assert sum(rows for _day, rows, _bytes in first["growth"]["growth"]["context_chunk_removed"]) == chunks
    assert {table for _day, table, _rows, _bytes in first["history"]["history"]} >= {"device", "device_vm_queue"}
    assert first["events"]["events"]["browser.action"] == [3, 1500]
    # without the archives the same figures, the archives left out
    second = {line["measure"]: line for line in map(json.loads, out[7:])}
    assert set(second["chunks"]["chunks"]) == {"context_chunk"}
    # (the keep tables less the dropped archives: with #1182 the archives are keep tables too)
    assert set(second["growth"]["growth"]) == set(KEEP_TABLES) - set(ARCHIVES)


def test_the_cleanup_command_dry_run_apply_and_refusals(
    store: Store, migrated_db: HubDatabase, capsys: pytest.CaptureFixture[str]
) -> None:
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        scene = build(store, owner, migrated_db.writer_role)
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
        assert triggers_always(owner) == always(owner)


@pytest.mark.parametrize(
    ("name", "archive"),
    [
        ("checkpoint-oversized", "checkpoint-oversized-archive"),
        ("checkpoint-oversized-idle", "checkpoint-oversized-archive"),
        ("log-stored", "log-archive"),
    ],
)
def test_a_live_class_removes_its_objects_and_its_archive_class_their_copies(
    name: str, archive: str, store: Store, migrated_db: HubDatabase, owner_pool: Pool
) -> None:
    """The owner's decision of 2026-12-15: a live class removes exactly its objects with their chunks, which the hub's
    copy triggers move into the archive (the object's row into `context_object_removed`, its chunks into
    `context_chunk_removed`); its archive class then removes those chunks with the ones archived before. Nothing else
    changes, the triggers are enabled always afterwards, and a second run finds nothing."""
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        scene = build(store, owner, migrated_db.writer_role)
        before = snapshot(owner)
        objects = {key for _table, key in scene.expected[name]}
        assert objects
        chunks = {(table, key) for table, key in before if table == "context_chunk" and key.split(":")[0] in objects}
        stored = column_bytes(owner, "context_object", objects) + column_bytes(
            owner, "context_chunk", {key for _table, key in chunks}
        )

        out = io.StringIO()
        found = cleanup.dry_run(run_of(store.hub.pool, store, out), (name,))
        assert found == {name: Pruned(len(objects), stored)}
        line = records(out)[1]
        assert (line["class"], line["table"], line["rows"], line["bytes"]) == (
            name,
            "context_object",
            len(objects),
            stored,
        )
        assert snapshot(owner) == before

        out = io.StringIO()
        done, skipped = cleanup.apply(run_of(owner_pool, store, out), (name,))
        assert (done, skipped) == ({name: Pruned(len(objects), stored)}, 0)
        after = snapshot(owner)
        gone = before - after
        assert gone == scene.expected[name] | chunks
        moved = {
            str(row[0])
            for row in owner.execute(
                "SELECT object_id::text FROM hub.context_chunk_removed WHERE removed_seq::text <> ALL(%s)",
                ([key for table, key in before if table == "context_chunk_removed"],),
            )
        }
        assert moved == objects
        archived = {str(row[0]) for row in owner.execute("SELECT id::text FROM hub.context_object_removed")}
        assert objects <= archived
        assert {table for table, _key in after - before} == {"context_object_removed", "context_chunk_removed"}
        assert triggers_always(owner) == always(owner)
        assert cleanup.dry_run(run_of(store.hub.pool, store, io.StringIO()), (name,)) == {name: Pruned()}

        # the archive class takes the moved chunks with those archived before; the objects' rows stay
        copies = {("context_chunk_removed", key) for table, key in after - before if table == "context_chunk_removed"}
        done, skipped = cleanup.apply(run_of(owner_pool, store, io.StringIO()), (archive,))
        assert skipped == 0
        assert after - snapshot(owner) == copies | scene.expected[archive]
        assert done[archive].events == len(copies | scene.expected[archive])
        assert objects <= {str(row[0]) for row in owner.execute("SELECT id::text FROM hub.context_object_removed")}
        assert triggers_always(owner) == always(owner)
        assert cleanup.dry_run(run_of(store.hub.pool, store, io.StringIO()), (archive,)) == {archive: Pruned()}


def test_a_live_class_keeps_an_object_whose_task_was_reopened(
    store: Store, migrated_db: HubDatabase, owner_pool: Pool
) -> None:
    """The condition is repeated in the delete: both objects are read while their tasks are closed; the second task
    works again in the pause before the second delete, so only the first object goes and the second stays. An object
    whose task a concurrent writer holds is skipped for its lock and reported, never waited for."""
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        removed = store.checkpoint(store.session(store.task(closed_days=1)), size=classes.OVERSIZED + 1, chunk=40)
        task = store.task(closed_days=1)
        kept = store.checkpoint(store.session(task), size=classes.OVERSIZED + 1, chunk=40)
        item = classes.BY_NAME["checkpoint-oversized"]
        chunks = {
            key for table, key in snapshot(owner) if table == "context_chunk" and key.split(":")[0] == str(removed)
        }
        assert chunks
        stored = column_bytes(owner, "context_object", {str(removed)}) + column_bytes(owner, "context_chunk", chunks)

        def reopen() -> None:
            owner.execute("UPDATE hub.task SET state = 'working', closed_at = NULL WHERE id = %s", (task,))

        batches = classes.Batches(batch=1, pause=reopen)
        assert item.remove(owner_pool, store.now(), batches) == Pruned(1, stored)
        assert batches.sizes == [1, 0]
        assert store.rows("SELECT id FROM hub.context_object WHERE id = %s", removed) == []
        assert store.rows("SELECT id FROM hub.context_object WHERE id = %s", kept) == [(kept,)]

        owner.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", (task,))
        out = io.StringIO()
        with owner.transaction():
            owner.execute("SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE", (task,))
            done, skipped = cleanup.apply(run_of(owner_pool, store, out, lock_timeout_ms=50), ("checkpoint-oversized",))
        assert (done, skipped) == ({}, 1)
        skipped_line = {"class": "checkpoint-oversized", "table": "context_object", "skipped": "lock_timeout"}
        assert records(out)[1] == skipped_line
        assert store.rows("SELECT id FROM hub.context_object WHERE id = %s", kept) == [(kept,)]
