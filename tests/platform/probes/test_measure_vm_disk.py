"""`scripts/measure_vm_disk.py`, the disk probe of a work or test VM.

The writers run for a moment on real files below `tmp_path`; bpftrace is a stand-in program that prints a trace, and
the programs of PostgreSQL are replaced by what they answer, except in short runs of the real ones. The measurements
are in docs/platform/measurements/vm-disk-stalls.md."""

from __future__ import annotations

import contextlib
import importlib.util
import itertools
import json
import mmap
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
MS = 1_000_000
BPFTRACE = """#!/bin/bash
trap 'echo "@requests[253, WS]: 2"; echo "@lost[7, 0]: 3"; echo "Lost 4 events"; exit 0' INT
printf '%s' "$3" > "$PROGRAM"
echo "disk 1000000 108000000 253:0 2049 8192 -"
echo "disk 1000000 109000000 7:0 2049 8192 -"
echo "syncall 5000000 5000000 - - 0 launchd"
while :; do sleep 0.05; done
"""


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("measure_vm_disk_under_test", ROOT / "scripts" / "measure_vm_disk.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


vm = load()


def test_a_value_over_the_bound_is_counted_and_never_averaged_away() -> None:
    values = [(0, MS)] * 9_999 + [(0, 101 * MS)]
    assert vm.figures(values) == {
        "count": 10_000, "p50": 1.0, "p99": 1.0, "p999": 1.0, "max": 101.0, "over_50": 1, "over_100": 1,
    }  # fmt: skip
    assert vm.figures([]) == {"count": 0}


def test_the_trace_is_read_and_a_slow_value_names_only_what_ran_during_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vm, "inside", lambda device: device == "7:0")
    trace = tmp_path / "trace"
    trace.write_text(
        f"disk {10 * MS} {117 * MS} 253:0 2049 8192 -\n"
        f"disk {10 * MS} {118 * MS} 7:0 2049 8192 -\n"
        f"sync {9 * MS} {119 * MS} - - 0 python3\n"
        f"journal {500 * MS} {600 * MS} 253:1 - 0 jbd2/vda1-8\n"
        "\n@requests[253, WS]: 7\ndisk is a word of some other line\n",
        encoding="utf-8",
    )
    events, rest = vm.traced(trace)
    assert [event["kind"] for event in events] == ["disk", "layer", "sync", "journal"]
    assert rest == ["@requests[253, WS]: 7", "disk is a word of some other line"]
    assert vm.explained((9 * MS, 120 * MS), events) == [
        "sync 110.0 ms - - 0 B python3",
        "layer 108.0 ms 7:0 WS 8192 B -",
        "disk 107.0 ms 253:0 WS 8192 B -",
    ]
    assert vm.traced(tmp_path / "absent") == ([], [])


def test_the_kind_of_a_request_is_read_from_its_flags() -> None:
    sync, meta = 1 << 11, 1 << 12
    kinds = [vm.request(str(flags)) for flags in (0, 1, 2, 3, 9, 1 | sync, 1 | sync | meta)]
    assert kinds == ["R", "W", "F", "D", "9", "WS", "WSM"]
    assert vm.request("-") == "-"


def test_the_writers_leave_no_file_behind(tmp_path: Path) -> None:
    files, out = tmp_path / "files", tmp_path / "out.json"
    files.mkdir()
    vm.probe(files, 0.05, 0.001, out)
    values = json.loads(out.read_text(encoding="utf-8"))
    assert values
    assert all(began <= ended for began, ended in values)
    vm.load(files, 0.05, 100)
    assert list(files.iterdir()) == []


