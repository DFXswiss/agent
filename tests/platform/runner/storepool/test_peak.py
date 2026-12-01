"""HOT-42 load test: the peak of 1 December - a dozen starts and resumes within minutes, plus five reviews.

Release 40 restarted the runner; within twenty minutes twelve tasks were started or continued, two at a time 75 s
apart, and five reviews 20 s apart. The runner log showed 103 `PoolTimeout`s (subagent reads, resumes, operations,
model refresh, inbox, work VM calls) and four failed VM starts ("hostagent did not start up in 5s", "host agent process
has exited: signal: killed"); tasks failed and one lost its work VM.

This test replays that peak in compressed time (`SCALE`: 75 s become 7.5 s) on the runner's own code and a real store:

- the daemon's pools as `open_store` opens them after a restart, with the device's own waiting time for a connection
  divided by `SCALE`;
- the store of a device that boots VMs: every commit waits for its log flush (`commit_delay`, `COMMIT_DELAY_US`, as a
  `F_FULLFSYNC` flush does while many VM disks are written) - with the outbox lock held, as every transaction with
  outbox items holds it until its commit;
- six new sessions (`Starter.start`), six resumes of suspended sessions (`Resumer.resume`) and five reviews (child
  starts), each placed on a VM whose Lima start is modelled (`LimaModel`): the host agent of a starting instance comes
  up later the more instances start at the same time, and Lima fails the start when it took longer than its fixed
  deadline (5 s, divided by `SCALE`), with Lima's own message;
- once up, every session does what a starting agent does: its reads (`get_operation` through the real `Subagents`
  controller, answered and audited) and its journal pages through the real journal handlers.

On the runner before HOT-42 the starts and resumes all run at once: several `limactl start` overlap, the host agent
of one of them comes up after Lima's deadline and its session fails `vm_start_failed` (red). The test also fails on
any `PoolTimeout` and any read that was not answered; in this replay the store kept up on the old runner too, so the
store part guards the changes of HOT-42 (queue, waiting time, read lane) against a regression rather than showing
the old failure.
"""

from __future__ import annotations

import asyncio
import io
import json
import random
import subprocess
import threading
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from psycopg_pool import PoolTimeout

from agent_runner import registry
from agent_runner.contexts.session_state import OBSERVERS as CONTEXT_OBSERVERS
from agent_runner.crypto.ids import uuid7
from agent_runner.guestlink.client import JournalRecord
from agent_runner.operations.pipeline import Pipeline
from agent_runner.operations.pipeline import install as install_pipeline
from agent_runner.prompts import session_state as prompt_state
from agent_runner.prompts.resume import Resumer
from agent_runner.queries.tools.get_operation import get_operation
from agent_runner.sessions import records
from agent_runner.sessions.consume import VmJournal
from agent_runner.sessions.service import SessionService
from agent_runner.sessions.start import Starter
from agent_runner.store.pool import open_store, reader, stats, store_size
from agent_runner.subagents.controller import Subagents
from agent_runner.vm import records as vm_records
from agent_runner.vm.lima import Lima

from ..operations.kit import OpsHub
from ..prompts.kit import PKit, run, setup
from ..reconcile.rig import Env, Rig
from ..sessions.kit import desired, session_id
from .test_load import LoadGuest

SCALE = 10.0
"""Real seconds of the peak per second of the test."""
PAIRS = 6
"""Twelve tasks, two at a time: one new session and one resume per pair."""
PAIR_GAP_S = 75.0 / SCALE
REVIEWS = 5
REVIEW_GAP_S = 20.0 / SCALE
TASKS = 21
"""Daemon tasks of a platform device (the default pool size is one per task plus the sessions' share)."""
COMMIT_DELAY_US = 20_000
"""The log flush of a commit while the device writes VM disks (`commit_delay`, with any other transaction open)."""
LIMA_DEADLINE_S = 5.0 / SCALE
"""Lima's fixed wait for the PID file of a starting host agent."""
AGENT_UP_S = 0.15
"""Host agent start time of a single start on an idle device (scaled)."""
AGENT_UP_PER_START_S = 0.15
"""What every other instance in `limactl start` at the same time adds (CPU and disk of the device)."""
BOOT_S = 4.0
"""The rest of `limactl start` after the host agent is up, until the guest answers: 40 s on a busy device."""
READS = 4
"""Reads of a starting agent (context, task messages, whiteboard, operations), forwarded at once (the most a session
may have running, `subagents.controller.MAX_READS_PER_SESSION`)."""
PAGES = 2
PAGE_RECORDS = 60
AT = "2026-12-01T11:25:00.000Z"
PREFIX = "wp-test-"


