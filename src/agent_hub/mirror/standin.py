"""The hub runs the lane jobs itself while there is no mirror process (ADR-4716 section 3).

The app runs its jobs as `HubJobs` (`agent_hub.app`): the job runner without the jobs of `agent_hub.mirror.LANE_JOBS`,
and one `StandIn` with them beside it.
The `StandIn` has a thread per job (`agent_hub.mirror.lane`) and connections of its own (`POOL_MAX`), so in the hub as
well no other job and no request can fill them; only the interpreter is shared, which the mirror process ends.
Which process runs a job is decided by `agent_hub.mirror.duty`, and nothing is configured for it: the hub runs them
until a mirror process is ready, and again when it is gone.

From the start on the pull reader reconciles nothing itself (`agent_hub.pulls.reader.set_apart`): the lane's
`pulls.reconcile` does, here or in the mirror process.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Sequence
from typing import Any

from agent_hub.db.pool import HubPool, open_pool
from agent_hub.jobs import Job, JobRunner
from agent_hub.jobs.runner import STOP_GRACE_SECONDS
from agent_hub.mirror import LANE_JOBS, duty
from agent_hub.mirror.duty import Duty
from agent_hub.mirror.lane import Lane
from agent_hub.mirror.link import Link
from agent_hub.pulls import reader, reconciler

POOL_MAX = len(LANE_JOBS) + 3
"""The connections of the lanes: one per job, one that owns the read of the pull request the reconciliation reads now
(`agent_hub.pulls.reader.Reader._owned`), one that holds the locks of the reconciliations under way
(`agent_hub.pulls.underway`), and one for the messages a job sends to the other process while it holds its own; the
duty's own messages go over its connection."""
OPEN_SECONDS = 30.0
STOP_SECONDS = 10.0
"""How long the hub's stop waits for the running passes, as for those of the job runner."""


def apart(jobs: Sequence[Job]) -> tuple[list[Job], list[Job]]:
    """The jobs of the job runner and those of the lanes."""
    return [job for job in jobs if job.name not in LANE_JOBS], [job for job in jobs if job.name in LANE_JOBS]


def lane_pool(config: Any, name: str) -> HubPool:
    """The connections of the lanes, opened as they are needed."""
    pool = open_pool(config.database, min_size=1, max_size=POOL_MAX, timeout=OPEN_SECONDS, name=name)
    assert isinstance(pool, HubPool)
    return pool


class StandIn:
    """The lanes of the hub process (module docstring)."""

    def __init__(self, context: Any, jobs: Sequence[Job], *, pool: HubPool | None = None) -> None:
        self.pool = lane_pool(context.config, "agent-hub-lane") if pool is None else pool
        own = dataclasses.replace(context, pool=self.pool)
        self.link = Link(own, duty.HUB)
        self.duty = Duty(
            duty.HUB,
            [Lane(job, own) for job in jobs],
            context.config.database.connect_kwargs(),
            on_message=self.link.take,
            on_connected=self.link.connected,
            on_tick=self.link.tick,
        )
        self._shared = context.pool

    def start(self) -> None:
        """Take the duties from now on; the events the lane jobs store leave over the hub's live bus."""
        if isinstance(self._shared, HubPool):
            self.pool.carry(self._shared.carrier)
        reader.set_apart(True)
        self.link.listen()
        self.duty.start()

    def stop(self) -> None:
        """End the lanes and give the duties back, at the hub's stop."""
        self.duty.stop(STOP_SECONDS)
        self.link.unlisten()
        reader.set_apart(False)
        reconciler.reset()
        self.pool.close()


class HubJobs(JobRunner):
    """The jobs of the hub process: the job runner's, and with `lanes` those of `LANE_JOBS` in a `StandIn`, which starts
    first, so the pull reader's first pass leaves the reconciliation to its lane, and ends beside the runner."""

    def __init__(self, jobs: Sequence[Job], context: Any, *, lanes: bool) -> None:
        shared, self._apart = apart(jobs)
        super().__init__(shared, context)
        self._hub = context
        self._lanes = lanes and bool(self._apart)
        self.stand_in: StandIn | None = None

    async def prepare(self) -> None:
        await super().prepare()
        if self._lanes:
            self.stand_in = await asyncio.to_thread(StandIn, self._hub, self._apart)

    async def discard(self) -> None:
        """After a failed start: close the connections `prepare` opened."""
        if self.stand_in is not None:
            await asyncio.to_thread(self.stand_in.pool.close)

    def start(self) -> None:
        if self.stand_in is not None:
            self.stand_in.start()
        super().start()

    async def stop(self, grace_seconds: float = STOP_GRACE_SECONDS) -> None:
        if self.stand_in is None:
            await super().stop(grace_seconds)
            return
        await asyncio.gather(super().stop(grace_seconds), asyncio.to_thread(self.stand_in.stop))