def test_the_load_starts_its_file_again_before_it_fills_the_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = iter(range(100))
    sizes: list[int] = []

    def sleep(_: float) -> None:
        sizes.append(next(tmp_path.iterdir()).stat().st_size // 1024**2)

    monkeypatch.setattr(vm, "LOAD_BLOCKS", 2)
    monkeypatch.setattr(vm, "time", SimpleNamespace(monotonic=lambda: next(clock), sleep=sleep))
    vm.load(tmp_path, 12, 100)
    assert sizes == [1, 2, 2, 2, 2]
    assert list(tmp_path.iterdir()) == []


def small(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *more: str) -> Path:
    """The arguments of a short measurement on files below `tmp_path`; the answer is its result file."""
    files, out = tmp_path / "files", tmp_path / "out"
    files.mkdir()
    places = [f"--{name}={files}" for name in ("volume", "root", "boot", "load-dir")]
    monkeypatch.setattr(sys, "argv", ["measure_vm_disk.py", *places, "--seconds=0.05", f"--out={out}", *more])
    return out / "disk.json"


def test_a_worker_that_failed_leaves_no_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(vm.shutil, "which", lambda _: None)
    result = small(monkeypatch, tmp_path, "--bound-ms=60000", "--load=20", f"--load-dir={tmp_path / 'absent'}")
    assert vm.main() == 2
    assert "no result: Failed: load ended with 1" in capsys.readouterr().err
    assert not result.exists()


@pytest.mark.parametrize("name", ["disk.json", "database01.json", "anything"])
def test_a_directory_that_holds_files_is_left_alone(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    out = small(monkeypatch, tmp_path).parent
    out.mkdir()
    (out / name).write_text("mine", encoding="utf-8")
    assert vm.main() == 2
    assert f"no result: Failed: {out} is not empty" in capsys.readouterr().err
    assert {path.name: path.read_text(encoding="utf-8") for path in out.iterdir()} == {name: "mine"}


@pytest.mark.parametrize(
    ("arguments", "said"),
    [
        (["--no-idle"], "--no-idle without --database measures nothing"),
        (["--seconds=0"], "--seconds must be over 0"),
        (["--seconds=nan"], "--seconds must be over 0"),
        (["--seconds=inf"], "--seconds must be over 0"),
        (["--every-ms=-1"], "--every-ms must be over 0"),
        (["--bound-ms=0"], "--bound-ms must be over 0"),
        (["--trace-ms=0"], "--trace-ms must be over 0"),
        (["--rate=0"], "--rate must be over 0"),
        (["--load=-1"], "--load must not be under 0"),
        (["--database=/var/tmp", "--seconds=0.9"], "--database needs whole --seconds of 1 or more"),
        (["--database=/var/tmp", "--seconds=1.5"], "--database needs whole --seconds of 1 or more"),
    ],
)
def test_arguments_that_measure_nothing_are_refused(
    arguments: list[str],
    said: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    result = small(monkeypatch, tmp_path, *arguments)
    with pytest.raises(SystemExit) as ended:
        vm.main()
    assert ended.value.code == 2
    assert said in capsys.readouterr().err
    assert not result.parent.exists()


def test_a_probe_without_a_value_is_no_measurement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(vm.shutil, "which", lambda _: None)
    monkeypatch.setattr(vm, "probe", lambda *args: args[3].write_text("[]", encoding="utf-8"))
    result = small(monkeypatch, tmp_path)
    assert vm.main() == 2
    assert "no result: Failed: no value of volume, root, boot" in capsys.readouterr().err
    assert not result.exists()


@pytest.mark.parametrize("error", [PermissionError("chown"), LookupError("no such user: 'postgres'")])
def test_a_failure_of_the_machine_never_reads_as_a_slow_value(
    error: Exception, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def chown(*_: object) -> None:
        raise error

    kept = tmp_path / "disk-measure-pg" / "keep"
    kept.parent.mkdir()
    kept.write_text("mine", encoding="utf-8")
    monkeypatch.setattr(vm.os, "geteuid", lambda: 0)
    monkeypatch.setattr(vm.shutil, "chown", chown)
    monkeypatch.setattr(vm.Cluster, "run", lambda *_: "")
    small(monkeypatch, tmp_path, "--no-idle", f"--database={tmp_path}", "--seconds=1")
    assert vm.main() == 2
    assert f"no result: {type(error).__name__}: {error}" in capsys.readouterr().err
    assert list(tmp_path.glob("disk-measure-pg*")) == [tmp_path / "disk-measure-pg"]
    assert kept.read_text(encoding="utf-8") == "mine"


def test_a_failed_database_stops_the_probes_and_the_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    files = tmp_path / "files"

    class Cluster:
        def __init__(self, _: Path) -> None: ...

        def __enter__(self) -> Cluster:
            return self

        def __exit__(self, *_: object) -> None: ...

        def sql(self, _: str) -> str:
            return "on"

        def inserts(self, *_: object) -> list[tuple[int, int]]:
            until = time.monotonic() + 20
            while len(list(files.iterdir())) < 4 and time.monotonic() < until:
                time.sleep(0.01)
            assert len(list(files.iterdir())) == 4  # three probes and the load
            raise vm.subprocess.CalledProcessError(2, "pgbench", stderr="connection lost")

    monkeypatch.setattr(vm, "Cluster", Cluster)
    monkeypatch.setattr(vm.shutil, "which", lambda _: None)
    result = small(monkeypatch, tmp_path, "--no-idle", "--both", "--load=20", f"--database={tmp_path}", "--seconds=60")
    began = time.monotonic()
    assert vm.main() == 2
    assert time.monotonic() - began < 30
    assert "connection lost" in capsys.readouterr().err
    assert vm.multiprocessing.active_children() == []
    assert list(files.iterdir()) == []
    assert list(result.parent.iterdir()) == []


def test_a_tracer_that_does_not_end_is_killed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    programs = tmp_path / "bin"
    programs.mkdir()
    (programs / "bpftrace").write_text("#!/bin/bash\ntrap '' INT\necho $$\nexec sleep 600\n", encoding="utf-8")
    (programs / "bpftrace").chmod(0o755)
    monkeypatch.setenv("PATH", f"{programs}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(vm, "ATTACH_SECONDS", 0.5)
    monkeypatch.setattr(vm, "LINES_SECONDS", 0)
    monkeypatch.setattr(vm, "END_SECONDS", 0.1)
    with pytest.raises(vm.subprocess.TimeoutExpired), vm.tracing(tmp_path / "trace", 20):
        pass
    with pytest.raises(ProcessLookupError):
        os.kill(int((tmp_path / "trace").read_text(encoding="utf-8")), 0)


def test_a_tracer_that_ended_early_is_no_measurement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    programs = tmp_path / "bin"
    programs.mkdir()
    (programs / "bpftrace").write_text("#!/bin/bash\necho no kernel headers\nexit 3\n", encoding="utf-8")
    (programs / "bpftrace").chmod(0o755)
    monkeypatch.setenv("PATH", f"{programs}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(vm, "ATTACH_SECONDS", 0.5)
    monkeypatch.setattr(vm, "LINES_SECONDS", 0)
    result = small(monkeypatch, tmp_path)
    assert vm.main() == 2
    assert "no result: Failed: bpftrace ended with 3" in (said := capsys.readouterr().err)
    assert "no kernel headers" in said
    assert not result.exists()


def test_a_tracer_that_fails_while_it_ends_is_no_measurement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    programs = tmp_path / "bin"
    programs.mkdir()
    program = "#!/bin/bash\ntrap 'echo cannot read the map; exit 4' INT\nwhile :; do sleep 0.05; done\n"
    (programs / "bpftrace").write_text(program, encoding="utf-8")
    (programs / "bpftrace").chmod(0o755)
    monkeypatch.setenv("PATH", f"{programs}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(vm, "ATTACH_SECONDS", 0.5)
    monkeypatch.setattr(vm, "LINES_SECONDS", 0)
    result = small(monkeypatch, tmp_path)
    assert vm.main() == 2
    assert "no result: Failed: bpftrace ended with 4: cannot read the map" in capsys.readouterr().err
    assert not result.exists()


def test_a_cluster_that_does_not_start_is_stopped_and_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[str] = []

    def run(command: list[str], _: object) -> str:
        calls.append(f"{Path(command[4]).name} {command[-1]}")
        if command[4].endswith("psql") or command[-1] == "stop":
            raise vm.subprocess.CalledProcessError(1, command[4], stderr=f"{command[-1]} refused")
        return ""

    monkeypatch.setattr(vm, "call", run)
    monkeypatch.setattr(vm.os, "geteuid", lambda: 0)
    monkeypatch.setattr(vm.shutil, "chown", lambda *_: None)
    small(monkeypatch, tmp_path, "--no-idle", f"--database={tmp_path}", "--seconds=1")
    assert vm.main() == 2
    assert "(id bigserial PRIMARY KEY, v text) refused" in capsys.readouterr().err
    assert calls[-1] == "pg_ctl stop"
    assert list(tmp_path.glob("disk-measure-pg*")) == []


@pytest.fixture
def stoppable() -> Iterator[None]:
    """A measurement told to stop ignores later signals to the end of its process, here the one of the tests."""
    before = {number: signal.getsignal(number) for number in vm.STOPS}
    yield
    for number, handler in before.items():
        signal.signal(number, handler)


@pytest.mark.usefixtures("stoppable")
@pytest.mark.parametrize("during", ["initdb", "stop", "measurement", "initdb stop", "measurement cleanup stop"])
def test_signals_at_any_moment_leave_no_cluster_behind(
    during: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def run(_: object, program: str, *more: str, **_released: object) -> str:
        name = more[-1] if program.endswith("pg_ctl") else Path(program).name
        told(name)
        calls.append(name)
        return ""

    def told(name: str) -> None:
        if name in during.split():
            for number in (signal.SIGTERM, signal.SIGINT, signal.SIGTERM):
                os.kill(os.getpid(), number)

    def measured() -> None:
        with vm.held() as released, vm.Cluster(tmp_path), released():
            calls.append("measured")
            try:
                told("measurement")
            finally:
                told("cleanup")
                calls.append("cleaned")

    monkeypatch.setattr(vm.Cluster, "run", run)
    monkeypatch.setattr(vm.Cluster, "own", lambda *_: None)
    with pytest.raises(SystemExit) as raised:
        measured()
    assert raised.value.code == 2
    body = [] if "initdb" in during else ["measured", "cleaned"]
    assert calls == ["initdb", "start", "psql", *body, "stop"]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.usefixtures("stoppable")
@pytest.mark.parametrize("during", ["initdb", "initdb stop", "pgbench", "pgbench stop", "stop"])
def test_a_measurement_told_to_stop_removes_its_cluster(
    during: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def run(_: object, program: str, *more: str, released: Any = contextlib.nullcontext) -> str:
        name = more[-1] if program.endswith("pg_ctl") else Path(program).name
        with released():
            if name in during.split():
                for number in (signal.SIGTERM, signal.SIGINT):
                    os.kill(os.getpid(), number)
        calls.append(name)
        return "on"

    monkeypatch.setattr(vm.Cluster, "run", run)
    monkeypatch.setattr(vm.Cluster, "own", lambda *_: None)
    monkeypatch.setattr(vm.shutil, "which", lambda _: None)
    small(monkeypatch, tmp_path, "--no-idle", f"--database={tmp_path / 'pg'}", "--seconds=1")
    with pytest.raises(SystemExit) as ended:
        vm.main()
    assert ended.value.code == 2
    measured = ["pgbench"] if during == "stop" else []
    assert calls == ["initdb", "start", "psql", *["psql"] * len(vm.SETTINGS), *measured, "stop"]
    assert list((tmp_path / "pg").iterdir()) == []
    assert vm.multiprocessing.active_children() == []


@pytest.mark.usefixtures("stoppable")
@pytest.mark.parametrize("starting", ["tracer", "worker"])
def test_a_signal_while_a_process_starts_leaves_none_behind(
    starting: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    programs = tmp_path / "bin"
    programs.mkdir()
    (programs / "bpftrace").write_text(BPFTRACE, encoding="utf-8")
    (programs / "bpftrace").chmod(0o755)
    monkeypatch.setenv("PATH", f"{programs}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("PROGRAM", str(tmp_path / "program"))
    # longer than the test may take: the signal does not wait for the probes
    monkeypatch.setattr(vm, "ATTACH_SECONDS", 60.0 if starting == "tracer" else 0.5)
    tracers: list[subprocess.Popen[bytes]] = []

    class Tracer(subprocess.Popen):  # type: ignore[type-arg]
        def __init__(self, *args: Any, **more: Any) -> None:
            super().__init__(*args, **more)
            tracers.append(self)
            if starting == "tracer":
                os.kill(os.getpid(), signal.SIGTERM)

    class Worker(vm.multiprocessing.Process):  # type: ignore[name-defined, misc]
        def start(self) -> None:
            super().start()
            if starting == "worker":
                os.kill(os.getpid(), signal.SIGTERM)

    monkeypatch.setattr(vm.subprocess, "Popen", Tracer)
    monkeypatch.setattr(vm.multiprocessing, "Process", Worker)
    small(monkeypatch, tmp_path, "--seconds=30")
    began = time.monotonic()
    with pytest.raises(SystemExit) as ended:
        vm.main()
    assert ended.value.code == 2
    assert time.monotonic() - began < 20
    # the stand-in may be told before it has set its trap
    assert [tracer.returncode for tracer in tracers] in ([0], [-signal.SIGINT])
    assert vm.multiprocessing.active_children() == []
    assert list((tmp_path / "files").iterdir()) == []


@pytest.mark.usefixtures("stoppable")
def test_a_signal_while_the_end_of_a_worker_is_collected_ends_the_script(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script, collect = os.getpid(), os.waitpid
    calls: list[int] = []
    gone: list[int] = []

    def told(pid: int, options: int) -> tuple[int, int]:
        try:
            ended = collect(pid, options)
        except ChildProcessError:
            gone.append(pid)
            assert len(gone) < 100, "the script waits for good for a worker that has ended"
            raise
        if os.getpid() == script and ended[0]:
            calls.append(pid)
            os.kill(script, signal.SIGTERM)
        return ended

    monkeypatch.setattr(vm.shutil, "which", lambda _: None)
    monkeypatch.setattr(vm.os, "waitpid", told)
    small(monkeypatch, tmp_path)
    with pytest.raises(SystemExit) as raised:
        vm.main()
    assert raised.value.code == 2
    assert len(calls) == 4  # three probes and the one that sleeps, each collected once


@pytest.mark.usefixtures("stoppable")
def test_a_signal_ends_a_running_measurement_at_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vm.shutil, "which", lambda _: None)
    small(monkeypatch, tmp_path, "--seconds=60")
    script = threading.main_thread().ident
    assert script is not None
    told = threading.Timer(1.0, signal.pthread_kill, (script, signal.SIGTERM))
    # outside of the measurement the signal fails this test and does not end the process of the tests
    signal.signal(signal.SIGTERM, lambda *_: pytest.fail("the signal came outside of the measurement"))
    began = time.monotonic()
    told.start()
    try:
        with pytest.raises(SystemExit) as raised:
            vm.main()
    finally:
        told.cancel()
        told.join()
    assert raised.value.code == 2
    assert 1 <= time.monotonic() - began < 20
    assert vm.multiprocessing.active_children() == []
    assert list((tmp_path / "files").iterdir()) == []


def ended(pid: str) -> bool:
    """The kernel ends a process, and init collects it a moment later, also between two looks at it."""
    try:
        return "\nState:\tZ" in Path("/proc", pid, "status").read_text(encoding="utf-8")
    except (FileNotFoundError, ProcessLookupError):
        return True


def test_a_stopped_call_ends_what_its_program_started(tmp_path: Path) -> None:
    stopped: list[float] = []

    @contextlib.contextmanager
    def released() -> Iterator[None]:
        until = time.monotonic() + 20
        while not (tmp_path / "started").exists() and time.monotonic() < until:
            time.sleep(0.01)
        stopped.append(time.monotonic())
        vm.sys.exit(2)
        yield

    started = f"sleep 60 & echo $! > {tmp_path / 'pid'}; mv {tmp_path / 'pid'} {tmp_path / 'started'}; wait"
    with pytest.raises(SystemExit):
        vm.call(["bash", "-c", started], released)
    pid = (tmp_path / "started").read_text(encoding="utf-8").strip()
    while not (gone := ended(pid)) and time.monotonic() < stopped[0] + 20:
        time.sleep(0.01)
    assert gone
    assert time.monotonic() < stopped[0] + 20  # and not at the planned end of the program


def test_a_call_says_how_its_program_ended() -> None:
    sid, pid = vm.call(["bash", "-c", "ps -o sid= -p $$; echo $$"], contextlib.nullcontext).split()
    assert sid == pid  # a session of its own
    with pytest.raises(vm.subprocess.CalledProcessError) as failed:
        vm.call(["bash", "-c", "echo refused >&2; exit 3"], contextlib.nullcontext)
    assert (failed.value.returncode, failed.value.stderr) == (3, "refused\n")


def test_a_worker_that_misses_the_first_signal_is_told_again(tmp_path: Path) -> None:
    def deaf() -> None:
        told: list[int] = []

        def listen(number: int, _: object) -> None:
            told.append(number)
            if len(told) > 1:
                sys.exit(1)

        signal.signal(signal.SIGTERM, listen)
        (tmp_path / "ready").touch()
        time.sleep(20)

    def measured() -> None:
        with vm.working({"deaf": worker}, contextlib.nullcontext):
            until = time.monotonic() + 20
            while not (tmp_path / "ready").exists() and time.monotonic() < until:
                time.sleep(0.01)
            raise vm.Failed("the database")

    worker = vm.multiprocessing.Process(target=deaf, daemon=True)
    with pytest.raises(vm.Failed, match="the database"):
        measured()
    assert worker.exitcode == 1


@pytest.mark.usefixtures("stoppable")
@pytest.mark.parametrize("writer", ["probe", "load"])
def test_a_signal_just_after_a_writer_made_its_file_removes_it(
    writer: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def told(make: Any) -> Any:
        def made(*args: Any, **more: Any) -> Any:
            file = make(*args, **more)
            assert len(list(tmp_path.iterdir())) == 1
            os.kill(os.getpid(), signal.SIGTERM)
            return file

        return made

    monkeypatch.setattr(vm.os, "open", told(os.open))
    monkeypatch.setattr(vm.Path, "open", told(Path.open))
    more = (0.001, tmp_path / "out") if writer == "probe" else (20,)
    with pytest.raises(SystemExit):
        vm.work(getattr(vm, writer), tmp_path, 30.0, *more)
    monkeypatch.undo()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGINT])
def test_the_started_script_ends_at_a_signal(number: signal.Signals, tmp_path: Path) -> None:
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "bpftrace").write_text(BPFTRACE, encoding="utf-8")
    (tmp_path / "bin" / "bpftrace").chmod(0o755)
    places = [f"--{name}={tmp_path}" for name in ("volume", "root", "boot")]
    argv = [sys.executable, str(ROOT / "scripts" / "measure_vm_disk.py"), *places, f"--out={tmp_path / 'out'}"]
    path = f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}"
    environment = {**os.environ, "PATH": path, "PROGRAM": str(tmp_path / "program")}
    with subprocess.Popen(argv, env=environment, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as script:
        until = time.monotonic() + 30
        while not (tmp_path / "program").exists() and time.monotonic() < until:
            time.sleep(0.01)
        script.send_signal(number)
        _, said = script.communicate(timeout=30)
    assert (script.returncode, said) == (2, b"")


def test_a_line_the_tracer_prints_late_is_not_lost(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    programs = tmp_path / "bin"
    programs.mkdir()
    late = f"until [ -e {tmp_path / 'measured'} ]; do sleep 0.01; done; sleep 0.2; echo disk 1 2 253:0 1 8192 -"
    program = f"#!/bin/bash\ntrap 'exit 0' INT\n{late}\nwhile :; do sleep 0.05; done\n"
    (programs / "bpftrace").write_text(program, encoding="utf-8")
    (programs / "bpftrace").chmod(0o755)
    monkeypatch.setenv("PATH", f"{programs}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(vm, "ATTACH_SECONDS", 0.5)
    with vm.tracing(tmp_path / "trace", 20):
        (tmp_path / "measured").touch()
    assert [event["bytes"] for event in vm.traced(tmp_path / "trace")[0]] == [8192]


def test_a_program_a_signal_ended_before_it_began_runs_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ends = iter([-signal.SIGTERM, -signal.SIGINT, 0, 1])

    def run(command: list[str], _: object) -> str:
        if code := next(ends):
            raise vm.subprocess.CalledProcessError(code, command)
        return "done"

    monkeypatch.setattr(vm, "call", run)
    cluster = vm.Cluster(tmp_path)
    assert cluster.run("pg_ctl", "stop") == "done"
    with pytest.raises(vm.subprocess.CalledProcessError):
        cluster.run("pg_ctl", "stop")


def test_a_cluster_without_a_directory_of_its_own_removes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(**_: object) -> str:
        raise OSError("no space left")

    (tmp_path / "keep").write_text("mine", encoding="utf-8")
    monkeypatch.setattr(vm.tempfile, "mkdtemp", full)
    with pytest.raises(OSError, match="no space left"), vm.Cluster(tmp_path):
        pass
    assert (tmp_path / "keep").read_text(encoding="utf-8") == "mine"


def test_a_gap_of_the_sleeping_process_is_a_pause(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monotonic = iter([0.0, 0.0, 0.0, 2.0])
    clock = iter([0, 2 * MS, 52 * MS])
    fake = SimpleNamespace(
        monotonic=lambda: next(monotonic),
        clock_gettime_ns=lambda _: next(clock),
        sleep=lambda _: None,
        CLOCK_BOOTTIME=7,
    )
    monkeypatch.setattr(vm, "time", fake)
    vm.pauses(1, tmp_path / "out")
    assert json.loads((tmp_path / "out").read_text(encoding="utf-8")) == [[2 * MS, 52 * MS]]


@pytest.mark.parametrize(("slow_ms", "code"), [(100, 0), (101, 1)])
def test_one_insert_over_the_bound_makes_the_measurement_red(
    slow_ms: int, code: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Cluster:
        def __init__(self, directory: Path) -> None:
            assert directory == tmp_path

        def __enter__(self) -> Cluster:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def sql(self, _: str) -> str:
            return "on"

        def inserts(self, seconds: float, rate: int, released: object) -> list[tuple[int, int]]:
            assert (seconds, rate) == (1, 100)
            assert released is not contextlib.nullcontext  # a signal ends the wait for the client
            return [(0, MS), (0, slow_ms * MS)]

    monkeypatch.setattr(vm, "Cluster", Cluster)
    monkeypatch.setattr(vm.shutil, "which", lambda _: None)
    out = tmp_path / "out"
    argv = ["measure_vm_disk.py", "--no-idle", "--seconds", "1", "--database", str(tmp_path), "--out", str(out)]
    monkeypatch.setattr(sys, "argv", argv)
    assert vm.main() == code
    report = json.loads((out / "database0.json").read_text(encoding="utf-8"))
    assert report["settings"]["fsync"] == "on"
    assert report["targets"]["INSERT"]["max"] == slow_ms
    assert len(report["targets"]["INSERT"]["slow"]) == code
    assert report["traced"] is False
    assert (" ms: not traced, bpftrace is missing" in capsys.readouterr().out) == bool(code)


def test_the_kernel_says_which_device_the_vm_makes_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    paths = {
        "/sys/dev/block/7:0": "/sys/devices/virtual/block/loop0",
        "/sys/dev/block/253:0": "/sys/devices/platform/40000000.pci/virtio2/block/vda",
    }
    monkeypatch.setattr(vm.os.path, "realpath", lambda path: paths[path])
    assert vm.inside("7:0")
    assert not vm.inside("253:0")


def test_an_idle_measurement_traces_every_layer_and_writes_the_load_beside_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The whole path without a database: the tracer starts with the program, ends with SIGINT, and its events count
    as below the VM only for the virtual disk."""
    programs, files = tmp_path / "bin", tmp_path / "files"
    programs.mkdir()
    files.mkdir()
    (programs / "bpftrace").write_text(BPFTRACE, encoding="utf-8")
    (programs / "bpftrace").chmod(0o755)
    monkeypatch.setenv("PATH", f"{programs}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("PROGRAM", str(tmp_path / "program"))
    monkeypatch.setattr(vm, "ATTACH_SECONDS", 0.5)
    monkeypatch.setattr(vm, "LINES_SECONDS", 0)
    monkeypatch.setattr(vm, "inside", lambda device: device == "7:0")
    loads: list[tuple[Path, int]] = []
    process = vm.multiprocessing.Process

    def started(target: object, args: tuple[object, ...]) -> object:
        if args[0] is vm.load:
            loads.append((Path(str(args[1])), int(str(args[3]))))
        return process(target=target, args=args)

    monkeypatch.setattr(vm.multiprocessing, "Process", started)
    places = [f"--{name}={files}" for name in ("volume", "root", "boot", "load-dir")]
    argv = [
        "measure_vm_disk.py",
        *places,
        "--seconds=0.1",
        "--load=20",
        "--bound-ms=60000",
        f"--out={tmp_path / 'out'}",
    ]
    monkeypatch.setattr(sys, "argv", argv)
    assert vm.main() == 0
    program = (tmp_path / "program").read_text(encoding="utf-8")
    assert "> 20000000)" in program
    assert "LIMIT" not in program
    report = json.loads((tmp_path / "out" / "disk.json").read_text(encoding="utf-8"))
    assert (report["traced"], report["load"], report["settings"]) == (True, 20, {})
    assert set(report["targets"]) == {"volume", "root", "boot"}
    assert all(target["count"] for target in report["targets"].values())
    assert [row[1:] for row in report["disk_over_trace_ms"]] == [[107.0, "253:0", "WS"]]
    assert report["lost"] == {"7:0": 3, "lines": 4}
    printed = capsys.readouterr().out
    assert "trace incomplete, ends of requests or lines not seen: {'7:0': 3, 'lines': 4}\n" in printed
    assert "requests over 20 ms below the VM: 1\n" in printed
    assert "| @requests[253, WS]: 2" in printed
    assert " by launchd\n" in printed
    assert loads == [(files, 20)]
    assert list(files.iterdir()) == []


def test_the_cluster_keeps_the_defaults_and_reads_every_insert(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    @contextlib.contextmanager
    def released() -> Iterator[None]:
        yield

    def run(command: list[str], given: object) -> str:
        assert command[:4] == ["runuser", "-u", "postgres", "--"]
        # a signal ends the measuring client, and nothing that makes or stops the cluster
        assert given is (released if command[4].endswith("pgbench") else contextlib.nullcontext)
        calls.append(command[4:])
        if command[4].endswith("pgbench"):
            # client, transaction, latency in us with the lag, script, second, microsecond, lag in us
            lines = "0 1 1500 0 1000 500000 500\n0 2 101000 0 1001 0 0\n"
            prefix = command[command.index("--log-prefix") + 1]
            Path(f"{prefix}.1").write_text(lines, encoding="utf-8")
        return "on\n"

    monkeypatch.setattr(vm, "call", run)
    monkeypatch.setattr(vm.os, "geteuid", lambda: 0)
    monkeypatch.setattr(vm.shutil, "chown", lambda *_: None)
    with vm.Cluster(tmp_path) as cluster:
        assert cluster.sql("SHOW fsync") == "on"
        inserts = cluster.inserts(2.0, 100, released)
    assert [ended - began for began, ended in inserts] == [MS, 101 * MS]
    assert inserts[1][1] - inserts[0][1] == 500 * MS
    assert [Path(call[0]).name for call in calls] == ["initdb", "pg_ctl", "psql", "psql", "pgbench", "pg_ctl"]
    assert not any("fsync" in part or "synchronous_commit" in part for part in calls[0] + calls[1])
    assert calls[-1][-1] == "stop"
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("log", [None, ""])
def test_a_missing_or_empty_log_of_the_database_is_no_measurement(
    log: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def run(cluster: object, *command: str, **_: object) -> str:
        if command[0].endswith("pgbench") and log is not None:
            Path(f"{command[command.index('--log-prefix') + 1]}.1").write_text(log, encoding="utf-8")
        return "on"

    monkeypatch.setattr(vm.Cluster, "run", run)
    monkeypatch.setattr(vm.Cluster, "own", lambda *_: None)
    monkeypatch.setattr(vm.shutil, "which", lambda _: None)
    result = small(monkeypatch, tmp_path, "--no-idle", f"--database={tmp_path}", "--seconds=1")
    assert vm.main() == 2
    assert "no result: Failed: no value of INSERT" in capsys.readouterr().err
    assert not (result.parent / "database0.json").exists()


@pytest.mark.skipif(not (vm.POSTGRES / "pgbench").exists(), reason="needs PostgreSQL 16, as the work image has it")
def test_a_short_run_of_the_real_database_has_its_inserts() -> None:
    # not `tmp_path`: as root the cluster runs as `postgres`, which may not enter it
    with tempfile.TemporaryDirectory(dir="/var/tmp") as name:
        directory = Path(name)
        directory.chmod(0o755)
        before = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        with vm.Cluster(directory) as cluster:
            assert {cluster.sql(f"SHOW {key}") for key in ("fsync", "synchronous_commit", "full_page_writes")} == {"on"}
            inserts = cluster.inserts(1.0, 100)
            assert int(cluster.sql("SELECT count(*) FROM t")) == len(inserts)
        after = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        assert len(inserts) > 10
        assert all(before < began < ended < after for began, ended in inserts)
        assert list(directory.iterdir()) == []


REAL_TRACER = pytest.mark.skipif(
    os.geteuid() != 0 or shutil.which("bpftrace") is None, reason="needs root and bpftrace, as the work image has them"
)


def counted(rest: list[str], device: str, kind: int) -> int:
    """The requests of `kind` (0 read, 1 write, 2 flush) that ended on `device`, as the trace counted them."""
    at = f"@requests[{device.replace(':', ', ')}, {kind}]: "
    return sum(int(line.removeprefix(at)) for line in rest if line.startswith(at))


@REAL_TRACER
def test_the_real_tracer_reads_the_requests_of_a_flush(monkeypatch: pytest.MonkeyPatch) -> None:
    # every step counts as slow, so that each line of the program is printed and read
    monkeypatch.setattr(vm, "TRACE", vm.TRACE.replace("LIMIT", "0"))
    with tempfile.TemporaryDirectory(dir="/var/tmp") as name:
        with vm.tracing(Path(name, "trace"), 1):
            before = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
            with Path(name, "file").open("wb", buffering=0) as file:
                for _ in range(20):
                    file.write(b"x" * 8192)
                    os.fdatasync(file.fileno())
            after = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        events, rest = vm.traced(Path(name, "trace"))
    during = [event for event in events if before < event["began"] <= event["ended"] < after]
    assert {"disk", "queue", "sync"} <= {event["kind"] for event in during}
    # the kernel may skip a probe on a busy disk, which the trace has to say; any other line is an error of bpftrace
    assert [line for line in rest if not line.startswith(("@requests[", "@commits[", "@lost["))] == []
    ended = [event["device"] for event in events if event["kind"] in ("disk", "layer")]
    for device in set(ended):  # another program may write until the tracer ends, which prints no more lines then
        assert sum(counted(rest, device, kind) for kind in range(256)) >= ended.count(device)


@REAL_TRACER
@pytest.mark.skipif(
    not list(Path("/lib/modules", os.uname().release).glob("kernel/drivers/scsi/scsi_debug.ko*")),
    reason="needs the kernel module scsi_debug (linux-modules-extra), a simulated disk",
)
@pytest.mark.parametrize("fault", ["0x100", "0x8000"], ids=["answers in parts", "refuses a command"])
def test_the_real_tracer_follows_a_request_of_a_disk_that(
    fault: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vm, "TRACE", vm.TRACE.replace("LIMIT", "0"))
    if Path("/sys/module/scsi_debug").exists():
        pytest.skip("somebody uses scsi_debug here, and the disk of this test would end theirs")
    # it fails when the module is there after all, so that the end removes only a disk of this test
    subprocess.run(["modprobe", "--first-time", "scsi_debug", "dev_size_mb=8", "delay=0"], check=True)
    try:
        subprocess.run(["udevadm", "settle"], check=True)
        model = next(path for path in Path("/sys/block").glob("*/device/model") if "scsi_debug" in path.read_text())
        disk = model.parent.parent
        fd = os.open(f"/dev/{disk.name}", os.O_RDONLY | os.O_DIRECT)
        try:
            with vm.tracing(tmp_path / "trace", 1), mmap.mmap(-1, 8192) as block:
                driver = Path("/sys/bus/pseudo/drivers/scsi_debug")
                (driver / "opts").write_text(fault)
                (driver / "every_nth").write_text("5")
                for number in range(99):
                    assert os.preadv(fd, [block], number * 8192) == 8192
                # the last request meets the fault at every attempt for a while
                (driver / "every_nth").write_text("1" if fault == "0x8000" else "0")
                healed = threading.Timer(0.2, (driver / "every_nth").write_text, ["0"])
                healed.start()
                assert os.preadv(fd, [block], 99 * 8192) == 8192
                healed.join()
        finally:
            os.close(fd)
        device = (disk / "dev").read_text().strip()
    finally:
        subprocess.run(["modprobe", "-r", "scsi_debug"], check=True)
    events, rest = vm.traced(tmp_path / "trace")
    assert counted(rest, device, 0) == 100
    assert not [line for line in rest if line.startswith(f"@lost[{device.replace(':', ', ')}]")]
    # the system asks a new disk for its name, which is no read
    events = [event for event in events if event["device"] == device and event["flags"].startswith("R")]
    answers = [event for event in events if event["kind"] == "disk"]
    assert [event["bytes"] for event in answers] == [8192] * 100
    waits = [event for event in events if event["kind"] == "queue"]
    assert {event["bytes"] for event in waits} == {8192}
    assert all(wait["ended"] <= later["began"] for wait, later in itertools.pairwise(waits))
    if fault == "0x8000":
        assert waits[-1]["ended"] - waits[-1]["began"] > 100 * MS
