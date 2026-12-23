"""U-HUB-earlystop (timing, ADR-1191 sections 2 and 4; #2194): every parameterised read of the early-stop check stays
below 100 ms in every execution, also in a generic plan, at the volume of a hub that has run the check for a long time -
the pattern of `tests/platform/hub/movedtarget/test_movedtarget_plan_timing.py`, whose lessons the check's statements
follow (the listing starts from the device's live main sessions and reads each one's continuations in a lateral
subquery kept by `OFFSET 0`; the job's read of undecided cases has its cursor as its only bound).

The scene (`_seed`): `TASKS` tasks with one main session and one working mode each (the coordinator mode on every second
one, the mode `monitor` on every tenth) on `DEVICES` other devices, a third of them closed; `REQUESTED` tasks captured
with `person.request` by those tasks, half of them closed (`store._REQUESTED`); `CASES` cases of those sessions in
`hub.early_stop_event` (found and ordered, every second one delivered: more than 600,000 rows), half of them within
`LIST_WINDOW`; `TRANSITIONS` transitions and `OPERATIONS` operations of the other sessions; and `LISTED` idle main
sessions on the measured device, each with a continuation ordered a minute ago.

Each statement of `_statements` runs `EXECUTIONS` times on a connection with the hub's defaults and `EXECUTIONS` times
on a connection with `plan_cache_mode = force_generic_plan` (a setting of that test connection alone); every execution
is timed from the call to its last row and must stay below `BOUND_MS` - no average, percentile or repetition excuses
one. The generic plan of each statement (`EXPLAIN (GENERIC_PLAN)`) reads none of the seeded tables in a sequential scan
and names the indexes of `INDEXES`; the inserts of the check (`INSERTS`) are planned the same way and not run. The
job's read of undecided cases is proven by its work as well: `EXPLAIN (ANALYZE)` of its custom and its forced generic
plan shows the scan of `early_stop_event_found` return exactly one page with no filter beside its index condition.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg import sql

from agent_hub.coordinator import turns
from agent_hub.crypto.ids import uuid7
from agent_hub.earlystop import outbox, store
from agent_hub.notices import early_stop
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.movedtarget.test_movedtarget_plan_timing import BOUND_MS, EXECUTIONS, _numbered, _plan, _timed
from tests.platform.hub.quiet import quiet

pytestmark = [pytest.mark.timing]
TASKS = 300_000
DEVICES = 50
REQUESTED = 20_000
CASES = 260_000
"""Cases of other sessions: a found and an ordered row each, a delivered row for every second one (650,000 rows)."""
TRANSITIONS, OPERATIONS = 200_000, 200_000
LISTED = 30
UNDECIDED_COND = "Index Cond: (ROW(at, id) > ROW($1, $2))"
_SEEDED = (
    "hub.task",
    "hub.task_mode",
    "hub.session",
    "hub.early_stop_event",
    "hub.session_transition",
    "hub.operation",
)
_SCANNED = re.compile(r"Seq Scan on (early_stop_event|task|task_mode|session|session_transition|operation)\b")
_SEED = (
    # tasks of the other devices in 30,000 organizations, a third closed
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, closed_at)"
    " SELECT md5('t' || g)::uuid, md5('org-' || (g %% 30000))::uuid, md5('wg-' || (g %% 30000))::uuid,"
    " md5('owner-' || (g %% 500))::uuid, (ARRAY['idle', 'closed', 'working'])[1 + g %% 3],"
    " %(now)s - make_interval(secs => g), %(now)s, %(now)s,"
    " CASE WHEN g %% 3 = 1 THEN %(now)s END FROM generate_series(1, %(tasks)s) g",
    # one working mode per task: the coordinator mode on every second one, the monitor on every tenth (step 1)
    "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at)"
    " SELECT md5('t' || g)::uuid, CASE WHEN g %% 10 = 0 THEN 'monitor' WHEN g %% 2 = 0 THEN 'coordinator'"
    " ELSE 'auto_merge' END, 1, (ARRAY['on', 'off'])[1 + (g / 2) %% 2], %(owner)s, 'web', %(now)s"
    " FROM generate_series(1, %(tasks)s) g",
    # one main session per task on one of the other devices
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
    " SELECT md5('s' || g)::uuid, md5('t' || g)::uuid, %(org)s, %(wg)s, %(owner)s,"
    " md5('d' || (g %% %(devices)s))::uuid, 0, (ARRAY['idle', 'stopped', 'suspended', 'working'])[1 + g %% 4],"
    " %(now)s - make_interval(secs => g)"
    " FROM generate_series(1, %(tasks)s) g",
    # their person requests and the tasks they captured, half of them closed (step 3, `store._REQUESTED`)
    "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state, created_at)"
    " SELECT md5('pr' || g)::uuid, %(org)s, %(wg)s, md5('t' || (1 + g %% %(tasks)s))::uuid,"
    " md5('s' || (1 + g %% %(tasks)s))::uuid, md5('d' || (g %% %(devices)s))::uuid, %(owner)s, 'person.request',"
    " 'succeeded', %(now)s - make_interval(secs => g) FROM generate_series(1, %(requested)s) g",
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, closed_at,"
    " request_operation_id)"
    " SELECT md5('rt' || g)::uuid, %(org)s, %(wg)s, %(owner)s, (ARRAY['idle', 'closed'])[1 + g %% 2],"
    " %(now)s - make_interval(secs => g), %(now)s, %(now)s, CASE WHEN g %% 2 = 1 THEN %(now)s END,"
    " md5('pr' || g)::uuid FROM generate_series(1, %(requested)s) g",
    # their cases: found (by the session's device), ordered and every second one delivered, half within the list window
    "INSERT INTO hub.early_stop_event (id, case_id, org_id, wg_id, task_id, session_id, event, rule, cause, turn_at,"
    " turn_seq, answers, device_id, at)"
    " SELECT CASE WHEN e = 'found' THEN md5('c' || c)::uuid ELSE gen_random_uuid() END, md5('c' || c)::uuid,"
    " %(org)s, %(wg)s, md5('t' || (1 + c %% %(tasks)s))::uuid, md5('s' || (1 + c %% %(tasks)s))::uuid, e,"
    " CASE WHEN e = 'found' THEN 1 END, CASE WHEN e = 'found' THEN 'question' END,"
    " CASE WHEN e = 'found' THEN %(now)s - make_interval(mins => c %% 720) END,"
    " CASE WHEN e = 'found' THEN c END, CASE WHEN e = 'ordered' THEN 1 END,"
    " CASE WHEN e IN ('found', 'delivered') THEN md5('d' || ((1 + c %% %(tasks)s) %% %(devices)s))::uuid END,"
    " %(now)s - make_interval(mins => c %% 720)"
    " FROM generate_series(1, %(cases)s) c CROSS JOIN unnest(ARRAY['found', 'ordered', 'delivered']) e"
    " WHERE e <> 'delivered' OR c %% 2 = 0",
    # transitions and operations of the other sessions
    "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at)"
    " SELECT md5('s' || (1 + g %% %(tasks)s))::uuid, g, (ARRAY['working', 'idle'])[1 + g %% 2], NULL,"
    " %(now)s - make_interval(secs => g), %(now)s - make_interval(secs => g)"
    " FROM generate_series(1, %(transitions)s) g",
    "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state, created_at)"
    " SELECT gen_random_uuid(), %(org)s, %(wg)s, md5('t' || (1 + g %% %(tasks)s))::uuid,"
    " md5('s' || (1 + g %% %(tasks)s))::uuid, md5('d' || (g %% %(devices)s))::uuid, %(owner)s,"
    " (ARRAY['github.commit', 'human.question', 'test.run', 'task.complete', 'github.get_checks'])[1 + g %% 5],"
    " (ARRAY['succeeded', 'executing', 'rejected'])[1 + g %% 3], %(now)s - make_interval(secs => g)"
    " FROM generate_series(1, %(operations)s) g",
    # the measured device's idle main sessions, each with its working transition and a continuation a minute ago
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
    " SELECT md5('mt' || g)::uuid, %(org)s, %(wg)s, %(owner)s, 'idle', %(now)s, %(now)s, %(now)s"
    " FROM generate_series(0, %(listed)s - 1) g",
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
    " SELECT md5('ms' || g)::uuid, md5('mt' || g)::uuid, %(org)s, %(wg)s, %(owner)s, %(device)s, 0, 'idle',"
    " %(now)s - interval '1 hour' FROM generate_series(0, %(listed)s - 1) g",
    "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at)"
    " SELECT md5('ms' || g)::uuid, 1, 'working', NULL, %(now)s - interval '10 minutes', %(now)s - interval '10 minutes'"
    " FROM generate_series(0, %(listed)s - 1) g",
    "INSERT INTO hub.early_stop_event (id, case_id, org_id, wg_id, task_id, session_id, event, rule, cause, turn_at,"
    " turn_seq, answers, device_id, at)"
    " SELECT CASE WHEN e = 'found' THEN md5('mc' || g)::uuid ELSE gen_random_uuid() END, md5('mc' || g)::uuid,"
    " %(org)s, %(wg)s, md5('mt' || g)::uuid, md5('ms' || g)::uuid, e, CASE WHEN e = 'found' THEN 1 END,"
    " CASE WHEN e = 'found' THEN 'open' END, CASE WHEN e = 'found' THEN %(now)s - interval '2 minutes' END,"
    " CASE WHEN e = 'found' THEN 2 END, CASE WHEN e = 'ordered' THEN 1 END,"
    " CASE WHEN e = 'found' THEN %(device)s::uuid END, %(now)s - interval '1 minute'"
    " FROM generate_series(0, %(listed)s - 1) g CROSS JOIN unnest(ARRAY['found', 'ordered']) e",
)


def _seed(database: HubDatabase, now: datetime) -> dict[str, Any]:
    """`_SEED` at the volume of the module docstring, then a quiet database; the measured IDs."""
    values = {
        "org": str(uuid7()),
        "wg": str(uuid7()),
        "owner": str(uuid7()),
        "device": str(uuid7()),
        "now": now,
        "tasks": TASKS,
        "devices": DEVICES,
        "requested": REQUESTED,
        "cases": CASES,
        "transitions": TRANSITIONS,
        "operations": OPERATIONS,
        "listed": LISTED,
    }
    with database.admin() as admin:
        for statement in _SEED:
            admin.execute(statement, values)
        events = admin.execute("SELECT count(*) FROM hub.early_stop_event").fetchone()[0]  # type: ignore[index]
        tasks = admin.execute("SELECT count(*) FROM hub.task").fetchone()[0]  # type: ignore[index]
        [(session, task, case, asking)] = admin.execute(
            "SELECT md5('ms0')::uuid, md5('mt0')::uuid, md5('mc0')::uuid, md5('t3')::uuid"
        ).fetchall()
    assert events >= 600_000, events
    assert tasks >= TASKS + REQUESTED, tasks
    print(f"\nseeded {events} early_stop_event rows, {tasks} tasks")
    quiet(database, *_SEEDED)
    return {"device": values["device"], "session": session, "task": task, "case": case, "asking": asking}


def _statements(ids: dict[str, Any], now: datetime) -> dict[str, tuple[str, Any]]:
    """Every parameterised read of the check with the parameters of the measured device, session, task and case."""
    session, task, case, device = ids["session"], ids["task"], ids["case"], ids["device"]
    return {
        "notices._LISTED": (
            early_stop._LISTED,
            {"device": device, "since": now - early_stop.LIST_WINDOW, "limit": 100},
        ),
        "notices._ONE": (early_stop._ONE, (case, session, device)),
        "notices._DELIVERED": (early_stop._DELIVERED, (case,)),
        "outbox._SESSION": (outbox._SESSION, (session,)),
        "store._UNDECIDED": (
            store._UNDECIDED,
            # the cursor at the start of the window, as `store.undecided` moves it there
            {"after_at": now - store.SCAN_WINDOW, "after_id": str(UUID(int=0)), "page": store.SCAN_PAGE_LIMIT},
        ),
        "store._TURN_END": (store._TURN_END, (session, store.TURN_SCAN_LIMIT, now - timedelta(minutes=2))),
        "store._SESSION": (store._SESSION, (list(store.UNANSWERED_MODES), turns.MODE, store.MONITOR, session)),
        "store._NEWEST_TURN": (store._NEWEST_TURN, (session,)),
        "store._TURN_REASON": (store._TURN_REASON, (session, 1)),
        "store._TURN_START": (store._TURN_START, (session, 2**30)),
        "store._PERSON_AT": (store._PERSON_AT, (session, store.TYPED_TURN, 2**30)),
        "store._RUNNING": (store._RUNNING, (session, now - store.OPEN_WINDOW, list(store.OPEN_STATES))),
        "store._REQUESTED": (store._REQUESTED, (task,)),
        "store._REQUESTED asking": (store._REQUESTED, (ids["asking"],)),
        "store._ORDERED": (store._ORDERED, (session, now - timedelta(days=1))),
        "store._PROGRESS": (store._PROGRESS, (session, now - timedelta(days=1), list(store.REFUSED))),
    }


DEVICE_INDEXES = ("session_device_live", "session_device_occupying")
"""The partial indexes of a device's sessions: the generic plan of `notices._LISTED` enters the sessions by one of them
(at this volume the planner takes `session_device_occupying`, whose rows it rechecks for `idle`)."""
INDEXES = {
    "notices._LISTED": ("early_stop_event_session",),
    "notices._DELIVERED": ("early_stop_event_delivered",),
    "store._UNDECIDED": ("early_stop_event_found",),
    "store._ORDERED": ("early_stop_event_session",),
}
"""The indexes the generic plan of a statement on `hub.early_stop_event` and `hub.session` must name."""
INSERTS = {"notices._DELIVER": early_stop._DELIVER, "store._DECISION": store._DECISION, "store._FOUND": store._FOUND}


def _one_page(connection: psycopg.Connection[Any], statement: str, params: dict[str, Any], *, generic: bool) -> None:
    """`EXPLAIN (ANALYZE)` of the read of undecided cases: the custom plan for the values, or - with `generic` - the
    statement prepared on the server and executed under `force_generic_plan`. Its scan of `early_stop_event_found`
    returns exactly `SCAN_PAGE_LIMIT` rows, bounded by its index condition alone (no `Filter` beside it)."""
    explain = "EXPLAIN (ANALYZE, COSTS OFF, TIMING OFF) "
    if generic:
        names = list(dict.fromkeys(re.findall(r"%\((\w+)\)s", statement)))
        connection.execute("SET plan_cache_mode = force_generic_plan")
        connection.execute(f"PREPARE one_page AS {_numbered(statement)}")
        values = sql.SQL(", ").join(sql.Literal(params[name]) for name in names)
        query = sql.SQL(explain + "EXECUTE one_page ({})").format(values)
        lines = [row[0] for row in connection.execute(query).fetchall()]
        connection.execute("DEALLOCATE one_page")
    else:
        lines = [row[0] for row in connection.execute(explain + statement, params).fetchall()]
    text = "\n".join(lines)
    print(text)
    assert ("$1" in text) == generic, text
    [start] = [index for index, line in enumerate(lines) if "Index Scan using early_stop_event_found" in line]
    depth = len(lines[start]) - len(lines[start].lstrip())
    node = [lines[start]]
    for line in lines[start + 1 :]:
        if len(line) - len(line.lstrip()) <= depth or line.lstrip().startswith("->"):
            break
        node.append(line)
    assert f"rows={store.SCAN_PAGE_LIMIT} loops=1" in node[0], text
    conditions = [line.strip() for line in node[1:]]
    assert [line for line in conditions if line.startswith("Index Cond:")] != [], text
    assert [line for line in conditions if "Filter" in line] == [], text


def test_every_read_of_the_check_stays_within_the_bound_in_its_generic_plan(migrated_db: HubDatabase) -> None:
    now = datetime.now().astimezone() - timedelta(seconds=1)
    ids = _seed(migrated_db, now)
    statements = _statements(ids, now)
    over: list[str] = []
    with (
        migrated_db.connect(migrated_db.writer_role, autocommit=True) as default,
        migrated_db.connect(migrated_db.writer_role, autocommit=True) as forced,
    ):
        forced.execute("SET plan_cache_mode = force_generic_plan")
        for name, statement in INSERTS.items():
            plan = _plan(forced, statement)
            assert not _SCANNED.search(plan), f"{name}\n{plan}"
        for name, (statement, params) in statements.items():
            plan = _plan(forced, statement)
            assert not _SCANNED.search(plan), f"{name}\n{plan}"
            for index in INDEXES.get(name, ()):
                assert index in plan, f"{name} does not name {index}\n{plan}"
            by_default, answered = _timed(default, statement, params)
            by_force, forced_answered = _timed(forced, statement, params)
            assert answered == forced_answered, name
            if name == "notices._LISTED":
                assert answered == LISTED, answered
                assert any(index in plan for index in DEVICE_INDEXES), plan
            if name == "store._REQUESTED asking":
                assert answered == 1, answered  # md5('t3') asked `md5('pr2')`, which captured the open md5('rt2')
            if name == "store._UNDECIDED":
                assert UNDECIDED_COND in plan, plan
                assert answered == store.SCAN_PAGE_LIMIT, answered
                _one_page(default, statement, params, generic=False)
                _one_page(forced, statement, params, generic=True)
            print(
                f"{name}: ms max default {max(by_default):.1f}, forced generic {max(by_force):.1f}"
                f" (median {sorted(by_force)[EXECUTIONS // 2]:.1f})"
            )
            over += [f"{name} {value:.1f}" for value in by_default + by_force if value >= BOUND_MS]
    assert over == [], f"executions at or over {BOUND_MS} ms: {over}"
