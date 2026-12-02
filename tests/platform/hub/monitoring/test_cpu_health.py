"""U-HUB-monitoring (CPU-HEALTH, DEVICE-LOAD): the memory and CPU status of every VM and work VM in the overview, the
CPU health as series and rollups, and the device load of a device sample (agent docs/platform/spec/08-monitoring.md
sections 1, 4 and 6)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.monitoring import read
from agent_hub.monitoring.rollup import roll_up
from tests.platform.hub.monitoring.support import Watch

MEMORY: dict[str, Any] = {
    "mem_total_bytes": 1000,
    "mem_available_bytes": 600,
    "mem_psi_some_avg10": 0.0,
    "mem_probe": "ok",
}
CPU: dict[str, Any] = {
    "cpu_busy_ratio": 0.1,
    "cpu_psi_some_avg10": 0.0,
    "cpu_psi_some_total_usec": 10,
    "load1": 0.5,
    "vcpus": 4,
    "cpu_probe": "ok",
}
LOAD: dict[str, Any] = {
    "ram": {
        "total_bytes": 64,
        "wired_bytes": 8,
        "workvm_bytes": 20,
        "sessionvm_bytes": 12,
        "lima_bytes": 1,
        "runner_bytes": 2,
        "system_bytes": 5,
        "unassigned_bytes": 3,
        "cache_bytes": 9,
        "free_bytes": 4,
    },
    "cpu": {
        "cores": 10.0,
        "workvm_cores": 3.5,
        "sessionvm_cores": 1.0,
        "lima_cores": 0.1,
        "runner_cores": 0.2,
        "system_cores": 0.5,
        "unassigned_cores": 0.2,
        "free_cores": 4.5,
    },
}


def overview(watch: Watch) -> dict[str, Any]:
    response = watch.member.browser.get("/v1/monitoring/overview", params={"org": watch.mine.id})
    assert response.status_code == 200, response.text
    return dict(response.json())


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({}, {"memory": "ok", "cpu": "ok"}),
        # tight: MemAvailable below a quarter, busy above 70 %
        ({"mem_available_bytes": 200, "cpu_busy_ratio": 0.8}, {"memory": "tight", "cpu": "tight"}),
        # tight: a little memory pressure, CPU pressure above 5 %
        ({"mem_psi_some_avg10": 0.002, "cpu_psi_some_avg10": 0.06}, {"memory": "tight", "cpu": "tight"}),
        # at the limit: a memory alert (MemAvailable below 10 %), busy above 90 %
        ({"mem_available_bytes": 50, "cpu_busy_ratio": 0.95}, {"memory": "at_limit", "cpu": "at_limit"}),
        # at the limit: CPU pressure above 20 %; exactly at the thresholds nothing is raised
        ({"mem_available_bytes": 250, "cpu_psi_some_avg10": 0.25}, {"memory": "ok", "cpu": "at_limit"}),
        ({"cpu_busy_ratio": 0.7, "cpu_psi_some_avg10": 0.05}, {"memory": "ok", "cpu": "ok"}),
        # the first sample of a VM has no busy share yet: "enough reserve" is never said of what was not measured ...
        ({"cpu_busy_ratio": None, "mem_available_bytes": None}, {"memory": None, "cpu": None}),
        # ... but what its pressure shows alone still counts
        (
            {
                "cpu_busy_ratio": None,
                "cpu_psi_some_avg10": 0.25,
                "mem_available_bytes": None,
                "mem_psi_some_avg10": 0.002,
            },
            {"memory": "tight", "cpu": "at_limit"},
        ),
        # a VM that did not answer has no status, never a guess
        ({"mem_probe": "unavailable", "cpu_probe": "unavailable"}, {"memory": None, "cpu": None}),
    ],
)
def test_the_status_of_a_vm(watch: Watch, values: dict[str, Any], expected: dict[str, str | None]) -> None:
    vm = watch.vm(watch.own, watch.mine.default_wg)
    watch.sample("vm", vm, watch.own, **{**MEMORY, **CPU, **values})
    item = next(item for item in overview(watch)["vms"] if item["vm_id"] == vm)
    assert item["status"] == expected
    assert {key: item["latest"][key] for key in CPU} == {**CPU, **{k: v for k, v in values.items() if k in CPU}}


def test_a_stale_sample_and_a_work_vm(watch: Watch) -> None:
    vm = watch.vm(watch.own, watch.mine.default_wg)
    watch.sample("vm", vm, watch.own, age=read.STALE_SECONDS + 30, **MEMORY, **CPU)
    _, session = watch.session(watch.own, watch.mine.default_wg)
    since = watch.now().replace(microsecond=0) - timedelta(minutes=3)
    watch.sample(
        "workvm", "wvm-0a1b2c3d", watch.own, session=session, **MEMORY, **{**CPU, "cpu_busy_ratio": 0.92},
        host_mem_bytes=7000, host_cpu_ratio=1.5, job_id="j-0a1b2c3d4e5f", job_kind="exec", job_started_at=since,
    )  # fmt: skip
    found = overview(watch)
    assert next(item for item in found["vms"] if item["vm_id"] == vm)["status"] == {"memory": None, "cpu": None}
    [workvm] = found["workvms"]
    # 92 % of 4 vCPUs is more than the 3 its jobs may use: the share of the job limit is capped at 1
    assert workvm["status"] == {"memory": "ok", "cpu": "at_limit", "job_busy_ratio": 1.0}
    latest = workvm["latest"]
    assert (latest["host_mem_bytes"], latest["host_cpu_ratio"]) == (7000, 1.5)
    assert (latest["job_id"], latest["job_kind"], latest["job_started_at"]) == (
        "j-0a1b2c3d4e5f",
        "exec",
        format_time(since),
    )


def test_a_work_vm_is_busy_against_its_job_limit(watch: Watch) -> None:
    """#374: the job slice of a work VM may use vCPUs - 1, so 60 % of 4 vCPUs is 80 % of what its jobs may use."""
    _, session = watch.session(watch.own, watch.mine.default_wg)
    watch.sample("workvm", "wvm-0a1b2c3e", watch.own, session=session, **MEMORY, **{**CPU, "cpu_busy_ratio": 0.6})
    [workvm] = overview(watch)["workvms"]
    # the status names the figure the level was judged on; the sample keeps the measured value
    assert workvm["status"] == {"memory": "ok", "cpu": "tight", "job_busy_ratio": 0.8}
    assert workvm["latest"]["cpu_busy_ratio"] == 0.6


