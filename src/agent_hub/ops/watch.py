"""What a job of the operations page knows of how its passes began, so a lost event is a defect somebody sees (KONZEPT
E-105, ADR-4753).

An event wakes the job after every change it can tell of; the timed pass renews the measurements and is the safety net.
What that pass alone finds changed no event told, and it is logged (`LOST`), as the relay of the webhooks does
(`agent_hub.webhooks.relay.run_job`): stored silently, a broken event path would only make the page slow, and nobody
would learn of it.

- The runner counts the wakes of a job (`agent_hub.jobs.wakes`); those the job asked for itself, for the end of a
  measurement (`asked`), are no event.
- What a timed pass found is judged when the next pass begins: a wake since then was on its way while the pass read, and
  nothing was lost. The wake names no item, so one of another change within that time counts the same: the log names no
  change that was told, and may miss one.
- Nothing is judged of the first pass of a process, of one an event woke, and of the one after such a pass that failed.
- What no event can tell is left out: the kinds a job only samples (`sampled`), a renewed measurement, also one after a
  row had ended (`agent_hub.ops.store.Written.moved`), and a state that says itself that data is missing or has ended
  (`PASSED`), which the clock alone brings.
- The job of the sources judges the results of a source and not its line (`Reported`).

The counts are those of this process. While two hub processes overlap in a rollout, a change whose event reached the
other one may be logged here when this one's timed pass stores it first."""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping
from typing import Any

from agent_hub.jobs import wakes
from agent_hub.ops.store import Written
from agent_hub.opssources.store import OUTDATED

LOG = logging.getLogger("agent_hub.ops")
LOST = "%s item=%s: its change was found by the timed pass, no event woke the job (a defect of the event path)"
PASSED = frozenset({"unknown", OUTDATED})
"""The states an item takes because time passed: no measurement holds any more, or the result of a source has ended."""


class Watch:
    """The passes of one job in this process (module docstring)."""

    def __init__(self, job: str, sampled: Collection[str] = ()) -> None:
        self.job = job
        self.sampled = frozenset(sampled)
        self.reset()

    def reset(self) -> None:
        """Begin anew, as a new process does."""
        self._own = 0
        self._seen = 0
        self._started = False
        self._owed = False
        self._timed = False
        self._late: tuple[str, ...] = ()

    def begin(self) -> None:
        """A pass begins: judge what the one before found, and note whether an event is behind this one."""
        told = self._told()
        for key in () if told else self._late:
            LOG.warning(LOST, self.job, key)
        self._timed = self._started and not told and not self._owed
        self._started, self._late = True, ()
        self._owed = not self._timed  # a pass that fails leaves its change to the next one

    def _told(self) -> bool:
        announced = wakes(self.job) - self._own
        told = announced != self._seen
        self._seen = announced
        return told

    def asked(self) -> None:
        """The job is about to ask for its own next pass: that wake is no event."""
        self._own += 1

    def ended(self, written: Written) -> None:
        """The pass stored what it found."""
        moved = (item for item in written.moved if item.kind not in self.sampled and item.state not in PASSED)
        self._found(tuple(item.key for item in moved))

    def _found(self, keys: tuple[str, ...]) -> None:
        self._owed = False
        if self._timed:
            self._late = keys


class Reported(Watch):
    """The passes of the job of the sources. A line shows the one result that decides its colour, so here every result
    of a source is judged by what was last reported of it: a changed one counts under the key of its source, also where
    another one decides, and one that ended and is reported again as it was does not. Only `outdated` comes with time
    here: the `unknown` of a probe is its result, stored with an event like any other."""

    def reset(self) -> None:
        super().reset()
        self._reports: dict[str, tuple[str, dict[str, Any]]] = {}

    def stored(self, sources: Collection[Mapping[str, Any]]) -> None:
        """The pass stored the lines of these live sources (`agent_hub.opssources.store.listed`)."""
        reports = {}
        for source in sources:
            key = f"{source['kind']}:{source['id']}"
            _name, before = self._reports.get(key, ("", {}))
            said = {
                result["kind"]: before.get(result["kind"])
                if result["state"] == OUTDATED
                else (result["state"], result["colour"])
                for result in source["items"]
            }
            reports[key] = (source["name"], said)
        keys = [*reports, *(key for key in self._reports if key not in reports)]
        self._found(tuple(key for key in keys if reports.get(key) != self._reports.get(key)))
        self._reports = reports
