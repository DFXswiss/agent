"""U-HUB-records on PostgreSQL (docs/platform/pull-request-records.md, migration `20261223134000_pull_records`): the
storage of `agent_hub.records.store` on the migrated schema - the closed lists equal the checks, every check and limit
(the 51st finding, the 201st open to-do, a merge blocker without its harm, a second review record of the same run and
head), the to-do transitions with the counts of the task and the pull request, every read by key or one index range
(the plans, ADR-1191); that nothing outside the storage names the new tables while the switches are off is checked by
`tests/platform/hub/records/test_record_readers.py`."""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, get_args
from uuid import UUID

import psycopg
import pytest

from agent_hub.errors import HubError
from agent_hub.records import lists, store
from agent_hub.records.store import Finding, NewRecord, Visual
from tests.platform.hub.conftest import HubDatabase, uuid7

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
HEAD, OTHER, DONE = "a" * 40, "b" * 40, "c" * 64
NUMBER = 7
VISUAL = Visual(base=OTHER, result="approved", defects=0, files=2, digest="e" * 64)
"""The clear facts of a visual review record at `HEAD` against `OTHER` (`store.insert_visual`)."""


@dataclass(frozen=True)
class Scene:
    org: UUID
    wg: UUID
    repo: UUID
    task: UUID
    session: UUID


@pytest.fixture
def scene(writer: psycopg.Connection[Any]) -> Scene:
    """A listed and coordinated core repository with an open pull request at `HEAD`, and a task with a session."""
    return make_scene(writer)


def make_scene(writer: psycopg.Connection[Any]) -> Scene:
    """`scene` of a new organization."""
    org, wg, repo, task, session = uuid7(), uuid7(), uuid7(), uuid7(), uuid7()
    writer.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (%s, %s, 'dfxswiss/agent', %s)",
        (repo, org, NOW),
    )
    writer.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, %s,"
        " 'Invented change', 'dev-one', false, 'open', 'develop', 'feature/x', %s, %s, %s, 'waiting', true, false,"
        " false, %s, 'reconcile')",
        (uuid7(), org, repo, NUMBER, HEAD, NOW, NOW, NOW),
    )
    writer.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " VALUES (%s, %s, %s, %s, 'working', %s, %s, %s)",
        (task, org, wg, uuid7(), NOW, NOW, NOW),
    )
    return Scene(org, wg, repo, task, session)


def review(scene: Scene, *findings: Finding, run: int = 1, head: str = HEAD, at: datetime = NOW) -> NewRecord:
    return NewRecord(
        org=scene.org,
        wg=scene.wg,
        repo=scene.repo,
        number=NUMBER,
        kind="review",
        head=head,
        session=scene.session,
        task=scene.task,
        at=at,
        run=run,
        passes=1,
        models=("model-one", "model-two"),
        findings=findings,
    )


def ci_facts(at: datetime) -> store.CiFacts:
    """The facts of a local CI run of one passed job that recorded its report at `at` (a record of kind `local_ci`)."""
    job = store.CiJob(job="pytest", outcome="pass", exit=0, duration_ms=1000, timeout_ms=600_000, digest="d" * 64)
    return store.CiFacts(base="e" * 40, ran_at=at, runner_version=None, private=True, omitted=None, jobs=(job,))


def other(scene: Scene, kind: str, at: datetime, head: str = HEAD) -> NewRecord:
    hub = kind in lists.HUB_KINDS
    return NewRecord(
        org=scene.org,
        wg=scene.wg,
        repo=scene.repo,
        number=NUMBER,
        kind=kind,
        head=head,
        session=None if hub else scene.session,
        task=None if hub else scene.task,
        at=at,
        ci=ci_facts(at) if kind == "local_ci" else None,
        release=store.Release("release_review", "pass", 0, "main") if kind == "release" else None,
    )


def counts(writer: psycopg.Connection[Any], scene: Scene) -> tuple[int, int, int]:
    """The task's open to-dos, the pull request's open merge blockers and to-dos left."""
    task = writer.execute("SELECT open_todos FROM hub.task WHERE id = %s", (scene.task,)).fetchone()
    pull = writer.execute(
        "SELECT open_blockers, todos_left FROM hub.core_pull WHERE repo_id = %s AND number = %s", (scene.repo, NUMBER)
    ).fetchone()
    assert task is not None
    assert pull is not None
    return int(task[0]), int(pull[0]), int(pull[1])


@contextmanager
def raises(code: str, reason: str | None = None) -> Iterator[None]:
    """The block is refused with `code` and the detail's `reason`."""
    with pytest.raises(HubError) as error:
        yield
    assert (error.value.code, (error.value.detail or {}).get("reason")) == (code, reason)


def rows(writer: psycopg.Connection[Any], table: str) -> int:
    found = writer.execute(f"SELECT count(*) FROM hub.{table}").fetchone()
    assert found is not None
    return int(found[0])


# ------------------------------------------------------------------------------------------------ the closed lists


@pytest.mark.parametrize(
    ("constraint", "values"),
    [
        ("pull_record_kind_check", lists.STORED_KINDS),
        ("pull_record_carried_proof", lists.CARRY_PROOFS),
        ("pull_record_comparison_proof_check", lists.CARRY_PROOFS),
        ("pull_record_comparison_reason_check", lists.CARRY_REASONS),
        ("pull_record_code_list", lists.RECORD_CODES),
        ("pull_finding_class_check", lists.FINDING_CLASSES),
        ("pull_finding_harm_check", lists.HARMS),
        ("pull_record_automerge_class_check", lists.AUTOMERGE_CLASSES),
        ("task_todo_item_origin_check", lists.TODO_ORIGINS),
        ("task_todo_item_state_check", get_args(lists.TodoState)),
    ],
)
def test_the_closed_lists_equal_the_checks(owner: psycopg.Connection[Any], constraint: str, values: tuple[str]) -> None:
    found = owner.execute("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = %s", (constraint,))
    (definition,) = found.fetchone() or ("",)
    assert tuple(re.findall(r"'([^']*)'::text", definition)) == values


def test_the_limits_equal_the_checks(owner: psycopg.Connection[Any]) -> None:
    definitions = dict(
        owner.execute(
            "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = ANY(%s)",
            (
                [
                    "pull_finding_position_check",
                    "pull_record_passes_check",
                    "pull_record_models_check",
                    "task_open_todos",
                ],
            ),
        ).fetchall()
    )
    assert f"<= {lists.MAX_FINDINGS}" in definitions["pull_finding_position_check"]
    assert f"<= {lists.MAX_PASSES}" in definitions["pull_record_passes_check"]
    assert f"<= {lists.MAX_LANES}" in definitions["pull_record_models_check"]
    assert f"<= {lists.MAX_OPEN_TODOS}" in definitions["task_open_todos"]


# ---------------------------------------------------------------------------------------------- a review record


