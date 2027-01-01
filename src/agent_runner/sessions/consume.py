"""Journal loop of one VM (05-runner.md sections 1.1 task `guestlink`, 6.4 runner side; 03-api.md section 7.1
`GET /v1/journal`, `POST /v1/journal/ack`; 02-data-model.md section 4 `guest_cursor`; R-6.1).

`VmJournal(env, row, ...).run(stopping)` reads the guest journal of one VM with the long poll (`JournalReader`, at
most 25 s per call) from the stored `guest_cursor`. A page is handled in parts of at most `PART_RECORDS` records,
each part in **one** store transaction: every record goes to the handler of its kind (`registry.journal_handlers`,
`<area>/journal.py:HANDLERS`) in journal order, each in its own savepoint, and the cursor is stored with the last
sequence number of the part; only after the commit of the page's last part is the guest acknowledged. So everything a
record produced (transitions, events, audit items, usage) is stored locally before it goes to the network, a crash
before a commit re-reads from the cursor of the last committed part, and a crash after it re-reads nothing (exactly
once). Records of a kind without a handler only move the cursor. The outbox items of a part are written at the end
of its transaction (`sync.outbox.deferred`, HOT-40): the part never holds the outbox lock while its handlers run. What
a record changes in the daemon's memory can wait for the commit as well (`after_commit`).

A record whose body the guest sealed (ADR-776 section 4) is opened first (`sessions.sealed.opened`); one that does not
open is refused like an invalid one. A handler that refuses a record (`JournalRecordInvalid`, a
`ValueError`/`CryptoError` of the outbox checks) rolls back its savepoint and the outbox items it collected; the
record is skipped with a fact line. Any other error (store)
rolls the part back and ends the run (the caller restarts it from the stored cursor). A guest whose journal head fell
below the cursor (its journal was replaced) is read again from the start (`runner.journal rewound`); its records are
new records of the new journal.

The guest is not trusted by the host (00-overview.md section 3, B4): a record names a session only by a canonical
UUID of a session that runs on this VM, and a page must be strictly ascending in `seq` within the store's range, else
it is refused as a protocol error before anything is handled (the loop restarts from the stored cursor with backoff;
a guest can only stall its own VM's journal).

The calls a session waits for (`lookahead.FAST_KINDS`) do not wait for this loop (HOT-46): with `lookahead=True` (the
production wiring of `SessionService`) `run` starts the VM's priority lane (`sessions.lookahead.Lookahead`) beside the
loop, which reads ahead and hands them to their handlers at once; the loop tells it after each part which records it
committed (`passed`) and when the journal was replaced (`rewound`). Such a record that the lane did not hand over is
measured here for the alarm of slow calls (`readwatch`, pickup older than `readwatch.ALARM_S`).
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from psycopg import AsyncConnection

from agent_runner.crypto.errors import CryptoError
from agent_runner.guestlink import cursor
from agent_runner.guestlink.client import JournalRecord
from agent_runner.guestlink.errors import GuestProtocolError
from agent_runner.guestlink.reader import JournalReader, JournalRewound
from agent_runner.sessions import records, sealed
from agent_runner.sessions.env import SessionEnv
from agent_runner.sessions.extensions import StateObserver
from agent_runner.sessions.lookahead import FAST_KINDS, Lookahead
from agent_runner.sessions.readwatch import ALARM_S, age, watch_for
from agent_runner.sessions.records import LocalSession
from agent_runner.sync import outbox
from agent_runner.vm.records import VmRow

MAX_SEQ = 2**63 - 1
PART_RECORDS = 25
"""Records of a page per store transaction: every transaction holds the device's outbox lock until its commit, so a
smaller part lets the other writers in between (HOT-40)."""
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def check_page(page: Sequence[JournalRecord], after: int) -> None:
    """A page is strictly ascending, above the cursor and within the store's range (`guest_protocol` otherwise)."""
    previous = after
    for record in page:
        if not previous < record.seq <= MAX_SEQ:
            raise GuestProtocolError("journal")
        previous = record.seq


async def store_cursor(conn: AsyncConnection[Any], vm_id: str, seq: int) -> None:
    await conn.execute(
        "INSERT INTO runner.guest_cursor (vm_id, journal_seq) VALUES (%s, %s) ON CONFLICT (vm_id) DO UPDATE SET"
        " journal_seq = GREATEST(runner.guest_cursor.journal_seq, EXCLUDED.journal_seq)",
        (vm_id, seq),
    )


