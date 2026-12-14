"""U-HUB-sessions: the refusals of the prompt routing through `audit_prompt_refused` (migration
`20261214160731_audit_prompt_refused`, `agent_hub.sessions.prompts.MAIN_SESSIONS_SQL`).

On 2026-12-14 the statement of `main_sessions` read every audit row of every main session it routed (through
`audit_session`, then the table) to find the few refusals: with millions of audit rows a request of a device's state
took seconds and eight of them held the hub's whole pool. These tests hold, on a hub.audit with many rows per session
spread over the table as in production, that the statement reads the refusals only through the partial index - for one
task and for the batch of a device's tasks, as `GET /v1/device/state` asks - asserted on the plan and its buffers, not
on a clock; and that the migration builds the index concurrently, valid, harmless to run again and rebuilt after an
interrupted build.
"""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from agent_hub.sessions import prompts
from tests.platform.hub.conftest import HubDatabase

STEM = "20261214160731_audit_prompt_refused"
INDEX = "audit_prompt_refused"
DEFINITION = (
    "CREATE INDEX audit_prompt_refused ON hub.audit USING btree (session_id, at)"
    " WHERE (action = 'session.prompt_refused'::text)"
)
TASKS = 40
MAINS = 4
"""Main sessions per task: 160 in the batch of all tasks."""
ROWS = 160_000
"""Audit rows: three of four name one of the main sessions (about 750 each), spread over the table in time order."""
REFUSAL_EVERY = 2_000
"""One row in this many is a refusal (about 60)."""
BUFFERS_PER_SESSION = 4
"""What one session's refusals may cost through the index: a probe of the small index and the heap pages of its few
refusals. Without the index the statement reads the session's audit rows, about 750 buffers per session."""

ORG, WG, OWNER, DEVICE = (f"0194c000-0000-7000-8000-00000000000{n}" for n in range(1, 5))


def task_id(index: int) -> str:
    return f"0194a000-0000-7000-8000-{index:012x}"


def _index(db: HubDatabase) -> tuple[Any, ...] | None:
    with db.admin() as admin:
        return admin.execute(
            "SELECT i.indisvalid, pg_get_indexdef(i.indexrelid), c.oid FROM pg_index i"
            " JOIN pg_class c ON c.oid = i.indexrelid JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE n.nspname = 'hub' AND c.relname = %s",
            (INDEX,),
        ).fetchone()


# --- the migration ---------------------------------------------------------------------------------------------------


def test_the_migration_runs_outside_a_transaction_and_builds_a_valid_index(hub_db: HubDatabase) -> None:
    migration = next(item for item in load_migrations() if item.stem == STEM)
    assert migrate.outside_transaction(migration)
    assert [part.text.splitlines()[-1] for part in migrate.statements(migration)] == [
        f"DROP INDEX CONCURRENTLY IF EXISTS hub.{INDEX};",
        "  WHERE action = 'session.prompt_refused';",
    ]
    count = len(load_migrations())
    assert run_migrate(hub_db.migrate_env()) == (f"applied {count}", 0)
    built = _index(hub_db)
    assert built is not None
    assert built[:2] == (True, DEFINITION)
    # again: nothing pending, the same index
    assert run_migrate(hub_db.migrate_env()) == (f"unchanged {count}", 0)
    assert _index(hub_db) == built


