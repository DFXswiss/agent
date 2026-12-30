"""What the database's processes and the machine did during one slow statement (#2752): a recording that only prints.

A statement's own time does not say what it waited for. `ServerWatch` looks at the server from outside, about every
`BEAT_SECONDS` on a thread and a connection of its own, and keeps the last seconds:

- per process of the server (`pg_stat_activity`, autovacuum and the checkpointer included) its state and wait event;
- per process, from `/proc`, its time on a core, its time waiting for one (`schedstat`) and the bytes it read from and
  wrote to the disk (`io`), where the server runs on this machine and the test may read them;
- the machine's cores: busy, waiting for the disk, stolen by the host (`/proc/stat`), and this process's own time.

`line` says what lay between the start and the end of a statement. What is neither on a core nor waiting for one was
asleep: on the disk, on a lock or on the other side of the connection, which the wait events tell apart. The largest gap
between two samples shows a stop of the whole machine, which holds the watch as well.

The statement budget (`tests/platform/hub/statement_budget.py`) names every hub statement over the maximum by the record
the hub's timing writes. The watch is a filter of the same logger and lets every record through; its thread adds the
line of that span at the next beat, so the recording lengthens no statement.

PostgreSQL adds a backend's own counters to `pg_stat_io` and `pg_stat_wal` only after its transaction, so they are no
figure of one statement: `totals` reads them around a whole pass. A failure of the watch is a line of its own and never
one of the test. A statement of its own costs the server well below 1 ms per beat.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections import Counter, deque
from collections.abc import Callable
from itertools import pairwise
from pathlib import Path
from typing import Any, NamedTuple

import psycopg

from agent_hub.http import timing
from tests.platform.hub import statement_budget

BEAT_SECONDS = 0.01
KEPT = 1_000
"""Samples kept, about ten seconds: few enough objects that they do not lengthen this process's garbage collection."""
RECORDED_SECONDS = 0.050
"""A statement that took longer gets its line."""
PROC = Path("/proc")
TICKS = os.sysconf("SC_CLK_TCK")
ACTIVITY = (
    "SELECT pid, backend_type, state, wait_event_type, wait_event, coalesce(left(query, 60), '')"
    " FROM pg_catalog.pg_stat_activity WHERE pid <> pg_catalog.pg_backend_pid()"
)
TOTALS = (
    "SELECT backend_type || ' reads', sum(reads), sum(read_time) FROM pg_catalog.pg_stat_io GROUP BY backend_type"
    " UNION ALL SELECT backend_type || ' writes', sum(writes), sum(write_time) FROM pg_catalog.pg_stat_io"
    " GROUP BY backend_type"
    " UNION ALL SELECT backend_type || ' fsyncs', sum(fsyncs), sum(fsync_time) FROM pg_catalog.pg_stat_io"
    " GROUP BY backend_type"
    " UNION ALL SELECT 'WAL writes', wal_write, wal_write_time FROM pg_catalog.pg_stat_wal"
    " UNION ALL SELECT 'WAL syncs', wal_sync, wal_sync_time FROM pg_catalog.pg_stat_wal"
    " UNION ALL SELECT 'WAL KiB', wal_bytes / 1024, 0 FROM pg_catalog.pg_stat_wal"
)
FLUSH = "SELECT pg_catalog.pg_stat_force_next_flush()"
"""Run on the pass's own connection after the pass, then committed: the server adds the connection's counters when that
transaction ends, so they are in `TOTALS` from the commit on and not before it."""


class Used(NamedTuple):
    """What a process used so far: ms on a core, ms waiting for one, bytes read from and written to the disk (None:
    not readable)."""

    ran: float
    queued: float
    read: int | None
    written: int | None


Own = tuple[int, Used | None, Used | None]
"""The process of a statement and its figures read just before and just after it."""


class Process(NamedTuple):
    kind: str
    state: str | None
    wait: str
    query: str
    used: Used | None


class Sample(NamedTuple):
    at: float
    processes: dict[int, Process]
    cores: tuple[int, ...]
    own_ms: float