class VmJournal:
    """The journal consumer of one VM; handlers receive it as their first argument."""

    def __init__(
        self,
        env: SessionEnv,
        vm: VmRow,
        *,
        handlers: Mapping[str, Callable[..., Any]],
        observers: Sequence[StateObserver] = (),
        reached: Callable[[str, str], None] | None = None,
        lookahead: bool = False,
    ) -> None:
        self.env = env
        self.vm = vm
        self.handlers = dict(handlers)
        self.observers = list(observers)
        self._reached = reached
        self.lookahead = lookahead
        self.lane: Lookahead | None = None
        self.handled = 0
        self.skipped = 0
        self._acts: list[Callable[[], None]] = []

    def after_commit(self, act: Callable[[], None]) -> None:
        """`act` changes what the daemon keeps in memory of a record: it runs once the part's transaction is committed,
        in the order of the records, and never when that transaction or the record's savepoint is rolled back."""
        self._acts.append(act)

    def committed(self) -> None:
        """The transaction of the part is committed: run what its records left for it (`after_commit`)."""
        acts, self._acts = self._acts, []
        for act in acts:
            act()

    def reached(self, session_id: str, state: str) -> None:
        """A transition written from the journal (start measurements)."""
        if self._reached is not None:
            self._reached(session_id, state)

    async def session(self, conn: AsyncConnection[Any], record: JournalRecord) -> LocalSession | None:
        """The local session of the record when it runs on this VM, else None (with a fact line)."""
        sid = record.session_id
        session = None if sid is None or not _UUID_RE.fullmatch(sid) else await records.get(conn, sid)
        if session is None or session.vm_id != self.vm.id:
            self.env.log(f"runner.journal foreign_session vm_id={self.vm.id} kind={record.kind} seq={record.seq}")
            return None
        return session

    async def handle(self, page: Sequence[JournalRecord]) -> None:
        """Handle one page, `PART_RECORDS` records and their cursor per transaction (see the module docstring)."""
        for start in range(0, len(page), PART_RECORDS):
            await self._handle_part(page[start : start + PART_RECORDS])

    async def _picked(self, conn: AsyncConnection[Any], record: JournalRecord) -> None:
        """A call the lane did not hand over is taken now: the alarm when it waited too long (module docstring)."""
        if record.kind not in FAST_KINDS or (self.lane is not None and self.lane.took(record.seq)):
            return
        if age(record.ts, self.env.wall()) <= ALARM_S:
            return
        sid = record.session_id
        session = None if sid is None or not _UUID_RE.fullmatch(sid) else await records.get(conn, sid)
        if session is not None and session.vm_id == self.vm.id:
            watch_for(self.env).picked(self.env, session, kind=record.kind, ts=record.ts)

    async def _handle_part(self, part: Sequence[JournalRecord]) -> None:
        self._acts.clear()  # of a part whose transaction was rolled back
        async with self.env.transaction() as conn:
            for record in part:
                handler = self.handlers.get(record.kind)
                if handler is None:
                    continue
                await self._picked(conn, record)
                kept, acts = outbox.mark(conn), len(self._acts)
                try:
                    async with conn.transaction():
                        # a sealed body is opened first (ADR-776 section 4)
                        await handler(self, conn, await sealed.opened(conn, record))
                    self.handled += 1
                except (ValueError, CryptoError) as exc:
                    outbox.forget(conn, kept)  # the record's outbox items go with its savepoint
                    del self._acts[acts:]
                    self.skipped += 1
                    self.env.log(
                        f"runner.journal record_skipped vm_id={self.vm.id} kind={record.kind} seq={record.seq}"
                        f" error={type(exc).__name__}"
                    )
            await store_cursor(conn, self.vm.id, part[-1].seq)
        self.committed()
        if self.lane is not None:
            self.lane.passed(part[-1].seq)

    async def run(self, stopping: asyncio.Event) -> None:
        """Read, handle and acknowledge pages until `stopping` (guest errors propagate to the caller); with
        `lookahead`, the VM's priority lane runs beside (module docstring)."""
        after = await cursor.load_cursor(self.env.db, self.vm.id)
        if not self.lookahead:
            await self._run(after, stopping)
            return
        lane = self.lane = Lookahead(self, after)
        reading = asyncio.ensure_future(lane.run(stopping))
        try:
            await self._run(after, stopping)
        finally:
            reading.cancel()
            await asyncio.gather(reading, return_exceptions=True)
            await lane.close()
            self.lane = None

    async def _run(self, after: int, stopping: asyncio.Event) -> None:
        async with await self.env.client(self.vm) as client:
            reader = JournalReader(client, after=after)
            while not stopping.is_set():
                try:
                    page = await reader.poll()
                except JournalRewound:
                    self.env.log(f"runner.journal rewound vm_id={self.vm.id} cursor={reader.cursor}")
                    await cursor.delete_cursor(self.env.db, self.vm.id)
                    reader.cursor = 0
                    if self.lane is not None:
                        self.lane.rewound()
                    continue
                if not page:
                    continue
                check_page(page, reader.cursor)
                await self.handle(page)
                await reader.commit(page[-1].seq)
