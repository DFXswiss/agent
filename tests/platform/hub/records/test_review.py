"""U-HUB-records on PostgreSQL (docs/platform/pull-request-records.md, "What a review does with the list"; ADR-2294):
`agent_hub.records.review.store_review` in both states of the switch `finding_classes` (with `task_todos` on) - on, a
`task_todo` finding
opens a to-do of the task responsible for the pull request (`hub.core_pull.responsible_task`, kept by the database from
`hub.core_pull_task`) and a finding that names a done to-do opens it again; off, no to-do is opened and nothing is read
first; a merge blocker without its harm is refused in both states, through the storage functions.

Red on the old state: no function of the hub resolved the task of a review record's to-dos."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.features import FINDING_CLASSES, TASK_TODOS, Switches
from agent_hub.records import review as records_review
from agent_hub.records import store
from agent_hub.records.store import Finding
from tests.platform.hub.conftest import uuid7
from tests.platform.hub.records.test_store import NOW, NUMBER, Scene, counts, make_scene, raises, review, rows

ON = Switches("dev", frozenset({FINDING_CLASSES, TASK_TODOS}))
"""Findings open to-dos only while both switches are on (`records_review.classes`, ADR-2294 point 6)."""
OFF = Switches("dev", frozenset({TASK_TODOS}))
PULLS = 3000
"""The pull requests of the plan's table, the order of a large core repository."""


@pytest.fixture
def scene(writer: psycopg.Connection[Any]) -> Scene:
    """`test_store.scene`, with the task linked to the pull request as the one that created it."""
    found = make_scene(writer)
    link(writer, found, found.task)
    return found


def link(writer: psycopg.Connection[Any], scene: Scene, task: UUID, role: str = "created") -> None:
    writer.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, 'operation', %s)",
        (uuid7(), scene.org, scene.repo, NUMBER, task, uuid7(), role, NOW),
    )


def todo_tasks(writer: psycopg.Connection[Any], scene: Scene) -> list[UUID]:
    found = writer.execute(
        "SELECT task_id FROM hub.task_todo_item WHERE repo_id = %s AND number = %s ORDER BY id", (scene.repo, NUMBER)
    ).fetchall()
    return [row[0] for row in found]


def test_the_responsible_task_is_the_one_the_database_keeps(writer: psycopg.Connection[Any], scene: Scene) -> None:
    assert records_review.responsible(writer, review(scene)) == scene.task
    alone = make_scene(writer)
    assert records_review.responsible(writer, review(alone)) is None


