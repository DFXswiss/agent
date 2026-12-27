"""U-HUB-sessions: the routing's reads of hub.audit and hub.session_transition through the indexes of migration
`20261214164819_routing_indexes` (its index of the rows `pr.outcome` built again as `audit_link_outcome` by migration
`20261215201500_audit_link_outcome`).

On 2026-12-14 the statement of `main_sessions` read every audit row of every main session it routed (through
`audit_session`, then the table) to find the few refusals, and every transition of each session from the table: with
millions of audit rows a request of a device's state took seconds and eight of them held the hub's whole pool. The
checks around the routing had the same shape: whether a person stopped or interrupted a session (`session.control`),
whether a move was audited (`task.moved`), whether the queue rule asked for a release or flagged a turn
(`task.queue_wait`), whether a pull request outcome was recorded (`pr.outcome`), who stored the device of a task
(`task.placement`), and the interrupts the device state names (`session.control`). These tests hold, on tables with
many audit rows and many turns per session spread over the table as in production, that every such read is an index
probe - asserted on the plan and its buffers, not on a clock -, that without the indexes the same statements read the
sessions' rows, and that the migration builds the indexes concurrently, valid, harmless to run again and rebuilt after
an interrupted build.
"""

from __future__ import annotations

import re
import shutil
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg import sql

from agent_hub.capacity import marks, stuck
from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from agent_hub.scheduler import load
from agent_hub.sessions import controls, failover, prompts
from agent_hub.tasks import completion
from tests.platform.hub.conftest import HubDatabase

STEM = "20261214164819_routing_indexes"
RENAMED = "20261215201500_audit_link_outcome"
"""The migration that builds the index of the rows `pr.outcome` again under a name of no pull request (KOR-33,
`tests/platform/hub/test_schema.py`) and drops the one `STEM` built."""
OLD_NAME, NEW_NAME = "audit_pr_outcome", "audit_link_outcome"
BUILT = (
    "audit_session_action",
    OLD_NAME,
    "audit_task_action",
    "session_transition_working",
    "session_transition_first",
)
"""The indexes `STEM` builds, in its order."""
DEFINITIONS = {
    "audit_session_action": "CREATE INDEX audit_session_action ON hub.audit USING btree (session_id, action, at)"
    " WHERE (action = ANY (ARRAY['session.prompt_refused'::text, 'session.control'::text, 'task.moved'::text,"
    " 'task.queue_wait'::text]))",
    NEW_NAME: f"CREATE INDEX {NEW_NAME} ON hub.audit USING btree (task_id, target_id)"
    " WHERE (action = 'pr.outcome'::text)",
    "audit_task_action": "CREATE INDEX audit_task_action ON hub.audit USING btree (task_id, action, seq)"
    " WHERE (action = ANY (ARRAY['task.placement'::text, 'task.queue_wait'::text]))",
    "session_transition_working": "CREATE INDEX session_transition_working ON hub.session_transition USING btree"
    " (session_id, received_at) INCLUDE (reason) WHERE (state = 'working'::text)",
    "session_transition_first": "CREATE INDEX session_transition_first ON hub.session_transition USING btree"
    " (session_id) INCLUDE (reason) WHERE (seq = 1)",
}
TASKS = 40
MAINS = 4
"""Main sessions per task: 160 in the batch of all tasks."""
TURNS = 60
"""Turns per main session: a `working` and an `idle` transition each, after six of the start."""
ROWS = 160_000
"""Audit rows: three of four name one of the main sessions (about 750 each), spread over the table in time order."""
REFUSAL_EVERY = 2_000
"""One row in this many is a refusal (about 60)."""
BUFFERS_PER_SESSION = 4
"""What one session costs in one table through its index at most: a probe of a small index (and the heap page of a
row whose detail is read). Without the indexes the statement reads the session's rows: about 750 audit buffers and
over 100 transition buffers per session."""
TAIL_TURNS = 5
"""Turns per main session written after the last vacuum, with one refusal each session: rows on pages the visibility
map does not mark all-visible, as production has them between two insert vacuums (migration
`20261214231626_insert_vacuum_routing_tables`); 1,600 transitions and 160 audit rows, below its threshold."""
INSERT_THRESHOLD = 10_000
"""`autovacuum_vacuum_insert_threshold` of hub.audit and hub.session_transition: at most this many rows (plus what
arrives during the autovacuum naptime) lie on pages not all-visible, which bounds the heap fetches of a read."""
TAIL_FROM: dict[str, int] = {}
"""Per test database: the transaction ID before the tail; a page that holds a row of a later transaction is not
all-visible, and a row on it may need a heap fetch."""

ORG, WG, OWNER, DEVICE = (f"0194c000-0000-7000-8000-00000000000{n}" for n in range(1, 5))
OTHER_DEVICE = "0194c000-0000-7000-8000-000000000005"


def task_id(index: int) -> str:
    return f"0194a000-0000-7000-8000-{index:012x}"


def session_id(task: int, main: int) -> str:
    return f"0194b000-0000-7000-8000-{task * 100 + main:012x}"


