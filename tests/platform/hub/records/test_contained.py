"""U-HUB-records-contained on PostgreSQL (docs/platform/pull-request-records.md, "Releases"; migration
`20261224090000_release_todos_due`): the count of the open to-dos a release pull request contains
(`agent_hub.records.contained`).

- the definition: the merged pull requests outstanding at the release's base and on its head (merged into the head, or
  reached it), their tasks each once, the sum of the tasks' kept counts; a release that is no longer open keeps its
  count, and the count writes only a changed value;
- the queue: a request that came while the count ran stays open for the next pass, also one another connection commits
  between the count and the mark or still holds the queue's row when the mark comes, and the job counts the oldest
  requests and nothing while the switch `task_todos` is off;
- every enqueue point with the switch on and off: off, no row of `hub.release_todos_due` and not one statement more;
  on, exactly one statement more, the last of its transaction but for `QUEUED_LAST`; the reader passes the switch of
  its job to its write.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from contextlib import nullcontext
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from agent_hub.features import TASK_TODOS, Switches
from agent_hub.glance import check
from agent_hub.glance.stages import Outcome
from agent_hub.measuring import renewal
from agent_hub.pulls import awaiting, handoff, moves
from agent_hub.pulls import reader as pull_reader
from agent_hub.pulls import store as pull_store
from agent_hub.pulls.graphql import Pull
from agent_hub.records import contained, jobs, outside_light, outside_merge, outside_reading, outside_write, store
from agent_hub.records.store import Finding
from tests.platform.hub.conftest import FixedClock, uuid7
from tests.platform.hub.lock_waits import LIMIT, until_waiting
from tests.platform.hub.records.test_store import HEAD, NOW, NUMBER, Scene, make_scene, review

ON = Switches("local", frozenset({TASK_TODOS}))
OFF = Switches("local")
SHA = "c" * 40
FLOW = ("develop", "staging", "main")
QUEUED_LAST = [contained.REPO, renewal._OURS]
"""The end of a write of a pull request that queues its repository: after the queue only the question whether the pull
request is one of a measuring run, as the lock of the measuring setting comes last (`renewal.moved`, ADR-2852)."""


class Counting:
    """A connection that keeps the text of every statement it runs (the switch off runs not one statement more)."""

    def __init__(self, connection: psycopg.Connection[Any]) -> None:
        self.connection = connection
        self.statements: list[str] = []

    def execute(self, query: Any, params: Any = None) -> Any:
        self.statements.append(str(query))
        return self.connection.execute(query, params)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.connection, name)


def pull(
    writer: psycopg.Connection[Any], scene: Scene, number: int, *, state: str, base: str, head: str = "feature/x"
) -> None:
    """A pull request of the scene's repository; a release when `head` is `develop` or `staging`."""
    writer.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, merged_at, class, counted, merge_ready, release, read_at, written_by)"
        " VALUES (%s, %s, %s, %s, 'Invented change', 'dev-one', false, %s, %s, %s, %s, %s, %s, %s, 'waiting', true,"
        " false, %s, %s, 'reconcile')",
        (
            uuid7(),
            scene.org,
            scene.repo,
            number,
            state,
            base,
            head,
            HEAD,
            NOW,
            NOW,
            NOW if state == "merged" else None,
            head in ("develop", "staging"),
            NOW,
        ),
    )


def stage(writer: psycopg.Connection[Any], scene: Scene, number: int, branch: str, state: str) -> None:
    reached = state == "reached"
    writer.execute(
        "INSERT INTO hub.core_pull_stage (id, org_id, repo_id, number, branch, state, via, reached_at, carrier_sha,"
        " checked_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            uuid7(),
            scene.org,
            scene.repo,
            number,
            branch,
            state,
            "ancestor" if reached else None,
            NOW if reached else None,
            SHA if reached else None,
            NOW,
        ),
    )


def link(writer: psycopg.Connection[Any], scene: Scene, number: int, task: UUID) -> None:
    writer.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " VALUES (%s, %s, %s, %s, %s, 'title', %s)",
        (uuid7(), scene.org, scene.repo, number, task, NOW),
    )


def task(writer: psycopg.Connection[Any], scene: Scene, open_todos: int) -> UUID:
    found = uuid7()
    writer.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, open_todos)"
        " VALUES (%s, %s, %s, %s, 'working', %s, %s, %s, %s)",
        (found, scene.org, scene.wg, uuid7(), NOW, NOW, NOW, open_todos),
    )
    return found


