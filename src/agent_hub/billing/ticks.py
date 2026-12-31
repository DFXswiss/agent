"""The ticks of a `runtime` item (ADR-062 section 3, contracts/changes/ADR-062-ticks-of-a-runtime-item.md).

A runner's meter measures every 5 s and combines what it measured into one item of about 120 s
(`agent_runner.billing.meter`). From `billing.api` 5 the item keeps each measurement: `ticks` holds its length and the
bearer's share of it, in milliseconds, one after the other from `from` to `to`. The hub charges tick by tick, exactly as
if each had come as an item of its own: a tick is divided where a price begins or a Mac's minimum ends, each amount is
rounded, and the amounts are added up. An item without `ticks` is one tick: that of an older runner, which sent one per
measurement, a gap of up to an hour, or one interval alone.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import NamedTuple

MILLISECOND = timedelta(milliseconds=1)


class Tick(NamedTuple):
    """A measured interval `[begin, end)`, or a part of one, with the bearer's share of it."""

    begin: datetime
    end: datetime
    runtime_ms: int


def of(start: datetime, end: datetime, runtime_ms: int, measured: Sequence[Sequence[int]] | None) -> list[Tick] | None:
    """The ticks of an item of `[start, end)` whose field `ticks` is `measured`; None when they do not fill exactly this
    interval."""
    if measured is None:
        return [Tick(start, end, runtime_ms)]
    found, begin = [], start
    for length, share in measured:
        until = begin + length * MILLISECOND
        found.append(Tick(begin, until, share))
        begin = until
    return found if begin == end else None
