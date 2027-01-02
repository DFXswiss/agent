"""U-HUB-storage (rows and bytes in step, ADR-5846 sections 4 and 6; migration `20270102141400_context_bytes_outside`):
the sweep of `agent_hub.storage.blob_check` sets a file aside only when no row names it and removes it a day later, the
check reports rows without their bytes, both in bounded passes that go on where the pass before ended, and the rows
removed by the rules of before carry the place of their bytes into the archive."""

from __future__ import annotations

import hashlib
import logging
import os
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import psycopg
import pytest

from agent_hub.storage import archive, blob_check, blobs, jobs, textfile
from agent_hub.storage.counts import Pruned
from tests.platform.hub.conftest import HubDatabase, uuid7
from tests.platform.hub.storage.support import Store

KIND = blobs.CONTEXT.name
NOW = 1_800_000_000.0
DAY = blobs.ORPHAN_KEEP_SECONDS


@pytest.fixture(autouse=True)
def figures(monkeypatch: pytest.MonkeyPatch) -> blobs.Figures:
    """The figures of this test alone."""
    fresh = blobs.Figures()
    monkeypatch.setattr(blobs, "FIGURES", fresh)
    return fresh


@pytest.fixture
def directory(tmp_path: Path) -> blobs.DirectoryStore:
    return blobs.DirectoryStore(tmp_path)


def outside(store: Store, directory: blobs.DirectoryStore, object_id: UUID, data: bytes = b"sealed bytes") -> bytes:
    """Turn the one piece of a checkpoint of `Store.checkpoint` into one whose bytes lie in the store."""
    directory.put(KIND, str(object_id), 0, data)
    store.execute(
        "UPDATE hub.context_chunk SET place = 'store', ct = NULL, size = %s, sha256 = %s WHERE object_id = %s",
        len(data),
        hashlib.sha256(data).digest(),
        object_id,
    )
    return data


def names(directory: blobs.DirectoryStore, object_id: UUID) -> list[str]:
    return [entry.name for entry in directory.entries(KIND, str(object_id))]


def counters(figures: blobs.Figures) -> dict[str, int]:
    return {name: count for (_kind, name), count in figures.read()[0].items()}


def gauges(figures: blobs.Figures) -> dict[str, int]:
    return {name: count for (_kind, name), count in figures.read()[1].items()}


def sweep(store: Store, directory: blobs.DirectoryStore, now: float, state: blob_check.Sweep | None = None) -> int:
    return blob_check.sweep(store.hub.pool, directory, blobs.CONTEXT, state or blob_check.Sweep(), now)


# --- the migration ----------------------------------------------------------------------------------------------------


def test_a_row_names_the_place_of_its_bytes(store: Store, directory: blobs.DirectoryStore) -> None:
    session = store.session(store.task())
    before, moved = store.checkpoint(session, size=10), store.checkpoint(session, size=10)
    # a row stored before: its bytes in the column, no size
    assert store.rows("SELECT place, size, octet_length(ct) FROM hub.context_chunk WHERE object_id = %s", before) == [
        ("column", None, 10)
    ]
    outside(store, directory, moved)
    assert store.rows("SELECT place, size, ct FROM hub.context_chunk WHERE object_id = %s", moved) == [
        ("store", 12, None)
    ]
    for statement in (
        "UPDATE hub.context_chunk SET place = 'elsewhere' WHERE object_id = %s",  # no other place
        "UPDATE hub.context_chunk SET ct = '\\x00' WHERE object_id = %s",  # bytes in the store and in the column
        "UPDATE hub.context_chunk SET size = NULL WHERE object_id = %s",  # the store's bytes without their size
        "UPDATE hub.context_chunk SET size = 0 WHERE object_id = %s",
        "UPDATE hub.context_chunk SET place = 'column' WHERE object_id = %s",  # the column without bytes
    ):
        with pytest.raises(psycopg.errors.CheckViolation, match="context_chunk_place"):
            store.execute(statement, moved)
    with pytest.raises(psycopg.errors.CheckViolation, match="context_chunk_place"):
        store.execute("UPDATE hub.context_chunk SET ct = NULL WHERE object_id = %s", before)


