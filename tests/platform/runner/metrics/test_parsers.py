"""U-RUN-metrics parsers of every probe command against recorded output, including failure output (08-monitoring.md
sections 1 and 7)."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_runner.metrics import parsers
from agent_runner.metrics.cpu import Counters
from agent_runner.metrics.parsers import ProbeError, Process, ProcessStat

from .conftest import fixture

CONTRACT_FIXTURES = Path(__file__).parents[4] / "contracts" / "fixtures" / "guest" / "metrics.response"


def test_sysctl() -> None:
    assert parsers.parse_sysctl(fixture("sysctl.txt")) == (34359738368, 10, 1795218247)


@pytest.mark.parametrize(
    "text",
    ["34359738368\n10\n", "34359738368\n10\nnot a boot time\n", "34359738368\nten\n{ sec = 1, usec = 0 }\n",
     "34359738368\n0\n{ sec = 1, usec = 0 }\n", ""],
)  # fmt: skip
def test_sysctl_failures(text: str) -> None:
    with pytest.raises(ProbeError):
        parsers.parse_sysctl(text)


def test_top_uses_the_last_sample() -> None:
    assert parsers.parse_top_idle(fixture("top.txt")) == 78.83


@pytest.mark.parametrize("text", ["", "Processes: 1 total\n", "CPU usage: 1.0% user, 1.0% sys, 120.5% idle\n"])
def test_top_failures(text: str) -> None:
    with pytest.raises(ProbeError):
        parsers.parse_top_idle(text)


def test_vm_stat() -> None:
    """ADR-953: used is what macOS counts as used - app memory (anonymous less purgeable) + wired + compressor."""
    used = (983563 - 838) + 163533 + 343534
    assert parsers.parse_vm_stat(fixture("vm_stat.txt") + "not a counter line\n") == used * 16384


VM_STAT_HEAD = "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"


def test_vm_stat_counts_the_file_cache_as_free() -> None:
    """ADR-953: the active file cache is no used memory (the OS gives it back; `memory_pressure` counts it as free),
    inactive app memory is - the former reading `Pages active` + wired + compressor had both the wrong way round."""
    text = VM_STAT_HEAD + "".join(
        f"{name}: {count}.\n"
        for name, count in (
            ("Pages free", 1000),
            ("Pages active", 900_000),  # mostly file cache: the VM disk images read through the host
            ("Pages inactive", 200_000),
            ("Pages wired down", 100_000),
            ("Pages purgeable", 20_000),
            ("File-backed pages", 800_000),
            ("Anonymous pages", 300_000),
            ("Pages occupied by compressor", 50_000),
        )
    )
    assert parsers.parse_vm_stat(text) == (300_000 - 20_000 + 100_000 + 50_000) * 16384


def test_vm_stat_purgeable_never_makes_app_memory_negative() -> None:
    text = VM_STAT_HEAD + (
        "Pages active: 9.\nPages wired down: 5.\nPages purgeable: 50.\nAnonymous pages: 10.\n"
        "Pages occupied by compressor: 2.\n"
    )
    assert parsers.parse_vm_stat(text) == (0 + 5 + 2) * 16384


def test_vm_stat_without_anonymous_pages_keeps_the_former_reading() -> None:
    text = VM_STAT_HEAD + "Pages active: 9.\nPages wired down: 5.\nPages purgeable: 3.\n"
    text += "Pages occupied by compressor: 2.\n"
    assert parsers.parse_vm_stat(text) == (9 + 5 + 2) * 16384


@pytest.mark.parametrize(
    "text", ["", "Mach Virtual Memory Statistics\n", "(page size of 4096 bytes)\nPages active: 1.\n"]
)
def test_vm_stat_failures(text: str) -> None:
    with pytest.raises(ProbeError):
        parsers.parse_vm_stat(text)


def test_netstat_counts_active_non_tunnel_links() -> None:
    # en0 and awdl0 carry traffic; lo0, utun*, gif0*, stf0* and nan0* are left out; address rows are skipped.
    assert parsers.parse_netstat(fixture("netstat.txt")) == (6733903200 + 1028934, 111747567845 + 844937)


@pytest.mark.parametrize(
    "text", ["", "Iface Mtu\n", "Name Mtu Network\nen0 1500 <Link#1> 02:00:00:00:00:01 x 0 1 2 0 3 0\n"]
)
def test_netstat_failures(text: str) -> None:
    with pytest.raises(ProbeError):
        parsers.parse_netstat(text)


def test_lsof() -> None:
    text = fixture("lsof.txt").replace("{VZ}", "92995").replace("{LIMA}", "/lima/one")
    text += "p92989\nf9\nn/lima/two/disk\np100\nf3\nn/lima/two/disk\n"
    assert parsers.parse_lsof(text) == {"/lima/one/disk": [92995], "/lima/two/disk": [92989, 100]}
    assert parsers.parse_lsof("") == {}


@pytest.mark.parametrize("text", ["n/lima/disk\n", "pabc\n"])
def test_lsof_failures(text: str) -> None:
    with pytest.raises(ProbeError):
        parsers.parse_lsof(text)


@pytest.mark.parametrize(
    ("text", "seconds"), [("04:42", 282), ("1:02:03", 3723), ("01-02:04:42", 93882), ("12-00:00:00", 1036800)]
)
def test_etime(text: str, seconds: int) -> None:
    assert parsers.parse_etime(text) == seconds


def test_ps() -> None:
    assert parsers.parse_ps(fixture("ps.txt") + "\n") == {
        92989: ProcessStat(0.0, 143376 * 1024, 282),
        92995: ProcessStat(37.5, 1383216 * 1024, 93882),
    }


@pytest.mark.parametrize("text", ["1 2 3\n", "1 x 3 04:42\n", "1 -1 3 04:42\n", "1 inf 3 04:42\n", "1 0.0 3 4m\n"])
def test_ps_failures(text: str) -> None:
    with pytest.raises(ProbeError):
        parsers.parse_ps(text)


@pytest.mark.parametrize(
    ("text", "seconds"),
    [("0:00.00", 0.0), ("93:12.50", 5592.5), ("1204:07,25", 72247.25), ("01:02:03", 3723.0), ("2-01:02:03", 176523.0)],
)
def test_cpu_time(text: str, seconds: float) -> None:
    assert parsers.parse_cpu_time(text) == seconds


@pytest.mark.parametrize("text", ["", "-", "12", "1:2", "1:x0.00"])
def test_cpu_time_failures(text: str) -> None:
    with pytest.raises(ProbeError):
        parsers.parse_cpu_time(text)


def test_processes_of_the_whole_host() -> None:
    """A command keeps its spaces; a process without a time is there without values, so a later round knows it."""
    text = (
        "    1     0   0.1  20480 12-00:00:00  10:00.25 /sbin/launchd\n"
        "\n"
        "   20     1  37.5 143376       04:42   1:02.50 /opt/an example/bin/two  words  \n"
        "   21     1   0.0      0           -   0:00.00 (gone)\n"
        "   22     1   0.0      0       00:01         - (gone)\n"
        "   23    20   0.0    512       00:01   0:00.01\n"
    )
    assert parsers.parse_processes(text) == {
        1: Process(0, ProcessStat(0.1, 20480 * 1024, 1036800), 600.25, "/sbin/launchd"),
        20: Process(1, ProcessStat(37.5, 143376 * 1024, 282), 62.5, "/opt/an example/bin/two  words"),
        21: Process(1, None, None, "(gone)"),
        22: Process(1, None, None, "(gone)"),
        23: Process(20, ProcessStat(0.0, 512 * 1024, 1), 0.01, ""),
    }


@pytest.mark.parametrize(
    "text", ["", "1 0 0.1 20480 00:01\n", "1 x 0.1 20480 00:01 0:00.01 a\n", "1 0 0.1 20480 00:01 soon a\n"]
)
def test_processes_failures(text: str) -> None:
    with pytest.raises(ProbeError):
        parsers.parse_processes(text)


def test_top_mem_is_the_physical_footprint_per_pid() -> None:
    assert parsers.parse_top_mem(fixture("top-mem.txt") + "\n") == {92989: 24 * 1024**2, 92995: 8397 * 1024**2}
    units = "PID MEM\n1 512B\n2 12K+\n3 1.5G-\n4 2T\n5 77\n"
    assert parsers.parse_top_mem(units) == {1: 512, 2: 12 * 1024, 3: 3 * 1024**3 // 2, 4: 2 * 1024**4, 5: 77}
    assert parsers.parse_top_mem("PID MEM\n") == {}


@pytest.mark.parametrize("text", ["", "PID CPU\n1 2M\n", "PID MEM\n1\n", "PID MEM\n1 2X\n", "PID MEM\nx 2M\n"])
def test_top_mem_failures(text: str) -> None:
    with pytest.raises(ProbeError):
        parsers.parse_top_mem(text)


def test_nettop() -> None:
    assert parsers.parse_nettop(fixture("nettop.txt") + "garbage line\n") == {
        1: (0, 0),
        455: (0, 5904),
        92989: (2940810, 390411),
        462: (9898, 35217),
    }


@pytest.mark.parametrize("text", ["", "time,bytes_in\n"])
def test_nettop_failures(text: str) -> None:
    with pytest.raises(ProbeError):
        parsers.parse_nettop(text)


def test_pids_text() -> None:
    assert parsers.pids_text([3, 1, 3, 2]) == "1,2,3"


# -- guest --------------------------------------------------------------------------------------------------------


def guest_answer(name: str = "session-counters.json") -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((CONTRACT_FIXTURES / "valid" / name).read_text(encoding="utf-8"))
    return loaded


def test_guest_metrics_with_and_without_the_optional_counters() -> None:
    parsed = parsers.parse_guest_metrics(guest_answer())
    assert parsed.vm["cpu_usage_usec"] == 10
    assert parsed.load1 == 0.25
    (session,) = parsed.sessions
    assert session.state == "idle"
    assert session.values["egress_denied"] == 7
    assert session.values["mem_max_bytes"] is None
    basic = parsers.parse_guest_metrics(guest_answer("basic.json")).sessions[0]
    assert basic.values["hook_denies"] is None
    limited = guest_answer()
    limited["sessions"][0]["mem_max_bytes"] = 4096
    limited["vm"]["load1"] = 2
    parsed = parsers.parse_guest_metrics(limited)
    assert (parsed.sessions[0].values["mem_max_bytes"], parsed.load1) == (4096, 2.0)


def test_guest_metrics_carry_the_memory_inside_the_vm() -> None:
    """MemAvailable from `mem_total_bytes - mem_used_bytes`, the pressure fields when the guest sends them."""
    pressured = parsers.parse_guest_metrics(guest_answer("memory-pressure.json")).memory
    assert pressured is not None
    assert (pressured.total_bytes, pressured.available_bytes) == (8321499136, 8321499136 - 7247757312)
    assert (pressured.free_bytes, pressured.swap_total_bytes, pressured.oom_kills) == (107374182, 0, 0)
    assert (pressured.psi_some_avg10, pressured.psi_some_avg60) == (0.42, 0.13)
    assert (pressured.psi_full_avg10, pressured.psi_full_avg60) == (0.0, 0.0)
    older = parsers.parse_guest_metrics(guest_answer("basic.json")).memory
    assert older is not None
    assert (older.total_bytes, older.available_bytes, older.psi_some_avg60, older.oom_kills) == (2, 1, None, None)
    # the swap in use of the room check (ADR-364 addendum 1, contracts/changes/HOT-50-reserve.md); absent: None
    health = parsers.parse_guest_metrics(guest_answer("memory-health.json")).memory
    assert health is not None
    assert (health.swap_total_bytes, health.swap_used_bytes, health.psi_some_avg60) == (2147483648, 0, 0.13)
    assert older.swap_used_bytes is None


def test_guest_metrics_of_200_sessions_are_read_whole() -> None:
    data = guest_answer()
    (item,) = data["sessions"]
    data["sessions"] = [{**item, "session_id": f"01a1ee56-5e00-7003-8f1b-{n:012x}"} for n in range(200)]
    parsed = parsers.parse_guest_metrics(data)
    assert len(parsed.sessions) == 200  # no cap (ADR-088 section 3)


def _set(path: str, value: Any) -> Callable[[dict[str, Any]], None]:
    def change(data: dict[str, Any]) -> None:
        target: Any = data
        *parents, last = path.split(".")
        for part in parents:
            target = target[int(part)] if part.isdigit() else target[part]
        target[last] = value

    return change


def _drop_uptime(data: dict[str, Any]) -> None:
    del data["vm"]["uptime_seconds"]


CHANGES: dict[str, Callable[[dict[str, Any]], None]] = {
    "vm": _set("vm", []),
    "sessions": _set("sessions", {}),
    "duplicate": lambda data: data.update(sessions=data["sessions"] * 2),
    "load-bool": _set("vm.load1", True),
    "load-negative": _set("vm.load1", -0.5),
    "load-text": _set("vm.load1", "1"),
    "vm-field": _drop_uptime,
    "session-type": _set("sessions", ["x"]),
    "session-id": _set("sessions.0.session_id", "../etc"),
    "state": _set("sessions.0.state", "hacked"),
    "negative": _set("sessions.0.io_read_bytes", -1),
    "float": _set("sessions.0.tasks_current", 1.5),
    "optional": _set("sessions.0.oom_kills", "1"),
    "limit-too-big": _set("sessions.0.mem_max_bytes", 2**60),
    "psi-above-100": _set("vm.mem_psi_some_avg60", 100.5),
    "psi-text": _set("vm.mem_psi_full_avg10", "0.1"),
    "psi-bool": _set("vm.mem_psi_full_avg60", True),
    "oom-negative": _set("vm.oom_kills", -1),
    # CPU-HEALTH: the optional CPU health of the VM follows the contract like every other field
    "cpu-psi-above-100": _set("vm.cpu_psi_some_avg10", 150),
    "cpu-psi-bool": _set("vm.cpu_psi_some_avg10", True),
    "cpu-total-text": _set("vm.cpu_total_usec", "1"),
    "cpu-stall-negative": _set("vm.cpu_psi_some_total_usec", -1),
}


def test_guest_cpu_health_of_a_current_and_of_an_older_guest() -> None:
    """CPU-HEALTH: a guest that sends the CPU health gives a reading with counters (the CPU pressure in percent); an
    older guest none."""
    current = parsers.parse_guest_metrics(guest_answer("cpu-health.json")).cpu
    assert current is not None
    found = (current.counters, current.psi_some_avg10, current.psi_some_total_usec, current.load1)
    assert found == (Counters(10, 40), 25.31, 123456, 3.5)
    older = parsers.parse_guest_metrics(guest_answer("basic.json")).cpu
    assert older is not None
    assert (older.counters, older.psi_some_avg10) == (None, None)


@pytest.mark.parametrize("change", sorted(CHANGES))
def test_guest_answers_outside_the_contract_are_refused(change: str) -> None:
    data = copy.deepcopy(guest_answer())
    CHANGES[change](data)
    with pytest.raises(ProbeError):
        parsers.parse_guest_metrics(data)


def test_guest_metrics_with_the_services_of_hot_55() -> None:
    data = guest_answer()
    assert parsers.parse_guest_metrics(data).services == {}  # an older guest reports none
    data["services"] = {"control": {"rss_bytes": 31_000_000, "threads": 12}, "api": {"rss_bytes": 0, "threads": 1}}
    parsed = parsers.parse_guest_metrics(data)
    assert parsed.services == {
        "control": parsers.GuestService(31_000_000, 12),
        "api": parsers.GuestService(0, 1),
    }


@pytest.mark.parametrize(
    "services",
    [
        [],
        {"other": {"rss_bytes": 1, "threads": 1}},
        {"control": []},
        {"control": {"rss_bytes": 1}},
        {"control": {"rss_bytes": 1, "threads": 1, "extra": 1}},
        {"control": {"rss_bytes": -1, "threads": 1}},
        {"api": {"rss_bytes": 1, "threads": 1.5}},
    ],
)
def test_guest_services_outside_the_contract_are_refused(services: Any) -> None:
    data = guest_answer()
    data["services"] = services
    with pytest.raises(ProbeError):
        parsers.parse_guest_metrics(data)
