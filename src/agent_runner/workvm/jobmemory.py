"""The memory timeline of every job of a work VM (JOB-TIMELINE; 13-work-vm.md section 5, 08-monitoring.md section 4.1).

The job helper's supervisor samples the job inside the VM from its start to its end (`workvm-job`, "Memory
timeline"): every `MEMORY_INTERVAL` seconds the job's own memory (`memory.current` of its cgroup), the VM's
`MemAvailable` and the memory pressure (PSI `some`/`full` avg10, percent), a `missing` point for every slot it could
not take in time, a last point at the exit, and the cgroup's `memory.peak` and `memory.events oom_kill`. Measuring
costs the job nothing the runner does: the runner reads the finished timeline once, after the job ended (`workvm-job
memory ID`, `fetch`), never while it runs.

`remember` reads it and hands the outbox item `job_memory` to `report` (the hub keeps it, E-66): the job (`job_id`),
the test run it belongs to (`run_id`, `tr-...`, else null), the work VM, the session, the job's own start and end
(`item`: the helper's times when they fit the runner's window of the job), `interval_ms`, `step_ms` (larger than the
interval when the helper folded a long timeline), `peak_bytes`, `oom_kills` and
`samples` = `[offset_ms, job_bytes, available_bytes, psi_some_avg10, psi_full_avg10, job_cpu_usec]` (the last one the
job's CPU time so far, JOB-TIMELINE) with null values for a missed point - never filled in, never 0. A helper from
version 10 adds `disk` (JOB-DISK): what the VM's virtual disks did during the job, with the slowest second of its
flushes and writes; without it the item has none. The VM's root is
the session, so the answer is untrusted: anything outside that format (`parse`) is no timeline. A job of an older
helper has none (`not_found`, or a usage error), and so has a job whose VM does not answer within `FETCH_TIMEOUT`;
`remember` then logs the reason (`runner.workvm job_memory_missing job_id=<id> reason=<reason>`) and the job goes on
as before: a missing timeline never fails a test run or a command.
"""

from __future__ import annotations

import json
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from agent_runner.crypto.encoding import format_time
from agent_runner.workvm.jobs import HELPER, JOB_ID_RE, Shell, ShellResult

FETCH_TIMEOUT = 15.0
"""How long the runner waits for the timeline of an ended job (its VM is idle by then; a VM that does not answer only
delays its own teardown by this much)."""
MAX_POINTS = 4320
"""Points of one timeline at most (`MEMORY_MAX_POINTS` of the helper: 6 hours at 5 s, longer timelines folded)."""
FETCH_LIMIT = 1024 * 1024
"""Answer bytes at most: `MAX_POINTS` points of six numbers (at most about 100 characters each,
with two floats of full precision) stay below 512 KiB."""
MAX_COUNT = 2**53 - 1
MAX_INTERVAL_MS = 3_600_000
MAX_STEP_MS = 2**31 - 1
"""The largest step the hub stores (`step_ms integer`, `bodies.Int4Positive`): a larger one would get the whole item
refused there, so the runner refuses it first."""
MAX_TIME_MS = 253_402_300_799_999
"""9999-12-31T23:59:59.999Z, the latest time a `datetime` holds: the bound of the VM's start and end."""
CLOCK_SLACK = timedelta(seconds=60)
"""How far the VM's clock may lie from the runner's for the job's own start and end to count (a work VM takes the
host's time at boot; a larger difference means a clock the session changed, and the runner's window is used)."""
KEYS = frozenset({"interval_ms", "step_ms", "started_at", "ended_at", "peak_bytes", "oom_kills", "samples"})
DISK_KINDS = ("flushes", "writes")
DISK_VALUES = ("count", "total_ms", "slowest_ms", "slowest_at_ms")

