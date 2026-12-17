from __future__ import annotations

import json
import os
import threading
import uuid
from pathlib import Path

import psycopg
import pytest

from agent_cli.pg import PgError, create_database, require_loopback_dsn
from agent_cli.store import Store, StoreConnectionError, StoreError


def test_require_loopback_dsn() -> None:
    require_loopback_dsn("host=127.0.0.1 port=5432 user=agent dbname=postgres")
    require_loopback_dsn("host=localhost port=5432 user=agent dbname=postgres")
    with pytest.raises(PgError, match="127.0.0.1"):
        require_loopback_dsn("host=8.8.8.8 port=5432 user=agent dbname=postgres")
    with pytest.raises(PgError, match="127.0.0.1"):
        require_loopback_dsn("postgresql://agent@8.8.8.8/postgres")
    with pytest.raises(PgError, match="service"):
        require_loopback_dsn("service=remote")


def test_write_emits_seq_and_blocks_foreign(tmp_path: Path) -> None:
    store = Store(tmp_path)
    ev = store.write("session", "insert", "s1", {"id": "s1", "kind": "human", "status": "active"})
    assert ev["origin_seq"] == 1
    assert ev["origin_device_id"] == store.device_id()
    store.apply_remote(
        {
            "origin_device_id": "other-device",
            "origin_seq": 1,
            "table": "task",
            "op": "insert",
            "row_id": "t-foreign",
            "payload": {"id": "t-foreign", "title": "theirs"},
            "occurred_at": "2026-08-13T12:00:00Z",
        }
    )
    with pytest.raises(StoreError, match="another device"):
        store.write("task", "update", "t-foreign", {"id": "t-foreign", "title": "hacked"})
    pending = store.pending_events()
    assert len(pending) == 1
    assert pending[0]["origin_seq"] == 1


def test_write_many_commits_together_and_rolls_back_second_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(tmp_path)
    try:
        writes = [
            ("session", "insert", key, {"id": key, "status": "active"})
            for key in ("s1", "s2")
        ]
        original = store._write_in_txn
        calls = 0

        def fail_second(*args):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("second write failed")
            return original(*args)

        with monkeypatch.context() as patch:
            patch.setattr(store, "_write_in_txn", fail_second)
            with pytest.raises(RuntimeError, match="second write failed"):
                store.write_many(writes)
        assert store.row("session", "s1") is None
        assert store.row("session", "s2") is None
        assert store.pending_events() == []
        events = store.write_many(writes)
        assert len(events) == 2
        assert store.row("session", "s1")["status"] == "active"
        assert store.row("session", "s2")["status"] == "active"
        assert len(store.pending_events()) == 2
    finally:
        store.close()


def test_write_many_failing_check_rolls_back_all_writes(tmp_path: Path) -> None:
    store = Store(tmp_path)
    try:
        def check() -> None:
            # A write through this connection proves the check shares the transaction.
            store._write_in_txn("session", "insert", "check", {"id": "check"})
            raise RuntimeError("ledger changed")

        with pytest.raises(RuntimeError, match="ledger changed"):
            store.write_many(
                [("session", "insert", "batch", {"id": "batch"})], check=check,
            )
        assert store.row("session", "check") is None
        assert store.row("session", "batch") is None
        assert store.pending_events() == []
    finally:
        store.close()


def test_rows_expose_updated_at_and_break_ties_by_row_id(tmp_path: Path) -> None:
    store = Store(tmp_path)
    for row_id in ("a-row", "c-row", "b-row"):
        store.write("activity", "insert", row_id, {"id": row_id})
    store.conn.execute(
        "UPDATE row_data SET updated_at = %s WHERE table_name = 'activity'",
        ("2026-01-01T00:00:00+00:00",),
    )
    store.conn.execute(
        "UPDATE row_data SET updated_at = %s WHERE table_name = 'activity' AND row_id = 'a-row'",
        ("2026-01-02T00:00:00+00:00",),
    )

    rows = store.rows("activity")

    assert [row["id"] for row in rows] == ["a-row", "c-row", "b-row"]
    assert rows[0]["_updated_at"].startswith("2026-01-02")
    assert all(row["_updated_at"] for row in rows)


def test_row_insert_sequences_uses_only_ledger_inserts_for_materialized_rows(
    tmp_path: Path,
) -> None:
    store = Store(tmp_path)
    inserted = store.write(
        "review_gate", "insert", "gate-ledger", {"id": "gate-ledger", "verdict": "approved"}
    )
    store.write(
        "review_gate", "update", "gate-ledger", {"id": "gate-ledger", "verdict": "rejected"}
    )
    store.apply_replica_row(
        {
            "table": "review_gate",
            "row_id": "gate-snapshot",
            "origin_device_id": "replica-device",
            "payload": {"id": "gate-snapshot", "verdict": "approved"},
            "updated_at": "2026-01-01T00:00:00Z",
        }
    )

    assert store.row_insert_sequences("review_gate") == {
        "gate-ledger": (store.device_id(), inserted["origin_seq"])
    }


