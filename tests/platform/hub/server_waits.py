"""What the test server and the machine did during one slow hub statement: the cause a red run names.

The statement guard (`tests/platform/hub/statement_budget.py`) fails a test on every hub statement over the maximum. The
statement's own time does not say what it waited for, and the shares of the last 10 s the guard adds do not either. So
every test process with a test server has a sampler: a process of its own (`Watch`) with one connection that looks at
the server and at the machine every `BEAT_SECONDS` and keeps the last samples (`Sampler`):

- each process of the server at work, with its wait event and, for a lock, the processes that hold it;
- how much WAL the server wrote so far, and how many WAL syncs it counted with their time;
- the machine's stall times (`/proc/pressure`, the running totals and not the averages), the time the host took its CPUs
  away (`steal`), and per disk the finished writes and flushes with their time (`/proc/diskstats`).

For a slow statement `Sampler.waits` reads what lay between its start and its end. The line names

- `cause=` the largest part of the statement's time, and every wait event with its milliseconds. `disk`: its process, or
  the one it waited behind, was in a read, write or sync of a file. The server does not name the holder of a lock of its
  own (`LWLock`): while it waits for one and any other process is in such a wait, the cause is `lock~disk`, and the
  stall times beside it show whether the disk was behind it. `lock`: it waited for a lock and none of that was seen.
  `cpu`: it was at work and waited for nothing, so it ran or waited for a CPU, which `cpu_some` and `steal` tell apart.
  `client`: the server had nothing to do for it, so the time was spent in the test's process. `sleep`: a sleep on
  purpose. `unsampled`: no sample was taken, because the machine or the test's process stood still, or the sampler
  failed: then the line names its last failure;
- `wal`: what the whole server wrote into its log in that time and the syncs it counted until a second after the end (a
  process adds its counters at most once per second), or until the line is read where that is sooner: then the last
  ones can be missing. A long sync of a few kB is the disk's, not the statement's;
- `stalls` and `disk`: the same span as the machine saw it, below the server.

A wait event is a sample: a wait shorter than a beat can be missed, and a part is exact to about one beat. It decides
nothing and exempts nothing: the statement fails its test whatever the line says, and a server the sampler cannot reach
reads as `unsampled`. It reads the functions below the server's statistics views, so a lock a test takes on such a view
does not hold it.

It is a process of its own because tests measure theirs: they replace `execute` of psycopg for the whole process and
count the statements, bound its memory (`tracemalloc`) or compare its open files and threads. In the test's process
there are only the two pipes to the sampler, and nothing runs there but for a slow statement.

`ServerWatch` (`tests/platform/hub/monitoring/server_watch.py`) records one test's statements over 50 ms with every
process of the server, for whoever looks into that test. This one runs beside every test, so it reads only the processes
at work, and its result is one line of the failure.
"""

from __future__ import annotations

import contextlib
import json
import os
import select
import subprocess
import sys
import threading
from collections import defaultdict, deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import Any, NamedTuple, TextIO

import psycopg

from tests.platform.hub.io_figures import TEST_POSTGRES

BEAT_SECONDS = 0.02
GAP_SECONDS = 3 * BEAT_SECONDS
"""A sample speaks for at most this much time before it; more between two samples is `unsampled`."""
KEPT = 1_500
"""Samples kept, about 30 seconds."""
LATE_SECONDS = 1.0
"""How long after a statement's end a process may add the counters of its WAL syncs (`PGSTAT_MIN_INTERVAL`)."""
RETRY_SECONDS = 1.0
MARKS = 1_000
"""Slow statements the sampler keeps for a line that is not read yet."""
ANSWER_SECONDS = 10.0
"""How long the test's process waits for its sampler: at its start, to hand over a statement and for a line.
Then it goes on without it."""
ROOT = Path(__file__).resolve().parents[3]
PROC = Path("/proc")
CAUSES = {"IO": "disk", "Lock": "lock", "LWLock": "lock", "Client": "client", "Timeout": "sleep"}
"""The cause a kind of wait event stands for; any other kind stands for itself."""
SECTOR_KB = 0.5
LOG_WRITES = frozenset({"io/walwrite", "io/walsync"})
"""The waits of the process that writes the log or syncs it, in lower case: PostgreSQL 17 writes them `WalWrite` and
`WalSync`. Other waits for a file of the log (`WALRead`) say nothing about the lock on its write."""
LOOK = (
    "SELECT pg_catalog.pg_wal_lsn_diff(pg_catalog.pg_current_wal_insert_lsn(), '0/0')::bigint,"
    " w.wal_sync, CASE WHEN pg_catalog.current_setting('track_wal_io_timing')::bool THEN w.wal_sync_time END,"
    " coalesce((SELECT pg_catalog.json_agg(pg_catalog.json_build_array("
    "a.pid, a.wait_event_type || '/' || a.wait_event,"
    " CASE WHEN a.wait_event_type = 'Lock' THEN pg_catalog.pg_blocking_pids(a.pid) END))"
    " FROM pg_catalog.pg_stat_get_activity(NULL) a WHERE a.pid <> pg_catalog.pg_backend_pid()"
    " AND a.state IS DISTINCT FROM 'idle' AND a.wait_event_type IS DISTINCT FROM 'Activity'), '[]'::json)"
    " FROM "
)
SYNCS = "pg_catalog.pg_stat_get_wal() w"
SYNCS_18 = (
    "(SELECT pg_catalog.sum(i.fsyncs)::bigint AS wal_sync, pg_catalog.sum(i.fsync_time) AS wal_sync_time"
    " FROM pg_catalog.pg_stat_get_io() i WHERE i.object = 'wal' AND i.context = 'normal') w"
)
"""Where the server counts its WAL syncs: PostgreSQL 18 moved them from `pg_stat_wal` to `pg_stat_io`."""


