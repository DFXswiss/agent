"""U-HUB-storage (lock against relapse, HOT-37, ADR-111 section 4): every table of the hub has a named bound, the
tables that grow with time have a retention rule, and the database size per active task is published."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

import pytest

from agent_hub.backup.tables import schema_tables
from agent_hub.storage import bounds, jobs, textfile
from agent_hub.storage.history import ARCHIVED, KEEP_TABLES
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
    """Rule E-66: the row history and the archives are never deleted; every archived table names its archive."""
    assert {table: bounds.BOUNDS[table][0] for table in KEEP_TABLES} == dict.fromkeys(KEEP_TABLES, "record")
    for table in ARCHIVED:
        assert f"live rows move to {table}_removed" in bounds.BOUNDS[table][1]
    assert bounds.BOUNDS["ui_health_daily"][0] == bounds.BOUNDS["session_ping"][0] == "record"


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


def test_a_failed_write_leaves_no_temporary_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "write", lambda descriptor, data: 0)
    with pytest.raises(OSError, match="short write"):
        textfile.write_atomic(tmp_path, "x\n")
    assert list(tmp_path.iterdir()) == []
