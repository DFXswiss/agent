"""U-HUB-storage (measured): the cleanup and the reclaim on a hub filled like the production hub of 1 December, at
1/100 of its size (HOT-37, ADR-111). The measurement there (read only): `context_chunk` 9.8 GB in 5200 chunks,
`event` 6.4 GB with 3.4 million `session.terminal` events (3.9 GB), `session.tool` 434 MB, `session.file` 160 MB,
`workvm.run` 63 MB, `session.hook` 41 MB, `operation.result` 30 MB, `browser.action` 16 MB, `session.output` 10 MB;
`outbox_receipt` 683 MB (3.6 million), `metric_sample` 484 MB (1.15 million), `audit` 224 MB.

Every sealed byte is random (ciphertext does not compress). The hub is a week old, so the operator runs the cleanup
with `--closed-days 1` (the runbook). The test prints the sizes before and after (`pytest -s`) and asserts the bounds:
the terminal recording of ended sessions, the superseded checkpoints, the receipts below the device's position and
the raw samples older than 7 h are gone; everything that is the tasks' record stays.
"""

from __future__ import annotations

import io
import json
import os
import re
import time
from datetime import timedelta
from typing import Any
from uuid import UUID

from agent_hub.storage import cleanup, reclaim
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.storage.support import DEVICE, ORG, WG, Store

SCALE = 100
SESSIONS = 100
LIVE = 10
KINDS = {  # kind: (events at 1/100, sealed bytes each), from the production measurement
    "session.terminal": (34_000, 1_150),
    "session.tool": (2_000, 2_170),
    "session.file": (800, 2_000),
    "workvm.run": (300, 2_100),
    "session.hook": (400, 1_025),
    "operation.result": (300, 1_000),
    "browser.action": (160, 1_000),
    "session.output": (100, 1_000),
}
TASKS = 13
CHECKPOINTS_PER_TASK = 4
CHUNK = 1_900_000
RECEIPTS = 36_000
SAMPLES = 11_500


def _events(store: Store, sessions: list[UUID]) -> None:
    rows: list[tuple[Any, ...]] = []
    for kind, (count, size) in KINDS.items():
        for number in range(count):
            rows.append((kind, sessions[number % len(sessions)], size))
    now = store.now()
    with store.hub.pool.connection() as connection, connection.transaction():
        with connection.cursor().copy(
            "COPY hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, session_id, author_id, author_kind, kind,"
            " ref, epoch, ts, lh, header_text, ct, sig, size, received_at) FROM STDIN"
        ) as copy:
            for seq, (kind, session, size) in enumerate(rows, start=1):
                copy.write_row(
                    (WG, seq, UUID(new_id()), "wg", ORG, WG, session, DEVICE, "device", kind, "", 1, now, 0, "{}",
                     os.urandom(size), os.urandom(64), size, now)
                )  # fmt: skip
        connection.execute(
            "INSERT INTO hub.scope_head (scope_id, scope, seq) VALUES (%s, 'wg', %s)"
            " ON CONFLICT (scope_id) DO UPDATE SET seq = EXCLUDED.seq",
            (WG, len(rows)),
        )
    store.cover(WG, len(rows))


def _checkpoints(store: Store) -> None:
    for number in range(TASKS):
        closed = number < 6  # 2.4 of 5.8 GB belonged to closed tasks
        session = store.session(store.task(closed_days=2) if closed else store.task())
        for _ in range(CHECKPOINTS_PER_TASK):
            store.checkpoint(session, size=CHUNK)
    with store.hub.pool.connection() as connection, connection.transaction():
        for (object_id,) in connection.execute("SELECT object_id FROM hub.context_chunk").fetchall():
            connection.execute(
                "UPDATE hub.context_chunk SET ct = %s WHERE object_id = %s", (os.urandom(CHUNK), object_id)
            )


def _receipts_and_samples(store: Store) -> None:
    now = store.now()
    with store.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.device_stream (device_id, last_origin_seq) VALUES (%s, %s)"
            " ON CONFLICT (device_id) DO UPDATE SET last_origin_seq = EXCLUDED.last_origin_seq",
            (DEVICE, RECEIPTS),
        )
        with connection.cursor().copy(
            "COPY hub.outbox_receipt (device_id, origin_seq, item_kind, item_sha256, status, received_at) FROM STDIN"
        ) as copy:
            for seq in range(1, RECEIPTS + 1):
                age = timedelta(days=7) * (RECEIPTS - seq) / RECEIPTS
                copy.write_row((DEVICE, seq, "usage", os.urandom(32), "ok", now - age))
    for number in range(SAMPLES):
        store.sample(timedelta(hours=48) * number / SAMPLES)
    # the rollup pass has folded up to the raw retention's edge (ADR-477: a bucket not folded keeps its samples)
    store.execute("UPDATE hub.metric_rollup_cursor SET folded_through = %s", now - timedelta(hours=7))