class LimaModel:
    """`limactl` of a device under load (module docstring): `list`, `start`, `stop`; thread-safe (Lima's calls run in
    worker threads)."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.starting = 0
        self.failed: list[str] = []
        self.started = 0

    def __call__(self, argv: Sequence[str], _timeout: float) -> subprocess.CompletedProcess[str]:
        if argv[0] == "list":
            name = argv[-1]
            item = {"name": name, "status": "Stopped", "dir": f"/lima/{name}", "cpus": 4, "memory": 0, "disk": 0}
            return subprocess.CompletedProcess(list(argv), 0, json.dumps(item) + "\n", "")
        if argv[0] != "start":
            return subprocess.CompletedProcess(list(argv), 0, "", "")
        with self.lock:
            self.starting += 1
            up = AGENT_UP_S + AGENT_UP_PER_START_S * (self.starting - 1)
        try:
            if up > LIMA_DEADLINE_S:
                time.sleep(LIMA_DEADLINE_S)
                with self.lock:
                    self.failed.append(argv[-1])
                message = 'level=fatal msg="hostagent (\\"/lima/ha.pid\\") did not start up in 5s"'
                return subprocess.CompletedProcess(list(argv), 1, "", message + "\n")
            time.sleep(up + BOOT_S)
            with self.lock:
                self.started += 1
            return subprocess.CompletedProcess(list(argv), 0, "", "")
        finally:
            with self.lock:
                self.starting -= 1


@dataclass
class Peak:
    pk: PKit
    lima: Lima
    model: LimaModel
    controller: Subagents
    errors: Counter[str] = field(default_factory=Counter)
    outcomes: dict[str, str] = field(default_factory=dict)
    answered: int = 0

    async def guarded(self, name: str, work: Any) -> None:
        try:
            await work
        except PoolTimeout:
            self.errors[f"{name}:PoolTimeout"] += 1

    async def vm_start(self) -> None:
        """The Lima start of the session's VM (`limactl start` in a worker thread, as the VM manager runs it)."""
        await asyncio.to_thread(self.lima.start, f"{PREFIX}arp-{random.getrandbits(32):08x}")

    async def start(self, n: int, **overrides: Any) -> None:
        sid = session_id(n)
        starter = Starter(self.pk.kit.session_env)
        report = await starter.start(desired(n, **overrides))
        self.outcomes[sid] = "started" if report.started else f"failed:{report.reason}"
        if report.started:
            await self.working(sid)

    async def resume(self, sid: str) -> None:
        resumer = Resumer(self.pk.kit.session_env)
        outcome = await resumer.resume(await self.pk.session(sid))
        while outcome == "retry":  # the deliverer tries a resume again after its backoff
            await asyncio.sleep(0.2)
            outcome = await resumer.resume(await self.pk.session(sid))
        self.outcomes[sid] = outcome
        if outcome == "resumed":
            await self.working(sid)

    async def working(self, sid: str) -> None:
        """What a starting agent does: its reads, answered and audited, and its journal pages."""
        async with self.pk.env.pool.connection() as conn:
            session = await records.get(conn, sid)
        assert session is not None
        assert session.vm_id is not None
        vm = await vm_records.get(self.pk.env.pool, session.vm_id)
        assert vm is not None
        consumer = VmJournal(
            self.pk.kit.session_env,
            vm,
            handlers=registry.journal_handlers(),
            observers=[*prompt_state.OBSERVERS, *CONTEXT_OBSERVERS],
        )
        # the guest forwards the reads of a starting agent as they come, several at once (`spawn_query`)
        reads = [
            self.controller.spawn_query(vm, session, uuid7(), "get_operation", {"operation_id": uuid7()})
            for _ in range(READS)
        ]
        for page in range(PAGES):
            base = int(sid[-6:]) * 10_000 + page * PAGE_RECORDS
            body = {"role": "assistant", "text": "y" * 2000}
            await consumer.handle(
                [JournalRecord(base + k, AT, sid, "session.output", body) for k in range(1, PAGE_RECORDS + 1)]
            )
        for task in reads:
            assert task is not None
            await task
            self.answered += 1


