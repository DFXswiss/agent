"""U-HUB-monitoring (DISK-SERIES, #1865): the disk of every device and every VM beside its CPU and RAM - the samples'
disk reads with their status, the guest's file systems, the rollups that keep peaks, low watermarks and coverage, and
the newest sample of the overview with the reads and their gaps."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from agent_hub.monitoring import read
from agent_hub.monitoring.rollup import roll_up
from agent_hub.outbox.bodies import MetricSample
from tests.platform.hub.monitoring.support import Watch

GIB = 2**30
BASE: dict[str, Any] = {
    "ts": "2026-12-19T19:00:00.000Z",
    "cpu_ratio": None,
    "mem_used_bytes": None,
    "mem_limit_bytes": None,
    "disk_used_bytes": None,
    "disk_limit_bytes": None,
    "net_rx_bytes": None,
    "net_tx_bytes": None,
    "uptime_seconds": None,
    "reachable": True,
    "state": "running",
    "free_vm_slots": None,
    "free_mem_bytes": None,
}
WORKVM = {
    **BASE,
    "entity_kind": "workvm",
    "entity_id": "wvm-0a1b2c3d",
    "session_id": "0193000a-0000-7000-8000-0000000000a2",
}
GUEST: dict[str, Any] = {
    "disk_guest_probe": "ok",
    "guest_root_total_bytes": 10 * GIB,
    "guest_root_used_bytes": 5 * GIB,
    "guest_root_avail_bytes": 4 * GIB,
    "guest_root_inodes_free": 600000,
    "guest_task_total_bytes": 35 * GIB,
    "guest_task_used_bytes": 1 * GIB,
    "guest_task_avail_bytes": 32 * GIB,
    "guest_task_inodes_free": 2293000,
}


def test_a_work_vm_sample_with_its_file_systems_and_its_host_read() -> None:
    sample = MetricSample.model_validate({**WORKVM, **GUEST, "disk_host_probe": "ok", "disk_used_bytes": 3 * GIB})
    assert (sample.guest_task_avail_bytes, sample.disk_host_probe) == (32 * GIB, "ok")
    gap = MetricSample.model_validate({**WORKVM, "disk_guest_probe": "timeout", "disk_host_probe": "failed"})
    assert gap.guest_root_used_bytes is None  # a gap with its reason, never zero
    older = MetricSample.model_validate(WORKVM)  # a runner before DISK-SERIES: no status at all
    assert (older.disk_guest_probe, older.disk_host_probe) == (None, None)


@pytest.mark.parametrize(
    "changes",
    [
        {"disk_guest_probe": "timeout"},  # figures without an ok read
        {"disk_guest_probe": None},
        {"guest_root_used_bytes": None},  # a root without its used bytes
        {"guest_root_used_bytes": 11 * GIB},  # used above total
        {"guest_task_avail_bytes": 36 * GIB},  # available above total
        {"guest_task_used_bytes": None},  # a task volume without its used bytes
    ],
)
def test_a_guest_read_outside_the_rules_is_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        MetricSample.model_validate({**WORKVM, **GUEST, **changes})


def test_only_vms_have_a_guest_read_and_only_work_vms_a_task_volume() -> None:
    session = {**BASE, "entity_kind": "session", "entity_id": "0193000a-0000-7000-8000-0000000000a2"}
    with pytest.raises(ValidationError):
        MetricSample.model_validate({**session, "disk_guest_probe": "not_running"})
    with pytest.raises(ValidationError):
        MetricSample.model_validate({**session, **GUEST})
    vm = {**BASE, "entity_kind": "vm", "entity_id": "vm-0a1b2c3d"}
    root_only = {key: value for key, value in GUEST.items() if "task" not in key}
    assert MetricSample.model_validate({**vm, **root_only}).guest_root_total_bytes == 10 * GIB
    with pytest.raises(ValidationError):
        MetricSample.model_validate({**vm, **GUEST})  # a session VM has no task volume of its own
    with pytest.raises(ValidationError):
        MetricSample.model_validate({**WORKVM, "disk_guest_probe": "ok"})  # ok without the root


def test_the_rollup_keeps_peaks_low_watermarks_and_coverage(watch: Watch) -> None:
    """Three samples in one bucket of a VM - two read, one whose guest did not answer - and an older runner's sample
    of a device: the peak used and the lowest available survive compaction, and so do the gaps (`disk_missing`)."""
    vm = watch.vm(watch.own, watch.mine.default_wg)
    start = watch.now().replace(second=0, microsecond=0) - timedelta(minutes=10)
    age = (watch.now() - start).total_seconds() - 1
    root_only = {key: value for key, value in GUEST.items() if "task" not in key}
    watch.sample("vm", vm, watch.own, age=age, **root_only)
    watch.sample(
        "vm",
        vm,
        watch.own,
        age=age - 15,
        **{**root_only, "guest_root_used_bytes": 9 * GIB, "guest_root_avail_bytes": GIB},
    )
    watch.sample("vm", vm, watch.own, age=age - 30, disk_guest_probe="timeout")
    watch.sample("device", str(watch.own.id), watch.own, age=age)  # an older runner: no status
    watch.sample("device", str(watch.own.id), watch.own, age=age - 15, disk_host_probe="ok", disk_used_bytes=GIB)
    with watch.hub.pool.connection() as connection:
        roll_up(connection, watch.now())
        rows = {
            row[0]: row[1:]
            for row in connection.execute(
                "SELECT entity_kind, guest_root_used_bytes_max, guest_root_avail_bytes_min, guest_root_inodes_free_min,"
                " disk_probed, disk_missing FROM hub.metric_rollup WHERE entity_id IN (%s, %s)",
                (vm, str(watch.own.id)),
            ).fetchall()
        }
    assert rows["vm"] == (9 * GIB, GIB, 600000, 2, 1)
    assert rows["device"] == (None, None, None, 1, 1)


def test_the_newest_sample_carries_the_reads_and_their_gaps() -> None:
    columns = dict.fromkeys(read.LATEST_COLUMNS)
    without = read.sample_json(datetime.now(UTC), list(columns.values()))
    assert "disk_guest_probe" not in without  # an older runner's sample: no read, so no disk field
    columns.update({"disk_guest_probe": "timeout", "disk_host_probe": "failed"})
    gap = read.sample_json(datetime.now(UTC), list(columns.values()))
    assert (gap["disk_guest_probe"], gap["disk_host_probe"], gap["guest_root_used_bytes"]) == (
        "timeout",
        "failed",
        None,
    )
