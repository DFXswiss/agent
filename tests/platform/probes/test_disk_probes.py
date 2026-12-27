"""The two disk probes, `scripts/measure_vm_disk.py` (in a VM) and `scripts/probes/probe_host_disk.py` (on the device).

The writers run for a moment on a real file below `tmp_path`; bpftrace, PostgreSQL and fs_usage are replaced by what
they print. The real runs are in docs/platform/measurements/vm-disk-stalls.md."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import probe_host_disk as host
import pytest

ROOT = Path(__file__).resolve().parents[3]
MS = 1_000_000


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


def test_the_trace_is_read_and_a_slow_value_names_only_what_ran_during_it(tmp_path: Path) -> None:
    trace = tmp_path / "trace"
    trace.write_text(
        f"disk {10 * MS} {117 * MS} 253:0 WS 8192 -\n"
        f"sync {9 * MS} {119 * MS} - - 0 python3\n"
        f"journal {500 * MS} {600 * MS} 253:1 - 0 jbd2/vda1-8\n"
        "\n@requests[253, WS]: 7\ndisk is a word of some other line\n",
        encoding="utf-8",
    )
    events, rest = vm.traced(trace)
    assert [event["kind"] for event in events] == ["disk", "sync", "journal"]
    assert rest == ["@requests[253, WS]: 7", "disk is a word of some other line"]
    assert vm.explained((9 * MS, 120 * MS), events) == [
        "sync 110.0 ms - - 0 B python3",
        "disk 107.0 ms 253:0 WS 8192 B -",
    ]
    assert vm.traced(tmp_path / "absent") == ([], [])


def test_the_writers_leave_no_file_behind(tmp_path: Path) -> None:
    files, out = tmp_path / "files", tmp_path / "out.json"
    files.mkdir()
    vm.probe(files, 0.05, 0.001, out)
    values = json.loads(out.read_text(encoding="utf-8"))
    assert values
    assert all(began <= ended for began, ended in values)
    vm.load(files, 0.05, 100)
    assert list(files.iterdir()) == []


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
def test_one_commit_over_the_bound_makes_the_measurement_red(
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

        def commits(self, seconds: float, rate: int) -> list[tuple[int, int]]:
            assert (seconds, rate) == (0.05, 100)
            return [(0, MS), (0, slow_ms * MS)]

    monkeypatch.setattr(vm, "Cluster", Cluster)
    monkeypatch.setattr(vm.shutil, "which", lambda _: None)
    out = tmp_path / "out"
    argv = ["measure_vm_disk.py", "--no-idle", "--seconds", "0.05", "--database", str(tmp_path), "--out", str(out)]
    monkeypatch.setattr(sys, "argv", argv)
    assert vm.main() == code
    report = json.loads((out / "database0.json").read_text(encoding="utf-8"))
    assert report["settings"]["fsync"] == "on"
    assert report["targets"]["COMMIT"]["max"] == slow_ms
    assert len(report["targets"]["COMMIT"]["slow"]) == code
    assert ("nothing" in capsys.readouterr().out) == bool(code)


def test_the_syncs_of_the_device_are_read_from_fs_usage(tmp_path: Path) -> None:
    usage = tmp_path / "usage"
    usage.write_text(
        "15:31:28.104512  sync                                       0.281234 W launchd.1\n"
        "15:31:58.204512  sync                                       0.000900   launchd.1\n"
        "15:31:59.000000  fsync             F=3                      0.000100   python3.77\n",
        encoding="utf-8",
    )
    assert host.syncs(usage) == [
        {"ended_local": "15:31:28.104512", "seconds": 0.281234, "by": "launchd.1"},
        {"ended_local": "15:31:58.204512", "seconds": 0.0009, "by": "launchd.1"},
    ]


def test_the_host_figures_keep_every_slow_write() -> None:
    found = host.figures([[0.0, 1.0], [1.0, 281.3], [2.0, 21.0]])
    assert (found["count"], found["max_ms"], found["over_50"], found["over_100"]) == (3, 281.3, 1, 1)
    assert found["slow"] == [["00:00:01.000", 281.3], ["00:00:02.000", 21.0]]


@pytest.mark.parametrize("name", host.WAYS)
def test_only_the_direct_ways_leave_the_page_cache(name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[int, int]] = []

    def control(_: int, command: int, value: int) -> int:
        asked.append((command, value))
        return 0

    monkeypatch.setattr("probe_host_disk.fcntl.fcntl", control)
    monkeypatch.setattr("probe_host_disk.signal.signal", lambda *_: None)
    size = 256 * host.MIB
    host.way(name, tmp_path, 0.05, size=size, resident=host.MIB, out=tmp_path / "out")
    assert json.loads((tmp_path / "out").read_text(encoding="utf-8"))
    assert asked == ([(48, 1)] if name.startswith("direct") else [])
    assert (tmp_path / name).stat().st_size == (size if name.endswith("large") else 64 * host.MIB)


def test_the_host_probe_starts_nothing_elsewhere_than_as_root_on_macos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("probe_host_disk.platform.system", lambda: "Linux")
    monkeypatch.setattr(sys, "argv", ["probe", "--directory", str(tmp_path), "--out", str(tmp_path / "out")])
    with pytest.raises(SystemExit) as stopped:
        host.main()
    assert stopped.value.code == 2
    assert "run it as root on macOS" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []
