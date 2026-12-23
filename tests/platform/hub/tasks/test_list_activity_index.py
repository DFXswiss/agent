"""The plain task list of a workgroup reads its pages from the index `task_wg_activity` (migration
`20261223073512_task_wg_activity`, ADR-1191, hub-call inventory V16): with 5,000 tasks in the workgroup, the statement
`GET /v1/workgroups/{wg}/tasks?order=activity` runs for its first page and for the next page by the cursor is captured
from the request and explained on a real PostgreSQL, in the plan of a single run and in the generic plan a prepared
statement settles on. Before the index every page read and sorted every task of the workgroup (a sequential scan and
a top-N sort, about 30 ms at 100,000 tasks and growing with the workgroup); with it a page is the first entries of one
range of the index."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import psycopg
import pytest
from psycopg import sql

from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.quiet import quiet
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workflows.support import capture

TASKS = 5000
INDEX = "task_wg_activity"
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
SEED = f"""
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, state_reason, created_at, state_at, last_activity_at,
  number, status, urgency, model_consent)
SELECT {V7}, s.org_id, s.wg_id, s.owner_id, s.state, s.state_reason,
  s.created_at - g * interval '7 minutes', s.state_at, s.last_activity_at - ((g * 7919) %% 5003) * interval '1 minute',
  10000000 + g, (ARRAY['todo', 'inProgress'])[1 + g %% 2], (ARRAY['low', 'normal', 'high', 'urgent'])[1 + g %% 4],
  s.model_consent
FROM hub.task s, generate_series(1, %s) g WHERE s.id = %s
"""
"""`TASKS - 1` more tasks in the workgroup of one captured task, their latest activities spread over three and a half
days, each a number of its own (the numbering trigger skips a given number)."""


@pytest.fixture
def statements(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, Any]]:
    """Every statement the hub runs while the list is on: `Connection.execute` runs `Cursor.execute`, so the cursor
    alone takes each statement once."""
    found: list[tuple[Any, Any]] = []
    original = psycopg.Cursor.execute

    def execute(self: Any, query: Any, params: Any = None, *args: Any, **kwargs: Any) -> Any:
        found.append((query, params))
        return original(self, query, params, *args, **kwargs)

    monkeypatch.setattr(psycopg.Cursor, "execute", execute)
    return found


def seeded(desk: Desk, db: HubDatabase) -> None:
    template = capture(desk)
    with psycopg.connect(db.writer_url, autocommit=True) as connection:
        connection.execute(SEED, (TASKS - 1, template))
    quiet(db, "hub.task")


def list_statement(found: list[tuple[Any, Any]], connection: psycopg.Connection[Any]) -> tuple[str, Any]:
    """The one statement of the request that reads the page: the tasks of the workgroup in the list's order."""
    pages = []
    for query, params in found:
        text = query.as_string(connection) if isinstance(query, sql.Composable) else str(query)
        if "FROM hub.task t" in text and "ORDER BY t.last_activity_at DESC, t.id DESC LIMIT" in text:
            pages.append((text, params))
    assert len(pages) == 1, [text[:120] for text, _ in pages]
    return pages[0]


def numbered(text: str) -> str:
    """The statement with `$1`, `$2`, ... for its placeholders (`%s`, `%b`, `%t`), as `PREPARE` takes it."""
    out, number, index = [], 0, 0
    while index < len(text):
        if text.startswith("%%", index):
            out.append("%")
            index += 2
        elif text.startswith(("%s", "%b", "%t"), index):
            number += 1
            out.append(f"${number}")
            index += 2
        else:
            out.append(text[index])
            index += 1
    return "".join(out)


def plans(db: HubDatabase, text: str, params: Any) -> tuple[str, str]:
    """The plan of a single run and the generic plan of the statement (`plan_cache_mode` `force_generic_plan`)."""
    with psycopg.connect(db.writer_url, autocommit=True, prepare_threshold=None) as connection:
        single = connection.execute("EXPLAIN (ANALYZE, BUFFERS) " + text, params).fetchall()
        connection.execute("SET plan_cache_mode = force_generic_plan")
        connection.execute(f"PREPARE page AS {numbered(text)}")
        values = sql.SQL(", ").join(sql.Literal(value) for value in params)
        generic = connection.execute(sql.SQL("EXPLAIN (ANALYZE, BUFFERS) EXECUTE page({})").format(values)).fetchall()
    return "\n".join(str(row[0]) for row in single), "\n".join(str(row[0]) for row in generic)


def assert_reads_the_index(plan: str) -> None:
    assert f"Index Scan using {INDEX} on task t" in plan, plan
    assert "Seq Scan on task t" not in plan, plan
    assert "Sort Key: t.last_activity_at" not in plan, plan


def test_the_index_is_built_and_valid(migrated_db: HubDatabase) -> None:
    with psycopg.connect(migrated_db.owner_url, autocommit=True) as connection:
        row = connection.execute(
            "SELECT indisvalid, indisready, pg_get_indexdef(indexrelid) FROM pg_index WHERE indexrelid = %s::regclass",
            (f"hub.{INDEX}",),
        ).fetchone()
    assert row is not None
    assert row[0] is True
    assert row[1] is True
    assert row[2].endswith("ON hub.task USING btree (wg_id, last_activity_at DESC, id DESC)")


def test_the_pages_of_the_plain_list_read_the_index(
    desk: Desk, migrated_db: HubDatabase, statements: list[tuple[Any, Any]]
) -> None:
    seeded(desk, migrated_db)
    reader = desk.scene.reader.browser
    statements.clear()
    first = reader.get(f"/v1/workgroups/{desk.wg}/tasks?order=activity&limit=50")
    assert first.status_code == 200, first.text
    with psycopg.connect(migrated_db.writer_url) as connection:
        text, params = list_statement(statements, connection)
        expected = connection.execute(
            "SELECT id::text FROM hub.task WHERE wg_id = %s ORDER BY last_activity_at DESC, id DESC LIMIT 100",
            (desk.wg,),
        ).fetchall()
    page = first.json()
    assert [task["task_id"] for task in page["tasks"]] == [row[0] for row in expected[:50]]
    for plan in plans(migrated_db, text, params):
        assert_reads_the_index(plan)
    statements.clear()
    after = reader.get(f"/v1/workgroups/{desk.wg}/tasks?order=activity&limit=50&before={quote(page['next_before'])}")
    assert after.status_code == 200, after.text
    assert [task["task_id"] for task in after.json()["tasks"]] == [row[0] for row in expected[50:]]
    with psycopg.connect(migrated_db.writer_url) as connection:
        text, params = list_statement(statements, connection)
    for plan in plans(migrated_db, text, params):
        assert_reads_the_index(plan)
        # the cursor is a bound of the index's range, not a filter over the workgroup's tasks
        assert "Index Cond: ((wg_id = " in plan, plan
        assert "ROW(last_activity_at, id) < ROW(" in plan, plan
