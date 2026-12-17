"""A restore or pull batch applies all-or-nothing (Store.apply_batch).

The origin_seq gap check and the foreign row-ownership check run against live
state while each item is applied; an error anywhere in the batch must leave no
ledger insert, row change or origin cursor of that batch behind.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agent_cli.main import _sync_once, cmd_restore
from agent_cli.store import Store, StoreError

AT = "2026-08-13T12:00:00Z"


def _event(origin: str, seq: int, table: str, row_id: str, op: str = "insert") -> dict[str, Any]:
    return {
        "origin_device_id": origin,
        "origin_seq": seq,
        "table": table,
        "op": op,
        "row_id": row_id,
        "payload": {"id": row_id, "seq": seq},
        "occurred_at": AT,
    }


def _snapshot(origin: str, table: str, row_id: str) -> dict[str, Any]:
    return {
        "table": table,
        "row_id": row_id,
        "origin_device_id": origin,
        "payload": {"id": row_id},
        "updated_at": AT,
    }


def _ledger_count(store: Store, origin: str) -> int:
    row = store.conn.execute("SELECT COUNT(*) AS n FROM ledger_event WHERE origin_device_id = %s", (origin,)).fetchone()
    return int(row["n"])


class FakeHub:
    def __init__(self, *, pull: dict[str, Any] | None = None, restore: dict[str, Any] | None = None) -> None:
        self.pull_body = pull or {"events": []}
        self.restore_body = restore or {}
        self.pushed: list[list[dict[str, Any]]] = []

    def push(self, events: list[dict[str, Any]]) -> dict[str, Any]:
        self.pushed.append(events)
        return {"ok": True}

    def pull(self, cursors: dict[str, int]) -> dict[str, Any]:
        return self.pull_body

    def restore(self) -> dict[str, Any]:
        return self.restore_body

    def close(self) -> None:
        return None


def _paired(tmp_path: Path) -> Store:
    store = Store(tmp_path)
    store.set_meta("hub_url", "http://hub.example")
    store.set_meta("device_token", "tok")
    return store


def _restore(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: dict[str, Any]) -> None:
    """Run cmd_restore against ``body``; cmd_restore closes its own store."""
    monkeypatch.setattr("agent_cli.main.open_store", lambda **_kw: Store(tmp_path))
    monkeypatch.setattr("agent_cli.main._hub_from_store", lambda _s: FakeHub(restore=body))
    cmd_restore([])


# ---- restore ----


def test_restore_seq_gap_mid_batch_commits_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _paired(tmp_path)
    device = store.device_id()
    store.close()
    body = {
        "device_id": device,
        "own_events": [_event(device, 1, "session", "s1"), _event(device, 3, "session", "s3")],
    }
    with pytest.raises(StoreError, match="origin_seq gap"):
        _restore(tmp_path, monkeypatch, body)
    after = Store(tmp_path)
    try:
        assert _ledger_count(after, device) == 0
        assert after.row("session", "s1") is None
        assert after.all_cursors() == {}
    finally:
        after.close()


def test_restore_ownership_conflict_mid_batch_commits_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _paired(tmp_path)
    device = store.device_id()
    store.apply_replica_row(_snapshot("teammate", "task", "t-theirs"))
    store.close()
    body = {
        "device_id": device,
        "own_events": [_event(device, 1, "session", "s1"), _event(device, 2, "task", "t-theirs")],
    }
    with pytest.raises(StoreError, match="cannot steal"):
        _restore(tmp_path, monkeypatch, body)
    after = Store(tmp_path)
    try:
        assert _ledger_count(after, device) == 0
        assert after.row("session", "s1") is None
        theirs = after.row("task", "t-theirs")
        assert theirs is not None
        assert theirs["_origin_device_id"] == "teammate"
        assert after.all_cursors() == {}
    finally:
        after.close()


def test_restore_malformed_snapshot_rolls_back_events(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _paired(tmp_path)
    device = store.device_id()
    store.close()
    body = {
        "device_id": device,
        "own_events": [_event(device, 1, "session", "s1")],
        "inbox": [_snapshot("teammate", "activity", "a1"), "not-an-object"],
    }
    with pytest.raises(SystemExit, match="restore snapshot is not an object"):
        _restore(tmp_path, monkeypatch, body)
    after = Store(tmp_path)
    try:
        assert _ledger_count(after, device) == 0
        assert after.row("session", "s1") is None
        assert after.row("activity", "a1") is None
        assert after.all_cursors() == {}
    finally:
        after.close()


def test_restore_valid_batch_applies_fully(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _paired(tmp_path)
    device = store.device_id()
    store.close()
    body = {
        "device_id": device,
        "own_events": [_event(device, 1, "session", "s1"), _event(device, 2, "task", "t1")],
        "inbox": [_snapshot("teammate", "activity", "a1")],
        "pings": [_snapshot("teammate", "ping", "p1")],
    }
    _restore(tmp_path, monkeypatch, body)
    assert "restored events=2 snapshots=2" in capsys.readouterr().out
    after = Store(tmp_path)
    try:
        assert _ledger_count(after, device) == 2
        assert after.row("session", "s1") is not None
        assert after.row("task", "t1") is not None
        assert after.row("activity", "a1") is not None
        assert after.row("ping", "p1") is not None
        assert after.all_cursors() == {device: 2}
    finally:
        after.close()


def test_restore_accepts_legacy_events_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _paired(tmp_path)
    device = store.device_id()
    store.close()
    _restore(tmp_path, monkeypatch, {"device_id": device, "events": [_event(device, 1, "session", "s1")]})
    after = Store(tmp_path)
    try:
        assert after.row("session", "s1") is not None
        assert after.all_cursors() == {device: 1}
    finally:
        after.close()


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"device_id": "someone-else", "own_events": []}, "restore device_id does not match this device"),
        ({"own_events": None}, "restore response missing own_events"),
    ],
)
def test_restore_refuses_bad_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: dict[str, Any], message: str
) -> None:
    store = _paired(tmp_path)
    device = store.device_id()
    store.close()
    body = {"device_id": device, **body}
    with pytest.raises(SystemExit, match=message):
        _restore(tmp_path, monkeypatch, body)


# ---- sync (hub pull) ----


def test_sync_refuses_pull_without_events(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _paired(tmp_path)
    try:
        with pytest.raises(SystemExit, match="pull response missing events"):
            _sync(store, monkeypatch, {"inbox": []})
        assert store.all_cursors() == {}
    finally:
        store.close()


def _sync(store: Store, monkeypatch: pytest.MonkeyPatch, pull: dict[str, Any]) -> FakeHub:
    hub = FakeHub(pull=pull)
    monkeypatch.setattr("agent_cli.main._hub_from_store", lambda _s: hub)
    _sync_once(store)
    return hub


def test_sync_seq_gap_mid_batch_commits_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _paired(tmp_path)
    try:
        store.write("session", "insert", "own", {"id": "own"})
        hub = FakeHub(pull={"events": [_event("other", 1, "task", "t1"), _event("other", 3, "task", "t3")]})
        monkeypatch.setattr("agent_cli.main._hub_from_store", lambda _s: hub)
        with pytest.raises(StoreError, match="origin_seq gap"):
            _sync_once(store)
        assert _ledger_count(store, "other") == 0
        assert store.row("task", "t1") is None
        assert store.all_cursors() == {}
        # The push before the pull already reached the hub and stays recorded.
        assert [e["row_id"] for e in hub.pushed[0]] == ["own"]
        assert store.pending_events() == []
    finally:
        store.close()


def test_sync_ownership_conflict_mid_batch_commits_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _paired(tmp_path)
    try:
        store.apply_remote(_event("a", 1, "task", "t-a"))
        store.mark_origin("a", 1)
        pull = {
            "events": [
                _event("a", 2, "task", "t-a2"),
                _event("b", 1, "task", "t-b"),
                _event("b", 2, "task", "t-a", op="update"),
            ],
            "inbox": [_snapshot("c", "activity", "c1")],
        }
        with pytest.raises(StoreError, match="cannot steal"):
            _sync(store, monkeypatch, pull)
        assert _ledger_count(store, "a") == 1
        assert _ledger_count(store, "b") == 0
        assert store.row("task", "t-a2") is None
        assert store.row("task", "t-b") is None
        assert store.row("activity", "c1") is None
        owned = store.row("task", "t-a")
        assert owned is not None
        assert owned["_origin_device_id"] == "a"
        assert owned["seq"] == 1
        assert store.all_cursors() == {"a": 1}
    finally:
        store.close()


def test_sync_malformed_snapshot_applies_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _paired(tmp_path)
    try:
        pull = {"events": [_event("other", 1, "task", "t1")], "pings": ["not-an-object"]}
        with pytest.raises(SystemExit, match="pull snapshot is not an object"):
            _sync(store, monkeypatch, pull)
        assert _ledger_count(store, "other") == 0
        assert store.all_cursors() == {}
    finally:
        store.close()


def test_sync_valid_batch_applies_fully_and_reapplies_known_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _paired(tmp_path)
    try:
        known = _event("other", 1, "task", "t1")
        store.apply_remote(known)
        store.mark_origin("other", 1)
        pull = {
            "events": [known, _event("other", 2, "task", "t2")],
            "inbox": [_snapshot("other", "activity", "a1")],
            "subscriptions": [_snapshot("other", "session", "s-other")],
        }
        _sync(store, monkeypatch, pull)
        assert "sync pushed=0 pulled=2 snapshots=2" in capsys.readouterr().out
        assert _ledger_count(store, "other") == 2
        assert store.row("task", "t1") is not None
        assert store.row("task", "t2") is not None
        assert store.row("activity", "a1") is not None
        assert store.row("session", "s-other") is not None
        assert store.all_cursors() == {"other": 2}
    finally:
        store.close()
