"""U-RUN-metrics the load of the runner device (DEVICE-LOAD; `agent_runner.metrics.load`, 08-monitoring.md §1).

`ps` and `vm_stat` answers in the shape macOS prints them; the process names, accounts and PIDs are made up.
"""

from __future__ import annotations

import asyncio
import subprocess
from collections.abc import Sequence

import pytest

from agent_runner.metrics import load
from agent_runner.metrics.load import Pages, Process
from agent_runner.metrics.parsers import ProbeError
from agent_runner.metrics.probes import PS, VM_STAT, Tools

GIB = 1024**3
VZ = (
    "/System/Library/Frameworks/Virtualization.framework/Versions/A/XPCServices/"
    "com.apple.Virtualization.VirtualMachine.xpc/Contents/MacOS/com.apple.Virtualization.VirtualMachine"
)
PS_TEXT = (
    f"  101 agtwvm00  8388608  250.0 {VZ}\n"
    f"  102 agtwvm01  4194304   50.0 {VZ}\n"
    f"  103 runner    6291456  120.0 {VZ}\n"
    f"  104 runner    1048576    0.0 {VZ}\n"
    "  105 runner      65536    1.5 /opt/homebrew/bin/limactl\n"
    "  106 agtwvm00    32768    0.5 /opt/homebrew/bin/limactl\n"
    "  107 runner     524288   10.0 /opt/agent/venv/bin/python3\n"
    "  108 agtwvm01     4096    0.0 /bin/zsh\n"
    "  109 root       262144    5.0 /usr/libexec/some service with spaces\n"
)
VM_STAT_TEXT = (
    "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
    "Pages free:                               65536.\n"
    "Pages active:                            100000.\n"
    "Pages speculative:                        16384.\n"
    "Pages wired down:                        131072.\n"
    "File-backed pages:                       131072.\n"
    "Pages occupied by compressor:              1000.\n"
)


def test_parse_ps() -> None:
    found = load.parse_ps(PS_TEXT + "\n")
    assert found[0] == Process(101, "agtwvm00", 8 * GIB, 2.5, load.VZ_PROCESS)
    assert found[-1] == Process(109, "root", 256 * 1024 * 1024, 0.05, "some service with spaces")
    for bad in ("1 a 2", "x a 1 1.0 n", "1 a x 1.0 n", "1 a 1 x n", "1 a 1 -1 n"):
        with pytest.raises(ProbeError):
            load.parse_ps(bad)


def test_parse_vm_pages() -> None:
    page = 16384
    assert load.parse_vm_pages(VM_STAT_TEXT) == Pages(131072 * page, 131072 * page, (65536 + 16384) * page)
    with pytest.raises(ProbeError):
        load.parse_vm_pages(VM_STAT_TEXT.replace("File-backed pages", "Other pages"))


@pytest.mark.parametrize(("user", "slot"), [("agtwvm00", 0), ("agtwvm17", 17), ("agtwvm1", None), ("xwvm00", None)])
def test_slot_of(user: str, slot: int | None) -> None:
    assert load.slot_of(user, "agt") == slot


def test_the_split_of_ram_and_cores() -> None:
    found = load.split(
        load.parse_ps(PS_TEXT),
        load.parse_vm_pages(VM_STAT_TEXT),
        memsize=64 * GIB,
        ncpu=10,
        used_cores=6.0,
        runner_user="runner",
        prefix="agt",
        session_pids={103},
    )
    page = 16384
    assert found.ram == {
        "total_bytes": 64 * GIB,
        "wired_bytes": 131072 * page,
        "workvm_bytes": 12 * GIB,
        "sessionvm_bytes": 6 * GIB,
        "lima_bytes": (64 + 32) * 1024 * 1024,
        "runner_bytes": (512 + 4) * 1024 * 1024,
        "system_bytes": (1024 + 256) * 1024 * 1024,  # the VZ process of no known VM and the service
        "unassigned_bytes": 64 * GIB
        - (12 * GIB + 6 * GIB + 96 * 1024 * 1024 + 516 * 1024 * 1024 + 1280 * 1024 * 1024)
        - (131072 + 131072 + 65536 + 16384) * page,
        "cache_bytes": 131072 * page,
        "free_bytes": (65536 + 16384) * page,
    }
    assert found.cpu == {
        "cores": 10.0,
        "workvm_cores": 3.0,
        "sessionvm_cores": 1.2,
        "lima_cores": 0.02,
        "runner_cores": 0.1,
        "system_cores": 0.05,
        "unassigned_cores": 1.63,
        "free_cores": 4.0,
    }
    assert found.slots == {0: (8 * GIB, 2.5), 1: (4 * GIB, 0.5)}
    assert found.document() == {"ram": found.ram, "cpu": found.cpu}


def test_self_mode_work_vms_by_pid_and_bounds() -> None:
    processes = [Process(7, "runner", 1, 9000.0, load.VZ_PROCESS), Process(8, "runner", 1, 0.0, load.VZ_PROCESS)]
    found = load.split(
        processes,
        Pages(0, 0, 0),
        memsize=1,
        ncpu=4,
        used_cores=2.0,
        runner_user="runner",
        prefix="agt",
        work_pids={7},
    )
    # every value stays within the contract's bound, and a sum above the device's use leaves nothing unassigned
    assert (found.cpu["workvm_cores"], found.cpu["unassigned_cores"], found.cpu["free_cores"]) == (4096.0, 0.0, 2.0)
    assert found.ram["unassigned_bytes"] == 0
    assert found.slots == {}


def tools(answers: dict[str, tuple[int, str]]) -> Tools:
    def run(argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
        code, out = answers[argv[0]]
        return subprocess.CompletedProcess(list(argv), code, out, "")

    return Tools(run=run)


def test_sample() -> None:
    found = asyncio.run(
        load.sample(
            tools({PS: (0, PS_TEXT), VM_STAT: (0, VM_STAT_TEXT)}),
            memsize=64 * GIB,
            ncpu=10,
            used_cores=6.0,
            prefix="agt",
            session_pids={103},
            env={"USER": "runner"},
        )
    )
    assert found is not None
    assert found.ram["runner_bytes"] == 516 * 1024 * 1024
    missing = asyncio.run(
        load.sample(tools({PS: (1, ""), VM_STAT: (0, VM_STAT_TEXT)}), memsize=1, ncpu=1, used_cores=0, prefix="a")
    )
    assert missing is None
    assert asyncio.run(load.sample(tools({}), memsize=None, ncpu=1, used_cores=0, prefix="a")) is None


def test_without_the_devices_used_cores_the_load_is_unavailable_never_zeros() -> None:
    # `top` failed: `unassigned` and `free` cores were not measured, so no split is sent at all
    answers = tools({PS: (0, PS_TEXT), VM_STAT: (0, VM_STAT_TEXT)})
    found = asyncio.run(load.sample(answers, memsize=64 * GIB, ncpu=10, used_cores=None, prefix="agt"))
    assert found is None
