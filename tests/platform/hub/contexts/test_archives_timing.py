"""ADR-1191, ADR-5806 step 4 (timing): the calls the final archives of subagents touch answer each request within the
maximum at the volume of a year with about 2,000 ended subagents per day in one organization.

The volume: `OTHERS` ended subagents of `TASKS` other tasks and `OWN` ended subagents of the read task, more than the
list answers (`LISTED`), each with its state and one complete archive of 256 KiB in `hub.context_object` - the rows the
quota of the archives counts, and so small that a year of them stays below it. The stored pieces are left out: no
measured statement reads the pieces of another object.

Measured around the hub app's whole ASGI stack (`monitorops.test_notices_timing._measure`), `CALLS` calls each after
`WARM` unmeasured ones:

- `GET /v1/tasks/{task}/contexts` with `LISTED` rows in `archives`, the most it answers;
- `PUT /v1/device/contexts/{object}/chunks/{index}` and `POST /v1/device/contexts/{object}/commit` of an archive and of
  a main session's checkpoint, with a piece as the runner seals it (256 KiB);
- `POST /v1/device/outbox` with the report `session.archive` of a subagent;
- `GET /v1/device/state` of the device all of them ran on, which looks for the newest checkpoint of the read task.

Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import itertools
import os
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from agent_hub.http import limits as rate
from tests.platform.hub.autofix.test_autofix_timing import ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.lists_volume import _TASKS, TASKS
from tests.platform.hub.contexts.support import Checkpoints, Sealed
from tests.platform.hub.contexts.test_archives import child_of, report
from tests.platform.hub.monitorops.test_notices_timing import _measure
from tests.platform.hub.quiet import quiet

OTHERS, OWN, LISTED = 730_000, 1_200, 1_000
SIZE = 256 * 1024
PIECE = 256 * 1024
SESSIONS_SQL = (
    "INSERT INTO hub.session SELECT r.* FROM hub.session s, generate_series(1, %(count)s) g,"
    " LATERAL jsonb_populate_record(NULL::hub.session, to_jsonb(s) || jsonb_build_object("
    "'id', ('0193b001-0000-7000-8000-' || lpad(to_hex(%(first)s + g), 12, '0'))::uuid,"
    " 'task_id', CASE WHEN %(own)s THEN s.task_id ELSE"
    " ('0193b000-0000-7000-8000-' || lpad(to_hex(1 + g %% %(tasks)s), 12, '0'))::uuid END,"
    " 'agent_path', (1000 + g)::text,"
    " 'created_at', s.created_at - make_interval(secs => g), 'ended_at', s.created_at,"
    " 'archive_state', 'complete', 'archive_unsaved', 3,"
    " 'archive_object_id', ('0193b002-0000-7000-8000-' || lpad(to_hex(%(first)s + g), 12, '0'))::uuid,"
    " 'archive_at', s.created_at)) r WHERE s.id = %(session)s"
)
"""Copies of the row of an ended subagent, in its own task or in the tasks of `lists_volume`, each with a path of its
own and a complete archive; the IDs are UUIDv7, counted on from `first`."""
OBJECTS_SQL = (
    "INSERT INTO hub.context_object SELECT r.* FROM hub.session s, hub.context_object o,"
    " LATERAL jsonb_populate_record(NULL::hub.context_object, to_jsonb(o) || jsonb_build_object("
    "'id', s.archive_object_id, 'task_id', s.task_id, 'session_id', s.id, 'size', %(size)s::bigint)) r"
    " WHERE o.id = %(object)s AND s.archive_state = 'complete' AND s.archive_object_id <> o.id"
)
SEEDED = ("hub.task", "hub.session", "hub.context_object", "hub.context_use")


def seed(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> tuple[str, str, str]:
    """The volume of the module docstring; the read task, its main session and a subagent that reports."""
    for kind in rate.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(rate.PER_MINUTE, kind, 10_000_000)
    task, parent = checkpoints.outbox.session()
    child = child_of(checkpoints, task, parent)
    first = checkpoints.saved(task, child)
    owner.execute(_TASKS, (TASKS, task))
    # the copies keep the path the statement gives them; the trigger would count the paths of a task for each row
    owner.execute("ALTER TABLE hub.session DISABLE TRIGGER session_agent_path")
    for first_id, count, own in ((0, OTHERS, False), (OTHERS, OWN, True)):
        numbers = {"first": first_id, "count": count, "tasks": TASKS}
        owner.execute(SESSIONS_SQL, {**numbers, "own": own, "session": child})
    owner.execute("ALTER TABLE hub.session ENABLE TRIGGER session_agent_path")
    owner.execute(OBJECTS_SQL, {"size": SIZE, "object": first.object_id})
    stored = checkpoints.outbox.desk.rows("SELECT sum(bytes) FROM hub.context_use WHERE archive")
    assert stored[0][0] >= (OTHERS + OWN) * SIZE
    return task, parent, child


@pytest.mark.timing
def test_the_calls_of_the_archives_answer_within_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, parent, child = seed(checkpoints, owner, monkeypatch)
    quiet(migrated_db, *SEEDED)
    sequence = itertools.count(1)
    sealed: dict[str, Sealed] = {}

    def listed() -> None:
        answer = ok(checkpoints.scene.reader.browser.get(f"/v1/tasks/{task}/contexts"))
        assert len(answer["archives"]) == LISTED

    def fresh(session: str) -> Callable[[], None]:
        def reset() -> None:
            sealed["next"] = checkpoints.seal(task, session, [os.urandom(PIECE)])

        return reset

    def piece(session: str) -> Callable[[], None]:
        def call() -> None:
            ok(checkpoints.put(sealed["next"].object_id, 0, session, sealed["next"].chunks[0]))

        return call

    def uploaded(session: str) -> Callable[[], None]:
        def reset() -> None:
            fresh(session)()
            piece(session)()

        return reset

    def commit() -> None:
        assert ok(checkpoints.commit(sealed["next"]))["replayed"] is False

    def told() -> None:
        taken = sealed["next"].object_id
        item = report(checkpoints, next(sequence), child, state="taken", unsaved=0, object_id=taken)
        assert [status for _, status, _ in checkpoints.outbox.statuses(item)] == ["ok"]

    def state() -> None:
        sessions = {row["session_id"] for row in ok(checkpoints.client().get("/v1/device/state"))["sessions"]}
        assert parent in sessions

    put, end = "PUT /v1/device/contexts/{object}/chunks/{index}", "POST /v1/device/contexts/{object}/commit"
    routes: dict[str, tuple[Callable[[], Any], Callable[[], Any]]] = {
        f"GET /v1/tasks/{{task}}/contexts ({LISTED} archives)": (listed, lambda: None),
        f"{put} (archive)": (piece(child), fresh(child)),
        f"{put} (checkpoint)": (piece(parent), fresh(parent)),
        f"{end} (archive)": (commit, uploaded(child)),
        f"{end} (checkpoint)": (commit, uploaded(parent)),
        "POST /v1/device/outbox (session.archive)": (told, fresh(child)),
        "GET /v1/device/state (after the archives)": (state, lambda: None),
    }
    bench: Any = checkpoints.outbox  # `_measure` reads its hub alone
    _measure(bench, monkeypatch, routes)
