"""U-HUB-records take-over on PostgreSQL (ADR-5847, docs/platform/pull-request-records.md, "A repository that becomes
coordinated"): an open pull request the hub kept outside the core repositories keeps its task, its clean reviews, its
merge blockers and a person's wait once its repository is a listed coordinated core repository, and no condition of a
merge gets weaker by it: the repository is told by GitHub's ID and not by its name, a clean Review 2 the approval policy
does not count leaves its place free, and an `off` of a link without a name holds on. The job does nothing twice,
nothing outside its scope and nothing while its switches are off, and every read of its one search goes by an index
(ADR-1191). The approval policy is the shipped one in every test."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub import features, jobs
from agent_hub.automerge import admins, asked
from agent_hub.pulls import frames, handoff, signals
from agent_hub.pulls import reader as pull_reader
from agent_hub.pulls import store as pulls
from agent_hub.pulls import sync as core_list
from agent_hub.pulls.queue import DirtyQueue
from agent_hub.records import outside, outside_hold, store, takeover
from agent_hub.records.store import Finding
from tests.platform.hub.conftest import uuid7
from tests.platform.hub.records.test_decide import columns, reviews
from tests.platform.hub.records.test_store import HEAD, NOW, NUMBER, OTHER, Scene, make_scene, review

NAME = "dfxswiss/agent"
ON = features.Switches(
    "local",
    frozenset({features.RECORDS_DECIDE, features.PULL_RECORDS, features.PULL_RECORDS_ALL_REPOSITORIES}),
)
SEALED = "A" * 379
GITHUB_ID = 71
LATER = NOW + timedelta(minutes=5)


class Hub:
    """What the job takes of the hub: the writer's connection as its pool, the switches, the organization, a clock."""

    def __init__(self, writer: psycopg.Connection[Any], org: UUID, switches: features.Switches = ON) -> None:
        self.writer = writer
        self.now = NOW + timedelta(minutes=10)
        self.pool = SimpleNamespace(connection=self.connection)
        self.config = SimpleNamespace(features=switches, core_repos_org=str(org))

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection[Any]]:
        yield self.writer

    def clock(self) -> Any:
        return self.now


@pytest.fixture
def scene(writer: psycopg.Connection[Any]) -> Scene:
    """A core repository with an open pull request, and its row as a covered one with the same ID of GitHub."""
    made = make_scene(writer)
    writer.execute("UPDATE hub.core_repo SET github_id = %s WHERE id = %s", (GITHUB_ID, made.repo))
    writer.execute(
        "INSERT INTO hub.covered_repo (id, org_id, full_name, github_id, state, due_at, first_seen_at)"
        " VALUES (%s, %s, %s, %s, 'retired', %s, %s)",
        (uuid7(), made.org, NAME, GITHUB_ID, NOW, NOW),
    )
    return made


