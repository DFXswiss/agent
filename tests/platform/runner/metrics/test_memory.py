"""U-RUN-metrics memory health inside the VMs (MEMORY-HEALTH; `agent_runner.metrics.memory`, 08-monitoring.md §1).

The parsers run against the text a Linux 6.8 guest prints for `tail -n +1 /proc/meminfo /proc/pressure/memory
/proc/vmstat ...` (trimmed to the lines that matter plus neighbours) and against every malformed shape an untrusted
guest could send.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.metrics import memory
from agent_runner.metrics.memory import MISSING, Memory

MEMINFO = "MemTotal:        8132508 kB\nMemFree:         6012340 kB\nMemAvailable:    7516304 kB\nBuffers:     1 kB\n"
PSI = "some avg10=1.25 avg60=0.40 avg300=0.08 total=123456\nfull avg10=0.50 avg60=0.10 avg300=0.02 total=4567\n"
VMSTAT = "nr_free_pages 1866243\npgmajfault 341\noom_kill 2\nnuma_hit 4482934\n"


def answer(meminfo: str | None = MEMINFO, psi: str | None = PSI, vmstat: str | None = VMSTAT, **more: str) -> str:
    """What `tail -n +1` prints for the files (a file of None is left out, as for a kernel without it)."""
    files = {memory.MEMINFO: meminfo, memory.PRESSURE_MEMORY: psi, memory.VMSTAT: vmstat, **more}
    return "\n".join(f"==> {path} <==\n{text}" for path, text in files.items() if text is not None)


def parse(meminfo: str | None = MEMINFO, psi: str | None = PSI, vmstat: str | None = VMSTAT) -> Memory:
    return memory.parse_proc(memory.sections(answer(meminfo, psi, vmstat)))


def test_a_complete_work_vm_answer() -> None:
    found = parse()
    assert found == Memory(
        "ok",
        used_bytes=(8132508 - 7516304) * 1024,
        total_bytes=8132508 * 1024,
        available_bytes=7516304 * 1024,
        psi_some_avg10=0.0125,
        psi_full_avg10=0.005,
        psi_some_total_usec=123456,
        psi_full_total_usec=4567,
        oom_kills_total=2,
    )
    assert found.fields() == {
        "mem_used_bytes": (8132508 - 7516304) * 1024,
        "mem_total_bytes": 8132508 * 1024,
        "mem_available_bytes": 7516304 * 1024,
        "mem_psi_some_avg10": 0.0125,
        "mem_psi_full_avg10": 0.005,
        "mem_psi_some_total_usec": 123456,
        "mem_psi_full_total_usec": 4567,
        "oom_kills_total": 2,
        "mem_probe": "ok",
    }


def test_sections_keep_the_files_apart() -> None:
    text = "noise before\n" + answer(**{memory.PRESSURE_CPU: "some avg10=50.00 total=9\n"})
    files = memory.sections(text + "\n==> /proc/meminfo <==\nMemTotal: 1 kB\n")  # a repeated path is no file
    assert set(files) == {memory.MEMINFO, memory.PRESSURE_MEMORY, memory.VMSTAT, memory.PRESSURE_CPU}
    assert files[memory.MEMINFO].startswith("MemTotal:        8132508 kB")
    assert "MemTotal: 1 kB" not in files[memory.MEMINFO]
    # the CPU pressure never counts as memory pressure
    assert memory.parse_proc(files).psi_some_avg10 == 0.0125
    assert memory.sections("MemTotal: 1 kB\n") == {}


def test_lines_of_a_psi_file_other_than_some_and_full_are_left_out() -> None:
    assert memory.parse_psi("\nother avg10=5.00 total=1\nsome avg10=1.00 total=2\n") == {
        "psi_some_avg10": 0.01,
        "psi_some_total_usec": 2,
    }


def test_a_kernel_without_psi_and_oom_line_still_measures_meminfo() -> None:
    found = parse(psi=None, vmstat="nr_free_pages 1\n")
    assert found.probe == "ok"
    assert (found.psi_some_avg10, found.psi_full_total_usec, found.oom_kills_total) == (None, None, None)


def test_available_above_total_or_no_total_is_no_measurement() -> None:
    # no kernel reports that (a root session may replace /proc/meminfo): never a used 0 that reads "enough reserve"
    assert parse("MemTotal: 10 kB\nMemAvailable: 20 kB\n") is MISSING
    assert parse("MemTotal: 0 kB\nMemAvailable: 0 kB\n") is MISSING
    assert memory.from_guest({"mem_total_bytes": 10, "mem_available_bytes": 11}) is MISSING
    full = parse("MemTotal: 10 kB\nMemAvailable: 10 kB\n")
    assert (full.probe, full.used_bytes, full.available_bytes) == ("ok", 0, 10240)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "MemTotal: 10 kB\n",
        "MemAvailable: 10 kB\n",
        "MemTotal: 10 MB\nMemAvailable: 5 kB\n",
        "MemTotal: ten kB\nMemAvailable: 5 kB\n",
        "MemTotal: 10 kB\nMemAvailable: 99999999999999999 kB\n",
        "MemTotal: 9007199254740991 kB\nMemAvailable: 5 kB\n",
        "MemTotal 10 kB\nMemAvailable 5 kB\n",
    ],
)
def test_without_both_meminfo_values_the_sample_is_unavailable(text: str) -> None:
    assert parse(text) is MISSING


@pytest.mark.parametrize(
    ("line", "ratio", "total"),
    [
        ("some avg10=0.00 avg60=0 avg300=0 total=0", 0.0, 0),
        ("some avg10=100.00 total=5", 1.0, 5),
        ("some", None, None),
        ("some avg10=x total=5", None, None),
        ("some avg10=nan total=5", None, None),
        ("some avg10=inf total=5", None, None),
        ("some avg10=-1 total=5", None, None),
        ("some avg10=100.5 total=5", None, None),
        ("some avg10=1.00", None, None),
        ("some avg10=1.00 total=-5", None, None),
        ("some avg10=1.00 total=99999999999999999", None, None),
    ],
)
def test_psi_lines(line: str, ratio: float | None, total: int | None) -> None:
    found = parse(psi=line + "\n")
    assert (found.psi_some_avg10, found.psi_some_total_usec) == (ratio, total)


@pytest.mark.parametrize(
    ("line", "kills"),
    [("oom_kill 0", 0), ("oom_kill 7", 7), ("oom_kill x", None), ("oom_kill", None), ("oom_kill -1", None)],
)
def test_oom_line(line: str, kills: int | None) -> None:
    assert parse(vmstat=line + "\n").oom_kills_total == kills


def test_from_guest() -> None:
    assert memory.from_guest(None) is MISSING
    # a guest older than MEMORY-HEALTH (0.31.0 and before): its mem_used_bytes is MemTotal - MemAvailable inside it
    assert memory.from_guest({"mem_total_bytes": 10, "mem_used_bytes": 4}) == Memory("ok", 4, 10, 6)
    assert memory.from_guest({"mem_total_bytes": 10, "mem_used_bytes": 11}) is MISSING  # not a measurement
    assert memory.from_guest({"mem_total_bytes": 10}) is MISSING
    assert memory.from_guest({"mem_used_bytes": 4}) is MISSING
    # a new guest whose MemAvailable is broken is not measured, whatever its used bytes say
    assert memory.from_guest({"mem_total_bytes": 10, "mem_used_bytes": 4, "mem_available_bytes": -1}) is MISSING
    vm: dict[str, Any] = {
        "mem_total_bytes": 100,
        "mem_available_bytes": 30,
        "mem_psi_some_avg10": 0.02,
        "mem_psi_full_avg10": 0,
        "mem_psi_some_total_usec": 5,
        "mem_psi_full_total_usec": 1,
        "oom_kills_total": 0,
    }
    assert memory.from_guest(vm) == Memory("ok", 70, 100, 30, 0.02, 0.0, 5, 1, 0)
    broken = {**vm, "mem_psi_some_avg10": True, "mem_psi_full_avg10": 2, "oom_kills_total": -1}
    assert memory.from_guest(broken) == Memory("ok", 70, 100, 30, None, None, 5, 1, None)


@pytest.mark.parametrize(
    ("value", "expected"),
    [(0, 0.0), (1, 1.0), (0.5, 0.5), (True, None), ("0.5", None), (float("nan"), None), (1.5, None), (-0.1, None)],
)
def test_ratio(value: object, expected: float | None) -> None:
    assert memory.ratio(value) == expected


@pytest.mark.parametrize(("value", "expected"), [(0, 0), (5, 5), (-1, None), (True, None), (2**53, None), (1.0, None)])
def test_count(value: object, expected: int | None) -> None:
    assert memory.count(value) == expected


def test_an_unavailable_sample_has_no_value() -> None:
    assert MISSING.fields() == {
        "mem_used_bytes": None,
        "mem_total_bytes": None,
        "mem_available_bytes": None,
        "mem_psi_some_avg10": None,
        "mem_psi_full_avg10": None,
        "mem_psi_some_total_usec": None,
        "mem_psi_full_total_usec": None,
        "oom_kills_total": None,
        "mem_probe": "unavailable",
    }
