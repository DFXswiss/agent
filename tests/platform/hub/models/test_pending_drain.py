"""U-HUB-models (#4724): the queue of `hub.access_pending` keeps up while devices keep reporting and other transactions
hold the locks a decision needs (`agent_hub.models.pending`, "The queue keeps up"). Through a real PostgreSQL."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.crypto.ids import uuid7
from agent_hub.db import lockwatch
from agent_hub.http import timing
from agent_hub.jobs import turns
from agent_hub.models import access, limits, pending
from agent_hub.models.occasions import SUBSCRIPTION
from agent_hub.models.pending_claim import claimed
from agent_hub.notifications import signals as worker
from agent_hub.notifications.signals import DECISIONS
from agent_hub.sessions import model_wake
from agent_hub.sessions.effects import Effects
from tests.platform.hub.conftest import HubDatabase, real_decisions
from tests.platform.hub.models.pending_support import open_count
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _further, _settings
from tests.platform.hub.models.test_choice import _record
from tests.platform.hub.models.test_first_start_timing import _LIVE
from tests.platform.hub.models.test_occasions import OWN, _mark, _placed
from tests.platform.hub.models.test_program_limits_timing import clone
from tests.platform.hub.operations.test_remote_children_timing import _TASK

SESSIONS = 5
MANY = 350
"""The sessions two reports name at once: production saw batches of 300 to 400 rows on 2026-12-31."""
BUSY_SECONDS = 1.8
"""Longer than the brief waits of a drain of `SESSIONS` rows together (about 1.2 s), shorter than with the last one."""
_HOLD_TASK = "SELECT 1 FROM hub.task WHERE id = (SELECT task_id FROM hub.session WHERE id = %s) FOR UPDATE"
"""The task row of a session, held by the transaction that runs this."""


@pytest.fixture
def sessions(keys: Keys) -> list[UUID]:
    return sorted(UUID(_placed(keys)[0]) for _ in range(SESSIONS))


def _reported(keys: Keys, found: list[UUID], trigger: str = access.OBSERVATION) -> None:
    """The report of a device on `found`: their rows are open with a new `pos`."""
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.sessions(connection, Effects(), found, trigger, keys.hub.clock())


def _looked(
    monkeypatch: pytest.MonkeyPatch, before: Any = lambda _session: None, *, changes: bool = False
) -> list[UUID]:
    """The sessions the drains look at, in order; `before` runs before each look, which answers `changes`."""
    looked: list[UUID] = []

    def look(_connection: Any, session: UUID, _now: datetime, _verified: Any) -> bool:
        before(session)
        looked.append(session)
        return changes

    monkeypatch.setattr(access, "changes", look)
    return looked


def _line(caplog: pytest.LogCaptureFixture) -> str:
    [line] = [r.getMessage() for r in caplog.records if r.getMessage().startswith("access.pending_drained")]
    return line


def test_rows_reported_again_while_a_drain_is_under_way_are_closed_by_it(
    keys: Keys, sessions: list[UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every session is reported on again while the drain is at its first row, so its list is out of date for all the
    others. It closes each of them at the version it has by then, and leaves only the row reported on during its own
    decision."""
    _reported(keys, sessions)
    looked: list[UUID] = []
    looked = _looked(monkeypatch, lambda _session: None if looked else _reported(keys, sessions))
    assert pending.drain(keys.hub) == SESSIONS
    assert looked == sessions
    assert keys.rows("SELECT subject FROM hub.access_pending WHERE decided_at IS NULL") == [(str(sessions[0]),)]