def _indexes(db: HubDatabase) -> dict[str, tuple[bool, str, int]]:
    """The indexes of `DEFINITIONS` and `OLD_NAME`, which `RENAMED` drops, as far as they exist."""
    with db.admin() as admin:
        rows = admin.execute(
            "SELECT c.relname, i.indisvalid, pg_get_indexdef(i.indexrelid), c.oid FROM pg_index i"
            " JOIN pg_class c ON c.oid = i.indexrelid JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE n.nspname = 'hub' AND c.relname = ANY(%s)",
            ([*DEFINITIONS, OLD_NAME],),
        ).fetchall()
    return {str(row[0]): (bool(row[1]), str(row[2]), int(row[3])) for row in rows}


# --- the migration ---------------------------------------------------------------------------------------------------


def test_the_migration_runs_outside_a_transaction_and_builds_valid_indexes(hub_db: HubDatabase) -> None:
    migration = next(item for item in load_migrations() if item.stem == STEM)
    assert migrate.outside_transaction(migration)
    parts = [part.text.split(" ON ")[0].splitlines()[-1] for part in migrate.statements(migration)]
    assert parts == [
        line
        for name in BUILT
        for line in (f"DROP INDEX CONCURRENTLY IF EXISTS hub.{name};", f"CREATE INDEX CONCURRENTLY {name}")
    ]
    count = len(load_migrations())
    assert run_migrate(hub_db.migrate_env()) == (f"applied {count}", 0)
    built = _indexes(hub_db)
    assert {name: found[:2] for name, found in built.items()} == {
        name: (True, definition) for name, definition in DEFINITIONS.items()
    }
    # again: nothing pending, the same indexes
    assert run_migrate(hub_db.migrate_env()) == (f"unchanged {count}", 0)
    assert _indexes(hub_db) == built


def test_an_interrupted_build_is_built_again(hub_db: HubDatabase, tmp_path: Path) -> None:
    """A transaction that writes hub.audit holds the build past the lock timeout: the build stops with an invalid index
    and the version unrecorded (`failed lock`); the next run drops that index and builds every one again. `RENAMED`
    requires `STEM`, so it is left out of the database before as well."""
    source = Path(migrate.__file__).with_name("migrations")
    before = tmp_path / "before"
    before.mkdir()
    for path in source.glob("*.sql"):
        if path.stem not in (STEM, RENAMED):
            shutil.copy(path, before / path.name)
    count = len(load_migrations())
    assert run_migrate(hub_db.migrate_env(), directory=before) == (f"applied {count - 2}", 0)
    with hub_db.admin(autocommit=False) as writer:
        writer.execute("LOCK TABLE hub.audit IN ROW EXCLUSIVE MODE")
        assert run_migrate(hub_db.migrate_env(), lock_timeout_ms=300) == ("failed lock", 1)
        left = _indexes(hub_db)
        writer.rollback()
    assert {name: found[:2] for name, found in left.items()} == {
        "audit_session_action": (False, DEFINITIONS["audit_session_action"])
    }
    with hub_db.admin() as admin:
        recorded = admin.execute("SELECT count(*) FROM hub.schema_version WHERE name = 'routing_indexes'")
        assert recorded.fetchone() == (0,)
    assert run_migrate(hub_db.migrate_env()) == (f"applied {count}", 0)
    rebuilt = _indexes(hub_db)
    assert {name: found[:2] for name, found in rebuilt.items()} == {
        name: (True, definition) for name, definition in DEFINITIONS.items()
    }
    assert rebuilt["audit_session_action"][2] != left["audit_session_action"][2]


def test_the_outcome_index_is_built_again_under_a_name_of_no_pull_request(hub_db: HubDatabase, tmp_path: Path) -> None:
    """A hub that applied `STEM` holds `OLD_NAME`; `RENAMED` builds the same index as `NEW_NAME`, valid, outside a
    transaction, and then drops `OLD_NAME`; a second run changes nothing."""
    migration = next(item for item in load_migrations() if item.stem == RENAMED)
    assert migrate.outside_transaction(migration)
    assert list(migration.requires) == [STEM]
    parts = [part.text.split(" ON ")[0].splitlines()[-1] for part in migrate.statements(migration)]
    assert parts == [
        f"DROP INDEX CONCURRENTLY IF EXISTS hub.{NEW_NAME};",
        f"CREATE INDEX CONCURRENTLY {NEW_NAME}",
        f"DROP INDEX CONCURRENTLY IF EXISTS hub.{OLD_NAME};",
    ]
    source = Path(migrate.__file__).with_name("migrations")
    before = tmp_path / "before"
    before.mkdir()
    for path in source.glob("*.sql"):
        if path.stem != RENAMED:
            shutil.copy(path, before / path.name)
    count = len(load_migrations())
    assert run_migrate(hub_db.migrate_env(), directory=before) == (f"applied {count - 1}", 0)
    old = {name: found[:2] for name, found in _indexes(hub_db).items() if name in (OLD_NAME, NEW_NAME)}
    assert old == {OLD_NAME: (True, DEFINITIONS[NEW_NAME].replace(NEW_NAME, OLD_NAME))}
    assert run_migrate(hub_db.migrate_env()) == (f"applied {count}", 0)
    built = _indexes(hub_db)
    assert {name: found[:2] for name, found in built.items()} == {
        name: (True, definition) for name, definition in DEFINITIONS.items()
    }
    assert run_migrate(hub_db.migrate_env()) == (f"unchanged {count}", 0)
    assert _indexes(hub_db) == built


