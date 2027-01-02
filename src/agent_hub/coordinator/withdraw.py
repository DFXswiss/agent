"""The way back when the hub stops leading the pull requests of a workgroup (ADR-1417, addendum "The way back").

The job `coordinator.withdraw` switches the working mode `coordinator` off for every task the hub itself enrolled (way
`hub`, `agent_hub.coordinator.enrol`) in a workgroup whose setting is not on (`hubleads`), open or closed. A mode a
person chose - in the web, with the agent tool, by a sentence, by default or passed on - stays on, whatever the setting
says. The reason is `hub_leads_off`, which `enrol` takes for no person's no: once the setting is on again the task is
enrolled again. The hub is the actor of the audit row `task.mode_off`, and the task's devices are told as for every
other change of a mode (`modes.choice.announce`).

With the mode off

- no device gets a job of the task any more, also one ordered and not delivered yet (`agent_hub.notices.coordinator`
  lists only tasks with the mode on); the driver state stays with the row (E-66) and nobody acts on it. One audit row
  `task.mode_driver` per kept pull request says so (`store.end_rows`), so the figures count its job neither as lost
  nor as doubled;
- the guard of ADR-1517 answers for the task's pull requests. Each task whose mode went off is noted for the job
  `coordinator.step` after its commit (`noted`), which tells a session at rest that it leads them itself now, and one at
  work once its turn ended (`agent_hub.openpulls.store`, "Left by the hub").

`PUT /v1/workgroups/{wg}/hub-leads` signals the job after its commit (`signal`, `agent_hub.coordinator.routes`), so no
request waits for the tasks. The pass every `INTERVAL_SECONDS` is the safety net: for a wake a restart of the hub lost,
and for a task `enrol` took in the moment the setting went off. What such a pass ends without a signal of the task's
workgroup is logged as a loss of the event path (`LOST_METRIC`), except what the first pass after a start of the hub
ends and what a signalled pass had to leave, since another transaction held it or its switch failed. A signal of another
workgroup announces nothing of it. The signal follows the commit, so a pass between the two ends what its signal has not
announced yet: no pass calls its own end a loss. It keeps a doubt of each end (`State.doubted`), which only a signal of
the workgroup within `SIGNAL_SECONDS` clears, and the first pass after that time logs the loss. Two limits: the doubts
are in the memory of this process, so a stop of the hub before that pass drops a real loss unlogged; and a setting
switched off again within `SIGNAL_SECONDS` of the doubt clears it like the signal it waits for.

A pass that fails on a later page judges what it ended before. It did not see the tasks of the pages after it, so the
signals and the tasks left before keep counting for them (`_judge`).

A pass decides each task once, read in pages of `PAGE`, each in a transaction of its own that takes the global audit
lock, the task's row and the mode's row, in this order, and reads the setting again under them (ADR-1191 section 3). It
waits only for the audit lock, as the first one and at most
`agent_hub.audit.chain.BRIEF_WAIT_MS`, since a try would find it held again and again on a busy hub. The two rows are
only tried: a decision of the coordinator (`store.step`) holds the mode's row and waits for the audit lock at its end,
so a wait for that row under the audit lock would be a deadlock. A task is tried again after `RETRY_SECONDS` when
another transaction holds one of the three; one whose switch fails is logged with its ID and left for the next pass.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import dataclass, field
from threading import Lock
from time import monotonic
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditHeld, brief_audit_lock
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job, wake
from agent_hub.modes import choice
from agent_hub.modes import store as modes
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, try_lock_task

from . import hubleads, noted, store

LOG = logging.getLogger("agent_hub.coordinator")
JOB = "coordinator.withdraw"
LOST_METRIC = "coordinator_withdraw_lost"
INTERVAL_SECONDS = 60.0
RETRY_SECONDS = 0.2
"""When a held task is tried again: with the waits of `coordinator.step` (`noted.SETTLE_S`) well below one second."""
SIGNAL_SECONDS = 1.0
"""How long the signal of a commit a pass has read may still come: the route sends it right after that commit."""
PAGE = 100
_ENROLLED = (
    "SELECT tm.task_id, t.wg_id FROM hub.task_mode tm JOIN hub.task t ON t.id = tm.task_id WHERE tm.mode = %(mode)s"
    f" AND tm.state = 'on' AND tm.way = %(way)s AND NOT {hubleads.on('t.wg_id')}"
)
"""The tasks the hub enrolled whose workgroup it does not lead, each with that workgroup (module docstring)."""
_PAGE = _ENROLLED + " AND tm.task_id > %(after)s ORDER BY tm.task_id LIMIT %(limit)s"
_ONE = _ENROLLED + " AND tm.task_id = %(task)s FOR UPDATE OF tm NOWAIT"
"""One of them with the mode's row held, never waited for (module docstring): `modes.switch_off` locks it again."""
_OF = {"mode": store.MODE, "way": modes.HUB_WAY}


