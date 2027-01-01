"""U-HUB-earlystop (timing, ADR-1191; #2194): every route of the early-stop check answers each call within the maximum
in the hub's process, and so does each decision of the job `earlystop.decide`, on a real PostgreSQL - the pattern of
`tests/platform/hub/movedtarget/test_movedtarget_timing.py`.

The volume: `OTHER_ROWS` rows of `hub.early_stop_event` of other sessions (found, ordered and delivered cases), and
`LISTED` idle main sessions on the measured device, each with a continuation the hub ordered. Around the measured
session the moved-target check's production-shaped seed (`test_movedtarget_timing._seed`): other sessions, their
transitions, operations and pull request links, and the measured session's own long history. Beside it the reads of a
person's stop and interrupt and of an urgency hold at volume (`test_earlystop_plan_timing.seed_holds_and_controls`,
Review 1 at 0d43cda): `HOLDS` urgency holds, `audit_rows()` audit rows of other sessions with every tenth a person's
`session.control`, and each listed session's own control rows and released holds, none of which holds it, so the
listing and each decision read them and still list and continue every session. Each timed decision
reaches the continuation (step 5 of `store`), so every statement of the decision runs. Measured around the hub app's
whole ASGI stack (`monitorops.test_notices_timing._measure`), `CALLS` calls each after `WARM` ones:

- `GET /v1/device/notices` listing the `LISTED` continuations;
- `POST /v1/device/notices/{id}` `delivered`, each call for a new ordered continuation (appended outside the timer)
  and `held`;
- `POST /v1/device/outbox` with one `session.stopped_early` of a turn that ended just before it, its matching `idle`
  transition seeded outside the timer, each call storing a new `found` case (#2310, Review 2 of #2194 finding 9);
- the same report replayed for a turn end whose case is stored, measured on its own: it stores nothing;
- `GET /v1/device/early-stop-rule`.

Each decision (`store.decide`, one case in its own transaction) is timed on its own connection, and the plans of the
reads of the bound name their indexes.
"""

from __future__ import annotations

import time
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from agent_hub import features
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.earlystop import jobs, store
from agent_hub.http import limits
from agent_hub.notices import early_stop
from agent_hub.operations.types import HUMAN_TYPES
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, CALLS, WARM, figures, ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.earlystop.test_earlystop_plan_timing import seed_holds_and_controls
from tests.platform.hub.monitorops.test_notices_timing import _measure
from tests.platform.hub.movedtarget.test_movedtarget import _mode, _pull, _turn
from tests.platform.hub.movedtarget.test_movedtarget_timing import _seed
from tests.platform.hub.operations.support import Ops

ON = SimpleNamespace(features=features.Switches("dev", frozenset({features.WORK_THROUGH})))
LISTED = 30
TURN_SEQ = 2**30
"""The first turn end of a case appended by `_order`: after every transition of its session; each case its own (one
case per turn end, `early_stop_event_turn`)."""
TURNS = iter(range(TURN_SEQ, TURN_SEQ + 1_000_000))
OTHER_ROWS = 60_000
VOLUME = """
INSERT INTO hub.early_stop_event (id, case_id, org_id, wg_id, task_id, session_id, event, rule, cause, turn_at,
  turn_seq, reason, answers, device_id, at)
SELECT c.id, c.case_id, %(org)s, %(wg)s, c.task, c.session, c.event,
  CASE WHEN c.event = 'found' THEN 1 END, CASE WHEN c.event = 'found' THEN 'question' END,
  CASE WHEN c.event = 'found' THEN c.at END, CASE WHEN c.event = 'found' THEN c.turn END,
  NULL, CASE WHEN c.event = 'ordered' THEN 1 END,
  CASE WHEN c.event IN ('found', 'delivered') THEN %(device)s::uuid END, c.at
FROM (SELECT CASE WHEN g %% 3 = 0 THEN k.case_id ELSE gen_random_uuid() END AS id, k.case_id, k.task, k.session,
  (ARRAY['found', 'ordered', 'delivered'])[1 + g %% 3] AS event, %(now)s - make_interval(mins => g / 3) AS at,
  g / 3 AS turn
  FROM generate_series(0, %(rows)s - 1) g,
  LATERAL (SELECT md5((g / 3)::text)::uuid AS case_id, md5('t' || (g / 3 %% 500)::text)::uuid AS task,
    md5('s' || (g / 3 %% 500)::text)::uuid AS session) k) c
"""
"""Cases of 500 other sessions, a found, an ordered and a delivered row each, one a minute back from now."""


