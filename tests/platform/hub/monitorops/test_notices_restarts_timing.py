"""U-HUB-notices (timing, ADR-1191, ADR-1495): `POST /v1/me/telegram/test` in its branch that places the owner's ended
hosted orchestrator session again, and `GET /v1/device/notices` and `POST /v1/device/notices/{id}` with the open
restart prompts of ADR-1495 section 1 (channel `session`), answer each call within 100 ms in the hub's process, on a
real PostgreSQL, at the volume of `test_notices_timing.py` (its `_seed`). Split from that file so each file stays within
one part of the job `timing` (`scripts/affected_tests.py`, `TIMING_SECONDS`).

Each call is measured as ADR-1191 section 2 says, by the timer around the hub app's whole ASGI stack
(`test_notices_timing._measure`).

Every test run (ADR-3753): `test_open_restart_prompts_of_live_sessions_follow_the_orchestrator_s_oldest_first` proves
which restart prompts are listed, in which order, and the answers to their outcomes, on a small scene without a time."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.sessions import prompts
from tests.platform.hub.autofix.test_autofix_timing import CALLS, WARM, ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.images.occupancy_switch import Switched
from tests.platform.hub.monitor.test_monitor import _now, _on
from tests.platform.hub.monitorops.test_notices import _insert, _listed, _orchestrator, _put, _stopped
from tests.platform.hub.monitorops.test_notices_timing import ORCHESTRATOR_SESSIONS, SEEDED, _measure, _seed
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet

MEASURED = "monitor"
"""The first transition reason the reset gives a session the measured request placed (a valid reason of another
placement, `agent_hub.monitorops.placement.REASON`), so the cap of the orchestrator's placements does not count it."""


@pytest.mark.timing
def test_the_test_message_route_that_places_the_orchestrator_stays_below_100_ms(
    ops: Ops,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    central_images: Switched,
) -> None:
    """`POST /v1/me/telegram/test` in its branch that places the owner's ended hosted orchestrator session again
    (ADR-1495 sections 3 and 4: the scheduler's decision, a new main session with its transition and the audit row
    `monitor.orchestrator`), at the volume of `_seed` with messages. The cap allows three such placements an hour, so
    the reset sets the scene back between requests, outside the timer: the open test message delivered, and the
    session the request placed `stopped` with another first transition reason (`MEASURED`), so it is the ended newest
    main session the next request follows and the cap does not count it; every measured request places one. Its
    `created_at` stays: a session moved in time would void the recorded starts of the prompt routing
    (`agent_hub.sessions.prompts.STILL_A_START`), which no production task does."""
    session, _listed = _seed(ops, owner, monkeypatch, messages=True)
    now = _now(ops)
    ops.desk.execute("UPDATE hub.session SET state = 'stopped', ended_at = %s WHERE id = %s", now, session)
    [(task,)] = ops.desk.rows("SELECT task_id::text FROM hub.session WHERE id = %s", session)
    # the starts of the prompt routing of the orchestrator's 2,001 ended main sessions, as production's job
    # `prompts.route_starts` records them, analyzed like every seeded table: without them the first request records
    # them all, and on statistics of an empty table the next ones read each of them (about 200 ms)
    with transaction(ops.hub.pool) as connection:
        assert prompts.record_starts(connection, [task], now) == ORCHESTRATOR_SESSIONS
    owner.execute("ANALYZE hub.prompt_route_start")
    quiet(migrated_db, *(f"hub.{table}" for table in (*SEEDED, "prompt_route_start")))
    central_images.seed(migrated_db)  # ML-05: the run with the switch on counts the live image builds too
    browser = ops.scene.writer.browser

    def call() -> None:
        assert ok(browser.post("/v1/me/telegram/test", json={}))["ordered"] is True

    def reset() -> None:
        ops.desk.execute(
            "UPDATE hub.monitor_message SET outcome = 'delivered', outcome_at = now(), outcome_by = %s"
            " WHERE event = 'test' AND outcome IS NULL",
            ops.device.id,
        )
        placed = ops.desk.rows(
            "UPDATE hub.session SET state = 'stopped', ended_at = %s WHERE task_id = %s AND depth = 0"
            " AND state NOT IN ('stopped', 'failed') RETURNING id::text",
            now,
            task,
        )
        for (session_id,) in placed:  # the writer may not change a transition: the owner's connection
            owner.execute(
                "UPDATE hub.session_transition SET reason = %s WHERE session_id = %s AND seq = 1",
                (MEASURED, session_id),
            )

    # the transitions are append-only; the reset alone changes one (the route only appends), so the guard is off
    # for the test, switched before the timed calls so no call plans its statements anew after it
    owner.execute("ALTER TABLE hub.session_transition DISABLE TRIGGER session_transition_no_change")
    try:
        _measure(ops, monkeypatch, {"POST /v1/me/telegram/test placing the orchestrator": (call, reset)})
        reset()
    finally:
        owner.execute("ALTER TABLE hub.session_transition ENABLE ALWAYS TRIGGER session_transition_no_change")
    placed = ops.desk.rows(
        "SELECT count(*) FROM hub.session s WHERE s.task_id = %s AND s.depth = 0 AND (SELECT t.reason"
        " FROM hub.session_transition t WHERE t.session_id = s.id AND t.seq = 1) = %s",
        task,
        MEASURED,
    )
    assert placed == [(WARM + CALLS,)]  # every request placed one
    central_images.check()  # switch on: one `IMAGE_BUILDS` per occupancy count; off: none