@pytest.mark.parametrize(
    ("alerts", "expected"),
    [
        # an OOM kill within the window is `at_limit` though the newest sample could not measure the memory
        (["oom_kill"], {"memory": "at_limit", "cpu": "ok"}),
        # without an alert such a sample has no memory status, never a guess
        ([], {"memory": None, "cpu": "ok"}),
    ],
)
def test_an_alert_outlives_an_unmeasured_sample(alerts: list[str], expected: dict[str, str | None]) -> None:
    now = datetime.now(UTC)
    sample = {"ts": format_time(now - timedelta(seconds=5)), **MEMORY, "mem_probe": "unavailable", **CPU}
    assert read.vm_status(sample, alerts, now) == expected
    # a stale sample has no status at all, alert or not
    stale = {**sample, "ts": format_time(now - timedelta(seconds=read.STALE_SECONDS + 30))}
    assert read.vm_status(stale, alerts, now) == {"memory": None, "cpu": None}


@pytest.mark.parametrize(
    ("busy", "vcpus", "expected"),
    [(0.6, 4, 0.8), (0.75, 4, 1.0), (0.9, 4, 1.0), (0.5, 2, 1.0), (0.3, 2, 0.6), (0.4, 1, 0.4), (0.4, None, 0.4)],
)
def test_job_busy(busy: float, vcpus: int | None, expected: float) -> None:
    assert read.job_busy(busy, vcpus) == pytest.approx(expected)


def test_a_session_names_its_vm(watch: Watch) -> None:
    """DEVICE-LOAD: the page lists the tasks whose sessions live in a workgroup VM."""
    vm = watch.vm(watch.own, watch.mine.default_wg)
    _, inside = watch.session(watch.own, watch.mine.default_wg)
    _, outside = watch.session(watch.own, watch.mine.default_wg)
    with watch.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.session SET vm_id = %s WHERE id = %s", (vm, inside))
    found = {item["session_id"]: item["vm_id"] for item in overview(watch)["sessions"]}
    assert (found[inside], found[outside]) == (vm, None)


def test_the_device_load_of_a_device_sample(watch: Watch) -> None:
    watch.sample("device", str(watch.own.id), watch.own, device_load=LOAD)
    device = next(item for item in overview(watch)["devices"] if item["device_id"] == str(watch.own.id))
    assert device["latest"]["device_load"] == LOAD


def test_cpu_series_and_rollups(watch: Watch) -> None:
    vm = watch.vm(watch.own, watch.mine.default_wg)
    start = watch.now().replace(second=0, microsecond=0) - timedelta(minutes=10)
    age = (watch.now() - start).total_seconds() - 1
    watch.sample("vm", vm, watch.own, age=age, **{**CPU, "cpu_busy_ratio": 0.25, "cpu_psi_some_total_usec": 20})
    watch.sample("vm", vm, watch.own, age=age - 20, **{**CPU, "cpu_busy_ratio": 0.75, "cpu_psi_some_total_usec": 30})

    def series(metric: str) -> list[Any]:
        query = {
            "entity_kind": "vm",
            "entity_id": vm,
            "metric": metric,
            "from": format_time(start),
            "to": format_time(start + timedelta(minutes=2)),
            "step": "60",
        }
        response = watch.member.browser.get("/v1/monitoring/series", params=query)
        assert response.status_code == 200, response.text
        return [value for _, value in response.json()["points"]]

    assert series("cpu_busy_ratio") == [0.5, None]
    assert series("cpu_psi_some_total_usec") == [30, None]
    assert series("vcpus") == [4, None]
    for raw_only in ("cpu_probe", "host_mem_bytes", "device_load"):
        bad = watch.member.browser.get(
            "/v1/monitoring/series",
            params={"entity_kind": "vm", "entity_id": vm, "metric": raw_only, "from": "x", "to": "y", "step": "60"},
            extensions={"contract": False},
        )
        assert bad.json() == {"error": "request_invalid", "detail": {"pointers": ["/metric"]}}
    with watch.hub.pool.connection() as connection:
        roll_up(connection, watch.now())
        row = connection.execute(
            "SELECT cpu_busy_ratio_avg, cpu_busy_ratio_max, load1_max, vcpus_avg, cpu_psi_some_total_usec"
            " FROM hub.metric_rollup WHERE entity_id = %s",
            (vm,),
        ).fetchone()
    assert row == (0.5, 0.75, 0.5, 4.0, 30)
