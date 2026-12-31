"""The queue for the heavy runs of a task's pull requests while the hub leads (ADR-3486, amendment "One pull request
runs its heavy runs at a time").

Only one test run of a task goes on at a time, so the job for the rows of the heavy runs (`machine.rows_job`) is given
to one pull request of the task at a time. `turns` is pure: it takes what `machine.decide` decided for each pull request
in one pass (`store._one_job`) and answers their states with that rule.

- A pull request holds the turn while a session has its job and the head is still in the job's step. A new head, another
  job, the end of the pull request or a job nobody works on (`machine._rested`) ends the turn in the same pass.
- The next turn goes to the job no session got yet, or one offered again after its session ended; then to the pull
  request nearest to its merge (`machine.distance`); then to the one that waits longest. One whose job nobody worked on
  stands behind the others, and so does one no session can take now: at once without a turn, after `DELIVERY_BOUND`
  with one.
- Every other one waits with the reason `heavy_queue` and its place (`machine.queued`).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import cast

from agent_hub.supervision.rules import DELIVERY_BOUND

from . import machine

Entry = tuple[machine.State, machine.State, int]
"""A pull request of the pass: its state before, the decided one, and how far it is from its merge."""
Rank = tuple[bool, bool, int, int, datetime, int]


def turns(entries: Sequence[Entry], now: datetime) -> list[machine.State]:
    """The decided states with at most one job for the rows of the heavy runs, in the order of `entries`."""
    found = [after for _before, after, _distance in entries]
    asking = [index for index, state in enumerate(found) if state.waiting and _rows(state)]
    asking.sort(key=lambda index: _rank(entries[index], now))
    if asking and not any(_holds(state) for state in found):
        first = asking.pop(0)
        found[first] = machine.granted(found[first])
    for place, index in enumerate(asking, start=1):
        found[index] = machine.queued(entries[index][0], found[index], place, now)
    return found


def _rows(state: machine.State) -> bool:
    """The state holds a job for the rows of the heavy runs."""
    return state.order is not None and machine.rows_job(state.order)


def _holds(state: machine.State) -> bool:
    """The pull request has the turn: a session got its job, and the head is still in the job's step."""
    return state.step == machine.FIXING and not state.waiting and _rows(state)


def _rank(entry: Entry, now: datetime) -> Rank:
    """The order of the pull requests that ask for the turn (module docstring), the next one first."""
    before, after, distance = entry
    order = cast(machine.Order, after.order)  # only one that asks is ranked
    kept = _kept(before, after)
    held = order.parked or after.hidden_since is not None  # no session can take the job now
    if held and kept:
        held = now - (after.hidden_since or order.at) > DELIVERY_BOUND
    since = before.queued_since if before.head == after.head else None
    rested = max(order.rested, after.heavy_rested)
    return held, not kept, rested, distance, since or now, cast(int, after.number)


def _kept(before: machine.State, after: machine.State) -> bool:
    """The pull request has the turn already: its job was given before and no session got it yet, or its session ended
    and the job is offered again."""
    if not _rows(before) or before.head != after.head:
        return False
    old, new = cast(machine.Order, before.order), cast(machine.Order, after.order)
    return old.id == new.id or new.reoffered > old.reoffered
