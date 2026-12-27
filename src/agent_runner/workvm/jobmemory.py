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
job's CPU time so far, JOB-TIMELINE) with null values for a missed point - never filled in, never 0. The VM's root is
the session, so the answer is untrusted: anything outside that format (`parse`) is no timeline. A job of an older
helper has none (`not_found`, or a usage error), and so has a job whose VM does not answer within `FETCH_TIMEOUT`;
`remember` then logs the reason (`runner.workvm job_memory_missing job_id=<id> reason=<reason>`) and the job goes on
as before: a missing timeline never fails a test run or a command.

The disk record (JOB-DISK, contracts/changes/JOB-DISK.md) is asked for on its own (`workvm-job disk ID`, helper version
11) and only while the hub takes it (`with_disk`: `report_job_disk` of the device state), so an older hub never gets a
field it refuses and the answer of `memory` is the one every runner knows. A job of an older helper, or one whose
answer fails or breaks the rules of `disk_fault`, keeps its timeline without `disk` (`runner.workvm job_disk_missing
job_id=<id> reason=<reason>`). Where the time before the VM goes is short - a test run or check with a lifetime - the
record waits only while `disk_wait` leaves room (`no_time` else), and a test run hands this step to `aside`, so its
result files are collected meanwhile: neither the timeline nor a result file is lost to a slow record.
"""

from __future__ import annotations

import asyncio
import json
import math
from collections.abc import Awaitable, Callable, Coroutine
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
DISK_NUMBERS = ("slow_seconds", "stall_ms", "stall_at_ms")
DISK_SLOW_MS = 100
"""The mean time from which a second counts as slow (`DISK_SLOW_MS` of the helper)."""
DISK_TIMEOUT = 5.0
"""How long the runner waits for the disk record of a job whose timeline it just got."""
DISK_LIMIT = 4096
"""Answer bytes at most: the eleven numbers of a record."""
DISK_MARGIN = 1.0
"""Seconds before the end of a run's finalization at which the runner no longer waits for the record: the timeline is
handed over then."""
SHELL_SLACK = 0.5
"""Seconds past its own time limit the runner still waits for the shell of the record; less than `DISK_MARGIN`."""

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


def memory_argv(job_id: str) -> list[str]:
    return _argv("memory", job_id)


def disk_argv(job_id: str) -> list[str]:
    return _argv("disk", job_id)


def _argv(command: str, job_id: str) -> list[str]:
    if not JOB_ID_RE.fullmatch(job_id):
        raise ValueError(job_id)
    return ["sudo", "-n", HELPER, command, job_id]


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


def parse_disk(result: ShellResult, timeline: Timeline) -> dict[str, Any] | str:
    """The disk record of a `disk` answer to the job's `timeline`, or the reason why there is none (as `parse`)."""
    if result.returncode != 0:
        return f"exit_{result.returncode}"
    try:
        answer = json.loads(result.stdout.decode("utf-8"))
        if answer == {"error": "not_found"}:
            return "not_found"
        found = _disk(answer)
    except (UnicodeDecodeError, ValueError):
        return "invalid"
    last = timeline.samples[-1][0] if timeline.samples else 0
    return "invalid" if result.truncated or disk_fault(found, last + timeline.step_ms) else found


def _disk(value: object) -> dict[str, Any]:
    """An answer with exactly the keys of a disk record, every number a count or null."""
    if not isinstance(value, dict) or set(value) != {*DISK_KINDS, *DISK_NUMBERS}:
        raise ValueError("disk")
    found: dict[str, Any] = {name: _count(value[name]) for name in DISK_NUMBERS}
    for kind in DISK_KINDS:
        item = value[kind]
        if not isinstance(item, dict) or set(item) != set(DISK_VALUES):
            raise ValueError("disk")
        found[kind] = {name: _count(item[name]) for name in DISK_VALUES}
    return found


def disk_fault(disk: dict[str, Any], length_ms: int) -> bool:
    """Whether a disk record contradicts itself or a job of `length_ms` (the timeline's last offset and one step): the
    rules of the hub (`agent_hub.outbox.bodies.JobDisk`), so it never refuses a timeline for its record."""
    slow, stall, stall_at = (disk[name] for name in DISK_NUMBERS)
    slowest = []
    for kind in DISK_KINDS:
        count, total, longest, at = (disk[kind][name] for name in DISK_VALUES)
        if count is None or total is None or (longest is None) != (at is None) or (longest is None) != (count == 0):
            return True
        if longest is None:
            if total:
                return True
        elif longest > total or at > length_ms:
            return True
        slowest.append(longest or 0)
    if slow is None or slow * 1000 > length_ms + 1000 or (slow > 0) != (max(slowest) >= DISK_SLOW_MS):
        return True
    if (stall is None) != (stall_at is None):
        return True
    return stall is not None and stall + stall_at > length_ms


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
    if not isinstance(answer, dict) or set(answer) != KEYS:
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
    disk: dict[str, Any] | None = None,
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
        **({} if disk is None else {"disk": disk}),
    }


def disk_wait(left: float | None) -> float:
    """How long to wait for the disk record with `left` seconds before the VM goes (None: no lifetime)."""
    return DISK_TIMEOUT if left is None else min(DISK_TIMEOUT, left - DISK_MARGIN)


async def _disk_of(
    shell: Shell, log: Callable[[str], None], job_id: str, timeline: Timeline, wait: float
) -> dict[str, Any] | None:
    """The disk record of the job whose timeline was read; None (logged with the reason) without one."""
    try:
        if wait <= 0:
            found: dict[str, Any] | str = "no_time"
        else:
            async with asyncio.timeout(wait + SHELL_SLACK):  # also when the shell outlives its own time limit
                result = await shell(disk_argv(job_id), stdin=None, timeout=wait, limit=DISK_LIMIT)
            found = parse_disk(result, timeline)
    except Exception as error:  # the timeline counts without it
        found = f"error_{type(error).__name__}"
    if isinstance(found, str):
        log(f"runner.workvm job_disk_missing job_id={job_id} reason={found}")
        return None
    return found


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
    with_disk: bool = False,
    left: Callable[[], float | None] = lambda: None,
    aside: Callable[[Coroutine[Any, Any, bool]], None] | None = None,
) -> Timeline | None:
    """Read the ended job's timeline, and with `with_disk` its disk record, and hand both to `report` (module
    docstring); never raises. `left`: the seconds before the VM goes, asked once the timeline is there. `aside` takes
    the step with the disk record, the handing over included, and runs it beside the caller's work."""
    if report is None:
        return None
    try:
        found = await fetch(shell, job_id)
    except Exception as error:  # the VM went away or the shell failed: no timeline for this job
        found = f"error_{type(error).__name__}"
    if isinstance(found, str):
        log(f"runner.workvm job_memory_missing job_id={job_id} reason={found}")
        return None
    timeline = found

    async def hand_over() -> bool:
        disk = await _disk_of(shell, log, job_id, timeline, disk_wait(left())) if with_disk else None
        body = item(
            timeline,
            disk,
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
            return False
        return True

    if with_disk and aside is not None:
        aside(hand_over())
        return timeline
    return timeline if await hand_over() else None
