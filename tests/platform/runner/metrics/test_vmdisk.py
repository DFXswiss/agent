"""U-RUN-metrics vmdisk: the free disk inside a workgroup VM and its alarm (ADR-539; `agent_runner.metrics.vmdisk`).

The incident of 2026-12-03: two VMs had 0 bytes free on their root file system for hours and nobody was told; the
placement kept sending sessions there. The watch logs `runner.alert vm_disk_low` once when a VM falls below the
minimum and `runner.metrics vm_disk_ok` once when it is above it again.
"""

from __future__ import annotations

from agent_runner.metrics import vmdisk

MIB = 1024 * 1024
GIB = 1024 * MIB


def answer(free_mib: int, total_gib: int = 20) -> dict[str, int]:
    return {"disk_total_bytes": total_gib * GIB, "disk_used_bytes": total_gib * GIB - free_mib * MIB}


def test_judge_compares_the_free_disk_with_the_minimum() -> None:
    found = vmdisk.judge(answer(4096), 4096)
    assert found == vmdisk.Judged(free_bytes=4096 * MIB, total_bytes=20 * GIB, min_bytes=4096 * MIB)
    assert found.low is False
    assert vmdisk.judge(answer(4095), 4096).low is True
    # a guest that reports more used than its size (it cannot, but the parser allows it) has nothing free
    assert vmdisk.judge({"disk_total_bytes": 1, "disk_used_bytes": 2}, 1).free_bytes == 0


def test_the_watch_alerts_once_when_a_vm_falls_below_and_once_when_it_recovers() -> None:
    lines: list[str] = []
    watch = vmdisk.Watch(lines.append)
    assert watch.judge("vm-0000000a", "wg-1", None, 4096) is None  # the guest did not answer: nothing judged
    assert watch.judge("vm-0000000a", "wg-1", answer(8192), 4096) is not None
    assert lines == []
    low = watch.judge("vm-0000000a", "wg-1", answer(0), 4096)
    assert low is not None
    assert low.low
    watch.judge("vm-0000000a", "wg-1", answer(10), 4096)  # still low: no second alert
    watch.judge("vm-0000000b", None, answer(1), 4096)
    assert lines == [
        "alert vm_disk_low vm_id=vm-0000000a wg_id=wg-1 disk_free_mib=0 disk_total_mib=20480 min_mib=4096",
        "alert vm_disk_low vm_id=vm-0000000b wg_id=none disk_free_mib=1 disk_total_mib=20480 min_mib=4096",
    ]
    # the guest removed ended sessions: the VM is above the minimum again
    watch.judge("vm-0000000a", "wg-1", answer(6000), 4096)
    assert lines[-1] == "metrics vm_disk_ok vm_id=vm-0000000a disk_free_mib=6000"
    assert watch.low == {"vm-0000000b"}
    watch.forget({"vm-0000000a"})  # vm-0000000b is gone
    assert watch.low == set()
