"""U-HUB-movedtarget (timing, ADR-1191; ADR-1316 P9b): every route of the moved-target check answers each call within
the maximum in the hub's process, and so does each decision of the job `movedtarget.decide`, on a real PostgreSQL.

The volume: `OTHER_ROWS` rows of `hub.moved_target_event` of other sessions (found, ordered and delivered cases), and
`LISTED` idle main sessions on the measured device, each with an answer the hub ordered. Around the measured session
(`SEED`): other sessions, their transitions, operations and pull request links, and the measured session's own long
history - its transitions, its task's operations (all older than its newest turn), ended subagents and links it only
read. Each timed decision reaches the answer (step 5 of `store`), so every statement of the decision runs.
Measured around the hub app's whole ASGI stack (`monitorops.test_notices_timing._measure`), `CALLS` calls each after
`WARM` ones:

- `GET /v1/device/notices` listing the `LISTED` answers;
- `POST /v1/device/notices/{id}` `delivered`, each call for a new ordered answer (appended outside the timer: the
  table is append-only, E-66) and `held`;
- `POST /v1/device/outbox` with one `session.target_moved`;
- `GET /v1/device/moved-target-rule`.

Each decision (`store.decide`, one case in its own transaction) is timed on its own connection.

Every test run (ADR-3753): `test_step_4_reads_a_session_s_turn_and_previous_answer_by_their_indexes` proves the plans of
the two reads of step 4 on a hundredth of this volume, without a time.
"""

from __future__ import annotations

