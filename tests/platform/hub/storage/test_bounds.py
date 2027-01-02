"""U-HUB-storage (lock against relapse, HOT-37, ADR-111 section 4): every table of the hub has a named bound, the
tables that grow with time have a retention rule, and the database size per active task is published."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

import pytest

from agent_hub.backup.tables import schema_tables
from agent_hub.storage import bounds, jobs, textfile
from agent_hub.storage.history import ARCHIVED, KEEP_TABLES, NOT_ARCHIVED
from agent_hub.storage.sizes import Sizes
from tests.platform.hub.storage.support import Store


def test_every_table_has_a_bound(store: Store) -> None:
    with store.hub.pool.connection() as connection:
        tables = set(schema_tables(connection))
    missing = sorted(tables - set(bounds.BOUNDS))
    assert missing == [], f"a table without a storage bound (agent_hub.storage.bounds): {missing}"
    assert sorted(set(bounds.BOUNDS) - tables) == []
    assert {kind for kind, _why in bounds.BOUNDS.values()} <= set(bounds.KINDS)
    assert all(why for _kind, why in bounds.BOUNDS.values())


def test_what_grows_with_time_has_a_retention() -> None:
    assert {table for table in bounds.GROWING if bounds.BOUNDS[table][0] != "retention"} == set()


def test_the_keep_tables_are_records() -> None:
    """Rule E-66: no reader needs the row history and the archives; every archived table names its archive."""
    assert {table: bounds.BOUNDS[table][0] for table in KEEP_TABLES} == dict.fromkeys(KEEP_TABLES, "record")
    for table in ARCHIVED:
        assert f"live rows move to {table}_removed" in bounds.BOUNDS[table][1]
    assert bounds.BOUNDS["ui_health_daily"][0] == bounds.BOUNDS["session_ping"][0] == "record"


def test_each_archive_names_how_its_rows_go() -> None:
    """The reason of every archive says how its rows really go: the classes of `agent-hub storage-cleanup` that remove
    them (`agent_hub.storage.classes`) and the one emptying of six archives by `20261215011719_empty_six_archives`,
    which does not touch the object archives."""
    assert set(bounds._ARCHIVE_REMOVAL) == set(ARCHIVED)
    assert set(bounds._ARCHIVE_ENDED) == set(NOT_ARCHIVED)
    emptied = "once by 20261215011719_empty_six_archives"
    expected = {
        "context_object_removed": ["never removed"],
        "attachment_object_removed": ["never removed"],
        "context_chunk_removed": [
            "removed 72 hours after they came (storage.context_archive, ADR-3022)",
            "by the classes checkpoint-superseded (#1127)",
            "checkpoint-oversized-archive and log-archive",
            emptied,
        ],
        "metric_sample_removed": ["no new rows", emptied, "once by 20270101210200_metric_sample_archive_ends"],
        "attachment_chunk_removed": [f"removed only {emptied}; no class removes them"],
        "metric_rollup_removed": [f"removed only {emptied}; no class removes them"],
        "outbox_receipt_removed": ["no new rows", "the class receipt-archive", emptied],
        "request_nonce_removed": ["no new rows", "the class nonce-archive", emptied],
    }
    assert set(expected) == {f"{table}_removed" for table in (*ARCHIVED, *NOT_ARCHIVED)}
    for table, parts in expected.items():
        reason = bounds.BOUNDS[table][1]
        assert all(part in reason for part in parts), (table, reason)
    for table in ("context_object_removed", "attachment_object_removed"):
        assert "empty_six_archives" not in bounds.BOUNDS[table][1]


def test_the_textfile_names_the_size_per_active_task(store: Store, tmp_path: Path) -> None:
    store.task(state="working")
    store.task(state="idle")
    store.task(closed_days=1)
    text = textfile.render(Sizes(database=3000, tables=(("event", 2000), ("audit", 1000))), 2, 1.5)
    assert "agent_hub_database_bytes 3000\n" in text
    assert 'agent_hub_table_bytes{table="audit"} 1000\n' in text
    assert "agent_hub_active_tasks 2\n" in text
    assert "agent_hub_database_bytes_per_active_task 1500\n" in text
    assert "agent_hub_database_bytes_per_active_task 3000\n" in textfile.render(Sizes(3000, ()), 0, 1.0)
    with store.hub.pool.connection() as connection:
        assert textfile.active_tasks(connection) == 2
    # the job writes the file only where it is configured, atomically and readable for the collector
    context = store.hub.app.state.hub
    assert jobs.write_textfile(context) is False
    configured = replace(context, config=replace(context.config, textfile_dir=tmp_path))
    assert jobs.write_textfile(configured) is True
    written = tmp_path / textfile.FILE_NAME
    assert "agent_hub_active_tasks 2\n" in written.read_text(encoding="utf-8")
    assert written.stat().st_mode & 0o777 == textfile.FILE_MODE
    assert [path.name for path in tmp_path.iterdir()] == [textfile.FILE_NAME]


def test_the_textfile_names_the_data_volume(store: Store, tmp_path: Path) -> None:
    """ADR-111 addendum 2026-12-07: size, free bytes and used ratio of the database's file system, only when set."""
    text = textfile.render(Sizes(3000, ()), 1, 1.0, data=textfile.Volume(size=1000, free=150))
    assert "agent_hub_data_volume_size_bytes 1000\n" in text
    assert "agent_hub_data_volume_free_bytes 150\n" in text
    assert "agent_hub_data_volume_used_ratio 0.85\n" in text
    assert "agent_hub_data_volume" not in textfile.render(Sizes(3000, ()), 1, 1.0)
    assert textfile.Volume(size=0, free=0).used_ratio == 1.0  # nothing to write to counts as full
    assert textfile.Volume(size=100, free=100).used_ratio == 0.0
    assert textfile.Volume(size=100, free=200).used_ratio == 0.0  # bounded to 0 .. 1
    # measured with statvfs; nothing without a directory or for one that cannot be measured
    assert textfile.volume(None) is None
    assert textfile.volume(tmp_path / "missing") is None
    measured = textfile.volume(tmp_path)
    assert measured is not None
    found = os.statvfs(tmp_path)
    assert measured.size == found.f_blocks * found.f_frsize
    assert 0 <= measured.free <= measured.size
    # the job adds the lines when `AGENT_HUB_DATA_VOLUME_DIR` is set
    context = store.hub.app.state.hub
    out = tmp_path / "out"
    out.mkdir()
    configured = replace(context, config=replace(context.config, textfile_dir=out, data_volume_dir=tmp_path))
    assert jobs.write_textfile(configured) is True
    written = (out / textfile.FILE_NAME).read_text(encoding="utf-8")
    assert f"agent_hub_data_volume_size_bytes {measured.size}\n" in written
    assert "agent_hub_data_volume_used_ratio " in written


def test_a_failed_write_leaves_no_temporary_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "write", lambda descriptor, data: 0)
    with pytest.raises(OSError, match="short write"):
        textfile.write_atomic(tmp_path, "x\n")
    assert list(tmp_path.iterdir()) == []
