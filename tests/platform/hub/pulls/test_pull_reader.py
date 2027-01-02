"""The hub's pull reader (ADR-1137 sections 2, 3 and 5; `agent_hub.pulls.reader`), on a real PostgreSQL with GitHub
as a double in its current answer forms (`github_double`).

The reader runs as the job does: `Reader.run(context)` once per pass, with one clock for the hub, the App client's rate
guard and the dirty queue. No repository or person here is real.
"""

from __future__ import annotations

import itertools
import json
import logging
import re
import threading
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from functools import partial
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_core.record.connection import parse_connection_string
from agent_hub import features
from agent_hub.automerge import asked
from agent_hub.contexts import linkstates
from agent_hub.db.pool import open_pool
from agent_hub.http import timing
from agent_hub.jobs import check_jobs
from agent_hub.merging import executor
from agent_hub.mirror.duty import HUB
from agent_hub.mirror.link import Link
from agent_hub.pulls import core_repos, derive, handoff, jobs, leftovers, locks, metrics, reader, store, sync
from agent_hub.pulls.core_repos import CoreRepo
from agent_hub.pulls.github_app import AppCredentials, GitHubApp, GitHubAppError, RateGuard
from agent_hub.pulls.graphql import Branch, Check
from agent_hub.pulls.queue import DirtyQueue, Key
from agent_hub.pulls.redbranch import told as red_told
from agent_hub.records import outside_hold
from agent_hub.registry import JOBS, concat_sequences
from agent_hub.stream.publish import Audience, MemoryPublisher, set_publisher
from tests.platform.fixtures.a38_review_comments import generate as reviews
from tests.platform.hub.commit_waits import watched_pool
from tests.platform.hub.conftest import FIXED_NOW, FixedClock, HubDatabase
from tests.platform.hub.installation import ORG_A
from tests.platform.hub.mirror.support import as_the_mirror
from tests.platform.hub.pulls import test_a38_review_timing as hostile_reviews
from tests.platform.hub.pulls.github_double import (
    FakeBranch,
    FakePull,
    FakeRepo,
    GitHub,
    check_run,
    comment,
    iso,
    status,
)

ORG = "01a2742e-0000-7000-8000-0000000000aa"
CORE = CoreRepo("DFXswiss/Invented-Core", None, ("develop", "staging", "main"))
DOCS = CoreRepo("DFXswiss/invented-docs", None, ("main",))
ALIAS = CoreRepo(None, "api", ("main",))
NAME = "dfxswiss/invented-core"
DOCS_NAME = "dfxswiss/invented-docs"
HEAD = reviews.HEAD
OTHER = reviews.OTHER
D_SHA, S_SHA, R_SHA = "d" * 40, "e" * 40, "f" * 40


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def pool(migrated_db: HubDatabase) -> Iterator[Any]:
    # two readers of one test share it: each holds its locks (`underway`) and owns a read beside its transaction
    opened = open_pool(parse_connection_string(migrated_db.writer_url), min_size=1, max_size=6)
    try:
        yield opened
    finally:
        opened.close()


@pytest.fixture
def frames() -> Iterator[MemoryPublisher]:
    found = MemoryPublisher()
    previous = set_publisher(found)
    try:
        yield found
    finally:
        set_publisher(previous)


@pytest.fixture(autouse=True)
def entries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(core_repos, "load", lambda path=core_repos.PATH: (CORE, DOCS, ALIAS))
    # the invented repositories match the policy's `DFXswiss/*`: the reading is tested without its Review 2 model, which
    # `test_a_review_2_of_another_model_than_the_policy_s_makes_no_head_ready` sets
    monkeypatch.setattr(store, "review2_model", lambda repo, base: None)


def review(run: int, head: str = HEAD, **change: Any) -> str:
    """An A38 review comment of the shared fixture builder: Review 1 or 2 without defect on `head`."""
    data = reviews.payload(reviews.SECOND if run == 2 else reviews.FIRST, head=head, **change)
    return reviews.comment(data)


def ready_pull() -> FakePull:
    return FakePull(
        11,
        HEAD,
        author="dev-two",
        contexts=[check_run("test", 2, workflow="platform-pr-check"), status("agent/migrations")],
        comments=[
            comment(101, "Looks fine.", author="dev-three", at="2026-11-21T11:00:00Z"),
            comment(102, review(1), at="2026-11-21T11:10:00Z"),
            comment(103, review(2), at="2026-11-21T11:20:00Z"),
        ],
    )


def world() -> GitHub:
    github = GitHub()
    github.repos[NAME] = FakeRepo(
        branches={
            "develop": FakeBranch(D_SHA, "SUCCESS", [check_run("lint", 1)]),
            "staging": FakeBranch(S_SHA, "FAILURE", [check_run("lint", 5, conclusion="FAILURE", suite_id=901)]),
        },
        pulls={
            11: ready_pull(),
            12: FakePull(12, OTHER, draft=True, labels=("wip",), mergeable="CONFLICTING", rollup=None, author=None),
            13: FakePull(
                13,
                R_SHA,
                title="Release develop to staging",
                head="develop",
                base="staging",
                contexts=[check_run("run", 3, workflow="platform-runner", suite_id=902)],
            ),
        },
    )
    github.repos["dfxswiss/invented-docs"] = FakeRepo(default_branch="main", guard=None)
    return github


class Scene:
    """The reader of one test with its hub clock, queue, GitHub double and database."""

    def __init__(self, writer: psycopg.Connection[Any], pool: Any, key: rsa.RSAPrivateKey, github: GitHub) -> None:
        self.writer = writer
        self.clock = FixedClock()
        self.github = github
        self.queue = DirtyQueue(clock=self.now)
        credentials = AppCredentials(app_id=42, installation_id=77, key=key)
        app = GitHubApp(credentials, transport=github.transport(), clock=self.now, api_url="https://api.github.test")
        self.reader = reader.Reader(app, queue=self.queue)
        config = SimpleNamespace(github_app=credentials, features=features.OFF)
        self.context = SimpleNamespace(pool=pool, clock=self.clock, config=config)
        # the core repository is listed first, so it is the first of the minute
        with writer.transaction():
            sync.write_list(writer, ORG, (CORE, ALIAS), {}, self.clock() - timedelta(seconds=1))
        with writer.transaction():
            sync.write_list(writer, ORG, (CORE, DOCS, ALIAS), {}, self.clock())

    def now(self) -> float:
        return self.clock().timestamp()

    def run(self, seconds: float = 0.0) -> set[UUID]:
        self.clock.advance(seconds)
        return self.reader.run(self.context)

    def repo(self, name: str = NAME) -> store.Repo:
        with self.writer.transaction():
            return next(repo for repo in store.listed(self.writer) if repo.full_name == name)

    def one(self, sql: str, *params: Any) -> Any:
        row = self.writer.execute(sql, params).fetchone()
        assert row is not None
        return row

    def pull(self, number: int, columns: str) -> Any:
        return self.one(f"SELECT {columns} FROM hub.core_pull WHERE number = %s", number)

    def changes(self, number: int) -> list[tuple[str, Any, Any, str]]:
        rows = self.writer.execute(
            "SELECT kind, from_value, to_value, cause FROM hub.core_pull_change WHERE number = %s ORDER BY at, kind",
            (number,),
        ).fetchall()
        return [tuple(row) for row in rows]

    def operations(self) -> list[str]:
        return [operation for operation, _ in self.github.queries]


@pytest.fixture
def scene(writer: psycopg.Connection[Any], pool: Any, key: rsa.RSAPrivateKey, frames: MemoryPublisher) -> Scene:
    return Scene(writer, pool, key, world())


