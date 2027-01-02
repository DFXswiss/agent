"""ADR-1191: the device pulls an `events` hint wakes, before and after the hub hints only consumed kinds.

A model of one hour of production, not a measurement: events of a given mix of kinds arrive evenly spread at random
(seeded) and each is written by one of the devices; every other device gets the `events` hint when the rule hints its
kind. A device's inbox loop is `agent_runner.inbox.pull.Inbox.loop`: a pull takes `PULL_S`; a hint that arrives
while it runs starts the next pull at its end (the trigger), otherwise the next hint or the runner's period
(`PERIOD_S`) starts it. A pull returns every event stored before it began.

The rule before is every kind but the watched ones (`agent_hub.events.watched`), the rule after `HINTED_KINDS`. The
figures per device are the hints, the pulls and, for every consumed event, the wait from its arrival to the start of
the pull that returns it. The kinds a device fetches by name (`FETCHED_KINDS`) wait for no pull, so their wait is not
counted. The production mix of kinds per hour is still to be measured; the mixes below are the six
leading kinds of 2026-12-24 01:00-02:00 UTC with a small share of prompts, outputs and whiteboard entries.
"""

from __future__ import annotations

import bisect
import random
from collections.abc import Callable, Mapping
from dataclasses import dataclass

import pytest

from agent_hub.events import notify, watched
from agent_runner.inbox.dispatch import consumers
from agent_runner.inbox.pull import PERIOD_S

HOUR_S = 3600.0
EVENTS_PER_HOUR = 31_276
"""The events of the hour of 2026-12-24 01:00-02:00 UTC (production, read only)."""
DEVICES = 13
"""The active platform devices of that hour."""
PULL_S = 0.65
"""One pull's duration: under a hint for nearly every event the devices pulled every 0.6 to 0.75 s in that hour."""

LEADING = {"session.tool": 30, "session.hook": 25, "workvm.run": 15, "session.file": 10}
MIX_OPERATIONS_HIGH = {
    **LEADING,
    "operation.params": 8,
    "operation.result": 8,
    "prompt": 1,
    "session.output": 2,
    "whiteboard.entry": 1,
}
"""The six leading kinds, `operation.params` and `operation.result` (consumed) at 8 % each, 4 % of other consumed."""
MIX_OPERATIONS_LOW = {
    **LEADING,
    "operation.params": 2,
    "operation.result": 2,
    "prompt": 1,
    "session.output": 2,
    "whiteboard.entry": 1,
}
"""The same with the two operation kinds at 2 % each."""


@dataclass(frozen=True)
class Figures:
    hints: float
    """`events` hints per device and hour."""
    pulls: float
    """Pulls per device and hour."""
    consumed_wait_mean: float
    consumed_wait_max: float
    """Seconds from a consumed event's arrival to the start of the pull that returns it."""


def _events(mix: Mapping[str, int], seed: int) -> list[tuple[float, str, int]]:
    """`(time, kind, author device)` of one hour, sorted by time."""
    pick = random.Random(seed)
    kinds, weights = list(mix), list(mix.values())
    found = [
        (pick.uniform(0.0, HOUR_S), pick.choices(kinds, weights)[0], pick.randrange(DEVICES))
        for _ in range(EVENTS_PER_HOUR)
    ]
    return sorted(found)


def _pull_starts(hints: list[float]) -> list[float]:
    """The pull starts of one device's inbox loop for its sorted hint times (module docstring)."""
    starts: list[float] = []
    start, index = 0.0, 0
    while start < HOUR_S:
        starts.append(start)
        index = bisect.bisect_right(hints, start, index)  # these are in the pull that begins now
        end = start + PULL_S
        upcoming = hints[index] if index < len(hints) else float("inf")
        start = end if upcoming <= end else min(upcoming, end + PERIOD_S)
    return starts


def simulate(mix: Mapping[str, int], hinted: Callable[[str], bool], *, seed: int = 1191) -> Figures:
    """The figures of one hour of `mix` under the hint rule `hinted` (module docstring)."""
    events = _events(mix, seed)
    consumed = frozenset().union(*(consumer.kinds for consumer in consumers())) - notify.FETCHED_KINDS
    hints = pulls = 0
    waits: list[float] = []
    for device in range(DEVICES):
        mine = [(at, kind) for at, kind, author in events if author != device]
        times = [at for at, kind in mine if hinted(kind)]
        starts = _pull_starts(times)
        hints += len(times)
        pulls += len(starts)
        for at, kind in mine:
            index = bisect.bisect_left(starts, at)
            if kind in consumed and index < len(starts):  # one that arrives after the hour's last pull is left out
                waits.append(starts[index] - at)
    return Figures(hints / DEVICES, pulls / DEVICES, sum(waits) / len(waits), max(waits))


def _before(kind: str) -> bool:
    return kind not in watched.KINDS


def _after(kind: str) -> bool:
    return kind in notify.HINTED_KINDS


@pytest.mark.parametrize("mix", [MIX_OPERATIONS_HIGH, MIX_OPERATIONS_LOW], ids=["operations-8pct", "operations-2pct"])
def test_hints_and_pulls_per_device_before_and_after(mix: Mapping[str, int]) -> None:
    before, after = simulate(mix, _before), simulate(mix, _after)
    print(f"\nmix={dict(mix)}\nbefore={before}\nafter={after}")
    assert before.hints > after.hints > 0
    assert before.pulls > after.pulls
    # a consumed event waits at most for the one pull that runs when it arrives, before and after
    assert before.consumed_wait_max <= PULL_S
    assert after.consumed_wait_max <= PULL_S


def test_the_model_pulls_on_every_hint_and_otherwise_every_period() -> None:
    idle = _pull_starts([])
    assert idle == pytest.approx([i * (PULL_S + PERIOD_S) for i in range(len(idle))])
    assert idle[-1] < HOUR_S <= idle[-1] + PULL_S + PERIOD_S
    assert _pull_starts([0.1, 0.2, 5.0])[:4] == pytest.approx([0.0, PULL_S, 5.0, 5.0 + PULL_S + PERIOD_S])
