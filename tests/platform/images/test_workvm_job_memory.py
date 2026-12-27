"""The memory timeline of the job helper of the work VM (JOB-TIMELINE; `images/workvm/files/usr/local/sbin/workvm-job`,
08-monitoring.md section 4.1). The helper is plain python3 stdlib; it is imported from its file like in
`test_workvm_job.py`, with `/proc` and the cgroup tree pointed at fixture directories and a hand-driven clock.
"""

from __future__ import annotations

import io
import json
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, ClassVar

import pytest

from agent_hub.monitoring.read import job_cores
from tests.platform.images.test_workvm_job import load_helper

MEMINFO = "MemTotal:        8132508 kB\nMemFree:         6012340 kB\nMemAvailable:    7516304 kB\n"
PSI = "some avg10=1.25 avg60=0.40 avg300=0.08 total=123456\nfull avg10=0.50 avg60=0.10 avg300=0.02 total=4567\n"
UNIT = "/workvm-jobs.slice/workvm-job-j-0a1b2c3d4e5f.service"


@pytest.fixture
def helper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    module = load_helper()
    proc, cgroup = tmp_path / "proc", tmp_path / "cgroup"
    (proc / "self").mkdir(parents=True)
    (proc / "pressure").mkdir()
    (proc / "meminfo").write_text(MEMINFO, encoding="ascii")
    (proc / "pressure" / "memory").write_text(PSI, encoding="ascii")
    (proc / "self" / "cgroup").write_text(f"0::{UNIT}\n", encoding="ascii")
    unit = cgroup / UNIT.lstrip("/")
    unit.mkdir(parents=True)
    (unit / "memory.current").write_text("1048576\n", encoding="ascii")
    (unit / "memory.peak").write_text("3221225472\n", encoding="ascii")
    (unit / "memory.events").write_text("low 0\nhigh 0\nmax 4\noom 1\noom_kill 1\n", encoding="ascii")
    (unit / "cpu.stat").write_text("usage_usec 2500000\nuser_usec 2000000\nsystem_usec 500000\n", encoding="ascii")
    monkeypatch.setattr(module, "PROC_ROOT", str(proc))
    monkeypatch.setattr(module, "CGROUP_ROOT", str(cgroup))
    monkeypatch.setattr(module, "ROOT", str(tmp_path / "jobs"))
    return module


def unit_dir(helper: Any) -> Path:
    return Path(helper.CGROUP_ROOT) / UNIT.lstrip("/")


def test_readers(helper: Any, tmp_path: Path) -> None:
    assert helper.own_cgroup() == helper.CGROUP_ROOT + UNIT
    assert helper.available_bytes() == 7516304 * 1024
    assert helper.pressure() == (1.25, 0.5)
    assert helper.read_count(str(unit_dir(helper) / "memory.current")) == 1048576
    assert helper.read_count(str(unit_dir(helper) / "memory.events"), "oom_kill") == 1
    assert helper.read_count(str(unit_dir(helper) / "memory.events"), "missing") is None
    assert helper.read_count(str(tmp_path / "nothing")) is None
    (tmp_path / "binary").write_bytes(b"\xff\xfe")
    assert helper.read_count(str(tmp_path / "binary")) is None