def test_a_review_record_stores_its_findings_and_opens_its_todos(writer: psycopg.Connection[Any], scene: Scene) -> None:
    stored = store.insert_record(
        writer,
        review(
            scene, Finding("merge_blocker", "security"), Finding("task_todo"), Finding("hint"), Finding("task_todo")
        ),
        todo_task=scene.task,
    )
    record = stored.record
    assert (record.kind, record.run, record.passes, record.models) == ("review", 1, 1, ("model-one", "model-two"))
    assert record.counts == {"merge_blocker": 1, "task_todo": 2, "hint": 1}
    assert store.record(writer, scene.org, record.id) == record
    assert store.record(writer, uuid7(), record.id) is None
    assert [(row.position, row.cls, row.harm) for row in store.findings(writer, scene.org, record.id)] == [
        (1, "merge_blocker", "security"),
        (2, "task_todo", None),
        (3, "hint", None),
        (4, "task_todo", None),
    ]
    found = store.findings(writer, scene.org, record.id)
    assert [row.todo for row in found] == [None, stored.opened[0], None, stored.opened[1]]
    todos = store.todos_of_task(writer, scene.org, scene.task).rows
    assert [(todo.position, todo.origin, todo.record_position, todo.state) for todo in todos] == [
        (1, "review", 2, "open"),
        (2, "review", 4, "open"),
    ]
    assert all((todo.record, todo.repo, todo.number) == (record.id, scene.repo, NUMBER) for todo in todos)
    assert counts(writer, scene) == (2, 1, 2)
    # Review 2 of the head adds its merge blockers; a record of another head leaves the head's count alone
    store.insert_record(writer, review(scene, Finding("merge_blocker", "data"), run=2), todo_task=scene.task)
    assert counts(writer, scene) == (2, 2, 2)
    later = NOW + timedelta(seconds=1)
    store.insert_record(writer, review(scene, Finding("task_todo"), head=OTHER, at=later), todo_task=scene.task)
    assert counts(writer, scene) == (3, 2, 3)
    # the to-dos the pull request left, newest first: the newest record's first, then the first record's by finding
    left = store.todos_of_pull(writer, scene.org, scene.repo, NUMBER).rows
    assert [todo.record_position for todo in left] == [1, 4, 2]
    assert stored.record.api()["review"] == {
        "run": 1,
        "passes": 1,
        "models": ["model-one", "model-two"],
        "counts": {"merge_blocker": 1, "task_todo": 2, "hint": 1},
        "automerge_class": None,  # it confirms none
        "carried": None,  # a review of the head itself
    }
    assert found[0].api() == {
        "record_id": str(record.id),
        "position": 1,
        "class": "merge_blocker",
        "harm": "security",
        "todo_id": None,
    }


def test_a_record_without_a_responsible_task_opens_no_todo(writer: psycopg.Connection[Any], scene: Scene) -> None:
    stored = store.insert_record(writer, review(scene, Finding("task_todo")))
    assert (stored.opened, [row.todo for row in stored.findings]) == ([], [None])
    assert counts(writer, scene) == (0, 0, 0)
    assert rows(writer, "task_todo_item") == 0


def test_a_second_review_record_of_the_run_and_head_is_refused(writer: psycopg.Connection[Any], scene: Scene) -> None:
    store.insert_record(writer, review(scene, Finding("task_todo")), todo_task=scene.task)
    with raises("conflict", "review_recorded"):
        store.insert_record(writer, review(scene, Finding("task_todo")), todo_task=scene.task)
    assert (rows(writer, "pull_record"), rows(writer, "pull_finding"), rows(writer, "task_todo_item")) == (1, 1, 1)
    assert counts(writer, scene) == (1, 0, 1)
    store.insert_record(writer, review(scene, run=2), todo_task=scene.task)  # the other run of the head
    store.insert_record(writer, review(scene, head=OTHER), todo_task=scene.task)  # the run at another head
    # the database refuses it as well, also beside the storage
    with pytest.raises(psycopg.errors.UniqueViolation):
        writer.execute(
            "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at,"
            " run, passes, models, blockers, todos, hints) VALUES (%s, %s, %s, %s, %s, 'review', %s, %s, %s, %s, 1, 1,"
            " '{m}', 0, 0, 0)",
            (uuid7(), scene.org, scene.wg, scene.repo, NUMBER, HEAD, scene.session, scene.task, NOW),
        )
    # any number of records of the other kinds at a head
    for minute in range(3):
        store.insert_record(writer, other(scene, "notice", NOW + timedelta(minutes=minute)))
    assert rows(writer, "pull_record") == 6