import re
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
TURN_SEQ = 2**30
"""The turn end of a case appended by `_order`: after every transition of its session."""
OTHER_ROWS = 60_000
VOLUME = """
INSERT INTO hub.moved_target_event (id, case_id, org_id, wg_id, task_id, session_id, event, rule, turn_at, turn_seq,
  reason, answers, heads, device_id, at)
SELECT c.id, c.case_id, %(org)s, %(wg)s, c.task, c.session, c.event,
  CASE WHEN c.event = 'found' THEN 1 END, CASE WHEN c.event = 'found' THEN c.at END,
  CASE WHEN c.event = 'found' THEN 1 END,
  NULL, CASE WHEN c.event = 'ordered' THEN 1 END, CASE WHEN c.event = 'ordered' THEN '[]'::jsonb END,
  CASE WHEN c.event = 'delivered' THEN %(device)s::uuid END, c.at
FROM (SELECT CASE WHEN g %% 3 = 0 THEN k.case_id ELSE gen_random_uuid() END AS id, k.case_id, k.task, k.session,
  (ARRAY['found', 'ordered', 'delivered'])[1 + g %% 3] AS event, %(now)s - make_interval(mins => g / 3) AS at
  FROM generate_series(0, %(rows)s - 1) g,
  LATERAL (SELECT md5((g / 3)::text)::uuid AS case_id, md5('t' || (g / 3 %% 500)::text)::uuid AS task,
    md5('s' || (g / 3 %% 500)::text)::uuid AS session) k) c
"""
"""Cases of 500 other sessions, a found, an ordered and a delivered row each, one a minute back from now."""
OTHER_SESSIONS, OTHER_TRANSITIONS, OTHER_OPERATIONS, OTHER_LINKS = 100_000, 200_000, 200_000, 100_000
SESSION_HISTORY, TASK_OPERATIONS, TASK_SUBAGENTS, TASK_LINKS = 20_000, 20_000, 2_000, 200
"""The measured session's own history: its transitions, the operations of its task (all older than its newest turn),
the ended subagents of its task and the task's further pull request links (role `read`, not its own work)."""
SEED = (
    # main sessions of other tasks on the other device
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
    " SELECT gen_random_uuid(), md5('t' || g::text)::uuid, %(org)s, %(wg)s, %(owner)s, %(other)s, 0,"
    " (ARRAY['idle', 'stopped', 'working'])[1 + g %% 3], %(now)s - make_interval(mins => g)"
    " FROM generate_series(1, %(sessions)s) g",
    # ended subagents of the measured task
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
    " created_at) SELECT gen_random_uuid(), %(task)s, %(org)s, %(wg)s, %(owner)s, %(device)s, %(session)s, 1,"
    " 'stopped', %(now)s - make_interval(mins => g) FROM generate_series(1, %(subagents)s) g",
    # transitions of other sessions
    "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at)"
    " SELECT md5('s' || (g %% 20000)::text)::uuid, g, (ARRAY['working', 'idle'])[1 + g %% 2], NULL,"
    " %(now)s - make_interval(secs => g), %(now)s - make_interval(secs => g)"
    " FROM generate_series(1, %(transitions)s) g",
    # the measured session's long history before its newest turn: working (a person's or the platform's) and idle
    "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at)"
    " SELECT %(session)s, b.seq + g, (ARRAY['working', 'idle'])[1 + g %% 2],"
    " CASE WHEN g %% 4 = 0 THEN 'platform_prompt' END, %(old)s + make_interval(secs => g),"
    " %(old)s + make_interval(secs => g) FROM generate_series(1, %(history)s) g,"
    " (SELECT COALESCE(max(seq), 0) AS seq FROM hub.session_transition WHERE session_id = %(session)s) b",
    # operations of other tasks
    "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state, created_at)"
    " SELECT gen_random_uuid(), %(org)s, %(wg)s, md5('t' || (g %% 20000)::text)::uuid,"
    " md5('s' || (g %% 20000)::text)::uuid, %(other)s, %(owner)s,"
    " (ARRAY['github.commit', 'human.question', 'test.run', 'task.complete', 'review.verdict'])[1 + g %% 5],"
    " 'succeeded', %(now)s - make_interval(secs => g) FROM generate_series(1, %(operations)s) g",
    # the measured task's own operations, all before its newest turn
    "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state, created_at)"
    " SELECT gen_random_uuid(), %(org)s, %(wg)s, %(task)s, %(session)s, %(device)s, %(owner)s,"
    " (ARRAY['github.commit', 'human.question', 'test.run', 'task.complete', 'review.verdict'])[1 + g %% 5],"
    " (ARRAY['succeeded', 'failed', 'rejected'])[1 + g %% 3], %(old)s + make_interval(secs => g)"
    " FROM generate_series(1, %(task_operations)s) g",
    # the measured task's links it only read
    "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, role, source, operation_id, at)"
    " SELECT gen_random_uuid(), %(org)s, %(repo)s, 500 + g, %(task)s, 'read', 'operation', gen_random_uuid(), %(now)s"
    " FROM generate_series(1, %(task_links)s) g",
)
"""Production-shaped volume around the measured session (`_seed`): what every statement of the decision reads."""
LINKS = (
    "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, role, source, operation_id, at)"
    " SELECT gen_random_uuid(), %(org)s, %(repo)s, 1000 + g, md5('t' || (g %% 20000)::text)::uuid, 'created',"
    " 'operation', gen_random_uuid(), %(now)s FROM generate_series(%(first)s::int, %(last)s::int) g"
)
"""Pull request links of other tasks, `LINK_BATCH` per transaction: develop's trigger of #2094
(`20261222190503_core_pull_responsible_task`) takes one advisory lock per task of a working link, and 20,000 tasks in
one transaction exceed the lock table of PostgreSQL's defaults (`max_locks_per_transaction` 64, "out of shared
memory" in CI, Review 1 of b188234)."""
LINK_BATCH = 2_000
"""Links per committed batch of `LINKS`: at most 2,000 distinct tasks, so 2,000 advisory locks per transaction."""


SMALL_SHARE = 100
"""The part of the volume the test every run executes seeds: one row in this many."""


