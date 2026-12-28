"""`scripts/measure_vm_disk.py`, the disk probe of a work or test VM.

The writers run for a moment on real files below `tmp_path`; bpftrace is a stand-in program that prints a trace, and
the programs of PostgreSQL are replaced by what they answer, except in one short run of the real ones. The measurements
are in docs/platform/measurements/vm-disk-stalls.md."""

from __future__ import annotations

import importlib.util
import json
import os
import signal
import sys
import tempfile
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace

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
    result = small(monkeypatch, tmp_path)
    assert vm.main() == 2
    assert "no result: Failed: bpftrace ended with 4: cannot read the map" in capsys.readouterr().err
    assert not result.exists()


def test_a_cluster_that_does_not_start_is_stopped_and_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[str] = []

    def run(command: list[str], **_: object) -> SimpleNamespace:
        calls.append(f"{Path(command[4]).name} {command[-1]}")
        if command[4].endswith("psql") or command[-1] == "stop":
            raise vm.subprocess.CalledProcessError(1, command[4], stderr=f"{command[-1]} refused")
        return SimpleNamespace(stdout="")

    monkeypatch.setattr(vm.subprocess, "run", run)
    monkeypatch.setattr(vm.os, "geteuid", lambda: 0)
    monkeypatch.setattr(vm.shutil, "chown", lambda *_: None)
    small(monkeypatch, tmp_path, "--no-idle", f"--database={tmp_path}", "--seconds=1")
    assert vm.main() == 2
    assert "(id bigserial PRIMARY KEY, v text) refused" in capsys.readouterr().err
    assert calls[-1] == "pg_ctl stop"
    assert list(tmp_path.glob("disk-measure-pg*")) == []


@pytest.mark.parametrize("during", ["initdb", "stop"])
def test_a_signal_while_the_cluster_is_made_or_stopped_waits_until_it_is_removed(
    during: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def run(_: object, program: str, *more: str) -> str:
        name = more[-1] if program.endswith("pg_ctl") else Path(program).name
        if name == during:
            os.kill(os.getpid(), signal.SIGTERM)
            os.kill(os.getpid(), signal.SIGTERM)
        calls.append(name)
        return ""

    def ended(*_: object) -> None:
        sys.exit(2)

    monkeypatch.setattr(vm.Cluster, "run", run)
    monkeypatch.setattr(vm.Cluster, "own", lambda *_: None)
    before = signal.signal(signal.SIGTERM, ended)
    try:
        with pytest.raises(SystemExit) as raised, vm.Cluster(tmp_path):
            pass
        assert signal.getsignal(signal.SIGTERM) is ended
    finally:
        signal.signal(signal.SIGTERM, before)
    assert raised.value.code == 2
    assert calls == ["initdb", "start", "psql", "stop"]
    assert list(tmp_path.iterdir()) == []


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

        def inserts(self, seconds: float, rate: int) -> list[tuple[int, int]]:
            assert (seconds, rate) == (1, 100)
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

    def run(command: list[str], **_: object) -> SimpleNamespace:
        assert command[:4] == ["runuser", "-u", "postgres", "--"]
        calls.append(command[4:])
        if command[4].endswith("pgbench"):
            # client, transaction, latency in us with the lag, script, second, microsecond, lag in us
            lines = "0 1 1500 0 1000 500000 500\n0 2 101000 0 1001 0 0\n"
            prefix = command[command.index("--log-prefix") + 1]
            Path(f"{prefix}.1").write_text(lines, encoding="utf-8")
        return SimpleNamespace(stdout="on\n")

    monkeypatch.setattr(vm.subprocess, "run", run)
    monkeypatch.setattr(vm.os, "geteuid", lambda: 0)
    monkeypatch.setattr(vm.shutil, "chown", lambda *_: None)
    with vm.Cluster(tmp_path) as cluster:
        assert cluster.sql("SHOW fsync") == "on"
        inserts = cluster.inserts(2.0, 100)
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
    def run(cluster: object, *command: str) -> str:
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