def test_last_own_activity_insert_applies_predicate_in_origin_seq_order(
    tmp_path: Path,
) -> None:
    store = Store(tmp_path)
    store.write(
        "activity",
        "insert",
        "driver-a-snapshot",
        {
            "id": "driver-a-snapshot",
            "type": "usage.snapshot",
            "payload": {"vendor": "driver-a"},
        },
    )
    store.write(
        "activity",
        "insert",
        "driver-d-snapshot",
        {
            "id": "driver-d-snapshot",
            "type": "usage.snapshot",
            "payload": {"vendor": "driver-d"},
        },
    )
    store.write(
        "activity",
        "insert",
        "newer-driver-a-snapshot",
        {
            "id": "newer-driver-a-snapshot",
            "type": "usage.snapshot",
            "payload": {"vendor": "driver-a"},
        },
    )
    store.write(
        "activity",
        "insert",
        "newest-driver-d-snapshot",
        {
            "id": "newest-driver-d-snapshot",
            "type": "usage.snapshot",
            "payload": {"vendor": "driver-d"},
        },
    )

    event = store.last_own_activity_insert(
        "usage.snapshot",
        predicate=lambda row: row.get("payload", {}).get("vendor") == "driver-a",
    )

    assert event is not None
    assert event["id"] == "newer-driver-a-snapshot"
    assert (
        store.last_own_activity_insert(
            "usage.snapshot",
            predicate=lambda row: row.get("payload", {}).get("vendor") == "other",
        )
        is None
    )


def test_remote_gap_fail_closed(tmp_path: Path) -> None:
    store = Store(tmp_path)
    with pytest.raises(StoreError, match="gap"):
        store.apply_remote(
            {
                "origin_device_id": "other",
                "origin_seq": 2,
                "table": "task",
                "op": "insert",
                "row_id": "x",
                "payload": {"id": "x"},
                "occurred_at": "2026-08-13T12:00:00Z",
            }
        )


def test_restore_replay_own_and_replica(tmp_path: Path, pg_admin_dsn: str) -> None:
    store = Store(tmp_path / "main")
    store.write("session", "insert", "s1", {"id": "s1", "status": "active"})
    empty = Store(tmp_path / "empty", dsn=create_database(pg_admin_dsn, "t" + uuid.uuid4().hex[:16]))
    empty.set_meta("device_id", store.device_id())
    empty.apply_remote(
        {
            "origin_device_id": store.device_id(),
            "origin_seq": 1,
            "table": "session",
            "op": "insert",
            "row_id": "s1",
            "payload": {"id": "s1", "status": "active"},
            "occurred_at": "2026-08-13T12:00:00Z",
        }
    )
    empty.apply_replica_row(
        {
            "table": "task",
            "row_id": "t1",
            "origin_device_id": "teammate",
            "payload": {"id": "t1", "title": "team"},
            "updated_at": "2026-08-13T12:00:00Z",
        }
    )
    assert empty.row("session", "s1")["status"] == "active"
    assert empty.row("task", "t1")["title"] == "team"


def test_apply_replica_row_updates_own_ping_ack(tmp_path: Path) -> None:
    store = Store(tmp_path)
    pid = "ping-1"
    store.write(
        "ping",
        "insert",
        pid,
        {"id": pid, "from_login": "alice", "to_login": "bob", "acked_at": None},
    )
    store.apply_replica_row(
        {
            "table": "ping",
            "row_id": pid,
            "origin_device_id": store.device_id(),
            "payload": {"id": pid, "from_login": "alice", "to_login": "bob", "acked_at": "2026-08-13T12:00:01Z"},
            "updated_at": "2000-01-01T00:00:00Z",
        }
    )
    assert store.row("ping", pid)["acked_at"] == "2026-08-13T12:00:01Z"
    store.apply_replica_row(
        {
            "table": "ping",
            "row_id": pid,
            "origin_device_id": store.device_id(),
            "payload": {"id": pid, "from_login": "alice", "to_login": "bob", "acked_at": None},
            "updated_at": "2099-01-01T00:00:00Z",
        }
    )
    assert store.row("ping", pid)["acked_at"] == "2026-08-13T12:00:01Z"


def _own_ping(store: Store, pid: str, acked_at: str | None = None) -> dict:
    payload = {
        "id": pid,
        "from_login": "alice",
        "to_login": "bob",
        "kind": "review-request",
        "task_id": "task-1",
        "body": "please review",
        "created_at": "2026-08-13T12:00:00Z",
        "acked_at": acked_at,
    }
    store.write("ping", "insert", pid, payload)
    return payload


def _own_snapshot(store: Store, pid: str, payload: object) -> dict:
    return {
        "table": "ping",
        "row_id": pid,
        "origin_device_id": store.device_id(),
        "payload": payload,
        "updated_at": "2099-01-01T00:00:00Z",
    }


def _stored(store: Store, pid: str) -> dict:
    row = store.row("ping", pid)
    assert row is not None
    row.pop("_origin_device_id")
    return row


