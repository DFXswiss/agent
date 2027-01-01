"""U-HUB-audit (plans, ADR-1191): the reads of a task's or a session's audit rows outside the audit list enter the audit
through an index that leads to their rows, in the plan for their values and in the one kept for all values.

The audit keeps one index per task and one per session, and each begins with the organization
(`audit_org_task_ranges`, `audit_org_session_ranges`). A read that names no organization needs a partial index of its
actions, and a partial index serves a kept plan only when the statement names the action itself: a parameter in
its place would walk the whole audit. No time is judged here.

The scene: `ROWS` audit rows of one organization over `TASKS` tasks with a session each, and as many of another one."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit import counts
from agent_hub.automation import engine
from agent_hub.contexts import watch
from agent_hub.tasks import service
from agent_hub.workflows import moves
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.tasks.test_rare_audit_plan_timing import _generic_plan

ROWS, TASKS = 30_000, 60
NOW = datetime(2027, 1, 1, tzinfo=UTC)
ORG, WG = UUID("0193aaaa-0000-7000-8000-000000000001"), UUID("0193bbbb-0000-7000-8000-000000000001")
TASK, SESSION = UUID("0193cccc-0000-7000-8000-000000000007"), UUID("0193dddd-0000-7000-8000-000000000007")
_SEED = """
INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, wg_id, task_id, session_id, target_kind, target_id,
  detail, prev_hash, hash)
SELECT %(above)s + i, %(now)s - (%(rows)s - i) * interval '1 minute', 'hub',
  CASE WHEN i %% 300 < 60 THEN 'task.fields' WHEN i %% 300 = 61 THEN 'task.create' WHEN i %% 1000 = 62 THEN 'task.close'
    WHEN i %% 300 = 63 THEN 'pr.conflict' WHEN i %% 2 = 0 THEN 'operation.accepted' ELSE 'read.task' END, 'ok', %(org)s,
  ('0193bbbb-0000-7000-8000-00000000000' || CASE WHEN i %% 9 = 0 THEN 2 ELSE 1 END)::uuid,
  ('0193cccc-0000-7000-8000-' || lpad((%(above)s + i / 7 %% %(tasks)s)::text, 12, '0'))::uuid,
  ('0193dddd-0000-7000-8000-' || lpad((%(above)s + i / 7 %% %(tasks)s)::text, 12, '0'))::uuid, 'task',
  CASE WHEN i %% 300 < 64 THEN '0193cccc-0000-7000-8000-' || lpad((%(above)s + i / 7 %% %(tasks)s)::text, 12, '0')
    ELSE 'operation ' || i / 4 END,
  CASE WHEN i %% 300 = 63 THEN '{"event": "untold"}' ELSE '{"urgency": "high"}' END::jsonb,
  md5((%(above)s + i)::text) || md5('p' || %(above)s + i), md5((%(above)s + i)::text) || md5('h' || %(above)s + i)
FROM generate_series(1, %(rows)s) i
"""


@pytest.fixture
def connection(migrated_db: HubDatabase) -> Any:
    """The hub's role on the scene of the module docstring, with the statistics of a settled table."""
    with migrated_db.admin() as admin:
        # the first row of the chain has no previous hash, so the scene begins behind it
        for org, above in ((ORG, 1), (UUID("0193aaaa-0000-7000-8000-000000000002"), 1_000_000)):
            admin.execute(_SEED, {"org": org, "above": above, "rows": ROWS, "tasks": TASKS, "now": NOW})
        admin.execute("SELECT hub.audit_count_fold(2000000)")
        admin.execute("VACUUM (ANALYZE) hub.audit")
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as opened:
        yield opened


def _scans(plan: str) -> set[str]:
    """The indexes through which a text plan reads the audit, `Seq Scan` for the table itself."""
    found = set(re.findall(r"using (\w+) on audit\b", plan))
    found |= set(re.findall(r"Bitmap Index Scan on (\w+)", plan))
    return found | ({"Seq Scan"} if "Seq Scan on audit" in plan else set())


