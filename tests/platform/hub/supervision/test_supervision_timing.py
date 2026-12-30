"""U-HUB-supervision (timing, ADR-1191, ADR-1490 section 3): `GET /v1/device/notices` and every path of
`POST /v1/device/notices/{id}` of the kind `supervision`, and `PUT /v1/tasks/{task}/fields`, whose attention refresh
reads the newest supervision row of the task in `_INPUTS` (`agent_hub.attention.store`), answer each call within
the maximum in the hub's process, on a real PostgreSQL.

The volume is that of the monitor notices' timing test (`tests/platform/hub/monitorops/test_notices_timing.py`: 100
listed monitor notices, 220,000 delivered ones, 202,000 ended main sessions and 2,000 hosted orchestrators of other
users), and beside it `WAKES` wakes of the measured device (99 of them listed: the list's maximum beside the monitor's
one prompt), `OTHER_WAKES` rows of the last `LIST_WINDOW` of idle main sessions on another device (`OTHERS_PER_TASK`
per task of `OTHER_TASKS` tasks: wakes, escalations and deliveries reported after the escalation, `EVENTS`) and
`OLD_ROWS` rows older than that window. The measured task of the fields route carries `TASK_ROWS` rows of its own. Each
call is measured by the same timer around the hub app's whole ASGI stack (`_measure`). `delivered` is measured from a
new undelivered wake each time: the reset appends one through the owner's connection, outside the timer (the table is
append-only, E-66). The sweep's statements, which no route runs, are timed around each call on one connection."""

from __future__ import annotations

import gc
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.notices.supervision import LIST_WINDOW
from agent_hub.openpulls import store as guard
from agent_hub.supervision import facts, store
from agent_hub.supervision.jobs import SWEEP_LIMIT
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, CALLS, WARM, figures, ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitorops.test_notices_timing import SEEDED, _measure, _seed
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet
from tests.platform.hub.supervision.test_supervision import GRACE, _advance, _incident, _now, _sweep

WAKES = 100
OTHER_TASKS, OTHERS_PER_TASK = 2_000, 10
OTHER_WAKES = OTHER_TASKS * OTHERS_PER_TASK
OLD_ROWS = 200_000
TASK_ROWS = 2_000
KEY = "e" * 64
OTHER_SESSIONS_SQL = (
    "INSERT INTO hub.session SELECT r.* FROM hub.session s, hub.task t,"
    " LATERAL jsonb_populate_record(NULL::hub.session, to_jsonb(s) || jsonb_build_object('id', gen_random_uuid(),"
    " 'task_id', t.id, 'device_id', %s::uuid, 'state', 'idle', 'created_at', s.created_at + interval '1 second')) r"
    " WHERE s.id = %s AND t.number > 100000"
)
"""An idle main session on the other device for each hosted orchestrator task of other users (`_seed`)."""
EVENTS = " LATERAL (SELECT (ARRAY['woken', 'delivered', 'escalated'])[1 + g %% 3] AS event) e"
"""By the row's number `g` (1 the newest): `delivered`, `escalated`, `woken`, again and again: each task's newest row
is a delivery reported after the escalation of its wake, and its newest row that is not `delivered` an escalation."""
OTHER_WAKES_SQL = (
    "INSERT INTO hub.task_supervision (id, org_id, task_id, session_id, event, key, person_at, heads, wake_id, reason,"
    " at) SELECT gen_random_uuid(), s.org_id, s.task_id, s.id, e.event, %s, %s, '[]',"
    " CASE WHEN e.event = 'delivered' THEN gen_random_uuid() END, CASE WHEN e.event = 'escalated' THEN 'limit' END,"
    " %s - make_interval(secs => g) FROM hub.session s, generate_series(1, %s) g," + EVENTS + " WHERE s.device_id ="
    " %s::uuid AND s.state = 'idle'"
)
OLD_SQL = (
    "INSERT INTO hub.task_supervision (id, org_id, task_id, session_id, event, key, person_at, heads, wake_id,"
    " reason, at) SELECT gen_random_uuid(), %s, gen_random_uuid(), gen_random_uuid(), e.event, %s, %s, '[]',"
    " CASE WHEN e.event = 'delivered' THEN gen_random_uuid() END, CASE WHEN e.event = 'escalated' THEN 'limit' END,"
    " %s - make_interval(days => 2, secs => g) FROM generate_series(1, %s) g,"
    " LATERAL (SELECT (ARRAY['woken', 'delivered', 'escalated', 'cleared'])[1 + g %% 4] AS event) e"
)
TASK_SQL = (
    "INSERT INTO hub.task_supervision (id, org_id, task_id, session_id, event, key, person_at, heads, wake_id, reason,"
    " at) SELECT gen_random_uuid(), org_id, task_id, session_id, e.event, %s, person_at - interval '1 day', '[]',"
    " CASE WHEN e.event = 'delivered' THEN gen_random_uuid() END, CASE WHEN e.event = 'escalated' THEN 'limit' END,"
    " at - make_interval(days => 2, secs => g) FROM hub.task_supervision, generate_series(1, %s) g,"
    + EVENTS
    + " WHERE id = %s"
)
"""Older rows of the measured task under an older input of a person (wakes, escalations and deliveries reported after
them, `EVENTS`): its newest row stays its wake."""
WAKE_SQL = (
    "INSERT INTO hub.task_supervision (id, org_id, task_id, session_id, event, key, person_at, heads, at)"
    " SELECT %s, org_id, task_id, session_id, 'woken', key, person_at, heads, at FROM hub.task_supervision"
    " WHERE id = %s"
)
"""A new undelivered wake of the same task and session (the reset of `delivered`)."""