@pytest.fixture(autouse=True)
def _kept(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing a pass of another test kept."""
    monkeypatch.setattr(takeover, "KEPT", takeover.Kept())


@pytest.fixture(autouse=True)
def told(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    found: list[Any] = []
    monkeypatch.setattr(signals, "on_recorded", lambda name, ids: found.append((name, ids["number"])))
    monkeypatch.setattr(frames, "send", lambda orgs: found.append(("frame", list(orgs))))
    return found


def before(writer: psycopg.Connection[Any], scene: Scene, head: str = HEAD) -> UUID:
    """The row the hub kept of the pull request while its repository was no core repository."""
    with writer.transaction():
        outside.note(
            writer, org=scene.org, wg=scene.wg, task=scene.task, pull=(NAME, NUMBER), head=head, at=NOW, now=NOW
        )  # fmt: skip
    row = writer.execute("SELECT id FROM hub.pull_record_pull WHERE org_id = %s", (scene.org,)).fetchone()
    assert row is not None
    return UUID(str(row[0]))


def decided_model() -> str:
    """The model of Review 2 the shipped approval policy decides for the pull request's base."""
    model = pulls.review2_model(NAME, "develop")
    assert model is not None
    return model


def recorded(
    writer: psycopg.Connection[Any],
    scene: Scene,
    pull: UUID,
    *findings: Finding,
    run: int = 1,
    head: str = HEAD,
    at: datetime = NOW,
    model: str | None = None,
) -> store.Stored:
    """A review record given while the pull request was outside the core repositories, by the model the policy asks for
    unless `model` says another."""
    models = (model or (decided_model() if run == 2 else "model-one"),)
    given = replace(review(scene, *findings, run=run, head=head, at=at), repo=pull, outside=True, models=models)
    with writer.transaction():
        return store.insert_record(writer, given, todo_task=scene.task)


def waits(writer: psycopg.Connection[Any], scene: Scene, pull: UUID) -> None:
    """A person's open wait of the pull request, set while it was outside the core repositories."""
    writer.execute(
        "INSERT INTO hub.pull_person_wait (pull_id, org_id, login, set_at) VALUES (%s, %s, 'dev-two', %s)",
        (pull, scene.org, NOW),
    )


def involve(
    writer: psycopg.Connection[Any],
    scene: Scene,
    *,
    role: str = "created",
    source: str = "device",
    task: Any = None,
    at: datetime = NOW,
) -> UUID:
    """An involvement row of a task with the name of its link; its ID."""
    row, tag = uuid7(), uuid7().hex[:32] + "A" * 11
    writer.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " VALUES (%s, %s, 1, %s, %s, %s, %s, %s, %s, %s)",
        (row, scene.wg, tag, task or scene.task, scene.session, role, SEALED, at, at),
    )
    writer.execute(
        "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at)"
        " VALUES (%s, 1, %s, %s, %s, %s, %s, %s)",
        (scene.wg, tag, scene.org, NAME, NUMBER, source, NOW),
    )
    return row


def task_of(writer: psycopg.Connection[Any], scene: Scene) -> UUID:
    """A task of a person who is no admin."""
    task = uuid7()
    writer.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " VALUES (%s, %s, %s, %s, 'working', %s, %s, %s)",
        (task, scene.org, scene.wg, uuid7(), NOW, NOW, NOW),
    )
    return task


def admin(writer: psycopg.Connection[Any], scene: Scene) -> None:
    """The owner of the scene's task is an admin of the organization."""
    writer.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
        " SELECT org_id, owner_id, 'user', 'admin', 0 FROM hub.task WHERE id = %s",
        (scene.task,),
    )


def from_admin(writer: psycopg.Connection[Any], scene: Scene) -> bool:
    row = writer.execute(
        f"SELECT {admins.CORE} FROM hub.core_pull p WHERE p.repo_id = %s AND p.number = %s", (scene.repo, NUMBER)
    ).fetchone()
    assert row is not None
    return bool(row[0])


def ties(writer: psycopg.Connection[Any], scene: Scene) -> set[tuple[Any, ...]]:
    rows = writer.execute(
        "SELECT id, operation_id, task_id, session_id, role, source, pull_id FROM hub.core_pull_task"
        " WHERE repo_id = %s",
        (scene.repo,),
    ).fetchall()
    return {tuple(row) for row in rows}


def waiting(writer: psycopg.Connection[Any], scene: Scene) -> list[tuple[Any, ...]]:
    return writer.execute(
        "SELECT w.login, w.ended_at IS NULL FROM hub.pull_person_wait w JOIN hub.core_pull p ON p.id = w.pull_id"
        " WHERE p.repo_id = %s",
        (scene.repo,),
    ).fetchall()


# ---------------------------------------------------------------------------------------------- what is taken over


