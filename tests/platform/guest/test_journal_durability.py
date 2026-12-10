"""HOT-51 stage 2 (ADR-022 addendum): the guest journal commits without a flush - WAL mode, ``synchronous = NORMAL``,
no checkpoint inside a commit - and a new boot of the VM moves the record numbers past what a crash of its kernel may
have taken with it."""

from __future__ import annotations

import sqlite3
import threading
import time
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


def test_the_boot_id_is_read_from_the_kernel_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The kernel's boot ID, None when the file cannot be read or is empty: then nothing jumps (above)."""
    boot = tmp_path / "boot_id"
    boot.write_text("0b6f7f2c-8d1e-4f3a-9c5b-7a6e5d4c3b2a\n", encoding="ascii")
    monkeypatch.setattr(journal_module, "BOOT_ID_FILE", str(boot))
    assert journal_module._boot_id() == "0b6f7f2c-8d1e-4f3a-9c5b-7a6e5d4c3b2a"
    boot.write_text("\n", encoding="ascii")
    assert journal_module._boot_id() is None
    monkeypatch.setattr(journal_module, "BOOT_ID_FILE", str(tmp_path / "missing"))
    assert journal_module._boot_id() is None


def test_a_failed_boot_record_changes_nothing(
    tmp_path: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A write of the new boot that fails (here the move of the record numbers) rolls the whole boot record back and
    the journal is not opened; the next open of the same boot moves the numbers exactly once."""
    path = str(tmp_path / "journal.db")
    monkeypatch.setattr(journal_module, "BOOT_ID", lambda: "boot-a")
    first = Journal.open(path, clock)
    seq = first.append("session.output", OUTPUT, SESSION_ID)
    first.close()
    real = sqlite3.connect

    class Failing:
        def __init__(self, connection: sqlite3.Connection) -> None:
            self.connection = connection

        def execute(self, sql: str, *args: Any) -> Any:
            if sql.startswith("UPDATE sqlite_sequence"):
                raise sqlite3.OperationalError("disk I/O error")
            return self.connection.execute(sql, *args)

        def __getattr__(self, name: str) -> Any:
            return getattr(self.connection, name)

    monkeypatch.setattr(journal_module, "BOOT_ID", lambda: "boot-b")
    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", lambda *args, **kwargs: Failing(real(*args, **kwargs)))
        with pytest.raises(sqlite3.OperationalError):
            Journal.open(path, clock)
    reader = sqlite3.connect(path)
    try:
        assert reader.execute("SELECT value FROM guest_meta WHERE key = 'boot_id'").fetchone() == ("boot-a",)
    finally:
        reader.close()
    rebooted = Journal.open(path, clock)
    try:
        assert rebooted.head == seq + BOOT_GAP
    finally:
        rebooted.close()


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


def test_the_checkpoint_ticker_sleeps_between_checkpoints_and_ends_with_the_journal(
    tmp_path: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    journal = Journal.open(str(tmp_path / "journal.db"), clock)
    runs: list[int] = []
    monkeypatch.setattr(journal, "checkpoint", lambda: runs.append(1))
    ticker = threading.Thread(target=journal_checkpoint.tick, args=(journal, 0.05), daemon=True)
    ticker.start()
    deadline = time.monotonic() + 5
    while len(runs) < 2:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    for _ in range(20):
        journal.append("session.output", OUTPUT, SESSION_ID)  # commits do not wake it
    started = time.monotonic()
    journal.close()
    ticker.join(5)
    assert not ticker.is_alive()
    assert time.monotonic() - started < 1.0  # it ends at once with the close, not after its period
    count = len(runs)
    time.sleep(0.15)
    assert len(runs) == count  # none after the close


def test_a_failing_checkpoint_is_logged_and_the_next_round_runs(
    tmp_path: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    journal = Journal.open(str(tmp_path / "journal.db"), clock)
    runs: list[int] = []

    def busy_once() -> None:
        runs.append(1)
        if len(runs) == 1:
            raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(journal, "checkpoint", busy_once)
    ticker = threading.Thread(target=journal_checkpoint.tick, args=(journal, 0.02), daemon=True)
    ticker.start()
    deadline = time.monotonic() + 5
    while len(runs) < 2:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    journal.close()
    ticker.join(5)
    assert "agent-guest-control: journal checkpoint failed: OperationalError\n" in capsys.readouterr().err


def test_the_ticker_does_not_wake_with_commits(tmp_path: Path, clock: FakeClock) -> None:
    journal = Journal.open(str(tmp_path / "journal.db"), clock)
    try:
        assert journal.wait_closing(0.01) is False
        commit = threading.Timer(0.05, lambda: journal.append("session.output", OUTPUT, SESSION_ID))
        started = time.monotonic()
        commit.start()
        assert journal.wait_closing(0.3) is False  # a commit during the wait does not end it
        assert time.monotonic() - started >= 0.25
        commit.join(5)
        assert journal.head >= 1
    finally:
        journal.close()
    assert journal.wait_closing(0) is True


def test_a_new_boot_puts_the_gap_on_the_disk_at_once(
    tmp_path: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "journal.db"
    monkeypatch.setattr(journal_module, "BOOT_ID", lambda: "boot-a")
    first = Journal.open(str(path), clock)
    first.append("session.output", OUTPUT, SESSION_ID)
    first.close()
    real = sqlite3.connect
    statements: list[str] = []

    class Recording:
        def __init__(self, connection: sqlite3.Connection) -> None:
            self.connection = connection

        def execute(self, sql: str, *args: Any) -> Any:
            statements.append(sql)
            return self.connection.execute(sql, *args)

        def __getattr__(self, name: str) -> Any:
            return getattr(self.connection, name)

    monkeypatch.setattr(journal_module, "BOOT_ID", lambda: "boot-b")
    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", lambda *args, **kwargs: Recording(real(*args, **kwargs)))
        rebooted = Journal.open(str(path), clock)
    try:
        assert "PRAGMA wal_checkpoint(FULL)" in statements  # flushed before the first record of the new boot
        assert rebooted.head > BOOT_GAP
    finally:
        rebooted.close()
    statements.clear()
    with monkeypatch.context() as patch:  # the same boot again: nothing jumps, no extra flush
        patch.setattr(sqlite3, "connect", lambda *args, **kwargs: Recording(real(*args, **kwargs)))
        Journal.open(str(path), clock).close()
    assert "PRAGMA wal_checkpoint(FULL)" not in statements
