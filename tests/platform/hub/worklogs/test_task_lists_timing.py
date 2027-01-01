"""E-87 / ADR-1191 for the pages and totals of two lists of a task (#2825; inventory entry
docs/platform/hub-call-inventory/P-PR2825.md): `GET /v1/tasks/{task}/worklogs` and `GET /v1/tasks/{task}/links` answer
within the maximum, each single request, and so does each of their statements, on a task at the bounds of both lists.

The volume, seeded as marked fixture setup (`tests/platform/hub/statement_budget.py`): `TASKS` further tasks of the
scene's workgroup with `PER_TASK` voided logs and up to `LINKS_PER_TASK` links each, and the measured task with more
voided logs than its total counts (`LOGS_TOTAL_MAX`), as many links as a task may hold (`links.LIST_MAX`) and as many
watchers (`OPEN_MAX`; the others have `WATCHES_PER_TASK`), whose list `GET /v1/tasks/{task}/watchers` is measured too.
Measured are the page of 10, the page after it, the largest page - of the logs and the watchers in both orders, the
newest and the oldest first - and, of the links, the answer without a limit. Every single
request is held to the bound - no percentile, no second round (ADR-1191 section 2) -, and the hub's own figures of
every statement of those requests (`agent_hub.http.timing`) as well. The figures go to the job summary of the GitHub
Actions run and are printed for `pytest -s`.

Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import time
from collections import defaultdict
from typing import Any

import pytest

from agent_hub.http import maximum, timing
from agent_hub.tasks import links
from agent_hub.watchers.store import OPEN_MAX
from agent_hub.worklogs import store
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet
from tests.platform.hub.whiteboards.support import Board
from tests.platform.hub.worklogs.support import capture

BOUND_MS = maximum.DEFAULT_MS
"""ADR-1191 section 1: every call and every statement within the maximum, each single one."""
RUNS = 20
TASKS = 4_000
PER_TASK = 50
LINKS_PER_TASK = 10
OWN_LOGS = store.LOGS_TOTAL_MAX + 2_000
WATCHES_PER_TASK = 5
SEEDED = ("hub.task", "hub.work_log", "hub.task_link", "hub.task_watcher", "hub.org_member", "hub.wg_access")
"""The tables the seed fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
LOGS = "GET /v1/tasks/{task}/worklogs"
LINKS = "GET /v1/tasks/{task}/links"
WATCHERS = "GET /v1/tasks/{task}/watchers"
OWNERS = frozenset({LOGS, LINKS, WATCHERS})
"""The owners of the statements held to the bound: the routes of the measured requests."""
V7 = (
    "(substr(md5(random()::text), 1, 12) || '7' || substr(md5(random()::text), 1, 3) || '8'"
    " || substr(md5(random()::text), 1, 15))::uuid"
)
"""A random UUIDv7-shaped ID per row."""
_TASKS = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number)"
    f" SELECT {V7}, %(org)s, %(wg)s, %(owner)s, 'idle', %(t0)s, %(t0)s, %(t0)s,"
    " (SELECT coalesce(max(number), 0) FROM hub.task WHERE org_id = %(org)s) + i"
    " FROM generate_series(1, %(count)s) i"
)
_LOGS = (
    "INSERT INTO hub.work_log (id, org_id, task_id, user_id, started_at, seconds, created_at, created_by, voided_at,"
    f" voided_by) SELECT {V7}, %(org)s, t.id, %(owner)s, %(t0)s, 600, %(t0)s - make_interval(secs => n), %(owner)s,"
    " %(t0)s, %(owner)s FROM hub.task t CROSS JOIN LATERAL"
    " generate_series(1, CASE WHEN t.id = %(task)s THEN %(own)s ELSE %(per)s END) n WHERE t.wg_id = %(wg)s"
)
_NUMBERED = (
    "WITH other AS (SELECT id, row_number() OVER (ORDER BY id) AS k FROM hub.task"
    " WHERE wg_id = %(wg)s AND id <> %(task)s)"
)
_LINKS = (
    f"{_NUMBERED} INSERT INTO hub.task_link (id, org_id, from_task_id, to_task_id, kind, created_by, created_at)"
    f" SELECT {V7}, %(org)s, a.id, b.id, 'relates', %(owner)s, %(t0)s - make_interval(secs => a.k)"
    " FROM other a JOIN other b ON b.k > a.k AND b.k <= a.k + %(links)s"
)
_OWN_LINKS = (
    f"{_NUMBERED} INSERT INTO hub.task_link (id, org_id, from_task_id, to_task_id, kind, created_by, created_at)"
    f" SELECT {V7}, %(org)s, CASE WHEN k %% 2 = 0 THEN id ELSE %(task)s END,"
    " CASE WHEN k %% 2 = 0 THEN %(task)s ELSE id END, 'blocks', %(owner)s, %(t0)s - make_interval(secs => k)"
    " FROM other WHERE k <= %(own_links)s"
)
_PEOPLE = (
    "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq, removed_seq) SELECT org_id, p, kind,"
    " role, joined_seq, NULL FROM hub.org_member, unnest(%(people)s::uuid[]) p"
    " WHERE org_id = %(org)s AND principal_id = %(reader)s"
)
_ACCESS = (
    "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq, revoked_seq) SELECT wg_id, p, access, granted_seq,"
    " NULL FROM hub.wg_access, unnest(%(people)s::uuid[]) p WHERE wg_id = %(wg)s AND user_id = %(reader)s"
)
_WATCHES = (
    f"INSERT INTO hub.task_watcher (id, task_id, org_id, user_id, since, source) SELECT {V7}, t.id, %(org)s, x.p,"
    " %(t0)s - make_interval(secs => x.n), 'manual' FROM hub.task t, unnest(%(people)s::uuid[]) WITH ORDINALITY x(p, n)"
    " WHERE t.wg_id = %(wg)s AND (t.id = %(task)s OR x.n <= %(few)s)"
)