def test_a_review_2_of_another_model_than_the_policy_s_makes_no_head_ready(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #1947 on e1d3b14: the clean Review 2 of the ready pull request names the fixture's model; where the
    policy requires another one for the base it is no Review 2 of the head (ADR-1153 decision 3), so the head is not
    `merge_ready`, while `hub.core_review` keeps the comment with its model."""
    asked: list[tuple[str | None, str]] = []

    def other(repo: str | None, base: str) -> str:
        asked.append((repo, base))
        return "another-model"

    monkeypatch.setattr(store, "review2_model", other)
    scene.run()
    assert (NAME, "develop") in [(repo.lower() if repo else repo, base) for repo, base in asked]
    assert scene.pull(11, "class, merge_ready, review2_result") == ("waiting", False, None)
    models = scene.writer.execute(
        "SELECT v.model FROM hub.core_review v JOIN hub.core_repo r ON r.id = v.repo_id"
        " WHERE r.full_name = %s AND v.number = 11 AND v.run = 2",
        (NAME,),
    ).fetchall()
    assert models == [(reviews.NUMBER,)]


def test_a_review_2_row_from_before_the_model_is_read_once_more(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #1947 on d1eee023: rows written before migration 20261221172108_core_review_model have no model, and
    a reconciliation reads only a pull request GitHub reports changed, so an unchanged one kept its old runs and
    `merge_ready`. A reconciliation reads such a pull request once more (`model_read` false on a valid Review 2 row of
    its head), its runs count the base's model, every row of it is read, and it is not read again."""
    scene.run()
    scene.run(30)
    assert scene.pull(11, "merge_ready") == (True,)
    count = len(scene.github.queries)
    scene.run(60)
    assert "pull" not in scene.operations()[count:]  # GitHub reports it unchanged and every row was read: no read
    # the policy names another model for the base, and the rows are as written before the column: no model, unread
    monkeypatch.setattr(store, "review2_model", lambda repo, base: "another-model")
    scene.writer.execute("UPDATE hub.core_review SET model = NULL, model_read = false WHERE number = 11 AND run = 2")
    count = len(scene.github.queries)
    scene.run(60)
    assert scene.operations()[count:].count("pull") == 1  # read once, although GitHub reports it unchanged
    assert scene.pull(11, "merge_ready, review2_result") == (False, None)
    assert scene.writer.execute(
        "SELECT model, model_read FROM hub.core_review WHERE number = 11 AND run = 2"
    ).fetchall() == [(reviews.NUMBER, True)]
    count = len(scene.github.queries)
    scene.run(60)
    assert "pull" not in scene.operations()[count:]  # read for its model once, never again


def test_a_changed_review_2_model_of_the_policy_reads_an_unchanged_pull_request_again(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #1947 on 0482dd2: the runs of a pull request are counted under the policy's Review 2 model of its
    base, which a release may change; the reconciliation reads an unchanged pull request with a Review 2 comment once
    more when its stored model (`hub.core_pull.review2_model`) is another one, and never again after that."""
    scene.run()
    scene.run(30)
    assert scene.pull(11, "merge_ready, review2_model") == (True, None)
    monkeypatch.setattr(store, "review2_model", lambda repo, base: "another-model")  # a release changed the model
    count = len(scene.github.queries)
    scene.run(60)
    assert scene.operations()[count:].count("pull") == 1  # read once, although GitHub reports it unchanged
    assert scene.pull(11, "merge_ready, review2_result, review2_model") == (False, None, "another-model")
    count = len(scene.github.queries)
    scene.run(60)
    assert "pull" not in scene.operations()[count:]  # counted under the current model: not read again
    monkeypatch.setattr(store, "review2_model", lambda repo, base: reviews.NUMBER)  # the model of its Review 2
    count = len(scene.github.queries)
    scene.run(60)
    assert scene.operations()[count:].count("pull") == 1
    assert scene.pull(11, "merge_ready, review2_result, review2_model") == (True, "no_defect", reviews.NUMBER)


def test_a_reconciliation_asks_the_policy_once_per_base(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #1947 on 55814a19: the reconciliation compares the stored Review 2 model of every open pull request
    with a Review 2 comment against the policy's model of its base, read once per base and reconciliation
    (`reader._differs`, `models`): two such pull requests into develop ask the policy once."""
    second = "14" * 20  # no other head: GitHub names one list of checks for a commit
    scene.github.repos[NAME].pulls[14] = FakePull(
        14,
        second,
        contexts=[check_run("test", 14)],
        comments=[comment(141, review(2, head=second), at="2026-11-21T11:30:00Z")],
    )
    scene.run()
    for _ in range(4):  # until every pull request is read and its merge state answered
        count = len(scene.github.queries)
        scene.run(60)
        if "pull" not in scene.operations()[count:]:
            break
    assert scene.pull(14, "review2_count") == (1,)
    asked: list[tuple[str | None, str]] = []

    def counted(repo: str | None, base: str) -> str | None:
        asked.append((repo, base))
        return None

    monkeypatch.setattr(store, "review2_model", counted)
    count = len(scene.github.queries)
    scene.run(60)
    assert "pull" not in scene.operations()[count:]  # nothing changed: no pull request is read again
    assert [base for _repo, base in asked] == ["develop"]  # pull requests 11 and 14: the policy is asked once


def test_what_a_read_changed_asks_what_the_page_shows(scene: Scene) -> None:
    """A pull request the reader finds first, or changed without a delivery, and a repository whose chain it read ask
    for the stored answers after the commit (`agent_hub.automerge.asked`)."""

    def taken() -> list[asked.Key]:
        found = []
        while (item := asked.ASKED.take()) is not None:
            found.append(item[0])
        return found

    asked.ASKED.clear()
    scene.run()
    repo = scene.repo().id
    assert (asked.REPO, repo) in taken()
    scene.run(30)
    asked.ASKED.clear()
    scene.github.repos[NAME].pulls[11].base = "staging"
    scene.queue.enqueue(Key.pull(repo, 11), "pull_request")
    scene.run(1)
    assert scene.pull(11, "base") == ("staging",)
    assert (asked.PULL, repo, 11) in taken()


def test_a_reconciliation_writes_the_stored_state(scene: Scene, frames: MemoryPublisher) -> None:
    changed = scene.run()
    assert changed == {UUID(ORG)}
    assert [(item.audience, item.frame, item.data) for item in frames.items()] == [
        (Audience("org", UUID(ORG)), "pulls", {"org_id": ORG})
    ]
    # the first repository at once, the second in the middle of the minute; then the three pull requests
    assert scene.operations() == ["reconcile", "pull", "pull", "pull"]
    reconcile = scene.github.queries[0][1]
    assert reconcile["first"]
    assert reconcile["guard"]
    assert reconcile["branch0"] == "refs/heads/develop"
    assert scene.one(
        "SELECT github_id, private, default_branch, open_issues, read_error, reader, reconcile_seconds, read_at"
        " FROM hub.core_repo WHERE full_name = %s",
        NAME,
    ) == (4242, False, "main", 3, None, "ok", 60, FIXED_NOW)
    # an alias without mapping is listed and never read; the docs repository waits for its time
    assert scene.one("SELECT reader, read_at FROM hub.core_repo WHERE alias = 'api'") == ("ok", None)
    assert scene.one("SELECT read_at FROM hub.core_repo WHERE full_name = 'dfxswiss/invented-docs'") == (None,)
    branches = scene.writer.execute(
        "SELECT name, head_sha, ci, ci_counts FROM hub.core_branch b JOIN hub.core_repo r ON r.id = b.repo_id"
        " WHERE r.full_name = %s ORDER BY name",
        (NAME,),
    ).fetchall()
    assert branches == [
        ("develop", D_SHA, "success", {"success": 1}),
        ("main", None, "none", {}),
        ("staging", S_SHA, "failure", {"failure": 1}),
    ]
    assert scene.pull(
        11,
        "state, class, merge_ready, counted, release, ci, ci_counts, mergeable, mergeable_current, review1_count,"
        " review1_result, review1_on_head, review2_result, review2_on_head, comments, comment_id, comment_author,"
        " written_by, author",
    ) == (
        "open",
        "merge_ready",
        True,
        True,
        False,
        "success",
        {"success": 2},
        "clean",
        True,
        1,
        "no_defect",
        True,
        "no_defect",
        True,
        3,
        103,
        "dev-one",
        "reconcile",
        "dev-two",
    )
    assert scene.pull(12, "class, draft, labels, mergeable, ci, author, counted") == (
        "draft",
        True,
        ["wip"],
        "conflict",
        "none",
        "ghost",
        True,
    )
    assert scene.pull(13, "class, release, counted") == ("release", True, False)
    checks = scene.writer.execute(
        "SELECT head_sha, kind, workflow, name, status, conclusion, heavy FROM hub.core_check ORDER BY head_sha, kind,"
        " name"
    ).fetchall()
    # ADR-4554: no check is a heavy suite, on a release head neither
    assert (R_SHA, "check_run", "platform-runner", "run", "completed", "success", False) in checks
    assert (R_SHA, "check_suite", "platform-runner", "platform-runner", "completed", "success", False) in checks
    assert (HEAD, "status", "", "agent/migrations", "completed", "success", False) in checks
    assert (HEAD, "check_run", "platform-pr-check", "test", "completed", "success", False) in checks
    assert scene.writer.execute(
        "SELECT comment_id, run, head_sha, result, defects, author FROM hub.core_review ORDER BY comment_id"
    ).fetchall() == [(102, 1, HEAD, "no_defect", 0, "dev-one"), (103, 2, HEAD, "no_defect", 0, "dev-one")]
    assert scene.changes(11) == [("opened", None, "open", "reconcile")]


def test_a_reconciliation_announces_a_repository_whose_branches_changed(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-4679: the judge of the red branches learns what only the reader found, and nothing of an unchanged read."""
    told: list[UUID] = []
    monkeypatch.setattr("agent_hub.pulls.redbranch.told.announce", lambda repos, **_lists: told.extend(repos))
    scene.run()
    assert scene.repo().id in told
    told.clear()
    scene.run(61)
    assert scene.repo().id not in told
    scene.github.repos[NAME].branches["staging"].contexts[0]["conclusion"] = "SUCCESS"
    scene.github.repos[NAME].branches["staging"].rollup = "SUCCESS"
    scene.run(61)
    assert scene.repo().id in told


def test_a_branch_reconciled_in_the_mirror_process_reaches_the_judge_in_the_hub(
    scene: Scene, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-4679 and ADR-4716: the job that judges the branches runs in the hub alone. Red on the old state: the mirror
    process kept the repository in its own memory, where nobody takes it."""
    monkeypatch.setattr(red_told, "TOLD", red_told.Told())
    with as_the_mirror(scene.context, migrated_db, "branches") as said:
        scene.run()
    assert red_told.TOLD.take() == set()
    for text in said:
        Link(scene.context, HUB).take(text)
    assert scene.repo().id in red_told.TOLD.take()


def test_a_pass_reads_only_what_is_due_and_differs(scene: Scene, frames: MemoryPublisher) -> None:
    scene.run()
    frames.clear()
    assert scene.run(1) == set()
    assert scene.operations() == ["reconcile", "pull", "pull", "pull"]
    # the docs repository in the middle of the minute: its facts, no pull request
    assert scene.run(29) == {UUID(ORG)}
    assert scene.operations()[-1] == "reconcile"
    assert scene.one("SELECT open_issues FROM hub.core_repo WHERE full_name = 'dfxswiss/invented-docs'") == (3,)
    frames.clear()
    # a minute after the first: the core repository again, and nothing differs
    count = len(scene.github.queries)
    assert scene.run(30) == set()
    assert scene.operations()[count:] == ["reconcile"]
    assert frames.items() == []
    # a change at GitHub: the differing pull request alone is read in full
    pull = scene.github.repos[NAME].pulls[12]
    pull.draft, pull.updated = False, "2026-11-21T12:01:00Z"
    count = len(scene.github.queries)
    scene.run(60)
    # both repositories are due again; the differing pull request alone is read in full
    assert scene.operations()[count:] == ["reconcile", "reconcile", "pull"]
    assert scene.github.queries[-1][1]["number"] == 12
    # a boolean reads `true`/`false`, as the webhook hand-off writes it into the same table
    assert ("draft", "true", "false", "reconcile") in scene.changes(12)
    assert ("class", "draft", "conflict", "reconcile") in scene.changes(12)


@pytest.mark.parametrize(
    ("held", "left"), [("", "platform-pr-check"), (derive.apart(2), derive.apart(2))], ids=["no workflow", "apart"]
)
def test_the_reader_keeps_one_row_of_a_run_a_delivery_stored(scene: Scene, held: str, left: str) -> None:
    """Review 1 of #4628: it wrote a second row under the workflow it read, and no delivery ended both. A run a delivery
    kept apart stays so, since the reader does not see what its App contradicts."""
    scene.run()
    scene.writer.execute(
        "UPDATE hub.core_check SET workflow = %s, status = 'in_progress', conclusion = NULL WHERE head_sha = %s"
        " AND kind = 'check_run'",
        (held, HEAD),
    )
    scene.github.repos[NAME].pulls[11].updated = "2026-11-21T12:01:00Z"
    scene.run(60)
    assert scene.writer.execute(
        "SELECT workflow, name, conclusion, github_id FROM hub.core_check WHERE head_sha = %s AND kind = 'check_run'",
        (HEAD,),
    ).fetchall() == [(left, "test", "success", 2)]


def push_of_develop(before: str, after: str) -> dict[str, Any]:
    """GitHub's delivery of a push to `develop` in the fields the hand-off reads."""
    named = {"ref": "refs/heads/develop", "before": before, "after": after, "forced": False}
    return {**named, "repository": {"full_name": NAME}}


def test_a_base_that_moved_without_a_delivery_outdates_its_pull_requests(scene: Scene) -> None:
    """#4601: the delivery of a push was lost. The reconciliation finds the new head of the base: what the hub keeps of
    the open pull requests into it was computed for the head before, so `changed_at` moves beyond the time of every
    fact built until then, and each is read again in the same pass, not only by the next reconciliation. Before, only
    the head of the branch moved, and facts judged under the old definition of the checks stayed usable. A base that
    stands still moves nothing."""
    scene.run()
    scene.run(30)
    before = {number: scene.pull(number, "changed_at")[0] for number in (11, 12, 13)}
    scene.run(30)
    assert {number: scene.pull(number, "changed_at")[0] for number in before} == before
    # not `R_SHA`, the head of pull request 13: a new check there would move that one by itself
    moved = "9" * 40
    scene.github.repos[NAME].branches["develop"] = FakeBranch(moved, "SUCCESS", [check_run("lint", 1)])
    count = len(scene.github.queries)
    scene.run(60)
    found = scene.one("SELECT head_sha FROM hub.core_branch WHERE name = 'develop'")
    assert found == (moved,)
    for number in (11, 12):
        assert scene.pull(number, "changed_at")[0] > scene.clock()  # beyond every fact built until now
    assert scene.pull(13, "changed_at")[0] == before[13]  # its base is `staging`
    asked = [variables["number"] for operation, variables in scene.github.queries[count:] if operation == "pull"]
    assert asked == [11, 12]
    assert scene.pull(11, "mergeable, mergeable_current, merge_ready") == ("clean", True, True)  # as just read
    count = len(scene.github.queries)
    scene.run(60)
    assert "pull" not in scene.operations()[count:]  # read once for the move, not in every reconciliation


def test_a_delivery_that_comes_after_the_reconciliation_outdates_once_more(scene: Scene) -> None:
    """#4601: the reconciliation knew the new head before the delivery of its push came. The late delivery moves the
    pull requests once more, which costs one build; one of an older push never sets the head of the branch back."""
    scene.run()
    scene.github.repos[NAME].branches["develop"] = FakeBranch(R_SHA, "SUCCESS", [check_run("lint", 1)])
    scene.run(60)
    for seq, (old, new) in enumerate(((D_SHA, R_SHA), (S_SHA, D_SHA)), start=1):
        scene.clock.advance(5)
        with scene.writer.transaction():
            handed = handoff.hand_off_safely(scene.writer, "push", push_of_develop(old, new), seq, scene.clock())
        moved = [read.key.number for read in handed if read.reason == "base_moved"]
        assert moved == [11, 12]
        assert scene.one("SELECT head_sha FROM hub.core_branch WHERE name = 'develop'") == (R_SHA,)
    assert scene.pull(11, "mergeable_current") == (False,)


@pytest.mark.parametrize(
    ("by_reconcile", "reason"), [(True, "reconcile"), (False, "pull_request")], ids=["reconciliation", "single-read"]
)
def test_a_read_that_began_before_a_delivery_wrote_the_pull_request_writes_nothing_and_is_read_again(
    scene: Scene, *, by_reconcile: bool, reason: str
) -> None:
    """Follow-up of #4731 and #4777 (to-do 210, MEDIUM): a read of a pull request that began before the hand-off of a
    `pull_request` delivery wrote the row (`read_at` the hub's time of the hand-off, `written_by` `delivery`) wrote its
    older answer over it; after a repository was replaced under its name that answer can be the old pull request of
    the number, whose author and creation time then counted for the new one. Reads are ordered by when they began: the
    older read writes nothing, is no read its reconciliation counts (`Reader.overtaken`) and is queued again
    (`store.Written.refused`): a reconciliation's read as `reconcile`, a read that is no reconciliation's as
    `pull_request`. Red on develop at 12dfc55b: the row took the older answer's title and author."""
    scene.run()
    repo, delivered = scene.repo(), scene.clock() + timedelta(seconds=30)
    with scene.writer.transaction():  # the hand-off of the delivery, after the read below began
        scene.writer.execute(
            "UPDATE hub.core_pull SET title = 'Replaced', author = 'newcomer', read_at = %s, written_by = 'delivery',"
            " delivery_seq = 7 WHERE repo_id = %s AND number = 11",
            (delivered, repo.id),
        )
    older = SimpleNamespace(**{**vars(scene.context), "clock": lambda: delivered - timedelta(seconds=1)})
    changed = scene.reader.loop.run_until_complete(scene.reader.read_pull(older, repo, 11, by_reconcile))
    found = scene.pull(11, "title, author, read_at, written_by")
    assert tuple(found) == ("Replaced", "newcomer", delivered, "delivery"), "the older read wrote over the delivery"
    assert changed is False
    assert Key.pull(repo.id, 11) in scene.reader.overtaken, "the refused read would count for its reconciliation"
    scene.clock.advance(3600)  # past the queue's least interval between two reads of a key
    again = [item for item in scene.reader.queue.take(1000) if item.key == Key.pull(repo.id, 11)]
    assert [(reason in item.reasons) for item in again] == [True], "the refused read was not queued again"


def meanwhile(scene: Scene, patch: pytest.MonkeyPatch, work: Any) -> None:
    """Run `work` once, after GitHub computed its answer to the first page of a reconciliation of `NAME` and before the
    hub has it."""
    answer = scene.github._reconcile
    done: list[bool] = []

    def late(repo: FakeRepo, variables: dict[str, Any]) -> dict[str, Any]:
        found = answer(repo, variables)
        if not done and variables["name"].lower() == NAME.partition("/")[2]:
            done.append(True)
            work()
        return found

    patch.setattr(scene.github, "_reconcile", late)


PUSHED = "9" * 40


@pytest.mark.parametrize("case", ["moved", "moved-and-forced-back", "created"])
def test_a_reconciliation_answered_before_a_delivered_push_never_sets_the_branch_back(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """Follow-up of #4731 and #4777 (MEDIUM): the hand-off of a push to `develop` stored the pushed head while a
    reconciliation waited for GitHub, whose answer names the branch as it was before - another head, or no branch -;
    it wrote the older head over it and marked itself complete. The number of the branch's newest move
    (`agent_hub.pulls.moves`) says that it moved: the row keeps its head, the branch is queued again and no
    reconciliation is marked (`store.BranchWritten.older`). A push forced back to the head the hub knew is such a move
    as well."""
    branches = scene.github.repos[NAME].branches
    if case == "created":
        del branches["develop"]
    scene.run()
    repo = scene.repo()
    pushes, kept = [push_to("develop", D_SHA, PUSHED)], PUSHED
    if case == "created":
        pushes = [push_to("develop", "0" * 40, PUSHED)]
    elif case == "moved-and-forced-back":
        pushes, kept = [*pushes, push_to("develop", PUSHED, D_SHA, forced=True)], D_SHA
        branches["develop"] = FakeBranch(PUSHED, "SUCCESS", [check_run("lint", 1)])  # answered between the two
    scene.clock.advance(60)
    marked = _marks(scene)[1]
    with monkeypatch.context() as patch:
        meanwhile(scene, patch, lambda: hand(scene, *pushes))
        scene.reader.loop.run_until_complete(scene.reader.reconcile(scene.context, repo))
    found = scene.one("SELECT head_sha FROM hub.core_branch WHERE repo_id = %s AND name = 'develop'", repo.id)
    assert found == (kept,), "the older answer set the branch's head back"
    assert _marks(scene)[1] == marked, "the reconciliation of an older answer was marked"
    scene.clock.advance(3600)  # past the queue's least interval between two reads of a key
    again = [item for item in scene.reader.queue.take(1000) if item.key == Key.branch_of(repo.id, "develop")]
    assert [("push" in item.reasons) for item in again] == [True], "the refused branch was not queued again"


ANCESTOR = "6" * 40
"""An earlier head of `develop`, which a push the hub never took forced the branch back to."""


def _refused_and_read_again(scene: Scene, repo: store.Repo, marked: Any, kept: str) -> None:
    """The row of `develop` keeps `kept`, no reconciliation is marked and the branch is queued again."""
    found = scene.one("SELECT head_sha FROM hub.core_branch WHERE repo_id = %s AND name = 'develop'", repo.id)
    assert found == (kept,), "the older answer set the branch's head back"
    assert _marks(scene)[1] == marked, "the reconciliation of an older answer was marked"
    scene.clock.advance(3600)  # past the queue's least interval between two reads of a key
    again = [item for item in scene.reader.queue.take(1000) if item.key == Key.branch_of(repo.id, "develop")]
    assert [("push" in item.reasons) for item in again] == [True], "the refused branch was not queued again"


def test_a_push_forward_to_the_kept_head_again_refuses_an_answer_that_names_the_ancestor(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Follow-up of #4838 (MEDIUM): the kept head and the head of the newest delivered push are `D_SHA`. A push forced
    back to `ANCESTOR` is never delivered, a reconciliation reads `ANCESTOR`, and the plain push from it to `D_SHA`
    again is handed over before the answer is written. That push leaves the kept head and the chain of the pushes as
    they were; the number of the branch's newest move (`agent_hub.pulls.moves`) shows that it moved since GitHub was
    asked, so the answer writes nothing and the branch is read again. Red with a comparison of the head and the chain
    alone: the row took `ANCESTOR`."""
    scene.run()
    repo, branches = scene.repo(), scene.github.repos[NAME].branches
    with scene.writer.transaction():  # a delivered push left the kept head
        scene.writer.execute(
            "UPDATE hub.core_branch SET pushed_sha = head_sha WHERE repo_id = %s AND name = 'develop'", (repo.id,)
        )
    kept = "SELECT head_sha, pushed_sha FROM hub.core_branch WHERE repo_id = %s AND name = 'develop'"
    assert tuple(scene.one(kept, repo.id)) == (D_SHA, D_SHA)
    branches["develop"] = FakeBranch(ANCESTOR, "SUCCESS", [check_run("lint", 1)])  # forced back, not delivered
    scene.clock.advance(60)
    marked = _marks(scene)[1]

    def forward_again() -> None:
        branches["develop"] = FakeBranch(D_SHA, "SUCCESS", [check_run("lint", 1)])
        hand(scene, push_to("develop", ANCESTOR, D_SHA))

    with monkeypatch.context() as patch:
        meanwhile(scene, patch, forward_again)
        scene.reader.loop.run_until_complete(scene.reader.reconcile(scene.context, repo))
    _refused_and_read_again(scene, repo, marked, D_SHA)


def older_relay_takes(scene: Scene, before: str, after: str) -> None:
    """What the relay of the version before writes for a push to `develop`, statement by statement and without this
    version's hand-off: the place (`handoff.PLACE`, the statement of both), the chain, the head where the push starts at
    the kept one, and that no merge state into the branch is current. No number: that version's reader needs none."""
    now, repo = scene.clock(), scene.repo().id
    place = {"full_name": NAME, "name": "develop", "present": True, "received": now, "pushed": None}
    chain = {"after": after, "before": before, "plain": True, "now": now, "repo": repo, "name": "develop"}
    with scene.writer.transaction():
        scene.writer.execute(handoff.PLACE, place)
        scene.writer.execute(handoff.LINEAR, chain)
        scene.writer.execute(
            "UPDATE hub.core_branch SET head_sha = %s, read_at = %s WHERE repo_id = %s AND name = 'develop'"
            " AND unlisted_at IS NULL AND head_sha = %s",
            (after, now, repo, before),
        )
        scene.writer.execute(
            "UPDATE hub.core_pull SET mergeable_current = false, changed_at = %s WHERE repo_id = %s"
            " AND base = 'develop' AND state = 'open' AND mergeable_current",
            (now, repo),
        )


def test_a_push_an_older_relay_took_refuses_an_answer_that_names_the_ancestor(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4884, finding A: a rolling start. The relay of the version before takes the push forward to the kept
    head, which leaves the head and the chain as they were. The database numbers it all the same
    (`core_branch_place_move`), so the older answer writes nothing and the branch is read again. Red without that
    trigger: the row took `ANCESTOR` until the next reconciliation."""
    scene.run()
    repo, branches = scene.repo(), scene.github.repos[NAME].branches
    with scene.writer.transaction():  # a delivered push left the kept head
        scene.writer.execute(
            "UPDATE hub.core_branch SET pushed_sha = head_sha WHERE repo_id = %s AND name = 'develop'", (repo.id,)
        )
    branches["develop"] = FakeBranch(ANCESTOR, "SUCCESS", [check_run("lint", 1)])  # forced back, not delivered
    scene.clock.advance(60)
    marked = _marks(scene)[1]

    def forward_again() -> None:
        branches["develop"] = FakeBranch(D_SHA, "SUCCESS", [check_run("lint", 1)])
        older_relay_takes(scene, ANCESTOR, D_SHA)

    with monkeypatch.context() as patch:
        meanwhile(scene, patch, forward_again)
        scene.reader.loop.run_until_complete(scene.reader.reconcile(scene.context, repo))
    _refused_and_read_again(scene, repo, marked, D_SHA)


@pytest.mark.parametrize("listed", [True, False], ids=["unlisted since", "listed since"])
def test_a_push_to_a_base_listed_or_unlisted_while_github_was_asked_keeps_the_answer_out(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, *, listed: bool
) -> None:
    """Follow-up of #5025: the base is unlisted, or listed again, while GitHub is asked, and pushed in between. The
    number counts the moves of every branch, listed or not, so the answer is no current merge state and GitHub is asked
    again in the same read."""
    scene.run()
    branch = "UPDATE hub.core_branch SET unlisted_at = %s WHERE repo_id = %s AND name = 'develop'"
    times = (None, scene.clock()) if listed else (scene.clock(), None)
    scene.writer.execute(branch, (times[0], scene.repo().id))
    scene.github.repos[NAME].pulls[11].mergeable = "CONFLICTING"

    def switched_and_pushed() -> None:
        scene.writer.execute(branch, (times[1], scene.repo().id))
        hand(scene, push_to("develop", D_SHA, PUSHED))

    assert overtaken(scene, monkeypatch, 11, switched_and_pushed) == [NOT_CURRENT]
    assert scene.pull(11, STATE) == ("conflict", True, False)


def _list_develop(scene: Scene, repo: store.Repo, *branches: str, seconds: int = 1) -> None:
    """The organization's list names `branches` of the repository from now on (`sync._list_branches`)."""
    scene.clock.advance(seconds)
    with scene.writer.transaction():
        sync._list_branches(scene.writer, str(repo.org_id), str(repo.id), branches, scene.clock())


def _unlisted_pushed_and_listed_again(scene: Scene, repo: store.Repo, seconds: int) -> None:
    """`develop` leaves the list, a push moves it, and it is listed again: its row is as it was but for `listed_at`."""
    others = [name for name in repo.branches if name != "develop"]
    kept = "SELECT head_sha, pushed_sha, linear_since, delivered_pushes FROM hub.core_branch WHERE repo_id = %s"
    kept += " AND name = 'develop'"
    before = scene.one(kept, repo.id)
    _list_develop(scene, repo, *others, seconds=seconds)
    hand(scene, push_to("develop", D_SHA, PUSHED))
    _list_develop(scene, repo, *others, "develop", seconds=seconds)
    assert scene.one(kept, repo.id) == before


def _listed_now(scene: Scene, repo: store.Repo) -> None:
    """The listing of `develop` has the hub's time of this moment."""
    listed = "UPDATE hub.core_branch SET listed_at = %s WHERE repo_id = %s AND name = 'develop'"
    with scene.writer.transaction():
        scene.writer.execute(listed, (scene.clock(), repo.id))


CLOCKS = pytest.mark.parametrize("seconds", [1, 0], ids=["the clock advances", "the clock stands still"])


@CLOCKS
def test_a_base_unlisted_pushed_and_listed_again_keeps_no_older_merge_state(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, seconds: int
) -> None:
    """Review 2 of #5195: the read of a pull request begins while its base is listed; GitHub computes its answer, then
    the base is unlisted, pushed and listed again before the answer is written. The push left the row of the base as it
    was, and its number (`agent_hub.pulls.moves`) shows that the merge state of the answer may be that of the head
    before: it is not current, and the same read asks GitHub again. Red before: the row said `mergeable_current`.
    Review 2 of #5265: so it does where the clock shows one time for all."""
    scene.run()
    repo = scene.repo()
    assert scene.pull(11, "mergeable_current") == (True,)
    _listed_now(scene, repo)
    happens = partial(_unlisted_pushed_and_listed_again, scene, repo, seconds)
    assert overtaken(scene, monkeypatch, 11, happens) == [NOT_CURRENT], "the merge state of the head before is current"
    assert scene.pull(11, STATE) == ("clean", True, False)  # the answer of a request after the push


@CLOCKS
def test_a_branch_unlisted_pushed_and_listed_again_refuses_the_older_answer(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, seconds: int
) -> None:
    """Review 2 of #5195: the same cycle during a reconciliation that GitHub answered with another head than the row's,
    the one before the push. The answer writes nothing and no reconciliation is marked. Red before: the row took the
    older head, and where the clock shows one time for all it still did (Review 2 of #5265)."""
    scene.run()
    repo = scene.repo()
    scene.github.repos[NAME].branches["develop"] = FakeBranch(ANCESTOR, "SUCCESS", [check_run("lint", 1)])
    scene.clock.advance(60)
    _listed_now(scene, repo)
    marked = _marks(scene)[1]
    with monkeypatch.context() as patch:
        meanwhile(scene, patch, lambda: _unlisted_pushed_and_listed_again(scene, repo, seconds))
        scene.reader.loop.run_until_complete(scene.reader.reconcile(scene.context, repo))
    found = scene.one("SELECT head_sha FROM hub.core_branch WHERE repo_id = %s AND name = 'develop'", repo.id)
    assert found == (D_SHA,), "the older answer set the branch's head"
    assert _marks(scene)[1] == marked, "the reconciliation of an older answer was marked"


def test_a_branch_unlisted_and_pushed_before_the_write_refuses_the_older_answer(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5265: the branch is unlisted and pushed while GitHub is asked, and listed again only after the
    answer was written. At the write its row is as it was but for `unlisted_at`. The answer names another head, the one
    before the push: it writes neither the head nor the lists, and no reconciliation is marked. Red before: the row took
    the older head, and the branch was listed again with it."""
    scene.run()
    repo = scene.repo()
    others = [name for name in repo.branches if name != "develop"]
    kept = "SELECT head_sha, lists_sha FROM hub.core_branch WHERE repo_id = %s AND name = 'develop'"
    before = tuple(scene.one(kept, repo.id))
    assert before[0] == D_SHA
    scene.github.repos[NAME].branches["develop"] = FakeBranch(ANCESTOR, "SUCCESS", [check_run("lint", 1)])
    scene.clock.advance(60)
    marked = _marks(scene)[1]

    def unlisted_and_pushed() -> None:
        _list_develop(scene, repo, *others)
        hand(scene, push_to("develop", D_SHA, PUSHED))

    with monkeypatch.context() as patch:
        meanwhile(scene, patch, unlisted_and_pushed)
        scene.reader.loop.run_until_complete(scene.reader.reconcile(scene.context, repo))
    _list_develop(scene, repo, *others, "develop")
    assert tuple(scene.one(kept, repo.id)) == before, "the older answer set the branch's head"
    assert _marks(scene)[1] == marked, "the reconciliation of an older answer was marked"


@pytest.mark.parametrize("pushed", [False, True], ids=["not pushed", "a push an older relay took"])
def test_a_branch_unlisted_at_the_write_is_right_once_it_is_listed_again(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, *, pushed: bool
) -> None:
    """#5265 refused each answer for a branch that is unlisted at the write. Here only a push does: without one the
    answer names the branch's head and is written. A push refuses it, also where a relay of the version before took it
    (Review 2 of #4884, finding A: the row took the head of before the push). The first reconciliation after the branch
    is listed again writes the head it has then, with the merge state of an answer after it (ADR-695)."""
    scene.run()
    repo, branches = scene.repo(), scene.github.repos[NAME].branches
    others = [name for name in repo.branches if name != "develop"]
    head = "SELECT head_sha FROM hub.core_branch WHERE repo_id = %s AND name = 'develop'"
    branches["develop"] = FakeBranch(ANCESTOR, "SUCCESS", [check_run("lint", 1)])
    scene.clock.advance(60)

    def unlisted() -> None:
        _list_develop(scene, repo, *others)
        if pushed:
            branches["develop"] = FakeBranch(PUSHED, "SUCCESS", [check_run("lint", 1)])
            older_relay_takes(scene, ANCESTOR, PUSHED)

    with monkeypatch.context() as patch:
        meanwhile(scene, patch, unlisted)
        scene.reader.loop.run_until_complete(scene.reader.reconcile(scene.context, repo))
    assert scene.one(head, repo.id) == (D_SHA if pushed else ANCESTOR,)
    assert scene.pull(11, "mergeable_current") == (False,), "a merge state stands on the head before"
    _list_develop(scene, repo, *others, "develop")
    scene.run(60)
    assert scene.one(head, repo.id) == (PUSHED if pushed else ANCESTOR,)
    assert scene.pull(11, STATE) == ("clean", True, False)


def _list_core(scene: Scene, *entries: CoreRepo) -> None:
    """The organization's list names the repositories `entries` from now on."""
    scene.clock.advance(1)
    with scene.writer.transaction():
        sync.write_list(scene.writer, ORG, entries, {}, scene.clock())


def _cycle(scene: Scene, repo: store.Repo, of: str, *, pushed: bool) -> None:
    """A whole cycle of the list, back to what it was, with a push to `develop` in the middle or without one."""
    others = [name for name in repo.branches if name != "develop"]
    there, gone = partial(_list_develop, scene, repo, *others, "develop"), partial(_list_develop, scene, repo, *others)
    if of == "repository":
        there, gone = partial(_list_core, scene, CORE, DOCS, ALIAS), partial(_list_core, scene, DOCS, ALIAS)
    first, last = (there, gone) if of == "unlisted branch" else (gone, there)
    first()
    hand(scene, *([push_to("develop", D_SHA, PUSHED)] if pushed else []))
    last()


@pytest.mark.parametrize("pushed", [True, False], ids=["pushed meanwhile", "not pushed"])
@pytest.mark.parametrize("of", ["listed branch", "unlisted branch", "repository"])
def test_a_cycle_of_the_list_keeps_an_answer_out_only_with_a_push_in_it(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, of: str, *, pushed: bool
) -> None:
    """Follow-up of #5195, in both directions: while GitHub is asked for a pull request, its base is unlisted and listed
    again, or listed and unlisted again, or the repository itself leaves the list and comes back. The list moves no
    branch, so the answer stands without a push; with one it does not, also where the repository was not listed when
    the push came. Red for the repository while only a listed one numbered a push: no row showed it, and the merge state
    of the head before was current."""
    scene.run()
    repo = scene.repo()
    if of == "unlisted branch":
        _list_develop(scene, repo, *(name for name in repo.branches if name != "develop"))
    scene.github.repos[NAME].pulls[11].mergeable = "CONFLICTING"
    again = overtaken(scene, monkeypatch, 11, partial(_cycle, scene, repo, of, pushed=pushed))
    assert again == ([NOT_CURRENT] if pushed else [])
    assert scene.pull(11, STATE) == ("conflict", True, False)


@pytest.mark.parametrize("pushed", [True, False], ids=["pushed meanwhile", "not pushed"])
@pytest.mark.parametrize("of", ["listed branch", "repository"])
def test_a_cycle_of_the_list_refuses_a_page_only_with_a_push_in_it(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, of: str, *, pushed: bool
) -> None:
    """The same for the page of a reconciliation that names another head than the row: with a push in the cycle it may
    be the one from before the push and writes nothing, without one it is the branch's head and is written."""
    scene.run()
    repo = scene.repo()
    scene.github.repos[NAME].branches["develop"] = FakeBranch(ANCESTOR, "SUCCESS", [check_run("lint", 1)])
    scene.clock.advance(60)
    marked = _marks(scene)[1]
    with monkeypatch.context() as patch:
        meanwhile(scene, patch, partial(_cycle, scene, repo, of, pushed=pushed))
        scene.reader.loop.run_until_complete(scene.reader.reconcile(scene.context, repo))
    if pushed:
        _refused_and_read_again(scene, repo, marked, D_SHA)
    else:
        found = scene.one("SELECT head_sha FROM hub.core_branch WHERE repo_id = %s AND name = 'develop'", repo.id)
        assert found == (ANCESTOR,)


def older_reconciliation_writes(scene: Scene, head: str) -> None:
    """The reconciliation of a hub of the version before found `develop` at `head`: the row and the rows of the pull
    requests into it, without a number (that version's `store.write_branch`)."""
    now, repo = scene.clock(), scene.repo().id
    with scene.writer.transaction():
        scene.writer.execute(
            "UPDATE hub.core_branch SET head_sha = %s WHERE repo_id = %s AND name = 'develop'", (head, repo)
        )
        scene.writer.execute(
            "UPDATE hub.core_pull SET mergeable_current = false, changed_at = %s WHERE repo_id = %s"
            " AND base = 'develop' AND state = 'open'",
            (now, repo),
        )


@pytest.mark.parametrize("wrote", ["an older answer", "a push"])
def test_a_head_an_older_hub_wrote_meanwhile_refuses_the_answer_until_the_branch_is_read_again(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, wrote: str
) -> None:
    """Review 2 of #4884, finding A: a rolling start. The reconciliation of a hub of the version before writes another
    head of the branch while one of this version waits for GitHub, and numbers nothing. Which of the two answers is the
    newer one no row tells, so this one writes nothing and the branch is read again: the head is the one it has then.
    Red while only a number counted: this answer set the head of a push back."""
    scene.run()
    repo, branches = scene.repo(), scene.github.repos[NAME].branches
    written, now_at = (PUSHED, PUSHED) if wrote == "a push" else (ANCESTOR, D_SHA)

    def older_hub_writes() -> None:
        branches["develop"] = FakeBranch(now_at, "SUCCESS", [check_run("lint", 1)])
        older_reconciliation_writes(scene, written)

    scene.clock.advance(60)
    marked = _marks(scene)[1]
    with monkeypatch.context() as patch:
        meanwhile(scene, patch, older_hub_writes)
        scene.reader.loop.run_until_complete(scene.reader.reconcile(scene.context, repo))
    assert scene.pull(11, "mergeable_current") == (False,), "a merge state stands on a head that may be an older one"
    _refused_and_read_again(scene, repo, marked, written)
    scene.run(60)
    assert scene.one("SELECT head_sha FROM hub.core_branch WHERE name = 'develop'") == (now_at,)
    assert scene.pull(11, STATE) == ("clean", True, False)


@pytest.mark.parametrize("by", ["relay", "reconciliation"])
def test_a_move_an_older_hub_wrote_keeps_an_older_merge_state_out(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, by: str
) -> None:
    """Review 2 of #4884, finding A, the merge blocker: the same rolling start for the read of a pull request. The hub
    of the version before takes the push, or its reconciliation finds the new head, and gives it no number; the answer
    GitHub computed for the head before is no current merge state, and the same read asks GitHub again. Red before: the
    row said `clean` and current until the next reconciliation, for up to 60 seconds."""
    scene.run()
    fake = scene.github.repos[NAME]

    def older_hub_moves_the_base() -> None:
        fake.branches["develop"] = FakeBranch(PUSHED, "SUCCESS", [check_run("lint", 1)])
        fake.pulls[11].mergeable = "CONFLICTING"
        if by == "relay":
            older_relay_takes(scene, D_SHA, PUSHED)
        else:
            older_reconciliation_writes(scene, PUSHED)

    assert overtaken(scene, monkeypatch, 11, older_hub_moves_the_base) == [NOT_CURRENT]
    assert scene.pull(11, STATE) == ("conflict", True, False)


def test_a_push_while_the_repository_was_not_listed_leaves_no_merge_state_current(scene: Scene) -> None:
    """Review 2 of #4884, finding C: the base is pushed while the repository is off the list. After it is listed again
    GitHub first answers without a merge state, which keeps the last one as the row has it; the row says since the push
    that it is not current, so the one of before the push never passes for the present one. Red while that push gave a
    number alone: the row said `clean` and current."""
    scene.run()
    repo = scene.repo()
    assert scene.pull(11, STATE) == ("clean", True, False)
    _cycle(scene, repo, "repository", pushed=True)
    scene.github.repos[NAME].pulls[11].mergeable = "UNKNOWN"
    scene.reader.queue.enqueue(Key.pull(repo.id, 11), "pull_request")
    scene.run(3)
    assert scene.pull(11, STATE) == ("clean", False, True)


def test_a_merge_of_the_hub_s_own_keeps_an_older_merge_state_out(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #4884, finding D: the hub merges another pull request into the base while GitHub's answer for this
    one is under way, and the delivery of that push comes later. The merge counts as a move of its base, in this
    repository alone, so the answer is kept out and GitHub is asked again. Red while the merge made only the facts
    old."""
    scene.run()
    row: list[Any] = [None] * (len(executor.C.split(",")))
    row[executor.ORG], row[executor.REPO], row[executor.BASE], row[executor.NUMBER] = ORG, NAME, "develop", 1
    numbers = "SELECT r.full_name, m.name, m.moved FROM hub.core_base_move m JOIN hub.core_repo r ON r.id = m.repo_id"
    before = set(scene.writer.execute(numbers).fetchall())

    def merges() -> None:
        scene.github.repos[NAME].pulls[11].mergeable = "CONFLICTING"
        executor._base_moved(scene.context.pool, scene.clock(), tuple(row))

    assert overtaken(scene, monkeypatch, 11, merges) == [NOT_CURRENT]
    assert scene.pull(11, STATE) == ("conflict", True, False)
    given = set(scene.writer.execute(numbers).fetchall()) - before
    assert [found[:2] for found in given] == [(NAME, "develop")]


def test_a_branch_listed_again_and_pushed_while_github_was_asked_refuses_the_older_answer(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Follow-up of #4838 (MEDIUM): `develop` is unlisted after the reconciliation took the listed branches and before
    it noted the newest move of the repository (`moves.newest`), then listed again and pushed while GitHub answers with
    the head before the push. The number counts the moves of every branch, listed or not: this one moved, so the answer
    writes nothing and the branch is read again. Red with a snapshot of the listed branches that lacked this one and so
    disabled the comparison: the row took `D_SHA` over the pushed head."""
    scene.run()
    repo = scene.repo()
    assert "develop" in repo.branches
    branch = "UPDATE hub.core_branch SET unlisted_at = %s WHERE repo_id = %s AND name = 'develop'"
    with scene.writer.transaction():
        scene.writer.execute(branch, (scene.clock(), repo.id))
    scene.clock.advance(60)
    marked = _marks(scene)[1]

    def listed_again_and_pushed() -> None:
        with scene.writer.transaction():
            scene.writer.execute(branch, (None, repo.id))
        hand(scene, push_to("develop", D_SHA, PUSHED))

    with monkeypatch.context() as patch:
        meanwhile(scene, patch, listed_again_and_pushed)
        scene.reader.loop.run_until_complete(scene.reader.reconcile(scene.context, repo))
    _refused_and_read_again(scene, repo, marked, PUSHED)


@pytest.mark.parametrize("head", [D_SHA, PUSHED], ids=["the-stored-head", "a-new-head-without-its-delivery"])
def test_a_check_of_the_stored_head_during_a_reconciliation_refuses_nothing(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, head: str
) -> None:
    """A check of a listed branch's stored head moves `hub.core_branch.read_at` while GitHub is asked. The answer is
    written, the reconciliation completes and is marked, and the row's time never goes back: when it names the stored
    head (Review 1 of #4838), and also when it names a new head whose push was never delivered (Review 2 of #4838, red
    with the order by `read_at`: each check of the old head refused the new one, so continuous checks kept every
    reconciliation from completing)."""
    scene.run()
    repo, checked = scene.repo(), scene.clock() + timedelta(seconds=90)
    scene.github.repos[NAME].branches["develop"] = FakeBranch(head, "SUCCESS", [check_run("lint", 1)])

    def check() -> None:
        with scene.writer.transaction():
            scene.writer.execute(
                "UPDATE hub.core_branch SET read_at = %s WHERE repo_id = %s AND name = 'develop'", (checked, repo.id)
            )

    with monkeypatch.context() as patch:
        meanwhile(scene, patch, check)
        scene.run(60)
    branch = "SELECT head_sha, read_at FROM hub.core_branch WHERE repo_id = %s AND name = 'develop'"
    assert tuple(scene.one(branch, repo.id)) == (head, checked)
    assert scene.reader.reconciling == {}
    assert _marks(scene) == (scene.clock(), scene.clock()), "the reconciliation did not complete"


def test_the_first_page_of_a_reconciliation_does_not_wait_for_the_disk(
    scene: Scene, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Routes wait for the pull requests into a moved branch until the page is committed (ADR-3826, fifth amendment,
    point 2); a page a crash of the database loses is read again. Red before: the commit kept them for its flush."""
    scene.run()
    scene.github.repos[NAME].branches["develop"] = FakeBranch(PUSHED, "SUCCESS", [check_run("lint", 1)])
    name, write, keep = "the first page", scene.reader._write_first, scene.reader._chain

    with watched_pool(migrated_db) as (pool, commits):
        watched = SimpleNamespace(**{**vars(scene.context), "pool": pool})

        def write_first(_context: Any, *args: Any, **more: Any) -> Any:
            with timing.attributed(name):
                return write(watched, *args, **more)

        def chain(*args: Any, **more: Any) -> bool:  # commits before the page, and holds no pull request
            with timing.attributed("the chain"):
                return keep(*args, **more)

        monkeypatch.setattr(scene.reader, "_write_first", write_first)
        monkeypatch.setattr(scene.reader, "_chain", chain)
        scene.run(60)
    assert commits.none_waited(name) >= 1
    branch = "SELECT head_sha FROM hub.core_branch WHERE repo_id = %s AND name = 'develop'"
    assert tuple(scene.one(branch, scene.repo().id)) == (PUSHED,)


def test_a_reconciliation_completes_once_its_refused_read_is_read_again(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole way: a reconciliation queues the read of a changed pull request; a `pull_request` delivery writes the
    row after that read began, so the read is refused and the reconciliation waits; the retry, which began after the
    delivery, writes the row and completes the reconciliation, marked with its start."""
    scene.run()
    repo = scene.repo()
    pull = scene.github.repos[NAME].pulls[12]
    pull.title, pull.updated = "01a273cf - Hub pulls: renamed", "2026-11-21T14:01:00Z"
    answer = scene.github._pull
    delivered: list[Any] = []

    def late(fake: FakeRepo, variables: dict[str, Any]) -> dict[str, Any] | None:
        found = answer(fake, variables)
        if not delivered:  # the hand-off of a delivery after the first read began
            delivered.append(scene.clock() + timedelta(seconds=1))
            with scene.writer.transaction():
                scene.writer.execute(
                    "UPDATE hub.core_pull SET read_at = %s, written_by = 'delivery', delivery_seq = 7"
                    " WHERE repo_id = %s AND number = 12",
                    (delivered[0], repo.id),
                )
        return found

    with monkeypatch.context() as patch:
        patch.setattr(scene.github, "_pull", late)
        scene.run(60)
    started = FIXED_NOW + timedelta(seconds=60)
    assert delivered, "the reconciliation queued no read of #12"
    assert _marks(scene) == (started, FIXED_NOW), "the refused read completed the reconciliation"
    assert Key.pull(repo.id, 12) in scene.reader.reconciling[repo.id].keys
    assert scene.pull(12, "title, written_by") == ("01a273cf - Hub pulls: an invented change", "delivery")
    scene.run(3)  # past the queue's least interval: the retry
    assert scene.pull(12, "title") == ("01a273cf - Hub pulls: renamed",)
    assert scene.reader.reconciling == {}
    assert _marks(scene) == (started, started)


@pytest.mark.parametrize("kind", ["branch", "pull"])
def test_a_run_that_waits_for_its_place_orders_the_next_read(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """Review 2 of #4974: a run began while GitHub was asked, and the mirror proves its pass. It counts at once, and the
    reader asks again by itself, since no delivery orders a read of a branch; that read gives the run its place."""
    scene.run()
    repo, head = scene.repo(), D_SHA if kind == "branch" else HEAD
    key = Key.branch_of(repo.id, "develop") if kind == "branch" else Key.pull(repo.id, 11)

    def begins() -> None:
        scene.clock.advance(1)
        now = scene.clock()
        began = handoff.Check("check_run", head, "late", "in_progress", None, 99, now, None, now, apart=True)
        core = handoff.Repo(repo.id, UUID(str(repo.org_id)), "develop", frozenset(repo.branches))
        with scene.writer.transaction():
            assert handoff.write_check(scene.writer, core, began, now)
            scene.writer.execute(
                "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, app_id, app_slug, status, conclusion,"
                " fact_digest, seq, as_of, written_at, source, owner) SELECT 99, github_id, %s, 'late', 777, 'vendor',"
                " 'completed', 'success', sha256('f'), 1, %s, %s, 'delivery', 'dfxswiss' FROM hub.core_repo"
                " WHERE id = %s",
                (head, now, now, repo.id),
            )

    row = "SELECT workflow, conclusion FROM hub.core_check WHERE github_id = 99"
    with monkeypatch.context() as patch:
        if kind == "branch":
            meanwhile(scene, patch, begins)
            scene.clock.advance(60)
            scene.reader.loop.run_until_complete(scene.reader.reconcile(scene.context, repo))
        else:
            answer = scene.github._pull
            done: list[bool] = []

            def late(fake: FakeRepo, variables: dict[str, Any]) -> dict[str, Any] | None:
                found = answer(fake, variables)
                if not done:
                    done.append(True)
                    begins()
                return found

            patch.setattr(scene.github, "_pull", late)
            scene.clock.advance(3)
            scene.reader.loop.run_until_complete(scene.reader.read_pull(scene.context, repo, 11, by_reconcile=False))
    assert tuple(scene.one(row)) == (derive.apart(99), "success")
    table, which = ("core_branch", "name = 'develop'") if kind == "branch" else ("core_pull", "number = 11")
    assert scene.one(f"SELECT ci FROM hub.{table} WHERE repo_id = %s AND {which}", repo.id) == ("success",)
    scene.clock.advance(3600)  # past the queue's least interval between two reads of a key
    assert key in [item.key for item in scene.reader.queue.take(1000)]
    if kind == "branch":
        scene.reader.loop.run_until_complete(scene.reader.reconcile(scene.context, repo))
    else:
        scene.reader.loop.run_until_complete(scene.reader.read_pull(scene.context, repo, 11, by_reconcile=False))
    assert tuple(scene.one(row)) == ("", "success")


def test_a_read_error_of_an_older_read_writes_nothing(scene: Scene) -> None:
    """To-do 223: a read GitHub refused for the repository writes its read error only when it began no earlier than the
    read the row holds (`store.set_read_error`), so an older refusal never covers a newer successful read."""
    scene.run()
    repo = scene.repo()
    state = "SELECT read_error, read_at FROM hub.core_repo WHERE id = %s"
    newer = scene.one(state, repo.id)[1]
    assert newer is not None
    scene.github.errors[NAME] = "FORBIDDEN"
    older = SimpleNamespace(**{**vars(scene.context), "clock": lambda: newer - timedelta(seconds=1)})
    assert scene.reader.loop.run_until_complete(scene.reader.reconcile(older, repo)) is False
    assert tuple(scene.one(state, repo.id)) == (None, newer), "the older read error was written"
    later = SimpleNamespace(**{**vars(scene.context), "clock": lambda: newer + timedelta(seconds=1)})
    assert scene.reader.loop.run_until_complete(scene.reader.reconcile(later, repo)) is True
    error, at = scene.one(state, repo.id)
    assert (error in store.READ_ERRORS, at) == (True, newer + timedelta(seconds=1))


NEXT = "release/next"
"""A base the hub does not list."""


def push_to(branch: str, before: str, after: str, *, forced: bool = False) -> dict[str, Any]:
    return {**push_of_develop(before, after), "ref": f"refs/heads/{branch}", "forced": forced}


def hand(scene: Scene, *payloads: dict[str, Any]) -> None:
    """Hand the pushes over as the relay does, each in its transaction; what they queue is left out, so a test sees the
    reader's own retry. A hand-off that failed answers a plain list; one that queues nothing, `handoff.Reads`."""
    for seq, payload in enumerate(payloads, start=1):
        with scene.writer.transaction():
            handed = handoff.hand_off_safely(scene.writer, "push", payload, seq, scene.clock())
        assert isinstance(handed, handoff.Reads)


STATE = "mergeable, mergeable_current, mergeable_pending_since IS NOT NULL"


def overtaken(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, number: int, happens: Callable[[], object], *, times: int = 1
) -> list[tuple[Any, ...]]:
    """Have the pull request read; `happens` comes after GitHub computed an answer and before the hub has it, for the
    first `times` answers. The row (`STATE`, `merge_ready`) as each further request of the same read finds it."""
    answer = scene.github._pull
    asked: list[tuple[Any, ...]] = []

    def late(repo: FakeRepo, variables: dict[str, Any]) -> dict[str, Any] | None:
        asked.append(scene.pull(number, f"{STATE}, merge_ready"))
        found = answer(repo, variables)
        if len(asked) <= times:
            happens()
        return found

    scene.reader.queue.enqueue(Key.pull(scene.repo().id, number), "pull_request")
    with monkeypatch.context() as patch:
        patch.setattr(scene.github, "_pull", late)
        count = len(scene.github.queries)
        scene.run(3)
    assert scene.operations()[count:] == ["pull"] * len(asked)
    return asked[1:]


NOT_CURRENT = ("clean", False, True, False)
"""The row after an answer the base moved under: the state before, not current, waiting, not ready."""


@pytest.mark.parametrize(("answered", "kept"), [("MERGEABLE", "clean"), ("CONFLICTING", "conflict")])
@pytest.mark.parametrize(
    "pushes",
    [
        (push_to("develop", D_SHA, R_SHA),),
        (push_to("develop", D_SHA, R_SHA), push_to("develop", R_SHA, D_SHA, forced=True)),
        (push_to(NEXT, D_SHA, R_SHA),),
    ],
    ids=["a listed base", "a listed base moved and forced back", "an unlisted base"],
)
@pytest.mark.parametrize("current", [True, False], ids=["current before", "not current before"])
def test_an_answer_the_base_moved_under_is_no_current_merge_state(
    scene: Scene,
    monkeypatch: pytest.MonkeyPatch,
    pushes: tuple[dict[str, Any], ...],
    answered: str,
    kept: str,
    *,
    current: bool,
) -> None:
    """Review 2 of #4601: the push invalidated the merge state while GitHub's answer, computed for the tip before, was
    under way, and the write made it current again; its readers then name the listed tip as its base. Now the answer is
    kept out, and GitHub is asked again in the same read (Review 2 of #4721: no wait); that request began after the move
    and its answer is written."""
    pull = scene.github.repos[NAME].pulls[11]
    pull.base = pushes[0]["ref"].removeprefix("refs/heads/")
    scene.run()
    assert scene.pull(11, STATE) == ("clean", True, False)
    if not current:
        hand(scene, push_to(pull.base, S_SHA, D_SHA))
    pull.mergeable = answered
    assert overtaken(scene, monkeypatch, 11, lambda: hand(scene, *pushes)) == [NOT_CURRENT]
    assert scene.pull(11, STATE) == (kept, True, False)


def test_a_push_to_another_branch_leaves_an_answer_under_way_current(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene.run()
    scene.github.repos[NAME].pulls[11].mergeable = "CONFLICTING"
    assert overtaken(scene, monkeypatch, 11, lambda: hand(scene, push_to("staging", S_SHA, R_SHA))) == []
    assert scene.pull(11, STATE) == ("conflict", True, False)


def test_the_first_answer_of_a_pull_request_into_an_unlisted_base_is_current_at_once(scene: Scene) -> None:
    """Review 2 of #4721, finding 1: a push to a base the hub does not list left its trace on the pull requests into it
    alone, so the definite answer to the first read of an unknown one waited two seconds for a second read. The number
    of the moves stands for every base, so no answer waits (KONZEPT E-105)."""
    scene.github.repos[NAME].pulls[11].base = NEXT
    scene.run()
    assert scene.operations() == ["reconcile", "pull", "pull", "pull"]
    assert scene.pull(11, STATE) == ("clean", True, False)


@pytest.mark.parametrize(
    "before",
    ["state = 'closed', closed_at = updated_at", "base = 'main'"],
    ids=["closed at the hub, open at GitHub", "on another base at the hub"],
)
def test_a_push_the_row_did_not_show_keeps_the_answer_out(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, before: str
) -> None:
    """Review 2 of #4721, finding 2: a push outdates the open pull requests into its branch. One the hub holds as closed
    or on another base is none of them, so its row stays as it was, and the answer for the tip before the push became
    current with the reopening or the new base that same answer brought."""
    pull = scene.github.repos[NAME].pulls[11]
    pull.base = NEXT
    scene.run()
    scene.writer.execute(f"UPDATE hub.core_pull SET {before} WHERE number = 11")
    pull.mergeable = "CONFLICTING"
    moved = push_to(NEXT, D_SHA, R_SHA)
    assert overtaken(scene, monkeypatch, 11, lambda: hand(scene, moved)) == [NOT_CURRENT]
    assert scene.pull(11, f"state, base, {STATE}") == ("open", NEXT, "conflict", True, False)


@pytest.mark.parametrize(
    "before",
    ["state = 'closed', closed_at = updated_at", "base = 'main'"],
    ids=["closed at the hub, open at GitHub", "on another base at the hub"],
)
def test_a_state_of_before_the_reopening_or_the_new_base_is_not_current(scene: Scene, before: str) -> None:
    """The same finding: such a push may have come while the row was closed or on the other base, and GitHub still
    computes. The answer without a state then kept the last one current, though its base may have moved since."""
    pull = scene.github.repos[NAME].pulls[11]
    pull.base = NEXT
    scene.run()
    scene.writer.execute(f"UPDATE hub.core_pull SET {before} WHERE number = 11")
    hand(scene, push_to(NEXT, D_SHA, R_SHA))
    pull.mergeable = "UNKNOWN"
    scene.reader.queue.enqueue(Key.pull(scene.repo().id, 11), "pull_request")
    scene.run(3)
    assert scene.pull(11, STATE) == ("clean", False, True)


def found_at(scene: Scene, head: str) -> None:
    """The reconciliation of the other process finds `develop` at `head`."""
    branches = (Branch("develop", head, "SUCCESS", ()),)
    with scene.writer.transaction():
        repo = next(repo for repo in store.listed(scene.writer) if repo.full_name == NAME)
        store.lock_branches(scene.writer, repo, branches)
        store.lock_pulls(scene.writer, repo, branches)
        store.write_branch(scene.writer, repo, branches[0], scene.clock())


def test_a_reconciliation_writes_each_pull_request_into_a_moved_base_once(scene: Scene) -> None:
    """Each write of a row runs the triggers of the table and keeps its history, while a device's report or the close of
    a task waits for it (`agent_hub.pulls.locks`). Red before: the merge state and the time of the change were two
    writes of every row."""
    scene.run()
    branches, moved = (Branch("develop", R_SHA, "SUCCESS", ()),), scene.clock() + timedelta(seconds=30)
    # what the session wrote and the statistics do not hold yet, so the writes here are the difference
    updated = "SELECT pg_catalog.pg_stat_get_xact_tuples_updated('hub.core_pull'::regclass)"
    with scene.writer.transaction():
        [before] = scene.one(updated)
        repo = next(repo for repo in store.listed(scene.writer) if repo.full_name == NAME)
        store.lock_branches(scene.writer, repo, branches)
        store.lock_pulls(scene.writer, repo, branches)
        outdated = store.write_branch(scene.writer, repo, branches[0], scene.clock(), written=moved)[1]
        assert scene.one(updated) == (before + len(outdated),)
    assert outdated == {11, 12}
    for number in outdated:
        found = scene.pull(number, "mergeable_current, changed_at")
        assert found == (False, moved + timedelta(microseconds=1))


def head_checks(count: int, *, conclusion: str = "success") -> tuple[Check, ...]:
    return tuple(
        Check("check_run", f"check {n}", "CI", "completed", conclusion, 500 + n, None, None) for n in range(count)
    )


def test_the_checks_of_a_head_are_written_in_the_same_few_statements_however_many(scene: Scene) -> None:
    """The reconciliation and the read of a pull request hold rows meanwhile that routes of the Agent API wait for
    (`agent_hub.pulls.locks`), so their hold must not grow by a request to the database with each check. Red before:
    one statement for each."""
    scene.run()
    repo = next(repo for repo in store.listed(scene.writer) if repo.full_name == NAME)
    asked: list[Any] = []

    def execute(*args: Any) -> Any:
        asked.append(args[0])
        return scene.writer.execute(*args)

    def write(head: str, checks: tuple[Check, ...]) -> int:
        asked.clear()
        with scene.writer.transaction():
            branch = Branch("develop", head, "SUCCESS", checks)
            store.write_branch(SimpleNamespace(execute=execute), repo, branch, scene.clock())
        return len(asked)

    few = write("7" * 40, head_checks(2))
    assert write("8" * 40, head_checks(40)) == few
    stored = "SELECT count(*), count(DISTINCT id) FROM hub.core_check WHERE head_sha = %s AND conclusion = %s"
    assert scene.one(stored, "8" * 40, "success") == (40, 40)
    # the same runs again with another result: each row is overwritten, none is added
    assert write("8" * 40, head_checks(40, conclusion="failure")) <= few
    assert scene.one(stored, "8" * 40, "failure") == (40, 40)
    assert scene.one(stored, "8" * 40, "success") == (0, 0)


def test_of_two_statuses_of_one_context_in_an_answer_the_last_one_is_stored(scene: Scene) -> None:
    """One statement cannot write a row twice; written one after the other, the last one stayed."""
    scene.run()
    ends = ((1, "failure"), (2, "success"))
    twice = tuple(Check("status", "deploy", "", "completed", end, n, None, None) for n, end in ends)
    repo = next(repo for repo in store.listed(scene.writer) if repo.full_name == NAME)
    with scene.writer.transaction():
        store.write_branch(scene.writer, repo, Branch("develop", "7" * 40, "SUCCESS", twice), scene.clock())
    found = scene.one("SELECT conclusion, github_id FROM hub.core_check WHERE head_sha = %s", "7" * 40)
    assert found == ("success", 2)


def test_a_base_the_reconciliation_found_elsewhere_and_back_again_keeps_the_answer_out(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4721, finding 3: the listed branch went to another head and back, both found by a reconciliation
    without a delivery, so its row was the same before and after GitHub's answer, which may be the one for the head in
    between."""
    scene.run()
    scene.github.repos[NAME].pulls[11].mergeable = "CONFLICTING"

    def away_and_back() -> None:
        found_at(scene, R_SHA)
        found_at(scene, D_SHA)

    assert overtaken(scene, monkeypatch, 11, away_and_back) == [NOT_CURRENT]
    assert scene.pull(11, STATE) == ("conflict", True, False)


def test_a_page_of_between_two_moves_other_reads_found_takes_neither_back(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same finding for a page: other reads found the branch elsewhere and back again while GitHub's answer, which
    names the head in between, was under way. Its head, its last push and the chain of its pushes are those of before
    the request, so only the number tells the move. The other branches of the page are written, and the next
    reconciliation writes this one."""
    scene.run()
    repo, branches = scene.repo(), scene.github.repos[NAME].branches
    branches["develop"] = FakeBranch(R_SHA, "SUCCESS", [check_run("lint", 1)])
    branches["staging"] = FakeBranch("8" * 40, "SUCCESS", [check_run("lint", 5, suite_id=901)])

    def away_and_back() -> None:
        found_at(scene, R_SHA)
        found_at(scene, D_SHA)

    heads = "SELECT head_sha FROM hub.core_branch WHERE name = %s AND head_sha IS NOT NULL"
    scene.clock.advance(60)
    marked = _marks(scene)[1]
    with monkeypatch.context() as patch:
        meanwhile(scene, patch, away_and_back)
        scene.reader.loop.run_until_complete(scene.reader.reconcile(scene.context, repo))
    assert (scene.one(heads, "develop"), scene.one(heads, "staging")) == ((D_SHA,), ("8" * 40,))
    assert _marks(scene)[1] == marked, "the reconciliation of an older answer was marked"
    branches["develop"] = FakeBranch("9" * 40, "SUCCESS", [check_run("lint", 1)])
    scene.run(60)
    assert scene.one(heads, "develop") == ("9" * 40,)


REVIEWED = (
    "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, run, head_sha, result, defects, model_read,"
    " author, at, read_at) SELECT gen_random_uuid(), p.org_id, p.repo_id, p.number, %s, 1, p.head_sha, 'no_defect', 0,"
    " true, 'dev-four', p.changed_at, p.changed_at + interval '1 second' FROM hub.core_pull p WHERE p.number = 11"
)


def test_reviews_during_each_read_keep_no_merge_state_out(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #4721, finding 6: every change of a pull request into an unlisted base counted as a move of the base,
    so reviews that arrived during each read kept the merge state of a base at rest from ever being current."""
    pull = scene.github.repos[NAME].pulls[11]
    pull.base = NEXT
    scene.run()
    comments = itertools.count(900)

    def reviewed() -> None:
        before = scene.pull(11, "changed_at")
        scene.writer.execute(REVIEWED, (next(comments),))
        assert scene.pull(11, "changed_at") > before

    for answered, kept in (("CONFLICTING", "conflict"), ("MERGEABLE", "clean")):
        pull.mergeable = answered
        assert overtaken(scene, monkeypatch, 11, reviewed) == []
        assert scene.pull(11, STATE) == (kept, True, False)


def test_a_base_that_moves_under_every_answer_goes_back_into_the_queue_without_a_delay(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The read asks at most `reader.OVERTAKEN_READS` times, so a base that never rests keeps no other read waiting;
    then the pull request is due again at once, and the first answer no push overtakes is current. Only that one counts
    as an answer for the tries of a missing check run (`Reader._answer`)."""
    pull = scene.github.repos[NAME].pulls[11]
    scene.run()
    kept = {known.number: answer for known, answer in scene.reader.answers.items()}[11]
    pull.mergeable = "CONFLICTING"
    queued: list[tuple[str, float]] = []
    enqueue = scene.reader.queue.enqueue

    def noted(key: Key, reason: str, *, delay: float = 0.0) -> bool:
        queued.append((reason, delay))
        return enqueue(key, reason, delay=delay)

    monkeypatch.setattr(scene.reader.queue, "enqueue", noted)
    moves = itertools.count(1)

    def moved() -> None:
        hand(scene, push_to("develop", D_SHA, f"{next(moves):040x}"))

    asked = overtaken(scene, monkeypatch, 11, moved, times=reader.OVERTAKEN_READS)
    assert asked == [NOT_CURRENT] * (reader.OVERTAKEN_READS - 1)
    assert scene.pull(11, STATE) == ("clean", False, True)
    assert queued == [("pull_request", 0.0), ("base_moved", 0.0)]
    assert kept in scene.reader.answers.values()
    scene.run(3)
    assert scene.pull(11, STATE) == ("conflict", True, False)
    assert kept not in scene.reader.answers.values()


# --- the lock order of the writers of a repository's heads (`agent_hub.pulls.locks`) --------------------------------


def beside(
    db: HubDatabase,
    scene: Scene,
    monkeypatch: pytest.MonkeyPatch,
    *,
    after: tuple[str, str | int | None],
    work: Any,
    seconds: float = 60,
) -> set[UUID]:
    """Run the reader's next pass, a reconciliation unless `seconds` says a shorter time, and in the middle of its first
    transaction another writer beside it: once the store's function `after` (for that branch or pull request) returned,
    `work` starts on a connection of its own, and the reader goes on when it ended or waits for a lock. An error of
    either one, such as PostgreSQL's `DeadlockDetected`, is raised."""
    name, which = after
    write = getattr(store, name)
    ended: list[BaseException | None] = []
    threads: list[threading.Thread] = []
    pid: list[int] = []

    def other() -> None:
        try:
            with db.connect(db.writer_role, autocommit=True) as connection:
                pid.append(connection.info.backend_pid)
                with connection.transaction():
                    work(connection)
            ended.append(None)
        except BaseException as error:
            ended.append(error)

    def settled() -> bool:
        if ended:
            return True
        return bool(pid) and bool(scene.one("SELECT cardinality(pg_catalog.pg_blocking_pids(%s))", pid[0])[0])

    def wrote(connection: Any, repo: Any, *args: Any, **more: Any) -> Any:
        found = write(connection, repo, *args, **more)
        if not threads and repo.full_name == NAME and (which is None or getattr(args[0], "name", args[0]) == which):
            threads.append(threading.Thread(target=other, daemon=True))
            threads[0].start()
            deadline = time.monotonic() + 20
            while not settled():
                assert time.monotonic() < deadline
                time.sleep(0.01)
        return found

    monkeypatch.setattr(store, name, wrote)
    changed = scene.run(seconds)
    [thread] = threads
    thread.join(20)
    assert ended == [None]
    return changed


ORDER = (
    "core_check_head:",
    r"UPDATE hub\.core_repo\b|FROM hub\.core_repo\b.*FOR (NO KEY )?UPDATE",
    "core_heads:",
    "core_pull_claimed:|core_pull_title_lock",
    r"(UPDATE|INSERT INTO|DELETE FROM) hub\.core_(pull|branch|check)\b"
    r"|FROM hub\.core_(pull|branch|check)\b.*FOR (NO KEY )?UPDATE",
)
"""The statements that take each step of the order of `agent_hub.pulls.locks`: 0 the commits, 1 the row of the
repository, 2 the heads, 3 the claims, 4 the rows."""


def test_every_writer_of_the_heads_takes_its_locks_in_one_order(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """The order of `agent_hub.pulls.locks` on every path that takes the lock of the heads, read from the statements of
    each transaction: no commit is locked after a later step, and no later step comes before an earlier one."""
    scene.run()
    scene.run(5)
    taken: dict[str, dict[tuple[int, str], None]] = {}
    execute: Any = psycopg.Connection.execute

    def recorded(self: Any, query: Any, params: Any = None, **more: Any) -> Any:
        step = next((step for step, found in enumerate(ORDER) if re.search(found, str(query), re.DOTALL)), None)
        if step is not None:
            own = "SELECT virtualtransaction FROM pg_locks WHERE pid = pg_backend_pid() AND locktype = 'virtualxid'"
            transaction = execute(self, own).fetchone()[0]
            taken.setdefault(transaction, {})[(step, str(params) if step == 0 else "")] = None
        return execute(self, query, params, **more)

    monkeypatch.setattr(psycopg.Connection, "execute", recorded)

    def steps(work: Any) -> set[tuple[int, ...]]:
        taken.clear()
        work()
        found = [[step for step, _ in locked] for locked in taken.values()]
        with_heads = [order for order in found if 2 in order]
        assert with_heads == [sorted(order) for order in with_heads]
        return {tuple(dict.fromkeys(order)) for order in with_heads}

    def handed(event: str, payload: dict[str, Any]) -> set[tuple[int, ...]]:
        def work() -> None:
            with scene.writer.transaction():
                handoff.hand_off_safely(scene.writer, event, payload, 1, scene.clock())

        return steps(work)

    def check(slug: str, when: str, **repository: Any) -> dict[str, Any]:
        run = {"id": 41, "name": "build", "head_sha": HEAD, "status": "completed", "conclusion": "success"}
        named = {**run, "completed_at": when, "app": {"id": 6080269, "slug": slug}}
        return {"action": "completed", "check_run": named, "repository": {"full_name": NAME, **repository}}

    # the first page of a reconciliation and the read of a pull request
    scene.github.repos[NAME].branches["staging"] = FakeBranch("8" * 40, "SUCCESS", [check_run("lint", 6)])
    assert (0, 1, 2, 4) in steps(lambda: scene.run(60))
    scene.github.repos[NAME].pulls[11].title = "Hub pulls: another title"
    scene.reader.queue.enqueue(Key.pull(scene.repo().id, 11), "pull_request")
    assert steps(lambda: scene.run(3)) == {(0, 2, 3, 4)}
    # a push; a check whose delivery names no ID of its repository, so it gives no sign before, and one that does
    assert handed("push", push_of_develop(D_SHA, "9" * 40)) == {(1, 2, 4)}
    assert handed("check_run", check("other-ci", "2026-11-21T12:01:00Z")) == {(0, 2, 4)}
    assert handed("check_run", check("other-ci", "2026-11-21T12:02:00Z", id=8)) == {(0, 1, 2, 4)}
    # the same run proves to be a display of the hub, and its row goes (`handoff.retire_check`)
    rows = "SELECT count(*) FROM hub.core_check WHERE github_id = 41"
    assert scene.one(rows) == (1,)
    assert handed("check_run", check("dfx-agent", "2026-11-21T12:03:00Z", id=8)) == {(0, 1, 2, 4)}
    assert scene.one(rows) == (0,)
    # a delivery of a pull request takes no lock of the heads, but that of its head's commit before everything else
    pull = pull_payload(title="Hub pulls: a third title")
    assert handed("pull_request", {**pull, "repository": {"full_name": NAME, "id": 8}}) == set()
    [order] = [[step for step, _ in locked] for locked in taken.values() if locked]
    assert order == sorted(order)
    assert tuple(dict.fromkeys(order)) == (0, 1, 3, 4)


def pull_payload(action: str = "edited", **change: Any) -> dict[str, Any]:
    """GitHub's delivery of pull request 11, newer than the row the first reads leave."""
    pull = {
        **{"number": 11, "title": "01a273cf - Hub pulls: an invented change", "draft": False, "state": "open"},
        **{"user": {"login": "dev-two"}, "labels": [], "base": {"ref": "develop"}},
        **{"head": {"ref": "feat/invented", "sha": HEAD}, "created_at": "2026-11-20T10:00:00Z"},
        "updated_at": "2026-11-21T12:00:30Z",
        **change,
    }
    return {"action": action, "pull_request": pull, "repository": {"full_name": NAME}}


def moved_main(scene: Scene) -> None:
    """`main` moves, with the open pull requests 14 (from `staging`) and 20 (from `develop`) into it, and the check
    `lint` of the other two branches changes; the hub knows the state before."""
    repo = scene.github.repos[NAME]
    repo.branches["main"] = FakeBranch("7" * 40)
    repo.pulls[14] = FakePull(14, S_SHA, head="staging", base="main", rollup=None)
    repo.pulls[20] = FakePull(20, D_SHA, head="develop", base="main", rollup=None)
    scene.run()
    scene.run(5)
    repo.branches["main"] = FakeBranch("8" * 40)
    repo.branches["staging"].contexts = [check_run("lint", 5, suite_id=901)]
    repo.branches["develop"].contexts = [check_run("lint", 1, conclusion="FAILURE")]


def test_a_check_beside_a_reconciliation_is_no_deadlock(
    scene: Scene, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4601: the reconciliation held the pull requests into the moved `main` and then wrote the checks of
    `staging`, while the delivery of such a check held its row and waited, in the trigger, for the pull request whose
    head it is."""
    moved_main(scene)
    lint = {"id": 5, "name": "lint", "head_sha": S_SHA, "status": "completed", "conclusion": "success"}
    app = {"id": 15368, "slug": "github-actions", "name": "GitHub Actions"}
    run = {**lint, "completed_at": "2026-11-21T12:01:00Z", "app": app}
    payload = {"action": "completed", "check_run": run, "repository": {"full_name": NAME}}

    def deliver(connection: Any) -> None:
        handoff.hand_off(connection, "check_run", payload, 1, scene.clock())

    beside(migrated_db, scene, monkeypatch, after=("write_branch", "main"), work=deliver)
    found = scene.one("SELECT conclusion FROM hub.core_check WHERE head_sha = %s AND kind = 'check_run'", S_SHA)
    assert found == ("success",)
    assert scene.one("SELECT head_sha FROM hub.core_branch WHERE name = 'main' AND head_sha IS NOT NULL") == ("8" * 40,)


def test_a_pull_request_delivery_beside_a_reconciliation_is_no_deadlock(
    scene: Scene, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The delivery holds its pull request and writes a change row, whose foreign key names the repository; the
    reconciliation held that row in a mode the key waits for, and then asked for the pull request."""
    scene.run()
    scene.run(5)
    scene.github.repos[NAME].branches["develop"] = FakeBranch(OTHER, "SUCCESS", [check_run("lint", 1)])
    payload = pull_payload("converted_to_draft", draft=True)

    def deliver(connection: Any) -> None:
        handoff.hand_off(connection, "pull_request", payload, 1, scene.clock())

    beside(migrated_db, scene, monkeypatch, after=("write_repo", None), work=deliver)
    assert ("draft", "false", "true", "delivery") in scene.changes(11)


def test_a_writer_of_the_pull_requests_of_a_base_beside_a_reconciliation_is_no_deadlock(
    scene: Scene, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The merge executor outdates the pull requests into a base in the order of their numbers and takes no lock of the
    heads. The reconciliation locked them by branch: 20 by the check of `develop`, then 14 and 20 as those into
    `main`."""
    moved_main(scene)

    def outdate(connection: Any) -> None:
        connection.execute(
            "SELECT number FROM hub.core_pull WHERE base = 'main' AND state = 'open' ORDER BY number FOR UPDATE"
        )

    beside(migrated_db, scene, monkeypatch, after=("write_branch", "develop"), work=outdate)
    assert scene.one("SELECT head_sha FROM hub.core_branch WHERE name = 'main' AND head_sha IS NOT NULL") == ("8" * 40,)


def test_a_pull_request_that_joins_a_base_beside_a_reconciliation_is_no_deadlock(
    scene: Scene, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4884, finding F: the reconciliation has locked the pull requests into the moved `develop`, 11 and
    12. Then a delivery gives 9 that base, and the merge executor locks 9 and waits for 11. The reconciliation writes
    those it locked and leaves 9 to the delivery, which made its merge state not current. Red while it took every open
    one into the base: it asked for 9 and both waited for each other."""
    fake = scene.github.repos[NAME]
    fake.pulls[9] = FakePull(9, "5" * 40, base="staging")
    scene.run()
    scene.run(5)
    fake.branches["develop"] = FakeBranch("7" * 40, "SUCCESS", [check_run("lint", 1)])
    joins = "UPDATE hub.core_pull SET base = 'develop', mergeable_current = false WHERE number = 9"

    def delivered_and_merged(connection: Any) -> None:
        with migrated_db.connect(migrated_db.writer_role, autocommit=True) as delivery:
            delivery.execute(joins)
        connection.execute(
            "SELECT number FROM hub.core_pull WHERE base = 'develop' AND state = 'open' ORDER BY number FOR UPDATE"
        )

    beside(migrated_db, scene, monkeypatch, after=("lock_pulls", None), work=delivered_and_merged)
    assert scene.one("SELECT head_sha FROM hub.core_branch WHERE name = 'develop'") == ("7" * 40,)


def test_a_check_beside_the_read_of_its_pull_request_is_no_deadlock(
    scene: Scene, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The read holds the row of the pull request and then writes the checks of its head; the delivery of such a check
    holds the row of the check and, in the trigger, waits for the pull request. The read takes the lock of the heads
    first, so the delivery waits before its first row, and its newer result is the one that stays."""
    scene.run()
    scene.run(30)
    scene.github.repos[NAME].pulls[11].title = "Hub pulls: another title"
    run = {"id": 2, "name": "test", "head_sha": HEAD, "status": "completed", "conclusion": "failure"}
    app = {"id": 15368, "slug": "github-actions", "name": "GitHub Actions"}
    named = {"action": "completed", "repository": {"full_name": NAME}}
    payload = {**named, "check_run": {**run, "completed_at": "2026-11-21T12:01:00Z", "app": app}}

    def deliver(connection: Any) -> None:
        handoff.hand_off(connection, "check_run", payload, 1, scene.clock())

    scene.reader.queue.enqueue(Key.pull(scene.repo().id, 11), "pull_request")
    beside(migrated_db, scene, monkeypatch, after=("_before", 11), work=deliver, seconds=3)
    assert scene.pull(11, "title, ci") == ("Hub pulls: another title", "failure")
    kept = "SELECT conclusion FROM hub.core_check WHERE head_sha = %s AND kind = 'check_run'"
    assert scene.one(kept, HEAD) == ("failure",)


def test_a_push_beside_the_read_of_a_pull_request_is_no_deadlock(
    scene: Scene, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pull requests 9 and 11 into `develop` have the same head. The read of 11 holds its row and then writes a changed
    check of that head, whose trigger asks for 9; the push to `develop` locks both in the order of their numbers, so it
    holds 9 and waits for 11. The read takes the lock of the heads first, so the push waits before its first row, and
    what it says of the merge state stays."""
    repo = scene.github.repos[NAME]
    repo.pulls[9] = FakePull(9, HEAD, contexts=ready_pull().contexts)
    scene.run()
    scene.run(30)
    failed = [check_run("test", 2, conclusion="FAILURE", workflow="platform-pr-check"), status("agent/migrations")]
    repo.pulls[11].contexts, repo.pulls[11].rollup = failed, "FAILURE"
    moved = "9" * 40

    def push(connection: Any) -> None:
        handoff.hand_off(connection, "push", push_of_develop(D_SHA, moved), 1, scene.clock())

    scene.reader.queue.enqueue(Key.pull(scene.repo().id, 11), "pull_request")
    beside(migrated_db, scene, monkeypatch, after=("_before", 11), work=push, seconds=3)
    assert scene.pull(11, "ci, mergeable_current") == ("failure", False)
    assert scene.pull(9, "mergeable_current") == (False,)
    assert scene.one("SELECT head_sha FROM hub.core_branch WHERE name = 'develop'") == (moved,)


def test_the_hub_s_own_merge_beside_the_read_of_a_pull_request_is_no_deadlock(
    scene: Scene, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4721, finding 4: the same two pull requests. The merge of a third one into `develop` makes the facts
    of both old in the order of their numbers and takes no lock of the heads, so it held 9 and waited for 11, which the
    read held while its changed check asked for 9."""
    repo = scene.github.repos[NAME]
    repo.pulls[9] = FakePull(9, HEAD, contexts=ready_pull().contexts)
    scene.run()
    scene.run(30)
    failed = [check_run("test", 2, conclusion="FAILURE", workflow="platform-pr-check"), status("agent/migrations")]
    repo.pulls[11].contexts, repo.pulls[11].rollup = failed, "FAILURE"
    later = scene.clock() + timedelta(hours=1)

    def merged(connection: Any) -> None:
        keys = {"org": ORG, "repo": NAME, "base": "develop", "number": 1, "now": later, "every": True}
        assert connection.execute(executor._BASE_MOVED, keys).rowcount == 3  # 9, 11 and the draft 12

    scene.reader.queue.enqueue(Key.pull(scene.repo().id, 11), "pull_request")
    beside(migrated_db, scene, monkeypatch, after=("_before", 11), work=merged, seconds=3)
    assert scene.pull(11, "ci, changed_at") == ("failure", later)
    assert scene.pull(9, "changed_at") == (later,)


@pytest.mark.parametrize("signs", [False, True], ids=["its states", "its signs, then its states"])
def test_a_pass_locks_the_repositories_in_the_order_of_their_ids(
    scene: Scene, migrated_db: HubDatabase, *, signs: bool
) -> None:
    """Review 2 of #4721, finding 7A: the pass locked the rows in the order of the listing, the signs of a delivery and
    the sync in that of the IDs. While it waits for the row of the lowest ID it holds no other: none a later listing
    puts first, and none whose sign of the ancestry it wrote before."""
    ids = [row[0] for row in scene.writer.execute("SELECT id FROM hub.core_repo ORDER BY id").fetchall()]
    order = "UPDATE hub.core_repo SET listed_at = listed_at - make_interval(secs => %s) WHERE id = %s"
    for place, repo in enumerate(ids):
        scene.writer.execute(order, (place, repo))
    if signs:
        scene.writer.execute("UPDATE hub.core_repo SET ancestry_read_at = '2026-01-01' WHERE id = %s", (ids[-1],))
    thread = threading.Thread(target=scene.run, daemon=True)
    taken = "SELECT id FROM hub.core_repo WHERE id = %s FOR NO KEY UPDATE"
    with migrated_db.connect(migrated_db.writer_role) as holder:
        holder.execute(taken, (ids[0],))
        thread.start()
        blocked = "SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE %s = ANY(pg_catalog.pg_blocking_pids(pid)))"
        deadline = time.monotonic() + 20
        while not scene.one(blocked, holder.info.backend_pid)[0]:
            assert time.monotonic() < deadline
            time.sleep(0.01)
        try:
            for repo in ids[1:]:
                holder.execute(f"{taken} NOWAIT", (repo,))
        finally:
            holder.rollback()
            thread.join(20)
    assert not thread.is_alive()
    assert scene.one("SELECT count(*) FROM hub.core_repo WHERE reader = 'ok'") == (3,)


def claims_are_free(db: HubDatabase, scene: Scene, *, held: Any, waits: Any) -> bool:
    """Whether the claim lock of the core repository, which routes of the Agent API take, is free while `waits` (run on
    a thread) waits for what `held` locked on a connection of its own."""
    repo, failures = scene.repo().id, list[BaseException]()

    def run() -> None:
        try:
            waits()
        except BaseException as error:
            failures.append(error)

    thread = threading.Thread(target=run, daemon=True)
    with db.connect(db.writer_role) as holder:
        held(holder)
        thread.start()
        deadline = time.monotonic() + 20
        blocked = "SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE %s = ANY(pg_catalog.pg_blocking_pids(pid)))"
        while not scene.one(blocked, holder.info.backend_pid)[0]:
            assert not failures
            assert time.monotonic() < deadline
            time.sleep(0.01)
        key = "pg_catalog.hashtextextended('core_pull_claimed:' || %s::uuid, 0)"
        found = bool(scene.one(f"SELECT pg_catalog.pg_try_advisory_xact_lock({key})", repo)[0])
        holder.rollback()
    thread.join(20)
    assert failures == []
    assert not thread.is_alive()
    return found


def test_a_read_that_waits_for_the_heads_holds_no_claim(scene: Scene, migrated_db: HubDatabase) -> None:
    """A device's involvement row and a task that is closed or opened again take the claim lock in a request. The read
    of a pull request held it while it waited for a push, a check or a reconciliation to let the heads go."""
    scene.run()
    scene.run(30)
    repo = scene.repo().id
    scene.github.repos[NAME].pulls[11].title = "Hub pulls: another title"
    scene.reader.queue.enqueue(Key.pull(repo, 11), "pull_request")

    def heads(connection: Any) -> None:
        locks.lock_heads(connection, repo)

    assert claims_are_free(migrated_db, scene, held=heads, waits=lambda: scene.run(3))
    assert scene.pull(11, "title") == ("Hub pulls: another title",)


def test_a_sync_that_waits_for_a_repository_row_holds_no_claim(scene: Scene, migrated_db: HubDatabase) -> None:
    """The reconciliation holds the row of the repository and waits for the heads, the read of a pull request holds the
    heads and waits for the claims: a sync that held the claims and waited for the row closed the circle."""
    repo = scene.repo().id

    def row(connection: Any) -> None:
        connection.execute("SELECT id FROM hub.core_repo WHERE id = %s FOR NO KEY UPDATE", (repo,))

    def overview() -> None:
        with migrated_db.connect(migrated_db.writer_role, autocommit=True) as connection, connection.transaction():
            sync.write_list(connection, ORG, (DOCS, ALIAS), {}, scene.clock(), overview_names=(NAME,))

    assert claims_are_free(migrated_db, scene, held=row, waits=overview)
    assert scene.one("SELECT coordinated FROM hub.core_repo WHERE id = %s", repo) == (False,)


def test_an_ended_pull_request_is_read_and_stored_merged(scene: Scene) -> None:
    scene.run()
    pull = scene.github.repos[NAME].pulls[11]
    # merged by a GitHub App: GraphQL answers its login without `[bot]`, the hub stores it as the webhook carries it
    pull.state, pull.merged, pull.merged_by = "MERGED", True, "invented-merger[bot]"
    pull.merged_at = pull.closed_at = "2026-11-21T12:00:30Z"
    scene.run(60)
    assert scene.pull(11, "state, merged_by, merge_ready, class") == (
        "merged",
        "invented-merger[bot]",
        False,
        "waiting",
    )
    assert "state" not in {kind for kind, *_ in scene.changes(11)}
    assert ("merged", "open", "merged", "reconcile") in scene.changes(11)
    # closed and opened again
    pull.state, pull.merged, pull.merged_by, pull.merged_at = "CLOSED", False, None, None
    scene.reader.queue.enqueue(Key.pull(scene.repo().id, 11), "pull_request")
    scene.run(3)
    assert ("closed", "merged", "closed", "read") in scene.changes(11)
    pull.state, pull.closed_at = "OPEN", None
    scene.run(60)
    assert ("reopened", "closed", "open", "reconcile") in scene.changes(11)


def test_a_read_that_finds_an_opening_or_an_end_begins_the_pass_of_the_links_states(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """contracts/changes/PULLS-LINKS-FRAME.md: a pull request new to the hub, ended or open again; another changed
    column does not. The holds outside the core repositories follow with it, since such a tie may end one (Review 1 of
    #5441)."""
    woken: list[str] = []
    both = [linkstates.JOB, outside_hold.FOLLOW_JOB]
    monkeypatch.setattr(linkstates, "wake_job", woken.append)
    monkeypatch.setattr(outside_hold, "wake_job", woken.append)
    scene.run()
    assert set(woken) == set(both)
    pull = scene.github.repos[NAME].pulls[12]
    for minute, state, draft, begun in (
        (1, "OPEN", False, False),
        (2, "CLOSED", False, True),
        (3, "OPEN", False, True),
        (4, "OPEN", True, False),
    ):
        woken.clear()
        pull.state, pull.draft, pull.updated = state, draft, f"2026-11-21T12:0{minute}:00Z"
        pull.closed_at = pull.updated if state == "CLOSED" else None
        scene.run(60)
        assert scene.pull(12, "state, draft") == (state.lower(), draft)
        assert woken == (both if begun else []), (state, draft)
    # a new title that names a task ties the pull request to it, one that names none does not (to-do of #5191)
    for minute, task in ((5, None), (6, UUID(int=1))):
        woken.clear()
        monkeypatch.setattr("agent_hub.pulls.tasks.link_title", lambda *_args, task=task, **_named: task)
        pull.title, pull.updated = f"A title of minute {minute}", f"2026-11-21T12:0{minute}:00Z"
        scene.run(60)
        assert scene.pull(12, "title") == (pull.title,)
        assert woken == ([] if task is None else both), task


def test_a_pull_request_first_seen_ended_is_stored_with_its_state(scene: Scene) -> None:
    scene.github.repos[NAME].pulls[14] = FakePull(14, OTHER, state="CLOSED", closed_at="2026-11-21T10:00:00Z")
    scene.run()
    scene.reader.queue.enqueue(Key.pull(scene.repo().id, 14), "pull_request")
    scene.run(3)
    assert scene.pull(14, "state, closed_at IS NOT NULL") == ("closed", True)
    assert scene.changes(14) == [("closed", None, "closed", "read")]


def test_every_kind_of_change_is_one_row(scene: Scene) -> None:
    scene.run()
    pull = scene.github.repos[NAME].pulls[11]
    pull.head_sha, pull.updated = OTHER, "2026-11-21T12:05:00Z"
    pull.rollup = "PENDING"
    pull.contexts = [check_run("test", 21, status="IN_PROGRESS", conclusion=None, workflow="platform-pr-check")]
    pull.comments.append(comment(104, "One more thought.", at="2026-11-21T12:04:00Z"))
    scene.run(60)
    kinds = {(kind, old, new) for kind, old, new, _ in scene.changes(11)}
    assert ("head", HEAD, OTHER) in kinds
    assert ("ci", "success", "pending") in kinds
    assert ("comment", "3", "4") in kinds
    assert ("review", "1:no_defect@head 2:no_defect@head", "1:no_defect 2:no_defect") in kinds
    assert ("class", "merge_ready", "waiting") in kinds
    # the merge state answered for the old head stays, no longer current
    assert scene.pull(11, "mergeable, mergeable_current, merge_ready") == ("clean", True, False)


def test_githubs_unknown_merge_state_is_read_again_until_answered(scene: Scene) -> None:
    scene.github.repos[NAME].pulls[12].mergeable = "UNKNOWN"
    scene.run()
    assert scene.pull(12, "mergeable, mergeable_current, mergeable_pending_since") == (None, False, FIXED_NOW)
    reads = [variables for operation, variables in scene.github.queries if operation == "pull"]
    assert [variables["number"] for variables in reads] == [11, 12, 13]
    # 2 seconds asked, but one read per 3 seconds (the queue's coalescing), then 4 seconds after that read
    scene.run(2)
    assert len(scene.github.queries) == 4
    scene.run(1)
    assert len(scene.github.queries) == 5
    assert scene.github.queries[-1][1]["number"] == 12
    scene.run(3)
    assert len(scene.github.queries) == 5
    scene.run(1)
    assert len(scene.github.queries) == 6
    # then 8 seconds after that read, when GitHub has its answer
    scene.github.repos[NAME].pulls[12].mergeable = "MERGEABLE"
    scene.run(7)
    assert len(scene.github.queries) == 6
    scene.run(1)
    assert len(scene.github.queries) == 7
    assert scene.pull(12, "mergeable, mergeable_current, mergeable_pending_since") == ("clean", True, None)
    assert ("mergeable", None, "clean", "read") in scene.changes(12)
    assert scene.reader.retries == {}
    # an answered state the stored one lacks makes the listed pull request differ
    with scene.writer.transaction():
        scene.writer.execute("UPDATE hub.core_pull SET mergeable_current = false WHERE number = 12")
    count = len(scene.github.queries)
    scene.run(60)
    assert scene.operations()[count:] == ["reconcile", "reconcile", "pull"]


def test_a_count_of_changed_files_is_kept_only_once_github_computed_the_new_head(scene: Scene) -> None:
    """ADR-1417 addendum of 2026-12-22 (Review 1 of #2149 on 0122094): GitHub answers a new head's `changedFiles` as 0
    while its merge state is `UNKNOWN`. A read then keeps the row's earlier count and head, so the coordinator reads
    the new head as not counted yet; the read after GitHub's answer writes the real count of that head."""
    scene.run()
    pull = scene.github.repos[NAME].pulls[11]
    first = pull.head_sha
    assert scene.pull(11, "changed_files, changed_files_head") == (1, first)
    new = "e" * 40
    pull.head_sha, pull.mergeable, pull.changed_files, pull.updated = new, "UNKNOWN", 3, "2026-11-21T12:01:00Z"
    scene.run(60)
    assert scene.pull(11, "head_sha, changed_files, changed_files_head") == (new, 1, first)  # the stale 0 is not kept
    pull.mergeable = "MERGEABLE"
    scene.run(60)
    assert scene.pull(11, "head_sha, changed_files, changed_files_head") == (new, 3, new)


def test_an_unknown_merge_state_keeps_the_last_answer_for_its_head(scene: Scene) -> None:
    scene.run()
    pull = scene.github.repos[NAME].pulls[11]
    pull.mergeable, pull.updated = "UNKNOWN", "2026-11-21T12:01:00Z"
    scene.run(60)
    assert scene.pull(11, "mergeable, mergeable_current, mergeable_pending_since IS NOT NULL") == ("clean", True, True)
    pull.base_sha, pull.updated = "c" * 40, "2026-11-21T12:02:00Z"
    scene.run(60)
    assert scene.pull(11, "mergeable, mergeable_current, merge_ready") == ("clean", False, False)
    # a merge state GitHub never computes for an ended pull request waits for nothing
    pull.state, pull.merged = "CLOSED", False
    scene.run(60)
    assert scene.pull(11, "state, mergeable_pending_since") == ("closed", None)


def test_a_merge_state_a_base_push_cleared_stays_unknown_until_github_answers(scene: Scene) -> None:
    """ADR-1417 addendum of 2026-12-23 (Round 1 of #2159): the hand-off of a push to the base clears `mergeable_current`
    (`handoff._push`), while GitHub's recorded base of the pull request (`baseRefOid`) does not follow the base's tip.
    A read in which GitHub answers `UNKNOWN` therefore keeps the cleared answer not current, although its head and
    recorded base are the stored ones; GitHub's fresh answer, still on the old recorded base, makes it current."""
    scene.run()
    pull = scene.github.repos[NAME].pulls[11]
    recorded = scene.pull(11, "mergeable_base_sha")[0]
    with scene.writer.transaction():  # the base push's hand-off (`test_core_handoff`)
        scene.writer.execute("UPDATE hub.core_pull SET mergeable_current = false WHERE number = 11")
    pull.mergeable, pull.updated = "UNKNOWN", "2026-11-21T12:01:00Z"
    scene.run(60)
    assert scene.pull(11, "mergeable, mergeable_current, mergeable_base_sha") == ("clean", False, recorded)
    pull.mergeable, pull.updated = "CONFLICTING", "2026-11-21T12:02:00Z"
    scene.run(60)
    assert scene.pull(11, "mergeable, mergeable_current, mergeable_base_sha") == ("conflict", True, recorded)


def test_a_pending_merge_state_whose_retry_was_lost_is_read_once_github_answers(scene: Scene) -> None:
    scene.run()
    pull = scene.github.repos[NAME].pulls[11]
    pull.mergeable, pull.updated = "UNKNOWN", "2026-11-21T12:01:00Z"
    scene.run(60)
    assert scene.pull(11, "mergeable, mergeable_current, mergeable_pending_since IS NOT NULL") == ("clean", True, True)
    # the process that queued the retries ends: a new reader has no retry and an empty queue
    scene.reader.queue = DirtyQueue(clock=scene.now)
    scene.reader.retries.clear()
    # while GitHub still answers UNKNOWN the reconciliation leaves the waiting row alone (no read loop)
    count = len(scene.github.queries)
    scene.run(60)
    assert "pull" not in scene.operations()[count:]
    # GitHub lists the same answer the row keeps, and its updatedAt does not move: the row is read and its wait ends
    pull.mergeable = "MERGEABLE"
    count = len(scene.github.queries)
    scene.run(60)
    assert scene.operations()[count:].count("pull") == 1
    assert scene.pull(11, "mergeable, mergeable_current, mergeable_pending_since") == ("clean", True, None)
    count = len(scene.github.queries)
    scene.run(60)
    assert "pull" not in scene.operations()[count:]


def test_the_reader_is_throttled_until_the_reset(scene: Scene, frames: MemoryPublisher) -> None:
    scene.github.remaining = 150
    scene.run()
    frames.clear()
    count = len(scene.github.queries)
    assert scene.run(1) == {UUID(ORG)}
    assert scene.one(
        "SELECT reader, reader_reset_at, reconcile_seconds FROM hub.core_repo WHERE full_name = %s", NAME
    ) == (
        "throttled",
        FIXED_NOW.replace(hour=13, microsecond=0),
        None,
    )
    assert len(scene.github.queries) == count
    assert [item.frame for item in frames.items()] == ["pulls"]
    # after the reset: every repository first, at once
    scene.github.remaining = 4990
    scene.github.reset_at = "2026-11-21T14:00:00Z"
    scene.reader.queue.enqueue(Key.pull(scene.repo().id, 12), "comment")
    scene.run(3600)
    # the reads the hold stopped in the first pass wait in the queue with the new one
    assert scene.operations()[count:] == ["reconcile", "reconcile", "pull", "pull", "pull"]
    assert scene.one("SELECT reader, reconcile_seconds FROM hub.core_repo WHERE full_name = %s", NAME) == ("ok", 60)


def test_a_hold_of_a_further_installation_is_named_on_its_repositories_alone(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-2842: the guard of the installation that reads a repository names its state and its failed reads."""
    other, app = RateGuard(), scene.reader.app
    assert app is not None
    monkeypatch.setattr(app, "guard_on", lambda repo: other if repo == DOCS_NAME else app.guard)
    until = FIXED_NOW.replace(microsecond=0) + timedelta(seconds=120)
    other.hold(until.timestamp())
    other.observe(7, until.timestamp(), now=FIXED_NOW.timestamp())
    scene.run()
    state = "SELECT reader, reader_reset_at, reconcile_seconds FROM hub.core_repo WHERE full_name = %s"
    assert scene.one(state, DOCS_NAME) == ("throttled", until, None)
    assert scene.one(state, NAME) == ("ok", None, 60)
    refused = GitHubAppError("unavailable", message="dfx_app throttled")
    scene.reader._failed(scene.context, scene.repo(DOCS_NAME), refused)
    assert scene.one(FAILURE, DOCS_NAME)[4:] == (7, until)
    scene.run(121)
    assert scene.one(state, DOCS_NAME) == ("ok", None, 60)


def _marks(scene: Scene) -> Any:
    return scene.one("SELECT read_at, reconciled_at FROM hub.core_repo WHERE full_name = %s", NAME)


def test_only_a_completed_reconciliation_is_marked(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1490 (Review 1 finding 1 of #1490): `read_at` is written with the facts after the first page; the mark
    `reconciled_at` (the reconciliation's start) only once every page was answered and every pull request it queued
    was written. A pass the rate guard ended with the reads still queued, and a failed queued read, never set it."""
    scene.github.remaining = 150  # the reconciliation's own answer spends the budget below the guard's pause
    scene.run()
    assert scene.operations() == ["reconcile"]  # the three differing pull requests stay queued, refused `throttled`
    assert _marks(scene) == (FIXED_NOW, None)
    assert scene.reader.reconciling == {}
    # after the reset: the reconciliation and its three reads complete in one pass, marked with its start
    scene.github.remaining = 4990
    scene.github.reset_at = "2026-11-21T14:00:00Z"
    scene.run(3600)
    assert scene.operations()[1:] == ["reconcile", "reconcile", "pull", "pull", "pull"]
    started = FIXED_NOW + timedelta(seconds=3600)
    assert _marks(scene) == (started, started)
    # nothing differs: the next reconciliation is complete at once
    scene.run(60)
    assert _marks(scene) == (started + timedelta(seconds=60), started + timedelta(seconds=60))
    # a pull request changes at GitHub and its queued read fails: no mark, the next complete pass marks again
    pull = scene.github.repos[NAME].pulls[12]
    pull.draft, pull.updated = False, "2026-11-21T14:01:00Z"
    original = reader.Reader.read_pull

    async def failing(self: reader.Reader, *args: Any, **kwargs: Any) -> bool:
        raise GitHubAppError("unavailable")

    monkeypatch.setattr(reader.Reader, "read_pull", failing)
    scene.run(60)
    failed = started + timedelta(seconds=120)
    assert _marks(scene) == (failed, started + timedelta(seconds=60))
    assert scene.reader.reconciling == {}
    monkeypatch.setattr(reader.Reader, "read_pull", original)
    scene.run(60)
    healed = started + timedelta(seconds=180)
    assert _marks(scene) == (healed, healed)
    assert scene.pull(12, "draft") == (False,)


def test_a_reconciliation_waits_for_its_reads_across_passes(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """The mark waits for the queued reads also when they come in a later pass; a repository error of a queued read
    drops it."""
    scene.run()
    repo = scene.repo()
    take = scene.reader.queue.take
    monkeypatch.setattr(scene.reader.queue, "take", lambda count: take(min(count, 1)))  # one read per pass
    for at in ("2026-11-21T12:05:00Z", "2026-11-21T12:10:00Z"):
        for number in (11, 12):
            scene.github.repos[NAME].pulls[number].updated = at
        scene.run(60 if at.endswith("05:00Z") else 57)
        assert len(scene.reader.reconciling[repo.id].keys) == 1  # one of both is written, the other waits
        if at.endswith("05:00Z"):
            assert _marks(scene)[1] == FIXED_NOW
            scene.run(3)  # the next pass writes the other one: complete, marked with the start
            assert scene.reader.reconciling == {}
            assert _marks(scene)[1] == FIXED_NOW + timedelta(seconds=60)
    # the waiting read finds the repository refused by GitHub: no mark
    scene.github.errors[NAME] = "FORBIDDEN"
    scene.run(3)
    assert scene.reader.reconciling == {}
    assert _marks(scene)[1] == FIXED_NOW + timedelta(seconds=60)


def test_below_a_thousand_points_the_reconciliation_waits_300_seconds(scene: Scene) -> None:
    scene.github.remaining = 900
    scene.run()
    scene.run(1)
    assert scene.one("SELECT reconcile_seconds FROM hub.core_repo WHERE full_name = %s", NAME) == (300,)


def test_a_secondary_limit_ends_the_pass_and_keeps_the_queue(scene: Scene) -> None:
    scene.run()
    repo = scene.repo().id
    scene.reader.queue.enqueue(Key.pull(repo, 11), "comment")
    scene.reader.queue.enqueue(Key.pull(repo, 12), "review")
    scene.github.answers.append(httpx.Response(429, headers={"retry-after": "30"}))
    scene.run(3)
    assert scene.reader.queue.stats() == {"waiting": 2, "reading": 0, "dropped": 0}
    scene.run(1)
    assert scene.one("SELECT reader FROM hub.core_repo WHERE full_name = %s", NAME) == ("throttled",)
    count = len(scene.github.queries)
    scene.run(30)
    assert scene.operations()[count:] == ["reconcile", "reconcile", "pull", "pull"]


@pytest.mark.parametrize(
    ("pattern", "replacement"),
    [(r'"defects"\s*:\s*\d+', '"defects":' + "1" * 5000), (r'"schema"\s*:\s*"[^"]*"', '"schema":[]')],
    ids=["integer-beyond-digit-limit", "schema-of-another-type"],
)
def test_a_hostile_review_comment_does_not_stop_the_reader(scene: Scene, pattern: str, replacement: str) -> None:
    """Review 2 of #1166 on 114ae85a and Review 1 on e58e03bd: a comment whose review block holds an integer beyond
    Python's digit limit, or a list as its schema, made `write_pull` raise on every pass, so the pull requests behind
    it were never stored. It is an invalid review now."""
    huge = re.sub(pattern, lambda _: replacement, review(1), count=1)
    assert huge != review(1)
    scene.github.repos[NAME].pulls[11].comments = [comment(102, huge)]
    scene.run()
    assert scene.reader.queue.stats()["waiting"] == 0
    assert scene.one(
        "SELECT count(*) FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id WHERE r.full_name = %s", NAME
    ) == (len(scene.github.repos[NAME].pulls),)
    assert scene.one(
        "SELECT review1_result FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
        " WHERE r.full_name = %s AND p.number = 11",
        NAME,
    ) == ("invalid",)


def test_a_title_postgresql_cannot_store_does_not_stop_the_reader(scene: Scene) -> None:
    """Review 1 of #1166 on a1d4a606: a NUL character in a title (anyone who opens a pull request sets it) made the
    write fail with `DataError` on every pass. The read of that pull request is an invalid answer now, logged, and the
    reader stores every other pull request (a lone surrogate takes the same path, `test_pull_graphql.py`; the double
    sends UTF-8 and cannot carry one)."""
    scene.github.repos[NAME].pulls[11].title = "a\x00b"
    scene.run()
    assert scene.reader.queue.stats()["waiting"] == 0
    stored = scene.one(
        "SELECT count(*) FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id WHERE r.full_name = %s", NAME
    )
    assert stored == (len(scene.github.repos[NAME].pulls) - 1,)


def test_a_check_name_postgresql_cannot_store_on_a_listed_branch_does_not_stop_the_repository(scene: Scene) -> None:
    """Review 1 of #1166 on b0afe30a: a check run with a NUL in its name on a listed branch's head refused the whole
    first page of the reconciliation, so no pull request of the repository was read. The check is left out now."""
    branch = next(iter(scene.github.repos[NAME].branches.values()))
    branch.contexts.append(check_run("a\x00b", 77))
    scene.run()
    stored = scene.one(
        "SELECT count(*) FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id WHERE r.full_name = %s", NAME
    )
    assert stored == (len(scene.github.repos[NAME].pulls),)


@pytest.mark.parametrize(
    "contexts",
    [[check_run("", 77)], [status("", node_id="SC_empty")], [check_run("build", 78, workflow=None, app="")]],
    ids=["check-run", "status", "check-suite-app"],
)
def test_an_empty_check_name_on_a_listed_branch_does_not_stop_the_repository(
    scene: Scene, contexts: list[dict[str, Any]]
) -> None:
    """Review 1 of #1166 on f201eb83: an empty check name or status context (`hub.core_check.name` is 1 to 1,024
    bytes) on a listed branch's head failed the write of the reconciliation's first page with a CheckViolation, every
    pass. The check is left out now; the branch keeps its other checks and every pull request is stored."""
    branch = scene.github.repos[NAME].branches["develop"]
    branch.contexts.extend(contexts)
    scene.run()
    assert scene.one(
        "SELECT count(*) FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id WHERE r.full_name = %s", NAME
    ) == (len(scene.github.repos[NAME].pulls),)
    assert scene.one(
        "SELECT count(*) FROM hub.core_check c JOIN hub.core_repo r ON r.id = c.repo_id"
        " WHERE r.full_name = %s AND c.head_sha = %s AND c.name = 'lint'",
        NAME,
        D_SHA,
    ) == (1,)


@pytest.mark.parametrize(
    "contexts",
    [[check_run("", 77)], [status("", node_id="SC_empty")], [check_run("build", 78, workflow=None, app="")]],
    ids=["check-run", "status", "check-suite-app"],
)
def test_an_empty_check_name_on_a_pull_head_makes_only_that_read_invalid(
    scene: Scene, contexts: list[dict[str, Any]], caplog: pytest.LogCaptureFixture
) -> None:
    """Review 1 of #1166 on f201eb83: the same check on a pull request's head failed `write_pull` every pass, and the
    key stayed at the front of the queue. The read of that pull request is an invalid answer now, logged, and the
    reader stores every other pull request."""
    scene.github.repos[NAME].pulls[11].contexts.extend(contexts)
    with caplog.at_level(logging.WARNING, logger="agent_hub.pulls"):
        scene.run()
    assert "failed: invalid_answer" in caplog.text
    assert scene.reader.queue.stats()["waiting"] == 0
    numbers = scene.writer.execute(
        "SELECT p.number FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id WHERE r.full_name = %s"
        " ORDER BY p.number",
        (NAME,),
    ).fetchall()
    assert [number for (number,) in numbers] == sorted(set(scene.github.repos[NAME].pulls) - {11})


@pytest.mark.timing
def test_several_hostile_review_comments_do_not_stall_the_reader(scene: Scene) -> None:
    """Review 1 of #1166 on f201eb83: ten comments of GitHub's full length with a line of many claims made one pass of
    the reader take 92 s. The parse is linear now, and a comment read before is not parsed again."""
    shapes = sorted(hostile_reviews.SHAPES)
    bodies = [hostile_reviews.hostile(shapes[index % len(shapes)], 65_536 - index) for index in range(10)]
    assert len(set(bodies)) == len(bodies)
    scene.github.repos[NAME].pulls[11].comments = [comment(200 + index, body) for index, body in enumerate(bodies)]
    started = time.perf_counter()
    scene.run()
    first = time.perf_counter() - started
    assert scene.one(
        "SELECT count(*) FROM hub.core_review v JOIN hub.core_repo r ON r.id = v.repo_id"
        " WHERE r.full_name = %s AND v.number = 11",
        NAME,
    ) == (len(bodies),)
    scene.reader.queue.enqueue(Key.pull(scene.repo().id, 11), "comment")
    started = time.perf_counter()
    scene.run(3)
    again = time.perf_counter() - started
    assert first < 3.0, first
    assert again < 1.0, again


def test_a_failed_write_leaves_the_queue_whole(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    scene.run()
    scene.reader.queue.enqueue(Key.pull(scene.repo().id, 11), "comment")

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the database went away")

    monkeypatch.setattr(store, "write_pull", broken)
    with pytest.raises(RuntimeError):
        scene.run(3)
    assert scene.reader.queue.stats()["waiting"] == 1


@pytest.mark.parametrize(("error", "read_error"), [("NOT_FOUND", "not_installed"), ("FORBIDDEN", "forbidden")])
def test_a_repository_the_app_cannot_read_keeps_its_read_error(scene: Scene, error: str, read_error: str) -> None:
    scene.run()
    scene.github.errors[NAME] = error
    assert scene.run(60) == {UUID(ORG)}
    assert scene.one("SELECT read_error, open_issues FROM hub.core_repo WHERE full_name = %s", NAME) == (read_error, 3)
    # a read of one of its pull requests finds the same
    scene.reader.queue.enqueue(Key.pull(scene.repo().id, 11), "comment")
    assert scene.run(3) == set()
    del scene.github.errors[NAME]
    scene.run(60)
    assert scene.one("SELECT read_error FROM hub.core_repo WHERE full_name = %s", NAME) == (None,)


def test_a_failed_read_is_logged_with_its_code_only(scene: Scene, caplog: pytest.LogCaptureFixture) -> None:
    scene.github.answers.append(httpx.Response(502, text="Bad Gateway"))
    with caplog.at_level(logging.WARNING, logger="agent_hub.pulls"):
        scene.run()
    assert "failed: unavailable" in caplog.text
    repo = scene.repo().id
    scene.github.answers.append(
        httpx.Response(
            200,
            json={
                "data": {
                    "rateLimit": {"remaining": 4000, "resetAt": "2026-11-21T13:00:00Z"},
                    "repository": {"databaseId": "not a number"},
                }
            },
        )
    )
    scene.reader.queue.enqueue(Key.repo(repo), "issues")
    with caplog.at_level(logging.WARNING, logger="agent_hub.pulls"):
        scene.run(3)
    assert "failed: invalid_answer" in caplog.text
    assert NAME not in caplog.text


FAILURE = (
    "SELECT read_failure, read_failure_status, read_failure_words, read_failure_at, read_failure_remaining,"
    " read_failure_reset_at FROM hub.core_repo WHERE full_name = %s"
)
"""The newest failed read of a repository the reader records (ADR-1316 P5)."""
RESET = FIXED_NOW.replace(hour=13, minute=0, second=0, microsecond=0)
"""The window's reset the double answers (`GitHub.reset_at`)."""


def rate_refusal(status: int, message: str, **headers: str) -> httpx.Response:
    """A REST refusal of GitHub's rate limits with its JSON body."""
    return httpx.Response(status, headers=headers, json={"message": message, "status": str(status)})


AT = FIXED_NOW + timedelta(seconds=3)
"""The time of the failed read in the tests below (the second pass, three seconds after the first)."""


@pytest.mark.parametrize(
    ("answer", "status", "message", "remaining", "reset"),
    [
        (
            rate_refusal(
                403,
                "API rate limit exceeded for installation ID 77.",
                **{"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(FIXED_NOW.timestamp()) + 1800)},
            ),
            403,
            "API rate limit exceeded for installation ID 77.",
            0,  # the refusal's own window is the tightest live one, though it resets first
            FIXED_NOW.replace(microsecond=0) + timedelta(seconds=1800),  # GitHub names whole seconds
        ),
        (
            rate_refusal(429, "You have exceeded a secondary rate limit.", **{"retry-after": "45"}),
            429,
            "You have exceeded a secondary rate limit.",
            4990,
            AT + timedelta(seconds=45),
        ),
        (httpx.Response(429, headers={"x-ratelimit-remaining": "0"}), 429, None, 4990, AT + timedelta(seconds=60)),
    ],
    ids=["primary-403", "secondary-retry-after", "429-without-body"],
)
def test_a_spent_budget_is_recorded_with_githubs_words_and_the_reset(
    scene: Scene, answer: httpx.Response, status: int, *, message: str | None, remaining: int, reset: Any
) -> None:
    """Incident of 2026-12-15: a read GitHub refused for the rate limit was only logged. The reader now records it on
    the repository - GitHub's code, status and message, the points the guard saw remaining and the time GitHub names
    for the reset - and its state is `throttled` until then; a later successful reconciliation clears it."""
    scene.run()
    scene.github.answers.append(answer)
    scene.reader.queue.enqueue(Key.pull(scene.repo().id, 11), "comment")
    scene.run(3)
    assert scene.one(FAILURE, NAME) == ("rate_limited", status, message, AT, remaining, reset)
    scene.run(1)
    assert scene.one("SELECT reader, reader_reset_at FROM hub.core_repo WHERE full_name = %s", NAME) == (
        "throttled",
        reset,
    )
    # the guard's own refusal while held sends nothing and records nothing new
    assert scene.one(FAILURE, NAME)[3] == AT
    scene.run(1800 + 60)
    assert scene.one(FAILURE, NAME) == (None, None, None, None, None, None)
    assert scene.one("SELECT reader FROM hub.core_repo WHERE full_name = %s", NAME) == ("ok",)


def test_a_failed_read_is_recorded_with_githubs_code_and_message(scene: Scene) -> None:
    """A 5xx of GitHub, and an answer that does not parse, are recorded on the repository (ADR-1316 P5) and logged
    with their code only; the guard's budget then is kept with them."""
    scene.run()
    scene.github.answers.append(rate_refusal(502, "Server Error"))
    scene.reader.queue.enqueue(Key.pull(scene.repo().id, 11), "comment")
    counted = 'agent_hub_pulls_read_failures_total{code="unavailable"}'
    before = next(line for line in metrics.READ_FAILURES.lines() if line.startswith(counted))
    scene.run(3)
    at = AT
    assert scene.one(FAILURE, NAME) == ("unavailable", 502, "Server Error", at, 4990, RESET)
    # counted for the alert `agent-hub-pulls-read-failing` once it is recorded
    after = next(line for line in metrics.READ_FAILURES.lines() if line.startswith(counted))
    assert int(after.split()[-1]) == int(before.split()[-1]) + 1
    scene.github.answers.append(
        httpx.Response(
            200,
            json={
                "data": {
                    "rateLimit": {"remaining": 4000, "resetAt": "2026-11-21T13:00:00Z"},
                    "repository": {"databaseId": "not a number"},
                }
            },
        )
    )
    scene.reader.queue.enqueue(Key.repo(scene.repo().id), "issues")
    scene.run(3)
    assert scene.one(FAILURE, NAME) == ("invalid_answer", None, None, at + timedelta(seconds=3), 4000, RESET)
    scene.run(60)
    assert scene.one(FAILURE, NAME) == (None, None, None, None, None, None)


def test_a_failure_out_of_the_known_codes_is_recorded_as_an_invalid_answer(scene: Scene) -> None:
    """`store.set_read_failure` keeps only GitHub's codes and statuses: anything else is an invalid answer without a
    status, and a negative budget is none left."""
    scene.run()
    repo = scene.repo()
    with scene.writer.transaction():
        store.set_read_failure(scene.writer, repo, store.Failure("throttled", 99, None, -1, None), FIXED_NOW)
    assert scene.one(FAILURE, NAME) == ("invalid_answer", None, None, FIXED_NOW, 0, None)


def test_every_page_is_read(scene: Scene) -> None:
    scene.github.page = 1
    pull = scene.github.repos[NAME].pulls[11]
    pull.contexts.append(check_run("lint", 7, workflow="platform-static", suite_id=903))
    scene.run()
    assert scene.pull(11, "comments, review1_count, review2_count, ci_counts") == (3, 1, 1, {"success": 3})
    reconciles = [variables for operation, variables in scene.github.queries if operation == "reconcile"]
    assert [variables["cursor"] for variables in reconciles] == [None, "1", "2"]
    assert [variables["first"] for variables in reconciles] == [True, False, False]


def test_the_queue_reads_repositories_branches_and_skips_what_is_not_listed(scene: Scene) -> None:
    scene.run()
    repo = scene.repo().id
    count = len(scene.github.queries)
    scene.reader.queue.enqueue(Key.repo(repo), "issues")
    scene.reader.queue.enqueue(Key.branch_of(repo, "develop"), "push")
    scene.reader.queue.enqueue(Key.pull(UUID(int=7), 1), "comment")
    scene.run(3)
    assert scene.operations()[count:] == ["reconcile", "reconcile"]
    assert scene.reader.queue.stats() == {"waiting": 0, "reading": 0, "dropped": 0}


def test_a_pull_request_github_does_not_have_is_left_alone(scene: Scene) -> None:
    scene.run()
    scene.reader.queue.enqueue(Key.pull(scene.repo().id, 99), "comment")
    assert scene.run(3) == set()
    assert scene.writer.execute("SELECT count(*) FROM hub.core_pull WHERE number = 99").fetchone() == (0,)


def test_no_author_is_waived_review_2_and_the_guard_file_every_ten_minutes(scene: Scene) -> None:
    # the author `one_review_authors` lists has Review 1 alone: not ready to merge, as no merge waives Review 2
    pull = scene.github.repos[NAME].pulls[11]
    pull.author = "dev-one"
    pull.comments = [comment(102, review(1))]
    scene.run()
    assert scene.pull(11, "merge_ready, class, review2_count") == (False, "waiting", 0)
    # the list is kept as a fact of the repository; a repository without the file keeps an empty list
    assert scene.one("SELECT one_review_authors FROM hub.core_repo WHERE full_name = %s", NAME) == (["dev-one"],)
    assert scene.one("SELECT one_review_authors FROM hub.core_repo WHERE alias = 'api'") == (None,)
    scene.run(30)
    assert scene.one("SELECT one_review_authors FROM hub.core_repo WHERE full_name = 'dfxswiss/invented-docs'") == ([],)

    def guard_reads() -> list[bool]:
        return [
            variables["guard"]
            for operation, variables in scene.github.queries
            if operation == "reconcile" and variables["name"] == "invented-core"
        ]

    assert guard_reads() == [True]
    scene.run(30)
    scene.run(540)
    assert guard_reads() == [True, False, True]
    # a changed list is written and changes no pull request's state
    scene.github.repos[NAME].guard = json.dumps({"one_review_authors": []})
    pull.updated = "2026-11-21T12:20:00Z"
    scene.run(600)
    assert scene.pull(11, "merge_ready, class") == (False, "waiting")
    assert scene.one("SELECT one_review_authors FROM hub.core_repo WHERE full_name = %s", NAME) == ([],)


def test_a_row_ready_to_merge_under_the_waiver_of_before_heals_at_the_next_reconciliation(scene: Scene) -> None:
    """A row written before ADR-1153 reached `merge_ready` (the waiver of a listed author, Review 1 alone): its stored
    class and `merge_ready` are no longer what its facts give, so the next reconciliation reads it once and writes the
    rule of every merge, with the change row; then it reads it no more."""
    pull = scene.github.repos[NAME].pulls[11]
    pull.author = "dev-one"
    pull.comments = [comment(102, review(1))]
    scene.run()
    with scene.writer.transaction():
        scene.writer.execute(
            "UPDATE hub.core_pull SET merge_ready = true, class = 'merge_ready' WHERE repo_id = %s AND number = 11",
            (scene.repo().id,),
        )
    count = len(scene.github.queries)
    scene.run(60)
    assert scene.pull(11, "merge_ready, class") == (False, "waiting")
    assert ("class", "merge_ready", "waiting", "reconcile") in scene.changes(11)
    healed = scene.operations()[count:].count("pull")
    assert healed == 1
    scene.run(60)
    assert scene.operations()[count:].count("pull") == healed


def test_a_head_with_the_hub_s_own_statuses_alone_has_no_ci_and_settles(scene: Scene) -> None:
    """Review 2 of #3240: `agent/hub` is always `success`, so a head without any check read `success` and, with its
    reviews, `merge_ready`. GitHub's rollup counts the hub's statuses, yet no reconciliation reads the head again for
    them; a row an older hub counted from them is read once."""
    pull = scene.github.repos[NAME].pulls[11]
    pull.contexts = [status("agent/hub", node_id="S1"), status("agent/light-checks", node_id="S2")]
    scene.run()
    without: Any = ("none", {}, "waiting", False)
    assert scene.pull(11, "ci, ci_counts, class, merge_ready") == without
    count = len(scene.github.queries)
    scene.run(60)
    scene.run(60)
    assert scene.operations()[count:].count("pull") == 0
    with scene.writer.transaction():
        scene.writer.execute(
            "UPDATE hub.core_pull SET ci = 'success', ci_counts = '{\"success\": 1}', merge_ready = true,"
            " class = 'merge_ready' WHERE repo_id = %s AND number = 11",
            (scene.repo().id,),
        )
    scene.run(60)
    assert scene.pull(11, "ci, ci_counts, class, merge_ready") == without
    assert scene.operations()[count:].count("pull") == 1
    scene.run(60)
    assert scene.operations()[count:].count("pull") == 1


def heavy_facts(scene: Scene, head: str) -> None:
    """The kept facts of `head` of pull request 11, whose base's definition names `agent/coverage` heavy."""
    with scene.writer.transaction():
        scene.writer.execute(
            "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read,"
            " built_at, source_read_at) VALUES (%s, 11, %s, %s, 'develop', %s, true, %s, %s)",
            (
                scene.repo().id,
                scene.repo().org_id,
                head,
                json.dumps({leftovers.KEY: ["agent/coverage"]}),
                FIXED_NOW,
                FIXED_NOW,
            ),
        )


@pytest.mark.parametrize(("state", "before"), [("ERROR", "failure"), ("FAILURE", "failure"), ("PENDING", "pending")])
def test_what_a_heavy_check_left_leaves_the_ci_with_one_read_once_the_facts_name_it(
    scene: Scene, state: str, before: str
) -> None:
    """ADR-4552: an earlier CI controller's status of a heavy check made the stored CI red, and no decision merges a
    red head. The facts of the head name the check; the reconciliation then reads the pull request once and never
    again for it, although GitHub's rollup still counts the status."""
    pull = scene.github.repos[NAME].pulls[11]
    pull.contexts = [check_run("lint", 21), status("agent/coverage", state, node_id="S1")]
    pull.rollup = "PENDING" if state == "PENDING" else "FAILURE"
    scene.run()
    assert scene.pull(11, "ci") == (before,)
    count = len(scene.github.queries)
    scene.run(60)
    assert scene.operations()[count:].count("pull") == 0
    heavy_facts(scene, pull.head_sha)
    scene.run(60)
    assert scene.pull(11, "ci, ci_counts") == ("success", {"success": 1})
    assert scene.operations()[count:].count("pull") == 1
    scene.run(60)
    scene.run(60)
    assert scene.operations()[count:].count("pull") == 1


@pytest.mark.parametrize("name", ["agent/format", "heavy test rows"])
def test_a_red_check_beside_what_a_heavy_check_left_keeps_the_ci_red(scene: Scene, name: str) -> None:
    pull = scene.github.repos[NAME].pulls[11]
    left = status("agent/coverage", "ERROR", node_id="S1")
    pull.contexts = [check_run("lint", 21), left, status(name, "FAILURE", node_id="S2")]
    pull.rollup = "FAILURE"
    scene.run()
    count = len(scene.github.queries)
    heavy_facts(scene, pull.head_sha)
    scene.run(60)
    assert scene.pull(11, "ci") == ("failure",)
    assert scene.operations()[count:].count("pull") == 0, "the red check stands behind the CI"


LEFT = status("agent/coverage", "ERROR", node_id="S1")
"""The red status of a heavy check an earlier CI controller left on the head."""


def ran(github_id: int, conclusion: str, workflow: str | None = "CI") -> dict[str, Any]:
    """GitHub's entry of a run of the name `test`; one of another App than GitHub Actions has no workflow."""
    return check_run("test", github_id, conclusion=conclusion, workflow=workflow, suite_id=900 + github_id)


def delivered(scene: Scene, head: str, github_id: int, conclusion: str) -> None:
    """The hand-off writes the row of a delivered run of the name `test` it knows no workflow of, a second later."""
    scene.clock.advance(1)
    now = scene.clock()
    found = handoff.Check("check_run", head, "test", "completed", conclusion, github_id, now, now, now)
    with scene.writer.transaction():
        repo = scene.repo()
        core = handoff.Repo(repo.id, UUID(str(repo.org_id)), "develop", frozenset(repo.branches))
        assert handoff.write_check(scene.writer, core, found, now)


FAIL_21 = ran(21, "FAILURE")


@pytest.mark.parametrize(
    ("first", "second", "listed", "after", "reads"),
    [
        # the re-run passed: the CI is read again and turns green
        ("FAILURE", "success", [ran(22, "SUCCESS")], "success", 1),
        # the re-run failed: it stands behind the red CI
        ("SUCCESS", "failure", [ran(22, "FAILURE")], "failure", 0),
        # another App's run of the name: GitHub lists both, one failed
        ("FAILURE", "success", [FAIL_21, ran(22, "SUCCESS", None)], "failure", 1),
        # the delivered run is one of another workflow, and no read renews its row without one
        ("FAILURE", "success", [FAIL_21, ran(22, "SUCCESS", "Nightly")], "failure", 1),
        # and that workflow ran once more since, so GitHub never lists the delivered run: three answers are asked for it
        ("FAILURE", "success", [FAIL_21, ran(23, "SUCCESS", "Nightly")], "failure", 3),
    ],
    ids=["failed_then_passed", "passed_then_failed", "two_apps", "another_workflow", "another_workflow_again"],
)
def test_a_superseded_run_beside_what_a_heavy_check_left(  # noqa: PLR0917 - the columns of the cases
    scene: Scene, first: str, second: str, listed: list[dict[str, Any]], after: str, reads: int
) -> None:
    """Review 2 of #4599: with the red status of a heavy check on the head, a failed run a newer one superseded passed
    for evidence of the red CI, so no reconciliation read the pull request and its stored CI stayed red for good. The
    reconciliations after the first one get the same answer of GitHub and order no read."""
    pull = scene.github.repos[NAME].pulls[11]
    pull.contexts, pull.rollup = [ran(21, first), LEFT], "FAILURE"
    scene.run()
    assert scene.pull(11, "ci") == ("failure",)
    delivered(scene, pull.head_sha, 22, second)
    pull.contexts = [*listed, LEFT]
    heavy_facts(scene, pull.head_sha)
    count = len(scene.github.queries)
    for passes in range(1, 9):
        scene.run(60)
        assert scene.pull(11, "ci") == (after,)
        assert scene.operations()[count:].count("pull") == min(passes, reads)


def test_a_stale_answer_after_the_delivery_is_corrected(scene: Scene) -> None:
    """Review 2 of #4709: run 22 is delivered as passed, and the read it orders gets an answer that still names it
    unfinished, so the CI becomes pending. An answer settles only what it listed: the next reconciliation reads again,
    and GitHub's right answer turns the CI green."""
    pull, branch = first_checks_alone(scene, FAIL_21, LEFT, check_run("lint", 30))
    delivered(scene, pull.head_sha, 22, "success")
    ended = scene.clock()
    unfinished = ran(22, "SUCCESS") | {"status": "IN_PROGRESS", "conclusion": None, "completedAt": None}
    pull.contexts = [unfinished, LEFT, check_run("lint", 30)]
    branch.contexts = [ran(22, "SUCCESS"), LEFT, check_run("lint", 30)]
    count = len(scene.github.queries)
    scene.run(60)
    assert scene.pull(11, "ci") == ("pending",)
    assert reads_of_11(scene, count) == 1
    # awaited with the result and the end the delivery stored (`store.stored_pulls`)
    awaited = [row for last in scene.reader.answers.values() for row in last.awaited]
    assert [(row.github_id, row.conclusion, row.completed_at) for row in awaited] == [(22, "success", ended)]
    pull.contexts = branch.contexts
    for _ in range(8):
        scene.run(60)
        assert scene.pull(11, "ci") == ("success",)
        assert reads_of_11(scene, count) == 2


def test_an_answer_with_a_failed_run_beside_its_replacement_is_corrected(scene: Scene) -> None:
    """Review 2 of #4709: GitHub lists the failed run 21 and, on its second page, the passed run 22 that replaced it, so
    the read for the delivered 22 stores it over 21. No row gives the red CI then, and although the answer listed every
    row, each reconciliation reads until GitHub names 22 alone, which turns the CI green."""
    pull = scene.github.repos[NAME].pulls[11]
    pull.contexts, pull.rollup = [FAIL_21, LEFT], "FAILURE"
    scene.run()
    delivered(scene, pull.head_sha, 22, "success")
    heavy_facts(scene, pull.head_sha)
    scene.github.page = 2
    pull.contexts = [FAIL_21, LEFT, ran(22, "SUCCESS")]
    count = len(scene.github.queries)
    for reads in (1, 2, 3, 4, 5):
        scene.run(60)
        assert scene.pull(11, "ci") == ("failure",)
        assert reads_of_11(scene, count) == reads
        assert row_of_test(scene, "CI") == (22, "success")
    pull.contexts = [ran(22, "SUCCESS"), LEFT]
    for _ in range(8):
        scene.run(60)
        assert scene.pull(11, "ci") == ("success",)
        assert reads_of_11(scene, count) == 6


def test_more_stale_answers_than_the_tries_are_corrected(scene: Scene) -> None:
    """Review 2 of #4709: three answers leave the delivered run 22 out, so the reconciliations rest; GitHub's right
    answer is read once the last one is ten minutes old."""
    pull = scene.github.repos[NAME].pulls[11]
    pull.contexts, pull.rollup = [FAIL_21, LEFT], "FAILURE"
    scene.run()
    delivered(scene, pull.head_sha, 22, "success")
    heavy_facts(scene, pull.head_sha)
    count = len(scene.github.queries)
    for reads in (1, 2, 3, 3):
        scene.run(60)
        assert scene.pull(11, "ci") == ("failure",)
        assert reads_of_11(scene, count) == reads
    pull.contexts = [ran(22, "SUCCESS"), LEFT]
    for _ in range(8):
        scene.run(60)
        assert scene.pull(11, "ci") == ("failure",)
        assert reads_of_11(scene, count) == 3
    for _ in range(12):
        scene.run(60)
        assert scene.pull(11, "ci") == ("success",)
        assert reads_of_11(scene, count) == 4


def test_a_superseding_run_orders_one_read_until_a_new_one_or_a_restart(scene: Scene) -> None:
    """Two Apps' runs of one name, one failed: the CI stays red, as at GitHub, with one read per superseding run the
    last answer did not list. The reader keeps that answer in memory, so a restarted hub reads such a pull request once
    more; it forgets a closed one."""
    pull, branch = first_checks_alone(scene, FAIL_21, ran(22, "SUCCESS", None), LEFT, check_run("lint", 30))
    count = len(scene.github.queries)

    def settle(reads: int) -> None:
        for _ in range(8):
            scene.run(60)
            assert scene.pull(11, "ci") == ("failure",)
            assert reads_of_11(scene, count) == reads

    settle(0)
    pull.contexts = branch.contexts = [FAIL_21, ran(23, "SUCCESS", None), LEFT, check_run("lint", 30)]
    scene.run(60)  # writes the row of 23 with the branch, after it took the stored rows
    settle(1)
    scene.reader.answers.clear()
    settle(2)
    key = Key.pull(scene.repo().id, 11)
    assert scene.reader.answers[key].head == pull.head_sha
    del scene.github.repos[NAME].pulls[11]
    scene.run(60)
    assert key not in scene.reader.answers


@pytest.mark.parametrize("lost", ["failed_read", "full_queue", "null_answer", "full_queue_after_a_hold"])
def test_a_read_that_did_not_happen_is_ordered_again(scene: Scene, monkeypatch: pytest.MonkeyPatch, lost: str) -> None:
    """Also after GitHub answered null for the pull request, and where the read a hold ended finds no place in the
    queue (Reviews of #4709): only an answer that was written settles a run."""
    pull = scene.github.repos[NAME].pulls[11]
    pull.contexts, pull.rollup = [FAIL_21, LEFT], "FAILURE"
    scene.run()
    delivered(scene, pull.head_sha, 22, "success")
    pull.contexts = [ran(22, "SUCCESS"), LEFT]
    heavy_facts(scene, pull.head_sha)
    count = len(scene.github.queries)

    with monkeypatch.context() as patched:

        async def fails(*_: Any) -> bool:
            if lost == "failed_read":
                raise GitHubAppError("invalid_answer")
            patched.setattr(scene.queue, "bound", 0)
            raise GitHubAppError("throttled")

        if lost == "full_queue":
            patched.setattr(scene.queue, "bound", 0)
        elif lost == "null_answer":
            patched.setattr(scene.github, "_pull", lambda *_: None)
        else:
            patched.setattr(scene.reader, "read_pull", fails)
        scene.run(60)
    assert scene.pull(11, "ci") == ("failure",)
    asked = int(lost == "null_answer")
    assert reads_of_11(scene, count) == asked
    for _ in range(8):
        scene.run(60)
        assert scene.pull(11, "ci") == ("success",)
        assert reads_of_11(scene, count) == asked + 1


def reads_of_11(scene: Scene, count: int) -> int:
    """The reads of pull request 11 after the first `count` queries, each counted once however many pages it has."""
    return sum(
        operation == "pull" and asked["number"] == 11 and asked["comments"] is None and asked["contexts"] is None
        for operation, asked in scene.github.queries[count:]
    )


def row_of_test(scene: Scene, workflow: str) -> Any:
    """The run the row of the name `test` in `workflow` holds at the head of pull request 11."""
    return scene.one(
        "SELECT github_id, conclusion FROM hub.core_check WHERE head_sha = %s AND kind = 'check_run'"
        " AND name = 'test' AND workflow = %s",
        HEAD,
        workflow,
    )


def first_checks_alone(scene: Scene, *contexts: dict[str, Any], beyond: int = 1) -> tuple[FakePull, FakeBranch]:
    """Pull request 11 whose head is that of the listed branch `develop`, with `beyond` checks more than the listing of
    the branch names, after a first reconciliation; the facts of the head name the leftover status."""
    scene.github.page = len(contexts) - beyond
    pull = scene.github.repos[NAME].pulls[11]
    branch = scene.github.repos[NAME].branches["develop"] = FakeBranch(pull.head_sha, "FAILURE")
    pull.contexts = branch.contexts = list(contexts)
    pull.rollup = "FAILURE"
    scene.run()
    heavy_facts(scene, pull.head_sha)
    return pull, branch


@pytest.mark.parametrize("listed", [True, False], ids=["failed_still_listed", "failed_replaced"])
def test_a_listed_branch_that_sees_the_first_checks_alone_orders_one_read_per_run(scene: Scene, listed: bool) -> None:
    """Review of #4709: each reconciliation also writes the listed branches with the first checks of their heads. On the
    head of a pull request the passed run 22 is among them and the failed run 21 beyond: no read, since the last answer
    listed both. A new run among the first checks orders one, which corrects the CI or, while GitHub still lists 21,
    keeps it red."""
    pull, branch = first_checks_alone(scene, ran(22, "SUCCESS", None), LEFT, FAIL_21)
    count = len(scene.github.queries)
    for _ in range(8):
        scene.run(60)
        assert scene.pull(11, "ci") == ("failure",)
        assert reads_of_11(scene, count) == 0
    # 23 is new: another App's run beside 21, or the re-run of 21
    new = ran(23, "SUCCESS", None if listed else "CI")
    pull.contexts = branch.contexts = [new, LEFT, FAIL_21 if listed else check_run("lint", 30)]
    scene.run(60)  # writes the row of 23 with the branch, after it took the stored rows
    for _ in range(8):
        scene.run(60)
        assert scene.pull(11, "ci") == ("failure" if listed else "success",)
        assert reads_of_11(scene, count) == 1
    assert row_of_test(scene, "CI") == ((21, "failure") if listed else (23, "success"))


@pytest.mark.parametrize("queued", [False, True], ids=["ended_31_seconds_before_the_row", "queued_without_times"])
def test_a_listed_branch_brings_the_replacement_of_a_failed_run_whatever_its_times(scene: Scene, queued: bool) -> None:
    """Review 2 of #4709: the re-run 22 takes the row of the stored failed run 21, which orders one read, and its later
    listings none."""
    pull, branch = first_checks_alone(scene, FAIL_21, LEFT, check_run("lint", 30))
    assert row_of_test(scene, "CI") == (21, "failure")
    new = ran(22, "SUCCESS")
    if queued:
        new |= {"status": "QUEUED", "conclusion": None, "startedAt": None, "completedAt": None}
    else:
        [written] = scene.one("SELECT read_at FROM hub.core_check WHERE head_sha = %s AND name = 'test'", HEAD)
        new["completedAt"] = iso(written - timedelta(seconds=31))
    pull.contexts = branch.contexts = [new, LEFT, check_run("lint", 30)]
    count = len(scene.github.queries)
    scene.run(60)  # writes the row of 22 with the branch, after it took the stored rows
    assert row_of_test(scene, "CI") == (22, None if queued else "success")
    for _ in range(8):
        scene.run(60)
        assert scene.pull(11, "ci") == ("pending" if queued else "success",)
        assert reads_of_11(scene, count) == 1
        assert row_of_test(scene, "CI") == (22, None if queued else "success")


def no_read_but_after_a_restart(scene: Scene) -> None:
    """The last answer listed every run and gave the red CI, so no reconciliation reads pull request 11; without the
    memory of it one does."""
    count = len(scene.github.queries)
    for reads in (0, 1):
        for _ in range(8):
            scene.run(60)
            assert scene.pull(11, "ci") == ("failure",)
        assert reads_of_11(scene, count) == reads
        scene.reader.answers.clear()


def test_a_failed_run_listed_beside_a_new_one_orders_no_read(scene: Scene) -> None:
    """Review 2 of #4709: the passed run 23 has the row it shares with the failed run 22 beyond the listing, and 23
    supersedes the failed run 21 listed beside it."""
    first_checks_alone(scene, ran(23, "SUCCESS", None), FAIL_21, LEFT, ran(22, "FAILURE", None))
    assert row_of_test(scene, "") == (23, "success")
    no_read_but_after_a_restart(scene)


@pytest.mark.parametrize("beside", [False, True], ids=["alone", "beside_another_failed_run"])
def test_a_failed_run_beyond_the_listing_that_shares_a_row(scene: Scene, beside: bool) -> None:
    """Review 2 of #4709: two Apps' runs of one name share a row, the failed, lower one beyond the listing of the
    branch: the newest, passed one has the row. Alone, no row gives the red CI (`Stored.miscounted`), so each
    reconciliation reads. The CI stays red, as at GitHub."""
    later = [ran(22, "FAILURE", None), *([FAIL_21] if beside else [])]
    first_checks_alone(scene, ran(23, "SUCCESS", None), LEFT, *later, beyond=len(later))
    assert row_of_test(scene, "") == (23, "success")
    if beside:
        no_read_but_after_a_restart(scene)
        return
    count = len(scene.github.queries)
    for reads in (1, 2, 3, 4, 5):
        scene.run(60)
        assert scene.pull(11, "ci") == ("failure",)
        assert reads_of_11(scene, count) == reads


def test_without_the_app_every_repository_is_not_configured(
    writer: psycopg.Connection[Any], pool: Any, frames: MemoryPublisher
) -> None:
    with writer.transaction():
        sync.write_list(writer, ORG, (CORE,), {}, FIXED_NOW)
        writer.execute("UPDATE hub.core_repo SET reader = 'ok', reconcile_seconds = 60")
    context = SimpleNamespace(pool=pool, clock=FixedClock(), config=SimpleNamespace(github_app=None))
    found = reader.Reader(None)
    assert found.run(context) == {UUID(ORG)}
    assert writer.execute("SELECT reader, reconcile_seconds FROM hub.core_repo").fetchall() == [
        ("not_configured", None)
    ]
    assert found.run(context) == set()


def test_the_job_makes_one_reader_from_the_configuration(
    writer: psycopg.Connection[Any], pool: Any, key: rsa.RSAPrivateKey, frames: MemoryPublisher
) -> None:
    reader._state["reader"] = None
    try:
        context = SimpleNamespace(pool=pool, clock=FixedClock(), config=SimpleNamespace(github_app=None))
        assert reader.read_pulls(context) == set()
        first = reader._state["reader"]
        assert first is not None
        assert first.app is None
        assert reader.reader_of(context) is first
        reader._state["reader"] = None
        credentials = AppCredentials(app_id=42, installation_id=77, key=key)
        # ADR-1778: credentials without the organization they were provisioned for are no installation
        assert reader.reader_of(SimpleNamespace(config=SimpleNamespace(github_app=credentials))).app is None
        reader._state["reader"] = None
        configured = SimpleNamespace(
            github_app=credentials, core_repos_org=ORG_A, github_api_url="https://github.invalid"
        )
        made = reader.reader_of(SimpleNamespace(config=configured))
        assert made.app is not None
        assert repr(made.app) == "GitHubApp(app_id=42, installation_id=77)"
        assert made.scope is not None
        assert made.scope.org_id == ORG_A
    finally:
        reader._state["reader"] = None
    [job] = [job for job in check_jobs(concat_sequences(JOBS)) if job.name == "pulls.read"]
    assert job is jobs.JOBS[1]
    assert (job.interval_seconds, job.initial_delay_seconds, job.at_start) == (1.0, 1.0, False)
    assert job.run is reader.read_pulls


def test_a_repository_listing_only_main_counts_from_its_first_pass(scene: Scene) -> None:
    # the docs repository lists only `main`: its counting base is the default branch, which its first reconciliation
    # writes in the same pass that reads the pull request
    docs = scene.github.repos["dfxswiss/invented-docs"]
    docs.pulls[5] = FakePull(5, OTHER, base="main", contexts=[check_run("test", 7)])
    scene.run()
    assert scene.repo("dfxswiss/invented-docs").default_branch is None
    scene.run(30)
    assert scene.pull(5, "counted, ci, written_by") == (True, "success", "reconcile")
    reads = scene.operations().count("pull")
    for _ in range(5):
        scene.run(60)
    assert scene.pull(5, "counted") == (True,)
    # nothing differs: the pull request is not read again
    assert scene.operations().count("pull") == reads


def test_a_changed_counting_base_reads_an_unchanged_pull_request_again(scene: Scene) -> None:
    docs = scene.github.repos["dfxswiss/invented-docs"]
    docs.pulls[5] = FakePull(5, OTHER, base="main", contexts=[check_run("test", 7)])
    scene.run()
    scene.run(30)
    assert scene.pull(5, "counted") == (True,)
    # the default branch moves at GitHub; the pull request itself is unchanged
    docs.default_branch = "trunk"
    count = len(scene.github.queries)
    scene.run(60)
    assert scene.operations()[count:].count("pull") == 1
    assert scene.pull(5, "counted") == (False,)
    count = len(scene.github.queries)
    scene.run(60)
    assert "pull" not in scene.operations()[count:]


def test_a_listed_branch_github_does_not_have_keeps_its_head(scene: Scene) -> None:
    scene.run()
    del scene.github.repos[NAME].branches["develop"]
    staging = scene.github.repos[NAME].branches["staging"]
    staging.rollup, staging.contexts = None, []
    scene.run(60)
    assert scene.writer.execute(
        "SELECT name, head_sha, ci FROM hub.core_branch WHERE name IN ('develop', 'staging') AND head_sha IS NOT NULL"
        " ORDER BY name"
    ).fetchall() == [("develop", D_SHA, "success"), ("staging", S_SHA, "none")]


@pytest.mark.parametrize(("comments", "contexts"), [(3, 1), (1, 3), (0, 2), (2, 0), (3, 3)])
def test_comments_and_checks_that_end_on_different_pages_are_read(scene: Scene, comments: int, contexts: int) -> None:
    """Review 2 of #1166: the next query asks only the list that has another page, and GitHub leaves the other one,
    not included, out of its answer; that answer is read, not refused."""
    scene.github.page = 1
    pull = scene.github.repos[NAME].pulls[11]
    pull.comments = [comment(200 + index, f"Note {index}.", author="dev-three") for index in range(comments)]
    pull.contexts = [check_run(f"check-{index}", 300 + index, suite_id=910 + index) for index in range(contexts)]
    scene.run()
    pulls = [variables for operation, variables in scene.github.queries if operation == "pull"]
    asked = [(variables["withComments"], variables["withContexts"]) for variables in pulls if variables["number"] == 11]
    pages = max(comments, contexts, 1)
    assert asked == [(True, True)] + [(index < comments, index < contexts) for index in range(1, pages)]
    assert scene.pull(11, "comments") == (comments,)
    stored = scene.writer.execute(
        "SELECT count(*) FROM hub.core_check WHERE head_sha = %s AND kind = 'check_run'", (HEAD,)
    ).fetchone()
    assert stored == (contexts,)


def test_a_pull_request_with_more_comments_than_one_page_is_stored(scene: Scene) -> None:
    """101 comments at GitHub's page of 100 and two checks: the second query asks the comments alone."""
    pull = scene.github.repos[NAME].pulls[11]
    notes = [
        comment(1000 + index, f"Note {index}.", author="dev-three", at="2026-11-21T11:00:00Z") for index in range(100)
    ]
    # the newest comment, a Review 1, is on the second page
    pull.comments = [*notes, comment(1100, review(1), at="2026-11-21T11:10:00Z")]
    scene.run()
    asked = [
        (variables["withComments"], variables["withContexts"])
        for operation, variables in scene.github.queries
        if operation == "pull" and variables["number"] == 11
    ]
    assert asked == [(True, True), (True, False)]
    assert scene.pull(11, "comments, review1_count, comment_id, ci_counts") == (101, 1, 1100, {"success": 2})


def test_the_reader_keeps_the_ids_of_every_pull_request_it_read(scene: Scene) -> None:
    """WP-29b (E-93, Review 1 of #1939): the hub's Ready write takes the node ID from the reader's row; the reader
    keeps it with every read of a pull request, and with it the database ID a release of a task is compared by
    (ADR-1153)."""
    scene.run()
    rows = scene.writer.execute("SELECT number, node_id, github_id FROM hub.core_pull ORDER BY number").fetchall()
    assert rows
    assert all(ids == (f"PR_node{number}", 900000 + number) for number, *ids_ in rows for ids in [tuple(ids_)])
