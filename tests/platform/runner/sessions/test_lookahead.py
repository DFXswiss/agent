"""HOT-46: the priority lane of a VM's journal (`sessions.lookahead`) and the alarm of slow calls
(`sessions.readwatch`).

The reads go the real way (queries kit: guest journal record -> journal handler -> controller -> tool -> answer at the
guest), the journal loop is the production wiring (`SessionService.journal`). Before HOT-46 a read waited for every
record journaled before it on its VM and for the outbox lock of its own audit: with the lock held by another writer
it was not answered at all.
"""

from __future__ import annotations

import asyncio
import io
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from agent_runner import registry
from agent_runner.crypto.ids import uuid7
from agent_runner.guestlink.client import JournalPage, JournalRecord
from agent_runner.guestlink.errors import GuestUnreachable
from agent_runner.metrics.counters import device_values
from agent_runner.operations import records as op_records
from agent_runner.sessions import lookahead, readwatch
from agent_runner.sessions.consume import PART_RECORDS, VmJournal
from agent_runner.sessions.extensions import state_observers
from agent_runner.sync.outbox import LOCK_ID
from agent_runner.workvm import journal as workvm_journal

from ..queries.kit import ALICE, RKit
from ..queries.kit import run as run_queries
from ..reconcile.rig import Rig
from ..settle import until

Json = dict[str, Any]
OUTPUT = {"message_id": "msg_1", "role": "assistant", "text": "x", "turn": 1}
NOW_TS = "2026-11-21T12:00:01.000Z"
"""A record time one second after the kit's wall clock (`sessions.kit.NOW`): never late."""
LATE_TS = "2026-11-21T11:59:00.000Z"
"""A record time 60 s before the kit's wall clock: late beyond `readwatch.ALARM_S`."""
WALL = 1_795_262_460.0
"""2026-11-21T12:01:00Z: 60 s after the record time `2026-11-21T12:00:00.000Z`."""


@asynccontextmanager
async def outbox_lock(dsn: str) -> AsyncIterator[psycopg.AsyncConnection[Any]]:
    """Another writer takes the device's outbox lock and holds it until its connection is closed (at the latest at
    the end of the block)."""
    holder = await psycopg.AsyncConnection.connect(dsn)
    try:
        await holder.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_ID,))  # in the open transaction
        yield holder
    finally:
        await holder.close()


def answer_of(kit: RKit, pending: str) -> Json | None:
    found = [answer for pid, answer in kit.skit.guest.answers() if pid == pending]
    assert len(found) <= 1, found
    return found[0] if found else None


@asynccontextmanager
async def journal_running(
    kit: RKit, holder: psycopg.AsyncConnection[Any] | None = None, **options: Any
) -> AsyncIterator[VmJournal]:
    """The VM's journal loop as the session service runs it (with the lane), stopped at the end of the block (after
    `holder`, a holder of the outbox lock, let it go)."""
    row = await kit.skit.ops.vm()
    service = kit.skit.service
    service.handlers, service.observers = registry.journal_handlers(), state_observers()  # the daemon's wiring
    journal = service.journal(row)
    for name, value in options.items():
        setattr(journal, name, value)
    stopping = asyncio.Event()
    task = asyncio.ensure_future(journal.run(stopping))
    try:
        yield journal
    finally:
        if holder is not None:
            await holder.close()
        stopping.set()
        await task


def query(kit: RKit, sid: str, tool: str = "list_operations", arguments: Json | None = None, ts: str = NOW_TS) -> str:
    pending = uuid7()
    kit.skit.guest.emit(sid, "platform.query", {"pending_id": pending, "tool": tool, "arguments": arguments or {}}, ts)
    return pending


def output_part(kit: RKit, sid: str) -> None:
    """A full first part of output records: the loop handles them and then waits for the outbox lock to commit them,
    so it reaches no record behind them while another writer holds the lock. `sid` has to run on the kit's VM: the
    output of any other session writes nothing, and a part without an outbox item never asks for the lock."""
    for _ in range(PART_RECORDS):
        kit.skit.guest.emit(sid, "session.output", OUTPUT)


