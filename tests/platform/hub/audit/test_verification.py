"""U-HUB-audit (stored verification, ADR-1191 section 4): the job `audit.verify` moves the tail and the sweep of
`hub.audit_verify` in bounded steps under its try-lock, finds a changed, a missing and a repaired row, and the answer
of `GET /v1/orgs/{org}/audit/verify` reads what it stored (`agent_hub.audit.verification`)."""

from __future__ import annotations

import contextlib
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit import pieces, readwait, verification
from agent_hub.audit.chain import AuditRow, append_audits, prepare, read_audit, row_verifies
from agent_hub.audit.query import EMPTY_HASH
from agent_hub.audit.verification import (
    SWEEP_INTERVAL,
    VERIFY_LOCK,
    Verification,
    read_verification,
    stored_verification,
    verify_pass,
    verify_range,
    verify_step,
)
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from tests.platform.hub.audit.test_piece_windows_timing import _SEED, LIMIT
from tests.platform.hub.conftest import HubDatabase

T0 = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
KEY_ID = "hub-test"


@pytest.fixture(autouse=True)
def small_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    """Three rows per step, so a few rows take several steps."""
    monkeypatch.setattr(verification, "STEP_ROWS", 3)


def append(writer: psycopg.Connection[Any], count: int) -> None:
    rows = [AuditRow(at=T0, actor_kind="hub", action="read.me", result="ok") for _ in range(count)]
    append_audits(writer, rows)


