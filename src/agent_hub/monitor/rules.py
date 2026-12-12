"""The hub's decisions about a monitor (ADR-940 sections 3, 4 and 6; rule E-76: the device decides nothing).

Pure functions over plaintext figures: no database, no clock of their own.

- **Bounds** of the settings and of a run: the interval (`DEFAULT_INTERVAL_S`, `MIN_INTERVAL_S`, `MAX_INTERVAL_S`), the
  wake cap (`DEFAULT_WAKES_PER_HOUR`, 1 to `MAX_WAKES_PER_HOUR`), the daily cost cap (`DEFAULT_COST_CAP_MICRO_USD`), the
  time limit of a run (`timeout_s`: half the interval, between `MIN_TIMEOUT_S` and `MAX_TIMEOUT_S`), the time after
  which an unreported run counts as lost (`lost_after`) and after which a monitor without any report is stale
  (`stale_after`: three intervals, at least `STALE_MIN_S`).
- **Due** (`due`): a run is due once the interval passed since the last one started, and at once before the first and
  after a person's resume that came after the last start (`cap_since`); the start time stays the true one.
- **Classification** (`classify`) of the hits a successful run reported against the open ones: new (`opened`), changed
  (`changed`: a new fingerprint or severity of an open hit) and cleared (`cleared`: open, not reported). Each carries
  `quiet`: the session is not to be told of it - a hit of severity `info`, a muted one (an open hit's `muted_until`, or
  for a new opening the last mute of its digest, which is carried into the new row), and the change of an
  acknowledged hit. Everything that is not quiet is told by the next wake the hub orders (`agent_hub.monitor.store`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

DEFAULT_INTERVAL_S = 180
MIN_INTERVAL_S = 60
MAX_INTERVAL_S = 86_400
DEFAULT_WAKES_PER_HOUR = 6
MAX_WAKES_PER_HOUR = 60
DEFAULT_COST_CAP_MICRO_USD = 10_000_000
MAX_COST_CAP_MICRO_USD = 1_000_000_000_000
MIN_TIMEOUT_S = 30
MAX_TIMEOUT_S = 120
REPORT_GRACE_S = 60
STALE_MIN_S = 600
MAX_HITS = 50
INFO = "info"
CAP_WINDOW = timedelta(hours=1)


def timeout_s(interval_s: int) -> int:
    """The time limit of a run: half the interval, at least `MIN_TIMEOUT_S`, at most `MAX_TIMEOUT_S`."""
    return max(MIN_TIMEOUT_S, min(interval_s // 2, MAX_TIMEOUT_S))


def lost_after(timeout: int) -> timedelta:
    """How long after it was ordered an unreported run counts as lost (`timeout`)."""
    return timedelta(seconds=timeout + REPORT_GRACE_S)


def stale_after(interval_s: int) -> timedelta:
    """How long without any report of its runs a monitor that should run is stale."""
    return timedelta(seconds=max(3 * interval_s, STALE_MIN_S))


def due(
    last_started_at: datetime | None, interval_s: int, now: datetime, *, resumed_at: datetime | None = None
) -> bool:
    """Whether the next run is due (module docstring); `resumed_at` is a person's last resume (`cap_since`)."""
    if last_started_at is None or (resumed_at is not None and resumed_at > last_started_at):
        return True
    return last_started_at + timedelta(seconds=interval_s) <= now


@dataclass(frozen=True)
class Reported:
    """One hit of a run's report, by its digests."""

    digest: str
    fingerprint: str
    severity: str


@dataclass(frozen=True)
class Open:
    """One open hit of the monitor."""

    id: str
    digest: str
    fingerprint: str
    severity: str
    acked: bool
    muted_until: datetime | None


@dataclass(frozen=True)
class Opened:
    item: Reported
    muted_until: datetime | None
    quiet: bool


@dataclass(frozen=True)
class Changed:
    hit: Open
    item: Reported
    quiet: bool


@dataclass(frozen=True)
class Cleared:
    hit: Open
    quiet: bool


@dataclass(frozen=True)
class Classified:
    """What a successful run's report changes (module docstring)."""

    opened: list[Opened] = field(default_factory=list)
    changed: list[Changed] = field(default_factory=list)
    cleared: list[Cleared] = field(default_factory=list)


def _muted(until: datetime | None, now: datetime) -> bool:
    return until is not None and until > now


def classify(
    open_hits: Sequence[Open], reported: Sequence[Reported], *, now: datetime, mutes: Mapping[str, datetime | None]
) -> Classified:
    """The report's effect (module docstring); `mutes`: the last `muted_until` of each digest that is not open."""
    by_digest = {hit.digest: hit for hit in open_hits}
    seen: set[str] = set()
    result = Classified()
    for item in reported:
        if item.digest in seen:
            continue
        seen.add(item.digest)
        current = by_digest.get(item.digest)
        if current is None:
            muted = mutes.get(item.digest)
            carried = muted if _muted(muted, now) else None
            result.opened.append(Opened(item, carried, item.severity == INFO or carried is not None))
        elif (item.fingerprint, item.severity) != (current.fingerprint, current.severity):
            quiet = current.acked or item.severity == INFO or _muted(current.muted_until, now)
            result.changed.append(Changed(current, item, quiet))
    for current in open_hits:
        if current.digest not in seen:
            result.cleared.append(Cleared(current, current.severity == INFO or _muted(current.muted_until, now)))
    return result