def look_at(version: int) -> str:
    """One look at the server: the WAL position in bytes, the counted WAL syncs with their ms (NULL where the
    server does not time them), and each process at work; for a server of `version` (`server_version_num`)."""
    return LOOK + (SYNCS_18 if version >= 180_000 else SYNCS)


class Disk(NamedTuple):
    """The running figures of one disk: finished writes, their kB and ms, finished flushes and their ms; and the
    requests in flight now."""

    writes: int
    written_kb: float
    write_ms: int
    flushes: int
    flush_ms: int
    in_flight: int


class Machine(NamedTuple):
    """The running totals of the machine in ms (`stalls`, by name) and of its disks."""

    stalls: Mapping[str, float]
    disks: Mapping[str, Disk]


class Process(NamedTuple):
    """A process of the server at work: its wait event as `<type>/<event>` (None: it waits for nothing) and, for a
    lock, the processes in front of it."""

    wait: str | None
    behind: tuple[int, ...] = ()


class Sample(NamedTuple):
    at: float
    processes: Mapping[int, Process]
    wal_bytes: int
    machine: Machine


class Syncs(NamedTuple):
    """The WAL syncs the server had counted at `at`, and their ms (None: the server does not time them)."""

    at: float
    number: int
    ms: float | None


def _lines(path: Path) -> list[str]:
    """The lines of a file of the machine; none where it cannot be read."""
    with contextlib.suppress(OSError):
        return path.read_text(encoding="ascii").splitlines()
    return []


def _total(lines: Iterable[str], kind: str) -> float | None:
    """The ms of the running total of the line `kind` of a pressure file."""
    with contextlib.suppress(ValueError):
        for line in lines:
            fields = line.split()
            if fields and fields[0] == kind and fields[-1].startswith("total="):
                return int(fields[-1].removeprefix("total=")) / 1000
    return None


def _steal(lines: list[str]) -> float | None:
    """The ms the host took the CPUs of this machine away, all of them together."""
    with contextlib.suppress(ValueError, IndexError):
        return int(lines[0].split()[8]) * 1000 / os.sysconf("SC_CLK_TCK")
    return None


def _disks(lines: Iterable[str]) -> dict[str, Disk]:
    """The disks of the machine; a partition, a loop or memory device and a mapped one, whose requests its disk counts
    as well, is none."""
    found: dict[str, Disk] = {}
    with contextlib.suppress(ValueError, IndexError):
        for line in lines:
            field = line.split()
            name = field[2]
            if name.startswith(("loop", "ram", "zram", "dm-", "sr", "md")) or any(
                name.startswith(disk) for disk in found
            ):
                continue
            found[name] = Disk(
                writes=int(field[7]),
                written_kb=int(field[9]) * SECTOR_KB,
                write_ms=int(field[10]),
                flushes=int(field[18]),
                flush_ms=int(field[19]),
                in_flight=int(field[11]),
            )
    return found


def machine(root: Path = PROC) -> Machine:
    """The machine now; what cannot be read is left out."""
    io = _lines(root / "pressure" / "io")
    stalls = {
        "io_some": _total(io, "some"),
        "io_full": _total(io, "full"),
        "cpu_some": _total(_lines(root / "pressure" / "cpu"), "some"),
        "steal": _steal(_lines(root / "stat")),
    }
    return Machine({name: ms for name, ms in stalls.items() if ms is not None}, _disks(_lines(root / "diskstats")))


