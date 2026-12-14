"""The state of the daily backup of the hub database (`GET /v1/health/backup`, 03-api.md section 4.1).

The backup script of the hub host writes its status file `agent_hub_backup.prom` (Prometheus text format, one gauge
per line with `# HELP`/`# TYPE` lines) atomically after every run into a directory that is mounted read-only into the
hub container (`AGENT_HUB_BACKUP_STATUS_DIR`). The hub reads that file and nothing else: no database, no command, no
other file. An outside HTTP monitor watches the route and alerts; the hub sends nothing itself.

`parse_gauges` turns the text into gauges (strict: a line out of form, a value that is no whole number from 0 to
`MAX_FIGURE` or a gauge named twice makes the whole file unparsable); `backup_state` is the pure rule from the gauges
and the time to the state; `read_status` is the one bounded, non-blocking read of the file. The rule
(contracts/changes/HEALTH-BACKUP.md):

- `unknown`: no file, an unreadable, oversized, unparsable or non-regular file or a value out of range
  (`status_unreadable`), no gauges of a full run (`no_run_recorded`: `last_run_success` or
  `last_run_timestamp_seconds` absent), or a timestamp more than `CLOCK_SKEW_SECONDS` ahead of the hub's time, also
  one beyond the calendar (`clock_skew`);
- `failed`: the last full run was not successful (`last_run_failed`), or the free space plus what the next run may
  prune, less the reserve, does not hold the next dump (`no_space_for_dump`);
- `stale`: the last complete backup is older than `STALE_AFTER_SECONDS` (`last_success_too_old`) or there is none
  (`no_success_recorded`: absent or 0);
- `degraded`: fewer than `MIN_GENERATIONS` further full backups fit (`space_low`), or the prunable space is absent and
  the space without it is below an estimate that is present (`space_unknown`);
- `ok` otherwise. Several reasons may hold; the worst state wins (`SEVERITY`). Without free space or reserve there is
  no space verdict at all, without the estimate of the next full run no generations and without that of the next dump
  no dump verdict; each such case lists `space_unknown` once, without changing the state. The script leaves the
  prunable space out when it cannot size a folder, so an absent prunable figure is not known, never 0: the space
  without it is a lower bound, and below the next dump or `MIN_GENERATIONS` full runs (each judged when its estimate
  is present) the answer is `degraded` with `space_unknown`, never `failed` (`_space`).
"""

from __future__ import annotations

import math
import os
import re
import stat
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_hub.crypto.encoding import format_time

STATUS_FILE = "agent_hub_backup.prom"
MAX_STATUS_BYTES = 64 * 1024
"""A larger status file is no status file of the script (a few hundred bytes): `unknown`, never read further."""
STALE_AFTER_SECONDS = 26 * 3600
"""The daily backup plus two hours of slack: the same bound as the rule for a missing complete backup."""
CLOCK_SKEW_SECONDS = 3600
"""A timestamp of the file further than this ahead of the hub's time is no time of a run: `clock_skew`."""
MIN_GENERATIONS = 2
"""Fewer further full backups than this that fit into the free space is `degraded`."""
CACHE_SECONDS = 30
"""The answer is computed at most once in this many seconds per hub process and may be cached as long."""
LOCK_WAIT_SECONDS = 0.01
"""A request waits at most this long for the computation of another one; when that computation still runs, the
request answers at once from the last computed state (`GRACE_SECONDS`) instead of holding a thread of the pool."""
GRACE_SECONDS = 2 * CACHE_SECONDS
"""While another computation runs, the last computed state is answered as long as it is this young: a computation
starts only once the cache expired, so a request in the meantime finds an expired entry by definition, and a slow but
healthy read must not answer `unknown`. A read that hangs turns into `503 unknown` at the latest this long after the
last computation."""
FIRST_WAIT_SECONDS = 1.0
"""With nothing computed yet for a directory (the first requests after a start), a request waits at most this long in
all for the running computation before it answers `unknown`, so a slow first read does not page either."""
MAX_FIGURE = 2**53
"""The largest value of a gauge: every figure of the script (seconds, bytes, 0/1) is a whole number up to it, exact as
a float, so no computation of the rule can overflow."""
PREFIX = "agent_hub_backup_"