@dataclass(frozen=True)
class Doubt:
    """One end of a task's mode that no signal had announced when its pass was over (module docstring)."""

    task_id: UUID
    wg_id: UUID
    since: float
    """When that pass was over, on the monotonic clock: a step of the wall clock neither clears nor delays a doubt."""

    def over(self, now: float) -> bool:
        """Its signal can come no more."""
        return now - self.since >= SIGNAL_SECONDS


@dataclass
class State:
    """What the passes of this process know of the signals, to tell a loss of the event path (module docstring)."""

    count: int = 0
    """The signals so far, of every workgroup."""
    signals: dict[UUID, int] = field(default_factory=dict)
    """The number of each workgroup's newest signal, kept only until a pass that began after it read every page."""
    seen: int = -1
    """The signals before the newest pass that read every page began: a workgroup with a later one brought what a pass
    ends of its tasks. Before the first such pass of the process every workgroup counts as signalled, for the signals a
    restart lost."""
    left: frozenset[UUID] = frozenset()
    """The tasks a signalled pass had to leave: whichever pass ends them, their event was not lost."""
    doubted: list[Doubt] = field(default_factory=list)
    """Every end that waits for its signal or for the pass that logs it, also two of one task."""
    lock: Lock = field(default_factory=Lock)
    """Held while `signals` or `doubted` is changed or read: a request signals while a pass runs."""

    def announced(self, task_id: UUID, wg_id: UUID) -> bool:
        """An event brought what the pass found of the task, by a signal of its workgroup (`lock` is held)."""
        return self.signals.get(wg_id, 0) > self.seen or task_id in self.left


STATE = State()


def signal(wg_id: UUID) -> None:
    """Begin the next pass at once, after the commit that switched the setting of the workgroup off. It clears the
    doubts it may be the signal of; an older one stays a loss (module docstring)."""
    with STATE.lock:
        STATE.count += 1
        STATE.signals[wg_id] = STATE.count
        now = monotonic()
        STATE.doubted = [doubt for doubt in STATE.doubted if doubt.wg_id != wg_id or doubt.over(now)]
    wake(JOB)


def _switch_off(context: Any, task_id: UUID, effects: Effects) -> bool:
    """The mode off for one task, in a transaction of its own (module docstring); whether it changed."""
    with transaction(context.pool) as connection:
        brief_audit_lock(connection)
        task = try_lock_task(connection, task_id)  # the audit lock is held already
        if task is None or connection.execute(_ONE, {**_OF, "task": task_id}).fetchone() is None:
            return False  # the setting is on again, or the mode is off already
        modes.switch_off(connection, task, store.MODE, actor=HUB, now=context.clock(), reason=modes.HUB_LEADS_OFF)
        choice.announce(connection, effects, task)
        return True