def counted(writer: psycopg.Connection[Any], scene: Scene, number: int) -> int:
    row = writer.execute(
        "SELECT contained_open_todos FROM hub.core_pull WHERE repo_id = %s AND number = %s", (scene.repo, number)
    ).fetchone()
    assert row is not None
    return int(row[0])


def due(writer: psycopg.Connection[Any], repo: UUID) -> tuple[Any, Any] | None:
    row = writer.execute(
        "SELECT requested_at, counted_at FROM hub.release_todos_due WHERE repo_id = %s", (repo,)
    ).fetchone()
    return None if row is None else (row[0], row[1])


def requests(writer: psycopg.Connection[Any], repo: UUID) -> int:
    """The counter of the requests of the repository's row (migration `20261224090001_release_todos_due_requests`)."""
    row = writer.execute("SELECT requests FROM hub.release_todos_due WHERE repo_id = %s", (repo,)).fetchone()
    assert row is not None
    return int(row[0])


@pytest.fixture
def scene(writer: psycopg.Connection[Any]) -> Scene:
    """`test_store.make_scene`: an open pull request `NUMBER` of a coordinated core repository and a task."""
    return make_scene(writer)


@pytest.fixture
def releases(writer: psycopg.Connection[Any], scene: Scene) -> dict[str, UUID]:
    """Two open releases of the repository - #100 from `develop` into `staging`, #101 from `staging` into `main` - and
    a closed one (#102) with an earlier count, and the merged pull requests with their stages and tasks:

    - #10 (into `develop`, outstanding at `staging` and `main`): task a (3 open);
    - #11 (into `develop`, reached `staging`, outstanding at `main`): task b (2 open);
    - #12 (a hotfix into `staging`, outstanding at `main`): task c (5 open);
    - #13 (into `develop`, outstanding at `staging` and `main`): task a again and task d (0 open);
    - #14 (into `develop`, outstanding at `staging`): no task;
    - #15 (into `develop`, reached `staging` and `main`): task e (7 open), on no release's list.
    """
    tasks = {name: task(writer, scene, todos) for name, todos in (("a", 3), ("b", 2), ("c", 5), ("d", 0), ("e", 7))}
    pull(writer, scene, 100, state="open", base="staging", head="develop")
    pull(writer, scene, 101, state="open", base="main", head="staging")
    pull(writer, scene, 102, state="closed", base="main", head="staging")
    writer.execute(
        "UPDATE hub.core_pull SET contained_open_todos = 9 WHERE repo_id = %s AND number = 102", (scene.repo,)
    )
    merged = {
        10: ("develop", {"staging": "outstanding", "main": "outstanding"}, ("a",)),
        11: ("develop", {"staging": "reached", "main": "outstanding"}, ("b",)),
        12: ("staging", {"main": "outstanding"}, ("c",)),
        13: ("develop", {"staging": "outstanding", "main": "outstanding"}, ("a", "d")),
        14: ("develop", {"staging": "outstanding"}, ()),
        15: ("develop", {"staging": "reached", "main": "reached"}, ("e",)),
    }
    for number, (base, stages, names) in merged.items():
        pull(writer, scene, number, state="merged", base=base)
        for branch, state in stages.items():
            stage(writer, scene, number, branch, state)
        for name in names:
            link(writer, scene, number, tasks[name])
    return tasks


# ------------------------------------------------------------------------------------------------- the definition


def test_the_count_is_the_open_todos_of_the_contained_tasks(
    writer: psycopg.Connection[Any], scene: Scene, releases: dict[str, UUID]
) -> None:
    contained.queue_repo(writer, scene.repo, NOW)
    assert due(writer, scene.repo) == (NOW, None)
    assert requests(writer, scene.repo) == 0  # a new row starts at 0
    with writer.transaction():
        assert contained.count_one(writer, scene.repo, 0, NOW + timedelta(seconds=1)) is True
    # develop -> staging: #10, #13 and #14 (tasks a and d, a once); staging -> main: the hotfix #12 and #11, which
    # reached staging (tasks c and b); #10 and #13 are not on staging yet, #15 is in main already
    assert (counted(writer, scene, 100), counted(writer, scene, 101)) == (3, 7)
    assert counted(writer, scene, 102) == 9  # a release that is no longer open keeps its last count
    assert counted(writer, scene, NUMBER) == 0  # no release
    assert due(writer, scene.repo) == (NOW, NOW + timedelta(seconds=1))