LAST_RUN_SUCCESS = PREFIX + "last_run_success"
LAST_RUN_TIMESTAMP = PREFIX + "last_run_timestamp_seconds"
LAST_SUCCESS_TIMESTAMP = PREFIX + "last_success_timestamp_seconds"
LAST_DUMP_TIMESTAMP = PREFIX + "last_dump_timestamp_seconds"
TIMESTAMPS = (LAST_RUN_TIMESTAMP, LAST_SUCCESS_TIMESTAMP, LAST_DUMP_TIMESTAMP)
FREE_BYTES = PREFIX + "free_bytes"
PRUNABLE_BYTES = PREFIX + "prunable_bytes"
RESERVE_BYTES = PREFIX + "reserve_bytes"
NEXT_FULL_BYTES = PREFIX + "next_full_bytes"
NEXT_DUMP_BYTES = PREFIX + "next_dump_bytes"

OK = "ok"
DEGRADED = "degraded"
STALE = "stale"
UNKNOWN = "unknown"
FAILED = "failed"
SEVERITY = (OK, DEGRADED, STALE, UNKNOWN, FAILED)
"""The states from best to worst: a definite failure is worse than not knowing, not knowing worse than an old one."""
HEALTHY = frozenset({OK, DEGRADED})
"""The states answered with `200`; every other one is `503 backup_unhealthy`."""

STATUS_UNREADABLE = "status_unreadable"
NO_RUN_RECORDED = "no_run_recorded"
CLOCK_SKEW = "clock_skew"
LAST_RUN_FAILED = "last_run_failed"
NO_SUCCESS_RECORDED = "no_success_recorded"
LAST_SUCCESS_TOO_OLD = "last_success_too_old"
SPACE_UNKNOWN = "space_unknown"
SPACE_LOW = "space_low"
NO_SPACE_FOR_DUMP = "no_space_for_dump"
REASON_STATE: Mapping[str, str] = {
    STATUS_UNREADABLE: UNKNOWN,
    NO_RUN_RECORDED: UNKNOWN,
    CLOCK_SKEW: UNKNOWN,
    LAST_RUN_FAILED: FAILED,
    NO_SUCCESS_RECORDED: STALE,
    LAST_SUCCESS_TOO_OLD: STALE,
    SPACE_UNKNOWN: OK,
    SPACE_LOW: DEGRADED,
    NO_SPACE_FOR_DUMP: FAILED,
}
"""Every reason and the state it stands for."""

_NAME_RE = re.compile(r"[a-zA-Z_:][a-zA-Z0-9_:]*")
_VALUE_RE = re.compile(r"[0-9]{1,16}")
"""A whole number as the script writes it (`printf %d`); 16 digits hold `MAX_FIGURE`, the bound is checked after."""
_OPEN_FLAGS = os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY
"""Opening never waits (a FIFO without a writer, a device) and never takes a terminal; `read_status` then reads only a
regular file."""


class StatusUnparsable(ValueError):
    """The status file is not the script's text format; the message names the line number only."""


def is_figure(value: float) -> bool:
    """`value` is a whole number from 0 to `MAX_FIGURE`: the only values of a gauge the rule takes."""
    return 0 <= value <= MAX_FIGURE and float(value).is_integer()


def parse_gauges(text: str) -> dict[str, int]:
    """The gauges of a status file: one `<name> <value>` per line, the value a whole number from 0 to `MAX_FIGURE`
    in decimal digits; comment lines (`# HELP`, `# TYPE`) and empty lines are skipped. A label, a timestamp, a sign, a
    fraction, an exponent, a larger number, any other line or a name given twice raises `StatusUnparsable`."""
    gauges: dict[str, int] = {}
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = stripped.split()
        if len(parts) != 2 or _NAME_RE.fullmatch(parts[0]) is None or _VALUE_RE.fullmatch(parts[1]) is None:
            raise StatusUnparsable(f"line {number} is no gauge")
        value = int(parts[1])
        if value > MAX_FIGURE:
            raise StatusUnparsable(f"line {number} is out of range")
        if parts[0] in gauges:
            raise StatusUnparsable(f"line {number} names a gauge twice")
        gauges[parts[0]] = value
    return gauges


def _read_regular(path: Path) -> bytes | None:
    """At most `MAX_STATUS_BYTES + 1` bytes of the regular file `path`; None when it is missing, unreadable or no
    regular file (a FIFO, a device, a directory). The open never blocks (`_OPEN_FLAGS`)."""
    try:
        descriptor = os.open(path, _OPEN_FLAGS)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            return None
        chunks: list[bytes] = []
        size = 0
        while size <= MAX_STATUS_BYTES:
            chunk = os.read(descriptor, MAX_STATUS_BYTES + 1 - size)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        return b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(descriptor)


