"""U-HUB-sessions (timing, ADR-1191 section 6; Review 1 of #2041 at 98ae9ec): the task-row columns with the
coordinator's handed-back count (`agent_hub.sessions.rows.HANDED_BACK_SQL`, ADR-1417 addendum "The chosen default") at
a volume far above production's, measured beside the columns without the count. A file of its own: its volume takes
most of its part of the job `timing` (`tests/platform/timing_seconds.json`)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.coordinator import store
from agent_hub.db.pool import transaction
from agent_hub.sessions import rows
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.coordinator.test_coordinator import _on
from tests.platform.hub.coordinator.test_coordinator_timing import _timed
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet

KEPT = 20
"""Pull requests kept under each task's driver state's `others`."""
TASKS = 40_000
"""Tasks of the measured workgroup, each with the mode on (the handed-back count's timing test): the volume of
`docs/platform/hub-call-inventory.md` M56, far above the tasks production has in the mode."""
HANDED = 5
"""Pull requests handed back of each task, among `KEPT` kept under its driver state's `others`."""
PAGE = 200
"""The largest page of a task list (`limit=200`)."""


def _columns_before() -> str:
    """`rows.TASK_COLUMNS` without the handed-back count (`rows.HANDED_BACK_SQL`): the columns before the addendum "The
    chosen default", measured beside the columns with it (ADR-1191 section 6)."""
    assert rows.HANDED_BACK_SQL in rows.TASK_COLUMNS
    return rows.TASK_COLUMNS.replace(rows.HANDED_BACK_SQL, "jsonb_build_object()")


@pytest.mark.timing
def test_the_task_rows_with_the_handed_back_count_stay_below_100_ms(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """The task-row columns with the coordinator's handed-back count (`rows.HANDED_BACK_SQL`, Review 1 of #2041 at
    98ae9ec), behind every route that answers task rows: the workgroup's page of `PAGE` by rank (`tasks.read._by_rank`,
    with `rows.pr_links_join`), the page of `PAGE` newest first (`rows.task_rows`) and one task (`rows.tasks_json`),
    with `TASKS` tasks in the workgroup, each with the mode on and `KEPT` pull requests under its driver state's
    `others`, `HANDED` of them handed back. Each below 100 ms in every one of `CALLS` calls, with the columns before the
    count measured the same way for comparison (ADR-1191 section 6); the plan of the page by rank is printed."""
    template, _session_id = _on(ops)
    others = (
        "SELECT jsonb_object_agg(CASE WHEN n <= %s THEN 'link:1:' || lpad(n::text, 43, 'x')"
        " ELSE 'invented-org/invented-volume#' || n END,"
        " CASE WHEN n <= %s THEN jsonb_build_object('step', 'handed_back') ELSE jsonb_build_object('step', 'review_1')"
        " END) FROM generate_series(1, %s) n"
    )
    [(kept,)] = owner.execute(others, (HANDED, HANDED, KEPT)).fetchall()
    state = Jsonb({"step": "start", store.OTHERS: kept})
    owner.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", (state, template))
    owner.execute(
        "INSERT INTO hub.task SELECT (jsonb_populate_record(NULL::hub.task, to_jsonb(t) || jsonb_build_object('id',"
        " gen_random_uuid(), 'number', NULL, 'rank', NULL))).* FROM hub.task t, generate_series(2, %s) WHERE t.id = %s",
        (TASKS, template),
    )
    owner.execute(
        "INSERT INTO hub.task_mode SELECT (jsonb_populate_record(NULL::hub.task_mode, to_jsonb(m)"
        " || jsonb_build_object('task_id', t.id))).* FROM hub.task_mode m JOIN hub.task w ON w.id = m.task_id"
        " JOIN hub.task t ON t.wg_id = w.wg_id AND t.id <> w.id WHERE m.task_id = %s",
        (template,),
    )
    [(wg, count, handed)] = owner.execute(
        "SELECT w.wg_id, (SELECT count(*) FROM hub.task t WHERE t.wg_id = w.wg_id), (SELECT count(*) FROM"
        " hub.task_mode m JOIN hub.task t ON t.id = m.task_id WHERE t.wg_id = w.wg_id AND m.mode = 'coordinator')"
        " FROM hub.task w WHERE w.id = %s",
        (template,),
    ).fetchall()
    assert count >= TASKS
    assert handed >= TASKS  # the volume is there before the measurement
    quiet(migrated_db, "hub.task", "hub.task_mode")
    pool = ops.hub.pool
    ids = [str(row[0]) for row in owner.execute("SELECT id FROM hub.task WHERE wg_id = %s LIMIT 1", (wg,)).fetchall()]

    def by_rank(columns: str) -> str:
        """The page of `tasks.read._by_rank` (`order=rank`, the workgroup's list) with `columns`."""
        return (
            "WITH page AS MATERIALIZED (SELECT t.id, t.rank FROM hub.task t WHERE t.wg_id = %s ORDER BY t.rank"
            f" LIMIT %s) SELECT {columns} FROM page JOIN hub.task t ON t.id = page.id"
            f" {rows.pr_links_join('page', 'pl')} ORDER BY page.rank"
        )

    def read(statement: str, params: tuple[Any, ...], expected: int) -> Callable[[], None]:
        def call() -> None:
            with transaction(pool) as connection:
                found = connection.execute(statement, params).fetchall()
            assert len(found) == expected

        return call

    paged = rows.task_columns("pl")
    measured: list[tuple[str, Callable[[], None], Callable[[], None]]] = []
    for label, columns, page_columns in (
        ("before", _columns_before(), paged.replace(rows.HANDED_BACK_SQL, "jsonb_build_object()")),
        ("with the count", rows.TASK_COLUMNS, paged),
    ):
        newest = (
            f"SELECT {columns} FROM hub.task t WHERE t.wg_id = %s ORDER BY t.last_activity_at DESC, t.id DESC LIMIT %s"
        )
        one = f"SELECT t.id, {columns} FROM hub.task t WHERE t.id = ANY(%s::uuid[])"
        measured += [
            (f"page of {PAGE} by rank, {label}", read(by_rank(page_columns), (wg, PAGE), PAGE), lambda: None),
            (f"page of {PAGE} newest first, {label}", read(newest, (wg, PAGE), PAGE), lambda: None),
            (f"one task, {label}", read(one, (ids,), 1), lambda: None),
        ]
    with transaction(pool) as connection:
        plan = connection.execute(f"EXPLAIN (ANALYZE, BUFFERS) {by_rank(paged)}", (wg, PAGE)).fetchall()
        sample = connection.execute(
            f"SELECT {rows.TASK_COLUMNS} FROM hub.task t WHERE t.id = ANY(%s::uuid[])", (ids,)
        ).fetchall()
    print("\n" + "\n".join(str(line[0]) for line in plan))
    modes_at = len(rows.TASK_FIELDS) + 2  # the placement's device and VM, then the modes
    assert sample[0][modes_at][0]["handed_back"] == HANDED  # the count the routes answer
    _timed(tuple(measured))
