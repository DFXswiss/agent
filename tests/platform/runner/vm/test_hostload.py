"""U-RUN-vm host load: the CPU use and the RAM use of the runner device for the hub's load score (ADR-819 section 2,
05-runner.md section 3.4) - the macOS and the Linux readings, the first reading, counters that wrap or go backwards,
unreadable probes, and both figures or neither."""

from __future__ import annotations

import ctypes
from pathlib import Path
from typing import Any

import pytest

from agent_runner.vm import hostload
from agent_runner.vm.hostload import CpuTicks, HostLoad, MachCpu

PROC_STAT = "cpu  1000 50 300 8000 150 20 30 10 5 0\ncpu0 500 25 150 4000 75 10 15 5 2 0\nintr 12345\n"
MEMINFO = "MemTotal:       32768000 kB\nMemFree:         1000000 kB\nMemAvailable:   24576000 kB\nBuffers: 5 kB\n"
GIB = 1024


def test_a_percentage_is_whole_rounded_half_up_and_capped() -> None:
    assert [hostload.percent(part, 200) for part in (0, 1, 2, 3, 199, 200)] == [0, 1, 1, 2, 100, 100]
    assert hostload.percent(1, 1000) == 0
    assert hostload.percent(5, 1000) == 1  # 0.5 rounds up
    assert hostload.percent(300, 200) == 100  # never over the whole device
    assert hostload.percent(-5, 200) == 0


def test_the_cpu_use_is_the_busy_share_between_two_readings() -> None:
    """`busy = 100 x (1 - idle_delta / total_delta)` of the kernel's cumulative counters, not the load average."""
    before = CpuTicks(idle=1000, total=4000)
    assert hostload.busy_pct(before, CpuTicks(idle=1600, total=5000)) == 40
    assert hostload.busy_pct(before, CpuTicks(idle=1000, total=5000)) == 100  # no idle tick at all
    assert hostload.busy_pct(before, CpuTicks(idle=2000, total=5000)) == 0
    # no measurement: the counters did not move, went backwards, or moved more in idle than in total
    assert hostload.busy_pct(before, before) is None
    assert hostload.busy_pct(before, CpuTicks(idle=900, total=5000)) is None
    assert hostload.busy_pct(before, CpuTicks(idle=1100, total=3000)) is None
    assert hostload.busy_pct(before, CpuTicks(idle=3000, total=5000)) is None


def test_the_ticks_between_two_readings_are_busy_and_all() -> None:
    before = CpuTicks(idle=1000, total=4000)
    assert hostload.moved(before, CpuTicks(idle=1600, total=5000)) == (400, 1000)
    assert hostload.moved(before, before) is None


def test_the_reader_of_the_counters_is_the_one_of_the_host() -> None:
    assert isinstance(hostload.cpu_reader("darwin"), MachCpu)
    assert hostload.cpu_reader("linux") is hostload.proc_cpu


def test_the_mach_counters_wrap_at_32_bits() -> None:
    wrap = hostload.MACH_WRAP
    before = CpuTicks(idle=wrap - 100, total=wrap - 400, wrap=wrap)
    # both counters passed 2^32 in the interval: 1000 ticks, 250 of them idle
    assert hostload.busy_pct(before, CpuTicks(idle=150, total=600, wrap=wrap)) == 75
    assert hostload.busy_pct(before, CpuTicks(idle=wrap - 100, total=wrap - 400, wrap=wrap)) is None
    # the idle counter cannot have moved further than the total: no measurement
    assert hostload.busy_pct(before, CpuTicks(idle=wrap - 200, total=wrap - 300, wrap=wrap)) is None


def test_the_linux_reading_of_the_cpu_time() -> None:
    """The first line of `/proc/stat`: idle is `idle + iowait`, the total the first eight counters (guest time is
    part of user and nice already)."""
    assert hostload.parse_proc_stat(PROC_STAT) == CpuTicks(idle=8150, total=9560)
    assert hostload.parse_proc_stat("cpu  1 2 3 4 5\n") == CpuTicks(idle=9, total=15)  # an old kernel: five counters
    for text in ("", "cpu0 1 2 3 4 5 6\n", "cpu  1 2 3 4\n", "cpu  1 2 x 4 5 6\n", "intr 1 2 3 4 5 6 7\n"):
        assert hostload.parse_proc_stat(text) is None