def test_with_the_switch_on_a_to_do_finding_opens_a_to_do_of_the_responsible_task(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    found = records_review.store_review(
        writer, review(scene, Finding("task_todo"), Finding("hint"), Finding("task_todo")), switches=ON
    )
    assert len(found.opened) == 2
    assert todo_tasks(writer, scene) == [scene.task, scene.task]
    assert [row.todo for row in found.findings] == [found.opened[0], None, found.opened[1]]
    assert counts(writer, scene) == (2, 0, 2)  # open to-dos of the task, open merge blockers, to-dos left


def test_with_the_switch_on_the_to_dos_go_to_the_responsible_task_not_the_reviewers(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    """The giver of the record is another task (a reviewer's); its to-dos still go to the pull request's task."""
    reviewer = uuid7()
    writer.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " VALUES (%s, %s, %s, %s, 'working', %s, %s, %s)",
        (reviewer, scene.org, scene.wg, uuid7(), NOW, NOW, NOW),
    )
    given = Scene(scene.org, scene.wg, scene.repo, reviewer, scene.session)
    records_review.store_review(writer, review(given, Finding("task_todo")), switches=ON)
    assert todo_tasks(writer, scene) == [scene.task]


def test_with_the_switch_on_a_finding_opens_a_done_to_do_again(writer: psycopg.Connection[Any], scene: Scene) -> None:
    first = records_review.store_review(writer, review(scene, Finding("task_todo")), switches=ON)
    (todo,) = first.opened
    store.finish_todo(
        writer,
        scene.org,
        scene.task,
        todo,
        repo=scene.repo,
        number=NUMBER,
        head="a" * 40,
        session=scene.session,
        now=NOW,
    )
    again = records_review.store_review(writer, review(scene, Finding("task_todo", reopens=todo), run=2), switches=ON)
    assert (again.opened, again.reopened) == ([], [todo])
    state = writer.execute("SELECT state FROM hub.task_todo_item WHERE id = %s", (todo,)).fetchone()
    assert state is not None
    assert state[0] == "open"


def test_with_the_switch_on_a_reopen_of_a_to_do_the_responsible_task_does_not_own_is_not_found(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    """A review that names an unknown to-do, or a to-do of another task, to open again is refused `not_found` before
    its record is written (`records.store.insert_record`, #2303), also through the responsible task."""
    other = make_scene(writer)
    link(writer, other, other.task)
    (foreign,) = records_review.store_review(writer, review(other, Finding("task_todo")), switches=ON).opened
    before = rows(writer, "pull_record")
    for todo in (uuid7(), foreign):
        with raises("not_found"):
            records_review.store_review(writer, review(scene, Finding("task_todo", reopens=todo), run=2), switches=ON)
    assert rows(writer, "pull_record") == before


def test_with_the_switch_on_a_pull_request_without_a_responsible_task_opens_no_to_do(
    writer: psycopg.Connection[Any],
) -> None:
    alone = make_scene(writer)
    found = records_review.store_review(writer, review(alone, Finding("task_todo")), switches=ON)
    assert (found.opened, [row.todo for row in found.findings]) == ([], [None])
    assert todo_tasks(writer, alone) == []
    with raises("params_invalid", "finding"):
        records_review.store_review(writer, review(alone, Finding("task_todo", reopens=uuid7()), run=2), switches=ON)


def test_with_the_switch_off_no_to_do_is_opened_and_nothing_is_read_first(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    class Counting:
        """The writer connection, counting the statements of the responsible task."""

        asked = 0

        def execute(self, sql: str, params: Any = None) -> Any:
            if sql == records_review.RESPONSIBLE:
                Counting.asked += 1
            return writer.execute(sql, params)

        def transaction(self) -> Any:
            return writer.transaction()

    found = records_review.store_review(Counting(), review(scene, Finding("task_todo")), switches=OFF)
    assert (found.opened, Counting.asked) == ([], 0)
    assert todo_tasks(writer, scene) == []
    assert counts(writer, scene) == (0, 0, 0)
    with raises("params_invalid", "finding"):
        records_review.store_review(writer, review(scene, Finding("task_todo", reopens=uuid7()), run=2), switches=OFF)


@pytest.mark.parametrize("switches", [ON, OFF], ids=["on", "off"])
def test_a_merge_blocker_without_its_harm_is_refused_in_both_states(
    writer: psycopg.Connection[Any], scene: Scene, switches: Switches
) -> None:
    with raises("params_invalid", "harm_missing"):
        records_review.store_review(writer, review(scene, Finding("merge_blocker")), switches=switches)
    stored = records_review.store_review(
        writer, review(scene, Finding("merge_blocker", harm="data")), switches=switches
    )
    assert stored.findings[0].harm == "data"
    assert counts(writer, scene)[1] == 1  # the pull request's open merge blockers


def test_the_read_of_the_responsible_task_is_one_probe_of_the_key(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], scene: Scene
) -> None:
    """At the volume of a core repository: `PULLS` pull requests of the organization in the one repository, so its other
    indexes that begin with the organization or the repository match many rows. On an almost empty table every index
    costs the same and the plan says nothing."""
    writer.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, merged_at, class, counted, merge_ready, release, read_at, written_by)"
        " SELECT gen_random_uuid(), %s, %s, %s + n, 'Invented change ' || n, 'dev-one', false,"
        " CASE WHEN n %% 20 = 0 THEN 'open' ELSE 'merged' END, 'develop', 'feature/' || n, lpad(to_hex(n), 40, '0'),"
        " %s, %s, CASE WHEN n %% 20 = 0 THEN NULL ELSE %s::timestamptz END, 'waiting', true, false, false, %s,"
        " 'reconcile' FROM generate_series(1, %s) AS n",
        (scene.org, scene.repo, NUMBER, NOW, NOW, NOW, NOW, PULLS),
    )
    owner.execute("ANALYZE hub.core_pull")
    plan = "\n".join(
        str(row[0])
        for row in writer.execute("EXPLAIN " + records_review.RESPONSIBLE, (scene.repo, NUMBER, scene.org)).fetchall()
    )
    assert "core_pull_repo_id_number_key" in plan, plan
    assert "Seq Scan" not in plan, plan