def used(pid: int) -> Used | None:
    """The figures of the server process `pid`; None where it is no process of this machine (a server in a container
    or on another host names other numbers)."""
    try:
        if not (PROC / str(pid) / "comm").read_text(encoding="utf-8").startswith("postgres"):
            return None
        ran, queued, _ = (PROC / str(pid) / "schedstat").read_text(encoding="ascii").split()
    except (OSError, ValueError):
        return None
    read = written = None
    try:
        fields = dict(line.split(": ") for line in (PROC / str(pid) / "io").read_text(encoding="ascii").splitlines())
        read, written = int(fields["read_bytes"]), int(fields["write_bytes"])
    except (OSError, ValueError, KeyError):
        pass  # only root and the server's own user may read it
    return Used(int(ran) / 1e6, int(queued) / 1e6, read, written)


def cores() -> tuple[int, ...]:
    """The ticks of all cores so far: user, nice, system, idle, iowait, irq, softirq, steal; empty when unreadable."""
    try:
        with (PROC / "stat").open(encoding="ascii") as file:
            return tuple(int(value) for value in file.readline().split()[1:9])
    except (OSError, ValueError):
        return ()


def running_tests() -> int:
    """How many processes of this machine run pytest now, the workers of pytest-xdist included."""
    found = 0
    for entry in PROC.iterdir():
        if entry.name.isdigit():
            try:
                words = (entry / "cmdline").read_bytes().split(b"\0")
            except OSError:
                continue
            found += b"python" in words[0] and any(b"pytest" in word or b"execnet" in word for word in words[1:])
    return found


def _bytes(before: int | None, after: int | None) -> str:
    return "n/a" if before is None or after is None else f"{(after - before) / 1024:.0f} KiB"


def _work(before: Used | None, after: Used | None) -> str:
    if before is None or after is None:
        return "its use of the machine n/a"
    return (
        f"ran {after.ran - before.ran:.1f} ms, waited {after.queued - before.queued:.1f} ms for a core,"
        f" disk read {_bytes(before.read, after.read)}, written {_bytes(before.written, after.written)}"
    )


def _cores(first: tuple[int, ...], last: tuple[int, ...]) -> str:
    if not first or not last:
        return "cores n/a"
    spent = [(after - before) * 1000 / TICKS for before, after in zip(first, last, strict=True)]
    busy = spent[0] + spent[1] + spent[2] + spent[5] + spent[6]
    return (
        f"{os.cpu_count()} cores busy {busy:.0f} ms, idle {spent[3]:.0f} ms, waiting for the disk {spent[4]:.0f} ms,"
        f" stolen {spent[7]:.0f} ms"
    )


