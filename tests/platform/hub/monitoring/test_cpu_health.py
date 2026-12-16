"""U-HUB-monitoring (CPU-HEALTH): the CPU state of every VM and work VM in the overview and the CPU health as series and
rollups (agent docs/platform/spec/08-monitoring.md sections 1, 4 and 6)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.monitoring import read, stream
from agent_hub.monitoring.rollup import roll_up
from tests.platform.hub.monitoring.support import Watch

CPU: dict[str, Any] = {
    "cpu_busy_ratio": 0.1,
    "cpu_psi_some_avg10": 0.0,
    "cpu_psi_some_total_usec": 10,
    "load1": 0.5,
    "cpu_probe": "ok",
}


def overview(watch: Watch) -> dict[str, Any]:
    response = watch.member.browser.get("/v1/monitoring/overview", params={"org": watch.mine.id})
    assert response.status_code == 200, response.text
    return dict(response.json())


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({}, "ok"),
        # tight: busy above 70 %, or CPU pressure above 5 % (percent, as the kernel reports it)
        ({"cpu_busy_ratio": 0.8}, "tight"),
        ({"cpu_psi_some_avg10": 6.0}, "tight"),
        # full: busy above 90 %, or CPU pressure above 20 %
        ({"cpu_busy_ratio": 0.95}, "full"),
        ({"cpu_psi_some_avg10": 25.0}, "full"),
        # exactly at the thresholds nothing is raised
        ({"cpu_busy_ratio": 0.7, "cpu_psi_some_avg10": 5.0}, "ok"),
        # the first sample of a VM has no busy share yet: "enough reserve" is never said of what was not measured ...
        ({"cpu_busy_ratio": None}, None),
        # ... but what its pressure shows alone still counts
        ({"cpu_busy_ratio": None, "cpu_psi_some_avg10": 25.0}, "full"),
        # a VM that did not answer has no state, never a guess
        ({"cpu_probe": "unavailable", "cpu_busy_ratio": None, "cpu_psi_some_avg10": None}, None),
    ],
)
def test_the_cpu_state_of_a_vm(watch: Watch, values: dict[str, Any], expected: str | None) -> None:
    vm = watch.vm(watch.own, watch.mine.default_wg)
    watch.sample("vm", vm, watch.own, **{**CPU, **values})
    item = next(item for item in overview(watch)["vms"] if item["vm_id"] == vm)
    assert item["cpu_state"] == expected
    assert {key: item["latest"][key] for key in CPU} == {**CPU, **values}


def test_a_stale_sample_and_a_work_vm(watch: Watch) -> None:
    vm = watch.vm(watch.own, watch.mine.default_wg)
    watch.sample("vm", vm, watch.own, age=read.STALE_SECONDS + 30, **CPU)
    _, session = watch.session(watch.own, watch.mine.default_wg)
    watch.sample("workvm", "wvm-0a1b2c3d", watch.own, session=session, **{**CPU, "cpu_busy_ratio": 0.92})
    found = overview(watch)
    assert next(item for item in found["vms"] if item["vm_id"] == vm)["cpu_state"] is None
    [workvm] = found["workvms"]
    # without the share of its job limit (an older runner) a work VM is judged on the busy share of all vCPUs
    assert workvm["cpu_state"] == "full"


def test_a_work_vm_is_judged_on_its_job_limit(watch: Watch) -> None:
    """#374: the job slice of a work VM may use vCPUs - 1; its runner sends the busy share of that limit."""
    _, session = watch.session(watch.own, watch.mine.default_wg)
    measured = {**CPU, "cpu_busy_ratio": 0.6, "cpu_job_busy_ratio": 0.8}
    watch.sample("workvm", "wvm-0a1b2c3e", watch.own, session=session, **measured)
    [workvm] = overview(watch)["workvms"]
    assert workvm["cpu_state"] == "tight"
    assert (workvm["latest"]["cpu_busy_ratio"], workvm["latest"]["cpu_job_busy_ratio"]) == (0.6, 0.8)