def test_the_count_writes_only_a_changed_count(
    writer: psycopg.Connection[Any], scene: Scene, releases: dict[str, UUID]
) -> None:
    assert writer.execute(contained.COUNT, {"repo": scene.repo}).rowcount == 2
    assert writer.execute(contained.COUNT, {"repo": scene.repo}).rowcount == 0
    writer.execute("UPDATE hub.task SET open_todos = 4 WHERE id = %s", (releases["c"],))
    assert writer.execute(contained.COUNT, {"repo": scene.repo}).rowcount == 1
    assert (counted(writer, scene, 100), counted(writer, scene, 101)) == (3, 6)


def test_the_count_of_another_repository_is_left_alone(
    writer: psycopg.Connection[Any], scene: Scene, releases: dict[str, UUID]
) -> None:
    foreign = make_scene(writer)
    pull(writer, foreign, 100, state="open", base="staging", head="develop")
    writer.execute(contained.COUNT, {"repo": foreign.repo})
    assert (counted(writer, scene, 100), counted(writer, foreign, 100)) == (0, 0)


# ------------------------------------------------------------------------------------------------------ the queue


def test_a_request_during_the_count_stays_open(
    writer: psycopg.Connection[Any], scene: Scene, releases: dict[str, UUID]
) -> None:
    contained.queue_repo(writer, scene.repo, NOW)
    later = NOW + timedelta(seconds=1)
    contained.queue_repo(writer, scene.repo, later)  # came after the pass read the counter 0
    assert requests(writer, scene.repo) == 1
    with writer.transaction():
        assert contained.count_one(writer, scene.repo, 0, NOW + timedelta(seconds=2)) is False
    assert due(writer, scene.repo) == (later, None)
    with writer.transaction():
        assert contained.count_one(writer, scene.repo, 1, NOW + timedelta(seconds=3)) is True
    assert due(writer, scene.repo) == (later, NOW + timedelta(seconds=3))
    # a counted row is open again with the next request
    contained.queue_repo(writer, scene.repo, NOW + timedelta(seconds=4))
    assert due(writer, scene.repo) == (NOW + timedelta(seconds=4), None)
    assert requests(writer, scene.repo) == 2


def _queue(writer: psycopg.Connection[Any], scene: Scene, how: str) -> None:
    """One request of the scene's repository by the statement `how`, always at the same clock `NOW`."""
    if how == "task":
        contained.queue_task(writer, scene.task, NOW)
    elif how == "repo":
        contained.queue_repo(writer, scene.repo, NOW)
    else:
        contained.queue_linked(writer, scene.org, ("DFXswiss/agent", 50), NOW)


@pytest.mark.parametrize("how", ["task", "repo", "linked"])
def test_a_second_request_with_the_same_time_during_the_count_stays_open(
    writer: psycopg.Connection[Any], how: str
) -> None:
    """The equal-time race: a request that comes while the count runs, with the same request time as the one the pass
    read, raises the counter, so the mark leaves the row open for the next pass - for each of the three statements of
    the queue (`TASK`, `REPO`, `LINKED`). A comparison of request times would have marked it counted and lost it."""
    scene = make_scene(writer)
    link(writer, scene, NUMBER, scene.task)  # the task's link: `TASK` queues the repository
    pull(writer, scene, 50, state="merged", base="develop")  # a merged pull request: `LINKED` queues it
    _queue(writer, scene, how)
    read = requests(writer, scene.repo)  # what the pass read with `DUE`
    _queue(writer, scene, how)  # during the count, on the same clock
    assert due(writer, scene.repo) == (NOW, None)
    with writer.transaction():
        assert contained.count_one(writer, scene.repo, read, NOW) is False
    assert due(writer, scene.repo) == (NOW, None)  # open: the second request is not lost
    with writer.transaction():
        assert contained.count_one(writer, scene.repo, read + 1, NOW) is True
    assert due(writer, scene.repo) == (NOW, NOW)


class AfterCount:
    """The job's connection, which runs `then` right after the count (`COUNT`) and before the mark (`DONE`)."""

    def __init__(self, connection: psycopg.Connection[Any], then: Callable[[], object]) -> None:
        self.connection = connection
        self.then = then

    def execute(self, query: Any, params: Any = None) -> Any:
        found = self.connection.execute(query, params)
        if query == contained.COUNT:
            self.then()
        return found


