"""U-HUB-sessions (`agent_hub.contexts.start_failures.overflowed_sessions_of`, V1, ADR-1191): the device state reads the
sessions of its tasks that failed `context_overflow` from the partial index `session_overflowed` (hub migration
`20261223025214_session_overflowed`), and every answer is the former one - the statement with the reason as a
parameter, which read every session of the tasks through `session_task` - and the one `overflowed_sessions` gives for
each task alone: no such session, one, several among sessions that ended otherwise and subagents, and more than
`MAX_REFUSED_SESSIONS`, of which the newest are named, oldest first. A prepared statement's generic plan reads the index
only because the statement names the reason as a constant."""

from __future__ import annotations

from typing import Any, LiteralString
from uuid import uuid4

from psycopg import sql

from agent_hub.contexts import start_failures
from agent_hub.db.arrays import uuid_array
from tests.platform.hub.tasks.support import Desk

FORMER_SQL = (
    "SELECT task_id::text, id::text FROM (SELECT task_id, id, created_at, row_number() OVER (PARTITION BY task_id"
    " ORDER BY created_at DESC, id DESC) AS n FROM hub.session WHERE task_id = ANY(%s::uuid[]) AND state = 'failed'"
    " AND state_reason = %s) newest WHERE n <= %s ORDER BY task_id, created_at, id"
)
"""The statement of `overflowed_sessions_of` before V1's repair (the reason a parameter)."""


def _sessions(desk: Desk, template: str, states: list[tuple[str, str | None]], *, depth: int = 0) -> None:
    """Sessions of the template's task, one per `(state, reason)`, each a second after the one before; `depth` 1 makes
    them subagents of the template."""
    for number, (state, reason) in enumerate(states, start=1):
        desk.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, parent_session_id,"
            " agent_path, state, state_reason, agent_kind, created_at, ended_at) SELECT %s, task_id, org_id, wg_id,"
            " owner_id, device_id, %s, CASE WHEN %s > 0 THEN id END, CASE WHEN %s > 0 THEN %s END, %s, %s, agent_kind,"
            " created_at + make_interval(secs => %s), created_at + make_interval(secs => %s) FROM hub.session"
            " WHERE id = %s",
            str(uuid4()),
            depth,
            depth,
            depth,
            str(number),
            state,
            reason,
            number,
            number,
            template,
        )


def _scene(desk: Desk) -> list[str]:
    """The tasks of the module docstring."""
    overflow = ("failed", start_failures.CONTEXT_OVERFLOW)
    tasks = []
    task, _first = desk.started()
    tasks.append(task)
    task, first = desk.started()
    _sessions(desk, first, [("stopped", None), overflow, ("failed", "agent_exited")])
    tasks.append(task)
    task, first = desk.started()
    _sessions(desk, first, [overflow, ("failed", "model_not_allowed"), overflow, ("stopped", None), overflow])
    _sessions(desk, first, [overflow, ("stopped", None)], depth=1)
    tasks.append(task)
    task, first = desk.started()
    _sessions(desk, first, [overflow] * (start_failures.MAX_REFUSED_SESSIONS + 2))
    tasks.append(task)
    return tasks


def _generic_plan(connection: Any, statement: str, params: tuple[tuple[Any, LiteralString], ...]) -> str:
    """The generic plan of `statement` prepared (as psycopg prepares a statement it ran often), with sequential scans
    off, so the plan names the index it can use; `params` are its parameters with their types."""
    numbered = statement
    for index in range(1, len(params) + 1):
        numbered = numbered.replace("%s", f"${index}", 1)
    with connection.transaction():
        connection.execute("SET LOCAL plan_cache_mode = force_generic_plan")
        connection.execute("SET LOCAL enable_seqscan = off")
        connection.execute(f"PREPARE overflowed_plan AS {numbered}")
        try:
            # a utility statement takes no parameters of the protocol: the values as literals
            arguments = sql.SQL(", ").join(
                sql.SQL("{}::{}").format(sql.Literal(value), sql.SQL(kind)) for value, kind in params
            )
            rows = connection.execute(sql.SQL("EXPLAIN EXECUTE overflowed_plan({})").format(arguments)).fetchall()
        finally:
            connection.execute("DEALLOCATE overflowed_plan")
    return "\n".join(str(row[0]) for row in rows)


def test_the_overflowed_sessions_of_the_tasks_equal_the_former_read_and_the_single_one(desk: Desk) -> None:
    tasks = _scene(desk)
    with desk.hub.pool.connection() as connection:
        found = start_failures.overflowed_sessions_of(connection, tasks)
        single = {task: start_failures.overflowed_sessions(connection, task) for task in tasks}
        former: dict[str, list[str]] = {task: [] for task in tasks}
        for task, session in connection.execute(
            FORMER_SQL, (uuid_array(tasks), start_failures.CONTEXT_OVERFLOW, start_failures.MAX_REFUSED_SESSIONS)
        ).fetchall():
            former[task].append(session)
    assert found == single == former
    assert [len(found[task]) for task in tasks] == [0, 1, 4, start_failures.MAX_REFUSED_SESSIONS]


def test_a_prepared_read_takes_the_partial_index(desk: Desk) -> None:
    tasks = _scene(desk)
    ids, limit = (uuid_array(tasks), "uuid[]"), (start_failures.MAX_REFUSED_SESSIONS, "int")
    with desk.hub.pool.connection() as connection:
        plan = _generic_plan(connection, start_failures.OVERFLOWED_OF_SQL, (ids, limit))
        former = _generic_plan(connection, FORMER_SQL, (ids, (start_failures.CONTEXT_OVERFLOW, "text"), limit))
    assert "session_overflowed" in plan, plan
    assert "session_overflowed" not in former, former
