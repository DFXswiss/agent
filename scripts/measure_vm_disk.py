#!/usr/bin/env python3
# agent-resources: cpus=1
"""Where a slow flush of a work or test VM spends its time: every value over the bound with its moment and its layer.

Run it as root inside the VM (`python3 scripts/measure_vm_disk.py --out DIR`). It needs nothing but the work image:
Python, `bpftrace` and, for `--database`, the PostgreSQL 16 of the image. The results go into `DIR`, which must be new
or empty, or into a new directory below /var/tmp: the script deletes nothing it did not make in the same run.

The database of a test run lies on the task volume: ext4 on dm-crypt on a loop device on a file of the VM's root file
system on the VM's virtual disk, which is a file of the device below (docs/platform/spec/13-work-vm.md section 5).
One probe per layer writes 8 KiB over a file written before and calls `fdatasync`, as a commit does with the
write-ahead log:

- `volume`: the task volume, all layers.
- `root`: the root file system, without dm-crypt and the loop device.
- `boot`: the small file system on the same virtual disk that nothing else writes to.

Beside them `bpftrace` reports each step that took over `--trace-ms`:

- `disk`: a request of the virtual disk from its issue to its completion - the time below the VM.
- `layer`: the same of a device the VM makes itself, such as the loop device of the task volume - time inside the VM,
  which holds the time of the requests of the virtual disk it waits for.
- `queue`: a request before its last issue - the time in the VM's own queue, also of one the device had refused, as
  one value however often it did.
- `journal`: a commit of a file system's journal.
- `sync`: a file's `fsync` in ext4, with the process that called it (the loop device's worker is `kworker` or `loop`).

A separate process sleeps 2 ms at a time (`pause`): a gap there means the VM itself did not run. `--database` starts a
cluster with PostgreSQL's defaults (`fsync`, `synchronous_commit` and `full_page_writes` on) and inserts one row at a
time with `pgbench`; the probes rest meanwhile unless `--both` is given. Its value `INSERT` is the whole transaction as
the client sees it, without the wait for its turn: more than the COMMIT alone, and no figure of a statement of the hub.
`--load` writes beside it.

A request is known by its address in the kernel, which uses the address again for a later request. When that one starts
and the end of the earlier one was not seen, the kernel skipped the probe: the result counts these by device (`lost`,
beside the lines `bpftrace` itself lost) and says that the trace is incomplete, for a slow one may be among them.
`@requests` counts by device and kind of request: 0 read, 1 write, 2 flush, 3 discard.

Nothing is averaged away: the result holds the count, the median, the 99th and 99.9th percentile, the slowest value and
every single value over `--bound-ms`. The exit code is 1 when there is one, 0 otherwise, and 2 when a probe, the load,
the tracer or the database failed or an argument makes no sense: the part that failed has no result then.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import json
import math
import multiprocessing
import multiprocessing.connection
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

BLOCK = 8192
FILE_BYTES = 16 * 1024**2
"""The size of a segment of PostgreSQL's write-ahead log, written once before the measurement."""
LOAD_BLOCKS = 512
"""The MiB after which the load starts its file again."""
POSTGRES = Path("/usr/lib/postgresql/16/bin")
ATTACH_SECONDS = 8.0
"""The probes of `bpftrace` are attached by then."""
LINES_SECONDS = 1.0
"""`bpftrace` has printed the lines of the measurement by then: told to end, it drops those that still wait."""
END_SECONDS = 60.0
"""`bpftrace` has written its figures and ended by then."""
LOST = re.compile(r"@lost\[(\d+), (\d+)\]: (\d+)|Lost (\d+) events")
STOPS = (signal.SIGTERM, signal.SIGINT)
SETTINGS = ("fsync", "synchronous_commit", "full_page_writes", "wal_sync_method", "shared_buffers", "max_wal_size")