def test_a_finished_pull_request_is_finished_after_the_switch_over(
    writer: psycopg.Connection[Any], scene: Scene, told: list[Any]
) -> None:
    """Both clean reviews of the head and the admin's task count in the core as they did outside it, under the approval
    policy the repository ships."""
    pull = before(writer, scene)
    created = involve(writer, scene)
    pushed = involve(writer, scene, role="pushed")
    admin(writer, scene)
    recorded(writer, scene, pull)
    recorded(writer, scene, pull, Finding("hint"), run=2)
    assert not from_admin(writer, scene)
    assert reviews(writer, scene) == []

    hub = Hub(writer, scene.org)
    assert takeover.sweep(hub) == 1
    assert from_admin(writer, scene)
    assert ties(writer, scene) == {
        (created, created, scene.task, scene.session, "created", "operation", None),
        (pushed, pushed, scene.task, scene.session, "pushed", "operation", None),
    }
    assert columns(writer, scene)[:8] == (1, "no_defect", HEAD, True, 1, "no_defect", HEAD, decided_model())
    assert [row[:4] for row in reviews(writer, scene)] == [(1, HEAD, "no_defect", 0), (2, HEAD, "no_defect", 0)]
    copies = store.head_records(writer, scene.org, scene.repo, NUMBER, HEAD)
    assert [(one.run, one.at, one.session, one.task) for one in copies] == [
        (run, NOW, scene.session, scene.task) for run in (1, 2)
    ]
    assert told == [(signals.RECORDED, NUMBER), ("frame", [scene.org])]
    # a second pass finds nothing and tells nobody
    assert takeover.sweep(hub) == 0
    assert len(told) == 2
    assert len(reviews(writer, scene)) == 2