def test_own_ping_snapshot_without_local_row_is_dropped(tmp_path: Path) -> None:
    store = Store(tmp_path)
    store.apply_replica_row(
        _own_snapshot(
            store,
            "fabricated",
            {"id": "fabricated", "from_login": "alice", "to_login": "bob", "acked_at": "2026-08-13T12:00:01Z"},
        )
    )
    assert store.row("ping", "fabricated") is None


def test_own_ping_snapshot_does_not_touch_a_foreign_row_with_the_same_id(tmp_path: Path) -> None:
    store = Store(tmp_path)
    foreign = {"id": "p", "from_login": "carol", "to_login": "alice", "acked_at": None}
    store.apply_replica_row(
        {
            "table": "ping",
            "row_id": "p",
            "origin_device_id": "sender-device",
            "payload": foreign,
            "updated_at": "2026-08-13T12:00:00Z",
        }
    )
    store.apply_replica_row(_own_snapshot(store, "p", {**foreign, "acked_at": "2026-08-13T12:00:01Z"}))
    row = store.row("ping", "p")
    assert row["acked_at"] is None
    assert row["_origin_device_id"] == "sender-device"


def test_own_ping_snapshot_applies_only_acked_at(tmp_path: Path) -> None:
    store = Store(tmp_path)
    original = _own_ping(store, "p")
    store.apply_replica_row(
        _own_snapshot(
            store,
            "p",
            {
                "id": "p",
                "from_login": "mallory",
                "to_login": "eve",
                "kind": "question",
                "task_id": "task-evil",
                "body": "rewritten",
                "created_at": "2000-01-01T00:00:00Z",
                "injected": True,
                "acked_at": "2026-08-13T12:00:01Z",
            },
        )
    )
    assert _stored(store, "p") == {**original, "acked_at": "2026-08-13T12:00:01Z"}


def test_own_ping_snapshot_never_clears_or_moves_ack_backwards(tmp_path: Path) -> None:
    store = Store(tmp_path)
    original = _own_ping(store, "p", acked_at="2026-08-13T12:00:05Z")
    for stale in (None, "", "2026-08-13T12:00:01Z", "2026-08-13T12:00:05Z", "not a time", 17):
        store.apply_replica_row(_own_snapshot(store, "p", {**original, "acked_at": stale}))
        assert _stored(store, "p")["acked_at"] == "2026-08-13T12:00:05Z"
    store.apply_replica_row(_own_snapshot(store, "p", {**original, "body": "x"}))
    assert _stored(store, "p") == original
    # The same instant written with an offset is not newer either.
    store.apply_replica_row(_own_snapshot(store, "p", {**original, "acked_at": "2026-08-13T14:00:05+02:00"}))
    assert _stored(store, "p")["acked_at"] == "2026-08-13T12:00:05Z"
    store.apply_replica_row(_own_snapshot(store, "p", {**original, "acked_at": "2026-08-13T12:00:09Z"}))
    assert _stored(store, "p")["acked_at"] == "2026-08-13T12:00:09Z"


def test_own_ping_snapshot_compares_a_naive_ack_as_utc(tmp_path: Path) -> None:
    store = Store(tmp_path)
    original = _own_ping(store, "p", acked_at="2026-08-13T12:00:05")
    store.apply_replica_row(_own_snapshot(store, "p", {**original, "acked_at": "2026-08-13T12:00:04Z"}))
    assert _stored(store, "p")["acked_at"] == "2026-08-13T12:00:05"
    store.apply_replica_row(_own_snapshot(store, "p", {**original, "acked_at": "2026-08-13T12:00:06Z"}))
    assert _stored(store, "p")["acked_at"] == "2026-08-13T12:00:06Z"


def test_own_ping_snapshot_keeps_a_malformed_local_ack(tmp_path: Path) -> None:
    store = Store(tmp_path)
    original = _own_ping(store, "p", acked_at="garbled")
    store.apply_replica_row(_own_snapshot(store, "p", {**original, "acked_at": "2026-08-13T12:00:06Z"}))
    assert _stored(store, "p")["acked_at"] == "garbled"


def test_own_ping_snapshot_drops_non_object_payloads(tmp_path: Path) -> None:
    store = Store(tmp_path)
    original = _own_ping(store, "p")
    store.apply_replica_row(_own_snapshot(store, "p", ["acked_at", "2026-08-13T12:00:06Z"]))
    assert _stored(store, "p") == original
    store.conn.execute(
        "UPDATE row_data SET payload = %s WHERE table_name = 'ping' AND row_id = 'p'", ('"text"',)
    )
    store.apply_replica_row(_own_snapshot(store, "p", {**original, "acked_at": "2026-08-13T12:00:06Z"}))
    found = store.conn.execute(
        "SELECT payload FROM row_data WHERE table_name = 'ping' AND row_id = 'p'"
    ).fetchone()
    assert found["payload"] == '"text"'