def cause_of(processes: Mapping[int, Process], pid: int, seen: frozenset[int] = frozenset()) -> tuple[str, str]:
    """What the process `pid` waited for in a sample, with what the process in front of it waited for (`<`, or `~` where
    the server does not name that process), and the cause that is (module docstring)."""
    found = processes.get(pid)
    if found is None:
        return "idle", "client"
    if found.wait is None:
        return "none", "cpu"
    kind = found.wait.partition("/")[0]
    if kind == "LWLock":
        return _behind_a_light_lock(processes, found.wait)
    holders = [holder for holder in found.behind if holder not in seen]
    if holders:
        front, cause = cause_of(processes, holders[0], seen | {pid})
        return f"{found.wait}<{front}", cause if cause in ("disk", "lock~disk") else "lock"
    return found.wait, CAUSES.get(kind, kind.lower())


def _behind_a_light_lock(processes: Mapping[int, Process], wait: str) -> tuple[str, str]:
    """`cause_of` a process that waits for a lock inside the server, whose holder the server does not name. The lock on
    the write of the log is held by the process that writes it (`<`). For any other one, a process that waits for the
    disk at the same moment is only seen beside it and not known as the holder (`~`)."""
    disk = sorted(other.wait for other in processes.values() if other.wait and other.wait.startswith("IO/"))
    log = [other for other in disk if other.lower() in LOG_WRITES]
    if wait == "LWLock/WALWrite" and log:
        return f"{wait}<{log[0]}", "disk"
    return (f"{wait}~{disk[0]}", "lock~disk") if disk else (wait, "lock")


def parts(
    samples: Iterable[Sample], pid: int, begun: float, ended: float
) -> tuple[dict[str, float], dict[str, float], int, float]:
    """The seconds of the span by cause and by wait event, the number of samples in it, and the longest time between
    two of them. Each sample speaks for the time since the one before it, the last one also for the rest."""
    causes: defaultdict[str, float] = defaultdict(float)
    waits: defaultdict[str, float] = defaultdict(float)
    inside = [sample for sample in samples if begun < sample.at <= ended]
    if not inside:
        return {"unsampled": ended - begun}, {}, 0, ended - begun
    longest = 0.0
    edge = begun
    for at, sample in [*((sample.at, sample) for sample in inside), (ended, inside[-1])]:
        span = at - edge
        longest = max(longest, span)
        known = min(span, GAP_SECONDS)
        wait, cause = cause_of(sample.processes, pid)
        causes[cause] += known
        waits[wait] += known
        if span > known:
            causes["unsampled"] += span - known
        edge = at
    return dict(causes), dict(waits), len(inside), longest


def _ms(seconds: float) -> str:
    return f"{seconds * 1000:.0f}ms"


def _largest(spent: Mapping[str, float]) -> list[tuple[str, float]]:
    return sorted(spent.items(), key=lambda item: item[1], reverse=True)


def _machine_text(before: Machine, after: Machine) -> str:
    stalls = [f"{name}={ms - before.stalls[name]:.0f}ms" for name, ms in after.stalls.items() if name in before.stalls]
    text = f"stalls {' '.join(stalls) or 'n/a'}"
    for name, now in after.disks.items():
        then = before.disks.get(name)
        if then is None or (now[:5] == then[:5] and not now.in_flight):
            continue
        text += (
            f"; disk {name} writes={now.writes - then.writes}/{now.written_kb - then.written_kb:.0f}kB"
            f"/{now.write_ms - then.write_ms}ms flushes={now.flushes - then.flushes}/{now.flush_ms - then.flush_ms}ms"
            f" in_flight={now.in_flight}"
        )
    return text


@dataclass(frozen=True)
class Waits:
    """What `Sampler.waits` found for one statement, put into words when the line is read: until then the server
    counts the syncs of the statement's last second."""

    sampler: Sampler
    pid: int
    begun: float
    ended: float
    samples: tuple[Sample, ...]
    """From the last sample before the start to the last one before the end."""
    after: Machine
    """The machine right after the end."""

    def text(self) -> str:
        causes, waits, count, longest = parts(self.samples, self.pid, self.begun, self.ended)
        (cause, seconds), *_ = _largest(causes)
        named = " ".join(f"{wait}={_ms(spent)}" for wait, spent in _largest(waits))
        text = (
            f"cause={cause} {_ms(seconds)} of {_ms(self.ended - self.begun)}"
            f" [{named or 'none seen'}; {count} samples, longest gap {_ms(longest)}]"
        )
        if "unsampled" in causes and self.sampler.failure:
            text += f"; the sampler's last failure: {self.sampler.failure}"
        if not self.samples:
            return text
        first, last = self.samples[0], self.samples[-1]
        return (
            f"{text}; wal {(last.wal_bytes - first.wal_bytes) / 1024:.0f}kB"
            f" {self.sampler.synced(self.begun, self.ended)}; {_machine_text(first.machine, self.after)}"
        )


