"""E-87 / ADR-1191 for `task.capture` (ADR-2778): `POST /v1/device/operations` that captures the task of an entry, that
answers the open one, and the repetition of each answer within 100 ms, each single request and each statement, at a
volume beyond production's (where the table is new and empty).

The volume, seeded as marked fixture setup (`tests/platform/hub/statement_budget.py`): `TASKS` further tasks of the
scene's workgroup, half of them closed, each with the rows of its entry under `EPOCHS` epochs of the workgroup key, and
`OPEN` open ones captured by the measured task, one below its bound less the measured runs. Each measured request names
its entry under `EPOCHS` epochs. The figures go to the job summary and to the log (`test_task_todos_timing`).

Marked `timing`: CI runs it without the coverage tracer (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

from functools import partial

import pytest

from agent_hub.http import timing
from agent_hub.tasks.requests import MAX_OPEN_REPAIRS
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.operations.support import Ops, tag
from tests.platform.hub.operations.test_task_capture import _body
from tests.platform.hub.operations.test_task_todos_timing import BOUND_MS, REGISTER, V7, Clock
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet

RUNS = 20
TASKS = 50_000
EPOCHS = 8
OPEN = MAX_OPEN_REPAIRS - RUNS - 1
_TASKS = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, closed_at, created_at, state_at, last_activity_at,"
    f" number) SELECT {V7}, %(org)s, %(wg)s, %(owner)s, CASE WHEN i %% 2 = 0 THEN 'closed' ELSE 'idle' END,"
    " CASE WHEN i %% 2 = 0 THEN %(t0)s::timestamptz END, %(t0)s, %(t0)s, %(t0)s,"
    " (SELECT coalesce(max(number), 0) FROM hub.task WHERE org_id = %(org)s) + i"
    " FROM generate_series(1, %(count)s) i"
)
_ROWS = (
    "INSERT INTO hub.repair_task (wg_id, epoch, tag, task_id, asking_task_id, taken_at)"
    " SELECT t.wg_id, e, md5(t.id::text || e), t.id,"
    " CASE WHEN t.state = 'idle' AND t.k <= %(open)s * 2 THEN %(task)s::uuid ELSE t.id END, %(t0)s"
    " FROM (SELECT id, wg_id, state, row_number() OVER (PARTITION BY state ORDER BY id) * 2 AS k FROM hub.task"
    " WHERE wg_id = %(wg)s AND id <> %(task)s) t CROSS JOIN generate_series(1, %(epochs)s) e"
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
        "epochs": EPOCHS,
        "open": OPEN,
    }
    with statement_budget.fixture_setup("asking"), ops.hub.pool.connection() as connection:
        with connection.transaction():
            connection.execute(_TASKS, values)
            connection.execute(_ROWS, values)
        connection.execute("ANALYZE hub.task, hub.repair_task")
        counted = connection.execute(
            "SELECT count(*), count(DISTINCT task_id) FILTER (WHERE asking_task_id = %s) FROM hub.repair_task", (task,)
        ).fetchone()
    assert counted == (TASKS * EPOCHS, OPEN)
    return session


@pytest.mark.timing
def test_a_capture_answers_within_100_ms_at_volume(
    ops: Ops, asking: str, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    quiet(migrated_db, "hub.task", "hub.repair_task")  # the seed's checkpoints and autovacuum before the timed calls
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    clock = Clock()
    for run in range(RUNS):
        entry = [{"epoch": epoch, "tag": tag(f"entry {run} {epoch}")} for epoch in range(EPOCHS, 0, -1)]
        first, task = _body(ops, asking, entry)
        second, _other = _body(ops, asking, entry)
        for name, body in (("captured", first), ("open", second), ("captured again", first), ("open again", second)):
            answer = clock(f"{REGISTER} task.capture {name}", partial(ops.register, body))
            assert (answer["state"], answer["request_task_id"]) == ("accepted", task), name
    statements = [kept for kept in figures.snapshot().statements if kept.owner == REGISTER]
    longest = max(statements, key=lambda kept: kept.largest)
    lines = [
        f"E-87 {call}: {len(ms)} requests, slowest {max(ms):.1f} ms, median {sorted(ms)[len(ms) // 2]:.1f} ms"
        for call, ms in sorted(clock.ms.items())
    ]
    lines.append(f"E-87 task.capture: longest statement {longest.largest * 1000:.1f} ms ({longest.shape.text!r})")
    for line in lines:
        print(line)  # `pytest -s`
        job_summary(line)
    over = {call: max(ms) for call, ms in clock.ms.items() if max(ms) > BOUND_MS}
    assert not over, over
    assert longest.largest * 1000 <= BOUND_MS, longest
