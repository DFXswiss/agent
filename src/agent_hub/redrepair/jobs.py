"""The job `redrepair.sweep` (ADR-4983, point 2): decides on every open cause of a red branch and every open repair,
each in a transaction of its own (`store.step`).

The judge of the branches wakes it after each change of a cause (`agent_hub.redrepair.announce`), and so does what else
a repair waits for, each after its commit: the start of the session of an order (`tell`), the end of a re-run that
GitHub did not take (`agent_hub.workflowruns.jobs`), a step or the end of a measuring run
(`agent_hub.redrepair.signals`) and a new owner of the tasks (`agent_hub.redrepair.routes`). Every `SWEEP_SECONDS` it
looks again, because an attempt fails and a pause ends by time alone. A cause that only this look found - it has no
repair yet, or it ended and its repair did not - is a defect of the event's path (E-105): it is logged when no
announcement of this very cause follows within `QUEUED`. The first pass after a start logs nothing, since the
announcements before it were lost with the process.

A step waits for a lock only for a moment, also for the audit lock: one left over is rolled back whole and comes first
in a pass that follows soon (`agent_hub.jobs.turns`). What goes to a device or a page goes after the commit.

An order can come before its session takes one: the session still starts, or it works. The job `redrepair.tell` runs
when a session becomes able to (`agent_hub.redrepair.signals`) and tells the device of each such task a message waits
for, also the order of a task started to repair a row of a list (`agent_hub.tasks.repair_starts`, ADR-5456); where such
a task rests, it wakes the job that starts the next one. Where the repair names the wait for that start as its reason
although it is over, it wakes the sweep, which takes the reason back. It looks once more after the commit that names the
wait, because the session may start between the read of its state and that commit.

A read of that job that fails stops no other task (`Tells`): newly noted tasks are read first and never together with
those of a failed read. These stay one batch, which is halved when it is tried again, so the healthy ones get through
and the failing one is alone in the end. After each of `PAUSES` a batch is tried once more; then one error says how
many tasks were given up, and the sweep and the device's own question remain for them.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub import redrepair
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job, next_pass, wake
from agent_hub.jobs.turns import REFUSED, Turns, bound
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.pulls import frames
from agent_hub.redrepair import orders, store
from agent_hub.redrepair.case import Hub
from agent_hub.sessions.effects import Effects
from agent_hub.tasks import repair_starts

LOG = logging.getLogger("agent_hub.redrepair")
SWEEP_SECONDS = 60.0
QUEUED = timedelta(seconds=10)
"""How long an announcement may follow the commit it announces before a find counts as missed."""
BUSY_AGAIN_S = 5.0
"""The pause before the job tries a cause again whose repository or task another writer held."""
LEFT: Turns[tuple[UUID, UUID]] = Turns(redrepair.JOB)
"""The causes, each with its repository, that another transaction's lock left over."""
PAUSES = tuple(timedelta(seconds=seconds) for seconds in (5, 10, 20, 40, 60))
"""How long after each failed try `redrepair.tell` reads a batch again; one that fails after the last is given up. None
is longer than the interval of the job, which bounds `next_pass`."""
BATCHES_MAX = 4
"""The most failed batches one pass of `redrepair.tell` tries again; the next pass follows at once for the others."""