def _pages(context: Any) -> Iterator[tuple[UUID, UUID]]:
    """The tasks of the pass, each with its workgroup, page by page (`_PAGE`)."""
    after = store.FIRST
    while True:
        with transaction(context.pool) as connection:
            rows = connection.execute(_PAGE, {**_OF, "after": after, "limit": PAGE}).fetchall()
        yield from ((cast(UUID, row[0]), cast(UUID, row[1])) for row in rows)
        if len(rows) < PAGE:
            return
        after = cast(UUID, rows[-1][0])


@dataclass
class Pass:
    """What one pass did, each task with its workgroup."""

    begun: int
    """The number of signals before it began."""
    ended: dict[UUID, UUID] = field(default_factory=dict)
    left: dict[UUID, UUID] = field(default_factory=dict)
    """The tasks it had to leave: another transaction held them, or their switch failed."""
    held: bool = False
    """Another transaction held one of them."""
    whole: bool = False
    """It read every page."""


def run(context: Any) -> int:
    """One pass (module docstring); the number of tasks whose mode it switched off."""
    found = Pass(STATE.count)
    try:
        _each(context, found)
        found.whole = True
    finally:  # what the pass ended is committed, whatever a later page met
        if found.ended:
            LOG.info("coordinator.withdraw switched_off=%d", len(found.ended))
        _judge(found)
    if found.held:
        wake(JOB, after=RETRY_SECONDS)  # no signal: `STATE.left` knows what the pass left
    return len(found.ended)


def _each(context: Any, found: Pass) -> None:
    """Switch the mode off for every task of the pass and note in `found` what became of it."""
    for task_id, wg_id in _pages(context):
        effects = Effects()
        try:
            switched = _switch_off(context, task_id, effects)
        except (AuditHeld, psycopg.errors.LockNotAvailable):  # another transaction holds one of the three locks
            found.held = True
            found.left[task_id] = wg_id
            continue
        except Exception:  # one task's failure is logged with its ID and never stops the others
            LOG.exception("coordinator.withdraw task=%s failed", task_id)
            found.left[task_id] = wg_id
            continue
        if switched:
            found.ended[task_id] = wg_id
        effects.flush()
        if switched:
            noted.note_task(task_id)  # the guard answers for its pull requests from now on


def _judge(found: Pass) -> None:
    """Log the doubts of earlier passes whose signal can come no more as losses of the event path, then doubt what this
    pass ended without a signal of the task's workgroup (module docstring). For the next pass it keeps what this
    one had to leave of what a signal announced, and the signals from its begin on. The signals are compared at the end
    of the pass: one that came meanwhile follows a commit the pass may have read. A pass that did not read every page
    uses up no signal and forgets no task left before, since it may not have seen what they announced."""
    with STATE.lock:
        now = monotonic()
        lost = [doubt.task_id for doubt in STATE.doubted if doubt.over(now)]
        STATE.doubted = [doubt for doubt in STATE.doubted if not doubt.over(now)]
        unannounced = [item for item in found.ended.items() if not STATE.announced(*item)]
        STATE.doubted += [Doubt(task_id, wg_id, now) for task_id, wg_id in unannounced]
        left = frozenset(task_id for task_id, wg_id in found.left.items() if STATE.announced(task_id, wg_id))
        if found.whole:
            STATE.left = left
            STATE.seen = found.begun  # a signal that came while the pass ran counts for the next one too
            STATE.signals = {wg_id: number for wg_id, number in STATE.signals.items() if number > found.begun}
        else:
            STATE.left = (STATE.left | left).difference(found.ended)
    if lost:
        LOG.warning(
            "metric %s tasks=%s: a timed pass switched off what no signal announced, the event path lost it",
            LOST_METRIC,
            ",".join(str(task_id) for task_id in lost),
        )


JOBS = (Job(JOB, INTERVAL_SECONDS, run, wakeable=True),)
"""The job of this module, which `agent_hub.coordinator.jobs` registers."""