def test_the_linux_reading_of_the_ram_use() -> None:
    """`100 x (MemTotal - MemAvailable) / MemTotal`."""
    assert hostload.parse_meminfo(MEMINFO) == 25
    assert hostload.parse_meminfo("MemTotal: 1000 kB\nMemAvailable: 0 kB\n") == 100
    assert hostload.parse_meminfo("MemTotal: 1000 kB\nMemAvailable: 1000 kB\n") == 0
    for text in (
        "",
        "MemTotal: 1000 kB\n",
        "MemAvailable: 10 kB\n",
        "MemTotal: 0 kB\nMemAvailable: 0 kB\n",
        "MemTotal: 1000 kB\nMemAvailable: 1001 kB\n",  # cannot be true
        "MemTotal: many kB\nMemAvailable: 10 kB\n",
        "MemTotal:\nMemAvailable: 10 kB\n",
    ):
        assert hostload.parse_meminfo(text) is None


def test_the_files_of_proc_are_read_or_give_no_measurement(tmp_path: Path) -> None:
    stat, meminfo, missing = tmp_path / "stat", tmp_path / "meminfo", tmp_path / "missing"
    stat.write_text(PROC_STAT, encoding="ascii")
    meminfo.write_text(MEMINFO, encoding="ascii")
    assert hostload.read_text(stat) == PROC_STAT
    assert hostload.read_text(missing) is None
    assert hostload.read_text(tmp_path) is None  # a directory: unreadable, not an error
    assert hostload.proc_cpu(stat) == CpuTicks(idle=8150, total=9560)
    assert hostload.proc_cpu(missing) is None
    assert hostload.proc_memory(meminfo) == 25
    assert hostload.proc_memory(missing) is None


class Library:
    """The system library of macOS as `MachCpu` uses it: `mach_host_self` and `host_statistics`, which fills the four
    tick counters user, system, idle and nice."""

    def __init__(self, ticks: tuple[int, ...] = (700, 200, 3000, 100), *, refused: int = 0, count: int = 4) -> None:
        self.ticks, self.refused, self.count = ticks, refused, count
        self.ports = 0
        self.asked: list[tuple[Any, int]] = []
        self.mach_host_self = self._host
        self.host_statistics = self._statistics

    def _host(self) -> int:
        self.ports += 1
        return 2563

    def _statistics(self, host: Any, flavor: int, out: Any, count: Any) -> int:
        self.asked.append((host, flavor))
        for index, value in enumerate(self.ticks):
            out[index] = value
        ctypes.cast(count, ctypes.POINTER(ctypes.c_uint))[0] = self.count
        return self.refused


class Functions:
    """Attributes that take `restype` and `argtypes` like the functions of a `ctypes` library."""

    def __init__(self, library: Library) -> None:
        self.library = library
        self.mach_host_self = Function(library.mach_host_self)
        self.host_statistics = Function(library.host_statistics)


class Function:
    def __init__(self, call: Any) -> None:
        self.call = call
        self.restype: Any = None
        self.argtypes: Any = None

    def __call__(self, *args: Any) -> Any:
        return self.call(*args)


def test_the_macos_reading_of_the_cpu_time() -> None:
    """`host_statistics(HOST_CPU_LOAD_INFO)`: user, system, idle and nice summed over all cores; the library and the
    host port are taken once and kept."""
    library = Library()
    functions = Functions(library)
    loads: list[int] = []

    def load() -> Any:
        loads.append(1)
        return functions

    read = MachCpu(load)
    assert read() == CpuTicks(idle=3000, total=4000, wrap=hostload.MACH_WRAP)
    library.ticks = (900, 300, 3600, 200)
    assert read() == CpuTicks(idle=3600, total=5000, wrap=hostload.MACH_WRAP)
    assert (len(loads), library.ports) == (1, 1)
    assert library.asked == [(2563, hostload.HOST_CPU_LOAD_INFO)] * 2
    assert functions.host_statistics.restype is ctypes.c_int
    assert functions.mach_host_self.restype is ctypes.c_uint
    assert len(functions.host_statistics.argtypes) == 4


