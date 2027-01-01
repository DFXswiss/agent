"""E-87 / ADR-1191 for `task.capture` and its read (ADR-2778): `POST /v1/device/operations` that captures the task of an
entry, assigns an existing task or pull request, answers the open target, and the repetition of these answers, and
`GET /v1/orgs/{org}/repairs/{owner}/{name}` at its first page and one from the middle, within the maximum, each single
request and each statement, at a volume beyond production's (where the table is new and empty).

The volume, seeded as marked fixture setup (`tests/platform/hub/statement_budget.py`): `TASKS` further tasks of the
scene's workgroup, half of them closed, each the target of one entry of the measured repository. The measured task
assigned every closed one, a day before `OPEN` open ones: its bound less the assignments the measured runs make, so
each new one counts among the longest history a task can have. The figures go to the job summary and to the log
(`test_task_todos_timing`).

Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

from functools import partial

import pytest

from agent_hub.http import timing
from agent_hub.tasks import repairs
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_task_capture import PULL, _body, _task
from tests.platform.hub.operations.test_task_todos import NUMBER, REPO, _ours, _repo
from tests.platform.hub.operations.test_task_todos_timing import BOUND_MS, REGISTER, V7, Clock
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet
from tests.platform.hub.seeding import seeding

READ = "GET /v1/orgs/{org}/repairs/{owner}/{name}"
RUNS = 15
KINDS = 3
"""The new assignments of one run: a new task, an existing task and a pull request."""
TASKS = 50_000
OPEN = repairs.MAX_OPEN - RUNS * KINDS
_TASKS = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, closed_at, created_at, state_at, last_activity_at,"
    f" number) SELECT {V7}, %(org)s, %(wg)s, %(owner)s, CASE WHEN i %% 2 = 0 THEN 'closed' ELSE 'idle' END,"
    " CASE WHEN i %% 2 = 0 THEN %(t0)s::timestamptz END, %(t0)s, %(t0)s, %(t0)s,"
    " (SELECT coalesce(max(number), 0) FROM hub.task WHERE org_id = %(org)s) + i"
    " FROM generate_series(1, %(count)s) i"
)
_ROWS = (
    "INSERT INTO hub.entry_repair (org_id, repo_id, list, entry, task_id, asking_task_id, operation_id, assigned_at)"
    " SELECT t.org_id, %(repo)s, CASE WHEN t.k %% 2 = 0 THEN 'test-results' ELSE 'response-times' END,"
    " 'entry ' || t.id, t.id, CASE WHEN t.state = 'closed' OR t.k <= %(open)s THEN %(task)s::uuid ELSE t.id END,"
    f" {V7}, %(t0)s - CASE WHEN t.state = 'closed' THEN interval '1 day' ELSE interval '0' END"
    " FROM (SELECT id, org_id, state, row_number() OVER (PARTITION BY state ORDER BY id) AS k"
    " FROM hub.task WHERE wg_id = %(wg)s AND id <> %(task)s) t"
)


@pytest.fixture
def asking(ops: Ops) -> str:
    """The measured session of the measured task, beside the volume of the module docstring."""
    task, session = ops.session()
    values = {
        "org": ops.desk.org,
        "wg": ops.scene.wg,
        "owner": ops.scene.writer.id,
        "task": task,
        "t0": ops.hub.clock(),
        "count": TASKS,
        "open": OPEN,
    }
    with statement_budget.fixture_setup("asking"), ops.hub.pool.connection() as connection:
        values["repo"] = _ours(ops, _repo(ops), task)
        with connection.transaction():
            connection.execute(_TASKS, values)
            connection.execute(_ROWS, values)
        connection.execute("ANALYZE hub.task, hub.entry_repair")
        counted = connection.execute(
            "SELECT count(*), count(*) FILTER (WHERE asking_task_id = %s) FROM hub.entry_repair", (task,)
        ).fetchone()
    assert counted == (TASKS, TASKS // 2 + OPEN)
    return session


@pytest.mark.timing
def test_a_capture_and_the_read_answer_within_the_maximum_at_volume(
    ops: Ops, asking: str, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    named = ops.scene.new_task()
    with seeding(ops.hub.pool) as connection:  # the test's own search for a cursor over the volume, no call of the hub
        found = connection.execute(
            "SELECT list || ',' || entry FROM hub.entry_repair ORDER BY list, entry OFFSET %s LIMIT 1", (TASKS // 2,)
        ).fetchone()
    assert found is not None
    middle = str(found[0])
    quiet(migrated_db, "hub.task", "hub.entry_repair")  # the seed's checkpoints and autovacuum before the timed calls
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    clock = Clock()
    path = f"/v1/orgs/{ops.desk.org}/repairs/{REPO}"
    writer = ops.scene.writer.browser
    for run in range(RUNS):
        first, task = _body(ops, asking, f"new {run}")
        second, _other = _body(ops, asking, f"new {run}")
        by_task, _none = _body(ops, asking, f"task {run}", task_id=named)
        by_pull, _none = _body(ops, asking, f"pull {run}", number=NUMBER)
        for name, body, target in (
            ("captured", first, _task(task)),
            ("open", second, _task(task)),
            ("existing task", by_task, _task(named)),
            ("existing pull request", by_pull, PULL),
            ("captured again", first, _task(task)),
            ("open again", second, _task(task)),
        ):
            answer = clock(f"{REGISTER} task.capture {name}", partial(ops.register, body))
            assert (answer["state"], answer["capture"]["target"]) == ("accepted", target), name
        assert clock(f"{READ} first", partial(writer.get, path))["next"]
        assert clock(f"{READ} middle", partial(writer.get, path, params={"after": middle}))["repairs"]
    statements = [kept for kept in figures.snapshot().statements if kept.owner in {REGISTER, READ}]
    assert {kept.owner for kept in statements} == {REGISTER, READ}
    lines = [
        f"E-87 {call}: {len(ms)} requests, slowest {max(ms):.1f} ms, median {sorted(ms)[len(ms) // 2]:.1f} ms"
        for call, ms in sorted(clock.ms.items())
    ]
    for owner in (REGISTER, READ):
        longest = max((kept for kept in statements if kept.owner == owner), key=lambda kept: kept.largest)
        lines.append(f"E-87 {owner}: longest statement {longest.largest * 1000:.1f} ms ({longest.shape.text!r})")
    for line in lines:
        print(line)  # `pytest -s`
        job_summary(line)
    over = {call: max(ms) for call, ms in clock.ms.items() if max(ms) > BOUND_MS}
    assert not over, over
    slow = [kept for kept in statements if kept.largest * 1000 > BOUND_MS]
    assert not slow, slow