class Passes:
    """The passes of the hub process, with what they found first."""

    def __init__(self) -> None:
        self.seen: set[UUID] | None = None
        """The causes the pass before found unanswered; None before the first pass."""
        self.finds: dict[UUID, datetime] = {}
        self.announced: set[UUID] = set()
        """The announced causes no pass has read yet: one that fails before it read them leaves them to the next."""

    def run(self, context: Any) -> dict[str, int]:
        """One pass (module docstring); the number of steps of each kind."""
        now = context.clock()
        self.announced |= redrepair.taken()
        with transaction(context.pool) as connection:
            due = store.due(connection)
        self._report({cause for cause, _repo, new in due if new}, now)
        counted: dict[str, int] = {}
        orgs: set[UUID] = set()
        with LEFT.round() as pass_:
            for cause, repo in pass_.turns([(cause, repo) for cause, repo, _new in due]):
                with pass_.step((cause, repo)) as wait_ms:
                    step = _decide(context, cause, repo, now, wait_ms)
                    if step is None or step.kind == store.LEFT:
                        continue
                    counted[step.kind] = counted.get(step.kind, 0) + 1
                    if step.org is not None and step.kind != store.BUSY:
                        orgs.add(step.org)
        if store.BUSY in counted:  # another writer held the repository or the task for a moment
            wake(redrepair.JOB, after=BUSY_AGAIN_S)
        if orgs:
            frames.send(sorted(orgs, key=str))
        if counted:
            LOG.info("redrepair.sweep %s", " ".join(f"{kind}={count}" for kind, count in sorted(counted.items())))
        return counted

    def _report(self, new: set[UUID], now: datetime) -> None:
        """Log each cause an earlier pass found first and nothing announced within `QUEUED`, and keep those this pass
        finds; one an earlier pass left over is no find. The announcement of another cause says nothing about it."""
        announced, self.announced = self.announced, set()
        for cause, at in list(self.finds.items()):
            if now - at > QUEUED:
                LOG.warning("redrepair.sweep cause=%s found by the sweep, no event announced it", cause)
            elif cause not in announced:
                continue
            del self.finds[cause]
        if self.seen is not None:
            self.finds.update(dict.fromkeys(new - self.seen - announced, now))
        self.seen = new


def _decide(context: Any, cause: UUID, repo: UUID, now: datetime, wait_ms: int) -> store.Step | None:
    """The step of one cause in its own transaction, with what goes out after its commit; None for one that failed,
    which is logged and never stops the others. A lock held longer than `wait_ms` is raised (`LEFT`)."""
    config, effects = context.config, Effects()
    hub = Hub(config.features, config.model_catalog, config.platform_root_key, config.device_online_seconds, effects)
    try:
        with transaction(context.pool) as connection:
            bound(connection, wait_ms)
            step = store.step(connection, cause, repo, now, hub)
    except REFUSED:
        raise
    except Exception:
        LOG.exception("redrepair.sweep cause=%s failed", cause)
        return None
    if step.device is not None:
        effects.hint(step.device, NOTICE_HINT, {})
    effects.flush()
    if step.waits is not None:  # the session may have started after the step read it and before the commit
        redrepair.free(step.waits)
    return step


PASSES = Passes()


def run_job(context: Any) -> dict[str, int]:
    return PASSES.run(context)


@dataclass(eq=False)
class Batch:
    """Tasks `redrepair.tell` reads together. `told`: their devices know already, so only the repairs that name the wait
    are left to read; `tries`: how often it was tried again without getting on; `due`: when it is tried next."""

    tasks: list[UUID]
    due: datetime
    told: bool = False
    tries: int = 0

    def parts(self) -> list[Batch]:
        """What a further try reads: the two halves, or the one task."""
        half = len(self.tasks) // 2
        return [replace(self, tasks=part) for part in (self.tasks[:half], self.tasks[half:]) if part]


