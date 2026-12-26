"""HOT-40 load test: 30 working sessions on the daemon's store pools without `PoolTimeout`.

Everything below the drivers is the runner's own code on a real store: the journal pages of ten VMs through every
journal handler and the state observers (session events, transitions, operation requests, checkpoint marks), the
operations pipeline, the checkpoints of all 30 sessions with export, sealing, upload and commit, the outbox push to
the rig's hub, and the sessions' reads (`get_operation` through the real `Subagents` controller: the read, its
`read.session.get_operation` audit and the answer to the guest, timed together).

Before HOT-40 every outbox writer waited for the outbox lock with a pooled connection, so under this load almost every
connection of the eight waited there (measured: 6.8 of 8 on average) and the rest of the daemon waited for a
connection - with the pool timeout of this test (3 s) that is `PoolTimeout`. The test fails on any `PoolTimeout`, on a
read that waits longer than `READ_MAX_S`, and on a transaction that runs anything but its outbox write while it holds
the outbox lock (`UNDER_LOCK`; the server's `pg_locks` and `pg_stat_activity`, sampled).

What a holder runs, not how long it holds: the time also counts the holder waiting for the daemon's event loop for its
next round trip, which the whole process shares. Measured on 2026-12-08 on 4 CPUs: at most 0.17 s, but 0.9 to 1.2 s
under the coverage tracing of CI, with the holder `idle in transaction` (`ClientRead`) after its own statements and the
loop busy with the in-process hub double's checks of a pushed page of 500 items (1.0 to 1.7 s per push request).
"""

from __future__ import annotations

import asyncio
import io
import os
import random
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

import psycopg
import pytest
from psycopg_pool import PoolTimeout

from agent_runner import registry
from agent_runner.contexts import store
from agent_runner.contexts.checkpoint import Checkpointer
from agent_runner.contexts.session_state import OBSERVERS as CONTEXT_OBSERVERS
from agent_runner.crypto.ids import uuid7
from agent_runner.guestlink.client import JournalRecord
from agent_runner.operations.pipeline import Pipeline
from agent_runner.operations.pipeline import install as install_pipeline
from agent_runner.prompts import session_state as prompt_state
from agent_runner.queries.tools.get_operation import get_operation
from agent_runner.sessions import records
from agent_runner.sessions.consume import VmJournal
from agent_runner.sessions.service import SessionService
from agent_runner.store.pool import open_store, reader, stats, store_size
from agent_runner.subagents.controller import Subagents
from agent_runner.sync.outbox import LOCK_ID

from ..contexts.kit import ContextGuest, HubContexts, archive
from ..operations.kit import OpGuest, OpsHub
from ..prompts.kit import run, setup
from ..reconcile.rig import Env, Rig
from ..sessions.kit import ORG, TASK, WG

SESSIONS = 30
JOURNALS = 10
PAGES = 2
PAGE_RECORDS = 200
ARCHIVE_BYTES = 2 * 1024 * 1024 + 4096
READS = 4
TASKS = 21
"""Daemon tasks of a platform device (the default size is one per task plus the sessions' share)."""
POOL_TIMEOUT_S = 3.0
READ_MAX_S = 2.0
"""The longest a session's read may take. Below the pool timeout, so a read that waits for a pooled connection until
`PoolTimeout` (the failure before HOT-40) still exceeds it; above the scheduling delays of a loaded test machine (one
read of 120 took 1.42 s and 1.56 s with 12 xdist workers beside the suite's servers, the next ones below 0.1 s)."""
UNDER_LOCK = (
    "SELECT pg_advisory_xact_lock(",
    "SELECT GREATEST(COALESCE(MAX(origin_seq), 0),",
    "WITH written AS (INSERT INTO runner.outbox ",
    "COMMIT",
)
"""The statements a transaction runs while it holds the outbox lock: the lock and the next number (one pipeline), the
insert with the notification, the commit (`outbox.write`, `deferred`)."""
AT = "2026-11-21T12:00:02.000Z"


@dataclass
class LoadGuest(ContextGuest, OpGuest):
    """Exports archives and takes the answers of operations."""


