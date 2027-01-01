"""What a job of the operations page knows of how its passes began, so a lost event is a defect somebody sees (KONZEPT
E-105, ADR-4753).

An event wakes the job after every change it can tell of; the timed pass renews the measurements and is the safety net.
What that pass alone finds changed no event told, and it is logged (`LOST`), as the relay of the webhooks does
(`agent_hub.webhooks.relay.run_job`): stored silently, a broken event path would only make the page slow, and nobody
would learn of it.

- Only what `agent_hub.ops.told` noted is an event; a wake the job asked for itself, for the end of a measurement, is
  none.
- What a timed pass found is written to the log at once (`FOUND`), so a restart loses no trace of it. It is a defect
  (`LOST`) unless an event about the same item came within `SETTLES` after that: that one was on its way while the pass
  read. The time the event came decides, however late the pass is that judges it.
- An event is about the items its sender named, so one of another item changes nothing. Only an event that names none
  counts for every item: that of a release and that of an evaluation of the alert rules.
- Nothing is judged of the first pass of a process, of one an event woke, and of the one after such a pass that failed.
- What no event can tell is left out: the kinds a job only samples (`sampled`), a renewed measurement, also one after a
  row had ended (`agent_hub.ops.store.Written.moved`), a state that says itself that data is missing or has ended
  (`PASSED`), which the clock alone brings, and what follows from no event of the item itself (`Written.untold`). An
  item that is gone is never left out for its last state: nothing leaves by the clock.

The events are those of this process. While two hub processes overlap in a rollout, a change whose event reached the
other one may be logged here when this one's timed pass stores it first."""

from __future__ import annotations

import logging
from collections.abc import Collection

from agent_hub.ops import told
from agent_hub.ops.store import Item, Written

LOG = logging.getLogger("agent_hub.ops")
FOUND = "%s item=%s: its change was found by the timed pass"
LOST = "%s item=%s: its change was found by the timed pass, no event told it (a defect of the event path)"
PASSED = frozenset({"unknown", "outdated"})
"""The states an item takes because time passed: no measurement holds any more, or the result of a source has ended."""
SETTLES = 5.0
"""How many seconds the event of a change may follow the pass that found it. It is sent right after its commit."""


def _names(item: Item) -> frozenset[str]:
    """What an event that is about `item` may name; the line of an alert also follows the device it names."""
    labels = item.value.get("labels")
    device = labels.get("device") if isinstance(labels, dict) else None
    named = (told.ANYTHING, item.kind, item.ref, device)
    return frozenset(name for name in named if isinstance(name, str))


class Watch:
    """The passes of one job in this process (module docstring)."""

    def __init__(self, job: str, sampled: Collection[str] = ()) -> None:
        self.job = job
        self.sampled = frozenset(sampled)
        self.reset()

    def reset(self) -> None:
        """Begin anew, as a new process does."""
        told.take(self.job)
        self._started = False
        self._owed = False
        self._timed = False
        self._late: dict[str, tuple[frozenset[str], float]] = {}

    def begin(self) -> None:
        """A pass begins: judge what the ones before found, and note whether an event is behind this one."""
        events, now = told.take(self.job), told.clock()
        for key, (names, found) in list(self._late.items()):
            if any(events[name] < found + SETTLES for name in names & events.keys()):
                del self._late[key]
            elif now >= found + SETTLES:
                del self._late[key]
                LOG.warning(LOST, self.job, key)
        self._timed = self._started and not events and not self._owed
        self._started = True
        self._owed = not self._timed  # a pass that fails leaves its change to the next one

    def ended(self, written: Written) -> None:
        """The pass stored what it found."""
        self._owed = False
        if not self._timed:
            return
        now = told.clock()
        for item in written.moved:
            passed = item.state in PASSED and item.key not in written.gone
            if passed or item.kind in self.sampled or item.key in written.untold:
                continue
            LOG.info(FOUND, self.job, item.key)
            self._late.setdefault(item.key, (_names(item), now))