def test_the_archive_keeps_the_place_and_counts_the_bytes_by_the_size(
    store: Store, directory: blobs.DirectoryStore, migrated_db: HubDatabase
) -> None:
    """A removed piece moves to the archive as a row, never as bytes; the 72 hours count its size."""
    context = store.hub.app.state.hub
    session = store.session(store.task(closed_days=31))
    kept = store.checkpoint(session, size=12)
    outside(store, directory, kept)
    assert jobs.context_retention(context) == Pruned(1, 12)
    assert store.rows("SELECT object_id, chunk_index, place, size, ct FROM hub.context_chunk_removed") == [
        (kept, 0, "store", 12, None)
    ]
    assert names(directory, kept) == ["00000000"]  # the retention removed a row, no file
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        owner.execute("ALTER TABLE hub.context_chunk_removed DISABLE TRIGGER context_chunk_removed_no_change")
        owner.execute("UPDATE hub.context_chunk_removed SET removed_at = now() - interval '73 hours'")
        owner.execute("ALTER TABLE hub.context_chunk_removed ENABLE ALWAYS TRIGGER context_chunk_removed_no_change")
    assert archive.prune(store.hub.pool) == Pruned(1, 12)
    assert names(directory, kept) == ["00000000"]  # nor did the archive's rule: only the sweep removes a file


# --- the sweep: files without a row -----------------------------------------------------------------------------------


def test_a_file_without_a_row_is_set_aside_and_removed_a_day_later(
    store: Store, directory: blobs.DirectoryStore, figures: blobs.Figures
) -> None:
    """The crash point of an upload: the bytes were written and the transaction of the row never committed."""
    lost = uuid7(store.now())
    directory.put(KIND, str(lost), 0, b"written, never named")
    directory.put(KIND, str(lost), 1, b"second")
    assert sweep(store, directory, NOW) == 1
    assert names(directory, lost) == ["00000000.orphan", "00000001.orphan"]
    assert directory.get(KIND, str(lost), 0) == b"written, never named"  # still there for a day
    assert counters(figures) == {"orphans_set_aside": 2}
    assert sweep(store, directory, NOW + DAY - 1) == 1
    assert names(directory, lost) == ["00000000.orphan", "00000001.orphan"]
    assert sweep(store, directory, NOW + DAY + 1) == 1
    assert names(directory, lost) == []
    assert not directory.directory(KIND, str(lost)).exists()  # the empty directory went with them
    assert counters(figures) == {"orphans_set_aside": 2, "orphans_removed": 2, "orphan_bytes_removed": 26}
    assert sweep(store, directory, NOW + DAY + 2) == 0


def test_a_file_stays_while_a_live_or_an_archived_row_names_it(
    store: Store, directory: blobs.DirectoryStore, figures: blobs.Figures, migrated_db: HubDatabase
) -> None:
    session = store.session(store.task())
    older, newer = store.checkpoint(session), store.checkpoint(session)
    outside(store, directory, older)
    outside(store, directory, newer)
    assert sweep(store, directory, NOW) == 0
    assert counters(figures) == {}
    # the newer checkpoint supersedes the older: its chunk is not archived (decision B), so no row names its file
    store.execute("DELETE FROM hub.context_object WHERE id = %s", older)
    assert store.rows("SELECT count(*) FROM hub.context_chunk_removed WHERE object_id = %s", older) == [(0,)]
    assert sweep(store, directory, NOW) == 1
    assert names(directory, older) == ["00000000.orphan"]
    # the last checkpoint of the session is archived: the archive's row names the file for its 72 hours
    store.execute("DELETE FROM hub.context_object WHERE id = %s", newer)
    assert store.rows("SELECT place FROM hub.context_chunk_removed WHERE object_id = %s", newer) == [("store",)]
    assert sweep(store, directory, NOW) == 1  # the older one's file set aside is looked at again, nothing else
    assert names(directory, newer) == ["00000000"]
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        owner.execute("ALTER TABLE hub.context_chunk_removed DISABLE TRIGGER context_chunk_removed_no_change")
        owner.execute("UPDATE hub.context_chunk_removed SET removed_at = now() - interval '73 hours'")
        owner.execute("ALTER TABLE hub.context_chunk_removed ENABLE ALWAYS TRIGGER context_chunk_removed_no_change")
    assert archive.prune(store.hub.pool) == Pruned(1, 12)
    assert sweep(store, directory, NOW + 10) == 2
    assert names(directory, newer) == ["00000000.orphan"]
    assert counters(figures) == {"orphans_set_aside": 2}


def test_a_row_of_the_column_names_no_file(store: Store, directory: blobs.DirectoryStore) -> None:
    """A piece whose bytes lie in the database has no file; one of its name belongs to no row."""
    before = store.checkpoint(store.session(store.task()))
    directory.put(KIND, str(before), 0, b"not this row's")
    assert sweep(store, directory, NOW) == 1
    assert names(directory, before) == ["00000000.orphan"]