# --- the statements at volume ----------------------------------------------------------------------------------------


@pytest.fixture
def volume(migrated_db: HubDatabase) -> HubDatabase:
    """`TASKS` tasks with `MAINS` main sessions each and `TURNS` turns per session, and `ROWS` audit rows in time
    order whose session is drawn at random, so each session's rows lie all over the table; a few rows of the other
    actions. The probed session (`session_id(1, 1)`) has interrupts but no stop, a move to another device, a queue
    wait before its open release request and an open `move_after_turn` of its task: every check reads its rows."""
    with migrated_db.admin() as admin:
        admin.execute("SET session_replication_role = replica")  # rows the statements read, without their parents
        # the rank as the trigger `task_rank_assign` would give it, which does not fire with replica role
        admin.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number,"
            " status_at, move_after_turn, rank) SELECT ('0194a000-0000-7000-8000-' || lpad(to_hex(t), 12, '0'))::uuid,"
            " %s, %s, %s, 'working', now(), now(), now(), 100000 + t, now(), now(), hub.rank_head(t)"
            " FROM generate_series(1, %s) t",
            (ORG, WG, OWNER, TASKS),
        )
        admin.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at, device_id,"
            " release_requested_at, release_cut, release_need_mib)"
            " SELECT ('0194b000-0000-7000-8000-' || lpad(to_hex(t * 100 + m), 12, '0'))::uuid,"
            " ('0194a000-0000-7000-8000-' || lpad(to_hex(t), 12, '0'))::uuid, %s, %s, %s, 0,"
            " CASE WHEN m = %s THEN 'idle' ELSE 'stopped' END, '2026-09-01'::timestamptz + m * interval '1 day', %s,"
            " now() - interval '1 hour', false, 0 FROM generate_series(1, %s) t, generate_series(1, %s) m",
            (ORG, WG, OWNER, MAINS, DEVICE, TASKS, MAINS),
        )
        admin.execute(
            "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)"
            " SELECT s.id, q, CASE WHEN q <= 6 THEN (ARRAY['requested', 'vm_assigning', 'vm_ready', 'sandbox_ready',"
            " 'agent_starting', 'prompt_delivering'])[q] WHEN q %% 2 = 1 THEN 'working' ELSE 'idle' END,"
            " s.created_at + q * interval '5 minutes', s.created_at + q * interval '5 minutes'"
            " FROM hub.session s, generate_series(1, 6 + 2 * %s) q ORDER BY 5",
            (TURNS,),
        )
        admin.execute(
            "CREATE TEMPORARY TABLE pick AS SELECT row_number() OVER (ORDER BY id) - 1 AS no, id, task_id"
            " FROM hub.session"
        )
        admin.execute("CREATE UNIQUE INDEX ON pick (no)")
        last = admin.execute("SELECT COALESCE(max(seq), 0) FROM hub.audit").fetchone()
        assert last is not None
        admin.execute(
            "INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, task_id, session_id, detail,"
            " prev_hash, hash)"
            " SELECT g, date_trunc('milliseconds', now() - interval '2 days' + g * interval '1 second'), 'device',"
            " CASE WHEN p.id IS NOT NULL AND g %% %s = 1 THEN 'session.prompt_refused' ELSE 'session.usage' END,"
            " 'ok', %s, p.task_id, p.id, jsonb_build_object('pad', repeat(md5(g::text), 6)),"
            " CASE WHEN g > 1 THEN md5((g - 1)::text) || md5((-(g - 1))::text) END, md5(g::text) || md5((-g)::text)"
            " FROM generate_series(%s::bigint + 2, %s::bigint + 1 + %s) g"
            " CROSS JOIN LATERAL (SELECT CASE WHEN g %% 4 <> 0 THEN floor(random() * %s)::bigint END AS no) r"
            " LEFT JOIN pick p ON p.no = r.no",
            (REFUSAL_EVERY, ORG, last[0], last[0], ROWS, TASKS * MAINS),
        )
        # the probed task's placement, older than every other audit row of the task
        admin.execute(
            "INSERT INTO hub.audit (seq, at, actor_id, actor_kind, action, result, org_id, task_id, detail, prev_hash,"
            " hash) VALUES (%s, date_trunc('milliseconds', now() - interval '3 days'), %s, 'user', 'task.placement',"
            " 'ok', %s, %s, '{}', CASE WHEN %s > 1 THEN md5((%s - 1)::text) || md5((-(%s - 1))::text) END,"
            " md5(%s::text) || md5((-%s)::text))",
            (last[0] + 1, OWNER, ORG, task_id(1), *[last[0] + 1] * 5),
        )
        probed, task = session_id(1, 1), task_id(1)
        marks_rows = [
            ("session.control", probed, task, '{"action": "interrupt"}', None),
            ("session.control", session_id(2, 1), task_id(2), '{"action": "stop"}', None),
            ("task.moved", probed, task, f'{{"to_device": "{OTHER_DEVICE}"}}', None),
            ("task.queue_wait", probed, task, '{"outcome": "moving"}', None),
            ("pr.outcome", None, task, '{"epoch": 1, "outcome": "merged"}', "pr-1"),
        ]
        for offset, (action, session, owner_task, detail, target) in enumerate(marks_rows, start=1):
            seq = last[0] + 1 + ROWS + offset
            admin.execute(
                "INSERT INTO hub.audit (seq, at, actor_kind, action, result, task_id, session_id, target_kind,"
                " target_id, detail, prev_hash, hash)"
                " VALUES (%s, date_trunc('milliseconds', now() - interval '2 hours'), 'hub', %s, 'ok', %s, %s, %s, %s,"
                " %s::jsonb, md5((%s - 1)::text) || md5((-(%s - 1))::text), md5(%s::text) || md5((-%s)::text))",
                (seq, action, owner_task, session, None if target is None else "pr_link", target, detail, *[seq] * 4),
            )
        for table in ("hub.audit", "hub.session", "hub.session_transition"):
            _vacuum(admin, table)
        before = admin.execute("SELECT txid_current() % 4294967296").fetchone()
        assert before is not None
        TAIL_FROM[migrated_db.name] = int(before[0])
        # the tail after the last vacuum: `TAIL_TURNS` more turns of every main session and one refusal each, in the
        # order received, on pages the visibility map does not mark all-visible
        admin.execute(
            "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)"
            " SELECT s.id, q, CASE WHEN q %% 2 = 1 THEN 'working' ELSE 'idle' END,"
            " s.created_at + q * interval '5 minutes', s.created_at + q * interval '5 minutes'"
            " FROM hub.session s, generate_series(7 + 2 * %s, 6 + 2 * %s) q ORDER BY 5",
            (TURNS, TURNS + TAIL_TURNS),
        )
        admin.execute(
            "INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, task_id, session_id, detail,"
            " prev_hash, hash)"
            " SELECT m.top + n, date_trunc('milliseconds', now() - interval '90 minutes'), 'device',"
            " 'session.prompt_refused', 'ok', %s, s.task_id, s.id, '{}'::jsonb,"
            " md5((m.top + n - 1)::text) || md5((-(m.top + n - 1))::text),"
            " md5((m.top + n)::text) || md5((-(m.top + n))::text)"
            " FROM (SELECT id, task_id, row_number() OVER (ORDER BY id) AS n FROM hub.session) s,"
            " (SELECT max(seq) AS top FROM hub.audit) m",
            (ORG,),
        )
        for table in ("hub.audit", "hub.session", "hub.session_transition"):
            admin.execute(f"ANALYZE {table}")
    return migrated_db