def test_own_snapshot_of_another_table_is_still_dropped(tmp_path: Path) -> None:
    store = Store(tmp_path)
    store.write("task", "insert", "t1", {"id": "t1", "title": "mine"})
    store.apply_replica_row(
        {
            "table": "task",
            "row_id": "t1",
            "origin_device_id": store.device_id(),
            "payload": {"id": "t1", "title": "hub"},
            "updated_at": "2099-01-01T00:00:00Z",
        }
    )
    store.apply_replica_row(
        {
            "table": "task",
            "row_id": "t2",
            "origin_device_id": store.device_id(),
            "payload": {"id": "t2", "title": "hub"},
            "updated_at": "2099-01-01T00:00:00Z",
        }
    )
    assert store.row("task", "t1")["title"] == "mine"
    assert store.row("task", "t2") is None


def test_foreign_ping_snapshot_behaviour_is_unchanged(tmp_path: Path) -> None:
    store = Store(tmp_path)

    def snapshot(payload: object, updated_at: str) -> dict:
        return {
            "table": "ping",
            "row_id": "p",
            "origin_device_id": "sender-device",
            "payload": payload,
            "updated_at": updated_at,
        }

    base = {"id": "p", "from_login": "carol", "to_login": "alice", "body": "hi", "acked_at": None}
    store.apply_replica_row(snapshot(base, "2026-08-13T12:00:00Z"))
    assert store.row("ping", "p")["body"] == "hi"
    # The sender may edit its ping; an older snapshot time still applies for pings.
    store.apply_replica_row(snapshot({**base, "body": "edited"}, "2026-08-13T11:00:00Z"))
    assert store.row("ping", "p")["body"] == "edited"
    store.apply_replica_row(snapshot({**base, "acked_at": "2026-08-13T12:01:00Z"}, "2026-08-13T12:01:00Z"))
    assert store.row("ping", "p")["acked_at"] == "2026-08-13T12:01:00Z"
    # A snapshot without an ack keeps the stored ack but takes the other fields.
    store.apply_replica_row(snapshot({**base, "body": "again"}, "2026-08-13T12:02:00Z"))
    row = store.row("ping", "p")
    assert row["acked_at"] == "2026-08-13T12:01:00Z"
    assert row["body"] == "again"
    # A non-object payload is stored as before, and a later merge fails loud on it.
    store.apply_replica_row(snapshot("raw", "2026-08-13T12:03:00Z"))
    with pytest.raises(StoreError, match="not an object"):
        store.apply_replica_row(snapshot(base, "2026-08-13T12:04:00Z"))


def test_apply_replica_row_remaining_paths(tmp_path: Path) -> None:
    store = Store(tmp_path)
    with pytest.raises(StoreError, match="missing table"):
        store.apply_replica_row({"row_id": "x", "origin_device_id": "teammate", "payload": {}})
    store.write("session", "insert", "mine", {"id": "mine", "kind": "human", "status": "active"})

    def mail(row_id: str, inner: dict, kind: str = "message") -> dict:
        return {
            "table": "activity",
            "row_id": row_id,
            "origin_device_id": "teammate",
            "payload": {"id": row_id, "type": kind, "session_id": "theirs", "payload": inner},
            "updated_at": "2026-08-13T12:00:00Z",
        }

    # Without a relay login no `_github_login` is set; wake=False claims the owned wake.
    store.apply_replica_row(mail("owned", {"to_session": "mine"}), wake=False)
    assert "_github_login" not in store.row("activity", "owned")
    store.apply_replica_row(mail("foreign", {"to_session": "theirs"}), wake=False)
    store.apply_replica_row(mail("no-target", {}), wake=False)
    store.apply_replica_row(mail("other-type", {"to_session": "mine"}, kind="note"), wake=False)
    queued = store.conn.execute(
        "SELECT activity_id, delivered_at FROM wake_queue ORDER BY activity_id"
    ).fetchall()
    assert [row["activity_id"] for row in queued] == ["owned"]
    assert queued[0]["delivered_at"] is not None


def _hold_ping_row(store: Store, pid: str, payload: dict):
    """Another process: an uncommitted write of the ping that holds its row lock."""
    other = psycopg.connect(store.dsn, autocommit=False)
    other.execute(
        "UPDATE row_data SET payload = %s WHERE table_name = 'ping' AND row_id = %s",
        (json.dumps(payload), pid),
    )
    return other


def _run_blocked(call) -> threading.Thread:
    errors: list[BaseException] = []

    def run() -> None:
        try:
            call()
        except BaseException as exc:  # pragma: no cover - surfaced by the assert below
            errors.append(exc)

    worker = threading.Thread(target=run, daemon=True)
    worker.errors = errors  # type: ignore[attr-defined]
    worker.start()
    worker.join(0.5)
    assert worker.is_alive(), "the merge must wait for the other process's transaction"
    return worker