def page_of(rng: random.Random, sids: list[str], seq: int, ops: list[str]) -> list[JournalRecord]:
    """A full journal page: session output and tool records, state changes and operation requests."""
    page: list[JournalRecord] = []
    for offset in range(1, PAGE_RECORDS + 1):
        sid = rng.choice(sids)
        roll = rng.random()
        if roll < 0.03:
            body: dict[str, Any] = {"state": rng.choice(["idle", "working"]), "at": AT}
            page.append(JournalRecord(seq + offset, AT, sid, "session.state", body))
        elif roll < 0.05:
            op_id = uuid7()
            ops.append(op_id)
            body = {
                "pending_id": uuid7(),
                "operation_id": op_id,
                "type": "task.set_title",
                "params": {"title": "x"},
                "requested_at": AT,
                "local_check": "passed",
            }
            page.append(JournalRecord(seq + offset, AT, sid, "operation.request", body))
        else:
            body = {"role": "assistant", "text": "y" * rng.randint(100, 4000)}
            page.append(JournalRecord(seq + offset, AT, sid, "session.output", body))
    return page


async def lock_holds(dsn: str, stop: asyncio.Event, found: dict[tuple[int, Any], set[str]]) -> None:
    """What each transaction runs while it holds the outbox lock: `(pid, transaction start)` -> the statements it was
    seen running or having run last (`pg_stat_activity.query`), sampled every 20 ms."""
    held = "SELECT l.pid FROM pg_locks l WHERE l.locktype = 'advisory' AND l.granted AND l.objid = %s"
    async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as watch:
        while not stop.is_set():
            # the holders first, then their statements only while they still hold the lock in a transaction that had
            # begun when they were seen holding it: one join can pair a holder with a statement of its transaction from
            # before the grant (the journal part's `consume.store_cursor`), and a holder that let go and took the lock
            # again in a new transaction started after `seen`
            cur = await watch.execute(f"SELECT clock_timestamp(), array_agg(l.pid) FROM ({held}) l", (LOCK_ID,))
            seen, pids = await cur.fetchone() or (None, None)
            if pids:
                cur = await watch.execute(
                    "SELECT a.pid, a.xact_start, a.query FROM pg_stat_activity a WHERE a.pid = ANY(%s)"
                    f" AND a.xact_start <= %s AND EXISTS ({held} AND l.pid = a.pid)",
                    (pids, seen, LOCK_ID),
                )
                for pid, start, query in await cur.fetchall():
                    found.setdefault((pid, start), set()).add(query)
            await asyncio.sleep(0.02)


@dataclass
class Load:
    """The drivers of the load; every one records a `PoolTimeout` before it raises it."""

    env: Env
    pool: Any
    pk: Any
    contexts: Any
    pipeline: Pipeline
    controller: Subagents
    sids: list[str]
    errors: Counter[str] = field(default_factory=Counter)
    ops: list[str] = field(default_factory=list)
    reads: list[float] = field(default_factory=list)
    stop: asyncio.Event = field(default_factory=asyncio.Event)

    async def guarded(self, name: str, work: Any) -> None:
        try:
            await work
        except PoolTimeout:
            self.errors[f"{name}:PoolTimeout"] += 1
            raise

    async def journal(self, index: int) -> None:
        """Full pages of one VM through every journal handler and the state observers."""
        observers = [*prompt_state.OBSERVERS, *CONTEXT_OBSERVERS]
        handlers = registry.journal_handlers()
        consumer = VmJournal(self.pk.kit.session_env, await self.pk.vm(), handlers=handlers, observers=observers)
        rng = random.Random(index)
        for number in range(PAGES):
            seq = (index * PAGES + number) * PAGE_RECORDS
            await consumer.handle(page_of(rng, self.sids[index::JOURNALS], seq, self.ops))

    async def checkpoints(self) -> None:
        """A checkpoint of every session: export, seal, upload, commit."""
        checkpointer = Checkpointer(self.contexts)
        async with self.pool.connection() as conn:
            for sid in self.sids:
                await store.mark_due(conn, session_id=sid, task_id=TASK, org_id=ORG, wg_id=WG, at=self.contexts.now())
        while await checkpointer.round():
            await checkpointer.upload_round()
        while await checkpointer.upload_round():
            pass

    async def operations(self) -> None:
        for _ in range(JOURNALS * PAGES):
            while self.ops:
                await self.pipeline.process(self.ops.pop(0))
            await asyncio.sleep(0.05)

    async def session_reads(self, n: int) -> None:
        """`get_operation` of one session through the real controller, timed from the forwarded read to the guest's
        answer: the read, its `read.session.get_operation` audit and the answer (`Subagents._query`)."""
        vm = await self.pk.vm()
        async with self.pool.connection() as conn:
            session = await records.get(conn, self.sids[n])
        assert session is not None
        for _ in range(READS):
            target = self.ops[-1] if self.ops else uuid7()
            started = time.monotonic()
            task = self.controller.spawn_query(vm, session, uuid7(), "get_operation", {"operation_id": target})
            assert task is not None
            await task
            self.reads.append(time.monotonic() - started)
            await asyncio.sleep(0.2)

    async def push(self) -> None:
        while not self.stop.is_set():
            await self.env.sync.pusher.drain()
            await asyncio.sleep(0.2)


