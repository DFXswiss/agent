"""The hub's decisions about a monitor (ADR-940 sections 3, 4 and 6; rule E-76: the device decides nothing).

Pure functions over plaintext figures: no database, no clock of their own.

- **Bounds** of the settings and of a run: the interval (`DEFAULT_INTERVAL_S`, `MIN_INTERVAL_S`, `MAX_INTERVAL_S`), the
  wake cap (`DEFAULT_WAKES_PER_HOUR`, 1 to `MAX_WAKES_PER_HOUR`), the daily cost cap (`DEFAULT_COST_CAP_MICRO_USD`), the
  time limit of a run (`timeout_s`: half the interval, between `MIN_TIMEOUT_S` and `MAX_TIMEOUT_S`), the time after
  which an unreported run counts as lost (`lost_after`) and after which a monitor is stale (`stale_after`: three
  intervals, at least `STALE_MIN_S`).
- **Due** (`due`): a run is due once the interval passed since the last one started (at once before the first).
- **Classification** (`classify`) of the hits a run reported against the open ones: new, changed (a new fingerprint or
  severity of an open hit that is not acknowledged), known and cleared (open, not reported by a successful run; a run
  that failed clears nothing). A hit wakes the session unless it is of severity `info` or muted; a muted digest stays
  muted when it opens again (`muted_until` carried from its last row).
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
SEVERITIES = ("info", "warn", "critical")
INFO = "info"


def timeout_s(interval_s: int) -> int:
    """The time limit of a run: half the interval, at least `MIN_TIMEOUT_S`, at most `MAX_TIMEOUT_S`."""
    return max(MIN_TIMEOUT_S, min(interval_s // 2, MAX_TIMEOUT_S))


def lost_after(timeout: int) -> timedelta:
    """How long after it was ordered an unreported run counts as lost (`timeout`)."""
    return timedelta(seconds=timeout + REPORT_GRACE_S)


def stale_after(interval_s: int) -> timedelta:
    """How long without a successful run a monitor that should run is stale."""
    return timedelta(seconds=max(3 * interval_s, STALE_MIN_S))


def due(last_started_at: datetime | None, interval_s: int, now: datetime) -> bool:
    """Whether the next run is due (module docstring)."""
    return last_started_at is None or last_started_at + timedelta(seconds=interval_s) <= now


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
class Classified:
    """What a run's report changes (module docstring)."""

    opened: list[tuple[Reported, datetime | None]] = field(default_factory=list)
    changed: list[tuple[Open, Reported]] = field(default_factory=list)
    cleared: list[Open] = field(default_factory=list)
    waking_new: int = 0
    waking_changed: int = 0
    waking_cleared: int = 0

    @property
    def wakes(self) -> bool:
        return (self.waking_new + self.waking_changed + self.waking_cleared) > 0


def _muted(until: datetime | None, now: datetime) -> bool:
    return until is not None and until > now


def classify(
    open_hits: Sequence[Open],
    reported: Sequence[Reported],
    *,
    ok: bool,
    now: datetime,
    mutes: Mapping[str, datetime | None],
) -> Classified:
    """The report's effect (module docstring); `mutes`: the last `muted_until` of each digest that is not open."""
    if not ok:
        return Classified()
    by_digest = {hit.digest: hit for hit in open_hits}
    seen: set[str] = set()
    result = Classified()
    waking_new = waking_changed = waking_cleared = 0
    for item in reported:
        if item.digest in seen:
            continue
        seen.add(item.digest)
        current = by_digest.get(item.digest)
        if current is None:
            muted = mutes.get(item.digest)
            result.opened.append((item, muted if _muted(muted, now) else None))
            if item.severity != INFO and not _muted(muted, now):
                waking_new += 1
        elif (item.fingerprint, item.severity) != (current.fingerprint, current.severity):
            result.changed.append((current, item))
            if not current.acked and item.severity != INFO and not _muted(current.muted_until, now):
                waking_changed += 1
    for current in open_hits:
        if current.digest not in seen:
            result.cleared.append(current)
            if current.severity != INFO and not _muted(current.muted_until, now):
                waking_cleared += 1
    return Classified(result.opened, result.changed, result.cleared, waking_new, waking_changed, waking_cleared)
