"""HOT-46: a session's read never waits for the journal of its VM.

The rig of the HOT-40 load test (`test_load.prepared`: the daemon's pools, 30 working sessions, the real pipeline and
`Subagents` controller), but the reads go the real way of production: the guest journals them as `platform.query`
between the output records of the VM's sessions, and the journal loop (`VmJournal.run`, every registered handler and
observer) reads them from the guest. At the start the guest holds a backlog of `BACKLOG` records - output of the 30
sessions with `READS` reads spread over it, as on 2026-12-01 when the runner was minutes behind the journals - and
nine more journals of the HOT-40 load and the outbox push run beside it.

Counted is how many records of the backlog the loop had acknowledged at the guest when each read was answered. Without
the priority lane a read waits until the loop has handled every record before it, so the last read is answered behind
nearly the whole backlog (at least 80 % of it); with the lane (`lookahead=True`, the production wiring) every read is
answered before half of the backlog, while the loop still handles the same backlog. The waits are printed and judged by
nothing (ADR-3753). On a work VM with 4 cores (HOT-46): without the lane up to 13.0 s (median 10.7 s, backlog 13.0 s),
with it up to 1.05 s (median 0.15 s).
"""

from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass, field
from typing import Any

from agent_runner import registry
from agent_runner.contexts.session_state import OBSERVERS as CONTEXT_OBSERVERS
from agent_runner.crypto.ids import uuid7
from agent_runner.guestlink.client import JournalRecord
from agent_runner.prompts import session_state as prompt_state
from agent_runner.sessions.consume import VmJournal
from agent_runner.subagents.controller import install

from ..prompts.kit import run
from ..reconcile.rig import Env, Rig
from .test_load import AT, JOURNALS, Load, LoadGuest, prepared

BACKLOG = 2000
READS = 20


@dataclass
class TimedGuest(LoadGuest):
    """Notes when each pending call was answered, and up to which record the journal was acknowledged then."""

    answered_at: dict[str, float] = field(default_factory=dict)
    acked_at: dict[str, int] = field(default_factory=dict)

    async def answer_pending(self, pending_id: str, answer: Any) -> None:
        self.answered_at.setdefault(pending_id, time.monotonic())
        self.acked_at.setdefault(pending_id, self.acked)
        await super().answer_pending(pending_id, answer)


def backlog(rng: random.Random, sids: list[str], start: int) -> tuple[list[JournalRecord], list[str]]:
    """`BACKLOG` records after `start`: output of the sessions, `READS` reads spread evenly over it."""
    records: list[JournalRecord] = []
    reads: list[str] = []
    every = BACKLOG // READS
    for offset in range(1, BACKLOG + 1):
        sid = rng.choice(sids)
        seq = start + offset
        if offset % every == 0:
            pending = uuid7()
            reads.append(pending)
            body: dict[str, Any] = {
                "pending_id": pending,
                "tool": "get_operation",
                "arguments": {"operation_id": uuid7()},
            }
            records.append(JournalRecord(seq, AT, sid, "platform.query", body))
        else:
            body = {"role": "assistant", "text": "y" * rng.randint(100, 4000)}
            records.append(JournalRecord(seq, AT, sid, "session.output", body))
    return records, reads


async def measured(
    load: Load, guest: TimedGuest, *, lookahead: bool, seed: int
) -> tuple[list[int], list[float], float]:
    """Run the VM's journal loop over a fresh backlog; how many of its records were acknowledged at the answer of every
    read, the wait of every read and the time of the whole backlog."""
    vm = await load.pk.vm()
    async with load.pool.connection() as conn:
        await conn.execute("DELETE FROM runner.guest_cursor WHERE vm_id = %s", (vm.id,))
    start = guest.records[-1].seq if guest.records else 0
    records, reads = backlog(random.Random(seed), load.sids, start)
    guest.records = records  # the loop and the lane start at 0 (cursor deleted) and see only the new backlog
    observers = [*prompt_state.OBSERVERS, *CONTEXT_OBSERVERS]
    journal = VmJournal(
        load.pk.kit.session_env, vm, handlers=registry.journal_handlers(), observers=observers, lookahead=lookahead
    )
    stopping = asyncio.Event()
    began = time.monotonic()
    loop = asyncio.ensure_future(journal.run(stopping))
    others = [load.guarded("journal", load.journal(i)) for i in range(1, JOURNALS)]
    pusher = asyncio.ensure_future(load.guarded("push", load.push()))
    await asyncio.gather(*others)
    while guest.acked < records[-1].seq or not all(pending in guest.answered_at for pending in reads):
        await asyncio.sleep(0.02)
    done = time.monotonic() - began
    stopping.set()
    load.stop.set()
    await asyncio.gather(loop, pusher)
    load.stop.clear()
    behind = [guest.acked_at[pending] - start for pending in reads]
    return behind, [guest.answered_at[pending] - began for pending in reads], done


def test_reads_are_answered_while_the_journal_loop_works_through_a_backlog(rig: Rig) -> None:
    async def body(env: Env) -> None:
        guest = TimedGuest()
        load, _hub = await prepared(env, rig.dsn, guest=guest)
        install(env.context, load.controller)
        ordered_behind, ordered, ordered_backlog = await measured(load, guest, lookahead=False, seed=1)
        lane_behind, lane, lane_backlog = await measured(load, guest, lookahead=True, seed=2)
        print(
            f"\nHOT-46 reads behind {BACKLOG} journal records: without the lane max {max(ordered):.2f} s"
            f" median {sorted(ordered)[READS // 2]:.2f} s (backlog {ordered_backlog:.2f} s); with the lane max"
            f" {max(lane):.2f} s median {sorted(lane)[READS // 2]:.2f} s (backlog {lane_backlog:.2f} s)"
        )
        assert load.errors == {}
        # the case of 2026-12-01: without the lane the last read waits for (nearly) the whole backlog
        assert max(ordered_behind) >= 0.8 * BACKLOG, ordered_behind
        # with it no read waits for the backlog
        assert max(lane_behind) < 0.5 * BACKLOG, lane_behind
        assert not [line for line in load.pk.lines if "query_unanswered" in line or "lookahead_" in line]
        answered = [pending for pending, _ in guest.answers()]
        assert len(answered) == len(set(answered)) == 2 * READS  # every read answered once

    run(rig, body)