def test_the_cpu_state_of_a_sample() -> None:
    now = datetime.now(UTC)
    sample = {"ts": format_time(now - timedelta(seconds=5)), **CPU}
    assert read.cpu_state(sample, now) == "ok"
    # a workgroup VM is never judged on a job limit
    assert read.cpu_state({**sample, "cpu_job_busy_ratio": 0.95}, now) == "ok"
    assert read.cpu_state({**sample, "cpu_job_busy_ratio": 0.95}, now, "workvm") == "full"
    # a stale sample has no state at all
    stale = {**sample, "ts": format_time(now - timedelta(seconds=read.STALE_SECONDS + 30))}
    assert read.cpu_state(stale, now) is None
    assert read.cpu_state(None, now) is None


def test_cpu_series_and_rollups(watch: Watch) -> None:
    vm = watch.vm(watch.own, watch.mine.default_wg)
    start = watch.now().replace(second=0, microsecond=0) - timedelta(minutes=10)
    age = (watch.now() - start).total_seconds() - 1
    first = {**CPU, "cpu_busy_ratio": 0.25, "cpu_job_busy_ratio": 0.375, "cpu_psi_some_total_usec": 20}
    watch.sample("vm", vm, watch.own, age=age, **first)
    second = {**CPU, "cpu_busy_ratio": 0.75, "cpu_psi_some_avg10": 12.5, "cpu_psi_some_total_usec": 30}
    watch.sample("vm", vm, watch.own, age=age - 20, **second)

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
    assert series("cpu_job_busy_ratio") == [0.375, None]
    assert series("cpu_psi_some_avg10") == [6.25, None]
    assert series("cpu_psi_some_total_usec") == [30, None]
    for raw_only in ("cpu_probe", "vcpus"):
        bad = watch.member.browser.get(
            "/v1/monitoring/series",
            params={"entity_kind": "vm", "entity_id": vm, "metric": raw_only, "from": "x", "to": "y", "step": "60"},
            extensions={"contract": False},
        )
        assert bad.json() == {"error": "request_invalid", "detail": {"pointers": ["/metric"]}}
    with watch.hub.pool.connection() as connection:
        roll_up(connection, watch.now())
        row = connection.execute(
            "SELECT cpu_busy_ratio_avg, cpu_busy_ratio_max, cpu_job_busy_ratio_max, cpu_psi_some_avg10_max, load1_max,"
            " cpu_psi_some_total_usec FROM hub.metric_rollup WHERE entity_id = %s",
            (vm,),
        ).fetchone()
    assert row == (0.5, 0.75, 0.375, 12.5, 0.5, 30)