def _tail_bound(connection: psycopg.Connection[Any], db: HubDatabase, sessions: list[str]) -> tuple[int, int]:
    """How many rows the routing of `sessions` may fetch from the tables at most: its rows (refusals; `working`
    transitions and first transitions) on the pages that took a row after the last vacuum - the new pages and the
    older ones whose free space the tail filled, which the insert cleared from the visibility map."""
    since = TAIL_FROM[db.name]
    ids = [UUID(session) for session in sessions]
    page = "(ctid::text::point)[0]"
    row = connection.execute(
        f"SELECT (SELECT count(*) FROM hub.audit WHERE session_id = ANY(%s) AND action = 'session.prompt_refused'"
        f" AND {page} IN (SELECT {page} FROM hub.audit WHERE xmin::text::bigint > %s)),"
        " (SELECT count(*) FROM hub.session_transition WHERE session_id = ANY(%s) AND (state = 'working' OR seq = 1)"
        f" AND {page} IN (SELECT {page} FROM hub.session_transition WHERE xmin::text::bigint > %s))",
        (ids, since, ids, since),
    ).fetchone()
    assert row is not None
    return int(row[0]), int(row[1])


def _heap_fetches(plan: dict[str, Any], table: str) -> int:
    """The rows the plan's index-only scans of a table fetched from the table (pages not all-visible)."""
    return sum(int(node.get("Heap Fetches", 0)) for node in _nodes(plan) if node.get("Relation Name") == table)


def _vacuum(admin: psycopg.Connection[Any], table: str) -> None:
    """`VACUUM ANALYZE` of a table until every page is all-visible, as an insert vacuum leaves the rows before the tail:
    a transaction of another test on the same server that began before the rows were written keeps a vacuum from
    marking their pages (seen with parallel test workers). The tail written after it stays unvacuumed (`volume`)."""
    for _attempt in range(100):
        admin.execute(f"VACUUM ANALYZE {table}")
        pages = admin.execute(
            "SELECT relpages, relallvisible FROM pg_class WHERE oid = %s::regclass", (table,)
        ).fetchone()
        if pages is not None and pages[0] == pages[1]:
            return
        time.sleep(0.1)
    pytest.fail(f"{table} did not become all-visible")


MODES = ["force_custom_plan", "force_generic_plan"]
"""How the database plans a prepared statement: for its values (custom), or once for every value (generic) - which a
prepared statement may get, so a partial index chosen only for a known value would not hold."""