def _plans(connection: psycopg.Connection[Any], statement: str, params: Any, casts: dict[str, str]) -> list[set[str]]:
    """The scans of the plan for the values and of the one kept for all values."""
    rows = connection.execute(f"EXPLAIN {statement}", params, prepare=False).fetchall()
    kept = _generic_plan(connection, statement.replace("%%", "%"), casts)
    return [_scans("\n".join(str(row[0]) for row in rows)), _scans(kept)]


class _Recording:
    """A connection that keeps each statement with its parameters."""

    def __init__(self, connection: psycopg.Connection[Any]) -> None:
        self.connection, self.sent = connection, list[tuple[str, Any]]()

    def execute(self, query: str, params: Any = None, **options: Any) -> Any:
        self.sent.append((query, params))
        return self.connection.execute(query, params, **options)


SCOPES: dict[str, tuple[dict[str, Any], str]] = {
    "task": ({"task": TASK, "session": None}, "audit_org_task_ranges"),
    "session": ({"task": None, "session": SESSION}, "audit_org_session_ranges"),
}


@pytest.mark.parametrize("scope", SCOPES)
@pytest.mark.parametrize("action", [None, "operation"])
def test_the_counts_and_pages_of_a_scope_read_its_one_index(
    connection: psycopg.Connection[Any], scope: str, action: str | None
) -> None:
    """Both read the range of the scope in the workgroup: the counts from the index alone, a page in its order, so no
    plan sorts the rows of a long task or session."""
    ids, index = SCOPES[scope]
    period = (ORG, WG, NOW - timedelta(days=20), NOW + timedelta(hours=1))
    for read in (counts.scoped, counts.page):
        recording: Any = _Recording(connection)
        assert read(recording, *period, action=action, limit=50, **ids)
        statement, params = recording.sent[-1]
        assert "hub.audit WHERE" in statement
        plan = "\n".join(
            str(row[0]) for row in connection.execute(f"EXPLAIN {statement}", params, prepare=False).fetchall()
        )
        found = _scans(plan)
        assert index in found, plan
        # `task.rank`, of which a scope has hardly a row, may be read by its action; the rows of a page by their key
        assert found <= {index, "audit_wg_action", "audit_org_action", "audit_pkey"}, plan
        if read is counts.scoped:
            assert f"Index Only Scan using {index}" in plan, plan


Statement = tuple[str, Any, dict[str, str], set[str]]
LAST = ROWS - 200
STATEMENTS: dict[str, Callable[[], Statement]] = {
    "the close of a task by its fields": lambda: (
        engine.CLOSED_SQL,
        {"org": ORG, "task": str(TASK), "seq": LAST},
        {"org": "uuid", "task": "text", "seq": "bigint"},
        {"audit_org_target_action_newest"},
    ),
    "the children of a parent": lambda: (
        engine.SETTLED_SQL,
        {"child": TASK, "seq": LAST},
        {"child": "uuid", "seq": "bigint"},
        {"audit_org_target_action_newest"},
    ),
    "the import of a task": lambda: (service.IMPORTED_QUERY, (TASK,), {}, {"audit_task_history"}),
    "the untold audit of a link": lambda: (
        watch._AUDITED,
        ([TASK], [str(TASK)], [1], ["a reason"], [NOW]),
        {},
        {"audit_untold"},
    ),
    "the place of a task's newest row": lambda: (
        moves.WARM_SQL[1],
        {"org": ORG, "tasks": [TASK]},
        {"org": "uuid", "tasks": "uuid[]"},
        {"audit_org_task_ranges"},
    ),
    "the place of a target's newest row": lambda: (
        moves.WARM_SQL[2],
        {"org": ORG, "tasks": [TASK]},
        {"org": "uuid", "tasks": "uuid[]"},
        {"audit_org_target_ranges"},
    ),
}


@pytest.mark.parametrize("name", STATEMENTS)
def test_a_read_of_a_tasks_rows_leads_to_them_in_every_plan(connection: psycopg.Connection[Any], name: str) -> None:
    statement, params, casts, indexes = STATEMENTS[name]()
    connection.execute(statement, params).fetchall()
    for found in _plans(connection, statement, params, casts):
        assert found == indexes, (name, found)