def test_findings_beyond_fifty_and_a_merge_blocker_without_its_harm_are_refused(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    store.insert_record(writer, review(scene, *[Finding("hint")] * 50))
    with raises("params_invalid", "findings_limit"):
        store.insert_record(writer, review(scene, *[Finding("hint")] * 51, run=2))
    with raises("params_invalid", "harm_missing"):
        store.insert_record(writer, review(scene, Finding("merge_blocker"), run=2))
    with raises("params_invalid", "harm_missing"):
        store.insert_record(writer, review(scene, Finding("merge_blocker", "comfort"), run=2))
    with raises("params_invalid", "finding"):
        store.insert_record(writer, review(scene, Finding("hint", "build"), run=2))
    with raises("params_invalid", "finding"):
        store.insert_record(writer, review(scene, Finding("unknown"), run=2))
    assert (rows(writer, "pull_record"), rows(writer, "pull_finding")) == (1, 50)
    record = store.records_of_pull(writer, scene.org, scene.repo, NUMBER).rows[0].id
    finding = (
        "INSERT INTO hub.pull_finding (record_id, position, org_id, class, harm, todo_id) VALUES (%s, %s, %s, %s, %s,"
        " NULL)"
    )
    for position, cls, harm in (
        (51, "hint", None),
        (0, "hint", None),
        (60, "merge_blocker", None),
        (60, "hint", "data"),
    ):
        with pytest.raises(psycopg.errors.CheckViolation), writer.transaction():
            writer.execute(finding, (record, position, scene.org, cls, harm))


def test_the_review_facts_belong_to_a_review_and_a_hub_record_has_no_session(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    notice = store.insert_record(writer, other(scene, "notice", NOW)).record
    assert (notice.session, notice.run, notice.counts, notice.api()["review"]) == (None, None, None, None)
    for new, reason in (
        (NewRecord(**{**other(scene, "notice", NOW).__dict__, "findings": (Finding("hint"),)}), "review_facts"),
        (NewRecord(**{**other(scene, "local_ci", NOW).__dict__, "run": 1}), "review_facts"),
        (NewRecord(**{**other(scene, "closing", NOW).__dict__, "session": scene.session}), "giver"),
        (NewRecord(**{**review(scene).__dict__, "session": None}), "giver"),
        (NewRecord(**{**review(scene).__dict__, "passes": 6}), "review_facts"),
        (NewRecord(**{**review(scene).__dict__, "models": ()}), "review_facts"),
        (NewRecord(**{**review(scene).__dict__, "models": ("a b",)}), "review_facts"),
        (NewRecord(**{**review(scene).__dict__, "run": 3}), "review_facts"),
        (NewRecord(**{**review(scene).__dict__, "kind": "comment"}), "kind"),
        (NewRecord(**{**review(scene).__dict__, "head": "HEAD"}), "pull"),
    ):
        with raises("params_invalid", reason):
            store.insert_record(writer, new)
    statement = (
        "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run,"
        " passes, models, blockers, todos, hints) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
        " %s)"
    )
    base = [uuid7(), scene.org, scene.wg, scene.repo, NUMBER, "review", HEAD, scene.session, scene.task, NOW]
    for facts in (
        [2, 1, ["m"], 30, 20, 1],  # more than 50 findings
        [2, 6, ["m"], 0, 0, 0],  # more than five passes
        [2, 1, [], 0, 0, 0],  # no lane
        [2, 1, ["m"] * 9, 0, 0, 0],  # more than eight lanes
        [2, 1, ["a b"], 0, 0, 0],  # no model number
        [2, None, ["m"], 0, 0, 0],  # a review without its facts
    ):
        with pytest.raises(psycopg.errors.CheckViolation), writer.transaction():
            writer.execute(statement, [*base, *facts])
    hub_with_session = [uuid7(), scene.org, scene.wg, scene.repo, NUMBER, "closing", HEAD, scene.session, scene.task]
    with pytest.raises(psycopg.errors.CheckViolation), writer.transaction():
        writer.execute(statement, [*hub_with_session, NOW, None, None, None, None, None, None])


def test_the_auto_merge_class_is_one_of_the_list_and_belongs_to_a_review(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    """DFXswiss/agent#2425: a review record keeps the class it confirms, or none; the database refuses a class outside
    the closed list and a class on a record of another kind."""
    confirmed = store.insert_record(writer, NewRecord(**{**review(scene).__dict__, "automerge_class": "bugfix"}))
    assert confirmed.record.automerge_class == "bugfix"
    plain = store.insert_record(writer, review(scene, run=2)).record
    assert plain.automerge_class is None
    read = store.records_of_pull(writer, scene.org, scene.repo, NUMBER).rows
    assert {(record.run, record.automerge_class) for record in read} == {(1, "bugfix"), (2, None)}
    statement = (
        "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run,"
        " passes, models, blockers, todos, hints, automerge_class) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
        " %s, %s, %s, %s, %s, %s)"
    )
    base = [uuid7(), scene.org, scene.wg, scene.repo, NUMBER]
    review_facts = [scene.session, scene.task, NOW, 1, 1, ["m"], 0, 0, 0]
    none = [None] * 6
    for given, constraint in (
        (["review", HEAD, *review_facts, "refactor"], "pull_record_automerge_class_check"),
        (["notice", HEAD, scene.session, scene.task, NOW, *none, "bugfix"], "pull_record_automerge_class_review"),
        (["closing", HEAD, None, None, NOW, *none, "tests"], "pull_record_automerge_class_review"),
    ):
        with pytest.raises(psycopg.errors.CheckViolation) as refused, writer.transaction():
            writer.execute(statement, [*base, *given])
        assert refused.value.diag.constraint_name == constraint


def test_a_review_on_a_pull_request_the_hub_does_not_keep_is_not_found(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    new = NewRecord(**{**review(scene, Finding("task_todo")).__dict__, "number": NUMBER + 1})
    with raises("not_found"):
        store.insert_record(writer, new, todo_task=scene.task)
    assert (rows(writer, "pull_record"), rows(writer, "task_todo_item")) == (0, 0)
    assert counts(writer, scene) == (0, 0, 0)
    with raises("not_found"):
        store.insert_record(writer, review(scene, Finding("task_todo")), todo_task=uuid7())
    assert rows(writer, "pull_record") == 0


@pytest.mark.parametrize("kind", lists.RECORD_KINDS)
def test_a_record_of_any_kind_needs_the_pull_request_of_its_organization(
    writer: psycopg.Connection[Any], scene: Scene, kind: str
) -> None:
    """Every kind of record names a pull request the hub keeps for the record's organization: a missing pull request
    and a repository of another organization are `not_found`, and nothing is stored. A visual review record is stored
    by `insert_visual` with its clear facts (`VISUAL`)."""
    foreign = make_scene(writer)
    new = review(scene) if kind == "review" else other(scene, kind, NOW)

    def insert(record: NewRecord) -> str:
        if kind == "visual_review":
            return store.insert_visual(writer, record, VISUAL).kind
        return store.insert_record(writer, record).record.kind

    for changed in ({"number": NUMBER + 1}, {"repo": foreign.repo}):
        with raises("not_found"):
            insert(NewRecord(**{**new.__dict__, **changed}))
    assert rows(writer, "pull_record") == 0
    assert insert(new) == kind


def test_two_review_records_of_one_head_at_once_count_both(
    writer: psycopg.Connection[Any], migrated_db: HubDatabase, scene: Scene
) -> None:
    """Run 1 and run 2 of one head recorded at the same time: the second waits for the pull request's row and then
    counts the first's merge blocker, so the head has both."""
    started = threading.Event()
    failed: list[BaseException] = []

    def second() -> None:
        try:
            with migrated_db.connect(migrated_db.writer_role, autocommit=True) as other_connection:
                started.set()
                store.insert_record(other_connection, review(scene, Finding("merge_blocker", "data"), run=2))
        except BaseException as error:
            failed.append(error)

    with writer.transaction():
        store.insert_record(writer, review(scene, Finding("merge_blocker", "build"), run=1))
        thread = threading.Thread(target=second)
        thread.start()
        assert started.wait(10)
        time.sleep(0.5)  # the second record waits for the pull request's row this transaction holds
        assert thread.is_alive()
    thread.join(10)
    assert not failed, failed
    assert counts(writer, scene) == (0, 2, 0)


# --------------------------------------------------------------------------------------------- the to-do list


def test_a_todo_is_changed_only_through_its_task_and_organization(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    """The caller names the organization and the task of a to-do: another task or organization is `not_found`, and
    nothing changes."""
    foreign = make_scene(writer)
    todo = store.add_todo(writer, scene.org, scene.task, origin="order", now=NOW)
    sibling = uuid7()
    writer.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " VALUES (%s, %s, %s, %s, 'working', %s, %s, %s)",
        (sibling, scene.org, scene.wg, uuid7(), NOW, NOW, NOW),
    )
    for org, task in ((scene.org, sibling), (foreign.org, scene.task), (foreign.org, foreign.task)):
        with raises("not_found"):
            store.finish_todo(
                writer, org, task, todo.id, repo=scene.repo, number=NUMBER, head=HEAD, now=NOW, by=uuid7()
            )
        with raises("not_found"):
            store.drop_todo(writer, org, task, todo.id, by=uuid7(), now=NOW)
        with raises("not_found"):
            store.reopen_todo(writer, org, task, todo.id, now=NOW)
    with raises("not_found"):
        store.add_todo(writer, foreign.org, scene.task, origin="order", now=NOW)
    assert [(row.id, row.state) for row in store.todos_of_task(writer, scene.org, scene.task).rows] == [
        (todo.id, "open")
    ]
    assert counts(writer, scene)[0] == 1
    assert counts(writer, foreign)[0] == 0


def test_the_task_has_at_most_two_hundred_open_todos(writer: psycopg.Connection[Any], scene: Scene) -> None:
    writer.execute("UPDATE hub.task SET open_todos = 199 WHERE id = %s", (scene.task,))
    with raises("quota_exceeded", "open_todos_limit"):
        store.insert_record(writer, review(scene, Finding("task_todo"), Finding("task_todo")), todo_task=scene.task)
    assert (rows(writer, "pull_record"), rows(writer, "pull_finding"), rows(writer, "task_todo_item")) == (0, 0, 0)
    assert counts(writer, scene) == (199, 0, 0)
    store.insert_record(writer, review(scene, Finding("task_todo")), todo_task=scene.task)
    assert counts(writer, scene)[0] == 200
    with raises("quota_exceeded", "open_todos_limit"):
        store.add_todo(writer, scene.org, scene.task, origin="order", now=NOW)
    with pytest.raises(psycopg.errors.CheckViolation), writer.transaction():
        writer.execute("UPDATE hub.task SET open_todos = 201 WHERE id = %s", (scene.task,))
    # a to-do done makes room, and one opened again respects the limit
    (todo,) = store.todos_of_task(writer, scene.org, scene.task).rows
    store.finish_todo(
        writer,
        scene.org,
        scene.task,
        todo.id,
        repo=scene.repo,
        number=NUMBER,
        head=HEAD,
        now=NOW,
        session=scene.session,
    )
    added = store.add_todo(writer, scene.org, scene.task, origin="order", now=NOW)
    with raises("quota_exceeded", "open_todos_limit"):
        store.reopen_todo(writer, scene.org, scene.task, todo.id, now=NOW)
    assert store.todos_of_task(writer, scene.org, scene.task).rows[0].state == "done"
    store.drop_todo(writer, scene.org, scene.task, added.id, by=uuid7(), now=NOW)
    assert store.reopen_todo(writer, scene.org, scene.task, todo.id, now=NOW).state == "open"
    assert counts(writer, scene)[0] == 200


def test_done_dropped_and_open_again_keep_the_count(writer: psycopg.Connection[Any], scene: Scene) -> None:
    person, session = uuid7(), scene.session
    first = store.add_todo(writer, scene.org, scene.task, origin="order", now=NOW)
    second = store.add_todo(writer, scene.org, scene.task, origin="person", by=person, now=NOW)
    third = store.add_todo(writer, scene.org, scene.task, origin="session", session=session, now=NOW)
    assert [(todo.position, todo.origin, todo.state) for todo in (first, second, third)] == [
        (1, "order", "open"),
        (2, "person", "open"),
        (3, "session", "open"),
    ]
    assert counts(writer, scene)[0] == 3
    later = NOW + timedelta(minutes=1)
    done = store.finish_todo(
        writer, scene.org, scene.task, first.id, repo=scene.repo, number=8, head=DONE, now=later, by=person
    )
    assert (done.state, done.state_at, done.done_repo, done.done_number, done.done_head, done.done_by) == (
        "done",
        later,
        scene.repo,
        8,
        DONE,
        person,
    )
    assert done.api()["done"] == {
        "repo_id": str(scene.repo),
        "number": 8,
        "head_sha": DONE,
        "session_id": None,
        "by": str(person),
    }
    assert counts(writer, scene)[0] == 2
    with raises("conflict", "todo_state"):
        store.finish_todo(
            writer, scene.org, scene.task, first.id, repo=scene.repo, number=8, head=DONE, now=later, by=person
        )
    with raises("conflict", "todo_state"):
        store.drop_todo(writer, scene.org, scene.task, first.id, by=person, now=later)
    dropped = store.drop_todo(writer, scene.org, scene.task, second.id, by=person, now=later)
    assert (dropped.state, dropped.dropped_by) == ("dropped", person)
    assert counts(writer, scene)[0] == 1
    again = store.reopen_todo(writer, scene.org, scene.task, first.id, now=later)
    assert (again.state, again.done_repo, again.done_number, again.done_head, again.done_by) == (
        "open",
        None,
        None,
        None,
        None,
    )
    assert store.reopen_todo(writer, scene.org, scene.task, second.id, now=later).dropped_by is None
    with raises("conflict", "todo_state"):
        store.reopen_todo(writer, scene.org, scene.task, third.id, now=later)
    assert counts(writer, scene)[0] == 3
    with raises("not_found"):
        store.finish_todo(
            writer, scene.org, scene.task, uuid7(), repo=scene.repo, number=8, head=DONE, now=later, by=person
        )
    refused: tuple[tuple[str, UUID | None], ...] = (
        ("review", None),
        ("person", None),
        ("session", None),
        ("other", person),
    )
    for origin, by in refused:
        with raises("params_invalid", "origin"):
            store.add_todo(writer, scene.org, scene.task, origin=origin, now=NOW, by=by)
    with raises("params_invalid", "done"):
        store.finish_todo(writer, scene.org, scene.task, third.id, repo=scene.repo, number=8, head=DONE, now=later)
    with raises("not_found"):
        store.add_todo(writer, scene.org, uuid7(), origin="order", now=NOW)
    # every change of a state is kept (E-66), and no row is ever deleted
    kept = writer.execute(
        "SELECT count(*) FROM hub.row_history WHERE table_name = 'task_todo_item' AND op = 'update'"
    ).fetchone()
    assert kept == (4,)
    assert rows(writer, "task_todo_item") == 3


def test_the_checks_of_a_todo(writer: psycopg.Connection[Any], scene: Scene) -> None:
    statement = (
        "INSERT INTO hub.task_todo_item (id, org_id, wg_id, task_id, position, origin, record_id, record_position,"
        " repo_id, number, session_id, created_by, created_at, state, state_at, done_repo_id, done_number,"
        " done_head_sha, done_session_id, done_by, dropped_by)"
        " VALUES (%s, %s, %s, %s, %s, %s, NULL, NULL, NULL, NULL, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    )

    def todo(**values: Any) -> list[Any]:
        found: dict[str, Any] = {"position": 1, "origin": "order", "session": None, "by": None, "state": "open"}
        found |= values
        done: tuple[Any, ...] = found.get("done", (None,) * 5)
        return [
            uuid7(),
            scene.org,
            scene.wg,
            scene.task,
            found["position"],
            found["origin"],
            found["session"],
            found["by"],
            NOW,
            found["state"],
            NOW,
            *done,
            found.get("dropped"),
        ]

    writer.execute(statement, todo())
    for values in (
        {"position": 1},  # the position is taken
        {"position": 0},
        {"position": 2, "origin": "review"},  # a review to-do names its record and pull request
        {"position": 2, "origin": "person"},  # a person's to-do names the person
        {"position": 2, "origin": "session"},  # a session's to-do names the session
        {"position": 2, "state": "done"},  # done names the pull request and head
        {"position": 2, "state": "done", "done": (scene.repo, 8, DONE, None, None)},  # and who marked it
        {"position": 2, "done": (scene.repo, 8, DONE, scene.session, None)},  # open names nothing of it
        {"position": 2, "state": "dropped"},  # dropped names the person
        {"position": 2, "dropped": uuid7()},
        {"position": 2, "state": "gone"},
    ):
        with pytest.raises((psycopg.errors.CheckViolation, psycopg.errors.UniqueViolation)), writer.transaction():
            writer.execute(statement, todo(**values))


def test_two_findings_reopen_one_todo_and_a_close_finds_no_open_count(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    """Two findings of one record cannot reopen the same to-do, and a done or drop whose task counts no open to-do is
    refused; nothing changes in either case."""
    todo = store.add_todo(writer, scene.org, scene.task, origin="order", now=NOW)
    findings = (Finding("task_todo", reopens=todo.id), Finding("task_todo", reopens=todo.id))
    with raises("params_invalid", "finding"):
        store.insert_record(writer, review(scene, *findings), todo_task=scene.task)
    assert (rows(writer, "pull_record"), rows(writer, "pull_finding")) == (0, 0)
    writer.execute("UPDATE hub.task SET open_todos = 0 WHERE id = %s", (scene.task,))
    with raises("conflict", "todo_state"):
        store.finish_todo(
            writer, scene.org, scene.task, todo.id, repo=scene.repo, number=NUMBER, head=HEAD, now=NOW, by=uuid7()
        )
    with raises("conflict", "todo_state"):
        store.drop_todo(writer, scene.org, scene.task, todo.id, by=uuid7(), now=NOW)
    assert [(row.id, row.state) for row in store.todos_of_task(writer, scene.org, scene.task).rows] == [
        (todo.id, "open")
    ]
    assert counts(writer, scene)[0] == 0


def test_a_review_finding_opens_a_done_todo_again(writer: psycopg.Connection[Any], scene: Scene) -> None:
    claimed = store.add_todo(writer, scene.org, scene.task, origin="order", now=NOW)
    store.finish_todo(
        writer,
        scene.org,
        scene.task,
        claimed.id,
        repo=scene.repo,
        number=NUMBER,
        head=HEAD,
        now=NOW,
        session=scene.session,
    )
    assert counts(writer, scene) == (0, 0, 0)
    stored = store.insert_record(
        writer, review(scene, Finding("task_todo", reopens=claimed.id), Finding("task_todo")), todo_task=scene.task
    )
    assert stored.reopened == [claimed.id]
    assert [row.todo for row in stored.findings] == [claimed.id, stored.opened[0]]
    assert [(todo.id, todo.state) for todo in store.todos_of_task(writer, scene.org, scene.task).rows] == [
        (claimed.id, "open"),
        (stored.opened[0], "open"),
    ]
    assert counts(writer, scene) == (2, 0, 1)
    # an open to-do is no done one, and a hint opens nothing again
    with raises("conflict", "todo_state"):
        store.insert_record(
            writer, review(scene, Finding("task_todo", reopens=claimed.id), run=2), todo_task=scene.task
        )
    with raises("params_invalid", "finding"):
        store.insert_record(writer, review(scene, Finding("hint", reopens=claimed.id), run=2), todo_task=scene.task)
    with raises("params_invalid", "finding"):
        store.insert_record(writer, review(scene, Finding("task_todo", reopens=claimed.id), run=2))
    assert counts(writer, scene) == (2, 0, 1)


def history(writer: psycopg.Connection[Any]) -> int:
    """The kept changes of to-dos (`task_todo_item_history`)."""
    found = writer.execute("SELECT count(*) FROM hub.row_history WHERE table_name = 'task_todo_item'").fetchone()
    assert found is not None
    return int(found[0])


def done_todo(writer: psycopg.Connection[Any], scene: Scene, task: UUID) -> UUID:
    """A done to-do of `task` of the organization of `scene`."""
    todo = store.add_todo(writer, scene.org, task, origin="order", now=NOW)
    store.finish_todo(writer, scene.org, task, todo.id, repo=scene.repo, number=NUMBER, head=HEAD, now=NOW, by=uuid7())
    return todo.id


def test_a_record_writes_no_todo_of_another_organization(writer: psycopg.Connection[Any], scene: Scene) -> None:
    """A record opens and reopens to-dos only of a task of its own organization: a task of another one is not found,
    and so is a to-do it names to open again that is missing or of another task or organization (docs/platform/
    pull-request-records.md, "Shapes"), read by its key before any to-do changes, so that to-do stays done and keeps
    no new change; an owned to-do that is not done is a conflict. Nothing of the record stays written."""
    foreign = make_scene(writer)
    theirs = done_todo(writer, foreign, foreign.task)
    sibling = uuid7()
    writer.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " VALUES (%s, %s, %s, %s, 'working', %s, %s, %s)",
        (sibling, scene.org, scene.wg, uuid7(), NOW, NOW, NOW),
    )
    of_sibling = done_todo(writer, scene, sibling)
    kept = history(writer)
    with raises("not_found"):
        store.insert_record(writer, review(scene, Finding("task_todo")), todo_task=foreign.task)
    with raises("not_found"):
        store.insert_record(writer, review(scene, Finding("task_todo", reopens=theirs)), todo_task=foreign.task)
    for named in (theirs, of_sibling, uuid7()):
        with raises("not_found"):
            store.insert_record(
                writer, review(scene, Finding("task_todo", reopens=named), Finding("task_todo")), todo_task=scene.task
            )
    assert (rows(writer, "pull_record"), rows(writer, "pull_finding"), rows(writer, "task_todo_item")) == (0, 0, 2)
    assert store.todos_of_task(writer, foreign.org, foreign.task).rows[0].state == "done"
    assert store.todos_of_task(writer, scene.org, sibling).rows[0].state == "done"
    assert history(writer) == kept
    assert counts(writer, scene) == (0, 0, 0)
    assert counts(writer, foreign) == (0, 0, 0)
    # the statement itself changes only a done to-do of the named task and organization
    found = writer.execute(
        store.REOPEN_DONE, {"now": NOW, "ids": [theirs, of_sibling], "task": scene.task, "org": scene.org}
    ).fetchall()
    assert (found, history(writer)) == ([], kept)
    # an owned to-do that is not done is found, and its state is the conflict
    mine = store.add_todo(writer, scene.org, scene.task, origin="order", now=NOW)
    with raises("conflict", "todo_state"):
        store.insert_record(writer, review(scene, Finding("task_todo", reopens=mine.id)), todo_task=scene.task)
    assert (rows(writer, "pull_record"), counts(writer, scene)) == (0, (1, 0, 0))


def test_a_refused_reopen_waits_for_no_lock_of_another_organization(
    writer: psycopg.Connection[Any], migrated_db: HubDatabase, scene: Scene
) -> None:
    """A done to-do of another organization that another transaction holds (FOR UPDATE) does not hold up a record
    that names it to open again: the refusal comes from a read by key without a lock, well within a lock timeout that
    a wait for the row would pass, and the update would not wait for it either."""
    foreign = make_scene(writer)
    theirs = done_todo(writer, foreign, foreign.task)
    with migrated_db.connect(migrated_db.writer_role) as holder:
        holder.execute("SELECT id FROM hub.task_todo_item WHERE id = %s FOR UPDATE", (theirs,))
        started = time.monotonic()
        with raises("not_found"), writer.transaction():
            writer.execute("SET LOCAL lock_timeout = '2s'")
            store.insert_record(writer, review(scene, Finding("task_todo", reopens=theirs)), todo_task=scene.task)
        with writer.transaction():
            writer.execute("SET LOCAL lock_timeout = '2s'")
            params = {"now": NOW, "ids": [theirs], "task": scene.task, "org": scene.org}
            assert writer.execute(store.REOPEN_DONE, params).fetchall() == []
        assert time.monotonic() - started < 2
        holder.rollback()
    assert store.todos_of_task(writer, foreign.org, foreign.task).rows[0].state == "done"
    assert rows(writer, "pull_record") == 0


def test_a_count_of_open_todos_does_not_mark_the_task_counters(writer: psycopg.Connection[Any], scene: Scene) -> None:
    """The kept task counters (migration `20261223094944_task_counts_kept`) mark a task only when its state, status or
    urgency changes (`hub.task_count_mark()`); a change of `open_todos` alone leaves `count_xid` as it was."""
    mark = "SELECT count_xid, state, status, urgency, open_todos FROM hub.task WHERE id = %s"
    before = writer.execute(mark, (scene.task,)).fetchone()
    assert before is not None
    todo = store.add_todo(writer, scene.org, scene.task, origin="order", now=NOW)
    store.insert_record(writer, review(scene, Finding("task_todo")), todo_task=scene.task)
    store.finish_todo(
        writer,
        scene.org,
        scene.task,
        todo.id,
        repo=scene.repo,
        number=NUMBER,
        head=HEAD,
        now=NOW,
        session=scene.session,
    )
    store.reopen_todo(writer, scene.org, scene.task, todo.id, now=NOW)
    store.drop_todo(writer, scene.org, scene.task, todo.id, by=uuid7(), now=NOW)
    after = writer.execute(mark, (scene.task,)).fetchone()
    assert after is not None
    assert (after[:4], after[4]) == (before[:4], 1)


def test_no_write_or_read_crosses_an_organization(writer: psycopg.Connection[Any], scene: Scene) -> None:
    """Every row a caller names by its ID belongs to the caller's organization: a task of another organization is
    not found also at its limit of open to-dos, a to-do is done only by a pull request of a repository of the
    organization, a record names a giver's task of it, and every read answers only the organization's rows."""
    foreign = make_scene(writer)
    writer.execute("UPDATE hub.task SET open_todos = 200 WHERE id = %s", (foreign.task,))
    with raises("not_found"):
        store.add_todo(writer, scene.org, foreign.task, origin="order", now=NOW)
    with raises("not_found"):
        store.insert_record(writer, review(scene, Finding("task_todo")), todo_task=foreign.task)
    with raises("not_found"):
        store.insert_record(writer, NewRecord(**{**review(scene).__dict__, "task": foreign.task}))
    assert (rows(writer, "pull_record"), rows(writer, "pull_finding"), rows(writer, "task_todo_item")) == (0, 0, 0)
    assert counts(writer, foreign)[0] == 200
    todo = store.add_todo(writer, scene.org, scene.task, origin="order", now=NOW)
    with raises("not_found"):
        store.finish_todo(
            writer, scene.org, scene.task, todo.id, repo=foreign.repo, number=NUMBER, head=HEAD, now=NOW, by=uuid7()
        )
    with raises("not_found"):
        store.finish_todo(
            writer, scene.org, scene.task, todo.id, repo=uuid7(), number=NUMBER, head=HEAD, now=NOW, by=uuid7()
        )
    assert [(row.id, row.state) for row in store.todos_of_task(writer, scene.org, scene.task).rows] == [
        (todo.id, "open")
    ]
    assert counts(writer, scene)[0] == 1
    stored = store.insert_record(writer, review(scene, Finding("task_todo")), todo_task=scene.task)
    assert store.records_of_pull(writer, foreign.org, scene.repo, NUMBER).rows == []
    assert store.head_records(writer, foreign.org, scene.repo, NUMBER, HEAD) == []
    assert store.findings(writer, foreign.org, stored.record.id) == []
    assert store.todos_of_task(writer, foreign.org, scene.task).rows == []
    assert store.todos_of_pull(writer, foreign.org, scene.repo, NUMBER).rows == []
    assert store.record(writer, foreign.org, stored.record.id) is None


def test_a_todo_under_the_id_its_caller_names(writer: psycopg.Connection[Any], scene: Scene) -> None:
    """A person's to-do keeps the ID its text was sealed under, a session's the ID of its operation: the same ID again
    is `conflict` (`todo_exists`) and changes neither the list nor the count; `todo` and `open_todos` read by key and
    answer nothing for another organization."""
    foreign = make_scene(writer)
    named, person = uuid7(), uuid7()
    todo = store.add_todo(writer, scene.org, scene.task, origin="person", by=person, now=NOW, todo_id=named)
    assert (todo.id, todo.position, todo.created_by) == (named, 1, person)
    with raises("conflict", "todo_exists"):
        store.add_todo(writer, scene.org, scene.task, origin="session", session=scene.session, now=NOW, todo_id=named)
    with raises("conflict", "todo_exists"):
        store.add_todo(writer, foreign.org, foreign.task, origin="order", now=NOW, todo_id=named)
    assert [row.id for row in store.todos_of_task(writer, scene.org, scene.task).rows] == [named]
    assert (store.open_todos(writer, scene.org, scene.task), store.open_todos(writer, foreign.org, foreign.task)) == (
        1,
        0,
    )
    assert store.todo(writer, scene.org, named) == todo
    assert store.todo(writer, foreign.org, named) is None
    assert store.todo(writer, scene.org, uuid7()) is None
    assert store.open_todos(writer, foreign.org, scene.task) is None
    assert store.open_todos(writer, scene.org, uuid7()) is None


def test_the_todos_of_an_order_of_a_new_task(writer: psycopg.Connection[Any], scene: Scene) -> None:
    """The to-dos a task's creation carries (`add_order_todos`) take positions 1 to n in their order, origin `order`,
    the signing author as `created_by`, the ID of each text's event as `text_event_id` and the task's count;
    `order_todos` reads the pairs back by position. An empty list or one above `MAX_ORDER_TODOS` is refused before
    anything is written, an ID that exists already is `conflict` (`todo_exists`) and nothing of the call stays, a task
    of another organization is `not_found`."""
    signer, foreign = uuid7(), make_scene(writer)
    pairs = [(uuid7(), uuid7()) for _ in range(3)]
    store.add_order_todos(writer, scene.org, scene.task, pairs, by=signer, now=NOW)
    rows_found = store.todos_of_task(writer, scene.org, scene.task).rows
    assert [(row.id, row.position, row.origin, row.created_by, row.state) for row in rows_found] == [
        (todo, position, "order", signer, "open") for position, (todo, _) in enumerate(pairs, start=1)
    ]
    assert (store.order_todos(writer, scene.task), counts(writer, scene)[0]) == (pairs, 3)
    for refused in ([], [(uuid7(), uuid7()) for _ in range(lists.MAX_ORDER_TODOS + 1)]):
        with raises("params_invalid", "order_todos_limit"):
            store.add_order_todos(writer, foreign.org, foreign.task, refused, by=signer, now=NOW)
    with raises("conflict", "todo_exists"):
        store.add_order_todos(writer, foreign.org, foreign.task, [(uuid7(), uuid7()), pairs[1]], by=signer, now=NOW)
    with raises("not_found"):
        store.add_order_todos(writer, scene.org, foreign.task, [(uuid7(), uuid7())], by=signer, now=NOW)
    assert (store.order_todos(writer, foreign.task), counts(writer, foreign)[0], rows(writer, "task_todo_item")) == (
        [],
        0,
        3,
    )
    many = [(uuid7(), uuid7()) for _ in range(lists.MAX_ORDER_TODOS)]
    store.add_order_todos(writer, foreign.org, foreign.task, many, by=signer, now=NOW)
    assert store.order_todos(writer, foreign.task) == many


def test_every_answer_of_a_todo_names_the_text_event_of_an_order(writer: psycopg.Connection[Any], scene: Scene) -> None:
    """`text_event_id`, a column of the to-do's row (`TODO_COLUMNS`), is the event an order's creation stored for a
    to-do of origin `order` - in the list, by key and in the answer of a write, also after a reopen - and null for a
    person's, a session's and a review's to-do."""
    person = uuid7()
    order, event = uuid7(), uuid7()
    store.add_order_todos(writer, scene.org, scene.task, [(order, event)], by=person, now=NOW)
    written = [
        store.add_todo(writer, scene.org, scene.task, origin="person", by=person, now=NOW),
        store.add_todo(writer, scene.org, scene.task, origin="session", session=scene.session, now=NOW),
    ]
    store.insert_record(writer, review(scene, Finding("task_todo")), todo_task=scene.task)
    listed = store.todos_of_task(writer, scene.org, scene.task).rows
    assert [(todo.origin, todo.api()["text_event_id"]) for todo in listed] == [
        ("order", str(event)),
        ("person", None),
        ("session", None),
        ("review", None),
    ]
    assert [todo.api()["text_event_id"] for todo in written] == [None, None]
    found = store.todo(writer, scene.org, order)
    assert found is not None
    assert found.text_event == event
    dropped = store.drop_todo(writer, scene.org, scene.task, order, by=person, now=NOW)
    assert dropped.api()["text_event_id"] == str(event)
    reopened = store.reopen_todo(writer, scene.org, scene.task, order, now=NOW)
    assert (reopened.state, reopened.api()["text_event_id"]) == ("open", str(event))  # a reopen keeps the event


# ------------------------------------------------------------------------------------------------------- reads


def test_the_records_of_a_head_and_of_a_pull_request(writer: psycopg.Connection[Any], scene: Scene) -> None:
    second = store.insert_record(writer, review(scene, run=2, at=NOW)).record
    first = store.insert_record(writer, review(scene, run=1, at=NOW + timedelta(seconds=1))).record
    older = store.insert_record(writer, other(scene, "local_ci", NOW)).record
    newer = store.insert_record(writer, other(scene, "local_ci", NOW + timedelta(seconds=2))).record
    notice = store.insert_record(writer, other(scene, "notice", NOW)).record
    store.insert_record(writer, other(scene, "release", NOW, head=OTHER))
    found = store.head_records(writer, scene.org, scene.repo, NUMBER, HEAD)
    assert [record.id for record in found] == [first.id, second.id, newer.id, notice.id]
    assert older.id not in [record.id for record in found]
    assert store.head_records(writer, scene.org, scene.repo, NUMBER, "d" * 40) == []
    for minute in range(46):
        store.insert_record(writer, other(scene, "notice", NOW + timedelta(minutes=minute + 1)))
    page = store.records_of_pull(writer, scene.org, scene.repo, NUMBER)
    assert (len(page.rows), page.next is not None) == (lists.PAGE, True)
    assert page.rows[0].at == NOW + timedelta(minutes=46)
    rest = store.records_of_pull(writer, scene.org, scene.repo, NUMBER, before=page.next)
    assert (len(rest.rows), rest.next) == (2, None)
    assert {record.id for record in [*page.rows, *rest.rows]} >= {first.id, second.id, older.id, newer.id}
    assert len({record.id for record in [*page.rows, *rest.rows]}) == lists.PAGE + 2


def test_the_todos_of_a_task_and_of_a_pull_request_by_page(writer: psycopg.Connection[Any], scene: Scene) -> None:
    for _ in range(lists.PAGE):
        store.add_todo(writer, scene.org, scene.task, origin="order", now=NOW)
    stored = store.insert_record(writer, review(scene, *[Finding("task_todo")] * 2, run=2), todo_task=scene.task)
    page = store.todos_of_task(writer, scene.org, scene.task)
    assert ([todo.position for todo in page.rows], page.next) == (list(range(1, 51)), 50)
    rest = store.todos_of_task(writer, scene.org, scene.task, after=page.next)
    assert ([todo.position for todo in rest.rows], rest.next) == ([51, 52], None)
    # a smaller page, and the total over all pages: the highest position (#2825), none for a task without a to-do
    few = store.todos_of_task(writer, scene.org, scene.task, after=2, limit=10)
    assert ([todo.position for todo in few.rows], few.next) == (list(range(3, 13)), 12)
    assert (store.todos_total(writer, scene.task), store.todos_total(writer, uuid7())) == (52, 0)
    # the page reads the run of each to-do's review record with it (#2413); a to-do without a record has none
    assert {todo.run for todo in page.rows} == {None}
    assert [(todo.record, todo.run) for todo in rest.rows] == [(stored.record.id, 2)] * 2
    # a read of the pull request's to-dos reads no run, and no answer of a to-do names it
    assert {todo.run for todo in store.todos_of_pull(writer, scene.org, scene.repo, NUMBER).rows} == {None}
    assert "run" not in rest.rows[0].api()
    left = store.todos_of_pull(writer, scene.org, scene.repo, NUMBER)
    assert ([todo.id for todo in left.rows], left.next) == (stored.opened[::-1], None)
    assert (
        store.todos_of_pull(writer, scene.org, scene.repo, NUMBER, before=stored.opened[1]).rows[0].id
        == stored.opened[0]
    )
    api = left.rows[0].api()
    assert api["pull"] == {"repo_id": str(scene.repo), "number": NUMBER}
    assert (api["origin"], api["finding_position"], api["done"]) == ("review", 2, None)


class Explaining:
    """A connection that records the plan of every statement but an insert before it runs it."""

    def __init__(self, connection: psycopg.Connection[Any]) -> None:
        self.connection = connection
        self.plans: list[tuple[str, str]] = []

    def transaction(self) -> Any:
        return self.connection.transaction()

    def execute(self, query: str, params: Any = None) -> Any:
        if not query.startswith("INSERT"):
            plan = self.connection.execute("EXPLAIN " + query, params).fetchall()
            self.plans.append((query, "\n".join(row[0] for row in plan)))
        return self.connection.execute(query, params)


class Counting:
    """A connection that keeps every statement it runs."""

    def __init__(self, connection: psycopg.Connection[Any]) -> None:
        self.connection = connection
        self.statements: list[str] = []

    def execute(self, query: str, params: Any = None) -> Any:
        self.statements.append(query)
        return self.connection.execute(query, params)


def test_a_read_of_another_organization_walks_no_range(writer: psycopg.Connection[Any], scene: Scene) -> None:
    """The indexes of the ranges do not name the organization, so a read of another organization stops at the key of
    the row that owns the range: with hundreds of records at the head and hundreds of to-dos of the task and of the
    pull request, it runs that one lookup and answers nothing, and the organization's own read finds the rows."""
    stored = store.insert_record(writer, review(scene, Finding("task_todo"), Finding("hint")), todo_task=scene.task)
    writer.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, at) SELECT gen_random_uuid(),"
        " %s, %s, %s, %s, 'notice', %s, %s + n * interval '1 second' FROM generate_series(1, 400) AS n",
        (scene.org, scene.wg, scene.repo, NUMBER, HEAD, NOW),
    )
    writer.execute(
        "INSERT INTO hub.task_todo_item (id, org_id, wg_id, task_id, position, origin, record_id, record_position,"
        " repo_id, number, created_at, state, state_at) SELECT gen_random_uuid(), %s, %s, %s, n + 1, 'review', %s,"
        " 1 + n %% 50, %s, %s, %s, 'open', %s FROM generate_series(1, 400) AS n",
        (scene.org, scene.wg, scene.task, stored.record.id, scene.repo, NUMBER, NOW, NOW),
    )
    foreign = make_scene(writer)
    for org, repo, task, record_id in (
        (foreign.org, scene.repo, scene.task, stored.record.id),  # rows of another organization
        (scene.org, uuid7(), uuid7(), uuid7()),  # no such repository, task or record
    ):
        counting: Any = Counting(writer)
        cursor = (NOW, stored.record.id)
        assert store.records_of_pull(counting, org, repo, NUMBER) == store.Page([])
        assert store.records_of_pull(counting, org, repo, NUMBER, before=cursor) == store.Page([])
        assert store.head_records(counting, org, repo, NUMBER, HEAD) == []
        assert store.todos_of_pull(counting, org, repo, NUMBER) == store.Page([])
        assert store.todos_of_pull(counting, org, repo, NUMBER, before=stored.opened[0]) == store.Page([])
        assert store.todos_of_task(counting, org, task) == store.Page([])
        assert store.findings(counting, org, record_id) == []
        assert counting.statements == [store.REPO_ORG] * 5 + [store.TASK_ORG, store.RECORD_ORG]
    counting = Counting(writer)
    assert len(store.records_of_pull(counting, scene.org, scene.repo, NUMBER).rows) == lists.PAGE
    assert [record.kind for record in store.head_records(counting, scene.org, scene.repo, NUMBER, HEAD)] == [
        "review",
        "notice",
    ]
    assert len(store.todos_of_pull(counting, scene.org, scene.repo, NUMBER).rows) == lists.PAGE
    assert len(store.todos_of_task(counting, scene.org, scene.task).rows) == lists.PAGE
    assert [row.cls for row in store.findings(counting, scene.org, stored.record.id)] == ["task_todo", "hint"]
    assert counting.statements == [
        store.REPO_ORG,
        store.RECORDS_OF_PULL,
        store.TOTAL,
        store.REPO_ORG,
        store.HEAD_RECORDS,
        store.REPO_ORG,
        store.TODOS_OF_PULL,
        store.TASK_ORG,
        store.TODOS_OF_TASK,
        store.RECORD_ORG,
        store.FINDINGS,
    ]


def test_every_statement_reads_by_key_or_one_index_range(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], scene: Scene
) -> None:
    """ADR-1191: every read and every guarded write of the storage is served by an index in the order it needs - no
    scan of a table, no sort; no call of the hub runs them yet, so no call changes. The pull request has records of
    many earlier heads, the task many done to-dos and the organization many tasks, so the planner sees tables where the
    range of one head is small and the ranges of the task and of the organization are not: on an almost empty table
    every index costs the same and the plan says nothing."""
    writer.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, at) SELECT gen_random_uuid(),"
        " %s, %s, %s, %s, 'notice', lpad(to_hex(n), 40, '0'), %s FROM generate_series(1, 400) AS n",
        (scene.org, scene.wg, scene.repo, NUMBER, NOW - timedelta(days=1)),
    )
    writer.execute(
        "INSERT INTO hub.task_todo_item (id, org_id, wg_id, task_id, position, origin, session_id, created_at, state,"
        " state_at, done_repo_id, done_number, done_head_sha, done_session_id) SELECT gen_random_uuid(), %s, %s, %s, n,"
        " 'session', %s, %s, 'done', %s, %s, %s, %s, %s FROM generate_series(1, 400) AS n",
        (scene.org, scene.wg, scene.task, scene.session, NOW, NOW, scene.repo, NUMBER, HEAD, scene.session),
    )
    writer.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " SELECT gen_random_uuid(), %s, %s, gen_random_uuid(), 'working', %s, %s, %s FROM generate_series(1, 400)",
        (scene.org, scene.wg, NOW, NOW, NOW),
    )
    owner.execute("ANALYZE hub.pull_record, hub.task_todo_item, hub.task")
    with writer.transaction():
        for setting in ("enable_seqscan", "enable_bitmapscan"):
            writer.execute(f"SET LOCAL {setting} = off")
        explaining: Any = Explaining(writer)
        stored = store.insert_record(explaining, review(scene, Finding("task_todo")), todo_task=scene.task)
        todo = stored.opened[0]
        store.finish_todo(
            explaining, scene.org, scene.task, todo, repo=scene.repo, number=NUMBER, head=HEAD, now=NOW, by=uuid7()
        )
        store.insert_record(explaining, review(scene, Finding("task_todo", reopens=todo), run=2), todo_task=scene.task)
        store.drop_todo(explaining, scene.org, scene.task, todo, by=uuid7(), now=NOW)
        store.reopen_todo(explaining, scene.org, scene.task, todo, now=NOW)
        store.add_todo(explaining, scene.org, scene.task, origin="order", now=NOW)
        store.record(explaining, scene.org, stored.record.id)
        page = store.records_of_pull(explaining, scene.org, scene.repo, NUMBER)
        store.records_of_pull(explaining, scene.org, scene.repo, NUMBER, before=(page.rows[0].at, page.rows[0].id))
        cursor = (page.rows[0].at, page.rows[0].id)
        store.records_of_pull(explaining, scene.org, scene.repo, NUMBER, head=HEAD)
        store.records_of_pull(explaining, scene.org, scene.repo, NUMBER, before=cursor, head=HEAD)
        for place, head in ((None, None), (cursor, None), (None, HEAD), (cursor, HEAD)):
            store.records_of_pull(explaining, scene.org, scene.repo, NUMBER, before=place, head=head, oldest=True)
        store.head_records(explaining, scene.org, scene.repo, NUMBER, HEAD)
        store.findings(explaining, scene.org, stored.record.id)
        listed = store.todos_of_task(explaining, scene.org, scene.task, after=1)
        store.review_texts(explaining, scene.org, listed.rows)  # no review to-do on the page: no statement
        assert store.REVIEW_TEXTS not in {query for query, _ in explaining.plans}
        left = store.todos_of_pull(writer, scene.org, scene.repo, NUMBER)
        assert store.review_texts(explaining, scene.org, left.rows) == {}  # no operation gave the scene's record
        store.todos_of_pull(explaining, scene.org, scene.repo, NUMBER)
        store.todos_of_pull(explaining, scene.org, scene.repo, NUMBER, before=todo)
        store.todo(explaining, scene.org, todo)
        store.open_todos(explaining, scene.org, scene.task)
        store.order_todos(explaining, scene.task)
    statements = {query for query, _ in explaining.plans}
    turned = {statement for earlier in (False, True) for statement in store._OLDEST_PAGES[False, earlier][:2]}
    assert len(turned) == 4
    assert statements == {
        *turned,
        store.ORDER_TODOS,
        store.COUNT_OPEN,
        store.NEXT_POSITION,
        store.PULL_COUNTS,
        store.TODO_OF,
        store.LOCK_PULL,
        store.TASK_ORG,
        store.REPO_ORG,
        store.COUNT_CLOSED,
        store.FINISH,
        store.TODOS_OWNED,
        store.REOPEN_DONE,
        store.RECORD_ORG,
        store.DROP,
        store.REOPEN,
        store.RECORD,
        store.RECORDS_OF_PULL,
        store.RECORDS_OF_PULL_BEFORE,
        store.RECORDS_OF_EARLIER,
        store.RECORDS_OF_EARLIER_BEFORE,
        store.TOTAL,
        store.TOTAL_EARLIER,
        store.HEAD_RECORDS,
        store.FINDINGS,
        store.TODOS_OF_TASK,
        store.REVIEW_TEXTS,
        store.TODOS_OF_PULL,
        store.TODOS_OF_PULL_BEFORE,
        store.TODO,
        store.OPEN_TODOS,
    }
    expected = {
        **dict.fromkeys(turned, "pull_record_by_pull"),
        store.TODO: "task_todo_item_pkey",
        store.OPEN_TODOS: "task_pkey",
        store.NEXT_POSITION: "task_todo_item_position",
        store.PULL_COUNTS: "core_pull_repo_id_number_key",
        store.RECORDS_OF_PULL: "pull_record_by_pull",
        store.RECORDS_OF_PULL_BEFORE: "pull_record_by_pull",
        store.RECORDS_OF_EARLIER: "pull_record_by_pull",
        store.RECORDS_OF_EARLIER_BEFORE: "pull_record_by_pull",
        store.TOTAL: "pull_record_by_pull",
        store.TOTAL_EARLIER: "pull_record_head",
        store.HEAD_RECORDS: "pull_record_head",
        store.FINDINGS: "pull_finding_pkey",
        store.TODOS_OF_TASK: "task_todo_item_position",
        store.ORDER_TODOS: "task_todo_item_position",
        store.TODOS_OF_PULL: "task_todo_item_pull",
        store.TODOS_OF_PULL_BEFORE: "task_todo_item_pull",
        store.TODOS_OWNED: "task_todo_item_pkey",
        store.REOPEN_DONE: "task_todo_item_pkey",
        store.RECORD_ORG: "pull_record_pkey",
        store.TODO_OF: "task_todo_item_pkey",
        store.LOCK_PULL: "core_pull_repo_id_number_key",
        store.TASK_ORG: "task_pkey",
        store.REPO_ORG: "core_repo_pkey",
        store.RECORD: "pull_record_pkey",
        store.REVIEW_TEXTS: "operation_verdict",
    }
    for query, plan in explaining.plans:
        assert "Seq Scan" not in plan, plan
        assert "Sort" not in plan, plan
        assert "Index" in plan, plan
        if query in expected:
            assert expected[query] in plan, plan
    assert "pull_record_review" in dict(explaining.plans)[store.PULL_COUNTS]
    # the run of each to-do's record: one probe of the record's primary key per row of the page (#2413)
    assert "pull_record_pkey" in dict(explaining.plans)[store.TODOS_OF_TASK]
    assert "pull_record_pkey" in dict(explaining.plans)[store.REVIEW_TEXTS]


def test_a_review_row_comes_from_a_comment_or_a_record(writer: psycopg.Connection[Any], scene: Scene) -> None:
    """The existing writes of `hub.core_review` name a comment and stay valid; a row names exactly one source."""
    record = store.insert_record(writer, review(scene)).record
    statement = (
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, record_id, run, head_sha, result,"
        " defects, author, at, read_at) VALUES (%s, %s, %s, %s, %s, %s, 1, %s, 'no_defect', 0, 'someone', %s, %s)"
    )
    writer.execute(statement, (uuid7(), scene.org, scene.repo, NUMBER, 12, None, HEAD, NOW, NOW))
    writer.execute(statement, (uuid7(), scene.org, scene.repo, NUMBER, None, record.id, HEAD, NOW, NOW))
    for comment, source in ((None, None), (13, record.id)):
        with pytest.raises(psycopg.errors.CheckViolation), writer.transaction():
            writer.execute(statement, (uuid7(), scene.org, scene.repo, NUMBER, comment, source, HEAD, NOW, NOW))
    with pytest.raises(psycopg.errors.UniqueViolation), writer.transaction():
        writer.execute(statement, (uuid7(), scene.org, scene.repo, NUMBER, None, record.id, HEAD, NOW, NOW))
