"""U-HUB-monitoring: the memory inside a VM or work VM as series with retention - raw samples and 5-minute rollups
(agent docs/platform/spec/08-monitoring.md sections 1.1 and 4, hub migration `20261210090918_cpu_health`)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from agent_hub.crypto.encoding import format_time
from agent_hub.monitoring import read
from agent_hub.monitoring.rollup import MEMORY_GAUGES, roll_up
from tests.platform.hub.monitoring.support import Watch

GIB = 1024**3
MEMORY: dict[str, Any] = {
    "guest_mem_total_bytes": 8 * GIB,
    "guest_mem_available_bytes": 4 * GIB,
    "mem_reserve_bytes": 820 * 1024**2,
    "swap_total_bytes": 0,
    "mem_psi_some_avg10": 1.0,
    "mem_psi_some_avg60": 0.5,
    "mem_psi_full_avg10": 0.0,
    "mem_psi_full_avg60": 0.0,
    "oom_kills": 1,
    "mem_state": "ok",
    "mem_alarms": [],
}


def test_the_memory_series_are_the_gauges_and_the_oom_counter() -> None:
    """The reserve, the light and the alarms judge one sample: no series."""
    assert set(read.MEMORY_SERIES) == {*MEMORY_GAUGES, "oom_kills"}
    assert set(read.MEMORY_SERIES) <= read.METRICS
    assert not {"mem_reserve_bytes", "mem_state", "mem_alarms"} & read.METRICS


def test_memory_series_and_rollups_of_a_work_vm(watch: Watch) -> None:
    _, session = watch.session(watch.own, watch.mine.default_wg)
    workvm = "wvm-0a1b2c3d"
    start = watch.now().replace(second=0, microsecond=0) - timedelta(minutes=10)
    age = (watch.now() - start).total_seconds() - 1
    watch.sample("workvm", workvm, watch.own, session=session, age=age, memory=MEMORY)
    later = {
        **MEMORY,
        "guest_mem_available_bytes": 2 * GIB,
        "mem_psi_some_avg10": 3.0,
        "mem_psi_full_avg60": 0.25,
        "oom_kills": 2,
        "mem_state": "full",
        "mem_alarms": ["oom"],
    }
    watch.sample("workvm", workvm, watch.own, session=session, age=age - 20, memory=later)

    def series(metric: str) -> list[Any]:
        query = {
            "entity_kind": "workvm",
            "entity_id": workvm,
            "metric": metric,
            "from": format_time(start),
            "to": format_time(start + timedelta(minutes=2)),
            "step": "60",
        }
        response = watch.member.browser.get("/v1/monitoring/series", params=query)
        assert response.status_code == 200, response.text
        return [value for _, value in response.json()["points"]]

    # gauges are averaged over a bucket, the OOM counter takes its newest value
    assert series("guest_mem_available_bytes") == [3 * GIB, None]
    assert series("guest_mem_total_bytes") == [8 * GIB, None]
    assert series("swap_total_bytes") == [0, None]
    assert series("mem_psi_some_avg10") == [2.0, None]
    assert series("mem_psi_full_avg60") == [0.125, None]
    assert series("oom_kills") == [2, None]
    for judged in ("mem_reserve_bytes", "mem_state", "mem_alarms"):
        query = {"entity_kind": "workvm", "entity_id": workvm, "metric": judged, "from": "x", "to": "y", "step": "60"}
        bad = watch.member.browser.get("/v1/monitoring/series", params=query, extensions={"contract": False})
        assert bad.json() == {"error": "request_invalid", "detail": {"pointers": ["/metric"]}}
    with watch.hub.pool.connection() as connection:
        roll_up(connection, watch.now())
        row = connection.execute(
            "SELECT guest_mem_available_bytes_avg, guest_mem_available_bytes_max, guest_mem_total_bytes_avg,"
            " swap_total_bytes_max, mem_psi_some_avg10_avg, mem_psi_some_avg10_max, mem_psi_full_avg60_max,"
            " mem_psi_some_avg60_avg, oom_kills FROM hub.metric_rollup WHERE entity_id = %s",
            (workvm,),
        ).fetchone()
    assert row == (3 * GIB, 4 * GIB, 8 * GIB, 0, 2.0, 3.0, 0.25, 0.5, 2)


def test_a_sample_without_the_memory_inside_leaves_its_rollup_empty(watch: Watch) -> None:
    """A device, a session or an older runner reports no memory inside: its rollup columns stay null, never 0."""
    vm = watch.vm(watch.own, watch.mine.default_wg)
    watch.sample("vm", vm, watch.own, age=60)
    with watch.hub.pool.connection() as connection:
        roll_up(connection, watch.now())
        row = connection.execute(
            "SELECT guest_mem_available_bytes_avg, mem_psi_full_avg10_max, oom_kills FROM hub.metric_rollup"
            " WHERE entity_id = %s",
            (vm,),
        ).fetchone()
    assert row == (None, None, None)
