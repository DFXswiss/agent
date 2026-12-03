"""U-RUN-metrics CPU health inside the VMs (CPU-HEALTH; `agent_runner.metrics.cpu`, 08-monitoring.md §1).

The work VM answer is what a Linux 6.8 guest prints for `cpu.WORKVM_ARGV` (trimmed); the guest answer is the `vm`
object of `GET /v1/metrics`. Every malformed shape of an untrusted guest is no value, never 0.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.metrics import cpu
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
    return {cpu.STAT: stat, cpu.PRESSURE_CPU: psi, cpu.LOADAVG: loadavg}


def test_parse_stat() -> None:
    counters, vcpus = cpu.parse_stat("\n" + STAT, 100)  # an empty line is no line
    # busy = user + nice + system + irq + softirq + steal = 160 ticks; total adds idle and iowait = 980 ticks
    assert counters == Counters(1_600_000, 9_800_000)
    assert vcpus == 2
    assert cpu.parse_stat("cpu  1 2 x 4 5 6 7 8\ncpu0 1\n", 100) == (None, 1)
    assert cpu.parse_stat("", 100) == (None, None)


def test_a_work_vm_answer() -> None:
    # the CPU pressure stays in percent, as the kernel reports it
    reading = cpu.parse_proc(files())
    assert reading == Reading(Counters(1_600_000, 9_800_000), 2, 25.31, 777, 3.5)


def test_the_sections_of_the_probe() -> None:
    text = "before\n==> /proc/stat <==\ncpu  1\n\n==> /proc/loadavg <==\n1.0 2 3\n==> /proc/stat <==\nagain\n"
    assert cpu.sections(text) == {"/proc/stat": "cpu  1\n", "/proc/loadavg": "1.0 2 3"}


@pytest.mark.parametrize(
    ("psi", "expected"),
    [
        ("", (None, None)),
        ("some avg10=100.5 avg60=0 avg300=0 total=1\n", (None, None)),  # above 100 % is no reading
        ("some avg10=nan avg60=0 avg300=0 total=1\n", (None, None)),
        ("some avg10=x total=1\n", (None, None)),  # not a number at all
        ("some avg10=1.0 avg60=0 avg300=0 total=x\n", (None, None)),
        ("full avg10=1.0 avg60=0 avg300=0 total=1\n", (None, None)),
        ("some avg10=0.00 avg60=0 avg300=0 total=0\n", (0.0, 0)),
    ],
)
def test_the_cpu_pressure(psi: str, expected: tuple[float | None, int | None]) -> None:
    assert cpu.parse_psi_some(psi) == expected


@pytest.mark.parametrize(("loadavg", "expected"), [("", None), ("x 1 2", None), ("nan 1", None), ("-1 0", None)])
def test_a_load_that_does_not_parse_is_none(loadavg: str, expected: float | None) -> None:
    assert cpu.parse_proc(files(loadavg=loadavg)).load1 == expected


def test_forged_tiny_values_are_rounded() -> None:
    """Root in a work VM can forge `/proc`: a tiny float would make the hub's `real` column refuse the item, so the
    load is rounded to 2 decimals and the pressure to 4."""
    forged = cpu.parse_proc(
        files(psi="some avg10=1e-50 avg60=0 avg300=0 total=5\n", loadavg="1e-50 1e-50 1e-50 1/2 3\n")
    )
    assert (forged.psi_some_avg10, forged.psi_some_total_usec, forged.load1) == (0.0, 5, 0.0)
    assert cpu.parse_proc(files(loadavg="1.23456 0 0 1/2 3\n")).load1 == 1.23
    assert cpu.from_guest({"cpu_psi_some_avg10": 1.5e-45, "load1": 1e-50}) == Reading(None, None, 0.0, None, 0.0)


def test_from_guest() -> None:
    assert cpu.from_guest(None) is None
    vm: dict[str, Any] = {
        "cpu_usage_usec": 160,
        "cpu_total_usec": 980,
        "cpu_psi_some_avg10": 25.0,
        "cpu_psi_some_total_usec": 7,
        "load1": 1.5,
    }
    assert cpu.from_guest(vm) == Reading(Counters(160, 980), None, 25.0, 7, 1.5)
    # an older guest: no total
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


@pytest.mark.parametrize(
    ("value", "expected"), [(0, 0.0), (25.31, 25.31), (100, 100.0), (100.5, None), (True, None), ("1", None)]
)
def test_percent(value: object, expected: float | None) -> None:
    assert cpu.percent(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [(0, 0.0), (0.25, 0.25), (1, 1.0), (1.5, None), (-0.1, None), (True, None), (float("nan"), None), ("0.5", None)],
)
def test_ratio(value: object, expected: float | None) -> None:
    assert cpu.ratio(value) == expected


@pytest.mark.parametrize(
    ("busy", "vcpus", "expected"),
    [(0.6, 4, 0.8), (0.75, 4, 1.0), (0.9, 4, 1.0), (0.5, 2, 1.0), (0.3, 2, 0.6), (0.4, 1, 0.4), (0.4, None, None)],
)
def test_job_busy(busy: float, vcpus: int | None, expected: float | None) -> None:
    """#374: the job slice of a work VM may use vCPUs - 1, so 60 % of 4 vCPUs is 80 % of what its jobs may use."""
    assert cpu.job_busy(busy, vcpus) == (None if expected is None else pytest.approx(expected))