def test_a_read_is_answered_while_the_journal_loop_waits_for_the_outbox_lock(rig: Rig) -> None:
    async def body(kit: RKit) -> None:
        sid = await kit.session(1)
        await kit.instruct(sid, ALICE)
        guest = kit.skit.guest
        output_part(kit, sid)
        pending = query(kit, sid)
        async with outbox_lock(rig.dsn) as holder, journal_running(kit, holder):
            await until(lambda: answer_of(kit, pending) is not None, "the answer while the lock is held")
            assert answer_of(kit, pending)["status"] == "ok", answer_of(kit, pending)  # type: ignore[index]
            assert guest.acked == 0  # the loop still waits for the lock with the output records
            await holder.close()
            await until(lambda: guest.acked == PART_RECORDS + 1, "the loop after the lock")
        await until(lambda: not kit.skit.controller.records, "the audit written after the answer")
        assert [audit["action"] for audit in await kit.read_audits()] == ["read.session.list_operations"]
        assert [answer for pid, answer in guest.answers() if pid == pending] == [answer_of(kit, pending)]
        assert any("query_audit_late tool=list_operations" in line for line in kit.skit.lines)

    run_queries(rig, body)


def test_a_work_vm_call_of_a_session_not_on_this_vm_is_answered_while_the_loop_waits(rig: Rig) -> None:
    """2026-12-16 (bursts of `guest.error pending_expired`): the work VM call of a session of this runner that does not
    run on the VM that journaled it gets the named error `unavailable` (`ELSEWHERE`) from the lane, also while the
    journal loop waits for the outbox lock. Red before: the lane dropped it and the loop too - no answer at all."""

    async def body(kit: RKit) -> None:
        sid = await kit.session(1)
        await kit.instruct(sid, ALICE)
        # the output of a session that does run on this VM holds the loop at the lock: the records of `sid` are foreign
        # here and write nothing, so the loop would pass them without the lock and acknowledge the page at any moment
        output_part(kit, await kit.session(2))
        async with await psycopg.AsyncConnection.connect(rig.dsn, autocommit=True) as conn:
            await conn.execute("UPDATE runner.session SET vm_id = NULL WHERE id = %s", (sid,))
        pending = uuid7()
        call = {"pending_id": pending, "tool": "workvm_status", "arguments": {}}
        kit.skit.guest.emit(sid, "workvm.call", call, NOW_TS)
        # the named error runs nothing, so the device's work VMs are not needed: the rig's config double has none of
        # their settings (the real `Config` has them all, `workvms_for` reads them)
        setattr(kit.env.context, workvm_journal.ATTRIBUTE, workvm_journal.Calls(None))
        async with outbox_lock(rig.dsn) as holder, journal_running(kit, holder):
            await until(lambda: answer_of(kit, pending) is not None, "the named error while the lock is held")
            assert answer_of(kit, pending) == {
                "status": "error",
                "error": {"error": "unavailable", "message": workvm_journal.ELSEWHERE},
            }
            assert kit.skit.guest.acked == 0  # the loop still waits for the lock

    run_queries(rig, body)


def test_the_first_calls_of_a_turn_wait_for_its_start_and_are_answered_once(rig: Rig) -> None:
    async def body(kit: RKit) -> None:
        sid = await kit.session(1)
        await kit.instruct(sid, ALICE)
        other = await kit.session(2)
        await kit.instruct(other, ALICE)
        guest = kit.skit.guest
        output_part(kit, sid)
        guest.emit(sid, "session.state", {"state": "working", "at": NOW_TS})
        operation_id = uuid7()
        guest.emit(
            sid,
            "operation.request",
            {
                "pending_id": uuid7(),
                "operation_id": operation_id,
                "type": "task.set_title",
                "params": {"title": "x"},
                "requested_at": NOW_TS,
                "local_check": "passed",
            },
        )
        behind = query(kit, sid)
        free = query(kit, other)  # another session's read does not wait for this turn
        async with outbox_lock(rig.dsn) as holder, journal_running(kit, holder) as journal:
            await until(lambda: answer_of(kit, free) is not None, "the other session's read")
            assert answer_of(kit, behind) is None
            async with kit.env.pool.connection() as conn:
                assert await op_records.get(conn, operation_id) is None
            assert journal.lane is not None
            assert [record.seq for record in journal.lane.deferred] == [PART_RECORDS + 2, PART_RECORDS + 3]
            await holder.close()
            await until(lambda: answer_of(kit, behind) is not None, "the read after the turn's start")
            await until(lambda: guest.acked == PART_RECORDS + 4, "the loop")
        async with kit.env.pool.connection() as conn:
            assert await op_records.get(conn, operation_id) is not None  # recorded once (the ID is the key)
        assert len([pid for pid, _ in guest.answers() if pid in (behind, free)]) == 2

    run_queries(rig, body)