def test_a_request_another_connection_commits_between_the_count_and_the_mark_stays_open(
    migrated_db: Any, writer: psycopg.Connection[Any], scene: Scene, releases: dict[str, UUID]
) -> None:
    """Two connections: a writer commits a request of the repository with the same time after the job's count and
    before its mark; under read committed the mark reads the raised counter and leaves the row open."""
    contained.queue_repo(writer, scene.repo, NOW)
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as other:
        job = AfterCount(writer, lambda: contained.queue_repo(other, scene.repo, NOW))
        with writer.transaction():
            assert contained.count_one(job, scene.repo, 0, NOW) is False
    assert (due(writer, scene.repo), requests(writer, scene.repo)) == ((NOW, None), 1)
    assert (counted(writer, scene, 100), counted(writer, scene, 101)) == (3, 7)  # the count itself is kept


def test_the_mark_waits_for_a_request_still_open_and_leaves_the_row_open(
    migrated_db: Any, hub_pool: Any, writer: psycopg.Connection[Any], scene: Scene, releases: dict[str, UUID]
) -> None:
    """Two connections: a writer's open transaction holds the queue's row with a request of the same time while the job
    counts; the mark waits for the row (`until_waiting`), and after the writer's commit it reads the raised counter
    and leaves the row open for the next pass."""
    contained.queue_repo(writer, scene.repo, NOW)
    marked: list[bool | None] = []

    def count() -> None:
        with writer.transaction():
            marked.append(contained.count_one(writer, scene.repo, 0, NOW))

    job = threading.Thread(target=count)
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as other, other.transaction():
        contained.queue_repo(other, scene.repo, NOW)
        job.start()
        until_waiting(hub_pool, what="the job's mark")
    job.join(LIMIT)
    assert not job.is_alive()
    assert marked == [False]
    assert (due(writer, scene.repo), requests(writer, scene.repo)) == ((NOW, None), 1)


def test_a_repository_another_process_counts_is_skipped(
    migrated_db: Any, writer: psycopg.Connection[Any], scene: Scene, releases: dict[str, UUID]
) -> None:
    contained.queue_repo(writer, scene.repo, NOW)
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as other, other.transaction():
        assert other.execute(contained.CLAIM, (scene.repo,)).fetchone() == (True,)
        with writer.transaction():
            assert contained.count_one(writer, scene.repo, 0, NOW) is None
    assert due(writer, scene.repo) == (NOW, None)
    assert counted(writer, scene, 100) == 0


@pytest.fixture
def context(hub_pool: Any) -> Any:
    """The job's context: the writer pool, a clock that stands one minute after the requests, the switch on."""
    return SimpleNamespace(
        pool=hub_pool, clock=FixedClock(NOW + timedelta(minutes=1)), config=SimpleNamespace(features=ON)
    )


def test_the_job_counts_the_oldest_requests_and_nothing_while_off(
    writer: psycopg.Connection[Any], scene: Scene, releases: dict[str, UUID], context: Any
) -> None:
    second = make_scene(writer)
    pull(writer, second, 100, state="open", base="staging", head="develop")
    contained.queue_repo(writer, scene.repo, NOW + timedelta(seconds=2))
    contained.queue_repo(writer, second.repo, NOW + timedelta(seconds=1))
    context.config.features = OFF
    assert contained.count(context) == 0
    assert (due(writer, scene.repo), counted(writer, scene, 100)) == ((NOW + timedelta(seconds=2), None), 0)
    context.config.features = ON
    assert contained.run_pass(context, take=1) == 1  # the oldest request first
    assert due(writer, second.repo) == (NOW + timedelta(seconds=1), NOW + timedelta(minutes=1))
    assert due(writer, scene.repo) == (NOW + timedelta(seconds=2), None)
    assert contained.count(context) == 1
    assert (counted(writer, scene, 100), counted(writer, scene, 101)) == (3, 7)
    assert contained.count(context) == 0  # nothing open


