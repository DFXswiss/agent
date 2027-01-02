"""U-HUB-monitoring (DISK-SERIES, #1865): the disk of every device and every VM beside its CPU and RAM - the samples'
disk reads with their status, the guest's file systems, the rollups that keep peaks, low watermarks and coverage, and
the newest sample of the overview with the reads and their gaps."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from agent_hub.crypto.encoding import format_time
from agent_hub.monitoring import read
from agent_hub.monitoring.rollup import RAW_RETENTION, bucket_start, roll_up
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
        {"disk_guest_probe": "task_unreadable"},  # a task volume beside a read that says it has none
    ],
)
def test_a_bad_disk_reading_is_a_gap_on_its_sample_alone(changes: dict[str, Any]) -> None:
    """One bad reading never costs a batch (#1865): its disk becomes a gap with the status `failed`, while the sample
    with its CPU and RAM is kept (the rest of the item as well)."""
    sample = MetricSample.model_validate({**WORKVM, **GUEST, **changes, "cpu_ratio": 0.5, "mem_used_bytes": 7})
    assert sample.disk_guest_probe == "failed"
    assert all(getattr(sample, name) is None for name in GUEST if name != "disk_guest_probe")
    assert (sample.cpu_ratio, sample.mem_used_bytes) == (0.5, 7)


def test_a_work_vm_whose_task_volume_is_unreadable_keeps_its_root() -> None:
    root_only = {key: value for key, value in GUEST.items() if "task" not in key}
    sample = MetricSample.model_validate({**WORKVM, **root_only, "disk_guest_probe": "task_unreadable"})
    assert (sample.disk_guest_probe, sample.guest_root_used_bytes, sample.guest_task_used_bytes) == (
        "task_unreadable",
        5 * GIB,
        None,
    )


def test_a_devices_volume_figures_and_their_gaps() -> None:
    device = {**BASE, "entity_kind": "device", "entity_id": "0193000a-0000-7000-8000-0000000000a4"}
    good = {"disk_limit_bytes": 100 * GIB, "disk_avail_bytes": 40 * GIB, "disk_host_probe": "ok"}
    work = {"host_work_total_bytes": 100 * GIB, "host_work_used_bytes": 15 * GIB, "host_work_avail_bytes": 85 * GIB}
    sample = MetricSample.model_validate({**device, **good, **work})
    assert (sample.disk_avail_bytes, sample.host_work_avail_bytes, sample.disk_host_probe) == (40 * GIB, 85 * GIB, "ok")
    for bad in ({"disk_avail_bytes": 101 * GIB}, {"host_work_used_bytes": None}, {"host_work_avail_bytes": 101 * GIB}):
        gap = MetricSample.model_validate({**device, **good, **work, **bad})
        assert (gap.disk_avail_bytes, gap.host_work_total_bytes) == (None, None)
        assert gap.disk_limit_bytes == 100 * GIB
        assert gap.disk_host_probe == "failed"  # the dropped figures are a gap with its reason, never `ok`
    on_a_vm = MetricSample.model_validate({**WORKVM, **work, "disk_avail_bytes": GIB, "disk_host_probe": "ok"})
    assert (on_a_vm.disk_avail_bytes, on_a_vm.host_work_total_bytes) == (None, None)
    assert on_a_vm.disk_host_probe == "ok"  # its own disk file was read; the device's figures were no part of it
    session = {**BASE, "entity_kind": "session", "entity_id": "0193000a-0000-7000-8000-0000000000a2"}
    assert MetricSample.model_validate({**session, "disk_host_probe": "ok"}).disk_host_probe is None


def test_only_a_device_splits_the_cpu_of_its_host() -> None:
    """HOST-CPU-SPLIT: the two parts of a device's CPU, null while not measured; refused on any other sample."""
    device = {**BASE, "entity_kind": "device", "entity_id": "0193000a-0000-7000-8000-0000000000a4"}
    sample = MetricSample.model_validate({**device, "cpu_vm_ratio": 2.25, "cpu_platform_ratio": 0.0})
    assert (sample.cpu_vm_ratio, sample.cpu_platform_ratio) == (2.25, 0.0)
    older = MetricSample.model_validate(device)
    assert (older.cpu_vm_ratio, older.cpu_platform_ratio) == (None, None)
    for part in ("cpu_vm_ratio", "cpu_platform_ratio"):
        with pytest.raises(ValidationError):
            MetricSample.model_validate({**WORKVM, part: 0.5})
        with pytest.raises(ValidationError):
            MetricSample.model_validate({**device, part: -0.1})


def test_only_vms_have_a_guest_read_and_only_work_vms_a_task_volume() -> None:
    session = {**BASE, "entity_kind": "session", "entity_id": "0193000a-0000-7000-8000-0000000000a2"}
    with pytest.raises(ValidationError):
        MetricSample.model_validate({**session, "disk_guest_probe": "not_running"})  # a wrong form: refused
    figures_only = {key: value for key, value in GUEST.items() if key != "disk_guest_probe"}
    on_a_session = MetricSample.model_validate({**session, **figures_only})
    assert on_a_session.guest_root_used_bytes is None  # a gap, the sample kept
    assert on_a_session.disk_guest_probe is None  # no guest read on a session: never `failed`, which a VM has
    device = {**BASE, "entity_kind": "device", "entity_id": "0193000a-0000-7000-8000-0000000000a4"}
    on_a_device = MetricSample.model_validate({**device, **figures_only})
    assert (on_a_device.guest_root_used_bytes, on_a_device.disk_guest_probe) == (None, None)
    assert MetricSample.model_validate(on_a_device.model_dump()).disk_guest_probe is None  # it validates again
    vm = {**BASE, "entity_kind": "vm", "entity_id": "vm-0a1b2c3d"}
    root_only = {key: value for key, value in GUEST.items() if "task" not in key}
    assert MetricSample.model_validate({**vm, **root_only}).guest_root_total_bytes == 10 * GIB
    assert MetricSample.model_validate({**vm, **GUEST}).disk_guest_probe == "failed"  # no task volume on a session VM
    assert MetricSample.model_validate({**WORKVM, "disk_guest_probe": "ok"}).disk_guest_probe == "failed"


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
    # a stopped VM: its guest cannot answer, its disk file was read on the host - covered, no gap
    watch.sample("vm", vm, watch.own, age=age - 45, disk_guest_probe="not_running", disk_host_probe="ok")
    # a stopped VM whose host read failed as well - a gap
    watch.sample("vm", vm, watch.own, age=age - 60, disk_guest_probe="not_running", disk_host_probe="failed")
    watch.sample("device", str(watch.own.id), watch.own, age=age)  # an older runner: no status
    watch.sample("device", str(watch.own.id), watch.own, age=age - 15, disk_host_probe="ok", disk_used_bytes=GIB)
    # a work VM's root alone where its task volume was expected: its root's figures are kept, the read is a gap
    _task, session = watch.session(watch.own, watch.mine.default_wg)
    workvm = "wvm-0d15c0de"
    unreadable = {**root_only, "disk_guest_probe": "task_unreadable"}
    watch.sample("workvm", workvm, watch.own, age=age, session=session, **unreadable)
    # a session has no disk of its own to measure: neither probed nor missing
    watch.sample("session", session, watch.own, age=age, disk_guest_probe=None)
    with watch.hub.pool.connection() as connection:
        roll_up(connection, watch.now())
        rows = {
            row[0]: row[1:]
            for row in connection.execute(
                "SELECT entity_kind, guest_root_used_bytes_max, guest_root_avail_bytes_min, guest_root_inodes_free_min,"
                " disk_probed, disk_missing FROM hub.metric_rollup WHERE entity_id IN (%s, %s, %s, %s)",
                (vm, str(watch.own.id), workvm, session),
            ).fetchall()
        }
    assert rows["vm"] == (9 * GIB, GIB, 600000, 3, 2)
    assert rows["device"] == (None, None, None, 1, 1)
    assert rows["workvm"] == (5 * GIB, 4 * GIB, 600000, 0, 1)
    assert rows["session"] == (None, None, None, 0, 0)


def test_the_newest_sample_carries_the_reads_and_their_gaps() -> None:
    columns = dict.fromkeys(read.LATEST_COLUMNS)
    without = read.sample_json(datetime.now(UTC), list(columns.values()))
    assert "disk_guest_probe" not in without  # an older runner's sample: no read, so no disk field
    columns.update({"disk_guest_probe": "timeout", "disk_host_probe": "failed"})
    gap = read.sample_json(datetime.now(UTC), list(columns.values()))
    # the statuses say why; a figure that was not read is absent, never null and never zero
    assert {key: gap[key] for key in read.DISK_COLUMNS if key in gap} == {
        "disk_guest_probe": "timeout",
        "disk_host_probe": "failed",
    }
    columns.update({"disk_guest_probe": "ok", "guest_root_total_bytes": 10 * GIB, "guest_root_used_bytes": 3 * GIB})
    read_root = read.sample_json(datetime.now(UTC), list(columns.values()))
    assert (read_root["guest_root_used_bytes"], "guest_task_used_bytes" in read_root) == (3 * GIB, False)
    assert "disk_guest_probe" not in read.sample_json(datetime.now(UTC), list(columns.values()), disk=False)


def test_the_disk_history_through_the_agent_api_with_its_gaps(watch: Watch) -> None:
    """The history of a VM's disk read through `GET /v1/monitoring/series` (the Agent API, the only source of the
    charts): the peak used and the lowest room per point, the coverage of measured against sampled, and a minute
    without any sample as an empty point - an outage, never a zero."""
    vm = watch.vm(watch.own, watch.mine.default_wg)
    start = watch.now().replace(second=0, microsecond=0) - timedelta(minutes=10)
    age = (watch.now() - start).total_seconds() - 1
    root_only = {key: value for key, value in GUEST.items() if "task" not in key}
    watch.sample("vm", vm, watch.own, age=age, **root_only)
    lower = {**root_only, "guest_root_used_bytes": 8 * GIB, "guest_root_avail_bytes": 3 * GIB}
    watch.sample("vm", vm, watch.own, age=age - 20, **lower)
    watch.sample("vm", vm, watch.own, age=age - 40, disk_guest_probe="timeout")
    # the second minute: no sample at all; the third: one read
    watch.sample("vm", vm, watch.own, age=age - 130, **{**root_only, "guest_root_avail_bytes": 2 * GIB})

    def series(metric: str) -> list[Any]:
        query = {
            "entity_kind": "vm",
            "entity_id": vm,
            "metric": metric,
            "from": format_time(start),
            "to": format_time(start + timedelta(minutes=3)),
            "step": "60",
        }
        response = watch.member.browser.get("/v1/monitoring/series", params=query)
        assert response.status_code == 200, response.text
        return [value for _, value in response.json()["points"]]

    assert series("guest_root_used_bytes") == [8 * GIB, None, 5 * GIB]  # the peak of the minute
    assert series("guest_root_avail_bytes") == [3 * GIB, None, 2 * GIB]  # its low watermark
    coverage = series("disk_coverage")
    assert coverage[1] is None  # no sample: an outage of the whole series
    assert (round(coverage[0], 4), coverage[2]) == (round(2 / 3, 4), 1.0)
    # a session has no disk of its own: its samples are no measure of coverage, so its series has no point
    _task, session = watch.session(watch.own, watch.mine.default_wg)
    watch.sample("session", session, watch.own, age=age)
    query = {
        "entity_kind": "session",
        "entity_id": session,
        "metric": "disk_coverage",
        "from": format_time(start),
        "to": format_time(start + timedelta(minutes=1)),
        "step": "60",
    }
    response = watch.member.browser.get("/v1/monitoring/series", params=query)
    assert response.status_code == 200, response.text
    assert [value for _, value in response.json()["points"]] == [None]


def test_a_work_vm_that_did_not_run_reads_the_same_coverage_raw_and_rolled_up(watch: Watch) -> None:
    """The coverage of a bucket is one figure whichever table a window reads: the rollup leaves out the samples of a
    work VM that did not run (`rollup.ran`), so the raw samples leave them out as well - two read samples of a running
    work VM, one whose task volume was a gap and its ended sample (state `deleted`, both reads `not_running`) read 2 of
    3 in both (the ended sample counted, the raw samples read 2 of 4)."""
    _task, session = watch.session(watch.own, watch.mine.default_wg)
    workvm = "wvm-0e1ded00"
    start = bucket_start(watch.now() - timedelta(minutes=10))
    age = (watch.now() - start).total_seconds() - 1
    root_only = {key: value for key, value in GUEST.items() if "task" not in key}
    task_gap = {**root_only, "disk_guest_probe": "task_unreadable"}  # a root read whose task volume is a gap
    covered = {**root_only, "disk_guest_probe": "ok"}
    watch.sample("workvm", workvm, watch.own, age=age, session=session, **{**covered, "disk_host_probe": "ok"})
    watch.sample("workvm", workvm, watch.own, age=age - 15, session=session, **{**task_gap, "disk_host_probe": "ok"})
    watch.sample("workvm", workvm, watch.own, age=age - 30, session=session, **{**covered, "disk_host_probe": "ok"})
    ended = {"state": "deleted", "disk_guest_probe": "not_running", "disk_host_probe": "not_running"}
    watch.sample("workvm", workvm, watch.own, age=age - 45, session=session, **ended)
    query = {
        "entity_kind": "workvm",
        "entity_id": workvm,
        "metric": "disk_coverage",
        "from": format_time(start),
        "to": format_time(start + timedelta(minutes=5)),
        "step": "300",
    }
    response = watch.member.browser.get("/v1/monitoring/series", params=query)
    assert response.status_code == 200, response.text
    [[_moment, raw]] = response.json()["points"]
    with watch.hub.pool.connection() as connection:
        roll_up(connection, watch.now())
        [(rolled,)] = connection.execute(
            f"SELECT {read.disk_aggregate('disk_coverage', True)} FROM hub.metric_rollup"
            " WHERE entity_kind = 'workvm' AND entity_id = %s",
            (workvm,),
        ).fetchall()
    assert round(raw, 4) == round(rolled, 4) == round(2 / 3, 4)  # the ended sample counts in neither


ROLLUP_ROW = (
    "INSERT INTO hub.metric_rollup (entity_kind, entity_id, ts, device_id, samples, reachable, state,"
    " guest_root_used_bytes_max, guest_root_avail_bytes_min, disk_probed, disk_missing)"
    " VALUES ('vm', %s, %s, %s, 20, true, 'running', %s, %s, %s, %s)"
)


def test_the_disk_history_from_the_rollups(watch: Watch) -> None:
    """A range before the raw retention reads the 5-minute rollups (`read.disk_aggregate` with `rollup`): the peak of
    the buckets' peaks, the lowest of their low watermarks and the coverage summed over the buckets; a bucket rolled up
    before DISK-SERIES (its disk columns null) counts in none of them - a gap, never a zero."""
    vm = watch.vm(watch.own, watch.mine.default_wg)
    start = bucket_start(watch.now() - RAW_RETENTION - timedelta(hours=1))
    rows = [
        (start, 6 * GIB, 3 * GIB, 18, 2),
        (start + timedelta(minutes=5), 7 * GIB, 2 * GIB, 20, 0),
        (start + timedelta(minutes=10), None, None, None, None),  # rolled up before DISK-SERIES
    ]
    with watch.hub.pool.connection() as connection, connection.transaction():
        for ts, used, avail, probed, missing in rows:
            connection.execute(ROLLUP_ROW, (vm, ts, watch.own.id, used, avail, probed, missing))

    def series(metric: str) -> list[Any]:
        query = {
            "entity_kind": "vm",
            "entity_id": vm,
            "metric": metric,
            "from": format_time(start),
            "to": format_time(start + timedelta(minutes=15)),
            "step": "600",
        }
        response = watch.member.browser.get("/v1/monitoring/series", params=query)
        assert response.status_code == 200, response.text
        return [value for _, value in response.json()["points"]]

    assert series("guest_root_used_bytes") == [7 * GIB, None]
    assert series("guest_root_avail_bytes") == [2 * GIB, None]
    assert series("disk_coverage") == [38 / 40, None]