Point = tuple[int, int | None, int | None, float | None, float | None, int | None]
POINT_VALUES = 6
"""`[offset_ms, job_bytes, available_bytes, psi_some_avg10, psi_full_avg10, job_cpu_usec]`."""
Report = Callable[[dict[str, Any]], Awaitable[None]]
"""Hands one outbox item `job_memory` to the hub (`service.py`: the runner's outbox)."""


@dataclass(frozen=True)
class Timeline:
    """A checked `workvm-job memory` answer."""

    interval_ms: int
    step_ms: int
    peak_bytes: int | None
    oom_kills: int | None
    samples: tuple[Point, ...]
    started_ms: int | None = None
    """The job's start on the VM's clock (milliseconds since the epoch): the origin of the samples' offsets."""
    ended_ms: int | None = None
    """The job's end on the VM's clock; None for a job that did not end (`lost` at teardown)."""
    disk: dict[str, Any] | None = None
    """What the VM's disks did during the job (JOB-DISK); None from an older helper or without a reading."""


def memory_argv(job_id: str) -> list[str]:
    if not JOB_ID_RE.fullmatch(job_id):
        raise ValueError(job_id)
    return ["sudo", "-n", HELPER, "memory", job_id]


def _count(value: object) -> int | None:
    if value is None:
        return None
    if type(value) is not int or not 0 <= value <= MAX_COUNT:
        raise ValueError("count")
    return value


def _percent(value: object) -> float | None:
    """A memory pressure in percent 0..100 (PSI avg10 as the kernel reports it), or None for a missed value."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ValueError("percent")
    if not 0 <= value <= 100:
        raise ValueError("percent")
    return round(float(value), 4)


def _point(item: object, after: int) -> Point:
    if not isinstance(item, list) or len(item) != POINT_VALUES:
        raise ValueError("point")
    offset = _count(item[0])
    if offset is None or offset < after:
        raise ValueError("offset")
    return (offset, _count(item[1]), _count(item[2]), _percent(item[3]), _percent(item[4]), _count(item[5]))


def _disk(value: object) -> dict[str, Any]:
    """The checked `disk` of an answer (module docstring): the same keys, every number a count."""
    if not isinstance(value, dict) or set(value) != {*DISK_KINDS, "slow_seconds"}:
        raise ValueError("disk")
    found: dict[str, Any] = {}
    for kind in DISK_KINDS:
        item = value[kind]
        if not isinstance(item, dict) or set(item) != set(DISK_VALUES):
            raise ValueError("disk")
        found[kind] = {name: _count(item[name]) for name in DISK_VALUES}
        if found[kind]["count"] is None or found[kind]["total_ms"] is None:
            raise ValueError("disk")
    found["slow_seconds"] = _count(value["slow_seconds"])
    if found["slow_seconds"] is None:
        raise ValueError("disk")
    return found


def parse(result: ShellResult) -> Timeline | str:  # noqa: PLR0911 - one return per reason there is no timeline
    """The timeline of a `memory` answer, or the reason why there is none (`not_found`, `invalid`, `exit_<code>`)."""
    if result.returncode != 0:
        return f"exit_{result.returncode}"
    if result.truncated:
        return "invalid"
    try:
        answer = json.loads(result.stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return "invalid"
    if answer == {"error": "not_found"}:
        return "not_found"
    if not isinstance(answer, dict) or set(answer) - {"disk"} != KEYS:
        return "invalid"
    try:
        interval, step = _count(answer["interval_ms"]), _count(answer["step_ms"])
        if (
            interval is None
            or step is None
            or not 1 <= interval <= MAX_INTERVAL_MS
            or not interval <= step <= MAX_STEP_MS
        ):
            raise ValueError("interval")
        raw = answer["samples"]
        if not isinstance(raw, list) or len(raw) > MAX_POINTS:
            raise ValueError("samples")
        points: list[Point] = []
        for item in raw:
            points.append(_point(item, points[-1][0] if points else 0))
        return Timeline(
            interval,
            step,
            _count(answer["peak_bytes"]),
            _count(answer["oom_kills"]),
            tuple(points),
            _time(answer["started_at"]),
            _time(answer["ended_at"]),
            _disk(answer["disk"]) if "disk" in answer else None,
        )
    except ValueError:
        return "invalid"


def _time(value: object) -> int | None:
    """A time of the VM's clock in milliseconds since the epoch that a `datetime` can hold (up to the end of year
    9999); the VM's root is the session, so a larger one is refused, never turned into an exception later."""
    found = _count(value)
    if found is not None and found > MAX_TIME_MS:
        raise ValueError("time")
    return found


