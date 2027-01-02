"""U-HUB-audit (plans, ADR-1191): the reads of a task's or a session's audit rows outside the audit list enter the audit
through an index that leads to their rows, in the plan for their values and in the one kept for all values.

The audit keeps one index per task and one per session, and each begins with the organization
(`audit_org_task_ranges`, `audit_org_session_ranges`). A read that names no organization needs a partial index of its
actions, and a partial index serves a kept plan only when the statement names the action itself: a parameter in
its place would walk the whole audit. No time is judged here. The source of the hub is searched for a read that keeps
neither rule, so one that comes in with another change is found as well.

The scene: `ROWS` audit rows of one organization over `TASKS` tasks with a session each, as many of another one, and
`UNPLACED` rows that name a task and no organization."""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

import agent_hub
from agent_hub.audit import counts
from agent_hub.automation import engine
from agent_hub.contexts import watch
from agent_hub.notifications import steps
from agent_hub.redrepair import orders
from agent_hub.tasks import service
from agent_hub.workflows import moves
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.tasks.test_rare_audit_plan_timing import _generic_plan

ROWS, TASKS, UNPLACED = 30_000, 60, 200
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
        other = UUID("0193aaaa-0000-7000-8000-000000000002")
        for org, above, rows in ((ORG, 1, ROWS), (other, 1_000_000, ROWS), (None, 1_500_000, UNPLACED)):
            admin.execute(_SEED, {"org": org, "above": above, "rows": rows, "tasks": TASKS, "now": NOW})
        admin.execute("SELECT hub.audit_count_fold(2000000)")
        admin.execute("VACUUM (ANALYZE) hub.audit")
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as opened:
        yield opened


def _scans(plan: str) -> set[str]:
    """The indexes through which a text plan reads the audit, `Seq Scan` for the table itself."""
    found = set(re.findall(r"using (\w+) on audit\b", plan))
    found |= set(re.findall(r"Bitmap Index Scan on (audit_\w+)", plan))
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
    "the read a wake asks for": lambda: (
        steps._TURN_SQL,
        steps._turn_params(ORG, SESSION, steps.OPERATION, str(TASK), NOW),
        {"org": "uuid", "session": "uuid", "ref": "text", "read": "text", "rows": "bigint", "platform": "text"}
        | {"created": "timestamptz", "late": "interval"},
        {"audit_org_target_action_newest"},
    ),
    "the use of a task the hub created": lambda: (
        orders._USED,
        {"task": TASK, "org": ORG},
        {"task": "uuid", "org": "uuid"},
        {"audit_org_task_ranges", "audit_task_unplaced"},
    ),
}


@pytest.mark.parametrize("name", STATEMENTS)
def test_a_read_of_a_tasks_rows_leads_to_them_in_every_plan(connection: psycopg.Connection[Any], name: str) -> None:
    statement, params, casts, indexes = STATEMENTS[name]()
    connection.execute(statement, params).fetchall()
    for found in _plans(connection, statement, params, casts):
        assert found == indexes, (name, found)


HELD = {
    "task_id": {"github.quota_wait", "pr.conflict", "pr.outcome", "session.model_switched", "task.close", "task.create"}
    | {"task.link", "task.mode_driver", "task.placement", "task.queue_wait", "task.unlink"},
    "session_id": {"session.control", "session.prompt_refused", "task.moved", "task.queue_wait"},
    "agent_id": set[str](),
}
"""The actions whose rows a partial index leads to by the task or the session alone."""


def _texts(tree: ast.AST) -> Iterator[tuple[int, str]]:
    """Every string of a module with its line; of one with expressions the text, each of these in its own words."""
    inner = {id(n) for j in ast.walk(tree) if isinstance(j, ast.JoinedStr) for n in ast.walk(j) if n is not j}
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            parts = (
                f"{{{ast.unparse(n.value)}}}" if isinstance(n, ast.FormattedValue) else ast.literal_eval(n)
                for n in node.values
            )
            yield node.lineno, "".join(str(part) for part in parts)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in inner:
            yield node.lineno, node.value


def _reads(text: str) -> list[str]:
    """What follows each read of the audit in a string, up to the next one."""
    return re.split(r"\b(?:FROM|JOIN)\s+hub\.audit\b(?!_)", text)[1:]


def _leads_nowhere(read: str) -> bool:
    """Whether a read names a task, a session or an agent, but neither an organization nor only actions with an index
    of their own. An action in the words of an expression is taken for a constant of the hub's."""
    named = {name for name in HELD if re.search(rf"\b{name} (?:=|IN)", read)}
    if not named or re.search(r"\borg_id (?:=|IS NULL)", read):
        return False
    lists = re.findall(r"\baction (?:=|IN) \(?((?:'[^']*'(?:, )?)+)", read)
    actions = {action for found in lists for action in re.findall(r"'([^']*)'", found) if "{" not in action}
    return not lists or not any(actions <= HELD[name] for name in named)


def test_every_read_by_a_task_or_a_session_names_the_organization_or_an_action_with_an_index() -> None:
    root = Path(agent_hub.__file__).parent
    found = [
        (f"{path.relative_to(root)}:{line}", read)
        for path in sorted(root.rglob("*.py"))
        for line, text in _texts(ast.parse(path.read_text()))
        for read in _reads(text)
    ]
    assert len(found) > 100  # the search sees the reads
    assert [place for place, read in found if _leads_nowhere(read)] == []


@pytest.mark.parametrize(
    ("read", "expected"),
    [
        (" a WHERE a.session_id = %(session)s ORDER BY a.seq DESC LIMIT %(rows)s", True),
        (" WHERE task_id = %(task)s AND actor_kind NOT IN ('hub', 'device')", True),
        (" a WHERE a.task_id = c.task_id AND a.action = %s", True),
        (" WHERE task_id = %s AND (action = 'task.close' OR (action = 'task.fields' AND detail ? 'status'))", True),
        (" a WHERE a.session_id = s.id AND a.action = 'task.close'", True),
        (" a WHERE a.session_id = s.id AND a.action = 'session.control'", False),
        (" WHERE org_id = %s AND task_id = %s", False),
        (" WHERE seq = %s", False),
    ],
)
def test_the_search_tells_a_read_without_an_index(read: str, expected: bool) -> None:
    assert _leads_nowhere(read) is expected