class Tells:
    """The passes of `redrepair.tell` in the hub process, with the batches whose read failed. The job runs one pass at a
    time, so nothing here needs a lock."""

    def __init__(self) -> None:
        self.kept: list[Batch] = []
        self.lost = 0
        """The tasks given up that no error has named yet."""
        self.failure: Exception | None = None
        """What the last failed read of the running pass raised."""

    def run(self, context: Any) -> int:
        """One pass (module docstring); the number of devices told. Without a noted or due task it asks the database
        nothing. Tasks noted while it runs do not wait for the batches it still tries."""
        now = context.clock()
        told = 0
        again: set[UUID] = set()
        for _turn in range(BATCHES_MAX):
            told += self._fresh(context, now)
            due = [batch for batch in self.kept if batch.due <= now]
            if not due:
                break
            batch = min(due, key=lambda one: one.due)
            self.kept.remove(batch)
            self._retry(context, batch, now, again)
        self._end(now)
        return told + len(again)

    def _fresh(self, context: Any, now: datetime) -> int:
        """Read the newly noted tasks; the number of devices told. Those a kept batch holds as well are read behind the
        others and apart from them, because one of them may be the task that fails: what gets through leaves its batch,
        else the batch stays as it is."""
        noted = set(redrepair.freed())
        known = noted.intersection(task for batch in self.kept for task in batch.tasks)
        devices: set[UUID] = set()
        if new := noted - known:
            batch = Batch(sorted(new), now)
            if not self._read(context, batch, devices):
                self._keep(batch, now)
        if known and self._read(context, Batch(sorted(known), now), devices):
            for batch in self.kept:
                batch.tasks = [task for task in batch.tasks if task not in known]
            self.kept = [batch for batch in self.kept if batch.tasks]
        return len(devices)

    def _retry(self, context: Any, batch: Batch, now: datetime, devices: set[UUID]) -> None:
        """Try a kept batch again in halves. While only one of them fails, that one is halved at once, so one failing
        task among thousands is alone after this one try. Where both fail, the cause may be the database itself: each
        stays a batch of its own with one try less."""
        while True:
            failed = [part for part in batch.parts() if not self._read(context, part, devices)]
            if len(failed) != 1 or len(failed[0].tasks) == 1:
                break
            batch = failed[0]
        for part in failed:
            part.tries += 1
            self._keep(part, now)

    def _read(self, context: Any, batch: Batch, devices: set[UUID]) -> bool:
        """Tell the devices of the batch and add them to `devices`, those already told, and then wake the sweep when a
        repair names a wait that is over. Each part has a transaction of its own, so the hints wait for nothing of the
        second one, and a batch whose second part failed is told once. Whether both were read."""
        try:
            if not batch.told:
                with transaction(context.pool) as connection:
                    found, rests = repair_starts.answer(connection, batch.tasks)
                    found.update(orders.takers(connection, batch.tasks))
                effects = Effects()
                for device in sorted(found - devices):
                    effects.hint(device, NOTICE_HINT, {})
                effects.flush()
                devices.update(found)
                batch.told = True
                if rests:
                    repair_starts.look()
            with transaction(context.pool) as connection:
                waited = orders.waited(connection, batch.tasks)
        except Exception as error:
            self.failure = error
            return False
        if waited:
            redrepair.announce()
        return True

    def _keep(self, batch: Batch, now: datetime) -> None:
        """Keep a batch whose read failed for its next try, at most `NOTES_MAX` tasks in all, or give it up."""
        if batch.tries == len(PAUSES):
            self.lost += len(batch.tasks)
            return
        room = redrepair.NOTES_MAX - sum(len(one.tasks) for one in self.kept)
        self.lost += len(batch.tasks[room:])
        batch.tasks = batch.tasks[:room]
        batch.due = now + PAUSES[batch.tries]
        if batch.tasks:
            self.kept.append(batch)

    def _end(self, now: datetime) -> None:
        """Log what failed in this pass, and ask for the next one when a batch is due. The loop of the job has one wait,
        so one retry is pending at most, however often a task is noted meanwhile. The given up tasks are named once no
        further batch is due now, so those that failed together are one error."""
        due = min((batch.due for batch in self.kept), default=None)
        if self.failure is not None:
            kept = sum(len(batch.tasks) for batch in self.kept)
            LOG.warning("redrepair.tell a read failed, tasks=%d are tried again", kept, exc_info=self.failure)
            self.failure = None
        if self.lost and (due is None or due > now):
            LOG.error("redrepair.tell tasks=%d given up after failed reads, left to the sweep and devices", self.lost)
            self.lost = 0
        if due is not None:
            next_pass(redrepair.TELL_JOB, (due - now).total_seconds())


TELLS = Tells()


def tell(context: Any) -> int:
    return TELLS.run(context)


JOBS = (
    Job(redrepair.JOB, SWEEP_SECONDS, run_job, initial_delay_seconds=SWEEP_SECONDS, wakeable=True),
    Job(redrepair.TELL_JOB, SWEEP_SECONDS, tell, initial_delay_seconds=SWEEP_SECONDS, wakeable=True),
)
