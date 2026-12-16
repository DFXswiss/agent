"""U-HUB-notices (timing, ADR-1191, ADR-1316 P4): `GET /v1/device/notices` and every path of
`POST /v1/device/notices/{id}` answer each call within 100 ms in the hub's process, on a real PostgreSQL, over a
`hub.monitor_notice` of 200,000 delivered notices of other owners and 20,000 delivered ones of the measured owner, with
the newest undelivered notice of each of 100 monitor tasks of the measured owner listed (the list's maximum). The
measured device also carries production's volume of sessions: 200,000 ended main sessions of other tasks and 2,000
ended ones of the owner's hosted orchestrator, beside 2,000 hosted orchestrators of other users. The section `monitor`
of `GET /v1/device/state` of that device, which read the notices before P4, is measured at the same volume.

Each call is measured as ADR-1191 section 2 says, by the timer around the hub app's whole ASGI stack of the auto-fix
timing test (`Timer`): from the hand-over of the request to the app to the hand-over of the answer's last byte. Every
one of the `CALLS` measured calls of each route stays below 100 ms; the 99th percentile and the median are printed as
an aid for reports. `delivered` is measured from undelivered notices each time: the reset sets them undelivered again
through the owner's connection, outside the timer."""

from __future__ import annotations

import gc
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.device import state as device_state
from agent_hub.device.state import Section, StateRequest
from agent_hub.http import limits
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, CALLS, WARM, Timer, figures, ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitor.test_monitor import _now, _on
from tests.platform.hub.monitorops.test_notices import _insert, _orchestrator
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet

TASKS = 100
ENDED_SESSIONS, ORCHESTRATOR_SESSIONS, HOSTED = 200_000, 2_000, 2_000
SESSIONS_SQL = (
    "INSERT INTO hub.session SELECT r.* FROM hub.session s, generate_series(1, %s) g,"
    " LATERAL jsonb_populate_record(NULL::hub.session, to_jsonb(s) || jsonb_build_object('id', gen_random_uuid(),"
    " 'task_id', CASE WHEN %s THEN s.task_id ELSE gen_random_uuid() END, 'state', 'stopped',"
    " 'created_at', s.created_at - make_interval(secs => g))) r WHERE s.id = %s"
)
"""Copies of a session row (one `jsonb_populate_record` per row: `(f(...)).*` would call it once per column)."""
HOSTED_SQL = (
    "INSERT INTO hub.task SELECT r.* FROM hub.task t, generate_series(1, %s) g,"
    " LATERAL jsonb_populate_record(NULL::hub.task, to_jsonb(t) || jsonb_build_object("
    "'id', gen_random_uuid(), 'number', t.number + 100000 + g, 'rank', t.rank || g::text || 'z')) r"
    " WHERE t.id = (SELECT task_id FROM hub.session WHERE id = %s)"
)
OTHER_HOSTED_SQL = (
    "INSERT INTO hub.hosted_orchestrator_task (task_id, user_id, created_at, number)"
    " SELECT t.id, gen_random_uuid(), now(), 1 FROM hub.task t WHERE t.number > 100000 AND t.org_id ="
    " (SELECT org_id FROM hub.session WHERE id = %s)"
)
SEEDED = ("monitor_notice", "session", "task", "hosted_orchestrator_task")
"""The tables of schema `hub` `_seed` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
OTHERS, OWN = 200_000, 20_000
OTHERS_SQL = (
    "INSERT INTO hub.monitor_notice (id, task_id, owner_id, event, ordered_at, delivered_at, delivered_by)"
    " SELECT gen_random_uuid(), %s, gen_random_uuid(), 'stale', %s, %s, %s FROM generate_series(1, %s)"
)
OWN_SQL = (
    "INSERT INTO hub.monitor_notice (id, task_id, owner_id, event, ordered_at, delivered_at, delivered_by)"
    " SELECT gen_random_uuid(), %s, %s, 'stale', %s - interval '1 day', %s, %s FROM generate_series(1, %s)"
)


def _seed(ops: Ops, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch) -> tuple[str, list[str]]:
    """The module docstring's volume: the owner's hosted orchestrator session and the notices listed for it."""
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    now = _now(ops)
    tasks = [_on(ops)[0] for _ in range(TASKS)]
    session = _orchestrator(ops)
    listed = [
        _insert(ops, task, "degraded", now - timedelta(seconds=TASKS - index)) for index, task in enumerate(tasks)
    ]
    ops.desk.execute(OTHERS_SQL, tasks[0], now, now, ops.device.id, OTHERS)
    ops.desk.execute(OWN_SQL, tasks[0], ops.scene.writer.id, now, now, ops.device.id, OWN)
    # the seed's sessions are copies of a main session of the hub's own (a main session has no agent path)
    owner.execute("ALTER TABLE hub.session DISABLE TRIGGER session_agent_path")
    owner.execute(SESSIONS_SQL, (ENDED_SESSIONS, False, session))
    owner.execute(SESSIONS_SQL, (ORCHESTRATOR_SESSIONS, True, session))
    owner.execute("ALTER TABLE hub.session ENABLE TRIGGER session_agent_path")
    owner.execute(HOSTED_SQL, (HOSTED, session))
    owner.execute(OTHER_HOSTED_SQL, (session,))
    for table in SEEDED:
        owner.execute(f"ANALYZE hub.{table}")
    return session, listed


def _measure(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, routes: dict[str, tuple[Callable[[], Any], Callable[[], Any]]]
) -> None:
    """Every route's `CALLS` calls below the bound, each after its reset (module docstring)."""
    timer = Timer(ops.hub.app.middleware_stack)
    monkeypatch.setattr(ops.hub.app, "middleware_stack", timer)
    measured: dict[str, list[float]] = {}
    for name, (call, reset) in routes.items():
        for _ in range(WARM):
            reset()
            call()
        gc.collect()
        found = []
        for _ in range(CALLS):
            reset()
            before = len(timer.seen)
            call()
            assert len(timer.seen) == before + 1, name
            found.append(timer.seen[-1])
        measured[name] = found
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {name: [round(v * 1000, 1) for v in durations if v >= BOUND_SECONDS] for name, durations in measured.items()}
    assert not any(over.values()), {name: found for name, found in over.items() if found}