def _seed(ops: Ops, owner: psycopg.Connection[Any], task: str, session: str, now: Any, *, share: int = 1) -> None:
    """`SEED` for the measured task and session, one row in `share` of it, then fresh statistics of every table the
    decision reads."""
    [(repo,)] = ops.desk.rows("SELECT repo_id::text FROM hub.core_pull_task WHERE task_id = %s LIMIT 1", task)
    values = {
        "org": ops.desk.org,
        "wg": ops.desk.wg,
        "owner": str(ops.desk.scene.writer.id),
        "device": str(ops.device.id),
        "other": str(ops.scene.other_device.id),
        "task": task,
        "session": session,
        "repo": repo,
        "now": now,
        "old": now - timedelta(days=3),
        "sessions": OTHER_SESSIONS // share,
        "subagents": TASK_SUBAGENTS // share,
        "transitions": OTHER_TRANSITIONS // share,
        "history": SESSION_HISTORY // share,
        "operations": OTHER_OPERATIONS // share,
        "task_operations": TASK_OPERATIONS // share,
        "task_links": TASK_LINKS // share,
    }
    for statement in SEED:
        owner.execute(statement, values)
    owner.commit()
    links = OTHER_LINKS // share
    for first in range(1, links + 1, LINK_BATCH):
        owner.execute(LINKS, {**values, "first": first, "last": min(first + LINK_BATCH - 1, links)})
        owner.commit()  # a transaction of its own per batch (`LINK_BATCH`)
    counted = {
        table: owner.execute(f"SELECT count(*) FROM hub.{table}").fetchone()[0]  # type: ignore[index]
        for table in ("session", "session_transition", "operation", "core_pull_task")
    }
    assert counted["session"] >= (OTHER_SESSIONS + TASK_SUBAGENTS) // share, counted
    assert counted["session_transition"] >= (OTHER_TRANSITIONS + SESSION_HISTORY) // share, counted
    assert counted["operation"] >= (OTHER_OPERATIONS + TASK_OPERATIONS) // share, counted
    assert counted["core_pull_task"] >= (OTHER_LINKS + TASK_LINKS) // share, counted
    print("seeded", counted)
    for table in ("session", "session_transition", "operation", "core_pull_task", "moved_target_event"):
        owner.execute(f"ANALYZE hub.{table}")


def _others(ops: Ops, owner: psycopg.Connection[Any], now: Any, rows: int) -> None:
    """`VOLUME` with `rows` rows, then fresh statistics."""
    owner.execute(
        VOLUME,
        {
            "org": ops.desk.org,
            "wg": ops.desk.wg,
            "device": str(ops.scene.other_device.id),
            "now": now,
            "rows": rows,
        },
    )
    owner.execute("ANALYZE hub.moved_target_event")