def test_foreign_ping_ack_merge_waits_for_a_concurrent_ack(tmp_path: Path) -> None:
    store = Store(tmp_path)
    base = {"id": "p", "from_login": "carol", "to_login": "alice", "body": "hi", "acked_at": None}
    store.apply_replica_row(
        {
            "table": "ping",
            "row_id": "p",
            "origin_device_id": "sender-device",
            "payload": base,
            "updated_at": "2026-08-13T12:00:00Z",
        }
    )
    other = _hold_ping_row(store, "p", {**base, "acked_at": "2026-08-13T12:01:00Z"})
    try:
        worker = _run_blocked(
            lambda: store.apply_replica_row(
                {
                    "table": "ping",
                    "row_id": "p",
                    "origin_device_id": "sender-device",
                    "payload": base,
                    "updated_at": "2026-08-13T12:02:00Z",
                }
            )
        )
        other.commit()
    finally:
        other.close()
    worker.join(10)
    assert not worker.is_alive()
    assert worker.errors == []  # type: ignore[attr-defined]
    assert store.row("ping", "p")["acked_at"] == "2026-08-13T12:01:00Z"


def test_own_ping_ack_merge_waits_for_a_concurrent_newer_ack(tmp_path: Path) -> None:
    store = Store(tmp_path)
    original = _own_ping(store, "p")
    other = _hold_ping_row(store, "p", {**original, "acked_at": "2026-08-13T12:00:09Z"})
    try:
        worker = _run_blocked(
            lambda: store.apply_replica_row(
                _own_snapshot(store, "p", {**original, "acked_at": "2026-08-13T12:00:05Z"})
            )
        )
        other.commit()
    finally:
        other.close()
    worker.join(10)
    assert not worker.is_alive()
    assert worker.errors == []  # type: ignore[attr-defined]
    assert _stored(store, "p")["acked_at"] == "2026-08-13T12:00:09Z"


def test_foreign_ping_merge_waits_for_the_ping_lock_before_the_row_exists(tmp_path: Path) -> None:
    store = Store(tmp_path)
    acked = {"id": "new", "from_login": "carol", "to_login": "alice", "body": "hi", "acked_at": "2026-08-13T12:01:00Z"}
    # Another process merges the same ping first: it holds the per-ping lock while
    # the row does not exist yet, so no row lock can order the two merges.
    other = psycopg.connect(store.dsn, autocommit=False)
    try:
        other.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("ping:new",))
        assert store.row("ping", "new") is None
        worker = _run_blocked(
            lambda: store.apply_replica_row(
                {
                    "table": "ping",
                    "row_id": "new",
                    "origin_device_id": "sender-device",
                    "payload": {**acked, "body": "edited", "acked_at": None},
                    "updated_at": "2026-08-13T12:02:00Z",
                }
            )
        )
        other.execute(
            "INSERT INTO row_data (table_name, row_id, origin_device_id, payload, updated_at) "
            "VALUES ('ping', 'new', 'sender-device', %s, '2026-08-13T12:01:00Z')",
            (json.dumps(acked),),
        )
        other.commit()
    finally:
        other.close()
    worker.join(10)
    assert not worker.is_alive()
    assert worker.errors == []  # type: ignore[attr-defined]
    row = store.row("ping", "new")
    assert row["_origin_device_id"] == "sender-device"
    assert row["body"] == "edited"
    assert row["acked_at"] == "2026-08-13T12:01:00Z"


def test_replica_mail_preserves_only_relay_authenticated_github_login(tmp_path: Path) -> None:
    store = Store(tmp_path)
    store.apply_replica_row(
        {
            "table": "activity",
            "row_id": "mail",
            "origin_device_id": "reviewer-device",
            "github_login": "Allowed-Reviewer",
            "payload": {
                "id": "mail",
                "type": "message",
                "session_id": "reviewer-session",
                "payload": {"to_session": "worker", "payload": {"kind": "test"}},
                "execution_status": "pending",
                "_github_login": "spoofed",
                "github_login": "also-spoofed",
            },
            "updated_at": "2026-08-13T12:00:01Z",
        }
    )
    saved = store.row("activity", "mail")
    assert saved["_github_login"] == "allowed-reviewer"
    assert "github_login" not in saved


def test_apply_replica_row_compares_updated_at_as_timestamptz(tmp_path: Path) -> None:
    store = Store(tmp_path)
    store.apply_replica_row(
        {
            "table": "task",
            "row_id": "t1",
            "origin_device_id": "teammate",
            "payload": {"id": "t1", "title": "old"},
            "updated_at": "2026-08-13T12:00:00Z",
        }
    )
    store.apply_replica_row(
        {
            "table": "task",
            "row_id": "t1",
            "origin_device_id": "teammate",
            "payload": {"id": "t1", "title": "new"},
            "updated_at": "2026-08-13T12:00:00.5Z",
        }
    )
    assert store.row("task", "t1")["title"] == "new"