TRACE = r"""
rawtracepoint:block_rq_insert { @insert[arg0] = nsecs; }
rawtracepoint:block_rq_merge { delete(@insert[arg0]); delete(@wait[arg0]); }
rawtracepoint:block_rq_requeue { delete(@issue[arg0]); }
rawtracepoint:block_rq_issue
{
  $rq = (struct request *)arg0;
  $disk = $rq->q->disk;
  if (@issue[arg0]) {
    @lost[$disk->major, $disk->first_minor] = count();
    delete(@wait[arg0]);
  }
  $now = nsecs;
  @issue[arg0] = $now;
  // a request the device refuses is issued again: it has waited since its first insert or issue, with its first size
  if (!@wait[arg0]) {
    @wait[arg0] = @insert[arg0] ? @insert[arg0] : $now;
    @bytes[arg0] = $rq->__data_len;
    @by[arg0] = comm;
  }
  delete(@insert[arg0]);
}
// a device may answer a request in parts: `arg2` bytes now, and it ends with the last of them
rawtracepoint:block_rq_complete /@issue[arg0] && arg2 >= ((struct request *)arg0)->__data_len/
{
  $rq = (struct request *)arg0;
  $disk = $rq->q->disk;
  $began = @issue[arg0];
  $queued = @wait[arg0];
  if ($began - $queued > LIMIT) {
    printf("queue %lld %lld %d:%d %d %d %s\n", $queued, $began, $disk->major, $disk->first_minor, $rq->cmd_flags,
      @bytes[arg0], @by[arg0]);
  }
  if (nsecs - $began > LIMIT) {
    printf("disk %lld %lld %d:%d %d %d -\n", $began, nsecs, $disk->major, $disk->first_minor, $rq->cmd_flags,
      @bytes[arg0]);
  }
  @requests[$disk->major, $disk->first_minor, $rq->cmd_flags & 0xff] = count();
  delete(@issue[arg0]);
  delete(@wait[arg0]);
  delete(@bytes[arg0]);
  delete(@by[arg0]);
}
tracepoint:jbd2:jbd2_start_commit { @commit[args->dev] = nsecs; }
tracepoint:jbd2:jbd2_end_commit /@commit[args->dev]/
{
  $began = @commit[args->dev];
  if (nsecs - $began > LIMIT) {
    printf("journal %lld %lld %d:%d - 0 %s\n", $began, nsecs, args->dev >> 20, args->dev & 0xfffff, comm);
  }
  @commits[args->dev >> 20, args->dev & 0xfffff] = count();
  delete(@commit[args->dev]);
}
kprobe:ext4_sync_file { @sync[tid] = nsecs; }
kretprobe:ext4_sync_file /@sync[tid]/
{
  if (nsecs - @sync[tid] > LIMIT) { printf("sync %lld %lld - - 0 %s\n", @sync[tid], nsecs, comm); }
  delete(@sync[tid]);
}
kprobe:ksys_sync { printf("syncall %lld %lld - - 0 %s\n", nsecs, nsecs, comm); }
END
{
  clear(@insert); clear(@issue); clear(@wait); clear(@bytes); clear(@by); clear(@commit); clear(@sync);
}
"""


Released = Callable[[], contextlib.AbstractContextManager[None]]


class Failed(Exception):
    """A part of the measurement did not run, so its figures would be no result."""


def moment(boot_ns: int) -> str:
    """The time of day (UTC) of a value of the clock since the start."""
    wall = time.time_ns() - (time.clock_gettime_ns(time.CLOCK_BOOTTIME) - boot_ns)
    return datetime.datetime.fromtimestamp(wall / 1e9, datetime.UTC).strftime("%H:%M:%S.%f")[:-3]


def probe(directory: Path, seconds: float, every: float, out: Path) -> None:
    path = directory / f"disk-probe-{os.getpid()}"
    values = []
    with held() as released:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with released():
                block = os.urandom(BLOCK)
                for offset in range(0, FILE_BYTES, BLOCK):
                    os.pwrite(fd, block, offset)
                os.fsync(fd)
                until = time.monotonic() + seconds
                offset = 0
                while time.monotonic() < until:
                    began = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
                    os.pwrite(fd, block, offset)
                    os.fdatasync(fd)
                    values.append((began, time.clock_gettime_ns(time.CLOCK_BOOTTIME)))
                    offset = (offset + BLOCK) % FILE_BYTES
                    time.sleep(every)
        finally:
            os.close(fd)
            path.unlink()
    out.write_text(json.dumps(values), encoding="utf-8")


def pauses(seconds: float, out: Path) -> None:
    """The gaps of a process that only sleeps: the VM did not run, or no core was free."""
    gaps = []
    until = time.monotonic() + seconds
    before = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    while time.monotonic() < until:
        time.sleep(0.002)
        now = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        if now - before > 20_000_000:
            gaps.append((before, now))
        before = now
    out.write_text(json.dumps(gaps), encoding="utf-8")