def read_status(directory: Path) -> dict[str, int] | None:
    """The gauges of `<directory>/agent_hub_backup.prom`; None for a missing, unreadable, non-regular, oversized (more
    than `MAX_STATUS_BYTES`), non-UTF-8 or unparsable file."""
    raw = _read_regular(directory / STATUS_FILE)
    if raw is None or len(raw) > MAX_STATUS_BYTES:
        return None
    try:
        return parse_gauges(raw.decode("utf-8"))
    except (UnicodeDecodeError, StatusUnparsable):
        return None


@dataclass(frozen=True)
class BackupState:
    """The state of the backup and what the answer shows of it: no path, no byte figure, no host name."""

    status: str
    reasons: tuple[str, ...]
    last_success_at: datetime | None
    last_dump_at: datetime | None
    generations_fit: float | None

    @property
    def healthy(self) -> bool:
        """`ok` or `degraded`: the route answers `200`, else `503 backup_unhealthy`."""
        return self.status in HEALTHY

    def body(self) -> dict[str, Any]:
        """The fields of the answer: the `200` body (contracts/api/health-backup.response.json), or the `detail` of
        the `503 backup_unhealthy` error body (contracts/common.json `error`)."""
        return {
            "status": self.status,
            "reasons": list(self.reasons),
            "last_success_at": _time_text(self.last_success_at),
            "last_dump_at": _time_text(self.last_dump_at),
            "generations_fit": self.generations_fit,
        }


def _time_text(moment: datetime | None) -> str | None:
    return None if moment is None else format_time(moment)


def _instant(gauges: Mapping[str, float], name: str) -> datetime | None:
    """A timestamp gauge as a time; None when absent, 0 (the script's "none yet") or beyond the calendar (which
    `_ahead` reports as `clock_skew`)."""
    seconds = gauges.get(name)
    if seconds is None or seconds <= 0:
        return None
    try:
        return datetime.fromtimestamp(seconds, UTC)
    except (OverflowError, OSError, ValueError):
        return None


def _fit(headroom: float, next_full: float) -> float:
    """The further full backups that fit into `headroom`: one decimal, rounded down, at least 0."""
    return max(0.0, math.floor(headroom * 10 / next_full) / 10)


def _space(gauges: Mapping[str, float]) -> tuple[list[str], float | None, str]:
    """The space reasons, the number of further full backups that fit and the state the space alone stands for.

    The headroom is the free space plus what the next run may prune less the reserve. Without the free space or the
    reserve there is no verdict at all; without the estimate of the next full run (or one of 0) no generations,
    without that of the next dump no dump verdict; each case lists `space_unknown` once and stays `ok`. Without the
    prunable space (the script could not size a folder) the headroom without it is a lower bound, judged for each
    estimate that is present: below the next dump or below `MIN_GENERATIONS` full runs the answer cannot say how much
    is missing, so it is `degraded` with `space_unknown` and no generations, never `failed` from an absent figure;
    when it holds both, the space is certainly enough (`ok` without a space reason, generations of that bound); when
    it holds the one present, `ok` with `space_unknown` for the absent one."""
    free, prunable, reserve = gauges.get(FREE_BYTES), gauges.get(PRUNABLE_BYTES), gauges.get(RESERVE_BYTES)
    next_full, next_dump = gauges.get(NEXT_FULL_BYTES), gauges.get(NEXT_DUMP_BYTES)
    if free is None or reserve is None:
        return [SPACE_UNKNOWN], None, OK
    if prunable is None:
        bound = free - reserve
        if (next_dump is not None and bound < next_dump) or (next_full and bound < MIN_GENERATIONS * next_full):
            return [SPACE_UNKNOWN], None, DEGRADED
        fit_bound = _fit(bound, next_full) if next_full else None
        return ([] if next_full and next_dump is not None else [SPACE_UNKNOWN]), fit_bound, OK
    reasons: list[str] = []
    if not next_full or next_dump is None:
        reasons.append(SPACE_UNKNOWN)
    headroom = free + prunable - reserve
    fit: float | None = None
    if next_full:
        fit = _fit(headroom, next_full)
        if headroom < MIN_GENERATIONS * next_full:
            reasons.append(SPACE_LOW)
    if next_dump is not None and headroom < next_dump:
        reasons.append(NO_SPACE_FOR_DUMP)
    return reasons, fit, OK