def test_a_merge_blocker_holds_on_and_its_to_do_is_not_opened_twice(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    pull = before(writer, scene)
    given = recorded(writer, scene, pull, Finding("merge_blocker", "security"), Finding("task_todo"))
    assert takeover.sweep(Hub(writer, scene.org)) == 1
    assert columns(writer, scene)[:4] == (1, "defects", HEAD, True)
    (copy,) = store.head_records(writer, scene.org, scene.repo, NUMBER, HEAD)
    assert copy.counts == {"merge_blocker": 1, "task_todo": 1, "hint": 0}
    assert [(row.cls, row.harm, row.todo) for row in store.findings(writer, scene.org, copy.id)] == [
        ("merge_blocker", "security", None),
        ("task_todo", None, given.opened[0]),
    ]
    counted = writer.execute(
        "SELECT t.open_todos, p.open_blockers, p.todos_left FROM hub.task t, hub.core_pull p"
        " WHERE t.id = %s AND p.repo_id = %s",
        (scene.task, scene.repo),
    ).fetchone()
    assert counted == (1, 1, 0)


@pytest.mark.parametrize("role", ["adopted", "pushed"])
def test_a_task_that_only_worked_on_it_is_tied_and_proves_no_creation(
    writer: psycopg.Connection[Any], scene: Scene, role: str
) -> None:
    """A session of the task can go on with the pull request as in a core repository; an admin's task proves nothing by
    it."""
    before(writer, scene)
    admin(writer, scene)
    row = involve(writer, scene, role=role)
    assert takeover.sweep(Hub(writer, scene.org)) == 1
    assert ties(writer, scene) == {(row, row, scene.task, scene.session, role, "operation", None)}
    assert not from_admin(writer, scene)


def test_a_review_of_an_older_head_decides_nothing_at_the_present_one(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    """The newest one is copied all the same: the comparison of a later head with the reviewed one starts from it
    (ADR-2930). One a newer review of its run follows can decide nothing any more and stays where it is."""
    pull = before(writer, scene, OTHER)
    recorded(writer, scene, pull, Finding("merge_blocker", "security"), head="c" * 40, at=NOW - timedelta(seconds=30))
    recorded(writer, scene, pull, head=OTHER)
    hub = Hub(writer, scene.org)
    assert takeover.sweep(hub) == 1
    assert takeover.sweep(hub) == 0
    assert [row[1] for row in reviews(writer, scene)] == [OTHER]
    assert not columns(writer, scene)[3]
    assert store.head_records(writer, scene.org, scene.repo, NUMBER, HEAD) == []


def test_a_persons_wait_is_kept_and_one_that_ended_is_not_opened_again(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    waits(writer, scene, before(writer, scene))
    hub = Hub(writer, scene.org)
    assert takeover.sweep(hub) == 1
    assert waiting(writer, scene) == [("dev-two", True)]
    writer.execute(
        "UPDATE hub.pull_person_wait w SET ended_at = %s, ended_by = %s FROM hub.core_pull p"
        " WHERE p.id = w.pull_id AND p.repo_id = %s",
        (NOW, uuid7(), scene.repo),
    )
    assert takeover.sweep(hub) == 0
    assert waiting(writer, scene) == [("dev-two", False)]


# ------------------------------------------------------------------------------------------ no condition gets weaker


def test_a_name_a_member_gave_proves_no_creation_but_speaks_against_one(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    before(writer, scene)
    admin(writer, scene)
    involve(writer, scene, source="member")
    hub = Hub(writer, scene.org)
    assert takeover.sweep(hub) == 0
    assert (ties(writer, scene), from_admin(writer, scene)) == (set(), False)
    # work a device named proves no creation either, so it brings none of a member's names along
    pushed = involve(writer, scene, role="pushed")
    assert takeover.sweep(hub) == 1
    assert ([row[0] for row in ties(writer, scene)], from_admin(writer, scene)) == ([pushed], False)
    other = task_of(writer, scene)
    involve(writer, scene, source="member", task=other)
    involve(writer, scene, source="member", role="pushed", task=other)
    involve(writer, scene)
    assert takeover.sweep(hub) == 1
    # every creation, but of a member's names nothing else
    assert sorted(row[4] for row in ties(writer, scene)) == ["created"] * 3 + ["pushed"]
    assert not from_admin(writer, scene)


def test_a_clean_review_2_the_policy_does_not_count_leaves_its_place_to_a_new_one(
    writer: psycopg.Connection[Any], scene: Scene, caplog: pytest.LogCaptureFixture
) -> None:
    """A copy would count for nothing and refuse the Review 2 the policy asks for, so the draft would strand."""
    pull = before(writer, scene)
    recorded(writer, scene, pull)
    recorded(writer, scene, pull, run=2, model="model-two")
    hub = Hub(writer, scene.org)
    with caplog.at_level(logging.INFO, logger="agent_hub.records"):
        assert [takeover.sweep(hub), takeover.sweep(hub)] == [1, 0]
    assert caplog.messages.count(takeover.ASIDE % (NAME, NUMBER, takeover.REVIEW2)) == 1
    assert [row[:3] for row in reviews(writer, scene)] == [(1, HEAD, "no_defect")]
    assert columns(writer, scene)[4:6] == (0, None)
    assert store.review_recorded(writer, scene.repo, NUMBER, HEAD, 2) is None
    with writer.transaction():
        fresh = store.insert_record(writer, replace(review(scene, run=2, at=LATER), models=(decided_model(),)))
        store.decide_review(writer, fresh, switches=ON, now=LATER)
    assert columns(writer, scene)[5:8] == ("no_defect", HEAD, decided_model())
    assert takeover.sweep(hub) == 0


def test_a_merge_blocker_of_a_review_2_holds_whatever_model_found_it(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    pull = before(writer, scene)
    recorded(writer, scene, pull, Finding("merge_blocker", "security"), run=2, model="model-two")
    assert takeover.sweep(Hub(writer, scene.org)) == 1
    (copy,) = store.head_records(writer, scene.org, scene.repo, NUMBER, HEAD)
    assert (copy.run, copy.counts) == (2, {"merge_blocker": 1, "task_todo": 0, "hint": 0})
    row = writer.execute("SELECT open_blockers FROM hub.core_pull WHERE repo_id = %s", (scene.repo,)).fetchone()
    assert row == (1,)


@pytest.mark.parametrize("change", ["github_id = NULL", "github_id = 72", "full_name = 'dfxswiss/former'"])
def test_a_repository_that_is_not_proven_the_same_takes_nothing_over(
    writer: psycopg.Connection[Any], scene: Scene, caplog: pytest.LogCaptureFixture, change: str
) -> None:
    """A name alone proves no repository: without GitHub's ID of the covered one, with another or without its row no
    task of an admin and no review counts."""
    pull = before(writer, scene)
    recorded(writer, scene, pull)
    involve(writer, scene)
    waits(writer, scene, pull)
    admin(writer, scene)
    writer.execute(f"UPDATE hub.covered_repo SET {change} WHERE org_id = %s", (scene.org,))
    hub = Hub(writer, scene.org)
    with caplog.at_level(logging.INFO, logger="agent_hub.records"):
        assert [takeover.sweep(hub), takeover.sweep(hub)] == [0, 0]
    assert caplog.messages == [takeover.ASIDE % (NAME, NUMBER, takeover.IDENTITY)]
    assert (ties(writer, scene), reviews(writer, scene), waiting(writer, scene)) == (set(), [], [])
    assert not from_admin(writer, scene)
    caplog.clear()
    writer.execute(
        "UPDATE hub.covered_repo SET github_id = %s, full_name = %s WHERE org_id = %s", (GITHUB_ID, NAME, scene.org)
    )
    assert takeover.sweep(hub) == 1
    assert from_admin(writer, scene)
    # no event said so here, and that the pull request was left aside before is no excuse
    assert takeover.LOST % (NAME, NUMBER) in caplog.messages


def test_a_pull_request_written_before_the_first_read_of_its_repository_is_taken_over_by_that_read(
    writer: psycopg.Connection[Any], scene: Scene, caplog: pytest.LogCaptureFixture
) -> None:
    """A delivery finds a listed repository by its name, before GitHub's ID of it is known: the read that writes the ID
    says so, and the reader wakes the job (`tests/platform/hub/pulls/test_pull_reader.py`)."""
    recorded(writer, scene, before(writer, scene))
    writer.execute("UPDATE hub.core_repo SET github_id = NULL WHERE id = %s", (scene.repo,))
    hub = Hub(writer, scene.org)
    assert [takeover.sweep(hub), takeover.sweep(hub)] == [0, 0]
    (repo,) = [repo for repo in pulls.listed(writer) if repo.id == scene.repo]
    facts: dict[str, Any] = {"private": False, "default_branch": "develop", "open_issues": 0, "one_review_authors": ()}
    with writer.transaction():
        assert pulls.write_repo(writer, repo, github_id=GITHUB_ID, now=LATER, **facts).identified
    with writer.transaction():
        assert not pulls.write_repo(writer, repo, github_id=GITHUB_ID, now=LATER, **facts).identified
    outside_hold.wake_takeover()
    assert takeover.sweep(hub) == 1
    assert len(reviews(writer, scene)) == 1
    assert takeover.LOST % (NAME, NUMBER) not in caplog.messages


CHANGED = [
    pytest.param("UPDATE hub.covered_repo SET github_id = 72 WHERE org_id = %s", id="covered-id"),
    pytest.param("UPDATE hub.core_repo SET github_id = 72 WHERE org_id = %s", id="core-id"),
    pytest.param("UPDATE hub.covered_repo SET name_taken_at = now() WHERE org_id = %s", id="name"),
    pytest.param("UPDATE hub.core_pull SET created_at = now() WHERE org_id = %s", id="number"),
    pytest.param("UPDATE hub.core_pull SET state = 'closed' WHERE org_id = %s", id="closed"),
    pytest.param("UPDATE hub.core_repo SET coordinated = false WHERE org_id = %s", id="not-coordinated"),
]
"""What another writer can commit between the search and a write of the job: the pull request or its repository is
another one now, or none the hub decides."""


@pytest.mark.parametrize("change", CHANGED)
def test_a_pull_request_that_changed_after_the_search_is_left_aside_before_anything_is_written(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], scene: Scene, change: str
) -> None:
    pull = before(writer, scene)
    recorded(writer, scene, pull)
    involve(writer, scene)
    waits(writer, scene, pull)
    (item,) = takeover.find(writer, scene.org)
    assert (item.same, item.ties, item.waits, item.reviews) == (True, True, True, True)
    owner.execute(change, (scene.org,))
    assert takeover._take(Hub(writer, scene.org), scene.org, item) == takeover.Taken(aside=takeover.IDENTITY)
    assert (ties(writer, scene), reviews(writer, scene), waiting(writer, scene)) == (set(), [], [])


@pytest.mark.parametrize("change", CHANGED)
def test_a_pull_request_that_changed_after_its_ties_gets_no_copy_of_a_review(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], scene: Scene, change: str
) -> None:
    """The reviews have a transaction of their own, so it asks again under the lock of the pull request's row."""
    recorded(writer, scene, before(writer, scene))
    (item,) = takeover.find(writer, scene.org)
    owner.execute(change, (scene.org,))
    with writer.transaction():
        done = takeover._reviews(writer, scene.org, item, switches=ON, now=LATER)
    assert done == takeover.Taken(aside=takeover.IDENTITY)
    assert (reviews(writer, scene), store.head_records(writer, scene.org, scene.repo, NUMBER, HEAD)) == ([], [])


def test_a_pull_request_of_another_organization_or_without_its_row_gets_no_copy_of_a_review(
    writer: psycopg.Connection[Any], scene: Scene
) -> None:
    recorded(writer, scene, before(writer, scene))
    (item,) = takeover.find(writer, scene.org)
    for org, asked_for in ((uuid7(), item), (scene.org, replace(item, number=NUMBER + 1))):
        with writer.transaction():
            assert takeover._reviews(writer, org, asked_for, switches=ON, now=LATER) == takeover.Taken()
    assert (reviews(writer, scene), store.head_records(writer, scene.org, scene.repo, NUMBER, HEAD)) == ([], [])


def test_a_review_another_hub_copied_meanwhile_is_neither_copied_nor_counted_again(
    writer: psycopg.Connection[Any], scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    given = recorded(writer, scene, before(writer, scene), Finding("hint"))
    (item,) = takeover.find(writer, scene.org)
    first = uuid7()

    def beside(connection: Any, _item: takeover.Due) -> bool:
        """The copy of another hub, between the read of the records and this one's copy."""
        connection.execute(takeover.COPY, {"id": first, "repo": scene.repo, "record": given.record.id})
        return True

    monkeypatch.setattr(takeover, "_same", beside)
    with writer.transaction():
        assert takeover._reviews(writer, scene.org, item, switches=ON, now=LATER) == takeover.Taken()
    assert [one.id for one in store.head_records(writer, scene.org, scene.repo, NUMBER, HEAD)] == [first]
    assert store.findings(writer, scene.org, first) == []  # the writer of a copy writes its findings, no one else
    assert reviews(writer, scene) == []


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE hub.covered_repo SET name_taken_at = %s WHERE org_id = %s",
        "UPDATE hub.core_pull SET created_at = %s WHERE org_id = %s",
    ],
    ids=["name", "number"],
)
def test_nothing_from_before_a_reused_name_or_number_is_taken_over(
    writer: psycopg.Connection[Any], scene: Scene, change: str
) -> None:
    """Another repository took the name, or its pull request the number: what was said before is not about this one, and
    what was said since is."""
    pull = before(writer, scene)
    recorded(writer, scene, pull)
    involve(writer, scene)
    waits(writer, scene, pull)
    admin(writer, scene)
    writer.execute(change, (LATER, scene.org))
    hub = Hub(writer, scene.org)
    assert takeover.sweep(hub) == 0
    assert (ties(writer, scene), reviews(writer, scene), waiting(writer, scene)) == (set(), [], [])
    assert not from_admin(writer, scene)
    pushed = involve(writer, scene, role="pushed", at=LATER)
    recorded(writer, scene, pull, run=2, at=LATER)
    assert takeover.sweep(hub) == 1
    assert [row[0] for row in ties(writer, scene)] == [pushed]
    assert [row[0] for row in reviews(writer, scene)] == [2]
    assert (waiting(writer, scene), from_admin(writer, scene)) == ([], False)


def test_an_off_of_a_link_without_a_name_holds_on(
    writer: psycopg.Connection[Any], scene: Scene, caplog: pytest.LogCaptureFixture
) -> None:
    """Such an `off` is no setting of a core pull request, so the hub learns nothing that would let it merge; only the
    person's wait, a hold itself, is taken over."""
    pull = before(writer, scene)
    recorded(writer, scene, pull)
    involve(writer, scene)
    waits(writer, scene, pull)
    admin(writer, scene)
    link = (scene.wg, "f" * 42 + "A")
    writer.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at) VALUES (%s, 1, %s, %s, %s, %s)",
        (*link, scene.task, scene.session, NOW),
    )
    writer.execute(
        "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
        " VALUES (%s, 1, %s, 'off', '{}', %s, %s)",
        (*link, uuid7(), NOW),
    )
    hub = Hub(writer, scene.org)
    with caplog.at_level(logging.INFO, logger="agent_hub.records"):
        assert [takeover.sweep(hub), takeover.sweep(hub)] == [1, 0]
    assert caplog.messages.count(takeover.ASIDE % (NAME, NUMBER, takeover.OFF)) == 1
    assert waiting(writer, scene) == [("dev-two", True)]
    assert (ties(writer, scene), reviews(writer, scene), from_admin(writer, scene)) == (set(), [], False)
    writer.execute("UPDATE hub.pr_link_auto_merge SET setting = 'inherit' WHERE (wg_id, tag) = (%s, %s)", link)
    assert takeover.sweep(hub) == 1
    assert (len(reviews(writer, scene)), from_admin(writer, scene)) == (1, True)