def load(directory: Path, seconds: float, mib_per_second: int) -> None:
    """A steady writer without a flush, as an install or a build beside a test."""
    path = directory / f"disk-load-{os.getpid()}"
    block = os.urandom(1024**2)
    until = time.monotonic() + seconds
    with held() as released, path.open("xb", buffering=0) as file:
        try:
            with released():
                began, written = time.monotonic(), 0
                while time.monotonic() < until:
                    file.write(block)
                    written += 1
                    if written % LOAD_BLOCKS == 0:
                        file.seek(0)
                    time.sleep(max(0.0, began + written / mib_per_second - time.monotonic()))
        finally:
            path.unlink()


@contextlib.contextmanager
def tracing(out: Path, limit_ms: int, released: Released = contextlib.nullcontext) -> Any:
    """The trace runs beside the body. Signals are held outside `released`, so none can leave the tracer behind."""
    if shutil.which("bpftrace") is None:
        yield
        return
    environment = {**os.environ, "BPFTRACE_MAX_MAP_KEYS": "65536"}
    program = TRACE.replace("LIMIT", str(limit_ms * 1_000_000))
    with out.open("wb") as file:
        tracer = subprocess.Popen(["bpftrace", "-q", "-e", program], stdout=file, stderr=file, env=environment)
        try:
            with released():
                time.sleep(ATTACH_SECONDS)
            running(tracer, out)
            yield
            with released():
                time.sleep(LINES_SECONDS)
            running(tracer, out)
        finally:
            tracer.send_signal(signal.SIGINT)
            try:
                tracer.wait(timeout=END_SECONDS)
            except subprocess.TimeoutExpired:
                tracer.kill()
                tracer.wait()
                raise
        if tracer.returncode:
            raise Failed(f"bpftrace ended with {tracer.returncode}: {said(out)}")


def running(tracer: subprocess.Popen[bytes], out: Path) -> None:
    """Without its tracer a measurement would report that nothing was slow below the VM."""
    if tracer.poll() is not None:
        raise Failed(f"bpftrace ended with {tracer.returncode} before the measurement did: {said(out)}")


def said(out: Path) -> str:
    return out.read_text(encoding="utf-8", errors="replace").strip()[-500:]


def inside(device: str) -> bool:
    """Whether the VM makes the block device `major:minor` itself (loop, dm-crypt): the kernel keeps it as virtual."""
    return "/devices/virtual/" in os.path.realpath(f"/sys/dev/block/{device}")


def request(flags: str) -> str:
    """The kind of a request from its `cmd_flags`, in the letters of the kernel's own traces."""
    if not flags.isdigit():
        return flags
    number = int(flags)
    kind = {0: "R", 1: "W", 2: "F", 3: "D"}.get(number & 0xFF, str(number & 0xFF))
    return kind + "S" * (number >> 11 & 1) + "M" * (number >> 12 & 1)