def test_apply_replica_row_rejects_invented_web_origin(tmp_path: Path) -> None:
    store = Store(tmp_path)
    pid = "ping-1"
    store.apply_replica_row(
        {
            "table": "ping",
            "row_id": pid,
            "origin_device_id": "web",
            "payload": {"id": pid, "from_login": "alice", "to_login": "bob", "acked_at": "2026-08-13T12:00:01Z"},
            "updated_at": "2026-08-13T12:00:01Z",
        }
    )
    with pytest.raises(StoreError, match="cannot steal"):
        store.apply_replica_row(
            {
                "table": "ping",
                "row_id": pid,
                "origin_device_id": "sender-device",
                "payload": {"id": pid, "from_login": "alice", "to_login": "bob", "acked_at": "2026-08-13T12:00:01Z"},
                "updated_at": "2026-08-13T12:00:02Z",
            }
        )


def test_identity_survives_database_wipe(tmp_path: Path, pg_admin_dsn: str) -> None:
    store = Store(tmp_path)
    device_id = store.device_id()
    store.set_meta("github_login", "alice")
    store.write("session", "insert", "s1", {"id": "s1", "status": "active"})
    store.close()
    wiped = Store(tmp_path, dsn=create_database(pg_admin_dsn, "t" + uuid.uuid4().hex[:16]))
    assert wiped.device_id() == device_id
    assert wiped.meta("github_login") == "alice"
    assert wiped.row("session", "s1") is None


def test_save_identity_tmp_uses_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = Store(tmp_path)
    captured: list[Path] = []
    original = Path.replace

    def fake_replace(self: Path, target: Path | str) -> Path:
        captured.append(self)
        return original(self, target)

    monkeypatch.setattr(Path, "replace", fake_replace)
    store.save_identity()
    assert len(captured) == 1
    tmp = captured[0]
    assert str(os.getpid()) in tmp.name
    assert tmp.name == f"device.json.tmp.{os.getpid()}"
    assert not (tmp_path / "device.json.tmp").exists()
    assert (tmp_path / "device.json").is_file()


def test_save_identity_unlinks_tmp_when_replace_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = Store(tmp_path)
    tmp_name = f"device.json.tmp.{os.getpid()}"

    def boom(self: Path, target: Path | str) -> Path:
        raise OSError("replace failed")

    monkeypatch.setattr(Path, "replace", boom)
    with pytest.raises(OSError, match="replace failed"):
        store.save_identity()
    assert not (tmp_path / tmp_name).exists()


def test_store_rejects_mismatched_device_json(tmp_path: Path) -> None:
    store = Store(tmp_path)
    store.close()
    ident = json.loads((tmp_path / "device.json").read_text(encoding="utf-8"))
    ident["device_id"] = "00000000-0000-0000-0000-000000000000"
    (tmp_path / "device.json").write_text(json.dumps(ident) + "\n", encoding="utf-8")
    with pytest.raises(StoreError, match="does not match this database"):
        Store(tmp_path)


def test_notify_on_owned_message_and_pr_merged(tmp_path: Path) -> None:
    import psycopg

    store = Store(tmp_path)
    store.write("session", "insert", "inbox", {"id": "inbox", "kind": "human", "status": "active"})
    with psycopg.connect(store.dsn, autocommit=True) as conn:
        conn.execute("LISTEN agent_inbox")
        mail_id = "act-mail"
        store.write(
            "activity",
            "insert",
            mail_id,
            {
                "id": mail_id,
                "session_id": "other",
                "type": "message",
                "payload": {"to_session": "inbox", "body": "hi"},
                "execution_status": "pending",
            },
        )
        got = next(conn.notifies(timeout=2.0), None)
        assert got is not None
        assert got.payload == mail_id
        merged_id = "act-merged"
        store.write(
            "activity",
            "insert",
            merged_id,
            {
                "id": merged_id,
                "session_id": "inbox",
                "type": "pr.merged",
                "payload": {"repo": "o/r", "number": 1},
                "execution_status": "done",
            },
        )
        got = next(conn.notifies(timeout=2.0), None)
        assert got is not None
        assert got.payload == merged_id


def test_no_notify_for_message_to_foreign_session(tmp_path: Path) -> None:
    import psycopg

    store = Store(tmp_path)
    store.apply_replica_row(
        {
            "table": "session",
            "row_id": "foreign",
            "origin_device_id": "other-device",
            "payload": {"id": "foreign", "kind": "human", "status": "active"},
            "updated_at": "2026-08-13T12:00:00Z",
        }
    )
    with psycopg.connect(store.dsn, autocommit=True) as conn:
        conn.execute("LISTEN agent_inbox")
        store.write(
            "activity",
            "insert",
            "act-out",
            {
                "id": "act-out",
                "session_id": "local",
                "type": "message",
                "payload": {"to_session": "foreign", "body": "hi"},
                "execution_status": "pending",
            },
        )
        assert next(conn.notifies(timeout=0.4), None) is None


def test_no_notify_for_owned_issue_assigned(tmp_path: Path) -> None:
    import psycopg

    store = Store(tmp_path)
    store.write(
        "session",
        "insert",
        "assigned",
        {"id": "assigned", "kind": "runner", "status": "active"},
    )
    with psycopg.connect(store.dsn, autocommit=True) as conn:
        conn.execute("LISTEN agent_inbox")
        store.write(
            "activity",
            "insert",
            "asg-1",
            {
                "id": "asg-1",
                "session_id": "assigned",
                "type": "issue.assigned",
                "payload": {"repo": "Owner/repo", "number": 1},
                "execution_status": "done",
            },
        )
        assert next(conn.notifies(timeout=0.4), None) is None