def test_the_job_is_registered() -> None:
    """Beside the five jobs of the pull requests outside the core list (`outside_read`, `outside_write`,
    `outside_light`, and `outside_merge` with the one that lets its holds follow their links)."""
    assert [(job.name, job.interval_seconds, job.run) for job in jobs.JOBS] == [
        ("records.contained", contained.PASS_SECONDS, contained.count),
        ("records.outside_read", outside_reading.INTERVAL_SECONDS, outside_reading.run),
        ("records.outside_write", outside_write.INTERVAL_SECONDS, outside_write.sweep),
        ("records.outside_light", outside_light.INTERVAL_SECONDS, outside_light.sweep),
        ("records.outside_merge", outside_merge.INTERVAL_SECONDS, outside_merge.sweep),
        ("records.outside_follow", outside_merge.FOLLOW_SECONDS, outside_merge.follow),
    ]


# ------------------------------------------------------------------------------------------------ the enqueue points


def _linked_scene(writer: psycopg.Connection[Any]) -> Scene:
    """A scene whose task is linked to its pull request, so a change of the task's count queues the repository."""
    found = make_scene(writer)
    link(writer, found, NUMBER, found.task)
    return found


def _store_writes(connection: Any, scene: Scene, *, on: bool) -> None:
    """Every writer of `hub.task.open_todos` of the storage, each in its own transaction."""
    added = store.add_todo(connection, scene.org, scene.task, origin="order", now=NOW, count_contained=on)
    dropped = store.add_todo(connection, scene.org, scene.task, origin="order", now=NOW, count_contained=on)
    store.finish_todo(
        connection,
        scene.org,
        scene.task,
        added.id,
        repo=scene.repo,
        number=NUMBER,
        head=HEAD,
        now=NOW,
        by=uuid7(),
        count_contained=on,
    )
    store.drop_todo(connection, scene.org, scene.task, dropped.id, by=uuid7(), now=NOW, count_contained=on)
    store.reopen_todo(connection, scene.org, scene.task, added.id, now=NOW, count_contained=on)
    record = review(scene, Finding("task_todo"))
    store.insert_record(connection, record, todo_task=scene.task, count_contained=on)


def test_every_writer_of_a_task_s_count_queues_its_repositories_only_while_on(writer: psycopg.Connection[Any]) -> None:
    off, on = _linked_scene(writer), _linked_scene(writer)
    quiet, loud = Counting(writer), Counting(writer)
    _store_writes(quiet, off, on=False)
    _store_writes(loud, on, on=True)
    assert due(writer, off.repo) is None
    assert due(writer, on.repo) == (NOW, None)
    assert contained.TASK not in quiet.statements
    # on: the same statements, each write's own queue statement after its last one
    assert [text for text in loud.statements if text != contained.TASK] == quiet.statements
    assert loud.statements.count(contained.TASK) == 6


def test_a_task_queues_every_repository_it_has_a_link_in(writer: psycopg.Connection[Any]) -> None:
    first, second = make_scene(writer), make_scene(writer)
    link(writer, first, NUMBER, first.task)
    link(writer, second, NUMBER, first.task)  # another repository, the same task
    link(writer, first, NUMBER, first.task)  # a second link of the same pull request
    contained.queue_task(writer, first.task, NOW)
    assert (due(writer, first.repo), due(writer, second.repo)) == ((NOW, None), (NOW, None))
    contained.queue_task(writer, second.task, NOW)  # a task without a link queues nothing
    assert writer.execute("SELECT count(*) FROM hub.release_todos_due").fetchone() == (2,)


def _stage_writes(connection: Any, scene: Scene, *, on: bool) -> list[bool]:
    """The stage writer of the job `glance.stages`: new rows, a re-check that changes no state, a state change."""
    pull(connection, scene, 20, state="merged", base="develop")
    due_pull = check.Due(scene.org, scene.repo, "dfxswiss/agent", 20, "develop", NOW, FLOW)
    outstanding = [Outcome("staging", "outstanding", branch_sha=SHA), Outcome("main", "outstanding", branch_sha=SHA)]
    reached = [
        Outcome("staging", "reached", via="ancestor", reached_at=NOW, carrier_sha=SHA, branch_sha=SHA),
        Outcome("main", "outstanding", branch_sha=SHA),
    ]
    found: list[bool] = []
    for outcomes in (outstanding, outstanding, reached):
        connection.statements.clear()
        with connection.transaction():
            found.append(check.write(connection, due_pull, SHA, outcomes, NOW, count_contained=on))
        found.append(contained.REPO in connection.statements)
        if found[-1]:
            assert connection.statements[-1] == contained.REPO  # the last statement of the write
    return found


