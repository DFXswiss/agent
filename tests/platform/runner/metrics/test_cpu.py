"""U-RUN-metrics CPU health inside the VMs (CPU-HEALTH; `agent_runner.metrics.cpu`, 08-monitoring.md §1).

The work VM answer is what a Linux 6.8 guest prints for `memory.WORKVM_ARGV` (trimmed); the guest answer is the `vm`
object of `GET /v1/metrics`. Every malformed shape of an untrusted guest is no value, never 0.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.metrics import cpu, memory
from agent_runner.metrics.cpu import MISSING, Counters, Cpu, Reading, Tracker

STAT = (
    "cpu  100 5 50 800 20 3 2 0 0 0\n"
    "cpu0 50 2 25 400 10 1 1 0 0 0\n"
    "cpu1 50 3 25 400 10 2 1 0 0 0\n"
    "intr 12345\nctxt 999\n"
)
PSI_CPU = "some avg10=25.31 avg60=10.00 avg300=2.00 total=777\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=0\n"
LOADAVG = "3.50 2.10 1.00 4/321 9876\n"


def files(stat: str = STAT, psi: str = PSI_CPU, loadavg: str = LOADAVG) -> dict[str, str]:
    return {memory.STAT: stat, memory.PRESSURE_CPU: psi, memory.LOADAVG: loadavg}


def test_parse_stat() -> None:
    counters, vcpus = cpu.parse_stat("\n" + STAT, 100)  # an empty line is no line
    # busy = user + nice + system + irq + softirq + steal = 160 ticks; total adds idle and iowait = 980 ticks
    assert counters == Counters(1_600_000, 9_800_000)
    assert vcpus == 2
    assert cpu.parse_stat("cpu  1 2 x 4 5 6 7 8\ncpu0 1\n", 100) == (None, 1)
    assert cpu.parse_stat("", 100) == (None, None)


def test_a_work_vm_answer() -> None:
    reading = cpu.parse_proc(files())
    assert reading == Reading(Counters(1_600_000, 9_800_000), 2, 0.2531, 777, 3.5)


@pytest.mark.parametrize(("loadavg", "expected"), [("", None), ("x 1 2", None), ("nan 1", None), ("-1 0", None)])
def test_a_load_that_does_not_parse_is_none(loadavg: str, expected: float | None) -> None:
    assert cpu.parse_proc(files(loadavg=loadavg)).load1 == expected


def test_from_guest() -> None:
    assert cpu.from_guest(None) is None
    vm: dict[str, Any] = {
        "cpu_usage_usec": 160,
        "cpu_total_usec": 980,
        "cpu_count": 2,
        "cpu_psi_some_avg10": 0.25,
        "cpu_psi_some_total_usec": 7,
        "load1": 1.5,
    }
    assert cpu.from_guest(vm) == Reading(Counters(160, 980), 2, 0.25, 7, 1.5)
    # an older guest: no total, no vCPUs
    assert cpu.from_guest({"cpu_usage_usec": 160, "load1": 0.1}) == Reading(None, None, None, None, 0.1)
    # busy above the total is no counter
    above = cpu.from_guest({**vm, "cpu_usage_usec": 981})
    assert above is not None
    assert above.counters is None


@pytest.mark.parametrize(
    ("value", "expected"), [(1, 1), (1024, 1024), (0, None), (1025, None), (True, None), (2.0, None)]
)
def test_vcpus(value: object, expected: int | None) -> None:
    assert cpu.vcpus(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"), [(0, 0.0), (2.5, 2.5), (True, None), ("1", None), (float("inf"), None), (1e7, None)]
)
def test_load(value: object, expected: float | None) -> None:
    assert cpu.load(value) == expected


def test_the_busy_share_needs_two_answers() -> None:
    tracker = Tracker()
    first = tracker.sample("wvm-0a1b2c3d", Reading(Counters(100, 1000), 4, 0.01, 5, 0.5))
    assert first == Cpu("ok", None, 0.01, 5, 0.5, 4)  # no earlier answer: null, never 0
    second = tracker.sample("wvm-0a1b2c3d", Reading(Counters(550, 1500), 4, 0.3, 9, 3.9))
    assert second.busy_ratio == 0.9
    assert second.fields() == {
        "cpu_busy_ratio": 0.9,
        "cpu_psi_some_avg10": 0.3,
        "cpu_psi_some_total_usec": 9,
        "load1": 3.9,
        "vcpus": 4,
        "cpu_probe": "ok",
    }
    # the VM restarted: its counters fell, no share for this answer
    assert tracker.sample("wvm-0a1b2c3d", Reading(Counters(10, 100), 4)).busy_ratio is None
    # no answer (a probe that timed out, typical of a VM at its limit): unavailable, but the counters are kept, so the
    # next answer gives the share since the last one - 10 of 100 µs busy across the missed round
    assert tracker.sample("wvm-0a1b2c3d", None) is MISSING
    assert tracker.sample("wvm-0a1b2c3d", Reading(Counters(20, 200), 4)).busy_ratio == 0.1
    # an answer without counters or vCPUs is unavailable too
    assert tracker.sample("vm-0a1b2c3d", Reading(None, 4)) is MISSING
    assert tracker.sample("vm-0a1b2c3d", Reading(Counters(1, 2), None)) is MISSING


def test_forget_drops_gone_vms() -> None:
    tracker = Tracker()
    tracker.sample("a", Reading(Counters(1, 10), 1))
    tracker.sample("b", Reading(Counters(1, 10), 1))
    tracker.forget({"b"})
    assert set(tracker.previous) == {"b"}


def test_an_unavailable_sample_has_no_value() -> None:
    assert MISSING.fields() == {
        "cpu_busy_ratio": None,
        "cpu_psi_some_avg10": None,
        "cpu_psi_some_total_usec": None,
        "load1": None,
        "vcpus": None,
        "cpu_probe": "unavailable",
    }