def test_a_late_read_raises_the_alarm_once_per_session(rig: Rig) -> None:
    async def body(kit: RKit) -> None:
        sid = await kit.session(1)
        await kit.instruct(sid, ALICE)
        first = query(kit, sid, ts=LATE_TS)
        second = query(kit, sid, ts=LATE_TS)
        waited = query(kit, sid, "get_operation", {"operation_id": uuid7(), "wait_seconds": 30}, ts=NOW_TS)
        async with journal_running(kit):
            await until(lambda: all(answer_of(kit, p) is not None for p in (first, second, waited)), "the answers")
            await until(lambda: kit.skit.guest.acked == 3, "the loop")
        watch = readwatch.watch_for(kit.skit.ops.kit.session_env)
        await until(lambda: not watch.tasks, "the alarm's audit")
        lines = [line for line in kit.skit.lines if line.startswith("runner.alert read_slow ")]
        assert f"runner.alert read_slow session_id={sid} kind=platform.query stage=pickup seconds=60.0" in lines
        assert any(f"session_id={sid} kind=platform.query stage=answer seconds=60.0" in line for line in lines)
        assert watch.slow == len(lines) == 4  # pickup and answer of both late reads; the waiting read is in time
        alerts = [audit for audit in await kit.env.audits() if audit["action"] == "runner.alert"]
        assert [(a["session_id"], a["target_id"], a["detail"]) for a in alerts] == [
            (sid, sid, {"alert": "read_slow", "value": 60})
        ]
        assert device_values(kit.env.context, 0)["agent_runner_device_reads_slow_total"] == 4

    run_queries(rig, body)


def test_a_late_call_the_lane_did_not_take_raises_the_alarm_in_the_loop(rig: Rig) -> None:
    async def body(kit: RKit) -> None:
        sid = await kit.session(1)
        await kit.instruct(sid, ALICE)
        late = query(kit, sid, ts=LATE_TS)
        kit.skit.guest.emit("01930005-0000-7000-8000-00000000ffff", "platform.query", {"x": 1}, LATE_TS)
        kit.skit.guest.emit("not-a-session", "workvm.call", {"x": 1}, LATE_TS)
        kit.skit.guest.emit(sid, "session.output", OUTPUT, LATE_TS)
        async with journal_running(kit, lookahead=False):
            await until(lambda: answer_of(kit, late) is not None, "the answer")
            await until(lambda: kit.skit.guest.acked == 4, "the loop")
        pickups = [line for line in kit.skit.lines if "stage=pickup" in line]
        assert pickups == [f"runner.alert read_slow session_id={sid} kind=platform.query stage=pickup seconds=60.0"]

    run_queries(rig, body)


def test_a_read_whose_answer_fails_is_logged_and_not_measured(rig: Rig) -> None:
    async def body(kit: RKit) -> None:
        sid = await kit.session(1)

        async def broken(*_args: Any) -> None:
            raise RuntimeError("guest")

        kit.skit.controller._answer = broken  # type: ignore[method-assign,assignment]
        await kit.journal_read(sid, "list_operations")
        await kit.skit.settle_queries()
        assert "runner.subagents query_unanswered tool=list_operations error=RuntimeError" in kit.skit.lines
        assert readwatch.watch_for(kit.skit.ops.kit.session_env).slow == 0

    run_queries(rig, body)


# -- the lane alone --------------------------------------------------------------------------------------------------


def record(seq: int, kind: str, sid: str | None = "s1", **body: Any) -> JournalRecord:
    return JournalRecord(seq, NOW_TS, sid, kind, body)


class Spawns(lookahead.Lookahead):
    def __init__(self, after: int = 0) -> None:
        super().__init__(SimpleNamespace(), after)
        self.spawned: list[int] = []

    def spawn(self, found: JournalRecord) -> None:
        self.spawned.append(found.seq)