def test_a_stage_row_new_or_changed_in_state_queues_its_repository_only_while_on(
    writer: psycopg.Connection[Any],
) -> None:
    off, on = make_scene(writer), make_scene(writer)
    assert _stage_writes(Counting(writer), off, on=False) == [True, False, False, False, True, False]
    assert due(writer, off.repo) is None
    # new rows and a change of state queue; a re-check that keeps every state does not
    assert _stage_writes(Counting(writer), on, on=True) == [True, True, False, False, True, True]
    assert due(writer, on.repo) == (NOW, None)


def _fields(number: int, *, state: str, base: str, head: str, title: str) -> dict[str, Any]:
    return {
        "title": title,
        "author": "dev-one",
        "draft": False,
        "labels": [],
        "state": state,
        "base": base,
        "head": head,
        "head_sha": HEAD,
        "created_at": NOW,
        "updated_at": NOW + timedelta(seconds=number),
        "merged_by": None,
        "merged_at": NOW if state == "merged" else None,
        "closed_at": NOW if state != "open" else None,
    }


def _delivered(connection: Any, scene: Scene, number: int, *, on: bool, **fields: Any) -> bool:
    """The hand-off writes a `pull_request` delivery; whether it queued the repository."""
    repo = handoff.Repo(scene.repo, scene.org, "develop", frozenset(FLOW))
    connection.statements.clear()
    with connection.transaction():
        assert handoff.write_pull(
            connection, repo, number, fields=_fields(number, **fields), seq=number, now=NOW, count_contained=on
        )
    queued = contained.REPO in connection.statements
    assert not queued or connection.statements[-2:] == QUEUED_LAST
    return queued


@pytest.mark.parametrize("on", [False, True])
def test_the_hand_off_queues_a_moved_release_only_while_on(writer: psycopg.Connection[Any], on: bool) -> None:
    scene = make_scene(writer)
    connection = Counting(writer)
    release = {"base": "staging", "head": "develop", "title": "Release"}
    assert _delivered(connection, scene, 30, on=on, state="open", **release) is on  # a new release
    assert _delivered(connection, scene, 30, on=on, state="open", **{**release, "title": "Release 2"}) is False
    assert _delivered(connection, scene, 30, on=on, state="merged", **release) is on  # its state changed
    feature = {"base": "develop", "head": "feature/y", "title": "Change"}
    assert _delivered(connection, scene, 31, on=on, state="open", **feature) is False  # no release
    # a merged pull request linked to a task by its title
    titled = {**feature, "title": f"{str(scene.task)[:8]} - Change"}
    assert _delivered(connection, scene, 32, on=on, state="merged", **titled) is on
    assert (due(writer, scene.repo) is not None) is on


def _kept_repo(org: UUID, repo: UUID) -> pull_store.Repo:
    """The reader's row of the repository `dfxswiss/agent`."""
    return pull_store.Repo(
        id=repo,
        org_id=org,
        full_name="dfxswiss/agent",
        alias=None,
        default_branch="develop",
        read_error=None,
        reader="app",
        reconcile_seconds=None,
        reader_reset_at=None,
        branches=FLOW,
    )


def _github_pull(number: int, *, state: str, base: str, head: str) -> Pull:
    """A pull request as the reader parses GitHub's answer."""
    return Pull(
        number=number,
        title="Release",
        author="dev-one",
        draft=False,
        labels=(),
        state=state,
        base=base,
        head=head,
        head_sha=HEAD,
        base_sha=HEAD,
        merged_by=None,
        created_at=NOW,
        updated_at=NOW,
        merged_at=NOW if state == "merged" else None,
        closed_at=NOW if state != "open" else None,
        review_decision=None,
        mergeable="MERGEABLE",
        rollup=None,
        comment_count=0,
        comments=(),
        comments_cursor=None,
        checks=(),
        checks_cursor=None,
    )


def _read(connection: Any, scene: Scene, number: int, *, on: bool, state: str, base: str, head: str) -> bool:
    """The reader writes a pull request in full; whether it queued the repository."""
    found = _github_pull(number, state=state, base=base, head=head)
    context = pull_store.Context(count_contained=on)
    connection.statements.clear()
    with connection.transaction():
        pull_store.write_pull(connection, _kept_repo(scene.org, scene.repo), found, context, cause="read", now=NOW)
    queued = contained.REPO in connection.statements
    assert not queued or connection.statements[-2:] == QUEUED_LAST
    return queued