def test_no_notify_for_foreign_issue_assigned(tmp_path: Path) -> None:
    import psycopg

    store = Store(tmp_path)
    store.write(
        "session",
        "insert",
        "assigned",
        {"id": "assigned", "kind": "runner", "status": "active"},
    )
    with psycopg.connect(store.dsn, autocommit=True) as conn:
        conn.execute("LISTEN agent_inbox")
        store.apply_replica_row(
            {
                "table": "activity",
                "row_id": "foreign-asg",
                "origin_device_id": "other-device",
                "payload": {
                    "id": "foreign-asg",
                    "session_id": "assigned",
                    "type": "issue.assigned",
                    "payload": {"repo": "Owner/repo", "number": 1},
                    "execution_status": "done",
                },
                "updated_at": "2026-08-13T12:00:00Z",
            }
        )
        assert next(conn.notifies(timeout=0.4), None) is None


def test_apply_remote_idempotent_does_not_renotify(tmp_path: Path) -> None:
    import psycopg

    store = Store(tmp_path)
    store.write("session", "insert", "inbox", {"id": "inbox", "kind": "human", "status": "active"})
    event = store.write(
        "activity",
        "insert",
        "act-mail",
        {
            "id": "act-mail",
            "session_id": "other",
            "type": "message",
            "payload": {"to_session": "inbox", "body": "hi"},
            "execution_status": "pending",
        },
    )
    with psycopg.connect(store.dsn, autocommit=True) as conn:
        conn.execute("LISTEN agent_inbox")
        store.apply_remote(event)
        assert next(conn.notifies(timeout=0.4), None) is None


def test_notify_agent_work_on_owned_pending_subscription_set(tmp_path: Path) -> None:
    import psycopg

    store = Store(tmp_path)
    store.write("session", "insert", "s1", {"id": "s1", "kind": "human", "status": "active"})
    with psycopg.connect(store.dsn, autocommit=True) as conn:
        conn.execute("LISTEN agent_work")
        act_id = "act-sub"
        store.write(
            "activity",
            "insert",
            act_id,
            {
                "id": act_id,
                "session_id": "s1",
                "type": "subscription.set",
                "payload": {"subscriptions": [{"match": {"type": "message"}}]},
                "execution_status": "pending",
            },
        )
        got = next(conn.notifies(timeout=2.0), None)
        assert got is not None
        assert got.payload == act_id


def test_no_agent_work_notify_for_foreign_replica_pending(tmp_path: Path) -> None:
    import psycopg

    store = Store(tmp_path)
    store.write("session", "insert", "s1", {"id": "s1", "kind": "human", "status": "active"})
    with psycopg.connect(store.dsn, autocommit=True) as conn:
        conn.execute("LISTEN agent_work")
        store.apply_replica_row(
            {
                "table": "activity",
                "row_id": "foreign-sub",
                "origin_device_id": "other-device",
                "payload": {
                    "id": "foreign-sub",
                    "session_id": "s1",
                    "type": "subscription.set",
                    "payload": {"subscriptions": [{"match": {"type": "message"}}]},
                    "execution_status": "pending",
                },
                "updated_at": "2026-08-13T12:00:00Z",
            }
        )
        assert next(conn.notifies(timeout=0.4), None) is None


