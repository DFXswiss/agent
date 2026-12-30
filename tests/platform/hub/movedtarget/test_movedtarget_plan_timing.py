"""U-HUB-movedtarget (timing, ADR-1191 sections 2 and 4; ADR-1316 P9b): every parameterised read of the moved-target
check stays below the maximum in every execution, also in a generic plan, at the volume of a hub that has run the check
for a long time.

Review 1 of #1970 at d1cbab4 measured the earlier shape of `notices.moved_target._LISTED` (behind
`GET /v1/device/notices`) under a generic plan with a production-sized `hub.task`: a bitmap scan over every decided row
at 60,000 cases, a parallel sequential scan and a sort at 600,000 (43.9 to 58.6 ms, growing linearly past 100 ms at
about 1.2 million rows of a table that is never pruned, E-66). The merged shape starts from the device's live main
sessions (`session_device_live`) and reads each one's answers in a lateral subquery kept by `OFFSET 0`
(`moved_target_event_session`), whatever the planner estimates.

The scene (`_seed`): `TASKS` tasks with one main session and one working mode each (the coordinator mode on every
second one, which step 1's `store._SESSION` reads by `task_mode_pkey`) on `DEVICES` other devices, a third of them
closed;
`CASES` cases of those sessions in `hub.moved_target_event` (found and ordered, every second one delivered: more than
600,000 rows), half of them within `LIST_WINDOW`; `TRANSITIONS` transitions and `OPERATIONS` operations of the other
sessions; and `LISTED` idle main sessions on the measured device, each with an answer ordered a minute ago.

Each statement of `STATEMENTS` runs `EXECUTIONS` times on a connection with the hub's defaults and `EXECUTIONS` times on
a connection with `plan_cache_mode = force_generic_plan` (a setting of that test connection alone); every execution is
timed from the call to its last row and must stay below `BOUND_MS` - no average, percentile or repetition excuses one.
The generic plan of each statement (`EXPLAIN (GENERIC_PLAN)`) reads none of the seeded tables in a sequential scan, and
names the indexes of `INDEXES`; the inserts of the check (`INSERTS`) are planned the same way and not run.

The job's read of undecided cases (`store._UNDECIDED`) runs on every tick of the job: Review 1 of #1970 at ef2185e
measured it at 60.7 ms in a custom plan, because the scan began at the cursor's first case and filtered every older case
by a second bound `at > since`. Its cursor is now its only bound, so its plan enters `moved_target_event_found` at the
cursor (`UNDECIDED_COND`) and reads one page, the cursor at the start of the window that holds about 43,000 decided
cases. That is proven by its work, not by a time: `EXPLAIN (ANALYZE)` of the custom and of the forced generic plan
(`_one_page`) shows the index scan return exactly `SCAN_PAGE_LIMIT` rows with no filter beside its index condition. Its
time stays under the bound of every statement: the first execution after `quiet`'s checkpoint reads about 1,000 buffers
cold (21 to 30 ms on a 1-core work VM in Review 1 of #1970 at 4b2c88f), the warm ones take 2 to 3 ms.

Every test run (ADR-3753): `test_every_read_of_the_check_reads_by_its_index_in_its_generic_plan` proves the plans, the
page of undecided cases and the answers with the same assertions on the volume `SMALL` - nearly as many cases, few tasks
-, with the planner's normal settings and without a time.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg import sql

from agent_hub.coordinator import turns
from agent_hub.crypto.ids import uuid7
from agent_hub.http import maximum
from agent_hub.movedtarget import outbox, store
from agent_hub.notices import moved_target
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.quiet import quiet

TASKS = 300_000
DEVICES = 50
CASES = 260_000
"""Cases of other sessions: a found and an ordered row each, a delivered row for every second one (650,000 rows)."""
TRANSITIONS, OPERATIONS = 200_000, 200_000
LISTED = 30
FULL = {"tasks": TASKS, "cases": CASES, "transitions": TRANSITIONS, "operations": OPERATIONS, "subagents": 0}
SMALL = {"tasks": 3_000, "cases": 230_000, "transitions": 2_000, "operations": 2_000, "subagents": 1}
"""The volume of the test every run executes, at which PostgreSQL chooses the indexes with its normal settings. A sixth
of the cases are within `store.SCAN_WINDOW`. Below about 210,000 decided cases it expects all of them to fit into a hash
of `work_mem` (4 MB, twice that for a hash) and reads the whole table for `store._UNDECIDED`. The subagents' sessions
make `session_device_open` larger than `session_device_live`, which serves the reads of main sessions alone; without
them the two hold the same rows, and `notices._LISTED` may take either."""
EXECUTIONS = 16
"""Executions per connection: the first five custom, from the sixth prepared on the server, then generic plans."""
BOUND_MS = maximum.DEFAULT_MS
UNDECIDED_COND = "Index Cond: (ROW(at, id) > ROW($1, $2))"
_SEEDED = (
    "hub.task",
    "hub.task_mode",
    "hub.session",
    "hub.moved_target_event",
    "hub.session_transition",
    "hub.operation",
)
_SCANNED = re.compile(r"Seq Scan on (moved_target_event|task|task_mode|session|session_transition|operation)\b")
_SEED = (
    # tasks of the other devices in 30,000 organizations, a third closed (the task number and rank triggers update
    # their organization's counter row per task: in one statement its row versions would pile up per organization)
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, closed_at)"
    " SELECT md5('t' || g)::uuid, md5('org-' || (g %% 30000))::uuid, md5('wg-' || (g %% 30000))::uuid,"
    " md5('owner-' || (g %% 500))::uuid, (ARRAY['idle', 'closed', 'working'])[1 + g %% 3],"
    " %(now)s - make_interval(secs => g), %(now)s, %(now)s,"
    " CASE WHEN g %% 3 = 1 THEN %(now)s END FROM generate_series(1, %(tasks)s) g",
    # one working mode per task, the coordinator mode on every second one, on or off (step 1 reads it, ADR-1417)
    "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at)"
    " SELECT md5('t' || g)::uuid, (ARRAY['coordinator', 'auto_merge'])[1 + g %% 2], 1,"
    " (ARRAY['on', 'off'])[1 + (g / 2) %% 2], %(owner)s, 'web', %(now)s FROM generate_series(1, %(tasks)s) g",
    # one main session per task on one of the other devices
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
    " SELECT md5('s' || g)::uuid, md5('t' || g)::uuid, %(org)s, %(wg)s, %(owner)s,"
    " md5('d' || (g %% %(devices)s))::uuid, 0, (ARRAY['idle', 'stopped', 'suspended', 'working'])[1 + g %% 4],"
    " %(now)s - make_interval(secs => g)"
    " FROM generate_series(1, %(tasks)s) g",
    # `subagents` subagent sessions of each main session, in its state and on its device
    "INSERT INTO hub.session (id, task_id, parent_session_id, org_id, wg_id, owner_id, device_id, depth, state,"
    " created_at) SELECT gen_random_uuid(), s.task_id, s.id, s.org_id, s.wg_id, s.owner_id, s.device_id, 1, s.state,"
    " s.created_at FROM hub.session s CROSS JOIN generate_series(1, %(subagents)s) WHERE s.depth = 0",
    # their cases: found, ordered and every second one delivered, half within the list window
    "INSERT INTO hub.moved_target_event (id, case_id, org_id, wg_id, task_id, session_id, event, rule, turn_at,"
    " turn_seq, answers, heads, device_id, at)"
    " SELECT CASE WHEN e = 'found' THEN md5('c' || c)::uuid ELSE gen_random_uuid() END, md5('c' || c)::uuid,"
    " %(org)s, %(wg)s, md5('t' || (1 + c %% %(tasks)s))::uuid, md5('s' || (1 + c %% %(tasks)s))::uuid, e,"
    " CASE WHEN e = 'found' THEN 1 END, CASE WHEN e = 'found' THEN %(now)s - make_interval(mins => c %% 720) END,"
    " CASE WHEN e = 'found' THEN c END,"
    " CASE WHEN e = 'ordered' THEN 1 END, CASE WHEN e = 'ordered' THEN '[]'::jsonb END,"
    " CASE WHEN e = 'delivered' THEN md5('d' || (c %% %(devices)s))::uuid END,"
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
    " (ARRAY['github.commit', 'human.question', 'test.run', 'task.complete', 'review.verdict'])[1 + g %% 5],"
    " 'succeeded', %(now)s - make_interval(secs => g) FROM generate_series(1, %(operations)s) g",
    # the measured device's idle main sessions, each with its working transition and an answer ordered a minute ago
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
    " SELECT md5('mt' || g)::uuid, %(org)s, %(wg)s, %(owner)s, 'idle', %(now)s, %(now)s, %(now)s"
    " FROM generate_series(0, %(listed)s - 1) g",
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
    " SELECT md5('ms' || g)::uuid, md5('mt' || g)::uuid, %(org)s, %(wg)s, %(owner)s, %(device)s, 0, 'idle',"
    " %(now)s - interval '1 hour' FROM generate_series(0, %(listed)s - 1) g",
    "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at)"
    " SELECT md5('ms' || g)::uuid, 1, 'working', NULL, %(now)s - interval '10 minutes', %(now)s - interval '10 minutes'"
    " FROM generate_series(0, %(listed)s - 1) g",
    "INSERT INTO hub.moved_target_event (id, case_id, org_id, wg_id, task_id, session_id, event, rule, turn_at,"
    " turn_seq, answers, heads, at)"
    " SELECT CASE WHEN e = 'found' THEN md5('mc' || g)::uuid ELSE gen_random_uuid() END, md5('mc' || g)::uuid,"
    " %(org)s, %(wg)s, md5('mt' || g)::uuid, md5('ms' || g)::uuid, e, CASE WHEN e = 'found' THEN 1 END,"
    " CASE WHEN e = 'found' THEN %(now)s - interval '2 minutes' END, CASE WHEN e = 'found' THEN 2 END,"
    " CASE WHEN e = 'ordered' THEN 1 END,"
    " CASE WHEN e = 'ordered' THEN '[]'::jsonb END, %(now)s - interval '1 minute'"
    " FROM generate_series(0, %(listed)s - 1) g CROSS JOIN unnest(ARRAY['found', 'ordered']) e",
)


def _seed(database: HubDatabase, now: datetime, volume: dict[str, int]) -> dict[str, Any]:
    """`_SEED` at `volume` (`FULL`: the module docstring's); the measured IDs."""
    values = {
        "org": str(uuid7()),
        "wg": str(uuid7()),
        "owner": str(uuid7()),
        "device": str(uuid7()),
        "now": now,
        "devices": DEVICES,
        "listed": LISTED,
        **volume,
    }
    with database.admin() as admin:
        for statement in _SEED:
            admin.execute(statement, values)
        events = admin.execute("SELECT count(*) FROM hub.moved_target_event").fetchone()[0]  # type: ignore[index]
        tasks = admin.execute("SELECT count(*) FROM hub.task").fetchone()[0]  # type: ignore[index]
        [(session, task, case)] = admin.execute(
            "SELECT md5('ms0')::uuid, md5('mt0')::uuid, md5('mc0')::uuid"
        ).fetchall()
    assert events >= volume["cases"] * 5 // 2, events  # found and ordered each, every second one delivered
    assert tasks >= volume["tasks"], tasks
    print(f"\nseeded {events} moved_target_event rows, {tasks} tasks")
    return {"device": values["device"], "session": session, "task": task, "case": case}


def _statements(ids: dict[str, Any], now: datetime) -> dict[str, tuple[str, Any]]:
    """Every parameterised read of the check with the parameters of the measured device, session, task and case."""
    session, task, case, device = ids["session"], ids["task"], ids["case"], ids["device"]
    day = now - store.TEST_WINDOW
    return {
        "notices._RUNNER": (moved_target._RUNNER, (moved_target.MOVED_TARGET_RUNNER, device)),
        "notices._LISTED": (
            moved_target._LISTED,
            {"device": device, "since": now - moved_target.LIST_WINDOW, "limit": 100},
        ),
        "notices._NAMES": (moved_target._NAMES, ([str(uuid7())],)),
        "notices._ONE": (moved_target._ONE, (case, session, device)),
        "notices._DELIVERED": (moved_target._DELIVERED, (case,)),
        "outbox._SESSION": (outbox._SESSION, (session,)),
        "store._UNDECIDED": (
            store._UNDECIDED,
            # the cursor at the start of the window, as `store.undecided` moves it there (all ~43,000 cases in reach)
            {"after_at": now - store.SCAN_WINDOW, "after_id": str(UUID(int=0)), "page": store.SCAN_PAGE_LIMIT},
        ),
        "store._SESSION": (store._SESSION, (list(store.UNANSWERED_MODES), turns.MODE, session)),
        "store._TURN_START": (store._TURN_START, (session, 2**30)),
        "store._TURN_END": (store._TURN_END, (session,)),
        "store._TURN_BEFORE": (store._TURN_BEFORE, (session, 2**30)),
        "store._NEWEST_TURN": (store._NEWEST_TURN, (session,)),
        "store._FINISHED": (store._FINISHED, (task, day, list(store.FINISHED))),
        "store._TESTING": (store._TESTING, (task, day, list(store.TEST_OPEN))),
        "store._SUBAGENT": (store._SUBAGENT, (task, list(store.SUBAGENT_WORKING))),
        "store._PULLS": (store._PULLS, (task, list(store.OWN_ROLES))),
        "store._PREVIOUS": (store._PREVIOUS, (session, str(uuid7()))),
    }


INDEXES = {
    "notices._LISTED": ("session_device_live", "moved_target_event_session"),
    "notices._DELIVERED": ("moved_target_event_delivered",),
    "store._UNDECIDED": ("moved_target_event_found",),
    "store._PREVIOUS": ("moved_target_event_session",),
}
"""The indexes the generic plan of a statement on `hub.moved_target_event` and `hub.session` must name."""
INSERTS = {"notices._DELIVER": moved_target._DELIVER, "store._DECISION": store._DECISION}


def _numbered(statement: str) -> str:
    """`statement` with its psycopg placeholders as `$1`, `$2`, ... (a named one keeps its number), for
    `EXPLAIN (GENERIC_PLAN)`."""
    names: dict[str, int] = {}
    count = [0]

    def number(match: re.Match[str]) -> str:
        name = match.group(1)
        if name is None:
            count[0] += 1
            return f"${count[0]}"
        if name not in names:
            count[0] += 1
            names[name] = count[0]
        return f"${names[name]}"

    return re.sub(r"%(?:\((\w+)\))?s", number, statement)


def _plan(connection: psycopg.Connection[Any], statement: str) -> str:
    rows = connection.execute(f"EXPLAIN (GENERIC_PLAN) {_numbered(statement)}").fetchall()
    return "\n".join(row[0] for row in rows)


def _by_index(name: str, plan: str) -> None:
    """`plan` scans no seeded table in sequence and names the indexes of `INDEXES`."""
    assert not _SCANNED.search(plan), f"{name}\n{plan}"
    for index in INDEXES.get(name, ()):
        assert index in plan, f"{name} does not name {index}\n{plan}"


def _plan_by_index(connection: psycopg.Connection[Any], name: str, statement: str) -> str:
    """The generic plan of `statement`, which reads by index (`_by_index`)."""
    plan = _plan(connection, statement)
    _by_index(name, plan)
    return plan


def _timed(connection: psycopg.Connection[Any], statement: str, params: Any) -> tuple[list[float], int]:
    took: list[float] = []
    rows = 0
    for _ in range(EXECUTIONS):
        started = time.perf_counter()
        rows = len(connection.execute(statement, params).fetchall())
        took.append((time.perf_counter() - started) * 1000)
    return took, rows


def _one_page(connection: psycopg.Connection[Any], statement: str, params: dict[str, Any], *, generic: bool) -> None:
    """`EXPLAIN (ANALYZE)` of the read of undecided cases on `connection`: the custom plan for the values, or - with
    `generic` - the statement prepared on the server and executed under `force_generic_plan`, so the plan analysed is
    its generic one (`$1`, `$2` in its index condition). Its scan of `moved_target_event_found` returns exactly
    `SCAN_PAGE_LIMIT` rows, bounded by its index condition alone (no `Filter` beside it, none removed)."""
    explain = "EXPLAIN (ANALYZE, COSTS OFF, TIMING OFF) "
    if generic:
        names = list(dict.fromkeys(re.findall(r"%\((\w+)\)s", statement)))  # in the order `_numbered` numbers them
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
    [start] = [index for index, line in enumerate(lines) if "Index Scan using moved_target_event_found" in line]
    depth = len(lines[start]) - len(lines[start].lstrip())
    node = [lines[start]]
    for line in lines[start + 1 :]:
        if len(line) - len(line.lstrip()) <= depth or line.lstrip().startswith("->"):
            break
        node.append(line)
    assert f"rows={store.SCAN_PAGE_LIMIT} loops=1" in node[0], text
    conditions = [line.strip() for line in node[1:]]
    assert [line for line in conditions if line.startswith("Index Cond:")] != [], text
    assert "(at >" not in "\n".join(conditions), text
    assert [line for line in conditions if "Filter" in line] == [], text


def _answers(
    default: psycopg.Connection[Any],
    forced: psycopg.Connection[Any],
    name: str,
    read: tuple[str, Any],
    *,
    plan: str,
    answered: int,
) -> None:
    """The rows two reads of the check answer, and the work of the read of undecided cases: in the custom and in the
    forced generic plan the index scan is entered at the cursor and returns exactly one page, with no filter beside its
    index condition (`_one_page`)."""
    statement, params = read
    if name == "notices._LISTED":
        assert answered == LISTED, answered
        print(plan)
    if name == "store._UNDECIDED":
        assert UNDECIDED_COND in plan, plan
        assert answered == store.SCAN_PAGE_LIMIT, answered
        _one_page(default, statement, params, generic=False)
        _one_page(forced, statement, params, generic=True)


def _entered(connection: psycopg.Connection[Any], name: str, plan: str) -> None:
    """Every index scan of a seeded table in `plan`, a bitmap's as well, has an index condition on the first column of
    its index: a read whose condition does not fit the index can walk all of it, and its plan names it too."""
    lines = plan.split("\n")
    for line, below in zip(lines, [*lines[1:], ""], strict=True):
        scan = re.search(r"Index (?:Only )?Scan (?:Backward )?(?:using|on) (\w+)", line)
        if scan is None:
            continue
        [(first, table)] = connection.execute(
            "SELECT pg_catalog.pg_get_indexdef(indexrelid, 1, true), indrelid::regclass::text FROM pg_catalog.pg_index"
            " WHERE indexrelid = ('hub.' || %s)::regclass",
            (scan[1],),
        ).fetchall()
        if table in _SEEDED:
            assert re.search(rf"Index Cond: .*\b{first}\b", below), f"{name} walks {scan[1]}\n{plan}"


def test_every_read_of_the_check_reads_by_its_index_in_its_generic_plan(migrated_db: HubDatabase) -> None:
    """With the statistics of `SMALL` and the planner's normal settings, the custom and the generic plan of every read
    scan no seeded table whole, name the indexes of `INDEXES` and enter each index by its first column (`_entered`). A
    read answers the same rows with both."""
    now = datetime.now().astimezone() - timedelta(seconds=1)
    ids = _seed(migrated_db, now, SMALL)
    with migrated_db.admin() as admin:
        admin.execute(f"ANALYZE {', '.join(_SEEDED)}")
    with (
        migrated_db.connect(migrated_db.writer_role, autocommit=True) as default,
        migrated_db.connect(migrated_db.writer_role, autocommit=True) as forced,
    ):
        default.execute("SET plan_cache_mode = force_custom_plan")
        forced.execute("SET plan_cache_mode = force_generic_plan")
        for name, statement in INSERTS.items():
            _plan_by_index(forced, name, statement)
        for name, read in _statements(ids, now).items():
            plan = _plan_by_index(forced, name, read[0])
            _entered(default, name, plan)
            custom = "\n".join(row[0] for row in default.execute(f"EXPLAIN {read[0]}", read[1]).fetchall())
            _by_index(name, custom)
            _entered(default, name, custom)
            rows = default.execute(*read).fetchall()
            assert forced.execute(*read, prepare=True).fetchall() == rows, name
            _answers(default, forced, name, read, plan=plan, answered=len(rows))


@pytest.mark.timing
def test_every_read_of_the_check_stays_within_the_bound_in_its_generic_plan(migrated_db: HubDatabase) -> None:
    now = datetime.now().astimezone() - timedelta(seconds=1)
    ids = _seed(migrated_db, now, FULL)
    quiet(migrated_db, *_SEEDED)
    statements = _statements(ids, now)
    over: list[str] = []
    with (
        migrated_db.connect(migrated_db.writer_role, autocommit=True) as default,
        migrated_db.connect(migrated_db.writer_role, autocommit=True) as forced,
    ):
        forced.execute("SET plan_cache_mode = force_generic_plan")
        for name, statement in INSERTS.items():
            _plan_by_index(forced, name, statement)
        for name, (statement, params) in statements.items():
            plan = _plan_by_index(forced, name, statement)
            by_default, answered = _timed(default, statement, params)
            by_force, forced_answered = _timed(forced, statement, params)
            assert answered == forced_answered, name
            _answers(default, forced, name, (statement, params), plan=plan, answered=answered)
            print(
                f"{name}: ms max default {max(by_default):.1f}, forced generic {max(by_force):.1f}"
                f" (median {sorted(by_force)[EXECUTIONS // 2]:.1f})"
            )
            over += [f"{name} {value:.1f}" for value in by_default + by_force if value >= BOUND_MS]
    assert over == [], f"executions at or over {BOUND_MS} ms: {over}"