async def fetch(shell: Shell, job_id: str) -> Timeline | str:
    """The timeline of a job that ended (the VM still runs), or the reason why there is none."""
    result = await shell(memory_argv(job_id), stdin=None, timeout=FETCH_TIMEOUT, limit=FETCH_LIMIT)
    return parse(result)


def _anchor(ms: int | None, low: datetime, high: datetime) -> datetime | None:
    """A time the VM named, when it lies within `[low, high]` widened by `CLOCK_SLACK`; else None (also for a time the
    platform cannot turn into a date: the runner's window counts then)."""
    if ms is None:
        return None
    try:
        moment = datetime.fromtimestamp(ms / 1000, UTC)
        return moment if low - CLOCK_SLACK <= moment <= high + CLOCK_SLACK else None
    except (ValueError, OverflowError, OSError):
        return None


def item(
    timeline: Timeline,
    *,
    job_id: str,
    run_id: str | None,
    workvm_id: str,
    session_id: str,
    started_at: datetime,
    ended_at: datetime,
) -> dict[str, Any]:
    """The body of the outbox item `job_memory` (`contracts/outbox/objects.json#/$defs/body_job_memory`): start and end
    are the job's own on the VM's clock - the origin of the samples' offsets - when both lie within the runner's window
    of the job (`started_at` before the job started, `ended_at` after it ended, each with `CLOCK_SLACK`), else that
    window for both. They count only as a pair: one of them outside the window means a VM clock off by more than the
    slack, so the other is no better, and a job without an end of its own (`lost` at teardown) has nothing to confirm
    its start with; the two times never come from two clocks."""
    start = _anchor(timeline.started_ms, started_at, ended_at)
    end = _anchor(timeline.ended_ms, started_at, ended_at)
    if start is None or end is None:
        start, end = started_at, ended_at
    return {
        "job_id": job_id,
        "run_id": run_id,
        "workvm_id": workvm_id,
        "session_id": session_id,
        "started_at": format_time(start),
        "ended_at": format_time(max(end, start)),
        "interval_ms": timeline.interval_ms,
        "step_ms": timeline.step_ms,
        "peak_bytes": timeline.peak_bytes,
        "oom_kills": timeline.oom_kills,
        "samples": [list(point) for point in timeline.samples],
        **({} if timeline.disk is None else {"disk": timeline.disk}),
    }


async def remember(
    shell: Shell,
    report: Report | None,
    log: Callable[[str], None],
    *,
    job_id: str,
    run_id: str | None,
    workvm_id: str,
    session_id: str,
    started_at: datetime,
    ended_at: datetime,
) -> Timeline | None:
    """Read the ended job's timeline and hand it to `report` (module docstring); never raises."""
    if report is None:
        return None
    try:
        found = await fetch(shell, job_id)
    except Exception as error:  # the VM went away or the shell failed: no timeline for this job
        found = f"error_{type(error).__name__}"
    if isinstance(found, str):
        log(f"runner.workvm job_memory_missing job_id={job_id} reason={found}")
        return None
    body = item(
        found,
        job_id=job_id,
        run_id=run_id,
        workvm_id=workvm_id,
        session_id=session_id,
        started_at=started_at,
        ended_at=ended_at,
    )
    try:
        await report(body)
    except Exception as error:  # the outbox could not take it: the log line keeps the fact
        log(f"runner.workvm job_memory_failed job_id={job_id} error={type(error).__name__}")
        return None
    return found
