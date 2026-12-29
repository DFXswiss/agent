"""U-HUB-consumption: what a task has consumed (ADR-477; `GET /v1/tasks/{task}/consumption`, the fold of the rollup
pass and the task list ordered by a consumption figure).

The scene is one task with a main session, a subagent and its own subagent, a failed-over main session with real
charges, a session that was never measured, a work VM of the main session and two models (plus usage without a
model). CPU and memory come from raw samples rolled up by the real rollup pass; the figures are checked against the
monitoring series of the same sessions, before and after the totals are folded and after the monitoring retention.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from agent_hub.consumption import figures, jobs, read, totals
from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.monitoring.rollup import (
    FIGURE_NAMES,
    NEVER,
    RAW_RETENTION,
    bucket_start,
    fold,
    prune_bound,
    roll_up,
)
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.measured import measured
from tests.platform.hub.monitoring.support import Watch, insert_sample
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.seeding import seeding

OPUS = "claude-opus-5-5"
SONNET = "claude-sonnet-5-5"
WORKVM = "wvm-0a1b2c3d"
GIB_HOUR = 2**30 * 3600
AI = ("requests", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "thinking_tokens")


@dataclass
class Scene:
    """The task of the module docstring; `start` is the first 5-minute bucket of its samples."""

    watch: Watch
    task: str
    main: str
    failed: str
    child: str
    grandchild: str
    silent: str
    start: datetime

    @property
    def hub(self) -> Any:
        return self.watch.hub

    def get(self, actor: Actor | None = None, task: str | None = None) -> Any:
        response = (actor or self.watch.admin).browser.get(f"/v1/tasks/{task or self.task}/consumption")
        return response

    def body(self) -> dict[str, Any]:
        response = self.get()
        assert response.status_code == 200, response.text
        return dict(response.json())

    def roll(self, after: timedelta = timedelta(0)) -> int:
        with self.hub.pool.connection() as connection:
            return roll_up(connection, self.hub.clock() + after).folded


def _execute(hub: Any, query: str, *params: object) -> None:
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(query, params)


def _rows(hub: Any, query: str, *params: object) -> list[tuple[Any, ...]]:
    with hub.pool.connection() as connection:
        found: list[tuple[Any, ...]] = connection.execute(query, params).fetchall()
    return found


def add_task(watch: Watch, wg: str | None = None) -> str:
    task, now = new_id(), watch.now()
    _execute(
        watch.hub,
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " VALUES (%s, %s, %s, %s, 'working', %s, %s, %s)",
        task,
        watch.mine.id,
        wg or watch.mine.default_wg,
        watch.admin.id,
        now,
        now,
        now,
    )
    return task


def add_session(
    watch: Watch,
    task: str,
    *,
    created: timedelta,
    ended: timedelta | None,
    parent: str | None = None,
    depth: int = 0,
    state: str = "stopped",
    model: str | None = OPUS,
    wg: str | None = None,
) -> str:
    session, now = new_id(), watch.now()
    _execute(
        watch.hub,
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at, ended_at, model_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        session,
        task,
        watch.mine.id,
        wg or watch.mine.default_wg,
        watch.admin.id,
        watch.own.id,
        parent,
        depth,
        state,
        now - created,
        None if ended is None else now - ended,
        model,
    )
    return session


def add_usage(
    hub: Any,
    session: str,
    values: tuple[int, ...],
    *,
    cost: int,
    basis: str,
    model: str | None,
    context: tuple[int, int] = (0, 200_000),
) -> None:
    """The usage counter of a session (`context`: the last request's context tokens and the window)."""
    _execute(
        hub,
        f"INSERT INTO hub.usage_counter (session_id, {', '.join(AI)}, cost_micro_usd, cost_basis, context_used_tokens,"
        " context_window_tokens, last_provider, updated_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
        " NULL, now())",
        session,
        *values,
        cost,
        basis,
        *context,
    )
    if model is not None:
        _execute(
            hub,
            f"INSERT INTO hub.usage_model_counter (session_id, model_id, {', '.join(AI)}, cost_micro_usd)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            session,
            model,
            *values,
            cost,
        )


def add_charge(watch: Watch, session: str, amount: int) -> None:
    _execute(
        watch.hub,
        "INSERT INTO hub.charge (id, org_id, wg_id, task_id, session_id, device_id, origin_seq, kind, at,"
        " amount_micro_usd, price_version, quantity) SELECT %s, org_id, wg_id, task_id, id, %s, %s, 'tokens', %s,"
        " %s, 1, '{}' FROM hub.session WHERE id = %s",
        new_id(),
        watch.own.id,
        len(_rows(watch.hub, "SELECT 1 FROM hub.charge")) + 1,
        watch.now(),
        amount,
        session,
    )


def add_sample(hub: Any, kind: str, entity: str, at: datetime, device: str, **extra: Any) -> None:
    """One raw sample, kept as the newest of its entity too, as the outbox handler of the samples does."""
    insert_sample(hub, kind, entity, at, device, **extra)
    _execute(
        hub,
        "INSERT INTO hub.metric_latest AS l (entity_kind, entity_id, ts, device_id, session_id, state)"
        " VALUES (%s, %s, %s, %s, %s, 'running') ON CONFLICT (entity_kind, entity_id) DO UPDATE"
        " SET ts = EXCLUDED.ts, session_id = EXCLUDED.session_id WHERE l.ts < EXCLUDED.ts",
        kind,
        entity,
        at,
        device,
        extra.get("session_id"),
    )


def add_samples(
    scene: Scene, kind: str, entity: str, at: datetime, values: list[tuple[Any, Any]], **extra: Any
) -> None:
    """One sample every 15 s from `at` with `(cpu_ratio, mem_used_bytes)`."""
    for index, (cpu, memory) in enumerate(values):
        ts = at + timedelta(seconds=15 * index)
        add_sample(scene.hub, kind, entity, ts, scene.watch.own.id, cpu_ratio=cpu, mem_used_bytes=memory, **extra)


def build(watch: Watch) -> Scene:
    hub = watch.hub
    task = add_task(watch)
    main = add_session(watch, task, created=timedelta(hours=1), ended=timedelta(minutes=10))
    failed = add_session(watch, task, created=timedelta(minutes=10), ended=timedelta(minutes=5), state="failed")
    child = add_session(
        watch, task, created=timedelta(minutes=50), ended=timedelta(minutes=20), parent=main, depth=1, model=SONNET
    )
    grandchild = add_session(
        watch, task, created=timedelta(minutes=40), ended=timedelta(minutes=30), parent=child, depth=2, model=None
    )
    silent = add_session(
        watch, task, created=timedelta(minutes=5), ended=None, parent=main, depth=1, state="working", model=SONNET
    )
    add_usage(hub, main, (3, 1000, 200, 5000, 300, 50), cost=2000, basis="subscription_equivalent", model=OPUS)
    add_usage(hub, child, (2, 400, 100, 1000, 0, 0), cost=500, basis="list_price", model=SONNET)
    add_usage(hub, grandchild, (1, 10, 5, 0, 0, 0), cost=7, basis="list_price", model=None)
    add_usage(hub, failed, (1, 100, 10, 0, 0, 0), cost=900, basis="provider", model=OPUS)
    add_charge(watch, failed, 700)
    scene = Scene(
        watch, task, main, failed, child, grandchild, silent, bucket_start(watch.now() - timedelta(minutes=30))
    )
    start = scene.start
    add_samples(scene, "session", main, start, [(0.5, 1000), (1.0, 2000), (1.5, 3000), (1.0, 2000)])
    add_samples(scene, "session", main, start + timedelta(seconds=300), [(2.0, 4000)])
    add_samples(scene, "session", child, start, [(0.25, 500), (0.25, 500)])
    add_samples(scene, "session", grandchild, start, [(None, 100)])
    add_samples(scene, "workvm", WORKVM, start, [(2.0, 8000)] * 4, session_id=main)
    return scene


@pytest.fixture
def scene(watch: Watch) -> Scene:
    built = build(watch)
    built.roll()
    return built


CPU_MAIN = {"core_seconds": 90.0, "mean_cores": 1.2, "peak_cores": 2.0, "measured_seconds": 75}
MEM_MAIN = {"mean_bytes": 2400, "peak_bytes": 4000, "gib_hours": 180000 / GIB_HOUR, "measured_seconds": 75}


def same(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Equal figures, the CPU and memory up to the rounding of float sums in another order."""
    plain = {key: value for key, value in a.items() if key not in ("cpu", "memory")}
    other = {key: value for key, value in b.items() if key not in ("cpu", "memory")}
    return plain == other and all(
        (a[key] is None and b[key] is None) or a[key] == pytest.approx(b[key]) for key in ("cpu", "memory")
    )


def by_id(rows: list[dict[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    return {row[key]: row for row in rows}


def test_the_summary_is_the_sum_of_the_sessions_and_work_vms(scene: Scene) -> None:
    body = scene.body()
    total = body["total"]
    sessions = by_id(body["sessions"], "session_id")
    assert [row["session_id"] for row in body["sessions"]] == [
        scene.silent,
        scene.failed,
        scene.grandchild,
        scene.child,
        scene.main,
    ]
    for name in (*AI, "tokens", "value_micro_usd", "charged_micro_usd", "runtime_ms"):
        assert total[name] == sum(row[name] for row in body["sessions"]), name
    assert (total["tokens"], total["value_micro_usd"], total["charged_micro_usd"]) == (8125, 3407, 700)
    assert total["runtime_ms"] == (50 + 5 + 30 + 10 + 5) * 60_000
    assert total["value_bases"] == ["list_price", "provider", "subscription_equivalent"]
    # the figures of the chat's usage strip: cache read + write, and the context share of the current main session
    # (the newest of depth 0: the failed-over one, whose last request filled none of its window)
    assert total["cache_tokens"] == total["cache_read_tokens"] + total["cache_write_tokens"] == 6300
    assert total["context_share"] == 0.0
    assert body["sizes"] == {
        "standard": {"cpus": 4, "memory_mib": 8192, "disk_gib": 50},
        "large": {"cpus": 8, "memory_mib": 16384, "disk_gib": 100},
        "xlarge": {"cpus": 16, "memory_mib": 32768, "disk_gib": 200},
    }
    assert (total["sessions"], total["workvms"], total["workvm_measured_ms"]) == (5, 1, 60_000)
    # the CPU and memory of every session and work VM, summed
    measured = [row for row in [*body["sessions"], *body["workvms"]] if row["cpu"] is not None]
    assert total["cpu"]["core_seconds"] == pytest.approx(sum(row["cpu"]["core_seconds"] for row in measured))
    assert total["cpu"] == pytest.approx(
        {"core_seconds": 217.5, "mean_cores": 217.5 / 165, "peak_cores": 2.0, "measured_seconds": 165}
    )
    assert total["memory"] == pytest.approx(
        {"mean_bytes": 3758, "peak_bytes": 8000, "gib_hours": 676500 / GIB_HOUR, "measured_seconds": 180}
    )
    assert sessions[scene.main]["cpu"] == pytest.approx(CPU_MAIN)
    assert sessions[scene.main]["memory"] == pytest.approx(MEM_MAIN)
    assert sessions[scene.child]["cpu"] == pytest.approx(
        {"core_seconds": 7.5, "mean_cores": 0.25, "peak_cores": 0.25, "measured_seconds": 30}
    )
    # a session whose CPU was never measured, and one never measured at all: not measured, never 0
    assert sessions[scene.grandchild]["cpu"] is None
    assert sessions[scene.grandchild]["memory"]["mean_bytes"] == 100
    assert (sessions[scene.silent]["cpu"], sessions[scene.silent]["memory"]) == (None, None)
    assert (sessions[scene.silent]["ended_at"], sessions[scene.silent]["runtime_ms"]) == (None, 300_000)
    assert sessions[scene.silent]["cost_basis"] is None
    # roles and the tree
    assert [sessions[s]["role"] for s in (scene.main, scene.failed, scene.child, scene.grandchild)] == [
        "main",
        "main",
        "subagent",
        "subagent",
    ]
    assert (sessions[scene.grandchild]["parent_session_id"], sessions[scene.grandchild]["depth"]) == (scene.child, 2)
    assert (sessions[scene.failed]["state"], sessions[scene.failed]["charged_micro_usd"]) == ("failed", 700)
    [workvm] = body["workvms"]
    assert workvm == {
        "workvm_id": WORKVM,
        "session_id": scene.main,
        "measured_ms": 60_000,
        "first_at": format_time(scene.start),
        "last_at": format_time(scene.start + timedelta(seconds=300)),
        "cpu": {"core_seconds": 120.0, "mean_cores": 2.0, "peak_cores": 2.0, "measured_seconds": 60},
        "memory": {"mean_bytes": 8000, "peak_bytes": 8000, "gib_hours": 480000 / GIB_HOUR, "measured_seconds": 60},
    }
    assert (body["task_id"], body["at"], body["sample_seconds"]) == (scene.task, format_time(scene.watch.now()), 15)
    assert body["measured_at"] == format_time(scene.start + timedelta(seconds=300))
    assert "truncated" not in body


@pytest.mark.parametrize("folded", [True, False])
def test_the_first_rows_and_the_pages_are_those_of_the_whole_answer(watch: Watch, folded: bool) -> None:
    """LISTS-HUB-PARTS: `limit` cuts both breakdowns and counts them, and never touches the summary; the two routes
    behind it name the same rows page by page - with the figures folded and while they are still live."""
    scene = build(watch)
    later = "wvm-0a1b2c3e"
    # the main session used it first, the subagent last: it is the subagent's
    add_samples(scene, "workvm", later, scene.start, [(1.0, 100)] * 2, session_id=scene.main)
    add_samples(scene, "workvm", later, scene.start + timedelta(seconds=300), [(1.0, 300)], session_id=scene.child)
    assert scene.roll(timedelta(hours=8) if folded else timedelta(0)) == (5 if folded else 0)
    whole = scene.body()
    assert [(row["workvm_id"], row["session_id"]) for row in whole["workvms"]] == [
        (later, scene.child),
        (WORKVM, scene.main),
    ]
    path = f"/v1/tasks/{scene.task}/consumption"

    def get(query: str) -> dict[str, Any]:
        response = scene.watch.admin.browser.get(f"{path}{query}")
        assert response.status_code == 200, response.text
        return dict(response.json())

    for limit in (1, 2, 5, 200):
        cut = get(f"?limit={limit}")
        assert (cut.pop("sessions_total"), cut.pop("workvms_total")) == (5, 2)
        assert (cut.pop("sessions"), cut.pop("workvms")) == (whole["sessions"][:limit], whole["workvms"][:limit])
        assert same(cut.pop("total"), whole["total"])
        assert cut == {key: value for key, value in whole.items() if key not in ("sessions", "workvms", "total")}
    for key, count in (("sessions", 5), ("workvms", 2)):
        for limit in (1, 2, 200):
            rows, before = [], ""
            while True:
                page = get(f"/{key}?limit={limit}{before}")
                assert page["total"] == count
                rows += page[key]
                if page["next_before"] is None:
                    break
                before = f"&before={page['next_before']}"
            assert rows == whole[key]


def test_a_task_that_consumed_nothing_has_empty_pages(watch: Watch) -> None:
    task = add_task(watch)
    for key in ("sessions", "workvms"):
        response = watch.admin.browser.get(f"/v1/tasks/{task}/consumption/{key}")
        assert (response.status_code, response.json()) == (200, {key: [], "next_before": None, "total": 0})
    body = watch.admin.browser.get(f"/v1/tasks/{task}/consumption?limit=10").json()
    assert (body["sessions"], body["workvms"], body["sessions_total"], body["workvms_total"]) == ([], [], 0, 0)


def test_a_stopped_work_vm_adds_no_runtime(watch: Watch) -> None:
    """The runner samples a stopped work VM for its sizes (13-work-vm.md section 10): those samples are no runtime -
    neither in the bucket where it stopped, nor in later buckets, nor in `measured_at`, live or folded."""
    scene = build(watch)
    stopped = {"uptime_seconds": None, "reachable": False, "net_rx_bytes": None, "net_tx_bytes": None}
    after_stop = scene.start + timedelta(seconds=60)
    add_samples(
        scene, "workvm", WORKVM, after_stop, [(None, None)] * 4, session_id=scene.main, state="stopping", **stopped
    )
    for offset, state in ((300, "stopped"), (600, "stopped"), (615, "deleting")):
        at = scene.start + timedelta(seconds=offset)
        add_samples(scene, "workvm", WORKVM, at, [(None, None)], session_id=scene.main, state=state, **stopped)
    scene.roll()
    expected = {"measured_ms": 60_000, "first_at": format_time(scene.start)}
    expected["last_at"] = format_time(scene.start + timedelta(seconds=300))
    rollups = _rows(watch.hub, "SELECT ts, samples FROM hub.metric_rollup WHERE entity_id = %s", WORKVM)
    assert rollups == [(scene.start, 4)]  # only the running samples, only their bucket
    # live: the main session's newest raw sample; folded (no raw samples left): the end of the newest bucket
    for newest in (300, 600):
        body = scene.body()
        [workvm] = body["workvms"]
        assert {key: workvm[key] for key in expected} == expected
        assert body["total"]["workvm_measured_ms"] == 60_000
        assert body["measured_at"] == format_time(scene.start + timedelta(seconds=newest))
        scene.roll(RAW_RETENTION + timedelta(hours=1))


def test_the_split_per_model_adds_up_with_the_rest_of_unknown_models(scene: Scene) -> None:
    body = scene.body()
    models = body["models"]
    assert [row["model_id"] for row in models] == [OPUS, SONNET, None]
    assert [(row["tokens"], row["requests"], row["value_micro_usd"]) for row in models] == [
        (6610, 4, 2900),
        (1500, 2, 500),
        (15, 1, 7),
    ]
    for name in (*AI, "tokens", "value_micro_usd"):
        assert sum(row[name] for row in models) == body["total"][name], name


def test_the_cpu_and_memory_match_the_monitoring_series(scene: Scene) -> None:
    """Acceptance: the figures of a session are those of its monitoring series (5-minute points of the raw samples:
    the mean of a bucket, sample-weighted over the buckets, and the largest value)."""
    sessions = by_id(scene.body()["sessions"], "session_id")
    start = scene.start
    for metric, figure in (("cpu_ratio", "mean_cores"), ("mem_used_bytes", "mean_bytes")):
        response = scene.watch.admin.browser.get(
            "/v1/monitoring/series",
            params={
                "entity_kind": "session",
                "entity_id": scene.main,
                "metric": metric,
                "from": format_time(start),
                "to": format_time(start + timedelta(seconds=600)),
                "step": "300",
            },
        )
        assert response.status_code == 200, response.text
        first, second = (point[1] for point in response.json()["points"])
        # 4 samples in the first bucket, 1 in the second
        weighted = (first * 4 + second) / 5
        value = sessions[scene.main]["cpu" if metric == "cpu_ratio" else "memory"][figure]
        assert value == pytest.approx(weighted)
    peaks = _rows(
        scene.hub,
        "SELECT max(cpu_ratio), max(mem_used_bytes) FROM hub.metric_sample WHERE entity_id = %s",
        scene.main,
    )
    assert (sessions[scene.main]["cpu"]["peak_cores"], sessions[scene.main]["memory"]["peak_bytes"]) == peaks[0]


def test_a_closed_task_keeps_its_totals_after_the_monitoring_retention(scene: Scene) -> None:
    live = scene.body()
    _execute(
        scene.hub, "UPDATE hub.task SET state = 'closed', closed_at = %s WHERE id = %s", scene.watch.now(), scene.task
    )
    assert scene.roll(timedelta(hours=8)) == 4  # main, child, grandchild and the work VM are folded
    assert _rows(scene.hub, "SELECT count(*) FROM hub.metric_sample") == [(0,)]
    folded = scene.body()
    assert scene.roll(timedelta(days=91)) == 0  # the rollups are gone, the totals stay
    assert _rows(scene.hub, "SELECT count(*) FROM hub.metric_rollup") == [(0,)]
    after = scene.body()
    for body in (folded, after):
        assert same(body["total"], live["total"])
        assert len(body["sessions"]) == len(live["sessions"])
        assert all(same(a, b) for a, b in zip(body["sessions"], live["sessions"], strict=True))
        assert body["workvms"] == live["workvms"]
        # without raw samples the last measurement is the end of the newest bucket
        assert body["measured_at"] == format_time(scene.start + timedelta(seconds=600))


def test_a_running_task_grows_with_its_measurements(scene: Scene) -> None:
    before = scene.body()
    later = scene.start + timedelta(seconds=600)
    add_samples(scene, "session", scene.silent, later, [(1.0, 1000), (1.0, 1000)])
    add_samples(scene, "workvm", WORKVM, later, [(1.0, 9000)], session_id=scene.main)
    scene.roll()
    after = scene.body()
    assert after["total"]["cpu"]["core_seconds"] == pytest.approx(before["total"]["cpu"]["core_seconds"] + 45.0)
    assert after["total"]["memory"]["peak_bytes"] == 9000
    assert after["measured_at"] == format_time(later + timedelta(seconds=15))
    assert by_id(after["sessions"], "session_id")[scene.silent]["cpu"]["measured_seconds"] == 30


def test_a_task_without_anything_measured(watch: Watch) -> None:
    task = add_task(watch)
    response = watch.admin.browser.get(f"/v1/tasks/{task}/consumption")
    body = response.json()
    assert (body["measured_at"], body["total"]["cpu"], body["total"]["memory"]) == (None, None, None)
    assert (body["models"], body["sessions"], body["workvms"], body["total"]["value_bases"]) == ([], [], [], [])
    assert (body["total"]["cache_tokens"], body["total"]["context_share"]) == (0, None)


SHOWN = Path(__file__).resolve().parents[4] / "contracts/fixtures/api/task-consumption.response/valid/shown.json"
"""The shared fixture of the usage strip and the reserved capacity: the web test renders it, the tool test prints it."""
TASK_USAGE = Path(__file__).resolve().parents[4] / "contracts/fixtures/api/task-get.response/valid/usage.json"
"""The strip's figures of the same data as the task answer's `usage`: the web's usage strip renders it."""
STRIP = ("input_tokens", "output_tokens", "cache_tokens", "context_share", "value_micro_usd", "value_bases")


def test_the_strip_and_the_reserved_capacity_of_the_shared_fixture(watch: Watch) -> None:
    """For the data of `contracts/fixtures/api/task-consumption.response/valid/shown.json` - a working main session on
    a provider's cost whose last request filled a quarter of its window, a subagent on a subscription, and a work VM
    of size `standard` the main session held for half an hour without a market price - the hub answers the figures
    of that fixture: the usage strip's tokens, cost with its bases and context share, the reserved vCPU-hours and
    GiB-hours, and the cores and memory of each size."""
    task = add_task(watch)
    main = add_session(watch, task, created=timedelta(hours=1), ended=None, state="working")
    child = add_session(watch, task, created=timedelta(minutes=30), ended=timedelta(minutes=10), parent=main, depth=1)
    hub = watch.hub
    add_usage(hub, main, (2, 12_000, 800, 300, 100, 0), cost=1300, basis="provider", model=None, context=(40, 160))
    add_usage(hub, child, (1, 1000, 200, 0, 0, 0), cost=2_000_000, basis="subscription_equivalent", model=None)
    held = 1_800_000
    for resource, quantity in (("held", held), ("vcpu", 4 * held), ("memory", 8192 * held)):
        _execute(
            hub,
            "INSERT INTO hub.reservation_counter (session_id, vm_id, vm_kind, resource, price_id, quantity)"
            " VALUES (%s, %s, 'work', %s, 0, %s)",
            main,
            WORKVM,
            resource,
            quantity,
        )
    body = watch.admin.browser.get(f"/v1/tasks/{task}/consumption").json()
    shared = json.loads(SHOWN.read_text())
    assert {name: body["total"][name] for name in STRIP} == {name: shared["total"][name] for name in STRIP}
    assert body["total"]["equivalent"] == shared["total"]["equivalent"]
    assert body["sizes"] == shared["sizes"]
    # the strip reads the same figures from the task's answer (and its live frames), never from this one: one function
    usage = watch.admin.browser.get(f"/v1/tasks/{task}").json()["usage"]
    strip = json.loads(TASK_USAGE.read_text())["usage"]
    assert {name: usage[name] for name in STRIP} == {name: strip[name] for name in STRIP}
    assert usage["updated_at"] is not None


def test_the_context_share_needs_a_counter_and_a_window() -> None:
    assert (totals.context_share(None, None), totals.context_share(5, 0), totals.context_share(1, 4)) == (
        None,
        None,
        0.25,
    )


def test_the_totals_of_several_tasks_are_those_of_each_task(scene: Scene) -> None:
    """`usage_totals_of` (the `session` frames of an outbox push, #2517) answers for several tasks in one query what
    `usage_totals` answers for each: the sums over main sessions and subagents of every depth, and the context share
    of the newest main session of each task - never of another task's newer main session, nor of a newer subagent."""
    watch, hub = scene.watch, scene.hub
    # a second task whose sessions interleave in time with the scene's: an older main session at half its window, the
    # newest main session at a quarter, and a newer subagent whose window is full
    other = add_task(watch)
    old_main = add_session(watch, other, created=timedelta(minutes=55), ended=timedelta(minutes=35))
    new_main = add_session(watch, other, created=timedelta(minutes=35), ended=None, state="working")
    child = add_session(watch, other, created=timedelta(minutes=3), ended=None, parent=new_main, depth=1)
    add_usage(hub, old_main, (4, 300, 30, 20, 10, 0), cost=40, basis="provider", model=OPUS, context=(100, 200))
    add_usage(hub, new_main, (2, 200, 20, 0, 5, 0), cost=30, basis="list_price", model=OPUS, context=(50, 200))
    add_usage(hub, child, (1, 100, 10, 0, 0, 0), cost=7, basis="provider", model=SONNET, context=(200, 200))
    # a task whose only session has no counter yet, and one without any session
    silent = add_task(watch)
    add_session(watch, silent, created=timedelta(minutes=2), ended=None, state="working")
    empty = add_task(watch)
    tasks = [scene.task, other, silent, empty]
    with hub.pool.connection() as connection:
        each = {UUID(task): totals.usage_totals(connection, task) for task in tasks}
        together = totals.usage_totals_of(connection, [UUID(task) for task in reversed(tasks)])
    assert together == each
    assert each[UUID(other)]["context_share"] == 0.25
    assert (each[UUID(other)]["input_tokens"], each[UUID(other)]["cache_tokens"]) == (600, 35)
    assert (each[UUID(other)]["value_micro_usd"], each[UUID(other)]["value_bases"]) == (77, ["list_price", "provider"])
    assert each[UUID(scene.task)]["context_share"] == 0.0  # the scene's newest main session (the failed-over one)
    assert each[UUID(silent)]["context_share"] is None
    assert each[UUID(silent)]["updated_at"] is None
    assert each[UUID(empty)] == each[UUID(silent)]


def test_rights_and_the_read_log(scene: Scene) -> None:
    watch = scene.watch
    assert scene.get(watch.member).status_code == 200
    for actor, task in ((watch.other.founder, scene.task), (watch.admin, new_id()), (watch.admin, "not-an-id")):
        response = scene.get(actor, task)
        assert (response.status_code, response.json()["error"]) == (404, "not_found"), task
    hidden = add_task(watch, watch.hidden)
    add_session(watch, hidden, created=timedelta(minutes=1), ended=None, wg=watch.hidden)
    assert scene.get(watch.member, hidden).status_code == 404
    assert scene.get(watch.admin, hidden).status_code == 200
    scene.hub.flush_read_log()
    logged = "SELECT result, count(*) FROM hub.audit WHERE action = 'read.task.consumption' GROUP BY result"
    assert dict(_rows(scene.hub, logged))["ok"] == 2


def test_the_read_is_one_snapshot(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """A `usage` item committed between two statements of the read is in none of them: the split per model still adds
    up to the total, with no negative rest."""
    before = scene.body()
    measured_at = read._measured_at

    def committing(connection: Any, task: Any, entities: Any) -> Any:
        for table in ("usage_counter", "usage_model_counter"):
            _execute(
                scene.hub,
                f"UPDATE hub.{table} SET input_tokens = input_tokens + 1000 WHERE session_id = %s",
                scene.main,
            )
        return measured_at(connection, task, entities)

    monkeypatch.setattr(read, "_measured_at", committing)
    body = scene.body()
    for name in (*AI, "tokens", "value_micro_usd"):
        assert sum(row[name] for row in body["models"]) == body["total"][name], name
        assert all(row[name] >= 0 for row in body["models"]), name
    assert body["total"]["input_tokens"] == before["total"]["input_tokens"]
    monkeypatch.undo()
    assert scene.body()["total"]["input_tokens"] == before["total"]["input_tokens"] + 1000


def test_the_breakdown_is_capped(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(read, "ROWS_MAX", 2)
    body = scene.body()
    assert (len(body["sessions"]), len(body["workvms"]), body["truncated"]) == (2, 1, True)
    assert body["total"]["sessions"] == 5


def test_the_fold_takes_every_final_bucket_once(scene: Scene) -> None:
    hub = scene.hub
    assert scene.roll(timedelta(hours=8)) == 4
    with hub.pool.connection() as connection, connection.transaction():
        through = _rows(hub, "SELECT folded_through FROM hub.metric_rollup_cursor")[0][0]
        assert fold(connection, through) == 0  # nothing new: no second fold of the same buckets
    stored = _rows(hub, f"SELECT {', '.join(FIGURE_NAMES)} FROM hub.metric_total WHERE entity_id = %s", scene.main)
    assert stored[0][:3] == (5, 75, 75)
    # a work VM whose raw samples are gone keeps its session from its total; one without either is not attributable,
    # nor is a session the hub does not know
    later = bucket_start(scene.watch.now() + timedelta(hours=2))
    for entity_kind, entity in (("workvm", WORKVM), ("workvm", "wvm-ffffffff"), ("session", new_id())):
        _execute(
            hub,
            "INSERT INTO hub.metric_rollup (entity_kind, entity_id, ts, device_id, samples, cpu_ratio_avg,"
            " cpu_ratio_max, mem_used_bytes_avg, mem_used_bytes_max, reachable, state)"
            " VALUES (%s, %s, %s, %s, 2, 1.0, 1.0, 10, 10, true, 'running')",
            entity_kind,
            entity,
            later,
            scene.watch.own.id,
        )
    with hub.pool.connection() as connection, connection.transaction():
        assert fold(connection, later + timedelta(seconds=300)) == 1
    assert _rows(
        hub, "SELECT entity_id, session_id::text, samples FROM hub.metric_total WHERE entity_kind = 'workvm'"
    ) == [(WORKVM, scene.main, 6)]


def test_raw_samples_go_only_after_their_bucket_was_folded(scene: Scene) -> None:
    """The storage cleanup and the rollup pass prune raw samples only up to what the pass folded and the start of the
    bucket at the raw retention's edge (`prune_bound`): before the first fold nothing, never a bucket not folded."""
    hub = scene.hub
    now = scene.watch.now()
    edge = bucket_start(now - RAW_RETENTION)
    _execute(hub, "UPDATE hub.metric_rollup_cursor SET folded_through = NULL")
    with hub.pool.connection() as connection:
        assert prune_bound(connection, now) == NEVER  # nothing folded yet
    _execute(hub, "UPDATE hub.metric_rollup_cursor SET folded_through = %s", edge - timedelta(hours=1))
    with hub.pool.connection() as connection:
        assert prune_bound(connection, now) == edge - timedelta(hours=1)
    _execute(hub, "UPDATE hub.metric_rollup_cursor SET folded_through = %s", now)
    with hub.pool.connection() as connection:
        assert prune_bound(connection, now) == edge


def _egress_price(hub: Any, usd_pico: int, valid_from: datetime) -> int:
    """A market price of egress (pico-USD per GiB) from `valid_from` on, written as a migration would (the operator's
    `prices.add` refuses a past valid-from)."""
    found = _rows(
        hub,
        "INSERT INTO hub.market_price (id, resource, unit, price_pico_usd, provider, product, region, price_page,"
        " read_on, valid_from, created_at) SELECT max(id) + 1, 'egress', 'gib', %s, 'Example Cloud', 'Egress',"
        " 'Test region', 'https://cloud.example/pricing', '2026-11-20', %s, %s FROM hub.market_price RETURNING id",
        usd_pico,
        valid_from,
        valid_from,
    )
    return int(found[0][0])


def _kept(watch: Watch, task: str) -> dict[str, Any]:
    """The task's kept figures, computed at the hub clock."""
    with watch.hub.pool.connection() as connection:
        figures.refresh(connection, [UUID(task)], watch.hub.clock())
    found = _rows(watch.hub, f"SELECT {figures.picked()} FROM hub.task_figure f WHERE f.task_id = %s", task)
    return dict(zip(figures.ORDERS, found[0], strict=True))


def _egress(watch: Watch, task: str) -> tuple[dict[str, Any] | None, int, int]:
    """The egress of the task's equivalent, its total and the task list's figure `equivalent`."""
    response = watch.admin.browser.get(f"/v1/tasks/{task}/consumption")
    assert response.status_code == 200, response.text
    equivalent = response.json()["total"]["equivalent"]
    egress = next((item for item in equivalent["resources"] if item["resource"] == "egress"), None)
    return egress, int(equivalent["total_micro_usd"]), _kept(watch, task)["equivalent"]


def test_the_egress_is_priced_at_its_time_live_and_once_folded(watch: Watch) -> None:
    """ADR-477 section 7: the increase of the egress counter per bucket, at the price of the bucket's start; a restarted
    counter counts from 0; live before the fold, the same after it, continued across two folds."""
    hub, gib = watch.hub, 2**30
    task = add_task(watch)
    session = add_session(watch, task, created=timedelta(hours=1), ended=None, state="working")
    start = bucket_start(watch.now() - timedelta(minutes=30))
    scene = Scene(watch, task, session, session, session, session, session, start)
    first = _egress_price(hub, 120_000_000_000, start - timedelta(hours=1))  # 0.12 USD per GiB
    second = _egress_price(hub, 240_000_000_000, start + timedelta(seconds=300))  # from the second bucket on
    # the session's counter: 0.5 GiB, then 1 GiB (+0.5), then restarted at 0.25 GiB (+0.25); its work VM: 1 GiB
    for bucket, sent in enumerate((gib // 2, gib, gib // 4)):
        add_samples(scene, "session", session, start + timedelta(seconds=300 * bucket), [(0.5, 10)], net_tx_bytes=sent)
    add_samples(scene, "workvm", WORKVM, start, [(1.0, 10)], session_id=session, net_tx_bytes=gib)
    add_samples(scene, "session", session, start + timedelta(seconds=900), [(0.5, 10)], net_tx_bytes=None)
    # another task whose bucket lies before every egress price: shown without a price, left out of the total
    other = add_task(watch)
    early = add_session(watch, other, created=timedelta(hours=3), ended=None, state="working")
    add_sample(hub, "session", early, start - timedelta(hours=2), watch.own.id, net_tx_bytes=gib)
    scene.roll()
    # 0.5 GiB x 0.12 + 0.75 GiB x 0.24 + the work VM's 1 GiB x 0.12 = 0.06 + 0.18 + 0.12 USD
    expected = {"resource": "egress", "unit": "gib", "quantity": 2.25, "amount_micro_usd": 360_000}
    live = _egress(watch, task)
    assert live == ({**expected, "unpriced_quantity": 0.0}, 360_000, 360_000)
    unpriced = ({**expected, "quantity": 1.0, "amount_micro_usd": 0, "unpriced_quantity": 1.0}, 0, 0)
    assert _egress(watch, other) == unpriced
    assert _rows(hub, "SELECT count(*) FROM hub.reservation_counter WHERE resource = 'egress'") == [(0,)]
    # the first bucket is folded; the rest stays live and continues from the folded counter
    with hub.pool.connection() as connection, connection.transaction():
        fold(connection, start + timedelta(seconds=300))
    totals = "SELECT entity_id, net_tx_last FROM hub.metric_total WHERE task_id = %s ORDER BY entity_id"
    assert _rows(hub, totals, task) == sorted([(session, gib // 2), (WORKVM, gib)])
    assert (_egress(watch, task), _egress(watch, other)) == (live, unpriced)
    scene.roll(timedelta(hours=8))
    assert (_egress(watch, task), _egress(watch, other)) == (live, unpriced)
    assert _rows(hub, totals, task) == sorted([(session, gib // 4), (WORKVM, gib)])
    counters = _rows(
        hub,
        "SELECT vm_id, vm_kind, price_id, quantity FROM hub.reservation_counter"
        " WHERE resource = 'egress' AND session_id = %s ORDER BY vm_id, price_id",
        session,
    )
    assert counters == sorted(
        [
            (session, "session", first, gib // 2),
            (session, "session", second, gib // 2 + gib // 4),
            (WORKVM, "work", first, gib),
        ]
    )
    assert _rows(hub, "SELECT price_id FROM hub.reservation_counter WHERE session_id = %s", early) == [(0,)]


def test_combine_keeps_unmeasured_values_unmeasured() -> None:
    at = datetime(2026, 11, 21, 11, 0)
    base = dict.fromkeys(FIGURE_NAMES, 0) | {"first_at": at, "last_at": at}
    none = base | dict.fromkeys(("cpu_core_seconds", "cpu_peak", "mem_byte_seconds", "mem_peak_bytes"), None)
    some = base | {"cpu_core_seconds": 3.0, "cpu_peak": 1.5, "mem_byte_seconds": 2.0, "mem_peak_bytes": 7}
    later = some | {"first_at": at + timedelta(minutes=5), "last_at": at + timedelta(minutes=5), "cpu_peak": 0.5}
    assert read.combine(None, some) == some
    assert read.combine(none, none) == none
    assert read.combine(none, some) == some
    assert read.combine(some, none) == some
    both = read.combine(later, some)
    assert (both["cpu_core_seconds"], both["cpu_peak"], both["first_at"], both["last_at"]) == (
        6.0,
        1.5,
        at,
        at + timedelta(minutes=5),
    )
    assert (read.cpu_json(None), read.memory_json(none)) == (None, None)


def _list(watch: Watch, order: str, *, contract: bool = True, **query: str) -> Any:
    return watch.admin.browser.get(
        f"/v1/workgroups/{watch.mine.default_wg}/tasks",
        params={"order": order, **query},
        extensions={} if contract else {"contract": False},
    )


@pytest.mark.parametrize("order", figures.ORDERS)
def test_the_task_list_orders_by_each_figure(scene: Scene, order: str) -> None:
    small = add_task(scene.watch)
    add_session(scene.watch, small, created=timedelta(seconds=30), ended=timedelta(seconds=20), model=None)
    empty = add_task(scene.watch)
    jobs.JOBS[0].run(scene.hub)
    first = _list(scene.watch, order, limit="1")
    assert first.status_code == 200, first.text
    seen = [row["task_id"] for row in first.json()["tasks"]]
    page = first.json()
    while page["next_before"] is not None:
        page = _list(scene.watch, order, limit="1", before=page["next_before"]).json()
        seen += [row["task_id"] for row in page["tasks"]]
    tied = [scene.task, *sorted([small, empty], reverse=True)]
    expected = [scene.task, small, empty] if order == "runtime" else tied
    assert seen == expected
    row = first.json()["tasks"][0]
    totals = scene.body()["total"]
    assert row["consumption"] == {
        "tokens": totals["tokens"],
        "value": totals["value_micro_usd"],
        "core_time": round(totals["cpu"]["core_seconds"] * 1000),
        "memory_peak": totals["memory"]["peak_bytes"],
        "runtime": totals["runtime_ms"],
        "equivalent": totals["equivalent"]["total_micro_usd"],
    }
    # a task never measured has no CPU and no memory (null, never 0) and comes after every measured one (above)
    unmeasured = next(row for row in _list(scene.watch, order).json()["tasks"] if row["task_id"] == empty)
    assert (unmeasured["consumption"]["core_time"], unmeasured["consumption"]["memory_peak"]) == (None, None)
    assert unmeasured["consumption"]["tokens"] == 0
    # without reserved VMs the equivalent is the tokens' comparison value, and the sessions add up to it
    assert totals["equivalent"]["total_micro_usd"] == totals["value_micro_usd"]
    assert totals["equivalent"]["total_micro_usd"] == sum(
        session["equivalent"]["total_micro_usd"] for session in scene.body()["sessions"]
    )


@pytest.mark.parametrize("order", figures.ORDERS)
def test_a_filter_leaves_its_tasks_alone_in_the_order_of_a_figure(watch: Watch, order: str) -> None:
    """The largest figure belongs to a task the filter leaves out: no page shows it or ends at it. The tied tasks lie on
    both sides of a cursor, and the last task has the figures of one never measured."""
    column = figures.KEPT[order]
    other, large, never, *tied = (add_task(watch) for _ in range(6))
    _execute(watch.hub, "UPDATE hub.task SET state = 'idle' WHERE id = %s", other)
    for task, figure in ((other, 900), (large, 500), *((task, 70) for task in tied)):
        _execute(watch.hub, f"UPDATE hub.task_figure SET {column} = %s WHERE task_id = %s", figure, task)
    least = None if order in figures.MEASURED else 0
    expected = [(large, 500), *((task, 70) for task in sorted(tied, reverse=True)), (never, least)]

    def walk(**query: Any) -> list[list[tuple[str, int | None]]]:
        pages: list[list[tuple[str, int | None]]] = []
        before: dict[str, Any] = {}
        while True:
            response = _list(watch, order, limit="2", **query, **before)
            assert response.status_code == 200, response.text
            page = response.json()
            pages.append([(row["task_id"], row["consumption"][order]) for row in page["tasks"]])
            if page["next_before"] is None:
                return pages
            before = {"before": page["next_before"]}

    assert walk(state="working") == [expected[0:2], expected[2:4], expected[4:]]
    assert walk(state="idle") == [[(other, 900)]]
    assert walk(state="closed") == [[]]
    assert walk() == [[(other, 900), expected[0]], expected[1:3], expected[3:]]


def test_the_job_keeps_the_figures_of_tasks_at_work_and_walks_over_the_others(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-477 section 4: a new task has its row at once, with nothing consumed and nothing measured. A pass computes
    every task with a session that runs or ended within `SETTLED`, and of the others the next ones of its walk, which
    begins again after the last one. A pass that finds the same figures writes nothing."""
    monkeypatch.setattr(figures, "BATCH", 1)
    monkeypatch.setattr(figures, "WALK", 1)
    hub = watch.hub
    running, ended, *old = sorted(add_task(watch) for _ in range(4))
    never = {"tokens": 0, "value": 0, "core_time": None, "memory_peak": None, "runtime": 0, "equivalent": 0}
    columns = f"SELECT {figures.picked()} FROM hub.task_figure f WHERE f.task_id = %s"

    def kept(task: str) -> dict[str, Any]:
        return dict(zip(figures.ORDERS, _rows(hub, columns, task)[0], strict=True))

    assert [kept(task) for task in (running, ended, *old)] == [never] * 4
    day = timedelta(days=1)
    for task, end in ((running, None), (ended, timedelta(minutes=30)), (old[0], day), (old[1], day)):
        created = timedelta(hours=1) if end is None else end + timedelta(hours=1)
        session = add_session(watch, task, created=created, ended=end, state="working" if end is None else "stopped")
        add_usage(hub, session, (1, 10, 5, 0, 0, 0), cost=70, basis="provider", model=OPUS)
    done = never | {"tokens": 15, "value": 70, "runtime": 3_600_000, "equivalent": 70}
    run = figures.TaskFigures()
    # the walk begins with the smallest IDs, here the two tasks at work
    assert run(hub) == 2
    assert [kept(task) for task in (running, ended, *old)] == [done, done, never, never]
    assert run(hub) == 0
    assert run(hub) == 1
    assert [kept(task) for task in old] == [done, never]
    assert run(hub) == 1
    assert kept(old[1]) == done
    _execute(hub, "UPDATE hub.usage_counter SET cost_micro_usd = 80")
    assert run(hub) == 2  # the walk is at its end: the tasks at work alone
    assert (kept(running)["value"], kept(old[0])["value"]) == (80, 70)
    assert [run(hub) for _ in range(4)] == [0, 0, 1, 1]
    assert kept(old[1]) == done | {"value": 80, "equivalent": 80}


def test_the_tasks_at_work_are_read_in_portions(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1191: no statement reads more than `AT_WORK` sessions; a task with several of them, running and ended, is
    named once, one whose last session ended before `SETTLED` or that never had one is not. Each cursor walks an index
    row by row: a sort, a bitmap or a scan of the table would read all of them for the first portion."""
    assert f"FETCH {figures.AT_WORK} FROM at_work" == figures._NEXT_AT_WORK
    monkeypatch.setattr(figures, "_NEXT_AT_WORK", "FETCH 2 FROM at_work")
    both, running, ended, old, _empty = (add_task(watch) for _ in range(5))
    minute = timedelta(minutes=1)
    for task, end in (
        *((both, None), (both, None), (both, minute), (both, 2 * minute), (both, 90 * minute)),
        *((running, None), (ended, 59 * minute), (old, 61 * minute)),
    ):
        state = "working" if end is None else "stopped"
        add_session(watch, task, created=timedelta(hours=2), ended=end, state=state)
    portions: list[int] = []
    plans: list[str] = []

    class Seen:
        """The connection of the job, the plan of each cursor and the size of each portion noted."""

        def __init__(self, connection: Any) -> None:
            self.transaction = connection.transaction
            self._execute = connection.execute

        def execute(self, statement: str, *values: Any, **named: Any) -> Any:
            if statement.startswith("DECLARE at_work"):
                plan = self._execute(f"EXPLAIN {statement}", *values, **named).fetchall()
                plans.append("\n".join(line for (line,) in plan))
            answer = self._execute(statement, *values, **named)
            if statement == figures._NEXT_AT_WORK:
                portions.append(answer.rowcount)
            return answer

    with watch.hub.pool.connection() as connection:
        found = figures.at_work(cast(Any, Seen(connection)), watch.hub.clock())
    assert found == sorted(UUID(task) for task in (both, running, ended))
    assert portions == [2, 1, 0, 2, 1, 0]
    of_running, of_ended = plans
    # both indexes hold only the sessions that run
    assert "using session_wg_active " in of_running or "using session_wg_vm_active " in of_running, of_running
    assert "using session_wg_ended " in of_ended, of_ended
    for plan in plans:
        assert not any(whole in plan for whole in ("Sort", "Seq Scan", "Bitmap", "Hash")), plan


def test_a_batch_is_bounded_by_its_tasks_and_their_live_entities(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1191: one statement of the job reads the rollups of a few sessions and work VMs and the stored rows of a few
    sessions; a task with more than `ENTITIES` or `SESSIONS` of them is a batch of its own."""
    monkeypatch.setattr(figures, "BATCH", 3)
    monkeypatch.setattr(figures, "ENTITIES", 4)
    monkeypatch.setattr(figures, "SESSIONS", 10)
    tasks = [UUID(int=number) for number in range(8)]
    live = {
        tasks[place]: [("session", str(count)) for count in range(many)] for place, many in ((4, 3), (5, 2), (6, 9))
    }
    assert list(figures._batches(tasks, live, {})) == [tasks[0:3], tasks[3:5], tasks[5:6], tasks[6:7], tasks[7:8]]
    sessions = {tasks[0]: 6, tasks[1]: 4, tasks[2]: 1, tasks[3]: 11}
    assert list(figures._batches(tasks[:5], {}, sessions)) == [tasks[0:2], tasks[2:3], tasks[3:4], tasks[4:5]]
    assert list(figures._batches([], live, sessions)) == []


def test_a_pass_bounds_its_statements_by_the_sessions_of_the_tasks(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pass counts the sessions of its tasks itself; a task without one takes no room."""
    monkeypatch.setattr(figures, "SESSIONS", 5)
    other, empty = add_task(scene.watch), add_task(scene.watch)
    add_session(scene.watch, other, created=timedelta(minutes=1), ended=None, state="working")
    real, seen = figures._batches, []

    def recorded(*named: Any) -> Any:
        for batch in real(*named):
            seen.append(batch)
            yield batch

    monkeypatch.setattr(figures, "_batches", recorded)
    tasks = [UUID(scene.task), UUID(other), UUID(empty)]
    with scene.hub.pool.connection() as connection:
        figures.refresh(connection, tasks, scene.hub.clock())
    assert seen == [tasks[:1], tasks[1:]]


def _large(watch: Watch) -> Scene:
    """The scene with egress of its main session and of three more work VMs, one of them without a CPU figure."""
    scene = build(watch)
    gib = 2**30
    _egress_price(watch.hub, 120_000_000_001, scene.start - timedelta(hours=1))
    for number, cpu in enumerate((0.3, None, 0.7)):
        for bucket in (0, 1):
            at = scene.start + timedelta(seconds=300 * bucket)
            sent = (bucket + 1) * gib // (number + 3)
            add_samples(
                scene, "workvm", f"wvm-0000000{number}", at, [(cpu, 100)], session_id=scene.main, net_tx_bytes=sent
            )
    scene.roll()
    return scene


def test_a_task_read_in_parts_has_the_figures_of_one_statement(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1191: a task with more live entities than `ENTITIES` or more sessions than `SESSIONS` is read in parts, each
    of one statement with at most that many; its figures are those of one statement and of the tab "Consumption", live,
    half folded and folded."""
    scene = _large(watch)
    for session, quantity in ((scene.main, 3_600_000), (scene.child, 1_234_567), (scene.failed, 7_654_321)):
        _execute(
            watch.hub,
            "INSERT INTO hub.reservation_counter (session_id, vm_id, vm_kind, resource, price_id, quantity)"
            " SELECT %s, 'wvm-0000000a', 'work', p.resource, p.id, %s FROM hub.market_price p"
            " WHERE p.resource IN ('vcpu', 'memory')",
            session,
            quantity,
        )
    named = figures._named
    parts: list[int] = []

    def counted(entities: Any) -> Any:
        parts.append(len(entities))
        return named(entities)

    monkeypatch.setattr(figures, "_named", counted)
    clear = (
        "UPDATE hub.task_figure SET tokens = 0, value_micro_usd = 0, core_ms = NULL, memory_peak_bytes = NULL,"
        " runtime_ms = 0, equivalent_micro_usd = 0"
    )

    large = figures._refresh_large
    in_parts: list[UUID] = []

    def noted(connection: Any, task: UUID, *named: Any) -> int:
        in_parts.append(task)
        return large(connection, task, *named)

    monkeypatch.setattr(figures, "_refresh_large", noted)

    def kept(entities: int, sessions: int) -> dict[str, Any]:
        _execute(watch.hub, clear)
        parts.clear()
        in_parts.clear()
        monkeypatch.setattr(figures, "ENTITIES", entities)
        monkeypatch.setattr(figures, "SESSIONS", sessions)
        monkeypatch.setattr(figures, "_NEXT_SESSIONS", f"FETCH {sessions} FROM sessions")
        return _kept(watch, scene.task)

    def same_in_parts() -> dict[str, Any]:
        whole = kept(1000, 1000)
        assert (len(parts), in_parts) == (1, [])
        # the task has five sessions: too many of them, of the live entities, or of both
        for entities, sessions in ((1000, 4), (1, 2), (3, 1)):
            assert kept(entities, sessions) == whole, (entities, sessions)
            assert in_parts == [UUID(scene.task)]
            assert max(parts, default=0) <= entities
        total = scene.body()["total"]
        assert whole["equivalent"] == total["equivalent"]["total_micro_usd"]
        assert whole["core_time"] == round(total["cpu"]["core_seconds"] * 1000)
        assert whole["memory_peak"] == total["memory"]["peak_bytes"]
        return whole

    live = same_in_parts()
    assert live["equivalent"] > live["value"]  # the egress is in
    for folded in (300, 600):  # the first bucket, then both
        with watch.hub.pool.connection() as connection, connection.transaction():
            assert fold(connection, scene.start + timedelta(seconds=folded)) > 0
        assert same_in_parts() == live
    # figures that did not change are not written again; a sum measured in no part stays null
    with watch.hub.pool.connection() as connection:
        assert figures.refresh(connection, [UUID(scene.task)], watch.hub.clock()) == 0
    _execute(watch.hub, "UPDATE hub.metric_rollup SET cpu_ratio_avg = NULL, mem_used_bytes_max = NULL")
    _execute(watch.hub, "DELETE FROM hub.metric_total")
    unmeasured = kept(1, 2)
    assert in_parts
    assert (unmeasured["core_time"], unmeasured["memory_peak"]) == (None, None)


def test_every_read_of_a_large_task_is_bounded(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """No statement over the parts of the task reads more than `ENTITIES` live entities, `SESSIONS` session IDs or
    sessions, or `TOTALS` folded totals, and together they read each once."""
    scene = _large(watch)
    with watch.hub.pool.connection() as connection, connection.transaction():
        fold(connection, scene.start + timedelta(seconds=300))  # some entities have both, totals and live rollups
    expected = _kept(watch, scene.task)
    _execute(watch.hub, "UPDATE hub.task_figure SET core_ms = 0, tokens = 0")
    assert f"FETCH {figures.SESSIONS} FROM sessions" == figures._NEXT_SESSIONS
    assert f"FETCH {figures.TOTALS} FROM totals" == figures._NEXT_TOTALS
    monkeypatch.setattr(figures, "ENTITIES", 2)
    monkeypatch.setattr(figures, "SESSIONS", 2)
    monkeypatch.setattr(figures, "_NEXT_SESSIONS", "FETCH 2 FROM sessions")
    monkeypatch.setattr(figures, "_NEXT_TOTALS", "FETCH 3 FROM totals")
    entities: list[str] = []
    ids: list[int] = []
    sessions: list[UUID] = []
    totals: list[int] = []

    class Seen:
        """The connection of the job, the size of each read noted."""

        def __init__(self, connection: Any) -> None:
            self.transaction = connection.transaction
            self._execute = connection.execute

        def execute(self, statement: str, values: Any = None, **named: Any) -> Any:
            answer = self._execute(statement, values, **named)
            if statement == figures._PART:
                assert len(values["ids"]) <= 2
                entities.extend(values["ids"])
            elif statement == figures._STORED:
                assert len(values["sessions"]) <= 2
                sessions.extend(values["sessions"])
            elif statement == figures._NEXT_SESSIONS:
                ids.append(answer.rowcount)
            elif statement == figures._NEXT_TOTALS:
                totals.append(answer.rowcount)
            return answer

    with watch.hub.pool.connection() as connection:
        live = figures.live_entities(connection)[UUID(scene.task)]
        assert figures.refresh(cast(Any, Seen(connection)), [UUID(scene.task)], watch.hub.clock()) == 1
    assert sorted(entities) == sorted(entity for _kind, entity in live)
    stored = _rows(watch.hub, "SELECT id FROM hub.session WHERE task_id = %s", scene.task)
    assert sorted(sessions) == sorted(row[0] for row in stored)
    assert (sum(ids), max(ids)) == (len(stored), 2)
    [(folded,)] = _rows(watch.hub, "SELECT count(*) FROM hub.metric_total WHERE task_id = %s", scene.task)
    assert (sum(totals), max(totals)) == (folded, 3)
    kept = _rows(watch.hub, f"SELECT {figures.picked()} FROM hub.task_figure f WHERE f.task_id = %s", scene.task)
    assert dict(zip(figures.ORDERS, kept[0], strict=True)) == expected


def test_the_parts_of_a_task_are_one_snapshot(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """A fold that commits between two parts moves rollups into the stored totals: they count once."""
    scene = _large(watch)
    monkeypatch.setattr(figures, "ENTITIES", 2)
    expected = _kept(watch, scene.task)
    _execute(watch.hub, "UPDATE hub.task_figure SET core_ms = 0, equivalent_micro_usd = 0")
    named = figures._named
    folded: list[int] = []

    def folding(entities: Any) -> Any:
        if len(folded) == 1:  # before the second part
            folded.append(scene.roll(timedelta(hours=8)))
        elif not folded:
            folded.append(0)
        return named(entities)

    monkeypatch.setattr(figures, "_named", folding)
    assert _kept(watch, scene.task) == expected
    assert folded[1] > 0


def test_a_task_that_is_gone_keeps_no_figures(watch: Watch) -> None:
    with watch.hub.pool.connection() as connection:
        entities = [("session", new_id(), UUID(int=1))]
        assert figures._refresh_large(connection, UUID(int=1), entities, watch.hub.clock()) == 0


def test_the_statements_for_a_task_with_hundreds_of_live_work_vms(watch: Watch, migrated_db: HubDatabase) -> None:
    """Every statement of the job for one task with 400 running sessions and 400 work VMs, each with 7 h of rollups not
    folded yet (67,200), each session with stored usage, totals and reservations; the time of each statement is
    printed and judged by no test (ADR-3753)."""
    hub, many = watch.hub, 400
    task, start = add_task(watch), bucket_start(watch.now() - timedelta(hours=7))
    _egress_price(hub, 120_000_000_000, start - timedelta(hours=1))
    with seeding(hub.pool) as connection:
        connection.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
            " SELECT gen_random_uuid(), %s, %s, %s, %s, %s, 0, 'working', %s FROM generate_series(1, %s)",
            (task, watch.mine.id, watch.mine.default_wg, watch.admin.id, watch.own.id, start, many),
        )
        connection.execute(
            "INSERT INTO hub.metric_latest (entity_kind, entity_id, ts, device_id, session_id, state)"
            " SELECT e.kind, CASE e.kind WHEN 'session' THEN s.id::text"
            " ELSE 'wvm-' || lpad(to_hex(row_number() OVER ()), 8, '0') END,"
            " %s, %s, CASE e.kind WHEN 'workvm' THEN s.id END, 'running'"
            " FROM hub.session s CROSS JOIN (VALUES ('session'), ('workvm')) e (kind) WHERE s.task_id = %s",
            (watch.now(), watch.own.id, task),
        )
        connection.execute(
            "INSERT INTO hub.metric_rollup (entity_kind, entity_id, ts, device_id, samples, cpu_ratio_avg,"
            " cpu_ratio_max, mem_used_bytes_avg, mem_used_bytes_max, net_tx_bytes, reachable, state)"
            " SELECT l.entity_kind, l.entity_id, %s + n * interval '5 minutes', l.device_id, 20, 0.5, 1, 1000, 2000,"
            " (n + 1) * 1048576, true, 'running' FROM generate_series(0, 83) n CROSS JOIN hub.metric_latest l",
            (start,),
        )
        connection.execute("UPDATE hub.metric_rollup_cursor SET folded_through = %s", (start,))
        # the stored rows of each session: its usage, a folded total of one core second and its reservations
        connection.execute(
            f"INSERT INTO hub.usage_counter (session_id, {', '.join(AI)}, cost_micro_usd, cost_basis,"
            " context_used_tokens, context_window_tokens, updated_at)"
            " SELECT id, 1, 1, 1, 1, 1, 1, 1, 'provider', 1, 2, now() FROM hub.session WHERE task_id = %s",
            (task,),
        )
        connection.execute(
            "INSERT INTO hub.metric_total (entity_kind, entity_id, session_id, task_id, samples, measured_seconds,"
            " cpu_seconds, cpu_core_seconds, cpu_peak, mem_seconds, first_at, last_at)"
            " SELECT 'session', id::text, id, task_id, 1, 15, 15, 1, 1, 0, %s, %s FROM hub.session WHERE task_id = %s",
            (start, start, task),
        )
        connection.execute(
            "INSERT INTO hub.reservation_counter (session_id, vm_id, vm_kind, resource, price_id, quantity)"
            " SELECT s.id, 'wvm-' || left(md5(s.id::text), 8), 'work', p.resource, p.id, 1000000 FROM hub.session s"
            " CROSS JOIN hub.market_price p WHERE s.task_id = %s AND p.resource IN ('vcpu', 'memory', 'disk')",
            (task,),
        )
    with migrated_db.admin() as admin:
        for table in (
            *("session", "usage_counter", "metric_total", "reservation_counter", "metric_rollup", "metric_latest"),
        ):
            admin.execute(f"ANALYZE hub.{table}")
    taken: list[float] = []

    class Timed:
        """The connection of the job, each statement timed."""

        def __init__(self, connection: Any) -> None:
            self.transaction = connection.transaction
            self._execute = connection.execute

        def execute(self, *values: Any, **named: Any) -> Any:
            began = time.perf_counter()
            answer = self._execute(*values, **named)
            taken.append(time.perf_counter() - began)
            return answer

    with hub.pool.connection() as connection:
        figures.refresh(connection, [UUID(task)], hub.clock() - timedelta(minutes=1))  # warm
        assert figures.at_work(cast(Any, Timed(connection)), hub.clock()) == [UUID(task)]
        assert figures.refresh(cast(Any, Timed(connection)), [UUID(task)], hub.clock()) == 1
    # each entity: 84 buckets of 300 s at half a core; each session: its folded core second
    kept = _rows(hub, "SELECT core_ms, memory_peak_bytes, tokens FROM hub.task_figure WHERE task_id = %s", task)
    assert kept == [(2 * many * 84 * 150 * 1000 + many * 1000, 2000, many * 4)]
    assert len(taken) > 2 * many / figures.ENTITIES
    measured("consumption.task_figures", max(taken), "the slowest statement")  # row `WORK consumption.task_figures`


def test_a_pass_holds_no_transaction_between_its_statements(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """A batch commits before the next one: another connection sees its figures, and a failure of a later batch loses
    none of them."""
    monkeypatch.setattr(figures, "BATCH", 1)
    hub, now = scene.hub, scene.hub.clock()
    other = add_task(scene.watch)
    real = figures._batches

    def failing(tasks: Any, live: Any, sessions: Any) -> Any:
        batches = real(tasks, live, sessions)
        yield next(batches)
        raise RuntimeError("the second batch")

    monkeypatch.setattr(figures, "_batches", failing)
    with hub.pool.connection() as connection:
        assert UUID(scene.task) in figures.at_work(connection, now)
        with pytest.raises(RuntimeError, match="the second batch"):
            figures.refresh(connection, [UUID(scene.task), UUID(other)], now)
        assert connection.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
        kept = _rows(hub, "SELECT tokens FROM hub.task_figure WHERE task_id = %s", scene.task)
    assert kept == [(scene.body()["total"]["tokens"],)]


def test_a_page_by_a_figure_reads_the_kept_rows_of_its_index_alone(scene: Scene) -> None:
    """Each order is an index of `hub.task_figure`, so no page sorts the tasks of the workgroup (ADR-1191)."""
    with scene.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL enable_seqscan = off")
        connection.execute("SET LOCAL enable_bitmapscan = off")
        connection.execute("SET LOCAL enable_sort = off")
        for order in figures.ORDERS:
            key = figures.order_key(order)
            plan = connection.execute(
                f"EXPLAIN SELECT f.task_id FROM hub.task_figure f WHERE f.wg_id = %s AND ({key}, f.task_id) < (5, %s)"
                f" ORDER BY {key} DESC, f.task_id DESC LIMIT 10",
                (scene.watch.mine.default_wg, scene.task),
            ).fetchall()
            text = "\n".join(line for (line,) in plan)
            assert "Sort" not in text, (order, text)
            assert "using task_figure_" in text, (order, text)


def test_the_figure_order_refuses_a_foreign_cursor(scene: Scene) -> None:
    # -1 names a figure never measured; below it nothing exists
    for before in ("abc", read_cursor({"id": scene.task, "value": -2}), read_cursor({"id": scene.task, "value": 1.5})):
        response = _list(scene.watch, "tokens", contract=False, before=before)
        assert (response.status_code, response.json()["detail"]["pointers"]) == (400, ["/before"]), before
    assert _list(scene.watch, "dearest", contract=False).status_code == 400


def read_cursor(data: dict[str, Any]) -> str:
    return b64u_encode(json.dumps(data, separators=(",", ":"), sort_keys=True).encode())