def test_a_file_set_aside_is_taken_back_when_its_row_is_there(
    store: Store, directory: blobs.DirectoryStore, figures: blobs.Figures, caplog: pytest.LogCaptureFixture
) -> None:
    """A restore of an older database, or a row committed late: the row decides, and the bytes are still there."""
    kept = store.checkpoint(store.session(store.task()))
    data = outside(store, directory, kept)
    assert directory.forget(KIND, str(kept), 0, NOW - 3 * DAY) is True  # set aside long ago
    with caplog.at_level(logging.WARNING, logger="agent_hub.storage"):
        assert sweep(store, directory, NOW) == 1
    assert names(directory, kept) == ["00000000"]
    assert directory.get(KIND, str(kept), 0) == data
    assert counters(figures) == {"recalled": 1}
    assert f"storage.blob_sweep recalled kind=context name={kept} index=0" in caplog.text
    # a copy set aside beside the live file (a write repeated after a failed transaction) goes after its day
    directory.put(KIND, str(kept), 0, data)
    directory.forget(KIND, str(kept), 0, NOW)
    directory.put(KIND, str(kept), 0, data)
    assert sweep(store, directory, NOW + 1) == 1
    assert names(directory, kept) == ["00000000", "00000000.orphan"]
    assert sweep(store, directory, NOW + DAY + 1) == 1
    assert names(directory, kept) == ["00000000"]
    assert counters(figures) == {"recalled": 1, "orphans_removed": 1, "orphan_bytes_removed": len(data)}


def test_a_file_that_left_before_it_was_taken_back_counts_nothing(
    store: Store, directory: blobs.DirectoryStore, figures: blobs.Figures, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file removed by hand between the listing and the take-back: no figure claims it, and the check reports the
    row."""
    kept = store.checkpoint(store.session(store.task()))
    outside(store, directory, kept)
    directory.forget(KIND, str(kept), 0, NOW)
    recall = blobs.DirectoryStore.recall

    def late(self: blobs.DirectoryStore, kind: str, name: str, index: int) -> bool:
        self.drop(kind, name, index)
        return recall(self, kind, name, index)

    monkeypatch.setattr(blobs.DirectoryStore, "recall", late)
    assert sweep(store, directory, NOW) == 1
    assert counters(figures) == {}
    assert check(store, directory) == 1
    assert gauges(figures)["missing"] == 1


def test_temporary_files_and_empty_directories_go(
    store: Store, directory: blobs.DirectoryStore, figures: blobs.Figures
) -> None:
    kept = store.checkpoint(store.session(store.task()))
    outside(store, directory, kept)
    path = directory.directory(KIND, str(kept))
    (path / ".tmp-new").write_bytes(b"a write that runs")
    (path / ".tmp-old").write_bytes(b"a write that crashed")
    (path / "notes").write_bytes(b"no file of the store")
    os.utime(path / ".tmp-new", (NOW - 60, NOW - 60))
    os.utime(path / ".tmp-old", (NOW - blobs.TMP_KEEP_SECONDS - 1, NOW - blobs.TMP_KEEP_SECONDS - 1))
    assert sweep(store, directory, NOW) == 1
    assert names(directory, kept) == [".tmp-new", "00000000", "notes"]
    assert counters(figures) == {"temporary_removed": 1}
    assert sweep(store, directory, NOW) == 0  # a young temporary file and a foreign file need no judgement
    empty = uuid7(store.now())
    directory.directory(KIND, str(empty)).mkdir(parents=True)
    assert sweep(store, directory, NOW) == 1
    assert not directory.directory(KIND, str(empty)).exists()


def test_the_sweep_goes_on_where_it_ended_and_counts_a_round(
    store: Store, directory: blobs.DirectoryStore, figures: blobs.Figures
) -> None:
    session = store.session(store.task())
    kept = [store.checkpoint(session) for _ in range(3)]
    for object_id in kept:
        outside(store, directory, object_id)
    lost = [uuid7(store.now()) for _ in range(2)]
    for object_id in lost:
        directory.put(KIND, str(object_id), 0, b"lost")
    state = blob_check.Sweep()
    pool = store.hub.pool
    judged, passes = 0, 0
    while state.rounds == 0:
        judged += blob_check.sweep(pool, directory, blobs.CONTEXT, state, NOW, names=2)
        passes += 1
        assert passes <= 300  # 256 directories and five names, two names a pass
    assert judged == 2
    assert passes >= 3
    assert all(names(directory, object_id) == ["00000000.orphan"] for object_id in lost)
    assert all(names(directory, object_id) == ["00000000"] for object_id in kept)
    # the figures of the complete round, as the pass met the files: three values, two not yet set aside
    assert gauges(figures) == {"files": 5, "file_bytes": 3 * 12 + 2 * 4, "orphan_files": 0}
    assert (state.shard, state.after, state.files) == (0, "", 0)
    while state.rounds == 1:
        blob_check.sweep(pool, directory, blobs.CONTEXT, state, NOW, names=50)
    assert gauges(figures) == {"files": 3, "file_bytes": 36, "orphan_files": 2}


def test_a_write_holds_its_name_until_its_row_is_committed(store: Store, directory: blobs.DirectoryStore) -> None:
    """A write holds its name from before the bytes to the commit of its row: the sweep, which takes the same lock
    before it judges a name, waits for it and then sees the row. Another name stays free."""
    fresh = store.checkpoint(store.session(store.task()))
    store.execute("DELETE FROM hub.context_chunk WHERE object_id = %s", fresh)
    pool, other_name = store.hub.pool, uuid7(store.now())
    with pool.connection() as writer, writer.transaction():
        blobs.hold(writer, KIND, str(fresh))
        directory.put(KIND, str(fresh), 0, b"sealed bytes")
        attempt = "SELECT pg_catalog.pg_try_advisory_xact_lock(%s, hashtext(%s))"
        with pool.connection() as other, other.transaction():
            held = other.execute(attempt, (blobs.LOCK_KEY, f"{KIND}/{fresh}")).fetchone()
            free = other.execute(attempt, (blobs.LOCK_KEY, f"{KIND}/{other_name}")).fetchone()
        assert (held, free) == ((False,), (True,))
        writer.execute(
            "INSERT INTO hub.context_chunk (object_id, chunk_index, sha256, size, place)"
            " VALUES (%s, 0, %s, 12, 'store')",
            (fresh, hashlib.sha256(b"sealed bytes").digest()),
        )
    assert sweep(store, directory, NOW) == 0
    assert names(directory, fresh) == ["00000000"]


# --- the check: rows without bytes ------------------------------------------------------------------------------------


def check(store: Store, directory: blobs.Store, state: blob_check.Check | None = None, **bounds: int) -> int:
    return blob_check.check(store.hub.pool, directory, blobs.CONTEXT, state or blob_check.Check(), **bounds)


def said(caplog: pytest.LogCaptureFixture, level: int) -> list[str]:
    """What the storage area logged at exactly `level`."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == "agent_hub.storage" and record.levelno == level
    ]