async def prepared(env: Env, dsn: str) -> Peak:
    """The daemon's pools as after a restart, on a store with slow commits; the sessions to resume."""
    await env.context.pool.close()
    slow = f"{dsn} options='-c commit_delay={COMMIT_DELAY_US} -c commit_siblings=1'"
    pool = await open_store(slow, store_size(None, TASKS), log=io.StringIO())
    pool.timeout = pool.timeout / SCALE
    reader(pool).timeout = reader(pool).timeout / SCALE
    env.context.pool = pool
    pk = await setup(env, guest=LoadGuest())
    OpsHub(env).install()
    pipeline = Pipeline(
        pk.kit.session_env,
        client=env.sync.client,
        sealer=env.sync.pusher.sealer,
        executors={},
        sleep=asyncio.sleep,
        random=lambda: 0.5,
    )
    install_pipeline(env.context, pipeline)
    for n in range(1, PAIRS + 1):
        await pk.add_session(100 + n, state="suspended")
    model = LimaModel()
    peak = Peak(
        pk=pk,
        lima=Lima(model, prefix=PREFIX),
        model=model,
        controller=Subagents(
            pk.kit.session_env,
            SessionService(pk.kit.session_env, sleep=asyncio.sleep),
            tools={"get_operation": get_operation},
            sleep=asyncio.sleep,
        ),
    )
    ensure = pk.kit.vms.ensure_vm

    async def ensure_vm(*args: Any, **kwargs: Any) -> Any:
        await peak.vm_start()
        return await ensure(*args, **kwargs)

    pk.kit.vms.ensure_vm = ensure_vm  # type: ignore[method-assign]
    return peak


def test_a_peak_of_starts_and_resumes_is_queued_and_worked_off(rig: Rig) -> None:
    async def body(env: Env) -> None:
        peak = await prepared(env, rig.dsn)
        work: list[asyncio.Future[None]] = []

        async def pairs() -> None:
            for pair in range(PAIRS):
                work.append(asyncio.ensure_future(peak.guarded("start", peak.start(1 + pair))))
                work.append(asyncio.ensure_future(peak.guarded("resume", peak.resume(session_id(101 + pair)))))
                await asyncio.sleep(PAIR_GAP_S)

        async def reviews() -> None:
            for n in range(REVIEWS):
                review = peak.start(50 + n, depth=1, parent_session_id=session_id(101 + n))
                work.append(asyncio.ensure_future(peak.guarded("review", review)))
                await asyncio.sleep(REVIEW_GAP_S)

        await asyncio.gather(pairs(), reviews())
        await asyncio.gather(*work)
        failed = {sid: outcome for sid, outcome in peak.outcomes.items() if outcome not in ("started", "resumed")}
        lines = peak.pk.lines
        unanswered = [line for line in lines if "query_unanswered" in line or "query_failed" in line]
        timeouts = {found.name: found.timeouts for found in stats(peak.pk.env.pool)}
        seen = {
            "pool_timeouts": dict(peak.errors),
            "pool_timeout_counters": timeouts,
            "failed": failed,
            "lima_failed": len(peak.model.failed),
            "unanswered": len(unanswered),
        }
        assert peak.errors == Counter(), seen
        assert failed == {}, seen
        assert len(peak.outcomes) == 2 * PAIRS + REVIEWS, seen
        assert peak.answered == (2 * PAIRS + REVIEWS) * READS, seen
        assert unanswered == [], (seen, unanswered[:3])
        assert all(count == 0 for count in timeouts.values()), seen
        transitions = await peak.pk.kit.transitions()
        assert not [state for state, _ in transitions if state == "failed"]

    run(rig, body)