def _order(ops: Ops, session: str, task: str, now: Any) -> str:
    """A new case of `session` the hub ordered an answer for, appended outside any timer; its ID."""
    case = str(uuid7())
    # bound to a turn end after every transition of the session (`turn_seq`), so it is listed
    found = (1, now - timedelta(seconds=30), TURN_SEQ, None, None)
    for event, extra in (("found", found), ("ordered", (None, None, None, 1, "[]"))):
        ops.desk.execute(
            "INSERT INTO hub.moved_target_event (id, case_id, org_id, wg_id, task_id, session_id, event, rule, turn_at,"
            " turn_seq, answers, heads, at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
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


def _reads_by(connection: psycopg.Connection[Any], statement: str, params: tuple[Any, ...], index: str) -> None:
    """The plan of the read enters `index` by the session: a read that walks all of the index names it too."""
    plan = "\n".join(row[0] for row in connection.execute("EXPLAIN " + statement, params).fetchall())
    assert re.search(rf"\b{index}\b.*\n\s*Index Cond: .*\bsession_id\b", plan), plan


def _turn_before(ops: Ops, session: str) -> list[float]:
    """The durations of step 4's read of the turn right before a turn's start (`store._TURN_BEFORE`), which the timed
    decisions do not reach (their turn is a person's): on the measured session's 20,000 transitions, from its newest
    backwards by the primary key (its plan names `session_transition_pkey`), for a start in the middle of its history
    and one after it (by `seq`, the hub's order)."""
    durations: list[float] = []
    with transaction(ops.hub.pool) as connection:
        _reads_by(connection, store._TURN_BEFORE, (session, TURN_SEQ), "session_transition_pkey")
        for index in range(WARM + CALLS):
            start = SESSION_HISTORY // 2 if index % 2 else TURN_SEQ
            began = time.perf_counter()
            connection.execute(store._TURN_BEFORE, (session, start)).fetchone()
            durations.append(time.perf_counter() - began)
    return durations


def _previous(ops: Ops, session: str) -> list[float]:
    """The durations of step 4's read of the session's previous counted decision (`store._PREVIOUS`: an answer or a
    case past the bound) for the measured session, whose answers the timed decisions above wrote; its plan names the
    partial index `moved_target_event_session`, whose predicate is the statement's."""
    durations: list[float] = []
    with transaction(ops.hub.pool) as connection:
        params = (session, str(uuid7()))
        _reads_by(connection, store._PREVIOUS, params, "moved_target_event_session")
        for _ in range(WARM + CALLS):
            began = time.perf_counter()
            assert connection.execute(store._PREVIOUS, params).fetchone() is not None
            durations.append(time.perf_counter() - began)
    return durations


def test_step_4_reads_a_session_s_turn_and_previous_answer_by_their_indexes(
    ops: Ops, owner: psycopg.Connection[Any]
) -> None:
    """The turn right before a turn's start is read by the primary key of the transitions and the session's previous
    counted decision by its partial index; the one answer the hub ordered for the session is found."""
    now = ops.hub.app.state.hub.clock()
    task, session = ops.session()
    _pull(ops, task)
    _others(ops, owner, now, OTHER_ROWS // SMALL_SHARE)
    _seed(ops, owner, task, session, now, share=SMALL_SHARE)
    _order(ops, session, task, now)
    with transaction(ops.hub.pool) as connection:
        _reads_by(connection, store._TURN_BEFORE, (session, TURN_SEQ), "session_transition_pkey")
        previous = (session, str(uuid7()))
        _reads_by(connection, store._PREVIOUS, previous, "moved_target_event_session")
        found = connection.execute(store._PREVIOUS, previous).fetchone()
        assert found is not None
        assert (found[0], found[2]) == (store.ORDERED, TURN_SEQ), found


@pytest.mark.timing
def test_every_route_and_decision_of_the_moved_target_check_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    now = ops.hub.app.state.hub.clock()
    _runner(ops)
    _others(ops, owner, now, OTHER_ROWS)
    sessions: list[tuple[str, str]] = []
    for index in range(LISTED):
        task, session = ops.session()
        _pull(ops, task)
        if index == 0:  # the measured session: its history and the volume around it, before its newest turn
            _seed(ops, owner, task, session, now)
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
            cases, _cursor = store.undecided(connection, now, jobs.DECIDE_LIMIT)
        timed["undecided"].append(time.perf_counter() - started)
        [case] = [found for found in cases if str(found.session_id) == session]
        started = time.perf_counter()
        with transaction(ops.hub.pool) as connection:
            decided = store.decide(connection, case, now)
        timed["decide"].append(time.perf_counter() - started)
        # every step ran: the session, the legitimate reasons, the pull requests, the bound and the answer's write
        assert decided.event == store.ORDERED, decided
    timed["turn_before"] = _turn_before(ops, session)
    timed["previous"] = _previous(ops, session)
    for name, durations in timed.items():
        measured = durations[WARM:]
        print("ms max/p99/median", name, [round(value, 1) for value in figures(measured)])
        assert not [value for value in measured if value >= BOUND_SECONDS], name
