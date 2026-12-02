"""HOT-51 stage 2 (ADR-022 addendum): the guest journal commits without a flush - WAL mode, ``synchronous = NORMAL``,
no checkpoint inside a commit - and a new boot of the VM moves the record numbers past what a crash of its kernel may
have taken with it."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from agent_guest import journal as journal_module
from agent_guest.control_routes import journal_checkpoint
from agent_guest.journal import BOOT_GAP, Journal, JournalError
from tests.platform.guest.conftest import SESSION_ID, FakeClock

OUTPUT = {"message_id": "m1", "role": "assistant", "text": "x", "turn": 1}


def pragma(path: Path, name: str) -> object:
    connection = sqlite3.connect(path)
    try:
        return connection.execute(f"PRAGMA {name}").fetchone()[0]
    finally:
        connection.close()


def test_the_journal_runs_in_wal_mode_without_a_flush_per_commit(tmp_path: Path, clock: FakeClock) -> None:
    path = tmp_path / "journal.db"
    journal = Journal.open(str(path), clock)
    try:
        db = journal._db
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert db.execute("PRAGMA synchronous").fetchone()[0] == 1  # NORMAL
        assert db.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 0
    finally:
        journal.close()
    assert pragma(path, "journal_mode") == "wal"  # stored in the file: every connection uses the WAL


def test_a_journal_that_cannot_run_in_wal_mode_is_not_opened(
    tmp_path: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = sqlite3.connect

    class Refusing:
        def __init__(self, connection: sqlite3.Connection) -> None:
            self.connection = connection

        def execute(self, sql: str, *args: Any) -> Any:
            if sql.startswith("PRAGMA journal_mode"):
                return self.connection.execute("SELECT 'delete'")
            return self.connection.execute(sql, *args)

        def close(self) -> None:
            self.connection.close()

    monkeypatch.setattr(sqlite3, "connect", lambda *args, **kwargs: Refusing(real(*args, **kwargs)))
    with pytest.raises(JournalError) as error:
        Journal.open(str(tmp_path / "journal.db"), clock)
    assert error.value.code == "journal_mode_invalid"


def test_a_new_boot_moves_the_record_numbers_past_a_lost_tail(
    tmp_path: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = str(tmp_path / "journal.db")
    monkeypatch.setattr(journal_module, "BOOT_ID", lambda: "boot-a")
    first = Journal.open(path, clock)
    seq = first.append("session.output", OUTPUT, SESSION_ID)
    first.close()
    same = Journal.open(path, clock)  # the control process started again in the same boot: nothing jumps
    assert same.head == seq
    same.close()
    monkeypatch.setattr(journal_module, "BOOT_ID", lambda: "boot-b")
    rebooted = Journal.open(path, clock)
    try:
        assert rebooted.head == seq + BOOT_GAP
        assert rebooted.append("session.output", OUTPUT, SESSION_ID) == seq + BOOT_GAP + 1
    finally:
        rebooted.close()


def test_without_a_boot_id_nothing_jumps(tmp_path: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch) -> None:
    path = str(tmp_path / "journal.db")
    monkeypatch.setattr(journal_module, "BOOT_ID", lambda: None)
    first = Journal.open(path, clock)
    seq = first.append("session.output", OUTPUT, SESSION_ID)
    first.close()
    again = Journal.open(path, clock)
    try:
        assert again.head == seq
    finally:
        again.close()


def test_a_checkpoint_copies_the_wal_beside_the_writers(tmp_path: Path, clock: FakeClock) -> None:
    path = tmp_path / "journal.db"
    journal = Journal.open(str(path), clock)
    try:
        for _ in range(50):
            journal.append("session.output", OUTPUT, SESSION_ID)
        wal = Path(f"{path}-wal")
        assert wal.stat().st_size > 0
        with journal.transaction():  # a writer holds the journal's lock: the checkpoint does not wait for it
            journal.checkpoint()
        journal.checkpoint()
        reader = sqlite3.connect(path)
        try:
            assert reader.execute("SELECT count(*) FROM journal").fetchone()[0] == 50
        finally:
            reader.close()
    finally:
        journal.close()
    journal.checkpoint()  # closed: nothing


def test_the_checkpoint_ticker_runs_at_most_every_period(
    tmp_path: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    journal = Journal.open(str(tmp_path / "journal.db"), clock)
    runs: list[int] = []
    monkeypatch.setattr(journal, "checkpoint", lambda: runs.append(1))
    times = iter([0.0, 0.1, 0.2, 6.0, 6.1])
    monkeypatch.setattr(journal_checkpoint, "MONOTONIC", lambda: next(times, 99.0))
    waits = iter([False, False, False, True])
    monkeypatch.setattr(journal, "wait_closed", lambda seconds: next(waits))
    journal_checkpoint.tick(journal, 5.0)
    assert runs == [1]  # woken three times by commits, one checkpoint after five seconds
    journal.close()