@pytest.mark.parametrize("change", ["coordinated = false", "unlisted_at = now()"])
def test_a_repository_the_hub_does_not_coordinate_takes_nothing_over(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], scene: Scene, change: str
) -> None:
    recorded(writer, scene, before(writer, scene))
    involve(writer, scene)
    owner.execute(f"UPDATE hub.core_repo SET {change} WHERE id = %s", (scene.repo,))
    assert takeover.sweep(Hub(writer, scene.org)) == 0
    assert (ties(writer, scene), reviews(writer, scene)) == (set(), [])


@pytest.mark.parametrize(
    "missing", [features.RECORDS_DECIDE, features.PULL_RECORDS, features.PULL_RECORDS_ALL_REPOSITORIES]
)
def test_without_one_of_its_switches_the_job_does_nothing(
    writer: psycopg.Connection[Any], scene: Scene, missing: str
) -> None:
    recorded(writer, scene, before(writer, scene))
    hub = Hub(writer, scene.org, features.Switches("local", ON.on - {missing}))
    hub.pool = None  # type: ignore[assignment]  # it asks no database
    assert takeover.sweep(hub) == 0
    hub = Hub(writer, scene.org)
    hub.config.core_repos_org = None
    assert takeover.sweep(hub) == 0


# ------------------------------------------------------------------------------------------------------- the job