@pytest.mark.parametrize("on", [False, True])
def test_the_reader_queues_a_moved_release_only_while_on(writer: psycopg.Connection[Any], on: bool) -> None:
    scene = make_scene(writer)
    connection = Counting(writer)
    assert _read(connection, scene, 40, on=on, state="open", base="staging", head="develop") is on
    assert _read(connection, scene, 40, on=on, state="open", base="staging", head="develop") is False
    assert _read(connection, scene, 40, on=on, state="open", base="main", head="develop") is on  # its base changed
    assert _read(connection, scene, 41, on=on, state="open", base="develop", head="feature/z") is False
    assert (due(writer, scene.repo) is not None) is on


class _ReaderApp:
    """In place of the GitHub App client: one answer that the doubles of the parse turn into a pull request."""

    async def graphql(self, query: str, variables: object = None) -> dict[str, Any]:
        return {}


@pytest.mark.parametrize("on", [False, True])
def test_the_reader_passes_the_switch_of_its_job_to_its_write(monkeypatch: pytest.MonkeyPatch, on: bool) -> None:
    """`pulls.reader.Reader.read_pull` reads the switch `task_todos` of its job's features into the context of its write
    (`store.Context.count_contained`); GitHub's answer, the reads of the database and the write are doubles here."""
    passed: list[bool] = []

    def write_pull(
        connection: object, repo: object, pull: object, context: pull_store.Context, **kwargs: object
    ) -> Any:
        passed.append(context.count_contained)
        return pull_store.Written(changed=False, pending=False)

    release = _github_pull(40, state="open", base="staging", head="develop")
    monkeypatch.setattr(pull_reader, "repository_error", lambda answer: None)
    monkeypatch.setattr(pull_reader, "pull_of", lambda answer: {})
    monkeypatch.setattr(pull_reader, "parse_pull", lambda node, **wanted: release)
    monkeypatch.setattr(pull_store, "write_pull", write_pull)
    monkeypatch.setattr(moves, "newest", lambda connection, repo_id: 0)
    monkeypatch.setattr(pull_store, "head_runs", lambda connection, repo, number: (None, []))
    monkeypatch.setattr(awaiting, "of_pull", lambda connection, repo_id, number: None)
    monkeypatch.setattr(pull_reader, "transaction", lambda pool: nullcontext())
    reader = pull_reader.Reader(cast(Any, _ReaderApp()))
    context = SimpleNamespace(pool=None, clock=lambda: NOW, config=SimpleNamespace(features=ON if on else OFF))
    try:
        changed = reader.loop.run_until_complete(reader.read_pull(context, _kept_repo(uuid7(), uuid7()), 40, False))
    finally:
        reader.loop.close()
    assert changed is False
    assert passed == [on]


def test_a_device_s_link_queues_the_repository_of_a_merged_pull_request(writer: psycopg.Connection[Any]) -> None:
    """`LINKED`, which the involvement row's transaction runs last while the switch is on
    (`agent_hub.contexts.involvement.register`): only a merged pull request of the organization's listed repository."""
    scene = make_scene(writer)
    pull(writer, scene, 50, state="merged", base="develop")
    contained.queue_linked(writer, scene.org, ("DFXswiss/agent", NUMBER), NOW)  # open: nothing
    contained.queue_linked(writer, uuid7(), ("dfxswiss/agent", 50), NOW)  # another organization: nothing
    assert due(writer, scene.repo) is None
    contained.queue_linked(writer, scene.org, ("DFXswiss/agent", 50), NOW)
    assert due(writer, scene.repo) == (NOW, None)


def test_release_moved() -> None:
    release = {"state": "open", "base": "staging", "head": "develop"}
    feature = {"state": "open", "base": "develop", "head": "feature/x"}
    assert contained.release_moved(None, release)
    assert not contained.release_moved(None, feature)
    assert not contained.release_moved(release, release)
    assert contained.release_moved(release, {**release, "state": "closed"})
    assert contained.release_moved(release, {**release, "base": "main"})
    assert contained.release_moved(release, {**release, "head": "feature/x"})  # no longer a release
    assert contained.release_moved(feature, {**feature, "head": "staging"})  # a release now
    assert not contained.release_moved(feature, {**feature, "state": "merged"})
    assert contained.moves_count(feature, {**feature, "state": "merged"}, linked=True)
    assert not contained.moves_count(feature, feature, linked=True)


def test_the_switch() -> None:
    assert contained.on(ON)
    assert not contained.on(OFF)
    assert not contained.on(None)
