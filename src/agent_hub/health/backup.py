"""The state of the daily backup of the hub database (`GET /v1/health/backup`, 03-api.md section 4.1).

The backup script of the hub host writes its status file `agent_hub_backup.prom` (Prometheus text format, one gauge
per line with `# HELP`/`# TYPE` lines) atomically after every run into a directory that is mounted read-only into the
hub container (`AGENT_HUB_BACKUP_STATUS_DIR`). The hub reads that file and nothing else: no database, no command, no
other file. An outside HTTP monitor watches the route and alerts; the hub sends nothing itself.

`parse_gauges` turns the text into gauges (strict: a line out of form or a gauge named twice makes the whole file
unparsable); `backup_state` is the pure rule from the gauges and the time to the state; `read_status` is the one
bounded read of the file. The rule (contracts/changes/HEALTH-BACKUP.md):

- `unknown`: no file, an unreadable, oversized or unparsable file (`status_unreadable`), or no gauges of a full run
  (`no_run_recorded`: `last_run_success` or `last_run_timestamp_seconds` absent);
- `failed`: the last full run was not successful (`last_run_failed`), or the free space plus what the next run may
  prune, less the reserve, does not hold the next dump (`no_space_for_dump`);
- `stale`: the last complete backup is older than `STALE_AFTER_SECONDS` (`last_success_too_old`) or there is none
  (`no_success_recorded`: absent or 0);
- `degraded`: fewer than `MIN_GENERATIONS` further full backups fit (`space_low`);
- `ok` otherwise. Several reasons may hold; the worst state wins (`SEVERITY`). Without free space, reserve, the
  estimate of the next full run or of the next dump there is no verdict on that figure and `space_unknown` is listed
  without changing the state.
"""

from __future__ import annotations

import math
import re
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
MIN_GENERATIONS = 2
"""Fewer further full backups than this that fit into the free space is `degraded`."""
CACHE_SECONDS = 30
"""The answer is computed at most once in this many seconds per hub process and may be cached as long."""
PREFIX = "agent_hub_backup_"

LAST_RUN_SUCCESS = PREFIX + "last_run_success"
LAST_RUN_TIMESTAMP = PREFIX + "last_run_timestamp_seconds"
LAST_SUCCESS_TIMESTAMP = PREFIX + "last_success_timestamp_seconds"
LAST_DUMP_TIMESTAMP = PREFIX + "last_dump_timestamp_seconds"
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
"""The states answered with `200`; every other one is `503`."""

STATUS_UNREADABLE = "status_unreadable"
NO_RUN_RECORDED = "no_run_recorded"
LAST_RUN_FAILED = "last_run_failed"
NO_SUCCESS_RECORDED = "no_success_recorded"
LAST_SUCCESS_TOO_OLD = "last_success_too_old"
SPACE_UNKNOWN = "space_unknown"
SPACE_LOW = "space_low"
NO_SPACE_FOR_DUMP = "no_space_for_dump"
REASON_STATE: Mapping[str, str] = {
    STATUS_UNREADABLE: UNKNOWN,
    NO_RUN_RECORDED: UNKNOWN,
    LAST_RUN_FAILED: FAILED,
    NO_SUCCESS_RECORDED: STALE,
    LAST_SUCCESS_TOO_OLD: STALE,
    SPACE_UNKNOWN: OK,
    SPACE_LOW: DEGRADED,
    NO_SPACE_FOR_DUMP: FAILED,
}
"""Every reason and the state it stands for."""

_NAME_RE = re.compile(r"[a-zA-Z_:][a-zA-Z0-9_:]*")
_VALUE_RE = re.compile(r"[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")


class StatusUnparsable(ValueError):
    """The status file is not the script's text format; the message names the line number only."""


def parse_gauges(text: str) -> dict[str, float]:
    """The gauges of a status file: one `<name> <value>` per line, a finite number of at least 0; comment lines
    (`# HELP`, `# TYPE`) and empty lines are skipped. A label, a timestamp, any other line or a name given twice
    raises `StatusUnparsable`."""
    gauges: dict[str, float] = {}
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = stripped.split()
        if len(parts) != 2 or _NAME_RE.fullmatch(parts[0]) is None or _VALUE_RE.fullmatch(parts[1]) is None:
            raise StatusUnparsable(f"line {number} is no gauge")
        value = float(parts[1])
        if not math.isfinite(value):
            raise StatusUnparsable(f"line {number} is no finite number")
        if parts[0] in gauges:
            raise StatusUnparsable(f"line {number} names a gauge twice")
        gauges[parts[0]] = value
    return gauges