def _order(ops: Ops, session: str, task: str, now: Any) -> str:
    """A new case of `session` the hub ordered a continuation for, reported by the scene's device, appended outside any
    timer; its ID."""
    case = str(uuid7())
    found = (1, "question", now - timedelta(seconds=30), next(TURNS), None, str(ops.device.id))
    for event, extra in (("found", found), ("ordered", (None, None, None, None, 1, None))):
        ops.desk.execute(
            "INSERT INTO hub.early_stop_event (id, case_id, org_id, wg_id, task_id, session_id, event, rule, cause,"
            " turn_at, turn_seq, answers, device_id, at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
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


def _plans(ops: Ops, session: str, now: Any) -> dict[str, list[float]]:
    """The reads of the bound on the measured session: each plan names its index, and each read is timed."""
    durations: dict[str, list[float]] = {"ordered": [], "progress": [], "running": []}
    running = (session, now - timedelta(days=1), list(store.OPEN_STATES), sorted(HUMAN_TYPES))
    reads = {
        "ordered": (store._ORDERED, (session, now - timedelta(days=1)), "early_stop_event_session"),
        "progress": (store._PROGRESS, (session, now - timedelta(days=4), list(store.REFUSED)), "operation_session"),
        "running": (store._RUNNING, running, "operation_session"),
    }
    with transaction(ops.hub.pool) as connection:
        for name, (statement, params, index) in reads.items():
            plan = "\n".join(row[0] for row in connection.execute("EXPLAIN " + statement, params).fetchall())
            assert index in plan, plan
            for _ in range(WARM + CALLS):
                began = time.perf_counter()
                connection.execute(statement, params).fetchone()
                durations[name].append(time.perf_counter() - began)
    return durations


@pytest.mark.timing
def test_every_route_and_decision_of_the_early_stop_check_stays_below_the_maximum(  # noqa: PLR0915 - one measured scene
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    now = ops.hub.app.state.hub.clock()
    values = {"org": ops.desk.org, "wg": ops.desk.wg, "device": str(ops.scene.other_device.id), "now": now}
    owner.execute(VOLUME, {**values, "rows": OTHER_ROWS})
    owner.execute("ANALYZE hub.early_stop_event")
    sessions: list[tuple[str, str]] = []
    for index in range(LISTED):
        task, session = ops.session()
        if index == 0:  # the measured session: its history and the volume around it, before its newest turn
            _pull(ops, task)
            _mode(ops, task, "coordinator")  # its decisions also read whether a job was handed (`store.handed_job`)
            _seed(ops, owner, task, session, now)
        _turn(ops, session, now - timedelta(minutes=5))
        _order(ops, session, task, now)
        sessions.append((task, session))
    seed_holds_and_controls(
        owner,
        org=str(ops.desk.org),
        wg=str(ops.desk.wg),
        owner=str(ops.desk.scene.writer.id),
        now=now,
        before=now - timedelta(hours=1),  # before every listed session's turn, which began five minutes ago
        prefixes=("s", "t"),
        sessions_count=500,
        measured=[session for _task, session in sessions],
    )
    owner.execute("ANALYZE hub.early_stop_event, hub.urgency_hold, hub.audit")
    client = ops.fleet.client(ops.device)
    listed = [item for item in ok(client.get("/v1/device/notices"))["notices"] if item["kind"] == early_stop.KIND]
    assert len(listed) == LISTED
    task, session = sessions[0]
    current: list[str] = []

    def fresh() -> None:
        current[:] = [_order(ops, session, task, now)]

    def deliver() -> Any:
        body = {"kind": early_stop.KIND, "outcome": "delivered", "session_id": session, "covers": current}
        return ok(client.post(f"/v1/device/notices/{current[0]}", json=body))

    def hold() -> Any:
        body = {"kind": early_stop.KIND, "outcome": "held", "session_id": session, "covers": current}
        return ok(client.post(f"/v1/device/notices/{current[0]}", json=body))

    seq = [ops.outbox.position()]
    turns = [0]
    ended: list[Any] = [now - timedelta(minutes=4)]  # the measured session's turn before the measurement

    last: list[dict[str, Any]] = []

    def push(detail: dict[str, Any]) -> Any:
        """The report with `detail` under a fresh outbox sequence; the item's own status in the answer is `ok`."""
        seq[0] += 1
        item = ops.outbox.audit(seq[0], "session.stopped_early", detail, session_id=session)
        answer = ok(ops.outbox.push(item))
        assert [(result["origin_seq"], result["status"]) for result in answer["results"]] == [(seq[0], "ok")]
        return answer

    def report(at: Any = None) -> Any:
        """The report of the turn that ended at `at` (`_turn`: a minute after it began; by default the newest turn end
        `fresh_turn` seeded), with the runner's number of that turn (#2310)."""
        turns[0] += 1
        last[:] = [{"rule": 1, "cause": "open", "at": format_time(ended[-1] if at is None else at), "turn": turns[0]}]
        return push(last[0])

    def found_cases() -> int:
        count = ops.desk.rows(
            "SELECT count(*) FROM hub.early_stop_event WHERE session_id = %s AND event = 'found'", session
        )
        return int(count[0][0])

    def fresh_turn() -> None:
        """A new turn of the measured session, ended (untimed): the matching `idle` transition the next measured
        report binds to, its own millisecond, among the session's newest transitions (#2310, Review 2 of #2194
        finding 9)."""
        began = now - timedelta(minutes=3) + timedelta(milliseconds=10 * len(ended))
        _turn(ops, session, began)
        ended.append(began + timedelta(minutes=1))

    def report_fresh() -> Any:
        """A report of the newest turn end: it stores a new `found` case on every call (checked outside the timer)."""
        before = found_cases()
        answer = report()
        assert found_cases() == before + 1
        return answer

    def replay() -> Any:
        """The last report again - its detail and turn unchanged, under a fresh outbox sequence (#2335, Review 2 of
        #2310 finding 12) -, whose case the last measured report stored: it binds the same transition and stores
        nothing (checked outside the timer)."""
        before = found_cases()
        answer = push(dict(last[0]))
        assert found_cases() == before
        return answer

    def nothing() -> None:
        return None

    _measure(
        ops,
        monkeypatch,
        {
            "GET notices": (lambda: ok(client.get("/v1/device/notices")), nothing),
            "POST notice delivered": (deliver, fresh),
            "POST notice held": (hold, fresh),
            "POST outbox stopped_early": (report_fresh, fresh_turn),
            "POST outbox stopped_early replay": (replay, nothing),
            "GET early-stop-rule": (lambda: ok(client.get("/v1/device/early-stop-rule")), nothing),
        },
    )
    context = SimpleNamespace(pool=ops.hub.pool, clock=lambda: now, config=ON)
    while jobs.decide_pass(context):  # the routes' cases, untimed
        pass
    timed: dict[str, list[float]] = {"undecided": [], "decide": []}
    for index in range(WARM + CALLS):
        # a new instruction of a person before each early stop (untimed), so every decision reaches the continuation
        began = now + timedelta(minutes=5 * (index + 1))
        _turn(ops, session, began)
        report(began + timedelta(minutes=1))
        decided_at = began + timedelta(minutes=2)
        started = time.perf_counter()
        with transaction(ops.hub.pool) as connection:
            cases, _cursor = store.undecided(connection, now, jobs.DECIDE_LIMIT)  # the report's window
        timed["undecided"].append(time.perf_counter() - started)
        [case] = [found for found in cases if str(found.session_id) == session]
        started = time.perf_counter()
        with transaction(ops.hub.pool) as connection:
            decided = store.decide(connection, case, decided_at)
        timed["decide"].append(time.perf_counter() - started)
        assert decided.event == store.ORDERED, decided  # every step ran, up to the continuation's write
    timed.update(_plans(ops, session, now))
    for name, durations in timed.items():
        measured = durations[WARM:]
        print("ms max/p99/median", name, [round(value, 1) for value in figures(measured)])
        assert not [value for value in measured if value >= BOUND_SECONDS], name