class Sampler:
    """The connection and the thread of the sampler's process. A connection that broke is opened again, and so is one
    whose sample failed for any other reason: the thread ends with its process alone."""

    def __init__(self, url: str) -> None:
        self.failure: str | None = None
        """The class of the last error that ended a connection."""
        self.samples: deque[Sample] = deque(maxlen=KEPT)
        self.syncs: deque[Syncs] = deque(maxlen=KEPT)
        """One entry per change of the server's count."""
        self.server: tuple[str, int] | None = None
        """The host and the port of the server it looks at: a statement of another server is not explained."""
        self._url = url
        self._stop = threading.Event()
        self.tried = threading.Event()
        """The first connection is open, or failed."""
        self.thread = threading.Thread(target=self._run, name="server-waits", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.thread.join(timeout=5)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                with psycopg.connect(
                    self._url, autocommit=True, connect_timeout=3, options="-c statement_timeout=2000"
                ) as connection:
                    self.server = (connection.info.host, connection.info.port)
                    self.tried.set()
                    while not self._stop.wait(BEAT_SECONDS):
                        self.look(connection)
            except Exception as error:  # a thread that died would leave every later line without its cause
                self.failure = type(error).__name__
            self.tried.set()
            self._stop.wait(RETRY_SECONDS)

    def look(self, connection: psycopg.Connection[Any]) -> None:
        """Take one sample."""
        row = connection.execute(look_at(connection.info.server_version)).fetchone()
        assert row is not None
        at, (wal_bytes, number, ms, processes) = perf_counter(), row
        found = {pid: Process(wait, tuple(behind or ())) for pid, wait, behind in processes}
        self.samples.append(Sample(at, found, wal_bytes, machine()))
        if not self.syncs or self.syncs[-1].number != number:
            self.syncs.append(Syncs(at, number, ms))

    def synced(self, begun: float, ended: float) -> str:
        """The WAL syncs the server counted from the start of a statement until `LATE_SECONDS` after its end."""
        counted = list(self.syncs)
        before = [entry for entry in counted if entry.at <= begun][-1:]
        until = [entry for entry in counted if entry.at <= ended + LATE_SECONDS][-1:]
        if not before or not until:
            return "syncs=n/a"
        first, last = before[0], until[0]
        spent = "n/a" if first.ms is None or last.ms is None else f"{last.ms - first.ms:.1f}ms"
        return f"syncs={last.number - first.number}/{spent}"

    def waits(self, server: tuple[str, int], pid: int, begun: float, ended: float) -> Waits | None:
        """What the statement of the process `pid` of `server` between the two times (`time.perf_counter`, one clock for
        every process of the machine) waited for; None for one of another server."""
        if server != self.server:
            return None
        kept = [sample for sample in list(self.samples) if sample.at <= ended]
        start = max((index for index, sample in enumerate(kept) if sample.at <= begun), default=0)
        return Waits(self, pid, begun, ended, tuple(kept[start:]), machine())


def serve(url: str, requests: TextIO, answers: TextIO) -> None:
    """The sampler's process: it says once that it looks at the server, then takes one request per line until its test's
    process closes the pipe or ends. `[number, host, port, pid, begun, ended]` keeps a statement right after its end;
    `[number]` is answered with its text."""
    sampler = Sampler(url)
    kept: dict[int, Waits | None] = {}
    try:
        sampler.tried.wait(ANSWER_SECONDS / 2)
        print("ready", file=answers, flush=True)
        for line in requests:
            number, *statement = json.loads(line)
            if statement:
                host, port, pid, begun, ended = statement
                kept[number] = sampler.waits((host, port), pid, begun, ended)
                if len(kept) > MARKS:
                    del kept[next(iter(kept))]
                continue
            if number not in kept:
                text = _nothing(f"dropped for {MARKS} later statements")
            elif found := kept[number]:
                text = found.text()
            else:
                text = _nothing(f"no sample of its server; {sampler.failure or 'no failure'}")
            print(json.dumps(text), file=answers, flush=True)
    finally:
        sampler.stop()


def _nothing(reason: str) -> str:
    return f"cause=unsampled [{reason}]"


PROGRAM = "from tests.platform.hub import server_waits; server_waits.main()"


class Watch:
    """The sampler of this test process: its process and the pipes to it. Nothing here fails a test or holds it for
    good: neither pipe blocks, and a sampler that takes or gives no whole line within `ANSWER_SECONDS` is ended. One
    that is gone is named in the line."""

    def __init__(self, url: str) -> None:
        self.process = subprocess.Popen(
            [sys.executable, "-c", PROGRAM],
            cwd=ROOT,
            env={**os.environ, TEST_POSTGRES: url},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,  # no signal to the group of the test's process reaches it
            bufsize=0,
        )
        assert self.process.stdin is not None
        assert self.process.stdout is not None
        self._requests, self._answers = self.process.stdin.fileno(), self.process.stdout.fileno()
        os.set_blocking(self._requests, False)
        os.set_blocking(self._answers, False)
        self._owner = os.getpid()
        self._lock = threading.Lock()
        self._number = 0
        self._stopped = False
        self._answer()

    def mark(self, connection: psycopg.Connection[Any], seconds: float, ended: float) -> Marked | None:
        """Let the sampler keep the statement of `connection` that took `seconds` until `ended`
        (`time.perf_counter`); None for a connection that is gone and in a fork of the test's process."""
        try:
            info = connection.info
            pid, host, port = info.backend_pid, info.host, info.port
        except psycopg.Error:
            return None
        if not pid or os.getpid() != self._owner:
            return None
        with self._lock:
            self._number += 1
            self._send([self._number, host, port, pid, ended - seconds, ended])
            return Marked(self, self._number)

    def read(self, number: int) -> str:
        with self._lock:
            self._send([number])
            line = self._answer()
        return str(json.loads(line)) if line else _nothing(f"the sampler ended with {self.process.poll()}")

    def stop(self) -> None:
        assert self.process.stdin is not None
        assert self.process.stdout is not None
        with self._lock:
            self._stopped = True  # another file may take the numbers of the closed pipes
            with contextlib.suppress(OSError):
                self.process.stdin.close()
            self._end(patience=ANSWER_SECONDS)
            self.process.stdout.close()

    def _send(self, request: list[object]) -> None:
        """Write the line of a request, none after `stop`; one that is not taken in time ends the sampler."""
        if self._stopped:
            return
        left = json.dumps(request).encode() + b"\n"
        deadline = perf_counter() + ANSWER_SECONDS
        with contextlib.suppress(OSError):  # the sampler is gone, or stopped: `read` says so
            while left:
                if not _ready(self._requests, select.POLLOUT, deadline):
                    self._end()
                    return
                left = left[os.write(self._requests, left) :]

    def _answer(self) -> str:
        """The next line of the sampler; empty when it is gone or stopped. One that is late, or whole only in part, ends
        the sampler, so that no later line gets its answer."""
        if self._stopped:
            return ""
        found = b""
        deadline = perf_counter() + ANSWER_SECONDS
        with contextlib.suppress(OSError):
            while not found.endswith(b"\n"):
                if not _ready(self._answers, select.POLLIN, deadline):
                    self._end()
                    return ""
                part = os.read(self._answers, 65_536)
                if not part:  # it closed its end: it is about to end
                    self._end(patience=1.0)
                    return ""
                found += part
        return found.decode()

    def _end(self, patience: float = 0.0) -> None:
        """Wait for the sampler's own end for `patience` seconds, then end it."""
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.process.wait(timeout=patience)
            return
        self.process.kill()
        self.process.wait()


def _ready(descriptor: int, event: int, deadline: float) -> bool:
    """Whether the pipe can be read or written before `deadline`; its other end closed counts as ready."""
    poll = select.poll()
    poll.register(descriptor, event)
    return bool(poll.poll(max(0.0, deadline - perf_counter()) * 1000))


@dataclass(frozen=True)
class Marked:
    """A slow statement the sampler keeps; its text is asked for when the line is read."""

    watch: Watch
    number: int

    def text(self) -> str:
        return self.watch.read(self.number)


_RUNNING: list[Watch] = []


def main() -> None:
    """The program of the sampler's process (`Watch`)."""
    serve(os.environ[TEST_POSTGRES], sys.stdin, sys.stdout)


def start() -> None:
    """Start the sampler of this test process, once, where there is a test server."""
    url = os.environ.get(TEST_POSTGRES)
    if not _RUNNING and url:
        _RUNNING.append(Watch(url))


def stop() -> None:
    """End the sampler of this process at the end of the run."""
    while _RUNNING:
        _RUNNING.pop().stop()


def of(connection: psycopg.Connection[Any], seconds: float, ended: float) -> Marked | None:
    """`Watch.mark` of this process's sampler; None without one."""
    return _RUNNING[0].mark(connection, seconds, ended) if _RUNNING else None