def _ahead(gauges: Mapping[str, float], now: datetime) -> bool:
    """A timestamp of the file lies more than `CLOCK_SKEW_SECONDS` after `now`, also one beyond the calendar: the
    seconds are compared as numbers, never dropped."""
    reference = now.timestamp()
    return any(
        (seconds := gauges.get(name)) is not None and seconds - reference > CLOCK_SKEW_SECONDS for name in TIMESTAMPS
    )


def backup_state(gauges: Mapping[str, float] | None, now: datetime) -> BackupState:
    """The state of the backup from the gauges of its status file (None: no readable file) at `now` (module rule).
    A value that is no figure (`is_figure`, which `parse_gauges` guarantees) counts as no readable file."""
    if gauges is None or not all(is_figure(value) for value in gauges.values()):
        return BackupState(UNKNOWN, (STATUS_UNREADABLE,), None, None, None)
    reasons: list[str] = []
    if LAST_RUN_SUCCESS not in gauges or LAST_RUN_TIMESTAMP not in gauges:
        reasons.append(NO_RUN_RECORDED)
    elif gauges[LAST_RUN_SUCCESS] != 1:
        reasons.append(LAST_RUN_FAILED)
    if _ahead(gauges, now):
        reasons.append(CLOCK_SKEW)
    last_success = _instant(gauges, LAST_SUCCESS_TIMESTAMP)
    if last_success is None:
        reasons.append(NO_SUCCESS_RECORDED)
    elif (now - last_success).total_seconds() > STALE_AFTER_SECONDS:
        reasons.append(LAST_SUCCESS_TOO_OLD)
    space_reasons, fit, space_state = _space(gauges)
    reasons.extend(space_reasons)
    status = max((space_state, *(REASON_STATE[reason] for reason in reasons)), key=SEVERITY.index)
    return BackupState(status, tuple(reasons), last_success, _instant(gauges, LAST_DUMP_TIMESTAMP), fit)


UNREADABLE = BackupState(UNKNOWN, (STATUS_UNREADABLE,), None, None, None)
"""The state without a readable file, also the answer while another computation hangs and the last computed state is
older than `GRACE_SECONDS` (or none came within `FIRST_WAIT_SECONDS`)."""


class StateCache:
    """The state per status directory, computed at most once in `CACHE_SECONDS` (per hub process): an outside check
    that calls often reads the file no more often than that. One computation runs at a time (`_lock`: the route
    computes in the thread pool, so two requests could otherwise read the file at once). A request waits for the lock
    at most `LOCK_WAIT_SECONDS`; when another computation still holds it, the request answers at once the last computed
    state while it is less than `GRACE_SECONDS` away from the request's time (either way: the time of a request is read
    before it reaches the cache, so a concurrent one may be a little earlier), else `UNREADABLE`. With nothing computed
    yet for the directory, the request waits for the lock at most `FIRST_WAIT_SECONDS` in all, then answers
    `UNREADABLE`. So a slow but healthy read never answers `unknown`, a hung read holds one thread of the pool, no
    other request waits longer than `LOCK_WAIT_SECONDS` (`FIRST_WAIT_SECONDS` before the first state), and the route
    answers `503 unknown` at the latest `GRACE_SECONDS` after the last computation, never an old `ok`. With the lock
    free, a clock that went back computes anew."""

    def __init__(self) -> None:
        self._entries: dict[Path, tuple[datetime, BackupState]] = {}
        self._lock = threading.Lock()

    def _cached(self, directory: Path, now: datetime) -> BackupState | None:
        """The cached state of `directory` while it is younger than `CACHE_SECONDS` at `now`, else None."""
        entry = self._entries.get(directory)
        if entry is not None and 0 <= (now - entry[0]).total_seconds() < CACHE_SECONDS:
            return entry[1]
        return None

    def state(self, directory: Path, now: datetime) -> BackupState:
        """The state of the status file in `directory` at `now`, from the cache while it is younger than
        `CACHE_SECONDS` (class docstring for the answer while another computation runs)."""
        if not self._lock.acquire(timeout=LOCK_WAIT_SECONDS):
            last = self._entries.get(directory)
            if last is not None:
                return last[1] if abs((now - last[0]).total_seconds()) < GRACE_SECONDS else UNREADABLE
            if not self._lock.acquire(timeout=FIRST_WAIT_SECONDS - LOCK_WAIT_SECONDS):
                return UNREADABLE
        try:
            cached = self._cached(directory, now)
            if cached is not None:
                return cached
            state = backup_state(read_status(directory), now)
            self._entries[directory] = (now, state)
            return state
        finally:
            self._lock.release()
