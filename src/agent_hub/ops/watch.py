"""What a job of the operations page knows of how its passes began, so a lost event is a defect somebody sees (KONZEPT
E-105, ADR-4753).

An event wakes the job after every change it can tell of; the timed pass renews the measurements and is the safety net.
What a pass finds changed and no event told is logged (`LOST`), as the relay of the webhooks does
(`agent_hub.webhooks.relay.run_job`): stored silently, a broken event path would only make the page slow, and nobody
would learn of it.

- Only what `agent_hub.ops.told` noted is an event; a wake the job asked for itself, for the end of a measurement, is
  none.
- An event is about the items its sender named, so one of another item changes nothing, also where it woke the pass
  itself. Only an event that names none counts for every item: that of a release and that of an evaluation of the alert
  rules. The events of a pass that failed count for the next one.
- What a pass found without an event is written to the log at once (`FOUND`), so a restart loses no trace of it. It is a
  defect (`LOST`) unless an event about the same item came within `SETTLES` after that: that one was on its way while
  the pass read. The time the event came decides, however late the pass is that judges it.
- Nothing is judged of the first pass of a process: nobody knows what it missed.
- What no event can tell is left out: the kinds a job only samples (`sampled`) and what the clock alone did
  (`_clock_alone`). That compares what the pass read with what was known last, not with the stored row, which says
  less: a report that came with an end, or while the clock is set back, is a change like any other. An item that is
  gone is always judged: nothing leaves by the clock.

08-monitoring.md section 8.5 holds the table of the cases. The events and the passes are those of this process. While
two hub processes overlap in a rollout, a change whose event reached the other one may be logged here when this one
stores it first."""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from typing import Any

from agent_hub.ops import told
from agent_hub.ops.store import NUMBER, UNKNOWN, Item, Written, holds
from agent_hub.opssources.store import OUTDATED
from agent_hub.platform.fleet_state import OFFLINE

LOG = logging.getLogger("agent_hub.ops")
FOUND = "%s item=%s: a pass found a change no event had told"
LOST = "%s item=%s: a pass found a change and no event told it (a defect of the event path)"
SETTLES = 5.0
"""How many seconds the event of a change may follow the pass that found it. It is sent right after its commit."""


def _names(item: Item) -> frozenset[str]:
    """What an event that is about `item` may name; the line of an alert also follows the device it names."""
    labels = item.value.get("labels")
    device = labels.get("device") if isinstance(labels, dict) else None
    named = (told.ANYTHING, item.kind, item.ref, device)
    return frozenset(name for name in named if isinstance(name, str))


def _late_heartbeats(before: Item, item: Item) -> bool:
    """Whether a device became offline, or is no longer, while one connection lasted: its heartbeats are late, and the
    clock says so before the connection ends with its event (`agent_hub.stream.presence.expire`). A late heartbeat then
    takes it back without one. The connection was there already when the device was read offline."""
    if item.connected_at is None or (before.state == OFFLINE) == (item.state == OFFLINE):
        return False
    return item.state == OFFLINE or (before.measured_at is not None and item.connected_at <= before.measured_at)


def _said(item: Item, *, late: bool) -> object:
    """What events tell of an item: all of it but its number among those of its name, for which the other one has the
    event, and while late heartbeats made it offline or took that back (`late`), but that alone."""
    said: dict[str, Any] = {field: found for field, found in item.value.items() if field != NUMBER}
    if late:
        said.pop("last_seen_at", None)
        said["reasons"] = [reason for reason in said.get("reasons", ()) if reason != OFFLINE]
        return said  # the state follows from the reasons
    return item.state, said


def _reported(before: Item, item: Item) -> bool:
    """Whether a report changed a result behind the line of a source. One that ended did that by the clock, and so did
    one that counts again with the same measurement, after a clock that was ahead."""
    for kind, (state, measured_at) in item.results.items():
        was = before.results.get(kind)
        again = was is not None and was[0] == OUTDATED and was[1] == measured_at
        if state != OUTDATED and not again and (was is None or was[0] != state):
            return True
    return False


def _passed(item: Item, now: datetime) -> bool:
    """Whether an item says only that nothing is known of it: no measurement holds `now`, or none was ever made."""
    return not item.results and item.state == UNKNOWN and not holds(item.measured_at, item.stale_at, now)


def _clock_alone(before: Item | None, item: Item, now: datetime) -> bool:
    """Whether nothing but the passing of time lies between what was known of an item last (`before`) and `item`, which
    this pass read: nothing an event tells of is another."""
    if _passed(item, now):
        return True
    if before is None or (before.ref, before.name) != (item.ref, item.name):
        return False
    if item.results:
        return not _reported(before, item)
    late = _late_heartbeats(before, item)
    return _said(before, late=late) == _said(item, late=late)


class Watch:
    """The passes of one job in this process (module docstring)."""

    def __init__(self, job: str, sampled: Collection[str] = ()) -> None:
        self.job = job
        self.sampled = frozenset(sampled)
        self.reset()

    def reset(self) -> None:
        """Begin anew, as a new process does."""
        told.take(self.job)
        self._events: set[str] = set()
        self._known: Mapping[str, Item] | None = None
        self._late: dict[str, tuple[frozenset[str], float]] = {}

    def begin(self) -> None:
        """A pass begins: judge what the ones before found, and take the events that are behind this one."""
        events, now = told.take(self.job)
        for key, (names, found) in list(self._late.items()):
            if any(events[name] < found + SETTLES for name in names & events.keys()):
                del self._late[key]
            elif now >= found + SETTLES:
                del self._late[key]
                LOG.warning(LOST, self.job, key)
        self._events |= events.keys()

    def ended(self, found: Sequence[Item], written: Written, now: datetime) -> None:
        """The pass read `found` and stored it at `now`."""
        events, self._events = self._events, set()
        before, known = self._known, {item.key: item for item in found}
        if before is not None:  # an item nothing is known of now is compared with what was known of it last
            known |= {key: before[key] for key, item in known.items() if key in before and _passed(item, now)}
        self._known = known
        if before is None:
            return
        at = told.clock()
        for item in written.moved:
            if item.kind in self.sampled or _names(item) & events:
                continue
            if item.key not in written.gone and _clock_alone(before.get(item.key), item, now):
                continue
            LOG.info(FOUND, self.job, item.key)
            self._late.setdefault(item.key, (_names(item), at))
