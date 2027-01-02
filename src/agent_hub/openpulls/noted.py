"""What the job `openpulls.step` has to decide next (ADR-1517 section 12, rule E-105).

**Notes.** An event names the pull request or the task it changed, after its commit: a delivery or a review record
(`agent_hub.pulls.told.announce`, also the close and the merge), facts that were kept
(`agent_hub.automerge.hubfacts`), a stored next step that changed (`agent_hub.coordinator.nextstore`), what
holds the merge when it changed (`agent_hub.evaluation.hold`), the end of a turn or of an operation
(`agent_hub.openpulls.signals`). The notes are those of the coordinator's step
(`agent_hub.coordinator.noted.Noted`), in an instance of their own: one entry in memory, no statement and no wait for
whoever notes. The first note after a pass wakes the job `SETTLE_S` later, every further one joins that pass.

**Deadlines.** A decision that leaves a pull request alone for a known time says until when (`store.Step.due`): the rest
after a turn, a wait of the session, an hour after a wake. `DUE` keeps that time per pull request and wakes the job for
the earliest one (`Deadlines.arm`), so the next decision follows the time itself and no pass. It also keeps why a pull
request is due where that matters (`PARKED`, `RETRY`), and which ones waited for their facts as long as they may.

Both live in the hub process only. A restart loses them: the first round of `openpulls.sweep` decides every open pull
request and sets the deadlines again, and one whose facts are still to come waits for them as before
(`agent_hub.openpulls.jobs._park`). The round begins within seconds of the start and takes one page a pass, at most
`agent_hub.openpulls.jobs.SWEEP_LIMIT` (500) with those a lock left over, a pass every minute: where no lock holds a
decision back, the first pass decides up to 500 open pull requests and each further 500 take one pass more, so of 1,200
the last ones are decided about two minutes after the first. A lock makes it more passes: one it cuts short comes again
within seconds, and what it left over takes places of new ones. One that waits for its facts is decided with them. What
is dropped at the bound waits for the sweep as well.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable
from datetime import datetime, timedelta
from uuid import UUID

from agent_hub.coordinator.noted import NOTES_MAX, SETTLE_S, Key, Noted
from agent_hub.jobs import wake

JOB = "openpulls.step"
"""The job a note or a deadline wakes (`agent_hub.openpulls.jobs.step_noted`)."""
AGAIN = timedelta(seconds=1)
"""The soonest next decision of a pull request by its deadline: also of one whose task another writer held."""
PARKED = "parked"
"""The pull request waits for the facts of its newest change, whose build notes it; the sweep leaves it to the job."""
RETRY = "retry"
"""Only the decision of the guard is repeated: another writer held the task or the pull request."""
Deadline = tuple[datetime, str | None]
"""When a pull request is due, and why: `PARKED`, `RETRY` or None."""

NOTED = Noted()
"""The notes of the hub process."""


def note_pulls(keys: Iterable[Key]) -> None:
    """Something of these pull requests changed."""
    first = False
    for key in keys:  # every one is noted, also after the first that asks for the wake
        first = NOTED.pull(key) or first
    if first:
        wake(JOB, after=SETTLE_S)


def note_task(task_id: UUID) -> None:
    """A turn or an operation of the task ended: its open pull requests are due."""
    if NOTED.task(task_id):
        wake(JOB, after=SETTLE_S)


class Deadlines:
    """When each pull request is due without an event (module docstring)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._at: dict[Key, Deadline] = {}
        self._waited: set[Key] = set()
        """Those whose wait for their facts was used up and that no decision ended yet (`waited`)."""
        self._alarm: datetime | None = None
        """When the wake asked for comes, None without one."""

    def get(self, key: Key) -> Deadline | None:
        with self._lock:
            return self._at.get(key)

    def put(self, key: Key, at: datetime | None, now: datetime, why: str | None = None) -> None:
        """`key` is due at `at`, `AGAIN` after `now` at the soonest; None: it has no deadline any more. One `PARKED`
        already keeps its time, so changes in a row never hold its decision back for longer. Everything but a `RETRY`
        ends its wait for the facts (`waited`)."""
        with self._lock:
            self._put(key, at, now, why)

    def put_since(self, key: Key, seen: Deadline | None, at: datetime | None, now: datetime, why: str | None) -> None:
        """`put`, unless the deadline of `key` is no longer the one `seen` before the decision: whoever wrote it
        meanwhile knew something newer."""
        with self._lock:
            if self._at.get(key) == seen:
                self._put(key, at, now, why)

    def at_work(self, key: Key) -> None:
        """An event finds the task of `key` at work, so it has no deadline any more. Only a decision another writer held
        back (`RETRY`) keeps its time: the event does not repeat it, and the end of the turn may be long away."""
        with self._lock:
            held = self._at.get(key)
            if held is None or held[1] != RETRY:
                self._at.pop(key, None)
                self._waited.discard(key)

    def _put(self, key: Key, at: datetime | None, now: datetime, why: str | None) -> None:
        held = self._at.get(key)
        if why == PARKED and held is not None and held[1] == PARKED:
            return
        self._at.pop(key, None)
        if why != RETRY:
            self._waited.discard(key)
        if at is not None and len(self._at) < NOTES_MAX:
            self._at[key] = (max(at, now + AGAIN), why)

    def ripe(self, now: datetime, limit: int) -> dict[Key, str | None]:
        """At most `limit` of the pull requests whose time has come, the earliest first, each with why it was due. They
        are forgotten, except that one that was `PARKED` has waited for its facts as long as it may."""
        with self._lock:
            come = sorted((at, key) for key, (at, _why) in self._at.items() if at <= now)
            found = {key: self._at.pop(key)[1] for _at, key in come[:limit]}
            for key, why in found.items():
                if why == PARKED and len(self._waited) < NOTES_MAX:
                    self._waited.add(key)
        return found

    def waited(self, key: Key) -> bool:
        """The pull request waited for the facts of a change as long as it may, and no decision ended that yet: it is
        decided without them, also when a lock or a failed read holds the decision back and it changes again."""
        with self._lock:
            return key in self._waited

    def parked(self, key: Key) -> bool:
        """The pull request waits for its facts (`PARKED`)."""
        with self._lock:
            held = self._at.get(key)
            return held is not None and held[1] == PARKED

    def arm(self, now: datetime) -> None:
        """Wake the job at the earliest deadline, `SETTLE_S` from now at the soonest, unless the wake asked for before
        comes no later."""
        with self._lock:
            if self._alarm is not None and self._alarm <= now:
                self._alarm = None  # its wake has come
            first = min((at for at, _why in self._at.values()), default=None)
            if first is None or (self._alarm is not None and self._alarm <= first):
                return
            if wake(JOB, after=max(SETTLE_S, (first - now).total_seconds())):
                self._alarm = first

    def clear(self) -> None:
        with self._lock:
            self._at.clear()
            self._waited.clear()
            self._alarm = None


DUE = Deadlines()
"""The deadlines of the hub process."""