def test_the_busy_share_needs_two_answers() -> None:
    tracker = Tracker()
    first = tracker.sample("wvm-0a1b2c3d", Reading(Counters(100, 1000), 4, 1.0, 5, 0.5), workvm=True)
    assert first == Cpu("ok", None, 1.0, 5, 0.5, None)  # no earlier answer: null, never 0
    second = tracker.sample("wvm-0a1b2c3d", Reading(Counters(550, 1500), 4, 30.0, 9, 3.9), workvm=True)
    assert second.busy_ratio == 0.9
    assert second.fields() == {
        "cpu_busy_ratio": 0.9,
        "cpu_psi_some_avg10": 30.0,
        "cpu_psi_some_total_usec": 9,
        "load1": 3.9,
        "cpu_job_busy_ratio": 1.0,  # 90 % of 4 vCPUs is more than the 3 its jobs may use
        "cpu_probe": "ok",
    }
    # the VM restarted: its counters fell, no share for this answer
    assert tracker.sample("wvm-0a1b2c3d", Reading(Counters(10, 100), 4), workvm=True).busy_ratio is None
    # no answer (a probe that timed out, typical of a VM at its limit): unavailable, but the counters are kept, so the
    # next answer gives the share since the last one - 10 of 100 µs busy across the missed round
    assert tracker.sample("wvm-0a1b2c3d", None) is MISSING
    later = tracker.sample("wvm-0a1b2c3d", Reading(Counters(20, 200), 4), workvm=True)
    assert (later.busy_ratio, later.job_busy_ratio) == (0.1, 0.133333)
    # a workgroup VM has no job limit; an answer without counters is unavailable
    tracker.sample("vm-0a1b2c3d", Reading(Counters(0, 100), 4))
    assert tracker.sample("vm-0a1b2c3d", Reading(Counters(50, 200), 4)).job_busy_ratio is None
    assert tracker.sample("vm-0a1b2c3d", Reading(None, 4)) is MISSING
    # without the vCPUs the share of the job limit is unknown, the busy share is not
    tracker.sample("wvm-0a1b2c3e", Reading(Counters(0, 100), None), workvm=True)
    unknown = tracker.sample("wvm-0a1b2c3e", Reading(Counters(50, 200), None), workvm=True)
    assert (unknown.busy_ratio, unknown.job_busy_ratio) == (0.5, None)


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
        "cpu_job_busy_ratio": None,
        "cpu_probe": "unavailable",
    }