def _wakes(ops: Ops) -> None:
    """`WAKES` tasks of the incident (`test_supervision._incident`) on the measured device, swept once after the grace:
    each has its wake."""
    for index in range(WAKES):
        _incident(ops, shift=10 * (index + 1))
    _advance(ops, GRACE)
    assert _sweep(ops) == WAKES


def _volume(ops: Ops, owner: psycopg.Connection[Any], session: str) -> None:
    """The other device's wakes and the old rows of the module docstring."""
    now, other = _now(ops), str(ops.scene.other_device.id)
    owner.execute("ALTER TABLE hub.session DISABLE TRIGGER session_agent_path")
    owner.execute(OTHER_SESSIONS_SQL, (other, session))
    owner.execute("ALTER TABLE hub.session ENABLE TRIGGER session_agent_path")
    owner.execute(OTHER_WAKES_SQL, (KEY, now - timedelta(hours=1), now, OTHERS_PER_TASK, other))
    owner.execute(OLD_SQL, (ops.desk.org, KEY, now - timedelta(days=3), now, OLD_ROWS))
    [(count,)] = ops.desk.rows("SELECT count(*) FROM hub.task_supervision WHERE at > %s", now - LIST_WINDOW)
    assert count >= OTHER_WAKES + WAKES
    [(late,)] = ops.desk.rows(
        "SELECT count(*) FROM hub.task_supervision d WHERE d.event = 'delivered' AND d.at > %s AND EXISTS (SELECT 1"
        " FROM hub.task_supervision x WHERE x.task_id = d.task_id AND x.event = 'escalated' AND x.at < d.at)",
        now - LIST_WINDOW,
    )
    assert late >= OTHER_TASKS  # deliveries reported after an escalation, in the listed window


@pytest.mark.timing
def test_the_supervision_wakes_stay_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    _wakes(ops)
    session, _listed = _seed(ops, owner, monkeypatch)
    _volume(ops, owner, session)
    quiet(migrated_db, *(f"hub.{table}" for table in (*SEEDED, "task_supervision")))
    device = ops.fleet.client(ops.device)
    notices = ok(device.get("/v1/device/notices"))["notices"]
    listed = [item for item in notices if item["kind"] == "supervision"]
    # one answer holds at most 100 notices: the monitor's one prompt and 99 of the 100 wakes
    assert (len(notices), len(listed)) == (100, WAKES - 1)
    wake, repeated = listed[0], listed[1]
    path = f"/v1/device/notices/{wake['id']}"
    fresh = [wake["id"]]

    def body(key: str, outcome: str, notice: dict[str, Any]) -> dict[str, Any]:
        return {"kind": "supervision", "outcome": outcome, "session_id": notice["session_id"], "covers": [key]}

    def post(outcome: str, state: str) -> Callable[[], Any]:
        def call() -> None:
            assert ok(device.post(path, json=body(wake["id"], outcome, wake))) == {"state": state}

        return call

    def delivered() -> None:
        key = fresh[-1]
        assert ok(device.post(f"/v1/device/notices/{key}", json=body(key, "delivered", wake))) == {"state": "delivered"}

    def undelivered() -> None:
        key = str(uuid7())
        owner.execute(WAKE_SQL, (key, wake["id"]))
        fresh.append(key)

    def again() -> None:
        key = repeated["id"]
        assert ok(device.post(f"/v1/device/notices/{key}", json=body(key, "delivered", repeated))) == {
            "state": "delivered"
        }

    again()  # delivered once before the measurement: every measured call is a repeated report
    routes: dict[str, tuple[Callable[[], Any], Callable[[], Any]]] = {
        "GET /v1/device/notices (supervision)": (lambda: ok(device.get("/v1/device/notices")), lambda: None),
        "POST /v1/device/notices/{id} supervision held": (post("held", "open"), lambda: None),
        "POST /v1/device/notices/{id} supervision refused": (post("refused", "open"), lambda: None),
        "POST /v1/device/notices/{id} supervision delivered": (delivered, undelivered),
        "POST /v1/device/notices/{id} supervision delivered (repeated)": (again, lambda: None),
    }
    _measure(ops, monkeypatch, routes)