def test_a_failure_is_logged_holds_no_other_up_and_is_tried_again_later(
    writer: psycopg.Connection[Any], scene: Scene, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    recorded(writer, scene, before(writer, scene))
    involve(writer, scene)
    hub, decide = Hub(writer, scene.org), store.decide_review

    def broken(*args: Any, **values: Any) -> Any:
        raise RuntimeError("invented")

    monkeypatch.setattr(store, "decide_review", broken)
    with caplog.at_level(logging.INFO, logger="agent_hub.records"):
        assert takeover.sweep(hub) == 0
        assert takeover.sweep(hub) == 0
    assert [record.getMessage() for record in caplog.records] == [f"records.takeover repo={NAME} number=7 failed"]
    # the ties were committed before, and no half of the reviews stayed
    assert len(ties(writer, scene)) == 1
    assert store.head_records(writer, scene.org, scene.repo, NUMBER, HEAD) == []
    monkeypatch.setattr(store, "decide_review", decide)
    hub.now += takeover.RETRY_AFTER
    assert takeover.sweep(hub) == 1
    assert len(reviews(writer, scene)) == 1


def test_what_only_the_timer_finds_is_logged_as_a_lost_event(
    writer: psycopg.Connection[Any], scene: Scene, caplog: pytest.LogCaptureFixture
) -> None:
    hub = Hub(writer, scene.org)
    assert takeover.sweep(hub) == 0  # the first pass of the process
    pull = before(writer, scene)
    recorded(writer, scene, pull)
    assert takeover.sweep(hub) == 1
    assert takeover.LOST % (NAME, NUMBER) in caplog.messages
    caplog.clear()
    recorded(writer, scene, pull, run=2)
    outside_hold.wake_takeover()
    assert takeover.sweep(hub) == 1
    assert takeover.LOST % (NAME, NUMBER) not in caplog.messages


def test_a_full_pass_asks_for_the_next_one(
    writer: psycopg.Connection[Any], scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded(writer, scene, before(writer, scene))
    monkeypatch.setattr(takeover, "PER_PASS", 0)
    heard = jobs.wakes(outside_hold.TAKEOVER_JOB)
    assert takeover.sweep(Hub(writer, scene.org)) == 0
    assert jobs.wakes(outside_hold.TAKEOVER_JOB) == heard + 1


def test_a_full_pass_asks_for_the_next_one_for_those_left_aside_before_as_well(
    writer: psycopg.Connection[Any], scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An ID that became known ends the reason of every pull request of the repository at once."""
    recorded(writer, scene, before(writer, scene))
    writer.execute("UPDATE hub.covered_repo SET github_id = NULL WHERE org_id = %s", (scene.org,))
    hub = Hub(writer, scene.org)
    assert takeover.sweep(hub) == 0
    writer.execute("UPDATE hub.covered_repo SET github_id = %s WHERE org_id = %s", (GITHUB_ID, scene.org))
    monkeypatch.setattr(takeover, "PER_PASS", 0)
    heard = jobs.wakes(outside_hold.TAKEOVER_JOB)
    assert takeover.sweep(hub) == 0
    assert jobs.wakes(outside_hold.TAKEOVER_JOB) == heard + 1


def moved_by_a_delivery() -> None:
    """A delivery that opened a pull request or tied one to a task, after its commit."""
    handoff.enqueue(handoff.Reads(moved=True), DirtyQueue())


def changed_list(change: str) -> None:
    result: Any = SimpleNamespace(**{"listed": [], "relisted": [], "unlisted": [], "turned": [], change: ["a/b"]})
    core_list._written(uuid7(), result)


@pytest.mark.parametrize(
    "event",
    [
        pytest.param(pull_reader.Reader._moved, id="reader"),
        pytest.param(moved_by_a_delivery, id="delivery"),
        pytest.param(outside_hold.wake, id="link"),
        pytest.param(lambda: changed_list("listed"), id="listed"),
        pytest.param(lambda: changed_list("turned"), id="turned"),
    ],
)
def test_every_event_that_gives_it_work_wakes_the_job(event: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point 6 of the hard rule on events: none of them waits for the timed pass."""
    monkeypatch.setattr(asked, "org", lambda org: None)
    heard = jobs.wakes(outside_hold.TAKEOVER_JOB)
    event()
    assert jobs.wakes(outside_hold.TAKEOVER_JOB) > heard


def test_a_delivery_that_moved_no_pull_request_wakes_nothing() -> None:
    heard = jobs.wakes(outside_hold.TAKEOVER_JOB)
    handoff.enqueue(handoff.Reads(), DirtyQueue())
    assert jobs.wakes(outside_hold.TAKEOVER_JOB) == heard


def test_the_search_reads_every_table_by_an_index(writer: psycopg.Connection[Any], scene: Scene) -> None:
    """With many finished pull requests, links and records beside it, the search walks the open ones alone."""
    pull = before(writer, scene)
    recorded(writer, scene, pull)
    involve(writer, scene)
    writer.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) SELECT gen_random_uuid(),"
        " %s, %s, n, 'Invented change', 'dev-one', false, 'closed', 'develop', 'feature/x', %s, %s, %s, 'waiting',"
        " true, false, false, %s, 'reconcile' FROM generate_series(100, 3000) AS n",
        (scene.org, scene.repo, HEAD, NOW, NOW, NOW),
    )
    writer.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, at) SELECT gen_random_uuid(),"
        " %s, %s, %s, n, 'notice', %s, %s FROM generate_series(100, 3000) AS n",
        (scene.org, scene.wg, scene.repo, HEAD, NOW),
    )
    writer.execute(
        "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at)"
        " SELECT %s, 1, md5(n::text) || 'AAAAAAAAAAA', %s, %s, n, 'device', %s FROM generate_series(100, 3000) AS n",
        (scene.wg, scene.org, NAME, NOW),
    )
    plan = writer.execute("EXPLAIN " + takeover.FIND, {"org": scene.org}).fetchall()
    text = "\n".join(row[0] for row in plan)
    for table in ("core_pull", "core_pull_task", "pull_record", "pr_link_pull", "pr_involvement", "covered_repo"):
        assert f"Seq Scan on {table} " not in text, text
    assert "hashed SubPlan" not in text
