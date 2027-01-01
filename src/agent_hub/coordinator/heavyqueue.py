"""The queue for the heavy runs of a task's pull requests while the hub leads (ADR-3486, amendment "One pull request
runs its heavy runs at a time").

Only one test run of a task goes on at a time, so the job for the rows of the heavy runs (`machine.rows_job`) is given
to one pull request of the task at a time. `turns` is pure: it takes what `machine.decide` decided for each pull request
in one pass (`store._one_job`) and answers their states with that rule.

- A pull request holds the turn while a session has its job and the head is still in the job's step. A new head, another
  job, the end of the pull request or a job nobody works on (`machine._rested`) ends the turn in the same pass; the last
  two points name the exceptions.
- The next turn goes to the job no session got yet, or one offered again after its session ended; then to the pull
  request nearest to its merge (`machine.distance`); then to the one that waits longest. One whose job nobody worked on
  stands behind the others, and so does one no session can take now: at once without a turn, after `DELIVERY_BOUND`
  with one.
- Every other one waits with the reason `heavy_queue` and its place (`machine.queued`).
- A pull request whose decision failed in the pass (`failing`) is none of the entries, but it keeps its turn (`keeps`):
  while it may have it (`taken`), no other one gets it, and one that has it already keeps its job.
- The same holds for a kept pull request that is not among the open ones of the pass (`store._left`) and keeps its job:
  one opened again meanwhile, and one whose session may still be in the turn that got the job.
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


def turns(entries: Sequence[Entry], now: datetime, *, taken: bool = False) -> list[machine.State]:
    """The decided states with at most one job for the rows of the heavy runs, in the order of `entries`; `taken`: a
    pull request that is none of them may have the turn (`keeps`)."""
    found = [after for _before, after, _distance in entries]
    asking = [index for index, state in enumerate(found) if state.waiting and _rows(state)]
    asking.sort(key=lambda index: _rank(entries[index], now))
    may = [index for index in asking if not taken or _kept(entries[index][0], entries[index][1])]
    if may and not any(_holds(state) for state in found):
        first = may[0]
        asking.remove(first)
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


def keeps(state: machine.State, now: datetime) -> bool:
    """The kept `state` of a pull request that is none of the entries has the turn: its job waits for a session, or a
    session got it. For at most `machine.CHECKS_WAIT` after the job's order, so one that always fails stops no other
    without an end."""
    order = state.order
    if order is None or now - order.at > machine.CHECKS_WAIT:
        return False
    return (state.waiting and _rows(state)) or _holds(state)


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