async def prepared(env: Env, dsn: str, guest: LoadGuest | None = None) -> tuple[Load, HubContexts]:
    """The daemon's pools (default size, short pool timeout), 30 working sessions and their exports."""
    await env.context.pool.close()
    pool = await open_store(dsn, store_size(None, TASKS), log=io.StringIO())
    pool.timeout = POOL_TIMEOUT_S
    reader(pool).timeout = POOL_TIMEOUT_S
    env.context.pool = pool
    guest = guest or LoadGuest()
    pk = await setup(env, guest=guest)
    hub = HubContexts(env.hub).install()
    OpsHub(env).install()
    sids = [await pk.add_session(n, state="working") for n in range(1, SESSIONS + 1)]
    async with pool.connection() as conn:
        await conn.execute("UPDATE runner.session SET turn_actor = credential_owner, turn_open = true")
    for sid in sids:  # incompressible, `ARCHIVE_BYTES` each: a workspace, which the runner leaves out of its checkpoint
        guest.archives[sid] = archive(work={"blob.bin": os.urandom(ARCHIVE_BYTES)}, session_id=sid)
    pipeline = Pipeline(
        pk.kit.session_env,
        client=env.sync.client,
        sealer=env.sync.pusher.sealer,
        executors={},
        sleep=asyncio.sleep,
        random=lambda: 0.5,
    )
    install_pipeline(env.context, pipeline)
    controller = Subagents(
        pk.kit.session_env,
        SessionService(pk.kit.session_env, sleep=asyncio.sleep),
        tools={"get_operation": get_operation},
        sleep=asyncio.sleep,
    )
    return Load(env, pool, pk, env.context.context_env, pipeline, controller, sids), hub


@pytest.mark.timing  # it bounds the wait of a read (READ_MAX_S), which the coverage tracing of CI slows (docstring)
def test_thirty_sessions_with_checkpoints_run_without_pool_timeout(rig: Rig) -> None:
    async def body(env: Env) -> None:
        load, hub = await prepared(env, rig.dsn)
        holds: dict[tuple[int, Any], set[str]] = {}
        watcher = asyncio.ensure_future(lock_holds(rig.dsn, load.stop, holds))
        pusher = asyncio.ensure_future(load.guarded("push", load.push()))
        work = [load.guarded("journal", load.journal(i)) for i in range(JOURNALS)]
        work += [load.guarded("checkpoint", load.checkpoints()), load.guarded("operations", load.operations())]
        work += [load.guarded("read", load.session_reads(n)) for n in range(SESSIONS)]
        try:
            await asyncio.gather(*work)
        finally:
            load.stop.set()
            await asyncio.gather(watcher, pusher)
        assert load.errors == Counter()
        assert max(load.reads) < READ_MAX_S, sorted(load.reads)[-5:]
        assert len(load.reads) == SESSIONS * READS
        assert not [line for line in load.pk.lines if "query_unanswered" in line or "query_audit_failed" in line]
        assert holds  # the sampling saw the lock held
        assert {query for queries in holds.values() for query in queries if not query.startswith(UNDER_LOCK)} == set()
        assert {found["manifest"]["session"] for found in hub.committed.values()} == set(load.sids)
        assert all(found.timeouts == 0 for found in stats(load.pool))

    run(rig, body)