@pytest.mark.timing
def test_the_notice_routes_stay_below_100_ms(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, listed = _seed(ops, owner, monkeypatch)
    quiet(migrated_db, *(f"hub.{table}" for table in SEEDED))
    device = ops.fleet.client(ops.device)
    [notice] = ok(device.get("/v1/device/notices"))["notices"]
    assert (notice["id"], len(notice["covers"])) == (listed[-1], TASKS)
    path = f"/v1/device/notices/{notice['id']}"

    def post(outcome: str, state: str) -> Callable[[], Any]:
        def call() -> None:
            body = {"kind": "monitor", "outcome": outcome, "session_id": session, "covers": notice["covers"]}
            assert ok(device.post(path, json=body)) == {"state": state}

        return call

    def undelivered() -> None:
        ops.desk.execute(
            "UPDATE hub.monitor_notice SET delivered_at = NULL, delivered_by = NULL WHERE id = ANY(%s::uuid[])", listed
        )

    routes: dict[str, tuple[Callable[[], Any], Callable[[], Any]]] = {
        "GET /v1/device/notices": (lambda: ok(device.get("/v1/device/notices")), lambda: None),
        "POST /v1/device/notices/{id} held": (post("held", "open"), lambda: None),
        "POST /v1/device/notices/{id} refused": (post("refused", "open"), lambda: None),
        "POST /v1/device/notices/{id} delivered": (post("delivered", "delivered"), undelivered),
        "POST /v1/device/notices/{id} delivered (repeated)": (post("delivered", "delivered"), lambda: None),
    }
    _measure(ops, monkeypatch, routes)


@pytest.mark.timing
def test_the_monitor_section_of_the_device_state_stays_below_100_ms(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The section `monitor` of `GET /v1/device/state` of the device that serves the hosted orchestrator, at the same
    volume, measured inside each of `CALLS` real calls of the route: it no longer reads the notices (they moved to
    `GET /v1/device/notices`), its `turns` still read the sessions of the device. The whole route's figures are
    printed as an aid; its other sections are not this test's."""
    _seed(ops, owner, monkeypatch)
    quiet(migrated_db, *(f"hub.{table}" for table in SEEDED))
    spent: list[float] = []

    def timed(provide: Callable[[StateRequest], Any]) -> Callable[[StateRequest], Any]:
        def call(request: StateRequest) -> Any:
            start = time.perf_counter()
            try:
                return provide(request)
            finally:
                spent.append(time.perf_counter() - start)

        return call

    found = tuple(
        Section(section.fields, timed(section.provide)) if section.fields == ("monitor",) else section
        for section in device_state.sections()
    )
    assert sum(section.fields == ("monitor",) for section in found) == 1
    monkeypatch.setattr(device_state, "sections", lambda: found)
    device = ops.fleet.client(ops.device)
    assert "notices" not in ok(device.get("/v1/device/state"))["monitor"]
    timer = Timer(ops.hub.app.middleware_stack)
    monkeypatch.setattr(ops.hub.app, "middleware_stack", timer)
    for _ in range(WARM):
        ok(device.get("/v1/device/state"))
    gc.collect()
    spent.clear()
    before = len(timer.seen)
    for _ in range(CALLS):
        ok(device.get("/v1/device/state"))
    assert (len(spent), len(timer.seen)) == (CALLS, before + CALLS)
    print("ms max/p99/median section monitor", [round(value, 1) for value in figures(spent)])
    print("ms max/p99/median GET /v1/device/state", [round(value, 1) for value in figures(timer.seen[before:])])
    assert not [round(value * 1000, 1) for value in spent if value >= BOUND_SECONDS]