def test_the_lane_hands_over_calls_keeps_them_behind_their_turn_and_forgets_what_the_loop_passed() -> None:
    lane = Spawns(after=2)
    lane.look(record(1, "platform.query"))  # below the cursor
    lane.look(record(3, "session.output"))
    lane.look(record(4, "platform.query"))
    lane.look(record(5, "session.state", state="working"))
    lane.look(record(6, "operation.request"))
    lane.look(record(7, "workvm.call", sid="s2"))
    lane.look(record(8, "session.state", sid=None))
    assert lane.spawned == [4, 7]
    assert [found.seq for found in lane.deferred] == [6]
    lane.passed(2)  # nothing new
    lane.passed(4)
    assert [found.seq for found in lane.deferred] == [6]
    lane.passed(5)
    assert lane.spawned == [4, 7, 6]
    assert lane.deferred == []
    assert lane.barriers == {}
    lane.look(record(9, "session.state"))
    lane.look(record(10, "hub.relay"))
    lane.passed(10)  # the loop was faster: it handled the call itself
    assert lane.spawned == [4, 7, 6]
    assert lane.deferred == []
    lane.look(record(10, "hub.relay"))
    lane.handled = 20
    lane.cursor = 10
    lane.look(record(11, "hub.relay"))  # the loop already passed it
    assert lane.spawned == [4, 7, 6]
    lane.rewound()
    assert (lane.cursor, lane.handled, lane.barriers, lane.deferred, lane.taken) == (0, 0, {}, [], set())


def test_the_lane_keeps_a_bounded_number_of_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lookahead, "MAX_DEFERRED", 1)
    lane = Spawns()
    lane.look(record(1, "session.state"))
    lane.look(record(2, "platform.query"))
    lane.look(record(3, "platform.query"))
    assert [found.seq for found in lane.deferred] == [2]


@pytest.mark.parametrize("error", [ValueError("x"), RuntimeError("x")])
def test_a_hand_over_that_fails_is_left_to_the_loop(rig: Rig, error: Exception) -> None:
    async def body(kit: RKit) -> None:
        sid = await kit.session(1)
        row = await kit.skit.ops.vm()

        async def failing(*_args: Any) -> None:
            raise error

        started = asyncio.Event()

        async def hanging(*_args: Any) -> None:
            started.set()
            await asyncio.Event().wait()

        handlers = {"platform.query": failing, "workvm.call": hanging}
        journal = VmJournal(kit.skit.ops.kit.session_env, row, handlers=handlers)
        lane = lookahead.Lookahead(journal, 0)
        lane.spawn(record(1, "platform.query", sid=sid))
        lane.spawn(record(2, "platform.query", sid="01930005-0000-7000-8000-00000000ffff"))  # not on this device
        lane.spawn(record(3, "platform.query", sid="nope"))
        lane.spawn(record(4, "session.output", sid=sid))  # no handler
        await asyncio.gather(*list(lane.tasks))
        lane.spawn(record(5, "workvm.call", sid=sid))
        await started.wait()
        await lane.close()  # a hand-over still running ends with the loop
        assert lane.tasks == set()
        assert not lane.took(1)
        assert lane.took(2)
        unhandled = [line for line in kit.skit.lines if "lookahead_unhandled" in line]
        if isinstance(error, ValueError):
            assert unhandled == []
        else:
            assert unhandled == [
                f"runner.journal lookahead_unhandled vm_id={row.id} kind=platform.query seq=1 error=RuntimeError"
            ]

    run_queries(rig, body)


def test_the_lane_leaves_a_read_of_a_session_on_another_vm_to_the_loop(rig: Rig) -> None:
    """Only the kinds of `ELSEWHERE_KINDS` of a session on another VM are answered by the lane; a read of such a
    session reaches no handler and gets no answer from the lane (the loop logs it, `foreign_session`)."""

    async def body(kit: RKit) -> None:
        sid = await kit.session(1)
        row = await kit.skit.ops.vm()
        async with await psycopg.AsyncConnection.connect(rig.dsn, autocommit=True) as conn:
            await conn.execute("UPDATE runner.session SET vm_id = NULL WHERE id = %s", (sid,))
        called: list[Any] = []

        async def handler(*args: Any) -> None:
            called.append(args)

        journal = VmJournal(kit.skit.ops.kit.session_env, row, handlers={"platform.query": handler})
        lane = lookahead.Lookahead(journal, 0)
        lane.spawn(record(1, "platform.query", sid=sid))
        await asyncio.gather(*list(lane.tasks))
        assert called == []
        assert kit.skit.guest.answers() == []
        assert "platform.query" not in lookahead.ELSEWHERE_KINDS

    run_queries(rig, body)