def test_two_drains_at_once_decide_no_row_twice(
    keys: Keys, sessions: list[UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second drain has the same list while the first one is at its first row: it leaves that row alone and decides
    the others, which the first one then finds closed."""
    _reported(keys, sessions)
    reached, go_on = threading.Event(), threading.Event()

    def before(session: UUID) -> None:
        if session == sessions[0]:
            reached.set()
            assert go_on.wait(30)

    looked = _looked(monkeypatch, before)
    first = threading.Thread(target=pending.drain, args=(keys.hub,))
    first.start()
    try:
        assert reached.wait(30)
        assert pending.drain(keys.hub) == SESSIONS
        assert looked == sessions[1:]
    finally:
        go_on.set()
        first.join(30)
    assert looked == [*sessions[1:], sessions[0]]
    assert open_count(keys) == 0


def test_equal_decisions_of_a_session_are_made_once(
    keys: Keys, sessions: list[UUID], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """One push opens a row per trigger; both are closed by one look at the session. A report of a later time is looked
    at by itself."""
    _reported(keys, sessions)
    _reported(keys, sessions, access.READING)
    looked = _looked(monkeypatch)
    with caplog.at_level(logging.INFO, logger=pending.LOG.name):
        assert pending.drain(keys.hub) == 2 * SESSIONS
    assert looked == sessions
    assert f"rows={2 * SESSIONS} decided=0 unchanged={SESSIONS} combined={SESSIONS} held=0 failed=0" in _line(caplog)
    assert open_count(keys) == 0
    looked.clear()
    _reported(keys, sessions[:1])
    keys.hub.clock.advance(1)
    _reported(keys, sessions[:1], access.READING)
    pending.drain(keys.hub)
    assert looked == [sessions[0]] * 2


def test_a_held_lock_stops_no_row_after_it(
    keys: Keys, sessions: list[UUID], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Another transaction holds the task row of one session: the others are decided, its row stays open without a
    failed attempt, and the next drain decides it once the row is free."""
    _reported(keys, sessions)
    _looked(monkeypatch, changes=True)
    decided: list[UUID] = []
    real = access.decide_again

    def decide_again(connection: Any, asked: list[UUID], now: datetime, **options: Any) -> list[UUID]:
        found = real(connection, asked, now, **options)
        decided.extend(asked)
        return found

    monkeypatch.setattr(access, "decide_again", decide_again)
    with keys.hub.pool.connection() as holder, holder.transaction():
        holder.execute(_HOLD_TASK, (sessions[0],))
        with caplog.at_level(logging.INFO, logger=pending.LOG.name):
            pending.drain(keys.hub)
    assert decided == sessions[1:]
    assert " held=1 failed=0 " in _line(caplog)
    assert keys.rows("SELECT subject, attempts, retry_at FROM hub.access_pending WHERE decided_at IS NULL") == [
        (str(sessions[0]), 0, None)
    ]
    pending.drain(keys.hub)
    assert decided == [*sessions[1:], sessions[0]]
    assert open_count(keys) == 0


def test_a_row_opened_after_the_list_is_decided_by_a_new_reading_of_the_state(
    keys: Keys, sessions: list[UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    """What a drain read of the hub's state holds for the rows that were open before it read it. A row opened again
    while the drain is at the first one is judged by what is read after that, and so are the rows after it."""
    _reported(keys, sessions)
    passes: list[int] = []

    def look(_connection: Any, session: UUID, _now: datetime, verified: Any) -> bool:
        passes.append(id(verified))
        if session == sessions[0]:
            _reported(keys, sessions[1:2])
        return False

    kept: list[Any] = []
    real = access.platform_once

    def platform_once(root_key: Any) -> Any:
        kept.append(real(root_key))
        return kept[-1]

    monkeypatch.setattr(access, "platform_once", platform_once)
    monkeypatch.setattr(access, "changes", look)
    pending.drain(keys.hub)
    assert passes == [id(kept[0]), *[id(kept[1])] * (SESSIONS - 1)]
    assert open_count(keys) == 0


def test_a_batch_of_reports_leads_to_one_decision_per_session(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Two reports on an access that hundreds of sessions use, as production saw them: each session is decided once,
    although its order would change."""
    session = _placed(keys)[0]
    [(task,)] = keys.rows("SELECT task_id FROM hub.session WHERE id = %s", session)
    with keys.hub.pool.connection() as connection, connection.transaction():
        clone(connection, "task", task, MANY - 1, _TASK)
        clone(connection, "session", session, MANY - 1, _LIVE)
    found = [UUID(str(row[0])) for row in keys.rows("SELECT id FROM hub.session ORDER BY id")]
    assert len(found) == MANY
    _looked(monkeypatch, changes=True)
    decided: list[UUID] = []
    monkeypatch.setattr(access, "decide_again", lambda _connection, asked, _now, **_options: decided.extend(asked))
    _reported(keys, found)
    _reported(keys, found, access.READING)
    with caplog.at_level(logging.INFO, logger=pending.LOG.name):
        assert pending.drain(keys.hub) == 2 * MANY
    assert sorted(decided) == found
    assert f"rows={2 * MANY} decided={MANY} unchanged=0 combined={MANY} held=0 failed=0" in _line(caplog)
    assert open_count(keys) == 0


def _crowd(keys: Keys, session: str) -> None:
    """`MANY` further live sessions of the owner of `session`, each with a task and the order of its own."""
    [(task,)] = keys.rows("SELECT task_id FROM hub.session WHERE id = %s", session)
    known = [str(row[0]) for row in keys.rows("SELECT id FROM hub.session")]
    with keys.hub.pool.connection() as connection, connection.transaction():
        clone(connection, "task", task, MANY, _TASK)
        clone(connection, "session", session, MANY, _LIVE)
        columns = [
            str(row[0])
            for row in connection.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_schema = 'hub'"
                " AND table_name = 'session_access' AND column_name <> 'session_id'"
            ).fetchall()
        ]
        connection.execute(
            f"INSERT INTO hub.session_access (session_id, {', '.join(columns)})"
            f" SELECT s.id, {', '.join('a.' + column for column in columns)} FROM hub.session_access a, hub.session s"
            " WHERE a.session_id = %s AND NOT s.id = ANY(%s::uuid[])",
            (session, known),
        )


def _stored_again(keys: Keys, record: UUID | None) -> None:
    """The owner stored the further subscription `record` again, or (None) the own login: one open row for all the
    owner's live sessions."""
    writer = UUID(keys.bill.scene.writer.id)
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.credential(connection, Effects(), writer, SUBSCRIPTION, keys.hub.clock(), record=record)


def _released(keys: Keys) -> list[str]:
    """The sessions that got an order for a stored subscription."""
    query = "SELECT session_id::text FROM hub.access_decision WHERE trigger = ANY(%s) ORDER BY session_id"
    return [str(row[0]) for row in keys.rows(query, [access.RELEASE, access.STORED])]


@pytest.mark.parametrize("own", [False, True], ids=["a further subscription", "the own login"])
def test_a_subscription_stored_again_without_effect_takes_no_lock_of_the_audit_chain(keys: Keys, own: bool) -> None:
    """The real decision for hundreds of sessions, none of which changes: the row is closed while another transaction
    holds the lock every writer needs. An own login ends the blocks of the former one, but there is none to end."""
    _settings(keys, "subscription")
    record = _further(keys, keys.bill.scene.writer.id, 20)
    session, order = _placed(keys)
    assert order.key == record
    _crowd(keys, session)
    _stored_again(keys, None if own else UUID(record))
    with keys.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        pending.drain(keys.hub)
        assert open_count(keys) == 0
    assert _released(keys) == []


def test_an_own_login_that_ends_a_block_takes_the_locks_in_their_order(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The block ends under the lock of the audit chain and the task row of the session that made it, which are taken
    first; while another transaction holds the lock of the chain the row waits and nothing ended. The task row of the
    owner's other live session stops nothing (#5159)."""
    writer = keys.bill.scene.writer.id
    _record(keys, writer, SUBSCRIPTION)
    found = sorted(_placed(keys)[0] for _ in range(2))
    _mark(keys, OWN(writer), "blocked", found[0])
    blocks = "SELECT count(*) FROM hub.access_limit WHERE kind = 'blocked' AND ended_at IS NULL"
    steps: list[str] = []
    locked, ended = access.lock_tasks, limits.renewed

    def lock_tasks(connection: Any, sessions: list[UUID]) -> None:
        steps.extend(["locked", *(str(session) for session in sessions)])
        locked(connection, sessions)

    def renewed(connection: Any, *args: Any, **options: Any) -> Any:
        held = connection.execute(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted AND pid = pg_backend_pid()"
            " AND objid = %s",
            (AUDIT_LOCK,),
        ).fetchone()
        steps.append(f"ended under {held[0]} audit lock")
        return ended(connection, *args, **options)

    _stored_again(keys, None)
    with keys.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        pending.drain(keys.hub)
        assert (open_count(keys), keys.rows(blocks)) == (1, [(1,)])
    monkeypatch.setattr(access, "lock_tasks", lock_tasks)
    monkeypatch.setattr(limits, "renewed", renewed)
    with keys.hub.pool.connection() as holder, holder.transaction():
        holder.execute(_HOLD_TASK, (found[1],))
        pending.drain(keys.hub)
        assert steps[:3] == ["locked", found[0], "ended under 1 audit lock"]
        assert (open_count(keys), keys.rows(blocks)) == (0, [(0,)])


@pytest.mark.parametrize("own", [False, True], ids=["a further subscription", "the own login"])
def test_a_subscription_stored_again_decides_exactly_the_sessions_that_change(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, own: bool
) -> None:
    """A few sessions without an access among hundreds that keep theirs: only they are decided under the locks."""
    _settings(keys, "subscription")
    without = sorted(_placed(keys)[0] for _ in range(3))
    writer = keys.bill.scene.writer.id
    record: str | None = None
    if own:
        _record(keys, writer, SUBSCRIPTION)
    else:
        record = _further(keys, writer, 20)
    session, order = _placed(keys)
    assert order == access.Order("subscription", "own" if own else access.SHARED, record)
    _crowd(keys, session)
    under_locks: list[str] = []
    real = access.decide_again

    def decide_again(connection: Any, asked: list[UUID], now: datetime, **options: Any) -> list[UUID]:
        under_locks.extend(str(found) for found in asked)
        return real(connection, asked, now, **options)

    monkeypatch.setattr(access, "decide_again", decide_again)
    _stored_again(keys, None if record is None else UUID(record))
    pending.drain(keys.hub)
    assert open_count(keys) == 0
    assert sorted(under_locks) == _released(keys) == without


def test_a_row_of_many_sessions_holds_up_no_other_row_longer_than_a_piece(
    keys: Keys, sessions: list[UUID], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """With pieces of one session: the row behind a stored subscription is decided after its first session, and one
    opened meanwhile before its second. The row's sessions are found once and each is judged once."""
    behind, late = sorted(UUID(_placed(keys)[0]) for _ in range(2))
    keys.execute("UPDATE hub.session SET owner_id = %s WHERE id = ANY(%s)", keys.bill.scene.reader.id, [behind, late])
    _stored_again(keys, UUID(uuid7()))
    _reported(keys, [behind])
    looked: list[UUID] = []
    looked = _looked(monkeypatch, lambda _session: None if looked else _reported(keys, [late]))
    queued: list[Any] = []
    monkeypatch.setattr("agent_hub.models.pending.worker.queue", lambda *work: queued.append(work))
    monkeypatch.setattr(pending, "PIECE_SECONDS", 0.0)
    finds: list[str] = []
    real = pending.asked

    def asked(connection: Any, row: pending.Pending, *rest: Any) -> list[UUID]:
        finds.append(row.occasion)
        return real(connection, row, *rest)

    monkeypatch.setattr(pending, "asked", asked)
    with caplog.at_level(logging.INFO, logger=pending.LOG.name):
        assert pending.drain(keys.hub) == 2
    assert looked == [sessions[0], behind]
    assert " held=0 failed=0 more=1 " in _line(caplog)
    assert queued == [(pending.after_answer, DECISIONS)]
    pending.drain(keys.hub)
    assert looked == [sessions[0], behind, late, sessions[1]]
    while open_count(keys):
        pending.drain(keys.hub)
    assert looked == [sessions[0], behind, late, *sessions[1:]]
    assert finds == [pending.CREDENTIAL, pending.SESSION, pending.SESSION]
    assert (len(queued), pending._PART) == (SESSIONS - 1, {})


def test_the_look_at_renewed_logins_follows_the_rest_of_a_row_the_job_began(
    keys: Keys, sessions: list[UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job hands the rest of a row to the worker from its own thread. A look that waits there already would read the
    orders from before the rest, so another one comes after the last piece of the row."""
    _stored_again(keys, UUID(uuid7()))
    keys.hub.clock.advance(pending.GRACE_SECONDS)
    ran: list[Any] = []
    gate = threading.Event()

    def look(_context: Any) -> tuple[dict[str, int], bool]:
        ran.append("look")
        return {}, False

    def hold(_context: Any) -> None:
        gate.wait(10)

    _looked(monkeypatch, ran.append)
    monkeypatch.setattr(model_wake, "_look", look)
    monkeypatch.setattr(pending, "PIECE_SECONDS", 0.0)
    with real_decisions(keys.hub):
        worker.queue(hold, DECISIONS)
        model_wake.on_access(pending.SIGNAL, {})
        assert pending.left_over(keys.hub) == 1
        assert ran == sessions[:1]
        gate.set()
        worker.wait()
    assert ran == [sessions[0], "look", *sessions[1:], "look"]
    assert open_count(keys) == 0


def test_what_is_kept_of_a_row_goes_once_the_row_is_closed_by_another_drain(
    keys: Keys, sessions: list[UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5159: a drain of this process did a part of a row, and another process closes the row before its next turn. The
    part stays while that one holds the row's claim or the next try is not due, and goes with the first turn that finds
    the row closed."""
    _reported(keys, sessions[:1])
    _looked(monkeypatch)
    with keys.hub.pool.connection() as connection:
        with connection.transaction():
            [row] = pending.open_rows(connection, None, keys.hub.clock())
        part = pending.Part(row.pos)
        monkeypatch.setattr(pending, "_PART", {row.key: part})
        work = pending.Round(pending.reading(keys.hub, [row.pos]))

        def turn() -> dict[Any, Any]:
            assert pending._turn(keys.hub, connection, row, work, pending.ROUNDS_MS[0]) == pending.DONE
            return dict(pending._PART)

        with keys.hub.pool.connection() as other, claimed(other, row.key, keys.hub.clock()) as claim:
            assert claim.row is not None
            assert turn() == {row.key: part}
        keys.execute("UPDATE hub.access_pending SET retry_at = %s", keys.hub.clock() + timedelta(seconds=60))
        assert turn() == {row.key: part}
        keys.execute("UPDATE hub.access_pending SET decided_at = %s", keys.hub.clock())
        assert turn() == {}


@pytest.mark.parametrize("look", [pending.drain, pending.left_over], ids=["the worker", "the job"])
def test_what_is_kept_of_a_row_goes_also_when_it_was_closed_before_the_list(
    keys: Keys, sessions: list[UUID], monkeypatch: pytest.MonkeyPatch, look: Callable[[Any], int]
) -> None:
    """#5348: a drain did a part of three rows. Another process closes the first before the next list is read, so no
    turn comes to it any more; another drain holds the second, and the next try of the third is not due. Only the part
    of the closed row goes, and the two others go on where they stopped: their sessions are found once."""
    _looked(monkeypatch)
    monkeypatch.setattr("agent_hub.models.pending.worker.queue", lambda *_work: None)
    monkeypatch.setattr(pending, "PIECE_SECONDS", 0.0)
    monkeypatch.setattr(pending, "_PART", {})
    finds: list[UUID | None] = []
    real = pending.asked

    def asked(connection: Any, row: pending.Pending, *rest: Any) -> list[UUID]:
        finds.append(row.record_id)
        return real(connection, row, *rest)

    monkeypatch.setattr(pending, "asked", asked)
    records = [UUID(uuid7()) for _ in range(3)]
    for record in records:
        _stored_again(keys, record)
    pending.drain(keys.hub)
    begun = dict(pending._PART)
    closed, held, later = (next(key for key in begun if str(record) in key[1]) for record in records)
    keys.execute("UPDATE hub.access_pending SET decided_at = %s WHERE subject = %s", keys.hub.clock(), closed[1])
    due = keys.hub.clock() + timedelta(seconds=60)
    keys.execute("UPDATE hub.access_pending SET retry_at = %s WHERE subject = %s", due, later[1])
    with keys.hub.pool.connection() as other, claimed(other, held, keys.hub.clock()) as claim:
        assert claim.row is not None
        look(keys.hub)
        assert dict(pending._PART) == {held: begun[held], later: begun[later]}
    keys.hub.clock.advance(60)
    for _ in range(SESSIONS):
        look(keys.hub)
    assert (open_count(keys), pending._PART) == (0, {})
    assert finds == records


def test_rows_opened_again_while_the_list_is_read_do_not_keep_it_from_its_end(
    keys: Keys, sessions: list[UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5159: with pages of two rows, a device reports on every session again after each page, so each of their rows
    moves behind the page read last. The list ends with the rows that were open at its start, each of them once."""
    _reported(keys, sessions)
    monkeypatch.setattr(pending, "BATCH", 2)
    real, pages = pending.open_rows, list[int]()

    def open_rows(connection: Any, upto: datetime | None, now: datetime, *, after: int = 0) -> list[pending.Pending]:
        found = real(connection, upto, now, after=after)
        pages.append(len(found))
        assert len(pages) <= SESSIONS, "the list does not end"
        _reported(keys, sessions)
        return found

    monkeypatch.setattr(pending, "open_rows", open_rows)
    with keys.hub.pool.connection() as connection:
        listed = pending._list(connection, None, keys.hub.clock())
    assert [row.subject for row in listed] == [str(session) for session in sessions]
    assert pages == [2, 2, 1]
    looked = _looked(monkeypatch)
    pages.clear()
    assert pending.drain(keys.hub) == SESSIONS
    assert looked == sessions


def test_a_lock_that_stays_held_costs_a_round_a_few_waits(
    keys: Keys, sessions: list[UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each round waits longer than the one before, and once a holder stopped several decisions in a row the rest of
    the round only takes what is free: a drain of any length ends within seconds. The longest wait is for the lock of
    the audit chain alone; no later lock of the same decision is waited for longer than `turns.HOLDING_MS`."""
    _reported(keys, sessions)
    _looked(monkeypatch, changes=True)
    bounds: list[int] = []
    waits: list[tuple[int, str]] = []
    real = turns.bound

    def bound(connection: Any, wait_ms: int) -> None:
        bounds.append(wait_ms)
        real(connection, wait_ms)

    def refused(connection: Any, _asked: list[UUID], _now: datetime, **_options: Any) -> None:
        [(later,)] = connection.execute("SHOW lock_timeout").fetchall()
        waits.append((bounds[-1], later))
        raise psycopg.errors.LockNotAvailable

    monkeypatch.setattr(turns, "bound", bound)
    monkeypatch.setattr(access, "decide_again", refused)
    pending.drain(keys.hub)
    rest = [(1, "1ms")] * (SESSIONS - turns.REFUSALS)
    rounds = ((80, "80ms"), (320, "320ms"), (2000, "320ms"))
    assert waits == [wait for long in rounds for wait in ([long] * turns.REFUSALS + rest)]
    assert open_count(keys) == SESSIONS


def test_a_drain_gets_a_busy_lock_in_the_end(keys: Keys, sessions: list[UUID], monkeypatch: pytest.MonkeyPatch) -> None:
    """The lock of the audit chain is free only after longer than every brief wait together: the last round stands in
    its line until then, so the queue moves under a load where each wait takes a second."""
    _reported(keys, sessions)
    _looked(monkeypatch, changes=True)
    taken = threading.Event()

    def busy() -> None:
        with keys.hub.pool.connection() as holder, holder.transaction():
            holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
            taken.set()
            time.sleep(BUSY_SECONDS)

    holder = threading.Thread(target=busy)
    holder.start()
    assert taken.wait(10)
    pending.drain(keys.hub)
    holder.join()
    assert open_count(keys) == 0


def test_a_holder_that_is_idle_in_transaction_stops_only_what_needs_its_lock_and_is_named(
    keys: Keys, sessions: list[UUID], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One session's order would change and needs the lock of the audit chain; the rows of the others are closed, and
    the watch keeps who holds the lock (`hub.hub_wait`), without the log."""
    monkeypatch.setattr(lockwatch, "WAIT_SECONDS", 0.5)
    _reported(keys, sessions)
    monkeypatch.setattr(access, "changes", lambda _connection, session, *_rest: session == sessions[0])
    watch = lockwatch.LockWatch(
        lambda: migrated_db.connect(migrated_db.writer_role, autocommit=True), clock=keys.hub.clock
    )
    drain = threading.Thread(target=pending.drain, args=(keys.hub,))
    try:
        with timing.attributed("sample.work"), keys.hub.pool.connection() as holder, holder.transaction():
            holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
            drain.start()
            while drain.is_alive():
                watch.tick()
            assert keys.rows("SELECT subject, attempts FROM hub.access_pending WHERE decided_at IS NULL") == [
                (str(sessions[0]), 0)
            ]
        kept = keys.rows("SELECT kind, subject, holder, holder_state FROM hub.hub_wait")
        assert kept == [("lock", f"advisory:{AUDIT_LOCK}", "job sample.work", "idle in transaction")]
    finally:
        watch.stop()
        drain.join(30)
    pending.drain(keys.hub)
    assert open_count(keys) == 0


def test_a_row_without_effect_needs_no_lock_of_the_audit_chain(keys: Keys, sessions: list[UUID]) -> None:
    """The real decision: nothing changed for the sessions, so their rows are closed while another transaction holds
    the lock every writer needs."""
    _reported(keys, sessions)
    with keys.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        pending.drain(keys.hub)
        assert open_count(keys) == 0


def test_a_drain_does_not_wait_for_a_push_that_opens_a_row_again(
    keys: Keys, sessions: list[UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The push holds the row until its commit: the drain leaves that version open and goes on."""
    _reported(keys, sessions)
    _looked(monkeypatch)
    with keys.hub.pool.connection() as push, push.transaction():
        pending.sessions(push, Effects(), sessions[:1], access.OBSERVATION, keys.hub.clock())
        pending.drain(keys.hub)
        assert keys.rows("SELECT subject FROM hub.access_pending WHERE decided_at IS NULL") == [(str(sessions[0]),)]
    assert open_count(keys) == 1
    pending.drain(keys.hub)
    assert open_count(keys) == 0