def head(writer: psycopg.Connection[Any]) -> tuple[int, str]:
    found = writer.execute("SELECT seq, hash FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
    assert found is not None
    return int(found[0]), str(found[1])


def hash_of(writer: psycopg.Connection[Any], seq: int) -> str:
    found = writer.execute("SELECT hash FROM hub.audit WHERE seq = %s", (seq,)).fetchone()
    assert found is not None
    return str(found[0])


def steps(writer: psycopg.Connection[Any], now: datetime) -> list[bool]:
    """Every step until one does not move (at most 50)."""
    found = []
    for _ in range(50):
        found.append(verify_step(writer, now))
        if not found[-1]:
            return found
    raise AssertionError("the job did not come to rest")


def answer(writer: psycopg.Connection[Any]) -> dict[str, Any]:
    return stored_verification(writer, KEY_ID, bytes(32))


def change(migrated_db: HubDatabase, statement: str, *params: Any) -> None:
    """Change `hub.audit` behind the hub's back (its append-only trigger off), as an attacker or a broken disk would."""
    with migrated_db.admin() as admin:
        admin.execute("ALTER TABLE hub.audit DISABLE TRIGGER audit_no_change")
        admin.execute(statement, params)
        admin.execute("ALTER TABLE hub.audit ENABLE ALWAYS TRIGGER audit_no_change")


def test_an_empty_audit(writer: psycopg.Connection[Any]) -> None:
    assert verify_step(writer, T0) is False
    assert read_verification(writer) == Verification()
    assert answer(writer) == {
        "ok": True,
        "state": "intact",
        "head": {"seq": 0, "hash": EMPTY_HASH},
        "checkpoint": None,
        "verified": {"seq": 0, "hash": EMPTY_HASH, "at": None},
        "unverified": 0,
        "broken_seq": None,
        "swept": None,
        "proof": "full",
        "anchor": None,
        "reads_waiting": {"waiting": 0, "more": False, "oldest_at": None},
    }


def test_the_tail_and_the_sweep_verify_the_chain_in_steps(writer: psycopg.Connection[Any]) -> None:
    append(writer, 7)
    before = answer(writer)
    assert (before["ok"], before["unverified"], before["verified"]["at"]) == (True, 7, None)
    # the tail in three steps (3, 6, 7 rows), then the sweep from seq 1 in three steps; the last one completes it
    assert steps(writer, T0) == [True, True, True, True, True, False]
    seq, digest = head(writer)
    assert answer(writer) == {
        "ok": True,
        "state": "intact",
        "head": {"seq": seq, "hash": digest},
        "checkpoint": None,
        "verified": {"seq": 7, "hash": digest, "at": format_time(T0)},
        "unverified": 0,
        "broken_seq": None,
        "swept": {"started_at": format_time(T0), "seq": 7},
        "proof": "full",
        "anchor": None,
        "reads_waiting": {"waiting": 0, "more": False, "oldest_at": None},
    }
    # new rows: only the tail moves, the sweep is not due again before a day
    append(writer, 2)
    later = T0 + timedelta(seconds=10)
    assert steps(writer, later) == [True, False]
    state = read_verification(writer)
    assert (state.seq, state.hash, state.checked_at, state.swept_seq) == (9, head(writer)[1], later, 7)
    assert answer(writer)["unverified"] == 0
    # a day after the start of the last sweep the next one verifies every row again, up to the tail
    due = T0 + SWEEP_INTERVAL
    assert steps(writer, due) == [True, True, False]
    assert answer(writer)["swept"] == {"started_at": format_time(due), "seq": 9}


def test_the_sweep_finds_a_row_changed_after_the_tail_verified_it(
    writer: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    append(writer, 7)
    steps(writer, T0)
    change(migrated_db, "UPDATE hub.audit SET result = 'denied' WHERE seq = 5")
    # the tail goes on from its stored hash and does not read row 5 again
    append(writer, 1)
    assert steps(writer, T0 + timedelta(seconds=10)) == [True, False]
    assert answer(writer)["ok"] is True
    due = T0 + SWEEP_INTERVAL
    assert steps(writer, due) == [True, False]  # rows 1-3 verify, row 5 does not
    state = read_verification(writer)
    assert (state.sweep_seq, state.sweep_broken_seq, state.swept_started_at) == (4, 5, T0)
    found = answer(writer)
    assert (found["ok"], found["broken_seq"], found["swept"]) == (False, 5, {"started_at": format_time(T0), "seq": 7})
    # a stopped sweep waits for its next day; the tail goes on meanwhile
    append(writer, 1)
    assert steps(writer, due + timedelta(seconds=10)) == [True, False]
    assert read_verification(writer).sweep_broken_seq == 5
    # the next sweep checks again from seq 1: the row is repaired, so it completes
    change(migrated_db, "UPDATE hub.audit SET result = 'ok' WHERE seq = 5")
    assert steps(writer, due + SWEEP_INTERVAL) == [True, True, False]
    assert answer(writer)["ok"] is True
    assert answer(writer)["broken_seq"] is None


def test_the_hub_decides_the_state_of_the_answer(writer: psycopg.Connection[Any], migrated_db: HubDatabase) -> None:
    append(writer, 4)
    # rows not verified yet, none found broken
    found = answer(writer)
    assert (found["state"], found["ok"], found["unverified"], found["broken_seq"]) == ("pending", True, 4, None)
    # every row verified
    steps(writer, T0)
    found = answer(writer)
    assert (found["state"], found["ok"], found["unverified"]) == ("intact", True, 0)
    # a checkpoint that does not hold (its signature is no signature of the key): broken, no row named
    with migrated_db.admin() as admin:
        admin.execute(
            "INSERT INTO hub.audit_checkpoint (hub_key_id, seq, hash, published_at, signature)"
            " VALUES (%s, %s, %s, %s, %s)",
            (KEY_ID, *head(writer), T0, bytes(64)),
        )
    found = answer(writer)
    assert (found["state"], found["ok"], found["broken_seq"]) == ("broken", False, None)
    # a row found that does not verify: broken_row, also while rows are not verified yet
    change(migrated_db, "UPDATE hub.audit SET result = 'denied' WHERE seq = 2")
    append(writer, 2)
    steps(writer, T0 + SWEEP_INTERVAL)
    found = answer(writer)
    assert (found["state"], found["ok"], found["broken_seq"]) == ("broken_row", False, 2)
    assert verification.verdict(broken=True, checkpoint_ok=True, unverified=3) == "broken_row"
    assert verification.verdict(broken=False, checkpoint_ok=False, unverified=3) == "broken"
    assert verification.verdict(broken=False, checkpoint_ok=True, unverified=3) == "pending"
    assert verification.verdict(broken=False, checkpoint_ok=True, unverified=0) == "intact"


def test_a_new_sweep_keeps_the_finding_of_the_last_one_until_it_verified_past_its_row(
    writer: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    append(writer, 9)
    steps(writer, T0)
    change(migrated_db, "UPDATE hub.audit SET result = 'denied' WHERE seq = 8")
    due = T0 + SWEEP_INTERVAL
    assert steps(writer, due) == [True, True, False]  # rows 1-6 verify, row 8 does not
    assert (read_verification(writer).sweep_seq, read_verification(writer).sweep_broken_seq) == (7, 8)
    # the next sweep starts from seq 1; its first step (rows 1-3) lies before row 8: the finding stays in the answer
    later = due + SWEEP_INTERVAL
    assert verify_step(writer, later) is True
    state = read_verification(writer)
    assert (state.sweep_started_at, state.sweep_seq, state.sweep_broken_seq) == (later, 3, 8)
    found = answer(writer)
    assert (found["ok"], found["broken_seq"]) == (False, 8)
    assert verify_step(writer, later) is True  # rows 4-6, still before row 8
    assert (answer(writer)["ok"], answer(writer)["broken_seq"]) == (False, 8)
    # it reaches row 8 again: still broken, so it stops before it, as the sweep before did
    assert verify_step(writer, later) is False
    assert (read_verification(writer).sweep_seq, read_verification(writer).sweep_broken_seq) == (7, 8)
    assert verify_step(writer, later) is False  # a stopped sweep waits for its next day
    # repaired, the sweep after verifies past row 8 and clears the finding
    change(migrated_db, "UPDATE hub.audit SET result = 'ok' WHERE seq = 8")
    assert steps(writer, later + SWEEP_INTERVAL) == [True, True, False]
    found = answer(writer)
    assert (found["ok"], found["broken_seq"], found["swept"]["seq"]) == (True, None, 9)


def test_a_sweep_step_never_ends_right_before_an_earlier_finding(
    writer: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    append(writer, 9)
    steps(writer, T0)
    change(migrated_db, "UPDATE hub.audit SET result = 'denied' WHERE seq = 4")
    due = T0 + SWEEP_INTERVAL
    assert steps(writer, due) == [True, False]  # rows 1-3 verify, row 4 does not: stopped before it
    assert (read_verification(writer).sweep_seq, read_verification(writer).sweep_broken_seq) == (3, 4)
    change(migrated_db, "UPDATE hub.audit SET result = 'ok' WHERE seq = 4")
    # the next sweep's first step would end at row 3, right before the finding: it takes row 4 as well
    later = due + SWEEP_INTERVAL
    assert verify_step(writer, later) is True
    state = read_verification(writer)
    assert (state.sweep_seq, state.sweep_broken_seq) == (4, None)
    assert answer(writer)["ok"] is True
    assert steps(writer, later) == [True, False]
    assert answer(writer)["swept"] == {"started_at": format_time(later), "seq": 9}


def test_the_tail_stops_before_a_row_that_does_not_verify_and_goes_on_once_it_does(
    writer: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    append(writer, 4)
    change(migrated_db, "UPDATE hub.audit SET hash = %s WHERE seq = 2", "f" * 64)
    # row 2 carries a wrong hash: the tail stops before it; the sweep starts and completes at the tail (row 1)
    assert steps(writer, T0) == [False]
    state = read_verification(writer)
    assert (state.seq, state.broken_seq, state.swept_seq) == (1, 2, 1)
    found = answer(writer)
    assert (found["ok"], found["broken_seq"], found["unverified"]) == (False, 2, 3)
    assert found["verified"] == {"seq": 1, "hash": hash_of(writer, 1), "at": format_time(T0)}
    # the tail checks the row again at every step: repaired, it goes on and clears the finding
    change(migrated_db, "UPDATE hub.audit SET hash = (SELECT prev_hash FROM hub.audit WHERE seq = 3) WHERE seq = 2")
    assert steps(writer, T0 + timedelta(seconds=10)) == [True, False]
    found = answer(writer)
    assert (found["ok"], found["broken_seq"], found["unverified"]) == (True, None, 0)


def test_the_first_row_that_does_not_verify(writer: psycopg.Connection[Any], migrated_db: HubDatabase) -> None:
    append(writer, 2)
    change(migrated_db, "UPDATE hub.audit SET result = 'failed' WHERE seq = 1")
    assert steps(writer, T0) == [False]
    state = read_verification(writer)
    assert (state.seq, state.hash, state.broken_seq, state.sweep_started_at) == (0, None, 1, None)
    assert answer(writer)["verified"] == {"seq": 0, "hash": EMPTY_HASH, "at": format_time(T0)}


def test_a_missing_row_does_not_verify(writer: psycopg.Connection[Any], migrated_db: HubDatabase) -> None:
    append(writer, 5)
    change(migrated_db, "DELETE FROM hub.audit WHERE seq = 3")
    assert steps(writer, T0) == [False]
    assert (read_verification(writer).seq, read_verification(writer).broken_seq) == (2, 3)
    # a range whose last rows are missing
    seq, digest = head(writer)
    check = verify_range(writer, seq, digest, seq + 2)
    assert (check.ok, check.head_seq, check.broken_seq) == (False, seq, seq + 1)


def test_a_step_does_nothing_while_another_process_holds_the_lock(
    writer: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    append(writer, 2)
    with migrated_db.connect(migrated_db.writer_role) as other, other.transaction():
        other.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (VERIFY_LOCK,))
        assert verify_step(writer, T0) is False
        assert writer.execute("SELECT count(*) FROM hub.audit_verify").fetchone() == (0,)
    assert verify_step(writer, T0) is True


def test_a_pass_runs_steps_with_a_pause_until_none_moves_or_its_time_is_over(writer: psycopg.Connection[Any]) -> None:
    append(writer, 7)
    pauses: list[float] = []
    ticks = iter([0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0])
    moved = verify_pass(
        lambda: contextlib.nullcontext(writer), lambda: T0, sleep=pauses.append, monotonic=lambda: next(ticks)
    )
    assert (moved, pauses) == (5, [verification.PAUSE_SECONDS] * 4)  # the fifth step ends the pass's five seconds
    assert read_verification(writer).sweep_seq == 6
    assert verify_pass(lambda: contextlib.nullcontext(writer), lambda: T0, sleep=pauses.append) == 0


def pieces_at(writer: psycopg.Connection[Any], at: datetime, *indexes: int, object_id: UUID | None = None) -> None:
    """The accepted pieces `indexes` of an object of their own, recorded at `at` (`agent_hub.audit.pieces.record`)."""
    ids = [UUID(uuid7()) for _ in range(4)]
    upload = pieces.Upload(
        route=pieces.ATTACHMENT,
        object_id=object_id or ids[0],
        actor_kind="user",
        actor_id=ids[1],
        org_id=ids[2],
        wg_id=ids[3],
    )
    with writer.transaction():
        for index in indexes:
            pieces.record(writer, upload, index, at)


def waits(writer: psycopg.Connection[Any], opened_by: datetime | None = None) -> tuple[int, bool, str | None]:
    found = stored_verification(writer, KEY_ID, bytes(32), pieces_opened_by=opened_by)["reads_waiting"]
    return found["waiting"], found["more"], found["oldest_at"]


def test_windows_of_pieces_wait_once_they_are_over(
    writer: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    later, second = T0 + timedelta(seconds=10), timedelta(seconds=1)
    pieces_at(writer, later, 0)
    pieces_at(writer, T0, 0, 1)
    assert waits(writer) == waits(writer, T0 - second) == (0, False, None)  # both are open
    assert waits(writer, T0) == (1, False, format_time(T0))
    assert waits(writer, later) == (2, False, format_time(T0))
    # a window that is full is over whatever its age
    pieces_at(writer, later, *range(0, 2 * pieces.MAX_PARTS, 2))
    assert waits(writer) == (1, False, format_time(later))
    # beside a row that is stored and waits for its place: one count, and the time of the older one of both
    row = AuditRow(at=T0 + second, actor_kind="hub", action="read.me", result="ok")
    with writer.transaction():
        readwait.store(writer, prepare(row))
    assert waits(writer) == (2, False, format_time(T0 + second))
    assert waits(writer, T0) == (3, False, format_time(T0))
    monkeypatch.setattr(readwait, "STATUS_LIMIT", 3)
    assert waits(writer, T0) == (3, False, format_time(T0))
    assert waits(writer, later) == (3, True, format_time(T0))


def test_the_oldest_time_past_the_cap_is_that_of_the_counted_windows(
    writer: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """With `more` the time describes only the windows counted (03-api.md): the earliest request may lie beyond them.
    The earliest one is last in the table and in the index `audit_piece_window_unwritten`, so either read counts the
    two before it."""
    middle, latest = T0 + timedelta(seconds=10), T0 + timedelta(seconds=20)
    for number, at in enumerate((latest, middle, T0), start=1):
        pieces_at(writer, at, 0, object_id=UUID(int=number))
    monkeypatch.setattr(readwait, "STATUS_LIMIT", 1)  # two windows are read
    assert waits(writer, latest) == (1, True, format_time(middle))
    monkeypatch.setattr(readwait, "STATUS_LIMIT", 3)  # none lies beyond
    assert waits(writer, latest) == (3, False, format_time(T0))


def test_the_windows_that_are_over_are_found_beside_many_written_ones(migrated_db: HubDatabase) -> None:
    """As many windows are over as one sweep writes, beside 20,000 written ones, which the table keeps (E-66): the
    count reads the unwritten ones by their partial index and stops at the limit it is given."""
    written, over = 20_000, pieces.BATCH
    with migrated_db.admin() as admin:
        admin.execute(_SEED, {"route": pieces.CHECKPOINT, "at": T0, "written": written, "count": written + over})
        admin.execute("VACUUM (ANALYZE) hub.audit_piece_window")
        found = admin.execute(f"EXPLAIN {pieces._UNWRITTEN}", (T0, LIMIT)).fetchall()
        plan = "\n".join(str(line) for (line,) in found)
        assert "audit_piece_window_unwritten" in plan, plan
        assert pieces.unwritten(admin, T0 - timedelta(seconds=1), LIMIT) == (0, None)
        assert pieces.unwritten(admin, T0, LIMIT) == (over, T0)
        assert pieces.unwritten(admin, T0, over - 50) == (over - 50, T0)


def test_every_cursor_uses_the_one_per_row_check(writer: psycopg.Connection[Any]) -> None:
    append(writer, 2)
    first, second = read_audit(writer, 1, 2)
    assert row_verifies(first, 1, None)
    assert row_verifies(second, 2, first.hash)
    assert not row_verifies(second, 3, first.hash)
    assert not row_verifies(second, 2, None)
    assert verification.chain_start(writer) == (0, None)