def test_an_interrupted_build_is_built_again(hub_db: HubDatabase, tmp_path: Path) -> None:
    """A transaction that writes hub.audit holds the build past the lock timeout: the build stops with an invalid index
    and the version unrecorded (`failed lock`); the next run drops that index and builds it again."""
    source = Path(migrate.__file__).with_name("migrations")
    before = tmp_path / "before"
    before.mkdir()
    for path in source.glob("*.sql"):
        if path.stem != STEM:
            shutil.copy(path, before / path.name)
    count = len(load_migrations())
    assert run_migrate(hub_db.migrate_env(), directory=before) == (f"applied {count - 1}", 0)
    with hub_db.admin(autocommit=False) as writer:
        writer.execute("LOCK TABLE hub.audit IN ROW EXCLUSIVE MODE")
        assert run_migrate(hub_db.migrate_env(), lock_timeout_ms=300) == ("failed lock", 1)
        left = _index(hub_db)
        writer.rollback()
    assert left is not None
    assert left[:2] == (False, DEFINITION)
    with hub_db.admin() as admin:
        recorded = admin.execute("SELECT count(*) FROM hub.schema_version WHERE name = 'audit_prompt_refused'")
        assert recorded.fetchone() == (0,)
    assert run_migrate(hub_db.migrate_env()) == (f"applied {count}", 0)
    rebuilt = _index(hub_db)
    assert rebuilt is not None
    assert rebuilt[:2] == (True, DEFINITION)
    assert rebuilt[2] != left[2]


# --- the statement at volume -----------------------------------------------------------------------------------------


@pytest.fixture
def volume(migrated_db: HubDatabase) -> HubDatabase:
    """`TASKS` tasks with `MAINS` main sessions each, twelve transitions per session (three `working`), and `ROWS`
    audit rows in time order whose session is drawn at random, so each session's rows lie all over the table."""
    with migrated_db.admin() as admin:
        admin.execute("SET session_replication_role = replica")  # rows the statement reads, without their parents
        admin.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number,"
            " status_at) SELECT ('0194a000-0000-7000-8000-' || lpad(to_hex(t), 12, '0'))::uuid, %s, %s, %s,"
            " 'working', now(), now(), now(), 100000 + t, now() FROM generate_series(1, %s) t",
            (ORG, WG, OWNER, TASKS),
        )
        admin.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at, device_id)"
            " SELECT ('0194b000-0000-7000-8000-' || lpad(to_hex(t * 100 + m), 12, '0'))::uuid,"
            " ('0194a000-0000-7000-8000-' || lpad(to_hex(t), 12, '0'))::uuid, %s, %s, %s, 0,"
            " CASE WHEN m = %s THEN 'idle' ELSE 'stopped' END, '2026-09-01'::timestamptz + m * interval '1 day', %s"
            " FROM generate_series(1, %s) t, generate_series(1, %s) m",
            (ORG, WG, OWNER, MAINS, DEVICE, TASKS, MAINS),
        )
        admin.execute(
            "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)"
            " SELECT s.id, q, (ARRAY['requested', 'vm_assigning', 'vm_ready', 'sandbox_ready', 'agent_starting',"
            " 'prompt_delivering', 'working', 'idle', 'working', 'idle', 'working', 'idle'])[q],"
            " s.created_at + q * interval '1 second', s.created_at + q * interval '1 second'"
            " FROM hub.session s, generate_series(1, 12) q"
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
            " SELECT g, date_trunc('milliseconds', '2026-09-01'::timestamptz + g * interval '1 second'), 'device',"
            " CASE WHEN p.id IS NOT NULL AND g %% %s = 1 THEN 'session.prompt_refused' ELSE 'session.usage' END,"
            " 'ok', %s, p.task_id, p.id, jsonb_build_object('pad', repeat(md5(g::text), 6)),"
            " CASE WHEN g > 1 THEN md5((g - 1)::text) || md5((-(g - 1))::text) END, md5(g::text) || md5((-g)::text)"
            " FROM generate_series(%s::bigint + 1, %s::bigint + %s) g"
            " CROSS JOIN LATERAL (SELECT CASE WHEN g %% 4 <> 0 THEN floor(random() * %s)::bigint END AS no) r"
            " LEFT JOIN pick p ON p.no = r.no",
            (REFUSAL_EVERY, ORG, last[0], last[0], ROWS, TASKS * MAINS),
        )
        admin.execute("VACUUM ANALYZE hub.audit")
        admin.execute("ANALYZE hub.session")
        admin.execute("ANALYZE hub.session_transition")
    return migrated_db