@pytest.fixture
def seeded(board: Board, migrated_db: HubDatabase) -> str:
    """The measured task with the volume of the module docstring: the bulk statements run as marked fixture setup, the
    test's own SQL, not hub work; the watchers are copies of the reader's membership rows, written as the superuser
    with the triggers off."""
    scene = board.scene
    task = capture(board, scene.writer)
    hub = scene.world.hub
    values = {
        "org": scene.org,
        "wg": scene.wg,
        "owner": scene.writer.id,
        "task": task,
        "t0": hub.clock(),
        "count": TASKS,
        "per": PER_TASK,
        "own": OWN_LOGS,
        "links": LINKS_PER_TASK,
        "own_links": links.LIST_MAX,
        "reader": scene.reader.id,
        "people": [new_id() for _ in range(OPEN_MAX - 1)],  # the creator of the task watches it already
        "few": WATCHES_PER_TASK,
    }
    with statement_budget.fixture_setup("seeded"), hub.pool.connection() as connection, connection.transaction():
        for statement in (_TASKS, _LOGS, _LINKS, _OWN_LINKS):
            connection.execute(statement, values)
    with migrated_db.admin(autocommit=False) as owner, owner.transaction():
        owner.execute("SET LOCAL session_replication_role = replica")
        for statement in (_PEOPLE, _ACCESS, _WATCHES):
            owner.execute(statement, values)
    return task


@pytest.mark.timing
def test_the_pages_and_totals_answer_within_the_maximum_at_volume(
    board: Board, seeded: str, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    reader = board.scene.reader.browser
    ms: dict[str, list[float]] = defaultdict(list)

    def read(route: str, rows: str, **params: str) -> dict[str, Any]:
        path = route.removeprefix("GET ").format(task=seeded)
        started = time.perf_counter()
        # without the test client's own check of the answer against its contract, which is no work of the hub
        response = reader.get(path, params=params, extensions={"contract": False})
        ms[" ".join([route, *sorted(params)])].append((time.perf_counter() - started) * 1000)
        assert response.status_code == 200, response.text
        answer = dict(response.json())
        assert len(answer[rows]) == int(params.get("limit", links.LIST_MAX))
        return answer

    for route, rows in ((LOGS, "worklogs"), (LINKS, "links"), (WATCHERS, "watchers")):  # the warm-up, not measured
        read(route, rows, limit="10")
    ms.clear()
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    for _ in range(RUNS):
        for route, rows, total in (
            (LOGS, "worklogs", store.LOGS_TOTAL_MAX + 1),
            (LINKS, "links", links.LIST_MAX),
            (WATCHERS, "watchers", OPEN_MAX),
        ):
            first = read(route, rows, limit="10")
            after = read(route, rows, limit="10", before=first["next_before"])
            assert first["total"] == after["total"] == read(route, rows, limit="200")["total"] == total
        for route, rows in ((LOGS, "worklogs"), (WATCHERS, "watchers")):
            oldest = read(route, rows, limit="10", sort="oldest")
            read(route, rows, limit="10", sort="oldest", before=oldest["next_before"])
            read(route, rows, limit="200", sort="oldest")
        whole = read(LINKS, "links")
        assert (whole["next_before"], whole["total"]) == (None, links.LIST_MAX)
    _report(ms, figures)


def _report(ms: dict[str, list[float]], figures: timing.Timings) -> None:
    """The figures to the job summary of the run and to the log, then every request and every statement of the
    measured routes held to the bound."""
    statements = [kept for kept in figures.snapshot().statements if kept.owner in OWNERS]
    assert {kept.owner for kept in statements} == OWNERS
    longest = max(statements, key=lambda kept: kept.largest)
    lines = [
        f"E-87 {call}: {len(took)} requests, slowest {max(took):.1f} ms, median {sorted(took)[len(took) // 2]:.1f} ms"
        for call, took in sorted(ms.items())
    ]
    lines.append(
        f"E-87 lists of a task: {sum(kept.count for kept in statements)} statements, the longest"
        f" {longest.largest * 1000:.1f} ms ({longest.owner}: {longest.shape.text!r})"
    )
    for line in lines:
        print(line)  # `pytest -s` locally
        job_summary(line)  # the job summary of the GitHub Actions run, where a passing test's output is never shown
    over = [f"{call}: {one:.1f} ms" for call, took in sorted(ms.items()) for one in took if one > BOUND_MS]
    assert not over, ", ".join(over)
    assert longest.largest * 1000 <= BOUND_MS, f"a statement over {BOUND_MS} ms: {longest}"
