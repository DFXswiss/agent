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
wait, because the session may start between the read of its state and that commit. A pass that fails leaves its tasks to
the next one, which follows soon.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub import redrepair
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job, wake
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


def tell(context: Any) -> int:
    """One pass of `redrepair.tell` (module docstring); the number of devices told. Without a noted task it asks the
    database nothing."""
    tasks = redrepair.freed()
    if not tasks:
        return 0
    try:
        with transaction(context.pool) as connection:
            devices, rests = repair_starts.answer(connection, tasks)
            devices.update(orders.takers(connection, tasks))
        effects = Effects()
        for device in sorted(devices):
            effects.hint(device, NOTICE_HINT, {})
        effects.flush()
        if rests:
            repair_starts.look()
        with transaction(context.pool) as connection:  # after the hints, which wait for nothing of it
            waited = orders.waited(connection, tasks)
    except Exception:
        redrepair.keep(tasks)
        raise
    if waited:
        redrepair.announce()
    return len(devices)


JOBS = (
    Job(redrepair.JOB, SWEEP_SECONDS, run_job, initial_delay_seconds=SWEEP_SECONDS, wakeable=True),
    Job(redrepair.TELL_JOB, SWEEP_SECONDS, tell, initial_delay_seconds=SWEEP_SECONDS, wakeable=True),
)