def _vacuumed(connection: Any) -> None:
    """Rewrite the tables until only their live rows are left: a snapshot of a parallel test on the same server can
    keep dead rows for a moment (`VACUUM VERBOSE` then keeps more row versions than the table has rows)."""
    notices: list[str] = []
    connection.add_notice_handler(lambda notice: notices.append(str(notice.message_primary)))
    for _attempt in range(60):
        notices.clear()
        for table in reclaim.TABLES:  # a fresh table: the size of what it holds
            connection.execute(f"VACUUM (FULL, VERBOSE, ANALYZE) hub.{table}")
        kept = {
            found[1]: int(found[2])
            for line in notices
            if (found := re.search(r'"hub\.([a-z_]+)": found [0-9]+ removable, ([0-9]+) nonremovable', line))
        }
        rows = {table: int(connection.execute(f"SELECT count(*) FROM hub.{table}").fetchone()[0]) for table in kept}
        if all(kept[table] <= rows[table] for table in kept):
            return
        time.sleep(1)


def _sizes(migrated_db: HubDatabase) -> dict[str, int]:
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as connection:
        _vacuumed(connection)
        rows = connection.execute(
            "SELECT c.relname::text, pg_catalog.pg_total_relation_size(c.oid) FROM pg_catalog.pg_class c"
            " JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'hub' AND c.relkind = 'r'"
            " AND c.relname = ANY(%s)",
            (list(reclaim.TABLES),),
        ).fetchall()
    return {str(row[0]): int(row[1]) for row in rows}


def _kinds(store: Store) -> dict[str, tuple[int, int]]:
    rows = store.rows("SELECT kind, count(*), sum(size) FROM hub.event GROUP BY kind ORDER BY kind")
    return {str(row[0]): (int(row[1]), int(row[2])) for row in rows}


def test_the_production_backlog_at_one_hundredth(store: Store, migrated_db: HubDatabase) -> None:
    sessions = [store.session(age=3600 * 5) for _ in range(SESSIONS)]
    for session in sessions[LIVE:]:
        store.execute(
            "UPDATE hub.session SET state = 'stopped', ended_at = %s WHERE id = %s",
            store.now() - timedelta(hours=3),
            session,
        )
    _events(store, sessions)
    _checkpoints(store)
    _receipts_and_samples(store)
    before, kinds_before = _sizes(migrated_db), _kinds(store)

    out = io.StringIO()
    settings = cleanup.Settings(keep=1, closed_days=1, batch=2000, pause_ms=0)
    done = cleanup.cleanup(cleanup.Run(store.hub.pool, store.now(), settings, out))
    after, kinds_after = _sizes(migrated_db), _kinds(store)

    report = {
        "scale": f"1/{SCALE}",
        "removed": {phase: [pruned.events, pruned.bytes] for phase, pruned in done.items()},
        "bytes_before": before,
        "bytes_after": after,
        "total_before": sum(before.values()),
        "total_after": sum(after.values()),
        "events_before": kinds_before,
        "events_after": kinds_after,
    }
    print("HOT-37 measured sizes " + json.dumps(report, sort_keys=True))

    # no terminal recording is left, of live or ended sessions (rule E-46)
    assert "session.terminal" not in kinds_after
    # the tasks' record stays whole
    for kind in KINDS:
        if kind != "session.terminal":
            assert kinds_after[kind] == kinds_before[kind]
    # one checkpoint per open task, none of the closed ones
    assert store.count("context_object") == TASKS - 6
    # receipts: the hour below the position and the position; samples: the last 7 h
    assert store.count("outbox_receipt") < RECEIPTS / 100, report
    assert store.count("metric_sample") <= SAMPLES * 7 / 48 + 1
    assert after["context_chunk"] < before["context_chunk"] / 6
    assert after["event"] < before["event"] / 2
    # (the two small tables are bounded by their row counts above: a vacuum beside other test databases of the same
    # server may keep their dead rows a little longer, so their bytes are reported, not asserted)
