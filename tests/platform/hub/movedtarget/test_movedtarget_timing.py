"""U-HUB-movedtarget (timing, ADR-1191; ADR-1316 P9b): every route of the moved-target check answers each call within
100 ms in the hub's process, and so does each decision of the job `movedtarget.decide`, on a real PostgreSQL.

The volume: `OTHER_ROWS` rows of `hub.moved_target_event` of other sessions (found, ordered and delivered cases, a third
of them inside the listing window), and `LISTED` idle main sessions on the measured device, each with an answer the hub
ordered. Measured around the hub app's whole ASGI stack (`monitorops.test_notices_timing._measure`), `CALLS` calls each
after `WARM` ones:

- `GET /v1/device/notices` listing the `LISTED` answers;
- `POST /v1/device/notices/{id}` `delivered`, each call for a new ordered answer (appended outside the timer: the
  table is append-only, E-66) and `held`;
- `POST /v1/device/outbox` with one `session.target_moved`;
- `GET /v1/device/moved-target-rule`.

Each decision (`store.decide`, one case in its own transaction) is timed on its own connection.
"""

from __future__ import annotations

import time
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.http import limits
from agent_hub.movedtarget import jobs, store
from agent_hub.notices import moved_target
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, CALLS, WARM, figures, ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitorops.test_notices_timing import _measure
from tests.platform.hub.movedtarget.test_movedtarget import _pull, _runner, _turn
from tests.platform.hub.operations.support import Ops

LISTED = 30
OTHER_ROWS = 60_000
VOLUME = """
INSERT INTO hub.moved_target_event (id, case_id, org_id, wg_id, task_id, session_id, event, rule, turn_at, reason,
  answers, heads, device_id, at)
SELECT c.id, c.case_id, %(org)s, %(wg)s, c.task, c.session, c.event,
  CASE WHEN c.event = 'found' THEN 1 END, CASE WHEN c.event = 'found' THEN c.at END,
  NULL, CASE WHEN c.event = 'ordered' THEN 1 END, CASE WHEN c.event = 'ordered' THEN '[]'::jsonb END,
  CASE WHEN c.event = 'delivered' THEN %(device)s::uuid END, c.at
FROM (SELECT CASE WHEN g %% 3 = 0 THEN k.case_id ELSE gen_random_uuid() END AS id, k.case_id, k.task, k.session,
  (ARRAY['found', 'ordered', 'delivered'])[1 + g %% 3] AS event, %(now)s - make_interval(mins => g / 3) AS at
  FROM generate_series(0, %(rows)s - 1) g,
  LATERAL (SELECT md5((g / 3)::text)::uuid AS case_id, md5('t' || (g / 3 %% 500)::text)::uuid AS task,
    md5('s' || (g / 3 %% 500)::text)::uuid AS session) k) c
"""
"""Cases of 500 other sessions, a found, an ordered and a delivered row each, one a minute back from now."""


def _order(ops: Ops, session: str, task: str, now: Any) -> str:
    """A new case of `session` the hub ordered an answer for, appended outside any timer; its ID."""
    case = str(uuid7())
    for event, extra in (("found", (1, now - timedelta(seconds=30), None, None)), ("ordered", (None, None, 1, "[]"))):
        ops.desk.execute(
            "INSERT INTO hub.moved_target_event (id, case_id, org_id, wg_id, task_id, session_id, event, rule, turn_at,"
            " answers, heads, at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            case if event == "found" else str(uuid7()),
            case,
            ops.desk.org,
            ops.desk.wg,
            task,
            session,
            event,
            *extra,
            now,
        )
    return case


@pytest.mark.timing
def test_every_route_and_decision_of_the_moved_target_check_stays_below_100_ms(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    now = ops.hub.app.state.hub.clock()
    _runner(ops)
    owner.execute(
        VOLUME,
        {
            "org": ops.desk.org,
            "wg": ops.desk.wg,
            "device": str(ops.scene.other_device.id),
            "now": now,
            "rows": OTHER_ROWS,
        },
    )
    owner.execute("ANALYZE hub.moved_target_event")
    sessions: list[tuple[str, str]] = []
    for _ in range(LISTED):
        task, session = ops.session()
        _pull(ops, task)
        _turn(ops, session, now - timedelta(minutes=5))
        _order(ops, session, task, now)
        sessions.append((task, session))
    client = ops.fleet.client(ops.device)
    listed = [item for item in ok(client.get("/v1/device/notices"))["notices"] if item["kind"] == moved_target.KIND]
    assert len(listed) == LISTED
    task, session = sessions[0]
    current: list[str] = []

    def fresh() -> None:
        current[:] = [_order(ops, session, task, now)]

    def deliver() -> Any:
        body = {"kind": moved_target.KIND, "outcome": "delivered", "session_id": session, "covers": current}
        return ok(client.post(f"/v1/device/notices/{current[0]}", json=body))

    def hold() -> Any:
        body = {"kind": moved_target.KIND, "outcome": "held", "session_id": session, "covers": current}
        return ok(client.post(f"/v1/device/notices/{current[0]}", json=body))

    seq = [ops.outbox.position()]

    def report() -> Any:
        seq[0] += 1
        detail = {"rule": 1, "at": format_time(now)}
        item = ops.outbox.audit(seq[0], "session.target_moved", detail, session_id=session)
        return ok(ops.outbox.push(item))

    def nothing() -> None:
        return None

    _measure(
        ops,
        monkeypatch,
        {
            "GET notices": (lambda: ok(client.get("/v1/device/notices")), nothing),
            "POST notice delivered": (deliver, fresh),
            "POST notice held": (hold, fresh),
            "POST outbox target_moved": (report, nothing),
            "GET moved-target-rule": (lambda: ok(client.get("/v1/device/moved-target-rule")), nothing),
        },
    )
    # the job's statements: the read of the undecided cases, and each decision in its own transaction
    while jobs.decide_pass(SimpleNamespace(pool=ops.hub.pool, clock=lambda: now)):  # the routes' cases, untimed
        pass
    timed: dict[str, list[float]] = {"undecided": [], "decide": []}
    for _ in range(WARM + CALLS):
        report()
        started = time.perf_counter()
        with transaction(ops.hub.pool) as connection:
            cases = store.undecided(connection, now, jobs.DECIDE_LIMIT)
        timed["undecided"].append(time.perf_counter() - started)
        [case] = [found for found in cases if str(found.session_id) == session]
        started = time.perf_counter()
        with transaction(ops.hub.pool) as connection:
            store.decide(connection, case, now)
        timed["decide"].append(time.perf_counter() - started)
    for name, durations in timed.items():
        measured = durations[WARM:]
        print("ms max/p99/median", name, [round(value, 1) for value in figures(measured)])
        assert not [value for value in measured if value >= BOUND_SECONDS], name
