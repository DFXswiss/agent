"""U-HUB-profiles (`agent_hub.profiles.store.effective_many`, ADR-094 section 3, ADR-1191): the effective profiles of
many sessions are read in one statement for the sessions and one per level of the deepest chain of parents, whatever the
number of sessions, and every session gets the intersection of its own snapshot, every ancestor's and its task's -
also a session whose parent is named as well, a chain three levels deep, a main session of an orchestrator task (the
computed profile, left out with `computed` False) and a session without any snapshot (every right); an unknown session
is left out."""

from __future__ import annotations

from typing import Any, cast
from uuid import uuid4

from psycopg.types.json import Jsonb

from agent_hub.profiles import store
from agent_hub.profiles.model import BUILTIN, TASK_ORCHESTRATOR, Profile
from tests.platform.hub.tasks.support import Desk


class _Counted:
    """A connection that counts the statements run through it."""

    def __init__(self, connection: Any) -> None:
        self.connection = connection
        self.statements = 0

    def execute(self, *args: Any, **options: Any) -> Any:
        self.statements += 1
        return self.connection.execute(*args, **options)


def _child(desk: Desk, parent: str, depth: int, profile: Profile | None) -> str:
    session = str(uuid4())
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " agent_kind, agent_profile, created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, id, %s,"
        " 'requested', agent_kind, %s, created_at FROM hub.session WHERE id = %s",
        session,
        depth,
        None if profile is None else Jsonb(profile.as_json()),
        parent,
    )
    return session


def _profile(name: str, *operations: str, reads: str = "all") -> Profile:
    return Profile(name, frozenset(operations), reads)


def test_every_chain_is_read_level_by_level_and_intersected(desk: Desk) -> None:
    task, main = desk.started()
    on_task = _profile("development", "github.commit", "github.push", "test.run", "workvm.request")
    desk.execute("UPDATE hub.task SET agent_profile = %s WHERE id = %s", Jsonb(on_task.as_json()), task)
    first = _child(desk, main, 1, _profile("tester", "github.commit", "test.run", "workvm.request"))
    second = _child(desk, first, 2, None)  # takes what its parent has
    reviewer = _profile("reviewer", "test.run", "workvm.request", "github.push", reads="workgroup")
    third = _child(desk, second, 3, reviewer)
    plain_task, plain = desk.started()  # no snapshot anywhere: every right
    orchestrated_task, orchestrator = desk.started()
    desk.execute("UPDATE hub.task SET handling = 'orchestrator' WHERE id = %s", orchestrated_task)
    executor = _child(desk, orchestrator, 1, None)
    unknown = str(uuid4())
    named = [third, first, main, plain, orchestrator, executor, unknown, second]
    with desk.hub.pool.connection() as connection:
        counted = _Counted(connection)
        found = store.effective_many(cast(Any, counted), named)
        without = store.effective_many(connection, [orchestrator], computed=False)
    # the named sessions, then the parents of the deepest chain one level at a time: `second` is named, so its parent
    # `first` and their parents are known already; nothing above `main`
    assert counted.statements == 1
    assert unknown not in found
    assert found[main] == Profile("development", on_task.operations, "all")
    assert found[first] == Profile("tester", frozenset({"github.commit", "test.run", "workvm.request"}), "all")
    assert found[second] == found[first]
    assert found[third] == Profile("reviewer", frozenset({"test.run", "workvm.request"}), "workgroup")
    assert found[plain] is None
    assert found[orchestrator] == BUILTIN[TASK_ORCHESTRATOR]
    assert found[executor] is None  # the computed profile is never inherited
    assert without == {orchestrator: None}
    assert plain_task != orchestrated_task
    with desk.hub.pool.connection() as connection:
        alone = _Counted(connection)
        assert store.effective_many(cast(Any, alone), [third]) == {third: found[third]}
        assert store.effective(connection, third) == found[third]
    # `third` alone: its own row, then `second`, `first` and `main` one level each, then no further level
    assert alone.statements == 4


def test_no_session_reads_one_statement(desk: Desk) -> None:
    with desk.hub.pool.connection() as connection:
        counted = _Counted(connection)
        assert store.effective_many(cast(Any, counted), []) == {}
    assert counted.statements == 1