def test_the_check_counts_the_rows_of_each_place(
    store: Store, directory: blobs.DirectoryStore, figures: blobs.Figures, caplog: pytest.LogCaptureFixture
) -> None:
    session = store.session(store.task())
    for _ in range(2):
        store.checkpoint(session, size=10)  # stored before: the bytes in the column
    for _ in range(3):
        outside(store, directory, store.checkpoint(session))
    with caplog.at_level(logging.ERROR, logger="agent_hub.storage"):
        assert check(store, directory) == 5
    assert gauges(figures) == {
        "missing": 0,
        "wrong_size": 0,
        "rows_in_store": 3,
        "bytes_in_store": 36,
        "rows_in_column": 2,
        "bytes_in_column": 20,
    }
    assert said(caplog, logging.ERROR) == []


def test_a_row_without_its_bytes_is_a_loud_finding(
    store: Store, directory: blobs.DirectoryStore, figures: blobs.Figures, caplog: pytest.LogCaptureFixture
) -> None:
    """What a restore sees whose store directory is older than its database: reported, counted, nothing deleted."""
    session = store.session(store.task())
    whole, gone, short, aside = (store.checkpoint(session) for _ in range(4))
    for object_id in (whole, gone, short, aside):
        outside(store, directory, object_id)
    directory.path(KIND, str(gone), 0).unlink()
    directory.path(KIND, str(short), 0).write_bytes(b"cut")
    directory.forget(KIND, str(aside), 0, NOW)
    with caplog.at_level(logging.WARNING, logger="agent_hub.storage"):
        assert check(store, directory) == 4
    assert gauges(figures) == {
        "missing": 1,
        "wrong_size": 1,
        "rows_in_store": 4,
        "bytes_in_store": 48,
        "rows_in_column": 0,
        "bytes_in_column": 0,
    }
    assert counters(figures) == {"recalled": 1}
    assert names(directory, aside) == ["00000000"]  # taken back: its row is there
    assert said(caplog, logging.ERROR) == [  # in the order of the rows, then the round
        f"storage.blob_check missing kind=context name={gone} index=0",
        f"storage.blob_check wrong_size kind=context name={short} index=0",
        "storage.blob_check round kind=context missing=1 wrong_size=1 rows=4",
    ]
    assert said(caplog, logging.WARNING) == [f"storage.blob_check recalled kind=context name={aside} index=0"]
    assert store.count("context_chunk") == 4  # the check deletes nothing
    # the finding ends when the bytes are back
    directory.put(KIND, str(gone), 0, b"sealed bytes")
    directory.put(KIND, str(short), 0, b"sealed bytes")
    assert check(store, directory) == 4
    assert (gauges(figures)["missing"], gauges(figures)["wrong_size"]) == (0, 0)