def test_pg_errors_translate_to_store_connection_error_on_the_reconnect_path_methods(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression test: a lost/reset postgres connection raises
    psycopg.OperationalError, a plain Exception - not caught by cmd_sync's
    --follow reconnect loop, which only handles StoreConnectionError (a
    StoreError subclass, deliberately distinct from a StoreError raised for a
    genuine data problem like a conflicting event or an origin_seq gap - see
    test_write_emits_seq_and_blocks_foreign and test_remote_gap_fail_closed
    above, which must keep failing loud, not retry; and see
    test_data_integrity_pg_errors_are_not_classified_as_connection_errors below,
    which confirms a DataError does NOT get this same translation).
    Every Store method the reconnect path calls directly must translate
    psycopg.OperationalError into StoreConnectionError so a transient local DB
    blip is
    retried instead of killing the process."""
    import psycopg

    store = Store(tmp_path)
    store.write("session", "insert", "s1", {"id": "s1", "kind": "human", "status": "active"})

    def broken_execute(*args: object, **kwargs: object) -> None:
        raise psycopg.OperationalError("server closed the connection unexpectedly")

    monkeypatch.setattr(store.conn, "execute", broken_execute)

    event = {
        "origin_device_id": "other",
        "origin_seq": 1,
        "table": "task",
        "op": "insert",
        "row_id": "x",
        "payload": {"id": "x"},
        "occurred_at": "2026-08-13T12:00:00Z",
    }
    replica_row = {
        "table": "session",
        "row_id": "s2",
        "origin_device_id": "other",
        "payload": {"id": "s2"},
    }
    calls = [
        lambda: store.meta("device_id"),
        lambda: store.pending_events(),
        lambda: store.mark_pushed(1),
        lambda: store.mark_origin("other", 1),
        lambda: store.all_cursors(),
        lambda: store.rows("session"),
        lambda: store.apply_remote(event),
        lambda: store.apply_replica_row(replica_row),
        lambda: store.row("session", "s1"),
        lambda: store.write("session", "update", "s1", {"id": "s1", "kind": "human", "status": "active"}),
    ]
    for call in calls:
        with pytest.raises(StoreConnectionError):
            call()


def test_data_integrity_pg_errors_are_not_classified_as_connection_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression test: _wrap_pg_errors used to translate ANY psycopg.Error into
    StoreConnectionError, including genuine data/query problems (DataError,
    IntegrityError, ProgrammingError, ...) that are not connection issues at all.
    Those would then be misrouted into cmd_sync's retry-forever reconnect loop
    instead of failing loud - the exact class of bug already fixed once for
    StoreError raised directly by application code (see
    test_generic_store_error_from_sync_is_not_retried in
    test_sync_follow_reconnect.py). Only OperationalError/InterfaceError - actual
    connection-loss signals - should become StoreConnectionError; anything else
    must still become a plain (non-retryable) StoreError."""
    import psycopg

    store = Store(tmp_path)
    store.write("session", "insert", "s1", {"id": "s1", "kind": "human", "status": "active"})

    def broken_execute(*args: object, **kwargs: object) -> None:
        raise psycopg.DataError("invalid input syntax for type timestamp")

    monkeypatch.setattr(store.conn, "execute", broken_execute)

    with pytest.raises(StoreError) as excinfo:
        store.meta("device_id")
    assert not isinstance(excinfo.value, StoreConnectionError), (
        "a genuine data error must not be classified as a retryable connection error"
    )


def test_reconnect_opens_a_fresh_connection(tmp_path: Path) -> None:
    """Regression test: reconnect() must actually replace the dead connection, not
    just discard it - a StoreConnectionError being non-fatal to the caller is only
    useful if a subsequent call can succeed again."""
    store = Store(tmp_path)
    old_conn = store.conn
    store.write("session", "insert", "s1", {"id": "s1", "kind": "human", "status": "active"})

    old_conn.close()
    with pytest.raises(StoreConnectionError):
        store.meta("device_id")

    store.reconnect()

    assert store.conn is not old_conn
    assert store.meta("device_id") == store.device_id()


def test_try_exclusive_takes_the_lock_of_exclusive_without_waiting(
    tmp_path: Path,
) -> None:
    first = Store(tmp_path)
    second = Store(tmp_path)
    try:
        with first.exclusive("worker"):
            with second.try_exclusive("worker") as held:
                assert held is False
            with first.try_exclusive("worker") as held:
                assert held is True
            with second.try_exclusive("worker") as held:
                assert held is False
            with second.try_exclusive("another") as held:
                assert held is True
        with second.try_exclusive("worker") as held:
            assert held is True
            with first.try_exclusive("worker") as other:
                assert other is False
        with first.try_exclusive("worker") as held:
            assert held is True
    finally:
        first.close()
        second.close()


def test_activity_of_types_returns_own_rows_of_the_given_types(tmp_path: Path) -> None:
    store = Store(tmp_path)
    try:
        for row_id, activity_type in (
            ("event", "order.event"),
            ("reply", "order.reply"),
            ("mail", "message"),
        ):
            store.write(
                "activity",
                "insert",
                row_id,
                {"id": row_id, "type": activity_type, "payload": {}},
            )
        event = store.activity_of_types(("order.event",))
        assert [row["id"] for row in event] == ["event"]
        both = store.activity_of_types(("order.event", "order.reply"))
        assert {row["id"] for row in both} == {"event", "reply"}
        assert store.activity_of_types(()) == []
        assert event[0]["_origin_device_id"] == store.device_id()
        assert event[0]["_updated_at"]
    finally:
        store.close()


def test_activity_of_types_ignores_foreign_rows(tmp_path: Path) -> None:
    store = Store(tmp_path)
    try:
        store.apply_replica_row(
            {
                "table": "activity",
                "row_id": "foreign-reply",
                "origin_device_id": "other-device",
                "payload": {
                    "id": "foreign-reply",
                    "type": "order.reply",
                    "payload": {},
                },
                "updated_at": "2026-01-01T00:00:00Z",
            }
        )
        assert store.activity_of_types(("order.reply",)) == []
    finally:
        store.close()


def test_activity_of_types_ignores_a_nested_type_match(tmp_path: Path) -> None:
    store = Store(tmp_path)
    try:
        store.write(
            "activity",
            "insert",
            "nested",
            {
                "id": "nested",
                "type": "message",
                "payload": {"type": "order.event"},
            },
        )
        assert store.activity_of_types(("order.event",)) == []
    finally:
        store.close()