def test_the_lane_survives_its_guest_connection_and_a_replaced_journal(monkeypatch: pytest.MonkeyPatch) -> None:
    async def main() -> None:
        monkeypatch.setattr(lookahead, "BACKOFF_S", 0)
        lines: list[str] = []
        stopping = asyncio.Event()
        pages = [GuestUnreachable("x"), JournalPage(records=(), head=1), "stop"]

        class Client:
            async def __aenter__(self) -> Client:
                return self

            async def __aexit__(self, *_args: object) -> None:
                return None

            async def journal(self, after: int, *, limit: int, wait: int) -> JournalPage:
                found = pages.pop(0)
                if found == "stop":
                    stopping.set()
                    return JournalPage(records=(), head=after)
                if isinstance(found, Exception):
                    raise found
                assert isinstance(found, JournalPage)
                return found

        async def client(_vm: Any) -> Client:
            return Client()

        env = SimpleNamespace(client=client, log=lines.append)
        lane = lookahead.Lookahead(SimpleNamespace(env=env, vm=SimpleNamespace(id="vm-1")), 5)
        await lane.run(stopping)
        assert lines == ["runner.journal lookahead_failed vm_id=vm-1 error=GuestUnreachable"]
        assert lane.cursor == 0  # the head below the cursor: a replaced journal

    asyncio.run(main())


def test_the_loop_tells_the_lane_when_the_journal_was_replaced(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    told: list[lookahead.Lookahead] = []
    original = lookahead.Lookahead.rewound

    def rewound(lane: lookahead.Lookahead) -> None:
        told.append(lane)
        original(lane)

    monkeypatch.setattr(lookahead.Lookahead, "rewound", rewound)

    async def body(kit: RKit) -> None:
        sid = await kit.session(1)
        guest = kit.skit.guest
        guest.emit(sid, "session.output", OUTPUT)
        async with journal_running(kit) as journal:
            await until(lambda: guest.acked == 1, "the loop")
            lane = journal.lane
            guest.head_offset = 1  # the guest's head below the cursor: its journal was replaced
            await until(lambda: any("runner.journal rewound" in line for line in kit.skit.lines), "the rewind")
            guest.head_offset = 0
            await until(lambda: lane in told, "the lane told")
        assert journal.lane is None

    run_queries(rig, body)


# -- the alarm alone -------------------------------------------------------------------------------------------------


def test_record_times_that_are_not_contract_times_are_never_late() -> None:
    assert readwatch.age("2026-11-21T12:00:00.000Z", WALL) == 60.0
    assert readwatch.age("t", WALL) == 0.0
    assert readwatch.age("2026-11-21T12:02:00.000Z", WALL) == 0.0


def test_an_alarm_whose_audit_cannot_be_written_keeps_its_line() -> None:
    async def main() -> None:
        lines: list[str] = []

        class Broken:
            async def __aenter__(self) -> None:
                raise RuntimeError("store")

            async def __aexit__(self, *_args: object) -> None:
                return None

        def broken() -> Broken:
            return Broken()

        env = SimpleNamespace(
            context=None, log=lines.append, wall=lambda: WALL, clock=lambda: 0.0, read_transaction=broken
        )
        watch = readwatch.watch_for(env)
        assert readwatch.watch_for(env) is watch
        session = SimpleNamespace(id="s1", task_id="t1")
        watch.picked(env, session, kind="platform.query", ts="2026-11-21T12:00:00.000Z")
        await asyncio.gather(*list(watch.tasks))
        assert lines == [
            "runner.alert read_slow session_id=s1 kind=platform.query stage=pickup seconds=60.0",
            "runner.alert read_slow_unrecorded session_id=s1 error=RuntimeError",
        ]

    asyncio.run(main())


def test_the_audit_memory_of_the_alarm_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    async def main() -> None:
        monkeypatch.setattr(readwatch, "MEMORY", 1)
        written: list[Any] = []

        @asynccontextmanager
        async def transaction() -> AsyncIterator[Any]:
            yield None

        async def enqueue(_conn: Any, kind: str, body: Json) -> None:
            written.append(body["session_id"])

        clock = [0.0]
        env = SimpleNamespace(
            context=None,
            log=io.StringIO().write,
            wall=lambda: WALL,
            clock=lambda: clock[0],
            read_transaction=transaction,
            outbox=SimpleNamespace(enqueue=enqueue),
        )
        watch = readwatch.watch_for(env)
        for sid in ("s1", "s2", "s1"):
            watch.picked(env, SimpleNamespace(id=sid, task_id="t"), kind="workvm.call", ts="2026-11-21T12:00:00.000Z")
        clock[0] = readwatch.REPEAT_S
        watch.picked(env, SimpleNamespace(id="s1", task_id="t"), kind="workvm.call", ts="2026-11-21T12:00:00.000Z")
        await asyncio.gather(*list(watch.tasks))
        assert written == ["s1", "s2", "s1", "s1"]
        assert list(watch.audited) == ["s1"]

    asyncio.run(main())