class ServerWatch(logging.Filter):
    """The recording of the module docstring; `lines` holds what it said so far. `disk_ms` gives the slowest read of a
    disk probe outside the database between two times (`time.perf_counter`), where the test has one."""

    def __init__(self, params: dict[str, Any], disk_ms: Callable[[float, float], float] | None = None) -> None:
        super().__init__()
        self.lines: list[str] = []
        self._disk_ms = disk_ms
        self._caught: deque[tuple[str, float, float]] = deque()
        self._samples: deque[Sample] = deque(maxlen=KEPT)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._connection = psycopg.connect(**params, autocommit=True)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        timing.LOG.addFilter(self)

    def close(self) -> None:
        timing.LOG.removeFilter(self)
        self._stop.set()
        self._thread.join()
        self._tell()
        self._connection.close()

    def _run(self) -> None:
        while not self._stop.wait(BEAT_SECONDS):
            try:
                self.sample()
                self._tell()
            except (OSError, psycopg.Error) as error:
                self.lines.append(f"the watch of the server ended: {type(error).__name__}")
                return

    def _tell(self) -> None:
        """The lines of the statements the guard named since the last call."""
        while self._caught:
            self.lines.append(self.line(*self._caught.popleft()))

    def sample(self) -> None:
        """One look at the server and the machine now."""
        with self._lock:
            rows = self._connection.execute(ACTIVITY).fetchall()
            processes = {
                pid: Process(kind, state, f"{of}/{event}" if event else "none", " ".join(query.split()), used(pid))
                for pid, kind, state, of, event, query in rows
            }
            self._samples.append(Sample(time.perf_counter(), processes, cores(), time.process_time() * 1000))

    def totals(self) -> dict[str, tuple[float, float]]:
        """The server's counters so far: how often (or how much) and the ms of it, by name."""
        with self._lock:
            rows = self._connection.execute(TOTALS).fetchall()
        return {name: (float(count or 0), float(ms or 0)) for name, count, ms in rows}

    def filter(self, record: logging.LogRecord) -> bool:
        """Keeps the span of a statement the guard counts for `_tell`; every record passes."""
        ended = time.perf_counter()
        args = record.args
        if statement_budget.slow(record) and isinstance(args, tuple) and len(args) > 3 and isinstance(args[1], float):
            self._caught.append((f"guard: {args[3]}", ended - args[1] / 1000, ended))
        return True

    def line(self, name: str, begun: float, ended: float, own: Own | None = None) -> str:
        """What the server and the machine did from `begun` to `ended` (`time.perf_counter`), called right after the
        statement. Without `own` every process that was at work is named alike."""
        try:
            return self._line(name, begun, ended, own)
        except Exception as error:  # a recording never decides a test
            return f"{name} {(ended - begun) * 1000:.1f} ms: not recorded ({type(error).__name__})"

    def _line(self, name: str, begun: float, ended: float, own: Own | None) -> str:
        self.sample()  # one after the end, so the span lies between two samples
        kept = list(self._samples)
        before = [sample for sample in kept if sample.at <= begun][-1:]
        after = [sample for sample in kept if sample.at >= ended][:1]
        inside = [sample for sample in kept if begun < sample.at < ended]
        span = [*before, *inside, *after]
        first, last = span[0], span[-1]
        gap = max((later.at - earlier.at for earlier, later in pairwise(span)), default=0.0)
        held = [
            min(end, ended) - max(start, begun)
            for start, end in list(statement_budget.COLLECTIONS)
            if end > begun and start < ended
        ]
        parts = [f"{name} {(ended - begun) * 1000:.1f} ms"]
        if own is not None:
            pid, started, stopped = own
            parts.append(f"its process {_work(started, stopped)}, waits {self._waits(inside, pid)}")
        others = []
        for pid, process in last.processes.items():
            earlier = first.processes.get(pid)
            if (own is not None and pid == own[0]) or process.used is None:
                continue
            start = earlier.used if earlier is not None else Used(0, 0, 0, 0)
            if start is not None and (process.used.ran - start.ran >= 1 or process.used.read != start.read):
                query = f" ({process.query})" if process.query else ""
                others.append(f"{process.kind}{query} {_work(start, process.used)}, waits {self._waits(inside, pid)}")
        parts.append("other server processes: " + (" | ".join(others) or "none at work"))
        parts.append(
            f"machine in the {(last.at - first.at) * 1000:.0f} ms of the samples: {_cores(first.cores, last.cores)}"
        )
        paused = sum(held) * 1000
        parts.append(f"this process {last.own_ms - first.own_ms:.0f} ms, its garbage collection {paused:.1f} ms")
        parts.append(f"{running_tests()} pytest processes, largest gap of {len(inside)} samples {gap * 1000:.0f} ms")
        if self._disk_ms is not None:
            parts.append(f"slowest disk probe {self._disk_ms(begun, ended):.1f} ms")
        parts.append(statement_budget.pressure())
        return "; ".join(parts)

    @staticmethod
    def _waits(samples: list[Sample], pid: int) -> str:
        """How many samples met the process in which wait event while active, a process of the server's own always."""
        seen = Counter(
            found.wait
            for sample in samples
            if (found := sample.processes.get(pid)) is not None and found.state in ("active", None)
        )
        return ", ".join(f"{wait} {count}" for wait, count in seen.most_common()) or "not sampled"


def difference(before: dict[str, tuple[float, float]], after: dict[str, tuple[float, float]]) -> str:
    """What changed between two `totals`."""
    changed = []
    for name, (count, ms) in sorted(after.items()):
        count_before, ms_before = before.get(name, (0.0, 0.0))
        if count > count_before:
            changed.append(f"{name} {count - count_before:.0f} in {ms - ms_before:.1f} ms")
    return ", ".join(changed) or "nothing"