def read_status(directory: Path) -> dict[str, float] | None:
    """The gauges of `<directory>/agent_hub_backup.prom`; None for a missing, unreadable, oversized (more than
    `MAX_STATUS_BYTES`), non-UTF-8 or unparsable file. At most `MAX_STATUS_BYTES + 1` bytes are read."""
    try:
        with (directory / STATUS_FILE).open("rb") as handle:
            raw = handle.read(MAX_STATUS_BYTES + 1)
    except OSError:
        return None
    if len(raw) > MAX_STATUS_BYTES:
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
        """`ok` or `degraded`: the route answers `200`, else `503`."""
        return self.status in HEALTHY

    def body(self) -> dict[str, Any]:
        """The JSON body of the answer (contracts/api/health-backup.response.json)."""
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
    """A timestamp gauge as a time; None when absent, 0 (the script's "none yet") or beyond the calendar."""
    seconds = gauges.get(name)
    if seconds is None or seconds <= 0:
        return None
    try:
        return datetime.fromtimestamp(seconds, UTC)
    except (OverflowError, OSError, ValueError):
        return None


def _space(gauges: Mapping[str, float]) -> tuple[list[str], float | None]:
    """The space reasons and the number of further full backups that fit (one decimal, rounded down, at least 0).

    The headroom is the free space plus what the next run may prune (absent: 0) less the reserve. Without free space
    or reserve there is no verdict at all; without the estimate of the next full run (or one of 0) no generations,
    without that of the next dump no dump verdict; each missing figure lists `space_unknown` once."""
    free, reserve = gauges.get(FREE_BYTES), gauges.get(RESERVE_BYTES)
    next_full, next_dump = gauges.get(NEXT_FULL_BYTES), gauges.get(NEXT_DUMP_BYTES)
    reasons: list[str] = []
    if free is None or reserve is None or not next_full or next_dump is None:
        reasons.append(SPACE_UNKNOWN)
    if free is None or reserve is None:
        return reasons, None
    headroom = free + gauges.get(PRUNABLE_BYTES, 0.0) - reserve
    fit: float | None = None
    if next_full:
        fit = max(0.0, math.floor(headroom * 10 / next_full) / 10)
        if headroom < MIN_GENERATIONS * next_full:
            reasons.append(SPACE_LOW)
    if next_dump is not None and headroom < next_dump:
        reasons.append(NO_SPACE_FOR_DUMP)
    return reasons, fit


def backup_state(gauges: Mapping[str, float] | None, now: datetime) -> BackupState:
    """The state of the backup from the gauges of its status file (None: no readable file) at `now` (module rule)."""
    if gauges is None:
        return BackupState(UNKNOWN, (STATUS_UNREADABLE,), None, None, None)
    reasons: list[str] = []
    if LAST_RUN_SUCCESS not in gauges or LAST_RUN_TIMESTAMP not in gauges:
        reasons.append(NO_RUN_RECORDED)
    elif gauges[LAST_RUN_SUCCESS] != 1:
        reasons.append(LAST_RUN_FAILED)
    last_success = _instant(gauges, LAST_SUCCESS_TIMESTAMP)
    if last_success is None:
        reasons.append(NO_SUCCESS_RECORDED)
    elif (now - last_success).total_seconds() > STALE_AFTER_SECONDS:
        reasons.append(LAST_SUCCESS_TOO_OLD)
    space_reasons, fit = _space(gauges)
    reasons.extend(space_reasons)
    status = max((REASON_STATE[reason] for reason in reasons), key=SEVERITY.index, default=OK)
    return BackupState(status, tuple(reasons), last_success, _instant(gauges, LAST_DUMP_TIMESTAMP), fit)


class StateCache:
    """The state per status directory, computed at most once in `CACHE_SECONDS` (per hub process): an outside check
    that calls often reads the file no more often than that. A clock that went back computes anew."""

    def __init__(self) -> None:
        self._entries: dict[Path, tuple[datetime, BackupState]] = {}

    def state(self, directory: Path, now: datetime) -> BackupState:
        """The state of the status file in `directory` at `now`, from the cache while it is younger than
        `CACHE_SECONDS`."""
        entry = self._entries.get(directory)
        if entry is not None and 0 <= (now - entry[0]).total_seconds() < CACHE_SECONDS:
            return entry[1]
        state = backup_state(read_status(directory), now)
        self._entries[directory] = (now, state)
        return state
