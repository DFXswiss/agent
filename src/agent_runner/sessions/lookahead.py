"""Priority lane of a VM's guest journal (HOT-46): the calls a session waits for never queue behind the journal.

The journal loop (`sessions.consume.VmJournal`) handles every record of a VM in journal order, part by part, each part
in one store transaction that writes its outbox items under the device's outbox lock. A VM carries several sessions,
and their output, tool, hook, terminal and usage records are most of its journal. A call a session waits for - a read
(`platform.query`), a work VM or browser call (`workvm.call`), an operation request (`operation.request`), an
orchestrator relay (`hub.relay`) - so waited for every record journaled before it, of every session of the VM. On
2026-12-01 that was minutes: the guests gave up after 10 to 33 s, the sessions saw `timeout` or a `pending` that the
runner and the hub had long replaced by the final state, and their operations ran minutes after they were requested.

`Lookahead` (one per journal loop, `VmJournal(..., lookahead=True)`, the production wiring of `SessionService`) reads
the same journal ahead of the loop with a cursor of its own (`GET /v1/journal`, pages of `PAGE_RECORDS`, never
acknowledged) and hands each record of `FAST_KINDS` at once to the handler of its kind, in a short transaction on the
read lane of the store (`SessionEnv.read_transaction`) bounded by `DISPATCH_MAX_S`. The journal loop still hands the
same record to the same handler later, in its order: the handlers take a pending call once (`pending_id`) and record
an operation once (`operation_id`), so the record is answered once and the loop stays the complete, durable path - a
record the lane could not hand over (store error, time limit, a restart in between) is handled there as before.

**Turn order.** The handlers stamp the call with the acting user of the session's turn (`credentials.acting.stamp`),
which `session.state` records set (an accepted prompt opens the turn, its end closes it). A record of `FAST_KINDS`
behind a `session.state` record of its session that the loop has not committed yet is therefore kept (`deferred`) and
handed over as soon as the loop committed that record (`passed`, called by the loop after each part): a call never
overtakes the start of its turn. Such records are the first calls of a turn only; every later call of the turn is
handed over at once. A guest that is not trusted gains nothing: it could journal the call before the state record
anyway. `deferred` keeps at most `MAX_DEFERRED` records (beyond, the loop handles them).

The pickup time of every handed-over record goes to the alarm of slow calls (`readwatch`). A failure of the lane never
touches the loop: an error of the guest connection is the fact line `runner.journal lookahead_failed` and a new
attempt after `BACKOFF_S`; a journal replaced under the cursor (head below it) starts the lane at 0 again; a record a
handler refuses is left to the loop, which skips it with its own fact line.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

from agent_runner.crypto.errors import CryptoError
from agent_runner.guestlink.client import JOURNAL_WAIT_MAX_S, JournalRecord
from agent_runner.sessions import records, sealed
from agent_runner.sessions.readwatch import watch_for

FAST_KINDS = frozenset({"operation.request", "platform.query", "workvm.call", "hub.relay"})
ELSEWHERE_KINDS = frozenset({"workvm.call"})
"""Kinds whose call of a session of this runner that runs on another VM is answered with a named error
(`workvm.journal.elsewhere`, `ELSEWHERE`): the lane answers it too, so that answer does not wait for the loop; the loop
still logs the record (`foreign_session`) and its repetition of the answer is skipped (`Calls.answered`)."""
BARRIER_KINDS = frozenset({"session.state"})
PAGE_RECORDS = 200
DISPATCH_MAX_S = 5.0
MAX_DEFERRED = 1024
BACKOFF_S = 1.0
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


async def _elsewhere(journal: Any, conn: Any, record: JournalRecord, session: Any) -> None:
    from agent_runner.workvm import journal as workvm_journal  # noqa: PLC0415 - the work VM area imports this one

    workvm_journal.elsewhere(journal.env, journal.vm, await sealed.opened(conn, record, session))


class Lookahead:
    """The priority lane of one journal loop (module docstring)."""

    def __init__(self, journal: Any, after: int) -> None:
        self.journal = journal
        self.cursor = after
        """The last record the lane looked at."""
        self.handled = after
        """The last record the journal loop committed."""
        self.barriers: dict[str, int] = {}
        """Per session: the last `session.state` record the lane saw."""
        self.deferred: list[JournalRecord] = []
        self.taken: set[int] = set()
        """Records the lane handed over that the loop has not passed yet."""
        self.tasks: set[asyncio.Task[None]] = set()

    # -- what to hand over ---------------------------------------------------------------------------------------

    def _blocked(self, record: JournalRecord) -> bool:
        return self.barriers.get(record.session_id or "", 0) > self.handled

    def look(self, record: JournalRecord) -> None:
        """One record of the journal, in order: note a turn, hand over or keep a call."""
        if record.seq <= self.cursor:
            return
        self.cursor = record.seq
        if record.kind in BARRIER_KINDS and record.session_id is not None:
            self.barriers[record.session_id] = record.seq
            return
        if record.kind not in FAST_KINDS or record.seq <= self.handled:
            return
        if not self._blocked(record):
            self.spawn(record)
        elif len(self.deferred) < MAX_DEFERRED:
            self.deferred.append(record)

    def passed(self, seq: int) -> None:
        """The loop committed every record up to `seq`: forget what it holds, hand over what waited for it."""
        if seq <= self.handled:
            return
        self.handled = seq
        self.taken = {taken for taken in self.taken if taken > seq}
        self.barriers = {sid: barrier for sid, barrier in self.barriers.items() if barrier > seq}
        waiting = [record for record in self.deferred if record.seq > seq]
        self.deferred = [record for record in waiting if self._blocked(record)]
        for record in waiting:
            if not self._blocked(record):
                self.spawn(record)

    def rewound(self) -> None:
        """The guest's journal was replaced: everything starts at 0 again."""
        self.cursor = self.handled = 0
        self.barriers.clear()
        self.deferred.clear()
        self.taken.clear()

    def took(self, seq: int) -> bool:
        """Whether the lane handed record `seq` over (the loop's handling of it is then a repetition)."""
        return seq in self.taken

    # -- handing over --------------------------------------------------------------------------------------------

    def spawn(self, record: JournalRecord) -> None:
        self.taken.add(record.seq)
        task = asyncio.ensure_future(self.dispatch(record))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def dispatch(self, record: JournalRecord) -> None:
        journal = self.journal
        env = journal.env
        handler = journal.handlers.get(record.kind)
        if handler is None:
            return
        sid = record.session_id
        if sid is None or not _UUID_RE.fullmatch(sid):
            return  # the loop logs it
        try:
            async with asyncio.timeout(DISPATCH_MAX_S), env.read_transaction() as conn:
                session = await records.get(conn, sid)
                if session is None:
                    return  # the loop logs it
                if session.vm_id != journal.vm.id:
                    if record.kind in ELSEWHERE_KINDS:
                        await _elsewhere(journal, conn, record, session)
                    return  # the loop logs it
                watch_for(env).picked(env, session, kind=record.kind, ts=record.ts)
                await handler(journal, conn, await sealed.opened(conn, record, session))
        except (ValueError, CryptoError):
            self.taken.discard(record.seq)  # the loop skips it with its fact line
        except Exception as exc:
            self.taken.discard(record.seq)
            env.log(
                f"runner.journal lookahead_unhandled vm_id={journal.vm.id} kind={record.kind} seq={record.seq}"
                f" error={type(exc).__name__}"
            )

    # -- reading ahead -------------------------------------------------------------------------------------------

    async def read(self, client: Any) -> None:
        page = await client.journal(self.cursor, limit=PAGE_RECORDS, wait=JOURNAL_WAIT_MAX_S)
        if page.head < self.cursor:
            self.rewound()
            return
        for record in page.records:
            self.look(record)

    async def run(self, stopping: asyncio.Event) -> None:
        """Read ahead until `stopping` (or cancelled); a failure never ends the lane."""
        journal = self.journal
        while not stopping.is_set():
            try:
                async with await journal.env.client(journal.vm) as client:
                    while not stopping.is_set():
                        await self.read(client)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                journal.env.log(f"runner.journal lookahead_failed vm_id={journal.vm.id} error={type(exc).__name__}")
                await asyncio.sleep(BACKOFF_S)

    async def close(self) -> None:
        """End the hand-overs still running (the loop handles their records)."""
        for task in list(self.tasks):
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