def traced(path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    events, rest = [], []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines() if path.exists() else []:
        part = line.split(None, 6)
        numbers = len(part) == 7 and all(part[at].isdigit() for at in (1, 2, 5))
        if numbers and part[0] in ("disk", "queue", "journal", "sync", "syncall"):
            kind = "layer" if part[0] == "disk" and inside(part[3]) else part[0]
            events.append(
                {"kind": kind, "began": int(part[1]), "ended": int(part[2]), "device": part[3],
                 "flags": request(part[4]), "bytes": int(part[5]), "by": part[6]}
            )  # fmt: skip
        elif line.strip():
            rest.append(line)
    return events, rest


def figures(values: list[tuple[int, int]]) -> dict[str, Any]:
    times = sorted((ended - began) / 1e6 for began, ended in values)
    if not times:
        return {"count": 0}
    return {
        "count": len(times),
        "p50": round(times[len(times) // 2], 3),
        "p99": round(times[int(len(times) * 0.99)], 3),
        "p999": round(times[int(len(times) * 0.999)], 3),
        "max": round(times[-1], 3),
        "over_50": sum(1 for value in times if value > 50),
        "over_100": sum(1 for value in times if value > 100),
    }


def explained(value: tuple[int, int], events: list[dict[str, Any]]) -> list[str]:
    """What the kernel reported during `value`, the longest first."""
    during = [event for event in events if event["began"] < value[1] and event["ended"] > value[0]]
    during.sort(key=lambda event: event["began"] - event["ended"])
    return [
        f"{event['kind']} {(event['ended'] - event['began']) / 1e6:.1f} ms {event['device']} {event['flags']}"
        f" {event['bytes']} B {event['by']}"
        for event in during[:6]
    ]


def stop(*_: object) -> None:
    """The first signal ends the program; a later one may not interrupt what it then stops and removes."""
    for number in STOPS:
        signal.signal(number, signal.SIG_IGN)
    sys.exit(2)


@contextlib.contextmanager
def held() -> Iterator[Released]:
    """SIGTERM and SIGINT wait for the end of the body: a program stopped in the middle of making or removing a cluster,
    of starting a process or of creating a file, would leave a part behind. Only below `with released():` they end the
    program at once."""
    came: list[int] = []

    def hold(number: int, _: object) -> None:
        came.append(number)

    @contextlib.contextmanager
    def released() -> Iterator[None]:
        try:
            for number in STOPS:
                signal.signal(number, stop)
            if came:
                stop()
            yield
        finally:
            for number in STOPS:
                signal.signal(number, hold)

    before = {number: signal.getsignal(number) for number in STOPS}
    try:
        for number in STOPS:
            signal.signal(number, hold)
        yield released
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)
        if came:
            stop()


def call(command: list[str], released: Released) -> str:
    """What a program says that ended well. It gets a session of its own: a Ctrl-C of the terminal reaches this program
    alone, which then ends the whole session, for `runuser` would leave the program it started behind."""
    with subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd="/", start_new_session=True
    ) as process:
        try:
            with released():
                out, error = process.communicate()
        except BaseException:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            raise
    if process.returncode:
        raise subprocess.CalledProcessError(process.returncode, command, out, error)
    return out


class Cluster:
    """A cluster with PostgreSQL's defaults, as the test setup makes it, in a new directory of its own below
    `directory`. PostgreSQL refuses root, so root runs it as `postgres`. Signals are the caller's to hold (`held`)."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.data = directory
        self.root = os.geteuid() == 0

    def run(self, *argv: str, released: Released = contextlib.nullcontext) -> str:
        command = ["runuser", "-u", "postgres", "--", *argv] if self.root else [*argv]
        while True:
            try:
                return call(command, released)
            except subprocess.CalledProcessError as error:
                # the Ctrl-C came just before the new process had its own session: it ended without having begun
                if -error.returncode not in STOPS:
                    raise

    def own(self, path: Path) -> None:
        if self.root:
            shutil.chown(path, "postgres", "postgres")

    def __enter__(self) -> Cluster:
        self.directory.mkdir(parents=True, exist_ok=True)
        try:
            self.data = Path(tempfile.mkdtemp(prefix="disk-measure-pg-", dir=self.directory))
            self.start()
        except BaseException:
            # nothing may be left, and the first failure is the one to report: a cluster that never ran cannot stop
            with contextlib.suppress(subprocess.CalledProcessError, OSError):
                self.__exit__()
            raise
        return self

    def start(self) -> None:
        self.own(self.data)
        self.run(str(POSTGRES / "initdb"), "-D", f"{self.data}/data", "-U", "postgres", "-A", "trust", "-E", "UTF8",
                 "--locale=C")  # fmt: skip
        options = f"-p 55999 -k {self.data} -c listen_addresses="
        self.run(str(POSTGRES / "pg_ctl"), "-w", "-D", f"{self.data}/data", "-l", f"{self.data}/log", "-o", options,
                 "start")  # fmt: skip
        self.sql("CREATE TABLE t (id bigserial PRIMARY KEY, v text)")

    def __exit__(self, *_: object) -> None:
        if self.data == self.directory:
            return  # no directory of its own was made, and the one given is not this program's to remove
        try:
            self.run(str(POSTGRES / "pg_ctl"), "-w", "-m", "fast", "-D", f"{self.data}/data", "stop")
        finally:
            shutil.rmtree(self.data, ignore_errors=True)

    def client(self, program: str, *argv: str, released: Released = contextlib.nullcontext) -> str:
        command = (str(POSTGRES / program), "-h", str(self.data), "-p", "55999", "-U", "postgres", *argv)
        return self.run(*command, released=released)

    def sql(self, text: str) -> str:
        return self.client("psql", "-At", "-c", text).strip()

    def inserts(
        self, seconds: float, rate: int, released: Released = contextlib.nullcontext
    ) -> list[tuple[int, int]]:
        """Began and ended of every transaction, each the INSERT of one row with its commit."""
        script = self.data / "insert.sql"
        script.write_text("INSERT INTO t (v) VALUES (repeat('x', 200));\n", encoding="utf-8")
        self.own(script)
        self.client(
            "pgbench", "-n", "-c", "1", "-R", str(rate), "-T", str(int(seconds)), "-f", str(script), "-l",
            "--log-prefix", f"{self.data}/inserts", "postgres", released=released,
        )  # fmt: skip
        offset = time.time_ns() - time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        values = []
        for file in self.data.glob("inserts.*"):
            for line in file.read_text(encoding="utf-8").splitlines():
                part = line.split()
                ended = int(part[4]) * 1_000_000_000 + int(part[5]) * 1000 - offset
                values.append((ended - (int(part[2]) - int(part[6])) * 1000, ended))
        return values


def pressure() -> dict[str, str]:
    found = {}
    for name in ("cpu", "io", "memory"):
        with contextlib.suppress(OSError):
            found[name] = Path("/proc/pressure", name).read_text(encoding="utf-8").strip().replace("\n", " | ")
    return found


def steal() -> int:
    return int(Path("/proc/stat").read_text(encoding="utf-8").splitlines()[0].split()[8])


def work(target: Callable[..., None], *args: object) -> None:
    """The body of a worker: told to stop, it still removes its file."""
    for number in STOPS:
        signal.signal(number, stop)
    target(*args)


@contextlib.contextmanager
def working(workers: dict[str, multiprocessing.Process], released: Released) -> Iterator[None]:
    """All of them run beside the body and have ended after it, whatever fails. One that failed measured nothing, or
    left the others without the load. Signals are held but for the wait for the end."""
    started = []
    try:
        for worker in workers.values():
            worker.start()
            started.append(worker)
        yield
        with released():
            for worker in started:
                multiprocessing.connection.wait([worker.sentinel])
        # a signal while the end of a worker is collected would leave it as running for good
        for worker in started:
            worker.join()
    except BaseException:
        for worker in started:
            worker.terminate()
        for worker in started:
            worker.join(1)
            while worker.is_alive():  # it was told before it listened
                worker.terminate()
                worker.join(1)
        raise
    failed = [f"{name} ended with {worker.exitcode}" for name, worker in workers.items() if worker.exitcode]
    if failed:
        raise Failed(", ".join(failed))


def measure(options: argparse.Namespace, out: Path, name: str, targets: dict[str, Path], database: Path | None) -> int:
    workers = {}
    seconds = options.seconds
    inserts: list[tuple[int, int]] = []
    trace = shutil.which("bpftrace") is not None
    cluster = Cluster(database) if database else None
    trace_file = out / f"{name}.trace"
    with (
        held() as released,
        cluster or contextlib.nullcontext(),
        tracing(trace_file, options.trace_ms, released),
    ):
        settings = {key: cluster.sql(f"SHOW {key}") for key in SETTINGS} if cluster else {}
        started, stolen = time.clock_gettime_ns(time.CLOCK_BOOTTIME), steal()
        for target, directory in targets.items():
            workers[target] = multiprocessing.Process(
                target=work, args=(probe, directory, seconds, options.every_ms / 1000, out / f"{name}.{target}.json")
            )
        workers["pause"] = multiprocessing.Process(target=work, args=(pauses, seconds, out / f"{name}.pause.json"))
        if options.load:
            workers["load"] = multiprocessing.Process(target=work, args=(load, options.load_dir, seconds, options.load))
        with working(workers, released):
            if cluster:
                inserts = cluster.inserts(seconds, options.rate, released)
        stolen = steal() - stolen
    events, rest = traced(trace_file) if trace else ([], [])
    lost: dict[str, int] = {}
    for at in filter(None, map(LOST.fullmatch, rest)):
        what = "lines" if at[4] else f"{at[1]}:{at[2]}"
        lost[what] = lost.get(what, 0) + int(at[3] or at[4])
    unexplained = "nothing over the trace's bound" if trace else "not traced, bpftrace is missing"
    found = {target: json.loads((out / f"{name}.{target}.json").read_text(encoding="utf-8")) for target in targets}
    if cluster:
        found["INSERT"] = inserts
    if empty := [target for target, values in found.items() if not values]:
        raise Failed(f"no value of {', '.join(empty)}")
    gaps = json.loads((out / f"{name}.pause.json").read_text(encoding="utf-8"))
    print(
        f"== {name}: {seconds:.0f} s from {moment(started)} UTC, load {options.load} MiB/s, {settings or 'no database'}"
    )
    print(f"   steal {stolen} ticks, pressure {pressure()}")
    slow = 0
    report: dict[str, Any] = {"name": name, "settings": settings, "load": options.load, "traced": trace,
                              "lost": lost, "targets": {}}  # fmt: skip
    for target, values in found.items():
        over = [value for value in values if value[1] - value[0] > options.bound_ms * 1e6]
        slow += len(over)
        report["targets"][target] = {
            **figures(values),
            "slow": [[moment(began), round((ended - began) / 1e6, 1)] for began, ended in over],
        }
        print(f"   {target}: {figures(values)}")
        for value in over:
            reasons = explained(value, events) or unexplained
            print(f"     {moment(value[0])} {(value[1] - value[0]) / 1e6:.1f} ms: {reasons}")
    print(f"   pause: {len(gaps)} gaps over 20 ms, longest {max([(b - a) / 1e6 for a, b in gaps], default=0):.1f} ms")
    disk = [event for event in events if event["kind"] == "disk"]
    report["disk_over_trace_ms"] = [
        [moment(event["began"]), round((event["ended"] - event["began"]) / 1e6, 1), event["device"], event["flags"]]
        for event in disk
    ]
    print(f"   requests over {options.trace_ms} ms below the VM: {len(disk) if trace else unexplained}")
    if lost:
        print(f"   trace incomplete, ends of requests or lines not seen: {lost}")
    for event in disk[:60]:
        print(f"     {moment(event['began'])} {(event['ended'] - event['began']) / 1e6:.1f} ms {event['device']}"
              f" {event['flags']} {event['bytes']} B")  # fmt: skip
    for event in [event for event in events if event["kind"] == "syncall"][:20]:
        print(f"     sync() at {moment(event['began'])} by {event['by']}")
    for line in rest[-30:]:
        print(f"   | {line}")
    (out / f"{name}.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    return slow


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--out", type=Path, help="a new or empty directory")
    parser.add_argument("--seconds", type=float, default=300)
    parser.add_argument("--every-ms", type=float, default=5)
    parser.add_argument("--bound-ms", type=float, default=100)
    parser.add_argument("--trace-ms", type=int, default=20)
    parser.add_argument("--volume", type=Path, default=Path("/var/tmp"))
    parser.add_argument("--root", type=Path, default=Path("/var/lib"))
    parser.add_argument("--boot", type=Path, default=Path("/boot"))
    parser.add_argument("--database", type=Path, action="append", default=[], help="a directory for a cluster")
    parser.add_argument("--both", action="store_true", help="the probes run beside the database")
    parser.add_argument("--no-idle", action="store_true", help="no measurement without the database")
    parser.add_argument("--rate", type=int, default=100, help="transactions per second")
    parser.add_argument("--load", type=int, default=0, help="MiB per second written beside the measurement")
    parser.add_argument("--load-dir", type=Path, default=Path("/var/tmp"))
    options = parser.parse_args()
    for name in ("seconds", "every_ms", "bound_ms", "trace_ms", "rate"):
        if not (math.isfinite(value := getattr(options, name)) and value > 0):
            parser.error(f"--{name.replace('_', '-')} must be over 0")
    if options.load < 0:
        parser.error("--load must not be under 0")
    if options.no_idle and not options.database:
        parser.error("--no-idle without --database measures nothing")
    if options.database and (options.seconds < 1 or options.seconds % 1):
        parser.error("--database needs whole --seconds of 1 or more")
    targets = {"volume": options.volume, "root": options.root, "boot": options.boot}
    slow = 0
    try:
        out = options.out or Path(tempfile.mkdtemp(prefix="vm-disk-", dir="/var/tmp"))
        out.mkdir(parents=True, exist_ok=True)
        if any(out.iterdir()):
            raise Failed(f"{out} is not empty")
        print(f"results in {out}")
        if not options.no_idle:
            slow += measure(options, out, "disk", targets, None)
        for number, directory in enumerate(options.database):
            slow += measure(options, out, f"database{number}", targets if options.both else {}, directory)
    except (Failed, LookupError, OSError, ValueError, subprocess.SubprocessError) as error:
        # 1 means a value over the bound, so no failure may end with the 1 of a traceback
        more = getattr(error, "stderr", None)
        print(f"no result: {type(error).__name__}: {error}{f': {more}' if more else ''}", file=sys.stderr)
        return 2
    return 1 if slow else 0


if __name__ == "__main__":
    sys.exit(main())
