"""The milestone list at its upper limit (timing, ADR-1191): every call of `GET /v1/orgs/{org}/milestones` answers
within 100 ms in the hub's process, on a real PostgreSQL, for an organization with `OPEN_MAX` open milestones of
`PRS_MAX` pull requests, 50 checklist items and 100 tasks each, and `ENDED` ended ones of the same size.

The milestones are created and cancelled through the routes, so each has its sealed profile, its audit rows and its
transition; their pull requests (each with its own link row and watch), items and tasks are inserted through the
owner's connection with the triggers on, so the kept state is the database's own. Every measured call goes through the
auto-fix timing test's timer around the hub app's whole ASGI stack (`Timer`), and its maximum stays below 100 ms."""

from __future__ import annotations

import gc
from typing import Any

import psycopg
import pytest

from agent_hub.http import limits
from agent_hub.milestones import service
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, CALLS, WARM, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.milestones.support import SEALED, Board
from tests.platform.hub.quiet import quiet

ENDED, ITEMS, TASKS = 50, 50, 100
MILESTONES = "(SELECT id, row_number() OVER (ORDER BY id) - 1 AS n FROM hub.milestone WHERE org_id = %(org)s) AS m"
WG_TASKS = (
    "(SELECT id, row_number() OVER (ORDER BY id) - 1 AS n FROM hub.task WHERE wg_id = %(wg)s"
    " ORDER BY id LIMIT %(tasks)s) AS t"
)
VOLUME = f"""
INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, created_at, linked_by, sealed, outcome, outcome_at,
  outcome_seen_at)
SELECT %(wg)s, 1, lpad((m.n * %(prs)s + i)::text, 42, '0') || 'A', t.id, %(now)s, %(user)s, %(sealed)s,
  CASE WHEN i %% 2 = 0 THEN 'merged' END, CASE WHEN i %% 2 = 0 THEN %(now)s::timestamptz END,
  CASE WHEN i %% 2 = 0 THEN %(now)s::timestamptz END
  FROM {MILESTONES} CROSS JOIN generate_series(0, %(prs)s - 1) AS i JOIN {WG_TASKS} ON t.n = i %% %(tasks)s;
INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at)
SELECT wg_id, epoch, tag, CASE WHEN outcome IS NULL THEN 'clean' ELSE 'merged' END, %(now)s, %(now)s
  FROM hub.pr_link WHERE wg_id = %(wg)s;
INSERT INTO hub.milestone_pr (id, milestone_id, wg_id, epoch, tag, task_id, added_at, added_by)
SELECT gen_random_uuid(), m.id, l.wg_id, l.epoch, l.tag, l.task_id, %(now)s, %(user)s
  FROM hub.pr_link l JOIN {MILESTONES} ON m.n = left(l.tag, 42)::numeric::bigint / %(prs)s
  WHERE l.wg_id = %(wg)s;
INSERT INTO hub.milestone_item (id, milestone_id, org_id, position, created_at, created_by)
SELECT gen_random_uuid(), m.id, %(org)s, i, %(now)s, %(user)s
  FROM {MILESTONES} CROSS JOIN generate_series(1, %(items)s) AS i;
INSERT INTO hub.milestone_task (id, milestone_id, task_id, added_at, added_by)
SELECT gen_random_uuid(), m.id, t.id, %(now)s, %(user)s FROM {MILESTONES} CROSS JOIN {WG_TASKS}
"""
SEEDED = (
    "hub.milestone",
    "hub.milestone_pr",
    "hub.milestone_item",
    "hub.milestone_task",
    "hub.pr_link",
    "hub.pr_link_watch",
    "hub.event",
    "hub.audit",
)
"""The tables `seed` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
QUERIES: dict[str, dict[str, str]] = {
    "first page": {},
    "largest page": {"limit": "50"},
    "status": {"status": "open", "limit": "50"},
    "workgroup": {"wg": "wg"},
    "ended": {"state": "ended", "limit": "50"},
}


def seed(board: Board, owner: psycopg.Connection[Any]) -> None:
    """The volume of the module docstring."""
    admin = board.scene.admin
    for _ in range(ENDED):
        assert board.cancel(admin, board.created()).status_code == 200
    for _ in range(service.OPEN_MAX):
        board.created()
    for _ in range(TASKS):
        board.task()
    values = {
        "org": board.org,
        "wg": board.wg,
        "user": admin.id,
        "now": board.now(),
        "sealed": SEALED,
        "prs": service.PRS_MAX,
        "items": ITEMS,
        "tasks": TASKS,
    }
    for statement in VOLUME.split(";"):
        owner.execute(statement, {name: value for name, value in values.items() if f"%({name})s" in statement})


@pytest.mark.timing
def test_the_list_at_its_upper_limit_answers_every_call_within_100_ms(
    board: Board, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the route, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    seed(board, owner)
    quiet(migrated_db, *SEEDED)
    timer = Timer(board.hub.app.middleware_stack)
    monkeypatch.setattr(board.hub.app, "middleware_stack", timer)

    def call(name: str) -> dict[str, Any]:
        board.hub.clock.advance(1)
        query = {key: board.wg if value == "wg" else value for key, value in QUERIES[name].items()}
        response = board.listed(board.scene.admin, **query)
        assert response.status_code == 200, response.text
        return dict(response.json())

    first = call("first page")
    assert (first["counts"]["live"], first["counts"]["ended"]) == (service.OPEN_MAX, ENDED)
    shown = first["items"][0]["figures"]
    half = service.PRS_MAX // 2
    assert shown["prs"] == {"total": 2 * half, "merged": half, "closed": 0, "missing": 0, "open": half}
    assert (shown["items"], shown["tasks"]) == ({"total": ITEMS, "done": 0}, {"total": TASKS})
    over = {}
    for name in QUERIES:
        for _ in range(WARM):
            call(name)
        gc.collect()
        timer.seen.clear()
        for _ in range(CALLS):
            call(name)
        assert len(timer.seen) == CALLS
        print("ms max/p99/median", name, [round(value, 1) for value in figures(timer.seen)])
        over[name] = [round(value * 1000, 1) for value in timer.seen if value >= BOUND_SECONDS]
    assert not any(over.values()), over