def test_readers_without_the_sources(helper: Any) -> None:
    proc = Path(helper.PROC_ROOT)
    (proc / "self" / "cgroup").write_text("1:name=systemd:/x\n0::/\n", encoding="ascii")
    assert helper.own_cgroup() == helper.CGROUP_ROOT  # the root cgroup (a helper run outside a unit)
    (proc / "self" / "cgroup").write_text("1:name=systemd:/x\n", encoding="ascii")
    assert helper.own_cgroup() is None
    (proc / "meminfo").write_text("MemTotal: 1 kB\nMemAvailable: x kB\n", encoding="ascii")
    assert helper.available_bytes() is None
    (proc / "pressure" / "memory").write_text(
        "some avg10=x total=1\nfull avg10=101 total=1\ncpu avg10=1 total=1\nsome total=1\n", encoding="ascii"
    )
    assert helper.pressure() == (None, None)
    assert helper.memory_point(None, 7) == {"t": 7, "job": None, "avail": None, "some": None, "full": None, "cpu": None}


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_the_sampler_writes_a_point_per_slot_the_missed_ones_and_the_end(
    helper: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = tmp_path / "job"
    directory.mkdir()
    clock = Clock()
    sampler = helper.MemorySampler(str(directory), clock=clock)
    woken: list[float] = []
    steps = iter([5.0, 15.2, 0.0])  # on time, two slots late, then the job ends

    def wait(timeout: float | None = None) -> bool:
        woken.append(round(timeout or 0.0, 3))
        step = next(steps)
        if step == 0.0:
            return True
        clock.now += step
        return False

    monkeypatch.setattr(sampler.done, "wait", wait)
    sampler.run()
    sampler.thread = threading.Thread(target=lambda: None)  # `run` ran in the test's thread
    sampler.thread.start()
    clock.now += 1.3
    sampler.finish()
    found = lines(directory / helper.MEMORY_FILE)
    point = {"job": 1048576, "avail": 7516304 * 1024, "some": 1.25, "full": 0.5, "cpu": 2500000}
    assert found == [
        {"t": 5000, **point},
        {"t": 10000, "missing": True},
        {"t": 15000, "missing": True},
        {"t": 20200, **point},
        {"t": 21500, **point},
        {"end": 21500, "peak": 3221225472, "oom_kills": 1},
    ]
    assert woken == [5.0, 5.0, 4.8]


def test_a_slow_write_never_puts_a_missing_point_after_a_later_one(
    helper: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A thrashing VM: writing the missing lines takes longer than a slot. The point of a round keeps the clock reading
    its slot came from, so the offsets only rise (the runner and the hub refuse a timeline whose offsets fall)."""
    directory = tmp_path / "job"
    directory.mkdir()
    clock = Clock()
    sampler = helper.MemorySampler(str(directory), clock=clock)
    real_append = helper.append_line

    def slow_append(path: str, line: dict[str, Any]) -> None:
        real_append(path, line)
        if line.get("missing"):
            clock.now += 6.0  # each missing line crosses a slot boundary

    monkeypatch.setattr(helper, "append_line", slow_append)
    steps = iter([12.0, None])  # two slots late (slot 1 missed), then the next wake ends the job

    def wait(timeout: float | None = None) -> bool:
        step = next(steps)
        if step is None:
            return True
        clock.now += step
        return False

    monkeypatch.setattr(sampler.done, "wait", wait)
    sampler.run()
    sampler.thread = threading.Thread(target=lambda: None)
    sampler.thread.start()
    clock.now += 9.0  # the job ends at 27 s, after the slots the slow write let pass
    sampler.finish()
    offsets: list[int] = [line["t"] if "t" in line else line["end"] for line in lines(directory / helper.MEMORY_FILE)]
    assert offsets == sorted(offsets)
    assert offsets == [5000, 12000, 15000, 20000, 27000, 27000]


def test_the_slots_missed_before_the_end_are_written_as_missing(
    helper: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stalled VM sampled at 15 s that ends its job at 60 s: the slots in between are missing, never a gapless
    line."""
    directory = tmp_path / "job"
    directory.mkdir()
    clock = Clock()
    sampler = helper.MemorySampler(str(directory), clock=clock)
    steps = iter([15.0, None])

    def wait(timeout: float | None = None) -> bool:
        step = next(steps)
        if step is None:
            return True
        clock.now += step
        return False

    monkeypatch.setattr(sampler.done, "wait", wait)
    sampler.run()
    sampler.thread = threading.Thread(target=lambda: None)
    sampler.thread.start()
    clock.now += 45.0
    sampler.finish()
    found = lines(directory / helper.MEMORY_FILE)
    assert [line.get("t", line.get("end")) for line in found] == [
        5000, 10000, 15000, 20000, 25000, 30000, 35000, 40000, 45000, 50000, 55000, 60000, 60000
    ]  # fmt: skip
    assert [line.get("missing", False) for line in found[:-1]] == [True, True, False] + [True] * 8 + [False]


def test_the_sampler_thread_starts_with_a_first_point_and_stops(helper: Any, tmp_path: Path) -> None:
    directory = tmp_path / "job"
    directory.mkdir()
    sampler = helper.MemorySampler(str(directory))
    sampler.start()
    sampler.finish()
    found = lines(directory / helper.MEMORY_FILE)
    assert (found[0]["t"], found[0]["job"]) == (0, 1048576)
    assert found[-1]["peak"] == 3221225472
    assert not sampler.thread.is_alive()


def test_a_job_outside_a_cgroup_has_no_job_bytes_peak_or_kills(helper: Any, tmp_path: Path) -> None:
    (Path(helper.PROC_ROOT) / "self" / "cgroup").write_text("", encoding="ascii")
    directory = tmp_path / "job"
    directory.mkdir()
    sampler = helper.MemorySampler(str(directory))
    sampler.done.set()
    sampler.thread = threading.Thread(target=lambda: None)
    sampler.thread.start()
    sampler.finish()
    last = lines(directory / helper.MEMORY_FILE)[-1]
    assert (last["peak"], last["oom_kills"]) == (None, None)


def test_a_write_that_fails_loses_the_point_not_the_job(helper: Any, tmp_path: Path) -> None:
    helper.append_line(str(tmp_path / "missing-dir" / "memory.jsonl"), {"t": 0})


def test_fold_keeps_the_worst_values_and_doubles_the_step(helper: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(helper, "MEMORY_MAX_POINTS", 2)
    samples = [
        [0, 10, 100, 0.1, 0.0, 100],
        [5000, 30, 50, None, 0.2, 900],
        [10000, None, None, None, None, None],
        [15000, None, None, None, None, None],
        [20000, 5, 70, 0.3, None, 2000],
    ]
    folded, step = helper.fold(samples, 5000)
    assert step == 20000
    # the first fold merges 0+5000 (measured) and 10000+15000 (missed); the second merges that measured point with
    # the missed one: the measured values stay, with the CPU time at the offset the point keeps
    assert folded == [[0, 30, 50, 0.1, 0.2, 100], [20000, 5, 70, 0.3, None, 2000]]
    assert helper.fold(samples[:2], 5000) == (samples[:2], 5000)
    # the job's CPU time is cumulative: a folded point keeps the value at its own offset, the first half's
    assert helper.fold(samples[:2] + samples[4:], 5000) == ([[0, 30, 50, 0.1, 0.2, 100], samples[4]], 10000)


def test_fold_keeps_the_measured_half_of_a_point(helper: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(helper, "MEMORY_MAX_POINTS", 2)
    samples = [[0, 10, 100, 0.1, 0.0, 100], [5000, None, None, None, None, None], [10000, 5, 70, 0.3, 0.0, 200]]
    assert helper.fold(samples, 5000) == ([[0, 10, 100, 0.1, 0.0, 100], samples[2]], 10000)
    first_missed = [[0, None, None, None, None, None], [5000, 20, 90, 0.2, 0.0, 300], samples[2]]
    assert helper.fold(first_missed, 5000) == ([[0, 20, 90, 0.2, 0.0, None], samples[2]], 10000)
    missed = [[0, None, None, None, None, None], [5000, None, None, None, None, None], samples[2]]
    assert helper.fold(missed, 5000) == ([[0, None, None, None, None, None], samples[2]], 10000)
    assert helper.is_missing([0, None, None, None, None, None])
    assert not helper.is_missing([0, None, 100, None, None, None])


def test_two_folds_with_sparse_misses_keep_the_high_water_marks(helper: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(helper, "MEMORY_MAX_POINTS", 4)
    samples: list[list[float | None]] = [
        [index * 5000, 10 + index, 100 - index, 1.0, 0.0, index * 1000] for index in range(16)
    ]
    samples[3] = [15000, None, None, None, None, None]
    samples[9] = [45000, None, None, None, None, None]
    samples[6] = [30000, 99, 7, 42.0, 9.0, 6000]
    folded, step = helper.fold(samples, 5000)
    assert step == 20000
    assert [point[0] for point in folded] == [0, 20000, 40000, 60000]
    # no point is lost to one missed slot in it, and the job's peak and the VM's lowest reserve survive both folds
    assert not any(helper.is_missing(point) for point in folded)
    assert folded[1][1:5] == [99, 7, 42.0, 9.0]
    # every point keeps the CPU time at its own offset
    assert [point[5] for point in folded] == [0, 4000, 8000, 12000]


@pytest.mark.parametrize(("count", "exit_ms"), [(4321, 1300), (4322, 1300), (8641, 400), (17281, 5000)])
def test_a_folded_timeline_keeps_the_cores_of_a_steady_job(helper: Any, count: int, exit_ms: int) -> None:
    """A job that uses one core the whole time shows one core at every folded point, the last one included, though its
    exit point comes at an irregular offset (the hub divides the CPU time between two points by their offsets)."""
    samples = [[index * 5000, 1, 1, 0.0, 0.0, index * 5000 * 1000] for index in range(count - 1)]
    end = (count - 2) * 5000 + exit_ms
    samples.append([end, 1, 1, 0.0, 0.0, end * 1000])
    folded, _step = helper.fold(samples, 5000)
    assert len(folded) <= helper.MEMORY_MAX_POINTS
    assert set(job_cores(folded)[1:]) == {1.0}


def write_job(helper: Any, job_id: str, memory: str | None, state: dict[str, Any]) -> Path:
    directory = Path(helper.ROOT) / job_id
    directory.mkdir(parents=True)
    (directory / "state.json").write_text(json.dumps(state), encoding="utf-8")
    if memory is not None:
        (directory / helper.MEMORY_FILE).write_text(memory, encoding="utf-8")
    return directory


def test_memory_timeline_of_a_finished_job(helper: Any) -> None:
    memory = "\n".join(
        [
            '{"t": 0, "job": 1, "avail": 2, "some": 0.0, "full": 0.0, "cpu": 10}',
            '{"t": 5000, "missing": true}',
            '{"t": 5100, "job": 3',  # cut by a crash of the VM
            "[1, 2]",
            '{"t": 7000, "job": 4, "avail": 5, "some": 0.5, "full": 0.25}',  # a point without its CPU time
            '{"end": 7000, "peak": 9, "oom_kills": 0}',
        ]
    )
    directory = write_job(helper, "j-0a1b2c3d4e5f", memory, {"state": "exited", "started_at": 10, "ended_at": 17})
    assert helper.memory_timeline(str(directory)) == {
        "interval_ms": 5000,
        "step_ms": 5000,
        "started_at": 10,
        "ended_at": 17,
        "peak_bytes": 9,
        "oom_kills": 0,
        "samples": [[0, 1, 2, 0.0, 0.0, 10], [5000, None, None, None, None, None], [7000, 4, 5, 0.5, 0.25, None]],
    }


def test_memory_timeline_of_a_running_job_and_of_one_without(helper: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(helper, "unit_active", lambda _job_id: True)
    point = '{"t": 0, "job": 1, "avail": 2, "some": null, "full": null}\n'
    running = write_job(helper, "j-0a1b2c3d4e5f", point, {"state": "running", "started_at": 10})
    found = helper.memory_timeline(str(running))
    assert (found["ended_at"], found["peak_bytes"], found["samples"]) == (None, None, [[0, 1, 2, None, None, None]])
    older = write_job(helper, "j-0a1b2c3d4e5e", None, {"state": "exited", "started_at": 1, "ended_at": 2})
    assert helper.memory_timeline(str(older)) is None


class Stdout(io.StringIO):
    pass


def test_cmd_memory_and_main(helper: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    write_job(helper, "j-0a1b2c3d4e5f", '{"end": 0, "peak": null, "oom_kills": null}\n', {"state": "exited"})
    out = Stdout()
    monkeypatch.setattr(helper.sys, "stdout", out)
    helper.main(["memory", "j-0a1b2c3d4e5f"])
    helper.main(["memory", "j-0a1b2c3d4e5e"])
    first, second = out.getvalue().splitlines()
    assert json.loads(first)["samples"] == []
    assert json.loads(second) == {"error": "not_found"}


class Sampler:
    """The job's sampler, recorded: `_run` starts it after the command started and finishes it before the end."""

    seen: ClassVar[list[str]] = []
    disk: ClassVar[Any] = None

    def __init__(self, directory: str, disk: Any = None) -> None:
        self.directory = directory
        Sampler.disk = disk

    def start(self) -> None:
        Sampler.seen.append("start")

    def finish(self) -> None:
        Sampler.seen.append("finish")


class Child:
    """A started command whose `wait` answers from a script: an exit code, or `TimeoutExpired` for a wait that ends."""

    script: ClassVar[list[int | None]] = []

    def __init__(self, argv: list[str], **kwargs: Any) -> None:
        self.pid = 4242

    def wait(self, timeout: float | None = None) -> int:
        answer = Child.script.pop(0)
        if answer is None:
            raise subprocess.TimeoutExpired("bash", timeout or 0)
        return answer


@pytest.fixture
def run(helper: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """`cmd_run` of one job with the command, its sampler, `killpg` and the SIGTERM handler replaced."""
    Sampler.seen = []
    signals: list[tuple[int, int]] = []
    handlers: list[Any] = []
    monkeypatch.setattr(helper, "MemorySampler", Sampler)
    monkeypatch.setattr(helper.subprocess, "Popen", Child)
    monkeypatch.setattr(helper.os, "killpg", lambda pid, signum: signals.append((pid, signum)))
    monkeypatch.setattr(helper.signal, "signal", lambda signum, handler: handlers.append(handler))
    directory = Path(helper.ROOT) / "j-0a1b2c3d4e5f"
    directory.mkdir(parents=True)

    def go(script: list[int | None], timeout: int = 0, kill_file: bool = False, vault: bool = False) -> dict[str, Any]:
        Child.script = list(script)
        spec = {"command": "true", "timeout": timeout, "vault": vault}
        (directory / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
        if kill_file:
            (directory / "kill").write_text("", encoding="ascii")
        helper.cmd_run("j-0a1b2c3d4e5f")
        state: dict[str, Any] = json.loads((directory / "state.json").read_text(encoding="utf-8"))
        return state

    go.signals = signals  # type: ignore[attr-defined]
    go.handlers = handlers  # type: ignore[attr-defined]
    go.directory = directory  # type: ignore[attr-defined]
    return go


def test_a_job_that_exits_is_sampled_from_its_start_to_its_end(run: Any) -> None:
    state = run([3])
    assert (state["state"], state["exit_code"]) == ("exited", 3)
    assert Sampler.seen == ["start", "finish"]


def test_a_command_that_cannot_start_ends_at_once_without_a_timeline(
    helper: Any, run: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(argv: list[str], **kwargs: Any) -> None:
        raise FileNotFoundError("no such directory")

    monkeypatch.setattr(helper.subprocess, "Popen", refuse)
    state = run([])
    assert (state["state"], state["exit_code"]) == ("exited", 127)
    assert "cannot start the command" in (run.directory / "output").read_text(encoding="utf-8")
    assert Sampler.seen == []


def test_a_job_past_its_timeout_is_terminated_and_its_timeline_still_ends(helper: Any, run: Any) -> None:
    state = run([None, -15], timeout=5)
    assert (state["state"], state["exit_code"]) == ("timed_out", 143)
    assert run.signals == [(4242, helper.signal.SIGTERM)]
    assert Sampler.seen == ["start", "finish"]


def test_a_job_that_ignores_the_termination_is_killed(helper: Any, run: Any) -> None:
    state = run([None, None, -9], timeout=5)
    assert (state["state"], state["exit_code"]) == ("timed_out", 137)
    assert run.signals == [(4242, helper.signal.SIGTERM), (4242, helper.signal.SIGKILL)]
    assert Sampler.seen == ["start", "finish"]


def test_a_job_killed_by_a_signal_is_killed(run: Any) -> None:
    state = run([-9])
    assert (state["state"], state["exit_code"]) == ("killed", 137)


def disk_line(
    name: str, writes: int, write_ms: int, flushes: int, flush_ms: int, *, reads: int = 9, waiting: int = 0
) -> str:
    return f" 253 0 {name} {reads} 0 72 3 {writes} 0 800 {write_ms} {waiting} 5 8 6 0 0 0 {flushes} {flush_ms}\n"


def disks(helper: Any, *lines_: str) -> None:
    (Path(helper.PROC_ROOT) / "diskstats").write_text("".join(lines_), encoding="ascii")


def readings(helper: Any, *steps: tuple[str, ...], seconds: float = 0.1) -> Any:
    """A disk sampler that read `steps` one after another, `seconds` apart; the first one is its baseline."""
    clock = Clock()
    disks(helper, *steps[0])
    sampler = helper.DiskSampler(clock)
    for step in steps[1:]:
        clock.now += seconds
        disks(helper, *step)
        sampler.take()
    return sampler


def test_the_disk_counters_are_those_of_the_virtual_disks(helper: Any) -> None:
    assert helper.disk_counters() == {}  # no file
    disks(
        helper,
        disk_line("vda", 10, 20, 3, 4, waiting=2),
        disk_line("vda1", 99, 99, 99, 99),
        disk_line("dm-0", 99, 99, 99, 99),
        disk_line("loop0", 99, 99, 99, 99),
        " 253 16 vdb 1 2 3\n",
        disk_line("vdc", 1, 2, 0, 0).replace(" 9 0 72 ", " x 0 72 "),
    )
    # in flight 2; ended: reads, writes, discards and flushes
    assert helper.disk_counters() == {"vda": {"flushes": (3, 4), "writes": (10, 20), "queue": (2, (9, 10, 6, 3))}}


def test_the_disk_record_names_the_slowest_reading(helper: Any) -> None:
    idle = disk_line("vdb", 0, 0, 0, 0)
    sampler = readings(
        helper,
        (disk_line("vda", 100, 1000, 50, 500), idle),
        (disk_line("vda", 110, 1020, 54, 516), idle),
        (disk_line("vda", 110, 1020, 54, 516), disk_line("vdb", 4, 8, 2, 374)),  # 187 ms a flush on the second disk
        (disk_line("vda", 110, 1020, 54, 516), disk_line("vdb", 4, 8, 2, 374)),  # nothing ended
        seconds=1.0,
    )
    assert sampler.record() == {
        "flushes": {"count": 6, "total_ms": 390, "slowest_ms": 187, "slowest_at_ms": 2000},
        "writes": {"count": 14, "total_ms": 28, "slowest_ms": 2, "slowest_at_ms": 1000},
        "slow_seconds": 1,
        "stall_ms": None,
        "stall_at_ms": None,
    }


def test_the_means_are_compared_before_they_are_rounded(helper: Any) -> None:
    sampler = readings(
        helper,
        (disk_line("vda", 0, 0, 0, 0),),
        (disk_line("vda", 10, 1001, 0, 0),),  # 100.1 ms
        (disk_line("vda", 20, 2010, 0, 0),),  # 100.9 ms: rounded down both are 100
        (disk_line("vda", 21, 2109, 0, 0),),  # 99 ms: not slow
        seconds=1.0,
    )
    found = sampler.record()
    assert found["writes"] == {"count": 21, "total_ms": 2109, "slowest_ms": 100, "slowest_at_ms": 2000}
    assert found["slow_seconds"] == 2


def test_slow_readings_of_one_second_are_one_slow_second(helper: Any) -> None:
    steps = [(disk_line("vda", count, count * 150, 0, 0),) for count in range(4)]
    assert readings(helper, *steps).record()["slow_seconds"] == 1


def test_a_stall_is_the_longest_time_with_requests_and_no_end(helper: Any) -> None:
    """A write that waits 0.3 s behind a busy disk: its own time shows only once it ended, the stall while it lasts."""

    def step(writes: int, waiting: int, reads: int = 9) -> tuple[str, ...]:
        return (disk_line("vda", writes, writes, 0, 0, waiting=waiting, reads=reads),)

    sampler = readings(
        helper,
        step(5, 1),
        step(5, 1),  # 0.1 s without an end
        step(6, 1),  # a write ended
        step(6, 2),
        step(6, 3),
        step(6, 1),  # 0.3 s
        step(6, 1, reads=10),  # a read ended: the disk serves again
        step(6, 0, reads=10),
        step(6, 0, reads=10),  # an idle disk stalls nothing
    )
    found = sampler.record()
    assert (found["stall_ms"], found["stall_at_ms"]) == (300, 200)


def test_a_disk_that_only_discards_does_not_stall(helper: Any) -> None:
    line = disk_line("vda", 5, 5, 0, 0, waiting=1)
    trimmed = line.replace(" 5 8 6 0 0 0 ", " 5 8 7 0 0 0 ")
    assert trimmed != line
    assert readings(helper, (line,), (trimmed,)).record()["stall_ms"] is None


BASE = disk_line("vda", 100, 1000, 50, 5000)


@pytest.mark.parametrize(
    "later",
    [
        (),  # the reading failed
        (BASE, disk_line("vdb", 70, 7000, 7, 7000)),  # a disk came
        (disk_line("vdb", 100, 1000, 50, 5000),),  # another disk
        (disk_line("vda", 99, 1000, 50, 5000),),  # a counter fell
        (disk_line("vda", 101, 999, 50, 5000),),
        (disk_line("vda", 100, 1000, 49, 5000),),
        (disk_line("vda", 105, 1000, 50, 5000, reads=8),),  # a fall of the reads behind more writes
        (disk_line("vda", 105, 1000, 50, 5000).replace(" 5 8 6 0 ", " 5 8 5 0 "),),  # and of the discards
    ],
)
def test_a_reading_that_does_not_follow_leaves_no_record(helper: Any, later: tuple[str, ...]) -> None:
    sampler = readings(helper, (BASE,), later, (BASE,))
    sampler.thread.start()
    assert sampler.finish() is None


def test_time_the_kernel_adds_after_the_count_still_counts(helper: Any) -> None:
    """The kernel raises the number of a kind before its time; a reading in between takes nothing from the record."""
    steps = [(disk_line("vda", 1, 0, 0, 0),), (disk_line("vda", 2, 0, 0, 0),), (disk_line("vda", 2, 7, 0, 0),)]
    sampler = readings(helper, *steps)
    assert sampler.whole
    assert sampler.record()["writes"] == {"count": 1, "total_ms": 7, "slowest_ms": 0, "slowest_at_ms": 100}


def ended_job(helper: Any, monkeypatch: pytest.MonkeyPatch, *steps: tuple[str, ...]) -> Path:
    """The directory of a job whose disks showed `steps` while it ran, read by the sampler's own threads."""
    monkeypatch.setattr(helper, "DISK_INTERVAL", 0.002)
    directory = write_job(helper, "j-0a1b2c3d4e5f", None, {"state": "exited", "started_at": 1, "ended_at": 2})
    disks(helper, *steps[0])
    sampler = helper.MemorySampler(str(directory))
    sampler.start()
    for step in steps[1:]:
        taken = sampler.disk.at
        replaced = Path(helper.PROC_ROOT) / "diskstats.new"
        replaced.write_text("".join(step), encoding="ascii")
        replaced.replace(Path(helper.PROC_ROOT) / "diskstats")  # at once, as the kernel answers
        deadline = time.monotonic() + 10
        while sampler.disk.thread.is_alive() and sampler.disk.at < taken + 20 and time.monotonic() < deadline:
            time.sleep(0.001)
    sampler.finish()
    assert not sampler.disk.thread.is_alive()
    return directory


def test_the_disk_thread_reads_while_the_job_runs(
    helper: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Two slow writes that ended at different moments: only readings during the job tell them apart."""
    directory = ended_job(
        helper,
        monkeypatch,
        (disk_line("vda", 100, 1000, 0, 0),),
        (disk_line("vda", 101, 1300, 0, 0),),
        (disk_line("vda", 111, 1310, 0, 0),),
    )
    helper.main(["disk", "j-0a1b2c3d4e5f"])
    found = json.loads(capsys.readouterr().out)
    writes = found["writes"]
    assert (writes["count"], writes["total_ms"], writes["slowest_ms"]) == (11, 310, 300)
    assert found["slow_seconds"] == 1
    # the answer every runner knows does not name the record, and its last point lies at or after every moment
    timeline = helper.memory_timeline(str(directory))
    assert "disk" not in timeline
    assert writes["slowest_at_ms"] <= timeline["samples"][-1][0]


def test_a_job_without_a_whole_record_answers_not_found(
    helper: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ended_job(helper, monkeypatch, (BASE,), ())
    helper.main(["disk", "j-0a1b2c3d4e5f"])
    running = write_job(helper, "j-0a1b2c3d4e5e", '{"t": 0}\n{"t": 5', {"state": "running", "started_at": 1})
    helper.main(["disk", running.name])
    helper.main(["disk", "j-0a1b2c3d4e5d"])  # unknown
    assert [json.loads(line) for line in capsys.readouterr().out.splitlines()] == [{"error": "not_found"}] * 3


def test_a_vm_without_a_virtual_disk_has_no_record(helper: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    assert helper.disk_record(str(ended_job(helper, monkeypatch, ()))) is None


def test_the_first_reading_comes_before_the_command(helper: Any, run: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """What a short command writes at once counts: the baseline is read before it starts."""
    disks(helper, disk_line("vda", 100, 1000, 0, 0))

    class Writes(Child):
        def __init__(self, argv: list[str], **kwargs: Any) -> None:
            super().__init__(argv, **kwargs)
            disks(helper, disk_line("vda", 103, 1006, 0, 0))

    monkeypatch.setattr(helper.subprocess, "Popen", Writes)
    run([0])
    Sampler.disk.thread.start()
    assert Sampler.disk.finish()["writes"]["count"] == 3


def test_a_disk_thread_that_cannot_start_costs_the_record_only(helper: Any, tmp_path: Path) -> None:
    """The command runs already: its supervisor must go on to the timeout, the vault cleanup and the final state."""
    disks(helper, BASE)
    sampler = helper.MemorySampler(str(tmp_path))

    def refused() -> None:
        raise RuntimeError("can't start new thread")

    sampler.disk.thread.start = refused
    sampler.start()
    assert sampler.thread.is_alive()
    sampler.finish()
    assert helper.disk_record(str(tmp_path)) is None
    last = json.loads((tmp_path / helper.MEMORY_FILE).read_text(encoding="utf-8").splitlines()[-1])
    assert "end" in last
    assert "disk" not in last


def test_a_vault_job_ends_with_its_cleanup_when_no_reading_works(
    helper: Any, run: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every reading raises and the disk thread cannot start: the job ends by its limit, its items go."""
    cleared: list[str] = []

    class Refused(threading.Thread):
        def start(self) -> None:
            if self.name == "disk":
                raise RuntimeError("can't start new thread")
            super().start()

    def broken() -> None:
        raise MemoryError

    class Real(Sampler):
        def start(self) -> None:
            Sampler.disk.start()

        def finish(self) -> None:
            assert Sampler.disk.finish() is None

    monkeypatch.setattr(helper, "MemorySampler", Real)
    monkeypatch.setattr(helper.threading, "Thread", Refused)
    monkeypatch.setattr(helper, "disk_counters", broken)
    monkeypatch.setattr(helper, "take_secrets", lambda _job: {"env": {}, "mask": ["secret"]})
    monkeypatch.setattr(helper, "clear_vault", cleared.append)
    monkeypatch.setattr(helper, "pump", lambda reader, _path, _masker: helper.os.close(reader))
    state = run([None, -15], timeout=5, vault=True)
    assert (state["state"], state["reason"]) == ("timed_out", "timeout")
    assert cleared == ["j-0a1b2c3d4e5f"]