@pytest.mark.timing
def test_the_attention_refresh_of_a_supervised_task_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`PUT /v1/tasks/{task}/fields` that moves the status of a task with its wake between `todo` and `inProgress`:
    each call refreshes the task's attention record, whose `_INPUTS` reads the task's newest supervision row."""
    _wakes(ops)
    session, _listed = _seed(ops, owner, monkeypatch)
    _volume(ops, owner, session)
    [(task, wake)] = ops.desk.rows(
        "SELECT task_id::text, id::text FROM hub.task_supervision WHERE event = 'woken' AND key <> %s"
        " ORDER BY at, id LIMIT 1",
        KEY,
    )
    owner.execute(TASK_SQL, (KEY, TASK_ROWS, UUID(wake)))
    quiet(migrated_db, *(f"hub.{table}" for table in (*SEEDED, "task_supervision")))
    browser = ops.scene.writer.browser
    statuses = ["todo", "inProgress"]

    def put() -> None:
        statuses.reverse()
        ok(browser.put(f"/v1/tasks/{task}/fields", json={"status": statuses[0]}))

    _measure(ops, monkeypatch, {"PUT /v1/tasks/{task}/fields (status, supervised task)": (put, lambda: None)})


@pytest.mark.timing
def test_the_statements_of_the_sweep_stay_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sweep is a job, no request, but its statements hold rows a request may wait for: the candidates
    (`store.candidates`, `_CANDIDATES`, a whole pass of `SWEEP_LIMIT`) and the facts of one woken task (`facts.read`:
    its task, session, attention inputs and pull requests, with the guard's orders of ADR-1490 section 5), each within
    the maximum on the same volume; the guard's rule 5 of ADR-1517 (`openpulls.store.supervised`, any task) for a woken
    head, and the locks of the woken task's pull requests (`facts.lock_pulls`, ADR-1490 section 5)."""
    _wakes(ops)
    session, _listed = _seed(ops, owner, monkeypatch)
    _volume(ops, owner, session)
    quiet(migrated_db, *(f"hub.{table}" for table in (*SEEDED, "task_supervision")))
    [(task,)] = ops.desk.rows(
        "SELECT task_id FROM hub.task_supervision WHERE event = 'woken' AND key <> %s ORDER BY at, id LIMIT 1", KEY
    )
    [(repo_id, number)] = ops.desk.rows(
        "SELECT p.repo_id, p.number FROM hub.core_pull p JOIN hub.core_pull_task ct ON ct.repo_id = p.repo_id"
        " AND ct.number = p.number WHERE ct.task_id = %s AND ct.role = 'created' AND p.state = 'open'"
        " ORDER BY ct.at DESC LIMIT 1",
        task,
    )
    now = _now(ops)
    statements: dict[str, Callable[[Any], Any]] = {
        "sweep _CANDIDATES (store.candidates)": lambda connection: store.candidates(connection, SWEEP_LIMIT, now),
        "sweep facts (facts.read, woken task)": lambda connection: facts.read(connection, task, now, guard=True),
        "sweep facts without the guard's orders": lambda connection: facts.read(connection, task, now),
        "guard rule 5 (openpulls.store.supervised)": lambda connection: guard.supervised(
            connection, cast(guard.Pull, guard.read_pull(connection, repo_id, number))
        ),
        "sweep pull locks (facts.lock_pulls, woken task)": lambda connection: facts.lock_pulls(connection, task),
    }
    measured: dict[str, list[float]] = {}
    with ops.hub.pool.connection() as connection:
        assert len(store.candidates(connection, SWEEP_LIMIT, now)) >= WAKES
        assert facts.read(connection, task, now) is not None
        found_pull = guard.read_pull(connection, repo_id, number)
        assert found_pull is not None
        assert guard.supervised(connection, found_pull)  # the woken head is named
        assert facts.lock_pulls(connection, task)
        for name, statement in statements.items():
            for _ in range(WARM):
                statement(connection)
            gc.collect()
            found = []
            for _ in range(CALLS):
                start = time.perf_counter()
                statement(connection)
                found.append(time.perf_counter() - start)
            measured[name] = found
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {name: [round(v * 1000, 1) for v in durations if v >= BOUND_SECONDS] for name, durations in measured.items()}
    assert not any(over.values()), {name: found for name, found in over.items() if found}