RESTART_TEXT = "The monitor stalled at 2026-12-17T10:33:00.000Z; resume the monitor and check the gap since the last"
RESTARTS_LIVE = 20
"""Open restart prompts of monitor sessions live on the measured device (ADR-1495 section 1)."""
RESTARTS_ENDED, RESTARTS_DELIVERED = 20_000, 200_000
"""Open restart prompts of sessions that ended before they took them (they stay open, rule E-66), and delivered ones of
other sessions."""
RESTARTS_ENDED_SQL = (
    "INSERT INTO hub.monitor_message (id, task_id, owner_id, channel, event, text, session_id, ordered_at)"
    " SELECT gen_random_uuid(), %s, %s, 'session', 'restart', %s, s.id, %s - interval '1 day'"
    " FROM (SELECT id FROM hub.session WHERE depth = 0 AND state = 'stopped' LIMIT %s) s"
)
RESTARTS_DELIVERED_SQL = (
    "INSERT INTO hub.monitor_message (id, task_id, owner_id, channel, event, text, session_id, ordered_at, outcome,"
    " outcome_at, outcome_by) SELECT gen_random_uuid(), %s, gen_random_uuid(), 'session', 'restart', %s,"
    " gen_random_uuid(), %s - interval '1 day', 'delivered', %s, %s FROM generate_series(1, %s)"
)


def _restart(ops: Ops, task: str, session: str, at: datetime) -> str:
    """An open restart prompt of the monitor session `session`, ordered at `at`; its ID."""
    key = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.monitor_message (id, task_id, owner_id, channel, event, text, session_id, ordered_at)"
        " VALUES (%s, %s, %s, 'session', 'restart', %s, %s, %s)",
        key,
        task,
        ops.scene.writer.id,
        RESTART_TEXT,
        session,
        at,
    )
    return key