def _plan(connection: psycopg.Connection[Any], tasks: list[str]) -> dict[str, Any]:
    """The executed plan of `main_sessions`' statement for the tasks, with its buffers."""
    row = connection.execute(
        "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + prompts.MAIN_SESSIONS_SQL,
        (list(prompts.UNCOUNTED_TURNS), list(prompts.RETRY_REASONS), [UUID(task) for task in tasks]),
    ).fetchone()
    assert row is not None
    return dict(row[0][0]["Plan"])


def _nodes(plan: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield plan
    for child in plan.get("Plans", []):
        yield from _nodes(child)


def _audit_reads(plan: dict[str, Any]) -> tuple[set[str], int, int]:
    """How the plan reads hub.audit: the indexes of its scans (a bitmap scan's in its index scans below it, none for
    a scan of the table), the rows they read and dropped again (filter and recheck) and the buffers they read."""
    scans = [node for node in _nodes(plan) if node.get("Relation Name") == "audit"]
    indexes = {str(node["Index Name"]) for scan in scans for node in _nodes(scan) if "Index Name" in node}
    removed = sum(  # the plan gives rows per loop, buffers for all loops
        (int(scan.get("Rows Removed by Filter", 0)) + int(scan.get("Rows Removed by Index Recheck", 0)))
        * int(scan["Actual Loops"])
        for scan in scans
    )
    buffers = sum(int(scan["Shared Hit Blocks"]) + int(scan["Shared Read Blocks"]) for scan in scans)
    return indexes, removed, buffers


def _refusals(connection: psycopg.Connection[Any]) -> dict[str, int]:
    rows = connection.execute(
        "SELECT session_id, count(*) FROM hub.audit WHERE action = 'session.prompt_refused' GROUP BY 1"
    ).fetchall()
    return {str(row[0]): int(row[1]) for row in rows}


def test_the_refusals_are_read_through_their_index_for_one_task_and_a_batch(volume: HubDatabase) -> None:
    tasks = [task_id(index) for index in range(1, TASKS + 1)]
    with volume.connect(volume.writer_role) as writer:
        refusals = _refusals(writer)
        assert sum(refusals.values()) >= ROWS // REFUSAL_EVERY // 2
        for asked in ([tasks[0]], tasks):
            plan = _plan(writer, asked)
            indexes, removed, buffers = _audit_reads(plan)
            sessions = MAINS * len(asked)
            assert indexes == {INDEX}, plan
            assert removed == 0, plan
            assert buffers <= BUFFERS_PER_SESSION * sessions, (buffers, plan)
            # the same steps as before: three counted `working` transitions and the session's refusals
            found = prompts.main_sessions(writer, asked)
            steps = {main.session_id: main.done + len(main.done_at or ()) for mains in found.values() for main in mains}
            assert len(steps) == sessions
            assert steps == {session: 3 + refusals.get(session, 0) for session in steps}


def test_without_the_index_the_statement_reads_every_audit_row_of_the_sessions(volume: HubDatabase) -> None:
    """The measure of the test above: without `audit_prompt_refused` (as before the migration) the same statement
    reads the sessions' audit rows through `audit_session`, hundreds of buffers per session, and filters them."""
    tasks = [task_id(index) for index in range(1, TASKS + 1)]
    with volume.connect(volume.writer_role) as writer:
        writer.execute("SET LOCAL enable_seqscan = off")  # the plan the hub got at production size, on small tables too
        with volume.admin() as admin:
            admin.execute("DROP INDEX hub.audit_prompt_refused")
        indexes, removed, buffers = _audit_reads(_plan(writer, tasks))
    assert indexes == {"audit_session"}
    assert removed > ROWS // 2
    assert buffers > 50 * BUFFERS_PER_SESSION * MAINS * TASKS