def _plan(
    connection: psycopg.Connection[Any], statement: str, params: tuple[Any, ...], mode: str = MODES[0]
) -> dict[str, Any]:
    """The executed plan of a statement with its buffers, prepared with `$n` parameters and run in the plan mode."""
    numbered = iter(range(1, len(params) + 1))
    prepared = re.sub("%s", lambda _match: f"${next(numbered)}", statement)
    connection.execute(sql.SQL("SET plan_cache_mode = {}").format(sql.Identifier(mode)))
    connection.execute(sql.SQL("PREPARE probe AS ") + sql.SQL(prepared))
    values = sql.SQL(", ").join(sql.Literal(value) for value in params)
    query = sql.SQL("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) EXECUTE probe ({})").format(values)
    row = connection.execute(query).fetchone()
    connection.execute("DEALLOCATE probe")
    assert row is not None
    return dict(row[0][0]["Plan"])


def _nodes(plan: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield plan
    for child in plan.get("Plans", []):
        yield from _nodes(child)


def _own_indexes(node: dict[str, Any]) -> set[str]:
    """The indexes a scan reads itself: its own and those of the bitmap index scans below it, not those of a sub-plan
    attached to it (an `InitPlan` or `SubPlan` of its condition)."""
    found = {str(node["Index Name"])} if "Index Name" in node else set()
    for child in node.get("Plans", []):
        if child.get("Parent Relationship") not in ("InitPlan", "SubPlan"):
            found |= _own_indexes(child)
    return found


def _reads(plan: dict[str, Any], table: str) -> tuple[set[tuple[str, str]], int, int]:
    """How the plan reads a table: its scans (node type, index; a bitmap scan's index in its index scans below it,
    none for a scan of the table), the rows they read and dropped again (filter and recheck, over all loops) and the
    buffers they read."""
    scans = [node for node in _nodes(plan) if node.get("Relation Name") == table]
    kinds = {(str(scan["Node Type"]), ",".join(sorted(_own_indexes(scan)))) for scan in scans}
    removed = sum(  # the plan gives rows per loop, buffers for all loops
        (int(scan.get("Rows Removed by Filter", 0)) + int(scan.get("Rows Removed by Index Recheck", 0)))
        * int(scan["Actual Loops"])
        for scan in scans
    )
    buffers = sum(int(scan["Shared Hit Blocks"]) + int(scan["Shared Read Blocks"]) for scan in scans)
    return kinds, removed, buffers


def _refusals(connection: psycopg.Connection[Any]) -> dict[str, int]:
    rows = connection.execute(
        "SELECT session_id, count(*) FROM hub.audit WHERE action = 'session.prompt_refused' GROUP BY 1"
    ).fetchall()
    return {str(row[0]): int(row[1]) for row in rows}


BOTH = "audit_session_action or audit_task_action"
"""The index of a check of `task.queue_wait` rows: both partial indexes hold them, and the planner may take either -
`audit_task_action` for a statement keyed only by the session as a scan of that whole small index when it estimates it
cheaper than a probe of `audit_session_action`; the buffers stay bounded either way."""
WRAP = "SELECT {} FROM hub.session s JOIN hub.task t ON t.id = s.task_id WHERE s.id = %s"
"""The SQL fragments of `agent_hub.capacity.marks` over one session and its task."""


def _checks() -> dict[str, tuple[str, tuple[Any, ...], bool, str | None]]:
    """The checks around the routing over the probed session and its task: statement, parameters, whether the
    session's newest `working` transition is read as well, the index of its audit read (None: it reads no audit)."""
    probed, task = session_id(1, 1), task_id(1)
    action, by_task = "audit_session_action", "audit_task_action"
    day_ago = datetime.now(UTC) - timedelta(days=1)
    return {
        "stopped": (prompts.STOPPED_BY_PERSON_SQL, (probed,), False, action),
        "moved": (prompts.MOVED_ROW_SQL, (probed, task, DEVICE), False, action),
        "held": (failover.HELD_SQL, (probed, probed, probed), True, action),
        "person_stop": (WRAP.format(marks.PERSON_STOP_SQL), (probed,), False, action),
        "queue_mark": (WRAP.format(marks.QUEUE_MARK_SQL), (probed,), False, BOTH),
        "queue_flag": (WRAP.format(marks.QUEUE_FLAG_SQL), (probed,), False, BOTH),
        "queue_flag_current": (WRAP.format(marks.QUEUE_FLAG_CURRENT_SQL), (probed,), True, None),
        "flagged_held": (stuck.FLAGGED_HELD_SQL, (task, probed, stuck.HELD), False, BOTH),
        "busy_cut": (stuck.BUSY_CUT_SQL, (stuck.MOVING, probed), False, BOTH),
        "recorded": (stuck.RECORDED_SQL, (task, stuck.MOVING, day_ago), False, by_task),
        "task_pin": (load.TASK_PIN_SQL, (task,), False, by_task),
    }


@pytest.mark.parametrize("mode", MODES)
def test_the_routing_reads_through_its_indexes_for_one_task_and_a_batch(volume: HubDatabase, mode: str) -> None:
    tasks = [task_id(index) for index in range(1, TASKS + 1)]
    with volume.connect(volume.writer_role) as writer:
        refusals = _refusals(writer)
        assert sum(refusals.values()) >= ROWS // REFUSAL_EVERY // 2
        routing = (list(prompts.UNCOUNTED_TURNS), list(prompts.RETRY_REASONS))
        for asked in ([tasks[0]], tasks):
            plan = _plan(writer, prompts.MAIN_SESSIONS_SQL, (*routing, [UUID(task) for task in asked]), mode)
            sessions = MAINS * len(asked)
            ids = [session_id(index, main) for index in range(1, len(asked) + 1) for main in range(1, MAINS + 1)]
            audit_tail, transitions_tail = _tail_bound(writer, volume, ids)
            # the tail is there, and below the insert threshold that bounds it in production
            assert 0 < transitions_tail + audit_tail <= INSERT_THRESHOLD
            audit, removed, buffers = _reads(plan, "audit")
            assert audit == {("Index Only Scan", "audit_session_action")}, plan
            fetched = _heap_fetches(plan, "audit")
            assert fetched <= audit_tail, (fetched, audit_tail, plan)
            assert (removed, buffers <= BUFFERS_PER_SESSION * sessions + fetched) == (0, True), plan
            transitions, removed, buffers = _reads(plan, "session_transition")
            only = {("Index Only Scan", "session_transition_working"), ("Index Only Scan", "session_transition_first")}
            assert transitions == only, plan
            fetched = _heap_fetches(plan, "session_transition")
            assert 0 < fetched <= transitions_tail, (fetched, transitions_tail, plan)
            assert (removed, buffers <= 2 * BUFFERS_PER_SESSION * sessions + fetched) == (0, True), plan
            # the same steps as before: the counted `working` transitions and the session's refusals
            found = prompts.main_sessions(writer, asked)
            steps = {main.session_id: main.done + len(main.done_at or ()) for mains in found.values() for main in mains}
            assert len(steps) == sessions
            assert steps == {session: TURNS + TAIL_TURNS + refusals.get(session, 0) for session in steps}


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("name", list(_checks()))
def test_the_checks_around_the_routing_read_through_the_index(volume: HubDatabase, name: str, mode: str) -> None:
    statement, params, transitions, index = _checks()[name]
    with volume.connect(volume.writer_role) as writer:
        plan = _plan(writer, statement, params, mode)
        audit, removed, buffers = _reads(plan, "audit")
        # a check of `task.queue_wait` rows may take either partial index (`BOTH`)
        allowed = {"audit_session_action", "audit_task_action"} if index == BOTH else ({index} if index else set())
        found_indexes = {found for _kind, found in audit}
        assert found_indexes <= allowed, plan
        assert bool(found_indexes) == bool(index), plan
        assert removed <= 2, plan
        assert _audit_buffers(plan) <= 2 * BUFFERS_PER_SESSION + _heap_fetches(plan, "audit"), (buffers, plan)
        if transitions:
            kinds, _removed, buffers = _reads(plan, "session_transition")
            assert kinds == {("Index Only Scan", "session_transition_working")}, plan
            # the session's newest `working` lies in the tail after the last vacuum: one row from the table
            fetched = _heap_fetches(plan, "session_transition")
            assert fetched <= 1, plan
            assert buffers <= BUFFERS_PER_SESSION + fetched, plan
        answer = writer.execute(statement, params).fetchone()
    # what each check answers for the probed session: no stop, an interrupt after its newest turn, a move audited to
    # another device only, a queue wait before the release request, the flag set after its newest turn began, no
    # `held` row at the flag's time, the `moving` row without a wait; the `moving` row of its task within a day; its
    # task's placement by the owner, without a stored device
    expected: dict[str, tuple[Any, ...] | None] = {
        "stopped": (False,),
        "moved": (False,),
        "held": (False, True),
        "person_stop": (False,),
        "queue_mark": (False,),
        "queue_flag": (False,),
        "queue_flag_current": (True,),
        "flagged_held": None,
        "busy_cut": (False, None),
        "recorded": (True,),
        "task_pin": (None, None, UUID(OWNER)),
    }
    assert (answer[:2] if name == "busy_cut" and answer is not None else answer) == expected[name]


ASKED = 30
"""The sessions `GET /v1/device/state` asks `pending_interrupts` for: the last main session of the first `ASKED` tasks,
in a new turn (`working`)."""
CONTROLS = 4_000
"""`session.control` rows of the other main sessions (interrupts and stops), which a read of one session never needs."""
RUN = 7 + 2 * (TURNS + TAIL_TURNS)
"""The `seq` of the asked sessions' new `working` transition: their run begins there."""


CASES: dict[int, list[tuple[str, int]]] = {
    0: [],
    1: [("interrupt", -1)],
    2: [("interrupt", 2), ("interrupt", 7), ("interrupt", 4)],
    3: [("stop", 1), ("interrupt", 3)],
    4: [("interrupt", 0)],
}
"""The control rows of an asked session by its task number modulo 5, as (action, minutes after its run began): none,
an interrupt of an earlier turn only, three interrupts of this turn written out of time order (the newest counts), a
stop and an interrupt of this turn, an interrupt at the very start of the turn."""


@pytest.fixture
def interrupted(volume: HubDatabase) -> tuple[list[str], dict[str, datetime]]:
    """The asked sessions in a new turn with the control rows of `CASES`, one more asked session that waits for input
    (`idle`) with an interrupt of its last turn, and `CONTROLS` rows of the other sessions. The asked IDs and what
    `pending_interrupts` answers."""
    asked = [session_id(task, MAINS) for task in range(1, ASKED + 1)]
    waiting = session_id(ASKED + 1, MAINS)
    rows: list[tuple[str, str, str, int]] = []  # session, task, action of the detail, minutes after the run began
    for task in range(1, ASKED + 1):
        rows.extend((session_id(task, MAINS), task_id(task), action, at) for action, at in CASES[task % 5])
    rows.append((waiting, task_id(ASKED + 1), "interrupt", -1))
    with volume.admin() as admin:
        admin.execute("SET session_replication_role = replica")
        admin.execute(
            "UPDATE hub.session SET state = 'working' WHERE id = ANY(%s::uuid[])", ([UUID(item) for item in asked],)
        )
        admin.execute(
            "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)"
            f" SELECT s.id, {RUN}, 'working', s.created_at + {RUN} * interval '5 minutes',"
            f" s.created_at + {RUN} * interval '5 minutes' FROM hub.session s WHERE s.id = ANY(%s::uuid[])",
            ([UUID(item) for item in asked],),
        )
        last = admin.execute("SELECT max(seq) FROM hub.audit").fetchone()
        assert last is not None
        admin.execute(
            "INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, task_id, session_id, detail,"
            " prev_hash, hash)"
            " SELECT %s::bigint + g, date_trunc('milliseconds', now() - interval '1 day' + g * interval '1 second'),"
            " 'user', 'session.control', 'ok', %s, p.task_id, p.id,"
            " jsonb_build_object('action', CASE WHEN g %% 2 = 0 THEN 'interrupt' ELSE 'stop' END),"
            " md5((%s::bigint + g - 1)::text) || md5((-(%s::bigint + g - 1))::text),"
            " md5((%s::bigint + g)::text) || md5((-(%s::bigint + g))::text)"
            " FROM generate_series(1, %s) g JOIN hub.session p ON p.id = ('0194b000-0000-7000-8000-'"
            " || lpad(to_hex((g %% %s + 1) * 100 + g %% %s + 1), 12, '0'))::uuid",
            (last[0], ORG, *[last[0]] * 4, CONTROLS, TASKS, MAINS - 1),
        )
        base = last[0] + CONTROLS
        starts: dict[str, datetime] = {
            str(row[0]): row[1]
            for row in admin.execute(
                "SELECT s.id, s.created_at + %s * interval '5 minutes' FROM hub.session s WHERE s.id = ANY(%s::uuid[])",
                (RUN, [UUID(item) for item in [*asked, waiting]]),
            ).fetchall()
        }
        for number, (session, owner_task, action, minutes) in enumerate(rows, start=1):
            seq = base + number
            admin.execute(
                "INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, task_id, session_id, detail,"
                " prev_hash, hash) VALUES (%s, %s, 'user', 'session.control', 'ok', %s, %s, %s,"
                " jsonb_build_object('action', %s::text),"
                " md5((%s - 1)::text) || md5((-(%s - 1))::text), md5(%s::text) || md5((-%s)::text))",
                (seq, starts[session] + timedelta(minutes=minutes), ORG, owner_task, session, action, *[seq] * 4),
            )
        for table in ("hub.audit", "hub.session", "hub.session_transition"):
            admin.execute(f"ANALYZE {table}")  # no vacuum: the new rows stay on pages not all-visible
    answers: dict[str, datetime] = {}
    for session, _task, action, minutes in rows:
        if session != waiting and action == "interrupt" and minutes >= 0:
            at = starts[session] + timedelta(minutes=minutes)
            answers[session] = max(at, answers.get(session, at))
    return [*asked, waiting], answers


BEFORE_INTERRUPTS = (
    "SELECT s.id, max(a.at) FROM hub.session s JOIN hub.audit a ON a.session_id = s.id"
    " AND a.action = 'session.control' AND a.detail->>'action' = 'interrupt'"
    " WHERE s.id = ANY(%s::uuid[]) AND s.state = ANY(%s)"
    " AND a.at >= (SELECT t.received_at FROM hub.session_transition t"
    " WHERE t.session_id = s.id AND t.seq > COALESCE((SELECT max(o.seq) FROM hub.session_transition o"
    " WHERE o.session_id = s.id AND o.state <> ALL(%s)), 0) ORDER BY t.seq LIMIT 1)"
    " GROUP BY s.id"
)
"""The statement of `pending_interrupts` before this repair: a join of the sessions with hub.audit."""
JOINS = ["chosen", "no nested loop"]
"""The join the planner takes: the one it chooses at this volume, or any other (nested loops disabled), which it
chooses with other statistics - at the reviewer's volume (2 million audit rows, 400 control rows) the generic plan of
`BEFORE_INTERRUPTS` read every `session.control` row and joined them."""


def _audit_buffers(plan: dict[str, Any]) -> int:
    """The buffers of a plan's reads of hub.audit alone: all of the plan's buffers less those of its scans of
    hub.session, hub.task and hub.session_transition (a sub-plan's buffers are counted again in the node that evaluates
    it)."""
    total = int(plan["Shared Hit Blocks"]) + int(plan["Shared Read Blocks"])
    return total - sum(_reads(plan, table)[2] for table in ("session", "task", "session_transition"))


@pytest.mark.parametrize("join", JOINS)
@pytest.mark.parametrize("mode", MODES)
def test_the_interrupts_are_read_per_session_through_the_index(
    interrupted: tuple[list[str], dict[str, datetime]], volume: HubDatabase, mode: str, join: str
) -> None:
    """`controls.INTERRUPTS_SQL` (`GET /v1/device/state`, `session show`): for each asked `working` session one probe
    of `audit_session_action` that reads only that session's control rows, whatever plan and join the planner takes -
    the sub-select per session can only run once per session -, and the probes of its transitions for the start of its
    run; the answer is that of the join before, the newest interrupt of the current run of each `working` session."""
    asked, answers = interrupted
    interruptible = list(controls.INTERRUPTIBLE)
    ids = sorted(asked)
    with volume.connect(volume.writer_role) as writer:
        writer.execute(f"SET enable_nestloop = {'off' if join == JOINS[1] else 'on'}")
        plan = _plan(writer, controls.INTERRUPTS_SQL, (interruptible, ids, interruptible), mode)
        audit, removed, _buffers = _reads(plan, "audit")
        assert {index for _kind, index in audit} == {"audit_session_action"}, plan
        scans = [node for node in _nodes(plan) if node.get("Relation Name") == "audit"]
        assert [int(node["Actual Loops"]) for node in scans] == [ASKED], plan  # one probe per `working` session
        assert removed <= ASKED, plan  # a stop of the session, nothing of other sessions
        assert _audit_buffers(plan) <= BUFFERS_PER_SESSION * ASKED, plan
        assert _reads(plan, "session_transition")[2] <= 2 * BUFFERS_PER_SESSION * ASKED, plan
        found = controls.pending_interrupts(writer, asked)
        before = writer.execute(BEFORE_INTERRUPTS, (ids, interruptible, interruptible)).fetchall()
    assert found == answers
    assert len(found) == ASKED * 3 // 5
    assert found == {str(row[0]): row[1] for row in before}


@pytest.mark.parametrize("mode", MODES)
def test_the_join_before_read_every_control_row(
    interrupted: tuple[list[str], dict[str, datetime]], volume: HubDatabase, mode: str
) -> None:
    """The measure of the test above: the statement before this repair, joined otherwise than by a nested loop, read
    the `session.control` rows of every session of the hub to keep those of the asked sessions."""
    asked, _answers = interrupted
    interruptible = list(controls.INTERRUPTIBLE)
    with volume.connect(volume.writer_role) as writer:
        writer.execute("SET enable_nestloop = off")
        plan = _plan(writer, BEFORE_INTERRUPTS, (sorted(asked), interruptible, interruptible), mode)
    assert _audit_buffers(plan) > CONTROLS // 2, plan


def test_the_outcomes_of_pull_requests_are_read_through_their_index(volume: HubDatabase) -> None:
    """`completion._WATCHED` asks for each watched link whether an outcome was recorded since the watch read it: the
    sub-select reads the task's `pr.outcome` rows of that link through `audit_link_outcome` (the plan; the volume has
    no links, so it is explained, not run)."""
    with volume.connect(volume.writer_role) as writer:
        rows = writer.execute("EXPLAIN (FORMAT JSON) " + completion._WATCHED.format(scope="TRUE")).fetchone()
    assert rows is not None
    audit = [node for node in _nodes(rows[0][0]["Plan"]) if node.get("Relation Name") == "audit"]
    assert [node.get("Index Name") for node in audit] == [NEW_NAME]


def test_without_the_indexes_the_statements_read_every_row_of_the_sessions(volume: HubDatabase) -> None:
    """The measure of the tests above: without the indexes (as before the migration) the same statements read the
    sessions' audit rows through `audit_session` and their transitions through the primary key, hundreds of buffers
    per session, and filter them."""
    tasks = [UUID(task_id(index)) for index in range(1, TASKS + 1)]
    with volume.admin() as admin:
        for name in DEFINITIONS:
            admin.execute(f"DROP INDEX hub.{name}")
        # `audit_session` as it was then (`0001_hub`): since migration `20261226174500_audit_scope_indexes` it carries
        # the action as well, and a read of the refusals takes them from that index alone
        admin.execute("DROP INDEX hub.audit_session")
        admin.execute("CREATE INDEX audit_session ON hub.audit (session_id, seq DESC) WHERE session_id IS NOT NULL")
    with volume.connect(volume.writer_role) as writer:
        writer.execute("SET LOCAL enable_seqscan = off")  # the plan the hub got at production size, on small tables too
        routing = (list(prompts.UNCOUNTED_TURNS), list(prompts.RETRY_REASONS))
        plan = _plan(writer, prompts.MAIN_SESSIONS_SQL, (*routing, tasks))
        audit, removed, buffers = _reads(plan, "audit")
        assert {index for _kind, index in audit} == {"audit_session"}
        assert removed > ROWS // 2
        assert buffers > 50 * BUFFERS_PER_SESSION * MAINS * TASKS
        _kinds, removed, _buffers = _reads(plan, "session_transition")
        assert removed > TURNS * MAINS * TASKS
        for name, (statement, params, _transitions, index) in _checks().items():
            # a check without an audit read walks the session's transitions instead
            table = "audit" if index else "session_transition"
            _kinds, _removed, buffers = _reads(_plan(writer, statement, params), table)
            assert buffers > (50 if index else 10) * BUFFERS_PER_SESSION, (name, buffers)