def test_the_cores_of_a_work_vm_without_a_host_value(watch: Watch) -> None:
    """A work VM whose host process the runner cannot read (slot accounts) has no `cpu_ratio`; its cores are the busy
    share measured inside the guest times its vCPUs (`rollup.cores`), in the raw series and in the rollup alike; a
    sample with a host value keeps it; a sample with neither has none, never 0."""
    _, session = watch.session(watch.own, watch.mine.default_wg)
    start = watch.now().replace(second=0, microsecond=0) - timedelta(minutes=10)
    age = (watch.now() - start).total_seconds() - 1
    guest = {**CPU, "cpu_ratio": None, "cpus": 4}
    watch.sample("workvm", "wvm-0f1f1f1f", watch.own, session=session, age=age, **{**guest, "cpu_busy_ratio": 0.25})
    watch.sample(
        "workvm", "wvm-0f1f1f1f", watch.own, session=session, age=age - 20, **{**guest, "cpu_busy_ratio": 0.75}
    )
    # a minute later: the host value, then neither value
    watch.sample(
        "workvm", "wvm-0f1f1f1f", watch.own, session=session, age=age - 60, **{**CPU, "cpu_ratio": 1.5, "cpus": 4}
    )
    watch.sample("workvm", "wvm-0f1f1f1e", watch.own, session=session, age=age, **{**guest, "cpu_busy_ratio": None})

    def series(entity: str) -> list[Any]:
        query = {
            "entity_kind": "workvm",
            "entity_id": entity,
            "metric": "cpu_ratio",
            "from": format_time(start),
            "to": format_time(start + timedelta(minutes=2)),
            "step": "60",
        }
        response = watch.member.browser.get("/v1/monitoring/series", params=query)
        assert response.status_code == 200, response.text
        return [value for _, value in response.json()["points"]]

    # (1 + 3) / 2 cores in the first minute, the host's 1.5 in the second
    assert series("wvm-0f1f1f1f") == [2.0, 1.5]
    assert series("wvm-0f1f1f1e") == [None, None]
    with watch.hub.pool.connection() as connection:
        roll_up(connection, watch.now())
        # the samples may fall into one or two 5-minute buckets: weighted by their samples
        rows = connection.execute(
            "SELECT entity_id, sum(cpu_ratio_avg::float8 * samples) / sum(samples), max(cpu_ratio_max)"
            " FROM hub.metric_rollup WHERE entity_kind = 'workvm' GROUP BY entity_id ORDER BY entity_id"
        ).fetchall()
    assert rows == [("wvm-0f1f1f1e", None, None), ("wvm-0f1f1f1f", pytest.approx((1.0 + 3.0 + 1.5) / 3), 3.0)]


def test_the_overview_and_the_live_frames_show_the_cores_of_the_charts(watch: Watch) -> None:
    """The row of a work VM without a host value shows the cores of the charts (`read.latest_select`), in the overview
    and in the live frames alike, so the row and its chart never disagree; a host value stays as it came."""
    _, session = watch.session(watch.own, watch.mine.default_wg)
    watch.sample("workvm", "wvm-3a3a3a3a", watch.own, session=session, **{**CPU, "cpu_ratio": None, "cpus": 4})
    watch.sample("workvm", "wvm-3b3b3b3b", watch.own, session=session, **{**CPU, "cpu_ratio": 0.75, "cpus": 4})
    expected = {"wvm-3a3a3a3a": pytest.approx(0.4), "wvm-3b3b3b3b": 0.75}
    found = {item["workvm_id"]: item["latest"]["cpu_ratio"] for item in overview(watch)["workvms"]}
    assert found == expected
    with watch.hub.pool.connection() as connection:
        frames = stream.fresh_samples(connection, watch.now())
    live = {entity: item["sample"]["cpu_ratio"] for kind, entity, item in frames if kind == "workvm"}
    assert live == expected


def test_a_rollup_over_subnormal_values(watch: Watch) -> None:
    """A subnormal `real` sample (1.5e-45, stored before the hub rounded) and a 0.0: the `float8` average of the two is
    below the smallest `real`; the rollup rounds it in `numeric` instead of aborting the pass."""
    vm = watch.vm(watch.own, watch.mine.default_wg)
    cpu = ("cpu_busy_ratio", "cpu_job_busy_ratio", "cpu_psi_some_avg10", "load1")
    pressure = ("mem_psi_some_avg10", "mem_psi_full_avg10", "mem_psi_some_avg60", "mem_psi_full_avg60")
    start = watch.now().replace(second=0, microsecond=0) - timedelta(minutes=10)
    age = (watch.now() - start).total_seconds() - 1
    for offset, value in ((0, 1.5e-45), (20, 0.0)):
        watch.sample(
            "vm",
            vm,
            watch.own,
            age=age - offset,
            memory=dict.fromkeys(pressure, value),
            **{**CPU, **dict.fromkeys(cpu, value)},
        )
    with watch.hub.pool.connection() as connection:
        assert roll_up(connection, watch.now()).rolled_up >= 1
        row = connection.execute(
            f"SELECT {', '.join(f'{name}_avg' for name in (*cpu, *pressure))} FROM hub.metric_rollup"
            " WHERE entity_id = %s",
            (vm,),
        ).fetchone()
    assert row == (0.0,) * 8