def test_an_unreadable_macos_probe_gives_no_reading() -> None:
    def missing() -> Any:
        raise OSError("no such library")

    assert MachCpu(missing)() is None
    assert MachCpu(object)() is None  # a library without the two calls
    assert MachCpu(lambda: Functions(Library(refused=5)))() is None  # the kernel refuses (KERN_FAILURE)
    assert MachCpu(lambda: Functions(Library(count=3)))() is None  # fewer counters than asked for
    # elsewhere than on macOS the system library is not there: no reading, no error
    with pytest.raises(OSError, match="libSystem"):
        hostload.libsystem()
    assert MachCpu()() is None


def readings(*found: CpuTicks | None) -> Any:
    rest = iter(found)
    return lambda: next(rest)


def test_the_first_reading_gives_no_cpu_figure_and_every_reading_is_kept() -> None:
    """The first heartbeat after the runner starts has no previous reading; a reading that cannot be taken leaves the
    next one without a figure as well, and the one after covers one interval again."""
    load = HostLoad(
        cpu=readings(
            CpuTicks(1000, 4000), CpuTicks(1600, 5000), None, CpuTicks(2000, 7000), CpuTicks(2100, 8000),
            CpuTicks(2000, 7900), CpuTicks(2500, 8900),
        ),
        memory=lambda: 50,
    )  # fmt: skip
    found = [load.cpu_use_pct() for _ in range(7)]
    # first: none; then 40 % busy; unreadable; after the gap none; 90 %; backwards: none; then from that reading
    assert found == [None, 40, None, None, 90, None, 50]
    assert load.previous == CpuTicks(2500, 8900)


def test_the_ram_use_of_a_mac_comes_from_the_memory_in_use_of_the_installed_ram() -> None:
    """macOS: used is anonymous less purgeable + wired + compressor of `vm_stat` (ADR-953 decision 1; the file cache is
    free; handed in by the caller, None when its newest probe failed) over `hw.memsize`; a reading that cannot be true
    gives no figure."""
    load = HostLoad(platform="darwin")
    assert isinstance(load.cpu, MachCpu)
    assert load.memory() is None
    assert load.memory_use_pct(512 * GIB, 128 * GIB) == 25
    assert load.memory_use_pct(512 * GIB, 0) == 0
    assert load.memory_use_pct(512 * GIB, 512 * GIB) == 100
    assert load.memory_use_pct(512 * GIB, None) is None  # the probe failed: no stand-in
    assert load.memory_use_pct(512 * GIB, 513 * GIB) is None  # more in use than installed
    assert load.memory_use_pct(512 * GIB, -1) is None


def test_the_ram_use_of_a_linux_host_is_its_own_reading() -> None:
    load = HostLoad(platform="linux")
    assert (load.cpu, load.memory) == (hostload.proc_cpu, hostload.proc_memory)
    assert HostLoad(memory=lambda: 37, platform="linux").memory_use_pct(512 * GIB, None) == 37
    # without that reading the memory the caller measured counts, as on a Mac
    assert HostLoad(memory=lambda: None, platform="linux").memory_use_pct(512 * GIB, 128 * GIB) == 25


def test_a_measurement_has_both_figures_or_neither() -> None:
    """A heartbeat with only one figure would be invalid; the CPU counters are read in every case, so the next
    measurement covers one interval."""
    ticks = (CpuTicks(1000, 4000), CpuTicks(1600, 5000), CpuTicks(1700, 6000), CpuTicks(2700, 7000), None)
    memory: list[int | None] = [50, 50, None, 61, 61]
    load = HostLoad(cpu=readings(*ticks), memory=lambda: memory.pop(0))
    found = [load.measure(512 * GIB, None) for _ in ticks]
    assert found == [
        {},  # the first reading: no CPU figure
        {"cpu_use_pct": 40, "memory_use_pct": 50},
        {},  # no RAM figure - but the counters were read:
        {"cpu_use_pct": 0, "memory_use_pct": 61},  # ... so this one covers its own interval only
        {},  # the counters cannot be read
    ]


def test_the_real_host_is_measured_without_a_process() -> None:
    """On the machine running the test (Linux in CI, a Mac at a desk): two readings give whole percentages from 0 to
    100 or, where a probe is not there, nothing - never an error."""
    load = HostLoad()
    load.measure(512 * GIB, 128 * GIB)
    found = load.measure(512 * GIB, 128 * GIB)
    assert set(found) in (set(), {"cpu_use_pct", "memory_use_pct"})
    assert all(isinstance(value, int) and 0 <= value <= 100 for value in found.values())
