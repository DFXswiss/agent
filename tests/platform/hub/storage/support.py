"""Test support of the storage suite (HOT-37, ADR-111).

`Store` writes the rows the storage rules work on directly, as their areas store them: tasks and sessions, events of
any kind in a workgroup scope (with the scope head and the audit job's cover), context checkpoints with chunks, outbox
receipts and raw metric samples. Events carry no valid signature: the storage rules never look at one, and the restore
of a pruned scope is tested with signed events (`tests/platform/hub/backup`).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, LiteralString, cast
from uuid import UUID

import psycopg

from agent_hub.db import migrate
from tests.platform.hub.conftest import HubHarness, uuid7
from tests.platform.hub.monitoring.support import insert_sample
from tests.platform.hub.orgs.support import new_id

ORG = UUID("01930037-0000-7000-8000-000000000001")
WG = UUID("01930037-0000-7000-8000-000000000002")
OWNER = UUID("01930037-0000-7000-8000-000000000003")
DEVICE = UUID("01930037-0000-7000-8000-000000000004")


def copy_removed_samples(owner: psycopg.Connection[Any]) -> None:
    """The copies of removed raw samples as they were before `20270101210200_metric_sample_archive_ends` ended them: the
    function of `20261219200000_disk_series` and the trigger of `20261210092541_removed_archives`. The cleanup classes
    still judge the rows archived then."""
    path = Path(migrate.__file__).with_name("migrations") / "20261219200000_disk_series.sql"
    text = path.read_text(encoding="utf-8")
    found = re.search(r"CREATE OR REPLACE FUNCTION hub\.metric_sample_removed\(\).*?\n\$\$;", text, re.S)
    assert found is not None
    owner.execute(cast("LiteralString", found.group(0)))
    owner.execute(
        "CREATE TRIGGER metric_sample_removed AFTER DELETE ON hub.metric_sample"
        " FOR EACH ROW EXECUTE FUNCTION hub.metric_sample_removed()"
    )


@dataclass
class Store:
    """Rows for the storage rules in the hub's database (module docstring)."""

    hub: HubHarness
    seq: dict[UUID, int] = field(default_factory=dict)
    made: int = 0
    """Checkpoints made so far: each gets a later UUIDv7 than the one before."""

    def execute(self, query: str, *params: object) -> None:
        with self.hub.pool.connection() as connection, connection.transaction():
            connection.execute(query, params)

    def rows(self, query: str, *params: object) -> list[tuple[Any, ...]]:
        with self.hub.pool.connection() as connection:
            return connection.execute(query, params).fetchall()

    def now(self) -> datetime:
        return self.hub.clock()

    def task(self, *, state: str = "working", closed_days: float | None = None) -> UUID:
        """A task (closed `closed_days` ago when given)."""
        task, now = UUID(new_id()), self.now()
        closed = None if closed_days is None else now - timedelta(days=closed_days)
        self.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at,"
            " closed_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            task,
            ORG,
            WG,
            OWNER,
            "closed" if closed is not None else state,
            now,
            closed or now,
            closed or now,
            closed,
        )
        return task

    def session(self, task: UUID | None = None, *, age: float = 0) -> UUID:
        """A main session of `task` (a new task when None), created `age` seconds before the hub clock."""
        session = UUID(new_id())
        self.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, 0, 'working', %s)",
            session,
            task or self.task(),
            ORG,
            WG,
            OWNER,
            DEVICE,
            self.now() - timedelta(seconds=age),
        )
        return session

    def event(
        self,
        session: UUID | None,
        kind: str = "session.terminal",
        size: int = 100,
        *,
        scope: UUID = WG,
        covered: bool = True,
        received_at: datetime | None = None,
        task: UUID | None = None,
        ref: str = "",
    ) -> int:
        """One stored event of the scope (its `scope_seq`), of `task` when given, with the scope head moved and, when
        `covered`, the audit job's cover with it."""
        seq = self.seq.get(scope, 0) + 1
        self.seq[scope] = seq
        now = self.now()
        self.execute(
            "INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, session_id, author_id,"
            " author_kind, kind, ref, epoch, ts, lh, header_text, ct, sig, size, received_at)"
            " VALUES (%s, %s, %s, 'wg', %s, %s, %s, %s, %s, 'device', %s, %s, 1, %s, 0, '{}', %s, %s, %s, %s)",
            scope,
            seq,
            UUID(new_id()),
            ORG,
            WG,
            task,
            session,
            DEVICE,
            kind,
            ref,
            now,
            bytes(size),
            bytes(64),
            size,
            received_at or now,
        )
        self.execute(
            "INSERT INTO hub.scope_head (scope_id, scope, seq) VALUES (%s, 'wg', %s)"
            " ON CONFLICT (scope_id) DO UPDATE SET seq = EXCLUDED.seq",
            scope,
            seq,
        )
        if covered:
            self.cover(scope, seq)
        return seq

    def cover(self, scope: UUID, seq: int) -> None:
        self.execute(
            "INSERT INTO hub.event_audit_cover (scope_id, covered_seq) VALUES (%s, %s)"
            " ON CONFLICT (scope_id) DO UPDATE SET covered_seq = EXCLUDED.covered_seq",
            scope,
            seq,
        )

    def seqs(self, session: UUID, kind: str = "session.terminal") -> list[int]:
        rows = self.rows(
            "SELECT scope_seq FROM hub.event WHERE session_id = %s AND kind = %s ORDER BY scope_seq", session, kind
        )
        return [int(row[0]) for row in rows]

    def pruned(self, scope: UUID = WG) -> tuple[int, int, int] | None:
        rows = self.rows("SELECT events, seq_xor, bytes FROM hub.event_pruned WHERE scope_id = %s", scope)
        return None if not rows else (int(rows[0][0]), int(rows[0][1]), int(rows[0][2]))

    def checkpoint(
        self,
        session: UUID,
        *,
        state: str = "complete",
        size: int = 40,
        kind: str = "context",
        chunk: int | None = None,
        sealed: datetime | None = None,
    ) -> UUID:
        """A checkpoint of the session with one chunk, the object ID newer than every earlier one. `size` is the
        object's recorded size, `chunk` the length of its one chunk (`size` when None), so a test can record a size
        above a bound without writing it; `sealed` is its `created_at` and `completed_at` (the hub clock when None)."""
        task = self.rows("SELECT task_id FROM hub.session WHERE id = %s", session)[0][0]
        self.made += 1
        object_id, now = uuid7(self.now() + timedelta(milliseconds=self.made)), sealed or self.now()
        stored = bytes(size if chunk is None else chunk)
        complete = state == "complete"
        self.execute(
            "INSERT INTO hub.context_object (id, org_id, wg_id, task_id, session_id, author_id, state, chunks, size,"
            " epoch, digest, manifest_text, sig, created_at, updated_at, completed_at, kind)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, 1, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            object_id,
            ORG,
            WG,
            task,
            session,
            DEVICE,
            state,
            size,
            1 if complete else None,
            "digest" if complete else None,
            "{}" if complete else None,
            bytes(64) if complete else None,
            now,
            now,
            now if complete else None,
            kind,
        )
        self.execute(
            "INSERT INTO hub.context_chunk (object_id, chunk_index, ct, sha256) VALUES (%s, 0, %s, %s)",
            object_id,
            stored,
            hashlib.sha256(stored).digest(),
        )
        return object_id

    def objects(self) -> set[UUID]:
        return {row[0] for row in self.rows("SELECT id FROM hub.context_object")}

    def receipt(self, origin_seq: int, age: timedelta, device: UUID = DEVICE) -> None:
        self.execute(
            "INSERT INTO hub.outbox_receipt (device_id, origin_seq, item_kind, item_sha256, status, received_at)"
            " VALUES (%s, %s, 'usage', %s, 'ok', %s)",
            device,
            origin_seq,
            hashlib.sha256(str(origin_seq).encode()).digest(),
            self.now() - age,
        )

    def sample(self, age: timedelta) -> None:
        insert_sample(self.hub, "device", str(DEVICE), self.now() - age, str(DEVICE))

    def count(self, table: str) -> int:
        return int(self.rows(f"SELECT count(*) FROM hub.{table}")[0][0])