def test_open_restart_prompts_of_live_sessions_follow_the_orchestrator_s_oldest_first(ops: Ops) -> None:
    """Three monitor sessions live on the device with an open restart prompt each, written in another order than they
    were ordered: the device is listed the orchestrator's prompt and then these three, the oldest first, but no prompt
    of a session that ended before it took it and none that was delivered. A held one stays open and listed, a
    delivered one leaves the list, and its repeated report answers the same."""
    now = _now(ops)
    monitors = [_on(ops) for _ in range(5)]
    _orchestrator(ops)
    notice = _insert(ops, monitors[0][0], "degraded", now)  # newer than every restart prompt, and still first
    keys = [
        _restart(ops, task, session, now - timedelta(minutes=30) - timedelta(seconds=index))
        for index, (task, session) in enumerate(monitors)
    ]
    _stopped(ops, monitors[3][1])
    ops.desk.execute(
        "UPDATE hub.monitor_message SET outcome = 'delivered', outcome_at = %s, outcome_by = %s WHERE id = %s",
        now,
        ops.device.id,
        keys[4],
    )
    oldest, session = keys[2], monitors[2][1]
    listed = [notice, oldest, keys[1], keys[0]]
    assert [item["id"] for item in _listed(ops)] == listed
    for outcome, state, left in (
        ("held", "open", listed),
        ("delivered", "delivered", [notice, keys[1], keys[0]]),
        ("delivered", "delivered", [notice, keys[1], keys[0]]),
    ):
        assert ok(_put(ops, oldest, outcome=outcome, session=session)) == {"state": state}
        assert [item["id"] for item in _listed(ops)] == left


@pytest.mark.timing
def test_the_notice_routes_with_restart_prompts_stay_below_100_ms(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`GET /v1/device/notices` of a device on which 20 monitor sessions with an open restart prompt are live
    (`hub.monitor_message`, channel `session`, ADR-1495 section 1), beside the orchestrator prompt of `_seed`, 20,000
    open restart prompts of ended sessions and 200,000 delivered ones; and `POST /v1/device/notices/{id}` with a
    restart prompt's key (held, delivered from open each time, a repeated delivered)."""
    _session, _listed = _seed(ops, owner, monkeypatch)
    now = _now(ops)
    live = ops.desk.rows(
        "SELECT s.id::text, s.task_id::text FROM hub.session s JOIN hub.task_mode tm ON tm.task_id = s.task_id"
        " AND tm.mode = 'monitor' WHERE s.device_id = %s AND s.depth = 0 AND s.state = 'working'"
        " ORDER BY s.created_at, s.id LIMIT %s",
        ops.device.id,
        RESTARTS_LIVE,
    )
    assert len(live) == RESTARTS_LIVE
    keys = [
        (_restart(ops, task, session, now - timedelta(minutes=30) + timedelta(seconds=index)), session)
        for index, (session, task) in enumerate(live)
    ]
    writer = ops.scene.writer.id
    # the test's own bulk rows, on its owner connection (as in `_seed`)
    owner.execute(RESTARTS_ENDED_SQL, (live[0][1], writer, RESTART_TEXT, now, RESTARTS_ENDED))
    owner.execute(RESTARTS_DELIVERED_SQL, (live[0][1], RESTART_TEXT, now, now, ops.device.id, RESTARTS_DELIVERED))
    owner.execute("ANALYZE hub.monitor_message")
    quiet(migrated_db, *(f"hub.{table}" for table in SEEDED))
    device = ops.fleet.client(ops.device)
    found = ok(device.get("/v1/device/notices"))["notices"]
    assert [item["id"] for item in found[1:]] == [key for key, _session in keys]  # after the orchestrator's prompt
    key, session = keys[0]
    path = f"/v1/device/notices/{key}"

    def post(outcome: str, state: str) -> Callable[[], Any]:
        def call() -> None:
            body = {"kind": "monitor", "outcome": outcome, "session_id": session, "covers": [key]}
            assert ok(device.post(path, json=body)) == {"state": state}

        return call

    def reopened() -> None:
        ops.desk.execute(
            "UPDATE hub.monitor_message SET outcome = NULL, outcome_at = NULL, outcome_by = NULL WHERE id = %s", key
        )

    routes: dict[str, tuple[Callable[[], Any], Callable[[], Any]]] = {
        "GET /v1/device/notices with restart prompts": (lambda: ok(device.get("/v1/device/notices")), reopened),
        "POST /v1/device/notices/{id} restart held": (post("held", "open"), lambda: None),
        "POST /v1/device/notices/{id} restart delivered": (post("delivered", "delivered"), reopened),
        "POST /v1/device/notices/{id} restart delivered (repeated)": (post("delivered", "delivered"), lambda: None),
    }
    _measure(ops, monkeypatch, routes)