def test_the_check_reads_pages_and_names_a_bounded_number_of_findings(
    store: Store,
    directory: blobs.DirectoryStore,
    figures: blobs.Figures,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = store.session(store.task())
    for _ in range(5):
        object_id = store.checkpoint(session)
        outside(store, directory, object_id)
        directory.path(KIND, str(object_id), 0).unlink()
    monkeypatch.setattr(blob_check, "NAMED", 2)
    state = blob_check.Check()
    with caplog.at_level(logging.ERROR, logger="agent_hub.storage"):
        # two statements of two rows: the pass ends inside the round and shows no figure yet
        assert check(store, directory, state, rows=2, statements=2) == 4
        assert (state.rounds, gauges(figures), state.after is None) == (0, {}, False)
        assert check(store, directory, state, rows=2, statements=2) == 1
    assert (state.rounds, state.after, state.sums) == (1, None, {})
    assert gauges(figures)["missing"] == 5
    errors = said(caplog, logging.ERROR)
    assert len([line for line in errors if " missing kind=" in line]) == 2 + 1  # at most NAMED a pass
    assert errors[-1] == "storage.blob_check round kind=context missing=5 wrong_size=0 rows=5"
    # a table that ends exactly at a page ends its round with the next, empty page
    state = blob_check.Check()
    assert check(store, directory, state, rows=5, statements=1) == 5
    assert state.rounds == 0
    assert check(store, directory, state, rows=5, statements=1) == 0
    assert state.rounds == 1


# --- the jobs ---------------------------------------------------------------------------------------------------------


def test_the_jobs_run_one_pass_per_kind_and_nothing_without_a_store(
    store: Store, tmp_path: Path, figures: blobs.Figures, monkeypatch: pytest.MonkeyPatch
) -> None:
    context = store.hub.app.state.hub
    without = replace(context, config=replace(context.config, blob_store_dir=None))
    assert (jobs.blob_sweep(without), jobs.check_blobs(without)) == (0, 0)
    assert figures.read() == ({}, {})
    monkeypatch.setattr(jobs, "_SWEEPS", {})
    monkeypatch.setattr(jobs, "_CHECKS", {})
    configured = replace(context, config=replace(context.config, blob_store_dir=tmp_path))
    directory = blobs.DirectoryStore(tmp_path)
    kept = store.checkpoint(store.session(store.task()))
    outside(store, directory, kept)
    directory.put(KIND, str(uuid7(store.now())), 0, b"lost")
    assert jobs.check_blobs(configured) == 1
    assert gauges(figures)["rows_in_store"] == 1
    assert jobs.blob_sweep(configured) == 1
    assert counters(figures) == {"orphans_set_aside": 1}
    assert set(jobs._SWEEPS) == set(jobs._CHECKS) == set(blobs.KINDS) == {"context"}
    # the textfile of the hub shows them, with the store's file system
    out = tmp_path / "textfile"
    out.mkdir()
    assert jobs.write_textfile(replace(configured, config=replace(configured.config, textfile_dir=out))) is True
    written = (out / textfile.FILE_NAME).read_text(encoding="utf-8")
    assert 'agent_hub_blob_store_rows_in_store{kind="context"} 1\n' in written
    assert 'agent_hub_blob_store_orphans_set_aside_total{kind="context"} 1\n' in written
    assert "agent_hub_blob_store_volume_free_bytes " in written
    registered = {job.name: job for job in jobs.JOBS}
    assert registered["storage.blob_sweep"].run is jobs.blob_sweep
    assert registered["storage.blob_check"].run is jobs.check_blobs
    assert registered["storage.blob_sweep"].interval_seconds == registered["storage.blob_check"].interval_seconds == 60
