"""U-HUB-monitoring (MEMORY-HEALTH): the memory health of VMs and work VMs in the overview with its alerts, as series
and rollups, and the memory timeline of a job (agent docs/platform/spec/08-monitoring.md sections 1, 4.1 and 6;
03-api.md section 4.11)."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from agent_hub.crypto.encoding import format_time
from agent_hub.monitoring import read
from agent_hub.monitoring.rollup import roll_up
from tests.platform.hub.monitoring.support import Watch

HEALTHY: dict[str, Any] = {
    "mem_total_bytes": 1000,
    "mem_available_bytes": 600,
    "mem_psi_some_avg10": 0.0,
    "mem_psi_full_avg10": 0.0,
    "mem_psi_some_total_usec": 10,
    "mem_psi_full_total_usec": 1,
    "oom_kills_total": 0,
    "mem_probe": "ok",
}
WVM = "wvm-0a1b2c3d"


def overview(watch: Watch, actor: Any) -> dict[str, Any]:
    response = actor.browser.get("/v1/monitoring/overview", params={"org": watch.mine.id})
    assert response.status_code == 200, response.text
    return dict(response.json())


def alerts(found: dict[str, Any], key: str = "vms", ident: str = "vm_id") -> dict[str, list[str]]:
    return {item[ident]: item["memory_alerts"] for item in found[key]}


def test_the_overview_flags_low_memory_pressure_and_new_oom_kills(watch: Watch) -> None:
    default = watch.mine.default_wg
    low, healthy, silent, reset, cleared, first, partial, gap, old = (watch.vm(watch.own, default) for _ in range(9))
    window = read.OOM_WINDOW.total_seconds()
    # MemAvailable 5 % of MemTotal and 2 % pressure
    watch.sample("vm", low, watch.own, **{**HEALTHY, "mem_available_bytes": 50, "mem_psi_some_avg10": 0.02})
    # exactly at the thresholds nothing is flagged
    watch.sample("vm", healthy, watch.own, **{**HEALTHY, "mem_available_bytes": 100, "mem_psi_some_avg10": 0.01})
    # a VM that did not answer has no memory value and no alert of its own
    watch.sample("vm", silent, watch.own, mem_used_bytes=None, mem_probe="unavailable")
    # a restart of the VM reset its count to 1: a kill since the restart
    watch.sample("vm", reset, watch.own, age=window + 30, **{**HEALTHY, "oom_kills_total": 5})
    watch.sample("vm", reset, watch.own, age=60, **{**HEALTHY, "oom_kills_total": 1})
    # a reset to 0 is no kill
    watch.sample("vm", cleared, watch.own, age=120, **{**HEALTHY, "oom_kills_total": 3})
    watch.sample("vm", cleared, watch.own, age=60, **HEALTHY)
    # kills before any sample of the window are old
    watch.sample("vm", first, watch.own, **{**HEALTHY, "oom_kills_total": 3})
    # MemAvailable missing although measured: no `available_low`; an old kill outside the window: none
    watch.sample("vm", partial, watch.own, age=window + 300, **{**HEALTHY, "oom_kills_total": 0})
    watch.sample("vm", partial, watch.own, age=window + 120, **{**HEALTHY, "oom_kills_total": 1})
    watch.sample("vm", partial, watch.own, **{**HEALTHY, "mem_available_bytes": None, "oom_kills_total": 1})
    # a VM that did not answer for long (thrashing): its first answer in the window is compared with the last count
    watch.sample("vm", gap, watch.own, age=window + 3600, **{**HEALTHY, "oom_kills_total": 0})
    watch.sample("vm", gap, watch.own, age=window + 60, mem_used_bytes=None, mem_probe="unavailable")
    watch.sample("vm", gap, watch.own, age=30, **{**HEALTHY, "oom_kills_total": 2})
    # low memory and pressure measured long ago (the VM stopped answering): no state of now, no alert
    age = read.STALE_SECONDS + 60
    watch.sample("vm", old, watch.own, age=age, **{**HEALTHY, "mem_available_bytes": 50, "mem_psi_some_avg10": 0.02})
    found = overview(watch, watch.member)
    assert alerts(found) == {
        low: ["available_low", "pressure"],
        healthy: [],
        silent: [],
        reset: ["oom_kill"],
        cleared: [],
        first: [],
        partial: [],
        gap: ["oom_kill"],
        old: [],
    }
    latest = next(item["latest"] for item in found["vms"] if item["vm_id"] == low)
    assert {key: latest[key] for key in HEALTHY} == {**HEALTHY, "mem_available_bytes": 50, "mem_psi_some_avg10": 0.02}


def test_work_vm_alerts_and_a_kill_during_an_unanswered_round(watch: Watch) -> None:
    _, session = watch.session(watch.own, watch.mine.default_wg)
    watch.sample("workvm", WVM, watch.own, age=600, session=session, **{**HEALTHY, "oom_kills_total": 1})
    watch.sample("workvm", WVM, watch.own, age=300, session=session, mem_probe="unavailable")
    watch.sample("workvm", WVM, watch.own, age=5, session=session, **{**HEALTHY, "oom_kills_total": 2})
    assert alerts(overview(watch, watch.member), "workvms", "workvm_id") == {WVM: ["oom_kill"]}


def test_memory_series_and_rollups(watch: Watch) -> None:
    vm = watch.vm(watch.own, watch.mine.default_wg)
    start = watch.now().replace(second=0, microsecond=0) - timedelta(minutes=10)
    age = (watch.now() - start).total_seconds() - 1
    watch.sample("vm", vm, watch.own, age=age, **{**HEALTHY, "mem_psi_some_avg10": 0.25, "oom_kills_total": 2})
    watch.sample("vm", vm, watch.own, age=age - 20, **{**HEALTHY, "mem_psi_some_avg10": 0.75, "oom_kills_total": 3})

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

    assert series("mem_psi_some_avg10") == [0.5, None]
    assert series("oom_kills_total") == [3, None]
    assert series("mem_available_bytes") == [600, None]
    bad = watch.member.browser.get(
        "/v1/monitoring/series",
        params={"entity_kind": "vm", "entity_id": vm, "metric": "mem_probe", "from": "x", "to": "y", "step": "60"},
        extensions={"contract": False},
    )
    assert bad.json() == {"error": "request_invalid", "detail": {"pointers": ["/metric"]}}
    with watch.hub.pool.connection() as connection:
        roll_up(connection, watch.now())
        row = connection.execute(
            "SELECT mem_total_bytes_avg, mem_available_bytes_max, mem_psi_some_avg10_avg, mem_psi_some_avg10_max,"
            " oom_kills_total, mem_psi_some_total_usec FROM hub.metric_rollup WHERE entity_id = %s",
            (vm,),
        ).fetchone()
    assert row == (1000, 600, 0.5, 0.75, 3, 10)


# --- the memory timeline of a job ---

JOB = "j-0a1b2c3d4e5f"
RUN = "tr-0a1b2c3d4e5f"
SAMPLES = [[0, 1024, 8192, 0, 0, 0], [5000, None, None, None, None, None], [10000, 4096, 512, 0.5, 0.25, 9_000_000]]


def insert_job(
    watch: Watch,
    session: str,
    job_id: str,
    *,
    run_id: str | None,
    oom_kills: int | None,
    age: float,
    device: Any = None,
) -> None:
    ended = watch.now() - timedelta(seconds=age)
    with watch.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.job_memory (device_id, job_id, run_id, workvm_id, session_id, started_at, ended_at,"
            " interval_ms, step_ms, peak_bytes, oom_kills, samples) VALUES (%s, %s, %s, %s, %s, %s, %s, 5000, 5000,"
            " %s, %s, %s::jsonb)",
            (
                (device or watch.own).id,
                job_id,
                run_id,
                WVM,
                session,
                ended - timedelta(seconds=10),
                ended,
                None if oom_kills is None else 4096,
                oom_kills,
                json.dumps(SAMPLES),
            ),
        )


def test_the_memory_timeline_of_a_job_or_test_run(watch: Watch) -> None:
    task, session = watch.session(watch.own, watch.mine.default_wg)
    _, hidden = watch.session(watch.own, watch.hidden)
    insert_job(watch, session, JOB, run_id=RUN, oom_kills=1, age=5)
    insert_job(watch, hidden, "j-0a1b2c3d4e50", run_id=None, oom_kills=None, age=5)

    def get(actor: Any, ident: str) -> Any:
        return actor.browser.get("/v1/monitoring/job", params={"id": ident})

    by_run = get(watch.member, RUN)
    assert by_run.status_code == 200, by_run.text
    assert by_run.json() == {
        "job_id": JOB,
        "run_id": RUN,
        "workvm_id": WVM,
        "session_id": session,
        "task_id": task,
        "wg_id": watch.mine.default_wg,
        "started_at": by_run.json()["started_at"],
        "ended_at": by_run.json()["ended_at"],
        "interval_ms": 5000,
        "step_ms": 5000,
        "peak_bytes": 4096,
        "oom_kills": 1,
        "oom_killed": True,
        "samples": SAMPLES,
    }
    assert get(watch.member, JOB).json() == by_run.json()
    assert get(watch.member, "j-0a1b2c3d4e50").status_code == 404  # a session of a workgroup the member cannot read
    hidden_job = get(watch.admin, "j-0a1b2c3d4e50").json()
    assert (hidden_job["oom_killed"], hidden_job["peak_bytes"], hidden_job["run_id"]) == (None, None, None)
    assert get(watch.other.founder, JOB).status_code == 404
    # a newer row another device sent under the same IDs for a session the member cannot read never hides it
    _, foreign = watch.session(watch.shared, watch.other.default_wg, watch.other)
    insert_job(watch, foreign, JOB, run_id=RUN, oom_kills=0, age=1, device=watch.shared)
    assert get(watch.member, RUN).json() == by_run.json()
    assert get(watch.member, JOB).json() == by_run.json()
    assert get(watch.other.founder, JOB).json()["session_id"] == foreign
    assert get(watch.member, "j-ffffffffffff").status_code == 404
    for bad in ("x", "tr-0A1B2C3D4E5F", "j-0a1b2c3d4e5"):
        answer = watch.member.browser.get("/v1/monitoring/job", params={"id": bad}, extensions={"contract": False})
        assert answer.json() == {"error": "request_invalid", "detail": {"pointers": ["/id"]}}
    missing = watch.member.browser.get("/v1/monitoring/job", extensions={"contract": False})
    assert missing.json() == {"error": "request_invalid", "detail": {"pointers": ["/id"]}}


def test_job_timelines_are_kept_ninety_days(watch: Watch) -> None:
    _, session = watch.session(watch.own, watch.mine.default_wg)
    insert_job(watch, session, JOB, run_id=None, oom_kills=0, age=91 * 86400)
    insert_job(watch, session, "j-0a1b2c3d4e50", run_id=None, oom_kills=0, age=89 * 86400)
    with watch.hub.pool.connection() as connection:
        assert roll_up(connection, watch.now()).jobs_pruned == 1
        assert connection.execute("SELECT job_id FROM hub.job_memory").fetchall() == [("j-0a1b2c3d4e50",)]
