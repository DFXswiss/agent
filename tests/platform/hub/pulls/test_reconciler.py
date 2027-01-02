"""The reconciliation in a job of its own beside the hub's reader (`agent_hub.pulls.reconciler`, ADR-4716 sections 2 and
4): together the two ask GitHub no more than the one reader did, on a real PostgreSQL with GitHub as a double."""

from __future__ import annotations

import asyncio
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from functools import partial
from itertools import pairwise
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest

from agent_core.record.connection import parse_connection_string
from agent_hub import github_access
from agent_hub.db.pool import open_pool, transaction
from agent_hub.pulls import awaiting, reader, reconciler, store, told, underway
from agent_hub.pulls.github_app import GitHubAppError
from agent_hub.pulls.graphql import PULL_QUERY
from agent_hub.pulls.queue import DirtyQueue, Key
from agent_hub.pulls.reconciler import REACH_SECONDS, Reconciler
from agent_hub.pulls.sync import lock_head
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.pulls.github_double import FakeBranch, FakeRepo, iso
from tests.platform.hub.pulls.test_pull_reader import (
    D_SHA,
    DOCS_NAME,
    FAIL_21,
    LEFT,
    NAME,
    ORG,
    R_SHA,
    Scene,
    delivered,
    entries,
    frames,
    hand,
    heavy_facts,
    key,
    pool,
    push_to,
    ran,
    reads_of_11,
    scene,
)

__all__ = ["entries", "frames", "key", "pool", "scene"]  # the neighbours' fixtures


class Two:
    """The hub's reader without the reconciliation and the job's beside it, with one clock, client and database."""

    def __init__(self, scene: Scene) -> None:
        self.scene = scene
        scene.reader.reconciles, scene.reader.beside = False, True
        self.taken_over()
        reader._state["reader"] = scene.reader

    def taken_over(self) -> None:
        """Another process runs the job from now on: nothing of the last one's memory is left."""
        self.job = Reconciler(self.scene.reader.app, queue=DirtyQueue(clock=self.scene.now), beside=True)
        reconciler._STATE["reconciler"] = self.job

    def taken_back(self, job: Reconciler) -> None:
        """The process of `job`, which ran it before, takes it again with all it remembers, as its lane begins it."""
        self.job = reconciler._STATE["reconciler"] = job
        assert reconciler.JOB.on_duty is not None
        reconciler.JOB.on_duty()

    def both(self) -> None:
        """One second of the two jobs: the reconciliation first, which is the harder order, the reader after it."""
        reconciler.reconcile(self.scene.context)
        self.scene.run(0.5)
        self.scene.clock.advance(0.5)


@pytest.fixture
def two(scene: Scene) -> Iterator[Two]:
    told.TOLD.clear()
    pair = Two(scene)
    loops = (pair.job.loop, scene.reader.loop)
    try:
        yield pair
    finally:
        for loop in loops:  # the threads of a test that ran one reader while the other one waited
            loop.run_until_complete(loop.shutdown_default_executor())
        reconciler.reset()
        scene.reader.under_way.release()
        reader._state["reader"] = None
        told.TOLD.clear()


def change(scene: Scene, number: int, title: str, *, event: bool = True) -> None:
    """A pull request changes at GitHub, and its delivery queues the hub's read."""
    pull = scene.github.repos[NAME].pulls[number]
    pull.title, pull.updated = title, scene.clock().strftime("%Y-%m-%dT%H:%M:%SZ")
    if event:
        scene.reader.queue.enqueue(Key.pull(scene.repo().id, number), "pull_request")


@pytest.mark.parametrize("apart", [False, True])
def test_two_readers_ask_github_as_often_as_the_one_did(scene: Scene, apart: bool) -> None:
    """The same 75 seconds with one reader and with two: each repository is reconciled on its minute, and a change is
    read once, also one whose event and whose reconciliation come in the same second."""
    pair = Two(scene) if apart else None
    try:
        for second in range(75):
            if second == 30:
                change(scene, 12, "Changed between two reconciliations")
            if second == 60:
                change(scene, 11, "Changed with the reconciliation")
            if pair is None:
                scene.run(0)
                scene.clock.advance(1)
            else:
                pair.both()
    finally:
        reconciler.reset()
        reader._state["reader"] = None
    assert Counter(scene.operations()) == {"reconcile": 3, "pull": 5}
    assert scene.pull(12, "title") == ("Changed between two reconciliations",)
    assert scene.pull(11, "title") == ("Changed with the reconciliation",)
    [marked] = scene.one("SELECT reconciled_at FROM hub.core_repo WHERE full_name = %s", NAME)
    assert marked >= FIXED_NOW + timedelta(seconds=60)


def run_22(conclusion: str, second: int) -> list[dict[str, Any]]:
    """GitHub's answer on pull request 11: run 22 with its result and the second it ended in."""
    return [ran(22, conclusion) | {"completedAt": iso(FIXED_NOW - timedelta(seconds=60 - second))}, LEFT]


def told_of(two: Two, answer: list[dict[str, Any]]) -> None:
    """A delivery orders the hub's read of pull request 11, which gets this `answer`, between two reconciliations."""
    two.scene.github.repos[NAME].pulls[11].contexts = answer
    two.scene.clock.advance(1)  # a delivery in the second of the last read would be answered by it
    two.scene.reader.queue.enqueue(Key.pull(two.scene.repo().id, 11), "check")
    two.scene.run(5)


def settled(two: Two, answer: list[dict[str, Any]] | None = None) -> None:
    """Pull request 11 holds the red status of a heavy check, and both readers have read it with the passed run 22, or
    with `answer`, whose runs passed."""
    scene = two.scene
    pull = scene.github.repos[NAME].pulls[11]
    pull.contexts, pull.rollup = answer or run_22("SUCCESS", 1), "FAILURE"
    for _ in range(5):
        two.both()
    heavy_facts(scene, pull.head_sha)
    for _ in range(70):
        two.both()
    assert scene.pull(11, "ci") == ("success",)


@pytest.mark.parametrize("outdated", ["hub", "job", "job_twice"])
def test_an_outdated_pass_is_corrected_whichever_of_two_readers_got_it(
    two: Two, monkeypatch: pytest.MonkeyPatch, outdated: str
) -> None:
    """Review 2 of #5296: the hub's reader read the failure of 22 for a delivery. Then it, or the reconciliation, got an
    outdated answer with the earlier pass. Only the reader that had read the failure knew it, and only the other one
    ordered reads by its own memory, so the CI stayed green for good. Also where the base overtook the answer, which
    was asked again at once (`twice`): the second read found the pass in the rows."""
    scene, write = two.scene, store.write_pull
    asked: list[bool] = []

    def overtaken_once(*values: Any, **named: Any) -> store.Written:
        written = write(*values, **named)
        return replace(written, overtaken=True) if asked.pop() else written

    settled(two)
    told_of(two, run_22("FAILURE", 2))
    assert scene.pull(11, "ci") == ("failure",)
    if outdated == "hub":
        told_of(two, run_22("SUCCESS", 1))
    else:
        scene.github.repos[NAME].pulls[11].contexts = run_22("SUCCESS", 1)
        change(scene, 11, "Changed without an event", event=False)
        scene.clock.advance(60)
        before = len(scene.github.queries)
        with monkeypatch.context() as patched:
            if outdated == "job_twice":
                asked[:] = [False, True]  # taken from the end
                patched.setattr(store, "write_pull", overtaken_once)
            reconciler.reconcile(scene.context)
        assert reads_of_11(scene, before) == 1 + (outdated == "job_twice")
    assert scene.pull(11, "ci") == ("success",)
    scene.github.repos[NAME].pulls[11].contexts = run_22("FAILURE", 2)
    count = len(scene.github.queries)
    for _ in range(70):
        two.both()
    assert scene.pull(11, "ci") == ("failure",)
    for _ in range(140):
        two.both()
    assert scene.pull(11, "ci") == ("failure",)
    assert reads_of_11(scene, count) == 1


def test_the_hub_s_reader_asks_again_after_ten_minutes_where_two_results_have_no_order(two: Two) -> None:
    """Review 2 of #5296: 22 passed and really failed in the same second, and an outdated answer settled the pass. The
    timed reconciliation knew nothing of it and ordered no read of the green CI."""
    scene = two.scene
    settled(two)
    for conclusion in ("FAILURE", "SUCCESS"):
        told_of(two, run_22(conclusion, 1))
    last = scene.reader.answers[Key.pull(scene.repo().id, 11)]
    assert last.unordered
    assert scene.pull(11, "ci") == ("success",)
    scene.github.repos[NAME].pulls[11].contexts = run_22("FAILURE", 1)
    count, began = len(scene.github.queries), scene.clock()
    while scene.pull(11, "ci") == ("success",) and scene.clock() - began < timedelta(seconds=700):
        two.both()
        scene.clock.advance(4)
    assert scene.pull(11, "ci") == ("failure",)
    assert reads_of_11(scene, count) == 1
    assert scene.clock() - began >= timedelta(seconds=reader.AGAIN_SECONDS - 5)


def test_an_awaited_result_outlasts_a_failed_read_of_the_hub_s_reader(
    two: Two, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read that fails is left to the next reconciliation, which does not know what the hub's reader awaits."""
    scene = two.scene
    settled(two)
    for answer in (run_22("FAILURE", 2), run_22("SUCCESS", 1)):
        told_of(two, answer)
    scene.github.repos[NAME].pulls[11].contexts = run_22("FAILURE", 2)
    failed: list[int] = []

    async def fails(*_: Any, **_named: Any) -> bool:
        failed.append(1)
        raise GitHubAppError("invalid_answer")

    with monkeypatch.context() as patched:
        patched.setattr(scene.reader, "read_pull", fails)
        for _ in range(70):
            two.both()
    assert failed
    assert scene.pull(11, "ci") == ("success",)
    for _ in range(70):
        two.both()
    assert scene.pull(11, "ci") == ("failure",)


def test_a_failure_is_read_again_where_an_answer_listed_the_heavy_status_alone(two: Two) -> None:
    """Review 2 of #5614: the CI was `none` then, and no reader judged it."""
    scene = two.scene
    settled(two)
    for answer in (run_22("FAILURE", 2), [LEFT]):
        told_of(two, answer)
    scene.github.repos[NAME].pulls[11].contexts = run_22("FAILURE", 2)
    awaited = scene.reader.answers[Key.pull(scene.repo().id, 11)].awaited
    assert [(run.github_id, run.conclusion) for run in awaited] == [(22, "failure")]
    for _ in range(70):
        two.both()
    assert scene.pull(11, "ci") == ("failure",)


@pytest.mark.parametrize("without", ["an_error", "no_pull_request"])
def test_reads_without_an_answer_are_not_repeated_every_minute(
    two: Two, monkeypatch: pytest.MonkeyPatch, without: str
) -> None:
    """Review 2 of #5614: no answer changed the count of the tries or its time, so the hub's reader asked every minute
    for as long as its reads failed. It asks a minute apart three times, then every ten minutes, and the first right
    answer ends it."""
    scene = two.scene
    settled(two)
    for answer in (run_22("FAILURE", 2), run_22("SUCCESS", 1)):
        told_of(two, answer)
    scene.github.repos[NAME].pulls[11].contexts = run_22("FAILURE", 2)
    at: list[datetime] = []

    async def fails(_context: Any, _repo: store.Repo, number: int, *_: Any, **_named: Any) -> bool:
        if number == 11:
            at.append(scene.clock())
        if without == "an_error":
            raise GitHubAppError("invalid_answer")
        return False

    with monkeypatch.context() as patched:
        patched.setattr(scene.reader, "read_pull", fails)
        for _ in range(600):
            scene.run(5)
    gaps = [(later - earlier).total_seconds() for earlier, later in pairwise(at)]
    assert len([gap for gap in gaps if gap < reader.AGAIN_SECONDS]) < reader.TRIES
    assert len(gaps) >= 4
    assert all(gap <= reader.AGAIN_SECONDS + 5 for gap in gaps)
    for _ in range(125):
        scene.run(5)
    assert scene.pull(11, "ci") == ("failure",)


def test_a_read_owed_for_later_keeps_no_other_reason_from_being_answered(two: Two) -> None:
    """Review 2 of #5614: with the order for later in the queue, a merge state the other reader had already written was
    asked for once more (ADR-4716 section 4)."""
    scene = two.scene
    settled(two)
    for answer in (run_22("FAILURE", 2), run_22("SUCCESS", 1)):
        told_of(two, answer)
    key = Key.pull(scene.repo().id, 11)
    due = scene.reader.owed[key]
    assert due > scene.clock()
    scene.reader.queue.enqueue(key, "mergeable")
    scene.clock.advance(5)
    with scene.writer.transaction():  # the other reader has read it since
        scene.writer.execute("UPDATE hub.core_pull SET read_at = %s WHERE number = 11", (scene.clock(),))
    count = len(scene.github.queries)
    scene.run()
    assert reads_of_11(scene, count) == 0
    assert scene.reader.owed[key] == due, "no read took place, so the time of the awaited one stays"
    scene.run(reader.RETRY_SECONDS)
    assert reads_of_11(scene, count) == 1


def kept(scene: Scene) -> list[tuple[int, str]]:
    """The results the database says are awaited on pull request 11."""
    awaited = "SELECT coalesce((SELECT runs FROM hub.core_pull_awaited WHERE number = 11), '[]'::jsonb)"
    return [(run[2], run[3]) for run in scene.one(awaited)[0]]


@pytest.mark.parametrize("outdated", ["hub", "job", "job_overtaken"])
def test_an_awaited_result_outlasts_the_end_of_both_processes(
    two: Two, monkeypatch: pytest.MonkeyPatch, outdated: str
) -> None:
    """Review 2 of #5614: the outdated answer had overwritten the stored failure, and only the memory of the process
    that read it said that the failure is awaited. Also where the base overtook that answer and no later one came."""
    scene, write = two.scene, store.write_pull
    settled(two)
    assert kept(scene) == []
    told_of(two, run_22("FAILURE", 2))
    assert kept(scene) == []
    if outdated == "hub":
        told_of(two, run_22("SUCCESS", 1))
    else:
        scene.github.repos[NAME].pulls[11].contexts = run_22("SUCCESS", 1)
        change(scene, 11, "Changed without an event", event=False)
        scene.clock.advance(60)
        with monkeypatch.context() as patched:
            if outdated == "job_overtaken":
                patched.setattr(store, "write_pull", lambda *a, **k: replace(write(*a, **k), overtaken=True))
            reconciler.reconcile(scene.context)
    assert scene.pull(11, "ci") == ("success",)
    assert kept(scene) == [(22, "failure")]
    two.taken_over()
    for memory in (scene.reader.answers, scene.reader.owed, scene.reader.recalled):
        memory.clear()
    scene.reader.queue.take(1000)
    scene.github.repos[NAME].pulls[11].contexts = run_22("FAILURE", 2)
    count = len(scene.github.queries)
    for _ in range(70):
        two.both()
    assert scene.pull(11, "ci") == ("failure",)
    assert reads_of_11(scene, count) <= 2
    assert kept(scene) == []


def test_an_awaited_result_outlasts_a_takeover_by_a_process_that_reconciled_before(two: Two) -> None:
    """ADR-4716 section 3: the process that takes the job back remembers its own answers, and takes up what the other
    one still waits for."""
    scene, before = two.scene, two.job
    settled(two)
    two.taken_over()
    told_of(two, run_22("FAILURE", 2))
    scene.github.repos[NAME].pulls[11].contexts = run_22("SUCCESS", 1)
    change(scene, 11, "Changed without an event", event=False)
    scene.clock.advance(60)
    reconciler.reconcile(scene.context)
    assert kept(scene) == [(22, "failure")]
    scene.github.repos[NAME].pulls[11].contexts = run_22("FAILURE", 2)
    two.taken_back(before)
    for _ in range(70):
        two.both()
    assert scene.pull(11, "ci") == ("failure",)
    assert kept(scene) == []


def test_an_awaited_result_outlasts_two_reads_that_overlap(two: Two, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #5749: the job's read began while the failure was awaited, the hub's read confirmed it meanwhile, and
    the job's answer was outdated. It awaited the same as when it began, so it wrote nothing into the emptied row."""
    scene = two.scene
    settled(two)
    for answer in (run_22("FAILURE", 2), run_22("SUCCESS", 1)):
        told_of(two, answer)
    assert kept(scene) == [(22, "failure")]
    began = reader.Reader._before(scene.context, scene.repo(), 11)
    told_of(two, run_22("FAILURE", 2))
    assert (scene.pull(11, "ci"), kept(scene)) == (("failure",), [])
    scene.github.repos[NAME].pulls[11].contexts = run_22("SUCCESS", 1)
    change(scene, 11, "Changed without an event", event=False)
    scene.clock.advance(60)
    with monkeypatch.context() as patched:
        patched.setattr(two.job, "_before", lambda *_: began)
        reconciler.reconcile(scene.context)
    assert scene.pull(11, "ci") == ("success",)
    assert kept(scene) == [(22, "failure")]


@pytest.mark.parametrize(
    ("workflow", "awaited"), [("Nightly", []), ("CI", [(22, "failure")]), (None, [(22, "failure")])]
)
def test_a_delivered_run_is_of_the_workflow_the_mirror_names(
    two: Two, workflow: str | None, awaited: list[tuple[int, str]]
) -> None:
    """Review 2 of #5749: the delivery of the failed 22 named no workflow. As one of Nightly the listed 23 replaced it,
    but beside 21 of CI nothing said so, and the pull request was read every ten minutes for good. As one of CI it is
    missing in the answer. Where the mirror does not name its workflow, it is awaited, for it may be of either."""
    scene = two.scene
    settled(two, [ran(21, "SUCCESS"), LEFT])
    head = scene.pull(11, "head_sha")[0]
    with scene.writer.transaction():
        for statement in (
            "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, suite_id, app_id, app_slug, status,"
            " conclusion, fact_digest, seq, as_of, written_at, source, owner) SELECT 22, github_id, %(head)s, 'test',"
            " 922, 15368, 'github-actions', 'completed', 'failure', sha256('f'), 1, %(now)s, %(now)s, 'delivery',"
            " 'dfxswiss' FROM hub.core_repo WHERE id = %(repo)s",
            "INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, check_suite_id, status,"
            " linked_numbers, fact_digest, seq, as_of, written_at, source, owner, workflow_name) SELECT 5, github_id,"
            " %(head)s, 1, 922, 'completed', '{}', sha256('f'), 1, %(now)s, %(now)s, 'delivery', 'dfxswiss',"
            " %(workflow)s FROM hub.core_repo WHERE id = %(repo)s",
        ):
            values = {"head": head, "now": scene.clock(), "repo": scene.repo().id, "workflow": workflow}
            assert scene.writer.execute(statement, values).rowcount == 1
    delivered(scene, head, 22, "failure")
    told_of(two, [ran(21, "SUCCESS"), ran(23, "SUCCESS", "Nightly"), LEFT])
    assert scene.pull(11, "ci") == ("success",)
    assert kept(scene) == awaited
    count = len(scene.github.queries)
    for _ in range(3):
        scene.clock.advance(600)
        two.both()
    assert bool(reads_of_11(scene, count)) == bool(awaited)


@pytest.mark.parametrize("known", [True, False])
def test_an_answer_is_not_stored_without_what_it_takes_back(
    two: Two, monkeypatch: pytest.MonkeyPatch, known: bool
) -> None:
    """One transaction writes both: where the second part fails, the stored failure stays and the memory as well. Also
    of a process that had no answer on the pull request yet: then it has none after it either."""
    scene = two.scene
    settled(two)
    told_of(two, run_22("FAILURE", 2))
    key = Key.pull(scene.repo().id, 11)
    if not known:
        del scene.reader.answers[key]
    remembered = scene.reader.answers.get(key)

    def fails(*_: Any) -> None:
        raise RuntimeError("the connection is gone")

    with monkeypatch.context() as patched:
        patched.setattr(awaiting, "keep", fails)
        with pytest.raises(RuntimeError, match="the connection is gone"):
            told_of(two, run_22("SUCCESS", 1))
    assert scene.pull(11, "ci") == ("failure",)
    assert kept(scene) == []
    assert scene.reader.answers.get(key) == remembered


def test_an_awaited_result_outlasts_a_full_queue(two: Two, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #5614: the order stood in the queue alone, which refused it while it was full."""
    scene = two.scene
    settled(two)
    for answer in (run_22("FAILURE", 2), run_22("SUCCESS", 1)):
        told_of(two, answer)
    scene.github.repos[NAME].pulls[11].contexts = run_22("FAILURE", 2)
    with monkeypatch.context() as patched:
        patched.setattr(scene.reader.queue, "bound", 0)
        for _ in range(20):
            scene.run(5)
    assert scene.pull(11, "ci") == ("success",)
    scene.run(5)
    assert scene.pull(11, "ci") == ("failure",)


def test_a_new_holder_goes_on_where_the_last_reconciliation_stood(two: Two) -> None:
    """ADR-4716 section 3: the process that takes the job over knows from the database when each repository was
    reconciled last, so each stays on its minute; one that is overdue is read at once."""
    scene = two.scene
    ages: list[float] = []

    def oldest() -> float:
        rows = [scene.one("SELECT reconciled_at FROM hub.core_repo WHERE full_name = %s", n) for n in (NAME, DOCS_NAME)]
        return max(float((scene.clock() - row[0]).total_seconds()) for row in rows)

    for _ in range(80):
        two.both()
    two.taken_over()
    count = len(scene.github.queries)
    two.both()
    assert "reconcile" not in scene.operations()[count:]  # neither is due yet
    for _ in range(80):
        two.both()
        ages.append(oldest())
    assert max(ages) <= 65
    scene.clock.advance(600)  # nobody ran the job
    two.taken_over()
    count = len(scene.github.queries)
    for _ in range(5):
        two.both()
    assert scene.operations()[count:].count("reconcile") == 2  # each at once, and not again before its minute


def lost(caplog: pytest.LogCaptureFixture) -> list[str]:
    """What the event path lost, as the log names it since the last call."""
    said = [record.getMessage() for record in caplog.records if reader.LOST_METRIC in record.getMessage()]
    caplog.clear()
    return said


def test_a_change_without_an_event_is_read_in_the_pass_that_finds_it_and_logged_as_lost(
    two: Two, caplog: pytest.LogCaptureFixture
) -> None:
    """The first read of a repository misses no event. A change GitHub has had for a while does, also the end of a pull
    request; one of this second may still have its delivery on the way."""
    scene, repo = two.scene, two.scene.repo()
    for _ in range(5):
        two.both()
    assert lost(caplog) == []
    told.TOLD.clear()
    change(scene, 12, "Nobody said it", event=False)
    scene.clock.advance(56)
    count = len(scene.github.queries)
    reconciler.reconcile(scene.context)
    assert scene.operations()[count:] == ["reconcile", "reconcile", "pull"]
    assert scene.pull(12, "title") == ("Nobody said it",)
    assert (repo.id, 12) in told.TOLD.known()
    [said] = lost(caplog)
    assert f"repo={repo.id} pull=12: the reconciliation read a change GitHub had for 56 s" in said
    scene.run()
    scene.clock.advance(60)
    change(scene, 12, "Said in this second", event=False)
    reconciler.reconcile(scene.context)
    assert scene.pull(12, "title") == ("Said in this second",)
    assert lost(caplog) == []
    ended = scene.github.repos[NAME].pulls[12]
    ended.state, ended.closed_at = "CLOSED", ended.updated
    scene.clock.advance(60)
    reconciler.reconcile(scene.context)
    assert scene.pull(12, "state") == ("closed",)
    assert len(lost(caplog)) == 1


def test_a_lost_change_is_logged_once_also_when_its_base_moves_under_the_answer(
    two: Two, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same read asks GitHub again then (ADR-3826, fourth amendment), and both answers change the row: the first one
    brings the change, the second one the merge state."""
    scene = two.scene
    for _ in range(5):
        two.both()
    change(scene, 11, "Nobody said it", event=False)
    scene.clock.advance(56)
    answer = scene.github._pull
    asked: list[Any] = []

    def overtaken(repo: FakeRepo, variables: dict[str, Any]) -> dict[str, Any] | None:
        found = answer(repo, variables)
        asked.append(scene.pull(11, "title, mergeable_current"))
        if len(asked) == 1:
            hand(scene, push_to("develop", D_SHA, R_SHA))
        return found

    monkeypatch.setattr(scene.github, "_pull", overtaken)
    lost(caplog)
    reconciler.reconcile(scene.context)
    assert asked[1:] == [("Nobody said it", False)]
    assert scene.pull(11, "title, mergeable_current") == ("Nobody said it", True)
    assert len(lost(caplog)) == 1


def test_a_base_that_moved_without_an_event_is_logged_as_lost_and_its_pull_requests_are_read(
    two: Two, caplog: pytest.LogCaptureFixture
) -> None:
    """Their own facts are as the deliveries said, so the branch is what is lost, not they. GitHub does not say when it
    moved: the delivery has `LATE_SECONDS` to come."""
    scene = two.scene
    for _ in range(4):
        two.both()
    scene.github.repos[NAME].branches["develop"] = FakeBranch("9" * 40, "SUCCESS", [])
    scene.clock.advance(60)
    count = len(scene.github.queries)
    reconciler.reconcile(scene.context)
    asked = [variables["number"] for operation, variables in scene.github.queries[count:] if operation == "pull"]
    assert asked == [11, 12]
    scene.clock.advance(reader.LATE_SECONDS - 1)
    reconciler.reconcile(scene.context)
    assert lost(caplog) == []
    scene.clock.advance(1)
    reconciler.reconcile(scene.context)
    [said] = lost(caplog)
    assert "branch=develop" in said
    assert two.job.moves == {}


@pytest.mark.parametrize("late", [False, True])
def test_a_base_whose_push_is_delivered_is_not_logged_as_lost(
    two: Two, caplog: pytest.LogCaptureFixture, late: bool
) -> None:
    """The delivery came before the reconciliation and did not start at the stored head, or it comes just after."""
    scene, repo = two.scene, two.scene.repo()
    for _ in range(4):
        two.both()

    def delivered() -> None:
        with scene.writer.transaction():
            scene.writer.execute(
                "UPDATE hub.core_branch SET pushed_sha = %s WHERE repo_id = %s AND name = 'develop'",
                ("9" * 40, repo.id),
            )

    scene.github.repos[NAME].branches["develop"] = FakeBranch("9" * 40, "SUCCESS", [])
    scene.clock.advance(60)
    if not late:
        delivered()
    reconciler.reconcile(scene.context)
    head = "SELECT head_sha FROM hub.core_branch WHERE repo_id = %s AND name = 'develop'"
    assert scene.one(head, repo.id) == ("9" * 40,)
    assert len(two.job.moves) == int(late)
    if late:
        delivered()
    scene.clock.advance(reader.LATE_SECONDS)
    reconciler.reconcile(scene.context)
    assert (lost(caplog), two.job.moves) == ([], {})


def test_overlapping_reads_of_the_two_readers_ask_github_once(two: Two, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub's reader reads a pull request for its event, and while GitHub answers the reconciliation finds the same
    change. It leaves the read to its owner, comes back in its next pass and finds the row as GitHub listed it, although
    that read began before the listing."""
    scene, app = two.scene, two.scene.reader.app
    assert app is not None
    for _ in range(5):
        two.both()
    scene.clock.advance(56)
    change(scene, 12, "Found by both")
    graphql, began = app.graphql, scene.clock()
    overlapped: list[bool] = []

    async def overlapping(query: str, *args: Any, **kwargs: Any) -> Any:
        answer = await graphql(query, *args, **kwargs)
        if query == PULL_QUERY and not overlapped:
            overlapped.append(True)
            scene.clock.advance(1)
            await asyncio.to_thread(reconciler.reconcile, scene.context)
        return answer

    monkeypatch.setattr(app, "graphql", overlapping)
    count = len(scene.github.queries)
    scene.run()
    repo = scene.repo().id
    key = Key.pull(repo, 12)
    assert scene.operations()[count:] == ["pull", "reconcile", "reconcile"]
    assert scene.pull(12, "title, read_at") == ("Found by both", began)
    assert (two.job.reconciling[repo].keys, set(two.job.refused)) == ({key}, {key})
    scene.clock.advance(1)
    reconciler.reconcile(scene.context)
    assert scene.operations()[count:] == ["pull", "reconcile", "reconcile"]
    assert (two.job.reconciling, two.job.refused, two.job.found) == ({}, {}, {})
    marked = scene.one("SELECT reconciled_at FROM hub.core_repo WHERE id = %s", repo)
    assert marked == (began + timedelta(seconds=1),)


def test_a_reader_waits_for_no_owner_that_stands_still(two: Two) -> None:
    """The other process owns the read and never ends it: the event comes back with every pass and is read after
    `OWNED_SECONDS`."""
    scene = two.scene
    for _ in range(4):
        two.both()
    name = (f"{scene.repo().id}:12",)
    assert scene.one(reader.OWN, *name) == (True,)
    change(scene, 12, "Owned elsewhere")
    count = len(scene.github.queries)
    for seconds in (0, 1, reader.OWNED_SECONDS - 2):
        scene.run(seconds)
        assert scene.operations()[count:] == []
        assert scene.queue.stats()["waiting"] == 1
    scene.run(1)
    assert scene.operations()[count:] == ["pull"]
    assert scene.pull(12, "title") == ("Owned elsewhere",)
    assert (scene.reader.refused, scene.queue.stats()["waiting"]) == ({}, 0)
    assert scene.one(reader.DISOWN, *name) == (True,)


@pytest.mark.parametrize("held", [False, True])
def test_a_key_a_full_queue_refuses_leaves_nothing_behind(
    two: Two, monkeypatch: pytest.MonkeyPatch, held: bool
) -> None:
    """Another key took the only place while this one was not read, for its owner in the other process or for a hold of
    GitHub: it is gone, and so is what the reader kept of it."""
    scene = two.scene
    for _ in range(4):
        two.both()
    repo, reading = scene.repo(), scene.reader
    reading.queue = queue = DirtyQueue(bound=1, clock=scene.now)
    key, other = Key.pull(repo.id, 12), Key.pull(repo.id, 11)
    queue.enqueue(key, "reconcile")
    reading.found[key] = reader.Found(None, records=False, unsaid=True)
    read_owned = reading._read_owned

    async def filled(*args: Any) -> bool:
        queue.enqueue(other, "comment")
        return await read_owned(*args)

    monkeypatch.setattr(reading, "_read_owned", filled)
    name = (f"{repo.id}:12",)
    if held:
        scene.github.answers.append(httpx.Response(429, headers={"retry-after": "30"}))
    else:
        assert scene.one(reader.OWN, *name) == (True,)
    scene.run()
    assert (reading.found, reading.refused) == ({}, {})
    assert queue.stats() == {"waiting": 1, "reading": 0, "dropped": 1}
    if not held:
        assert scene.one(reader.DISOWN, *name) == (True,)


def test_a_found_pull_request_a_full_queue_refuses_is_not_remembered(two: Two) -> None:
    two.job.queue = DirtyQueue(bound=1, clock=two.scene.now)
    reconciler.reconcile(two.scene.context)
    assert two.scene.operations() == ["reconcile", "pull"]
    assert (two.job.found, two.job.queue.stats()["dropped"]) == ({}, 2)


def test_an_event_the_reconciliation_answered_meanwhile_is_not_read_again(two: Two) -> None:
    """The hub's reader was busy: what the other one read after the event is done, and a pull request GitHub never
    listed is read."""
    scene = two.scene
    for _ in range(4):
        two.both()
    repo = scene.repo()
    change(scene, 12, "Read by the reconciliation")
    two.job.queue.enqueue(Key.pull(repo.id, 12), "reconcile")
    scene.clock.advance(3)
    count = len(scene.github.queries)
    reconciler.reconcile(scene.context)
    assert scene.operations()[count:] == ["pull"]
    scene.run(0.5)
    assert scene.operations()[count:] == ["pull"]
    assert scene.pull(12, "title") == ("Read by the reconciliation",)
    scene.reader.queue.enqueue(Key.pull(repo.id, 99), "pull_request")  # no row: nothing is answered
    scene.run()
    assert scene.operations()[count:] == ["pull", "pull"]


@pytest.mark.parametrize("stale", [False, True], ids=["read_by_the_job", "answered_by_the_other_reader"])
def test_the_job_reads_a_red_ci_that_rests_on_a_superseded_run(two: Two, stale: bool) -> None:
    """The row differs from GitHub's listing in nothing but the superseded run, so the look before the read
    (`Reader._answered`) must judge it as the reconciliation did. Where the hub's reader owned the read and GitHub gave
    it an answer that still names the new run unfinished, the job reads once more in its next reconciliation."""
    scene, repo = two.scene, two.scene.repo()
    pull = scene.github.repos[NAME].pulls[11]
    pull.contexts, pull.rollup = [FAIL_21, LEFT], "FAILURE"
    for _ in range(4):
        two.both()
    delivered(scene, pull.head_sha, 22, "success")
    heavy_facts(scene, pull.head_sha)
    passed, count = ran(22, "SUCCESS"), len(scene.github.queries)
    if stale:
        pull.contexts = [passed | {"status": "IN_PROGRESS", "conclusion": None, "completedAt": None}, LEFT]
        name = (f"{repo.id}:11",)
        assert scene.one(reader.OWN, *name) == (True,)
        scene.clock.advance(60)
        reconciler.reconcile(scene.context)
        assert scene.one(reader.DISOWN, *name) == (True,)
        scene.queue.enqueue(Key.pull(repo.id, 11), "check")
        scene.run(1)
        scene.clock.advance(1)
        reconciler.reconcile(scene.context)
        assert (scene.pull(11, "ci"), reads_of_11(scene, count)) == (("pending",), 1)
    pull.contexts = [passed, LEFT]
    for _ in range(4):
        scene.clock.advance(60)
        reconciler.reconcile(scene.context)
        assert (scene.pull(11, "ci"), reads_of_11(scene, count)) == (("success",), 1 + stale)


def test_only_the_later_of_two_readers_asks_again_for_a_merge_state(two: Two) -> None:
    """GitHub still computes when both have asked: the one that asked last goes on, the other's tries end."""
    scene = two.scene
    scene.github.repos[NAME].pulls[12].mergeable = "UNKNOWN"
    reconciler.reconcile(scene.context)  # reads the three it found
    asked = Key.pull(scene.repo().id, 12)
    assert set(two.job.retries) == {asked}
    scene.clock.advance(1)
    scene.reader.queue.enqueue(asked, "comment")
    scene.run(1)
    assert set(scene.reader.retries) == {asked}
    count = len(scene.github.queries)
    scene.clock.advance(3)
    reconciler.reconcile(scene.context)  # its own try is due
    assert scene.operations()[count:] == []
    assert (two.job.retries, two.job.asked) == ({}, {})
    scene.github.repos[NAME].pulls[12].mergeable = "MERGEABLE"
    scene.run()
    assert scene.operations()[count:] == ["pull"]
    assert scene.pull(12, "mergeable, mergeable_current") == ("clean", True)
    assert (scene.reader.retries, scene.reader.asked) == ({}, {})


def test_an_answer_older_than_the_stored_one_writes_nothing(two: Two) -> None:
    """A read that began before the stored one ends after it: the row keeps the later answer."""
    scene = two.scene
    for _ in range(4):
        two.both()
    change(scene, 12, "The later answer", event=False)
    repo, later = scene.repo(), scene.clock()
    scene.reader.loop.run_until_complete(scene.reader.read_pull(scene.context, repo, 12, False))
    scene.github.repos[NAME].pulls[12].title = "The earlier answer"
    before = SimpleNamespace(**{**vars(scene.context), "clock": lambda: later - timedelta(seconds=1)})
    assert two.job.loop.run_until_complete(two.job.read_pull(before, repo, 12, True)) is False
    assert scene.pull(12, "title, read_at") == ("The later answer", later)


@pytest.mark.parametrize("processes", [1, 2])
def test_the_earlier_of_two_overlapping_reconciliations_writes_nothing_over_the_later(
    two: Two, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, processes: int
) -> None:
    """The job's reconciliation got its first page, then the hub's reader read a later one whole, in the same process
    or over connections of another one; the job's answer ends last. The repository, its branches, its guard file and
    what is queued stay those of the later one, and the earlier one marks nothing."""
    scene, job = two.scene, two.job
    for _ in range(4):
        two.both()
    scene.clock.advance(700)  # the guard file is due as well
    repo, began = scene.repo(), scene.clock()
    beside = open_pool(parse_connection_string(migrated_db.writer_url), min_size=1, max_size=2)
    context = SimpleNamespace(**{**vars(scene.context), "pool": beside}) if processes == 2 else scene.context
    answers = job._answers
    job.guard_read.clear()

    def later() -> None:
        scene.clock.advance(1)
        github = scene.github.repos[NAME]
        github.default_branch, github.open_issues, github.guard = "trunk", 8, None
        github.branches["develop"] = FakeBranch("9" * 40, "FAILURE", [])
        reading = scene.reader
        reading.loop.run_until_complete(reading.reconcile(context, repo))

    async def overtaken(*args: Any, **kwargs: Any) -> Any:
        found = await answers(*args, **kwargs)
        await asyncio.to_thread(later)
        return found

    monkeypatch.setattr(job, "_answers", overtaken)
    try:
        assert job.loop.run_until_complete(job.reconcile(scene.context, repo)) is False
    finally:
        beside.close()
    facts = "SELECT default_branch, open_issues, one_review_authors, read_at FROM hub.core_repo WHERE id = %s"
    assert scene.one(facts, repo.id) == ("trunk", 8, [], began + timedelta(seconds=1))
    branch = "SELECT head_sha, ci FROM hub.core_branch WHERE repo_id = %s AND name = 'develop'"
    assert scene.one(branch, repo.id) == ("9" * 40, "none")
    assert (job.reconciling, job.guard_read, job.wanted_lists.get(repo.id)) == ({}, {}, ())
    assert job.queue.stats()["waiting"] == 0
    marked = "SELECT reconciled_at FROM hub.core_repo WHERE id = %s"
    assert scene.one(marked, repo.id)[0] < began
    scene.run(1)  # the later one's reads complete it
    assert scene.one(marked, repo.id)[0] == began + timedelta(seconds=1)


def lists(scene: Scene, since: int) -> int:
    """How often GitHub was asked for the list of the repository since its query number `since`."""
    asked = [variables for operation, variables in scene.github.queries[since:] if operation == "reconcile"]
    return sum(f"{variables['owner']}/{variables['name']}".lower() == NAME for variables in asked)


def overtake(two: Two, monkeypatch: pytest.MonkeyPatch, later: Callable[[], None], times: int = 1) -> None:
    """The next `times` reconciliations of the repository by the job get their first page, and `later` runs before they
    write it."""
    repo, answers, left = two.scene.repo(), two.job._answers, [times]

    async def overtaken(context: Any, of: store.Repo, *args: Any, **kwargs: Any) -> Any:
        found = await answers(context, of, *args, **kwargs)
        if of.id == repo.id and left[0]:
            left[0] -= 1
            await asyncio.to_thread(later)
        return found

    monkeypatch.setattr(two.job, "_answers", overtaken)


def intervals(scene: Scene, second: Callable[[], None]) -> tuple[int, int]:
    """The list requests of the repository in the two intervals of 60 seconds from now on, with a pass every second."""
    found = []
    for _ in range(2):
        count, end = len(scene.github.queries), scene.clock() + timedelta(seconds=60)
        while scene.clock() < end:
            second()
        found.append(lists(scene, count))
    return found[0], found[1]


@pytest.mark.parametrize("held", [False, True])
def test_a_process_that_takes_the_job_back_goes_on_where_the_other_one_stood(two: Two, held: bool) -> None:
    """ADR-4716 section 3: the same process, with its memory, after another one ran the job for some minutes; also where
    a hold of GitHub ended its last pass. Red before: it went by its own old due times, so it read the list at once and
    again in the next pass."""
    scene, first = two.scene, two.job
    for _ in range(80):
        two.both()
    first.was_held = held
    two.taken_over()
    for _ in range(150):
        two.both()
    [marked] = scene.one("SELECT reconciled_at FROM hub.core_repo WHERE full_name = %s", NAME)
    due = marked + timedelta(seconds=60)
    assert due - scene.clock() > timedelta(seconds=5)
    two.taken_back(first)
    count = len(scene.github.queries)
    while scene.clock() < due:
        two.both()
    assert lists(scene, count) == 0
    for _ in range(59):
        two.both()
    assert lists(scene, count) == 1


def test_a_process_that_takes_the_job_back_after_a_standstill_reads_each_repository_once(two: Two) -> None:
    """Nobody ran the job meanwhile: everything is overdue. Red before: each was read at once and in the next pass."""
    scene = two.scene
    for _ in range(80):
        two.both()
    scene.clock.advance(600)
    two.taken_back(two.job)
    count = len(scene.github.queries)
    for _ in range(5):
        two.both()
    assert scene.operations()[count:].count("reconcile") == 2


@pytest.mark.parametrize("completes", [True, False])
def test_a_duty_lost_and_taken_every_second_costs_no_request(
    two: Two, monkeypatch: pytest.MonkeyPatch, completes: bool
) -> None:
    """Each of the two repositories is read twice in two minutes, as without a loss, also where no reconciliation comes
    to its end and the database names none."""
    scene = two.scene
    if not completes:
        monkeypatch.setattr(two.job, "_listed_all", lambda *_args: None)
    for _ in range(120):
        two.taken_back(two.job)
        reconciler.reconcile(scene.context)
        scene.clock.advance(1)
    assert (lists(scene, 0), scene.operations().count("reconcile")) == (2, 4)


@pytest.mark.parametrize(("event", "asked"), [(False, 1), (True, 2)])
def test_the_one_reader_asked_once_an_interval_and_once_for_an_event(scene: Scene, event: bool, asked: int) -> None:
    """What the reconciliation cost in the job `pulls.read`, for an unchanged repository of one page: the measure of the
    test after this one."""
    for _ in range(4):
        scene.run(0)
        scene.clock.advance(1)
    scene.clock.advance(56)
    if event:
        scene.queue.enqueue(Key.repo(scene.repo().id), "issues")

    def second() -> None:
        scene.run(0)
        scene.clock.advance(1)

    assert intervals(scene, second) == (asked, 1)


@pytest.mark.parametrize(("overtaken_by", "asked"), [("nobody", 1), ("event", 2), ("process", 2)])
def test_an_unchanged_repository_costs_no_more_list_requests_than_before(
    two: Two, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, overtaken_by: str, asked: int
) -> None:
    """One request an interval. Where the page of an event (one process) or the reconciliation of a second process, with
    connections of its own, overtakes the job's, each has sent its own request, and the dropped one is not repeated,
    since the later one completed."""
    scene, job, repo = two.scene, two.job, two.scene.repo()
    for _ in range(4):
        two.both()
    scene.clock.advance(56)
    beside = open_pool(parse_connection_string(migrated_db.writer_url), min_size=1, max_size=2)
    apart = overtaken_by == "process"
    context = SimpleNamespace(**{**vars(scene.context), "pool": beside}) if apart else scene.context
    other = Reconciler(scene.reader.app, queue=DirtyQueue(clock=scene.now), beside=True)
    reading = other if apart else scene.reader
    completed: list[datetime] = []

    def later() -> None:
        scene.clock.advance(1)
        completed.append(scene.clock())
        reading.loop.run_until_complete(reading.reconcile(context, repo))

    if overtaken_by != "nobody":
        overtake(two, monkeypatch, later)
    try:
        assert intervals(scene, two.both) == (asked, 1)
    finally:
        other.loop.run_until_complete(other.loop.shutdown_default_executor())
        beside.close()
    assert len(completed) == asked - 1
    assert (job.dropped, job.repeated) == ({}, set())


class Slow:
    """The job's reconciliation is dropped for a later one, of the hub's reader or, with `pool`, of the job of a second
    process. That one found a pull request no event had brought, and its read of it takes until `read` is set."""

    def __init__(self, two: Two, monkeypatch: pytest.MonkeyPatch, pool: Any) -> None:
        scene, self.two, self.read, self.runs = two.scene, two, False, True
        self.repo, self.context, self.reading = scene.repo(), scene.context, scene.reader
        self.apart = pool is not None
        if self.apart:
            self.context = SimpleNamespace(**{**vars(scene.context), "pool": pool})
            self.reading = Reconciler(scene.reader.app, queue=DirtyQueue(clock=scene.now), beside=True)
            # it only ends what it began: no reconciliation of its own comes due
            self.reading.due = dict.fromkeys((self.repo.id, scene.repo(DOCS_NAME).id), float("inf"))
        read_owned = self.reading._read_owned

        async def slowly(*args: Any) -> bool:
            return self.read and await read_owned(*args)

        monkeypatch.setattr(self.reading, "_read_owned", slowly)
        for _ in range(4):
            two.both()
        scene.clock.advance(56)
        change(scene, 12, "Found by the later one", event=False)
        overtake(two, monkeypatch, self._later)
        self.count = len(scene.github.queries)

    def _later(self) -> None:
        self.two.scene.clock.advance(1)
        self.reading.loop.run_until_complete(self.reading.reconcile(self.context, self.repo))

    def second(self) -> None:
        """One second of the job, and of the later one's reader while it runs."""
        scene = self.two.scene
        reconciler.reconcile(scene.context)
        scene.clock.advance(0.5)
        if self.runs:
            self.reading.turn(self.context)
        scene.clock.advance(0.5)

    def asked(self, seconds: int = 0) -> int:
        """The list requests of the repository since the drop, after so many more seconds."""
        for _ in range(seconds):
            self.second()
        return lists(self.two.scene, self.count)


@pytest.fixture(params=["one_process", "two_processes"])
def slow(
    two: Two, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> Iterator[Slow]:
    beside = open_pool(parse_connection_string(migrated_db.writer_url), min_size=1, max_size=4)
    found = Slow(two, monkeypatch, beside if request.param == "two_processes" else None)
    try:
        yield found
    finally:
        found.reading.under_way.release()
        found.reading.loop.run_until_complete(found.reading.loop.shutdown_default_executor())
        beside.close()


@pytest.mark.parametrize("marks_after", [35, 90])
def test_a_slow_reconciliation_is_not_repeated_while_it_is_alive(slow: Slow, marks_after: int) -> None:
    """The later one is successful and only slow: it completes after `COVERED_SECONDS`, or even after the period. Two
    list requests in the interval of the drop, its own and the dropped one, and one in the next."""
    end = slow.two.scene.clock() + timedelta(seconds=marks_after)

    def second() -> None:
        slow.read = slow.two.scene.clock() >= end
        slow.second()

    assert intervals(slow.two.scene, second) == (2, 1)
    assert slow.two.scene.pull(12, "title") == ("Found by the later one",)
    assert (slow.reading.reconciling, slow.two.job.dropped, slow.two.job.repeated) == ({}, {}, set())


def test_an_older_slow_reconciliation_masks_no_abandoned_one(
    two: Two, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three readers: a mirror process lost the duty while its read is under way and keeps the lock of it, the new
    holder's read is dropped for a later one of the hub's reader, and a full queue refuses that one the pull request it
    found, so nobody will mark it. The mirror's read began before the dropped one and covers nothing: the list is read
    again after `COVERED_SECONDS`, and once. Red before: the one lock of the repository was still held."""
    scene, job, reading, repo = two.scene, two.job, two.scene.reader, two.scene.repo()
    for _ in range(4):
        two.both()
    scene.clock.advance(56)
    change(scene, 12, "Found by all three", event=False)
    beside = open_pool(parse_connection_string(migrated_db.writer_url), min_size=1, max_size=2)
    context = SimpleNamespace(**{**vars(scene.context), "pool": beside})
    mirror = Reconciler(scene.reader.app, queue=DirtyQueue(clock=scene.now), beside=True)

    def later() -> None:
        scene.clock.advance(1)
        reading.queue = DirtyQueue(bound=1, clock=scene.now)
        reading.queue.enqueue(Key.pull(repo.id, 99), "comment")
        reading.loop.run_until_complete(reading.reconcile(scene.context, repo))

    def after(seconds: float) -> int:
        scene.clock.advance(seconds)
        reconciler.reconcile(scene.context)
        return lists(scene, count)

    try:
        held = {(repo.id, scene.clock())}
        mirror.loop.run_until_complete(mirror.reconcile(context, repo))
        scene.clock.advance(1)
        overtake(two, monkeypatch, later)
        count = len(scene.github.queries)
        assert after(0) == 2
        assert (set(job.dropped), reading.under_way.held, mirror.under_way.held) == ({repo.id}, set(), held)
        assert after(reader.COVERED_SECONDS - 1) == 2
        assert after(1) == 3
        assert (job.dropped, job.repeated) == ({}, set())
        assert scene.pull(12, "title") == ("Found by all three",)
        assert after(5) == 3
        assert mirror.under_way.held == held
    finally:
        mirror.under_way.release()
        mirror.loop.run_until_complete(mirror.loop.shutdown_default_executor())
        beside.close()


@pytest.mark.parametrize("completes", [True, False])
def test_a_new_holder_waits_for_the_read_under_way_it_finds(slow: Slow, completes: bool) -> None:
    """Another process takes the job over while the later one that covers the dropped read still works. Red before: the
    new holder knew of neither and asked GitHub a third time at once. It asks only when that read is given up, and
    then in the next pass."""
    two, repo, period = slow.two, slow.repo, timedelta(seconds=60)
    assert slow.asked(1) == 2
    two.taken_over()
    assert slow.asked(10) == 2
    began = read_at(two.scene, repo)
    assert two.job.dropped == {repo.id: reader.Dropped(began, None)}
    assert two.job.due[repo.id] == (began + period).timestamp()
    if completes:
        slow.read = True
        assert slow.asked(20) == 2
    else:
        slow.runs = False
        slow.reading.reconciling.clear()
        slow.reading.under_way.release()
        assert slow.asked(1) == 3
        assert slow.asked(20) == 3
    assert (two.job.dropped, two.job.repeated) == ({}, set())
    assert two.scene.pull(12, "title") == ("Found by the later one",)


def test_a_new_holder_waits_for_no_read_older_than_a_period(slow: Slow) -> None:
    """The read under way began more than a period ago, so the repository is due whatever becomes of it."""
    assert slow.asked(1) == 2
    slow.two.scene.clock.advance(60)
    slow.two.taken_over()
    assert slow.asked(1) == 3
    assert slow.two.job.dropped == {}


def read_at(scene: Scene, repo: store.Repo) -> datetime:
    """When the read began whose first page the row of the repository holds."""
    [found] = scene.one("SELECT read_at FROM hub.core_repo WHERE id = %s", repo.id)
    assert isinstance(found, datetime)
    return found


def backend(slow: Slow) -> int:
    """The database's process of the session that holds the later one's locks."""
    return int(slow.reading.under_way.session.info.backend_pid)


@pytest.mark.parametrize("ends", ["held", "crashed", "failed", "refused"])
def test_a_slow_reconciliation_that_ends_without_its_mark_is_repeated_in_the_next_pass(
    slow: Slow, monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    """A hold cleared it, its process is gone with its session, its read failed, or GitHub refused it the repository.
    Until then it is alive, long after `COVERED_SECONDS`; from then on the next pass asks once."""
    scene, job, reading, repo = slow.two.scene, slow.two.job, slow.reading, slow.repo
    assert slow.asked(40) == 2
    assert (set(job.dropped), reading.under_way.held) == ({repo.id}, {(repo.id, read_at(scene, repo))})

    async def end(*_args: Any) -> bool:
        if ends == "held":
            raise reader.Held
        if ends == "failed":
            raise GitHubAppError("unavailable", 502)
        reading.reconciling.pop(repo.id)
        with transaction(scene.context.pool) as connection:
            return store.set_read_error(connection, repo, "forbidden", scene.clock())

    if ends == "crashed":
        assert scene.one("SELECT pg_terminate_backend(%s, 10000)", backend(slow)) == (True,)
    else:
        slow.read = True
        monkeypatch.setattr(reading, "_read_owned" if ends == "held" else "_read", end)
        reading.turn(slow.context)
        assert (reading.reconciling, reading.under_way.held, reading.under_way.session) == ({}, set(), None)
    slow.runs = False
    assert slow.asked() == 2
    assert slow.asked(1) == 3
    assert slow.asked(5) == 3
    assert (job.dropped, job.repeated) == ({}, set())
    assert scene.pull(12, "title") == ("Found by the later one",)


def test_a_broken_session_stops_no_reader_and_its_locks_are_taken_again(
    slow: Slow, caplog: pytest.LogCaptureFixture
) -> None:
    """The database ended the session that holds the later one's locks, and not its reader: it goes on, says again what
    it reconciles before the job asks, and completes."""
    assert slow.asked(10) == 2
    broken = backend(slow)
    assert slow.two.scene.one("SELECT pg_terminate_backend(%s, 10000)", broken) == (True,)
    assert slow.asked(30) == 2
    assert "the session of the reconciliations under way broke" in caplog.text
    assert slow.reading.under_way.held == {(slow.repo.id, read_at(slow.two.scene, slow.repo))}
    assert backend(slow) != broken
    slow.read = True
    assert slow.asked(5) == 2
    assert (slow.reading.reconciling, slow.two.job.dropped) == ({}, {})
    assert slow.reading.under_way.session is None


def test_a_reader_without_its_lock_reads_and_the_dropped_reconciliation_is_repeated(
    slow: Slow, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """No connection is free for the later one's locks: it reads and completes all the same. Nobody can tell that it is
    alive, so the dropped one is repeated after `COVERED_SECONDS`, never left alone."""

    def none_free(*_args: Any, **_kwargs: Any) -> Any:
        raise psycopg.OperationalError("no connection is free")

    keep, full = slow.reading.under_way.keep, SimpleNamespace(getconn=none_free)
    monkeypatch.setattr(slow.reading.under_way, "keep", lambda _pool, wanted: keep(full, wanted))
    assert slow.asked(int(reader.COVERED_SECONDS)) == 2
    assert slow.asked(2) == 3
    assert "repositories are read without their locks" in caplog.text
    slow.read = True
    assert slow.asked(3) == 3
    assert slow.reading.reconciling == {}
    assert slow.two.scene.pull(12, "title") == ("Found by the later one",)


def test_a_mark_written_between_the_two_looks_is_seen(two: Two, monkeypatch: pytest.MonkeyPatch) -> None:
    """The later one completes and gives its lock back after the first look at the row: the second look finds its mark,
    and GitHub is not asked again."""
    scene, job, repo = two.scene, two.job, two.scene.repo()
    two.both()
    now = scene.clock()
    job.dropped[repo.id] = reader.Dropped(now, now - timedelta(seconds=reader.COVERED_SECONDS))
    with scene.writer.transaction():  # the first page of the later one
        scene.writer.execute("UPDATE hub.core_repo SET read_at = %s WHERE id = %s", (now + BEAT, repo.id))
    abandoned = underway.abandoned

    def completes(connection: Any, repo_id: UUID, began: datetime) -> bool:
        assert began == now + BEAT
        with scene.writer.transaction():
            store.write_reconciled(scene.writer, repo, began)
        return abandoned(connection, repo_id, began)

    monkeypatch.setattr(underway, "abandoned", completes)
    due = job.due[repo.id]
    job._judge_dropped(scene.context, now.timestamp())
    assert (job.dropped, job.repeated, job.due[repo.id]) == ({}, set(), due)


def test_a_later_read_that_begins_between_the_look_and_the_question_is_asked_for(
    two: Two, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The read the row names is given up, and a still later one writes its first page after the look at the row and
    before the question for the lock. Red before: the free lock of the first decided, and GitHub was asked beside the
    second, which is alive and holds its lock. It is asked for as well and waited for; given up too, the dropped one is
    repeated."""
    scene, job, repo, held = two.scene, two.job, two.scene.repo(), underway.UnderWay()
    two.both()
    now = scene.clock()
    job.dropped[repo.id] = reader.Dropped(now, now - timedelta(seconds=reader.COVERED_SECONDS))
    with scene.writer.transaction():  # the first page of the later one, which nobody works on any more
        scene.writer.execute("UPDATE hub.core_repo SET read_at = %s WHERE id = %s", (now + BEAT, repo.id))
    abandoned = underway.abandoned
    asked: list[datetime] = []

    def begins(connection: Any, repo_id: UUID, began: datetime) -> bool:
        if not asked:  # the still later one: its lock first, then its first page
            held.keep(scene.context.pool, {(repo.id, now + 2 * BEAT)})
            with scene.writer.transaction():
                scene.writer.execute("UPDATE hub.core_repo SET read_at = %s WHERE id = %s", (now + 2 * BEAT, repo.id))
        asked.append(began)
        return abandoned(connection, repo_id, began)

    monkeypatch.setattr(underway, "abandoned", begins)
    due = job.due[repo.id]
    try:
        job._judge_dropped(scene.context, now.timestamp())
        assert asked == [now + BEAT, now + 2 * BEAT]
        assert (set(job.dropped), job.repeated, job.due[repo.id]) == ({repo.id}, set(), due)
        held.release()
        job._judge_dropped(scene.context, now.timestamp())
        assert (job.dropped, job.repeated, job.due[repo.id]) == ({}, {repo.id}, now.timestamp())
    finally:
        held.release()


def test_a_read_that_completes_while_a_new_holder_asks_for_its_lock_is_not_repeated(
    two: Two, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A process takes the job over while a read of the last holder is under way, and that read completes between the
    look at the row and the question for its lock. Red before: the mark was read first, so the repository still looked
    overdue, its lock was free, and GitHub was asked again at once. The mark is read after the question, and the
    repository is due a period after the read that completed began."""
    scene, repo, held = two.scene, two.scene.repo(), underway.UnderWay()
    for _ in range(4):
        two.both()
    scene.clock.advance(60)
    began = scene.clock() - timedelta(seconds=1)
    held.keep(scene.context.pool, {(repo.id, began)})
    with scene.writer.transaction():  # its first page
        scene.writer.execute("UPDATE hub.core_repo SET read_at = %s WHERE id = %s", (began, repo.id))
    abandoned = underway.abandoned
    asked: list[datetime] = []

    def completes(connection: Any, repo_id: UUID, read: datetime) -> bool:
        if repo_id == repo.id:
            asked.append(read)
            with scene.writer.transaction():
                store.write_reconciled(scene.writer, repo, read)
            held.release()
        return abandoned(connection, repo_id, read)

    monkeypatch.setattr(underway, "abandoned", completes)
    count = len(scene.github.queries)
    try:
        two.taken_over()
        reconciler.reconcile(scene.context)
        assert asked == [began]
        assert lists(scene, count) == 0
        assert two.job.dropped == {}
        assert two.job.due[repo.id] == (began + timedelta(seconds=60)).timestamp()
    finally:
        held.release()


BEAT = timedelta(microseconds=1)
"""The least by which two reads differ in the database."""


def free(scene: Scene, repo: store.Repo, began: datetime = FIXED_NOW) -> bool:
    with transaction(scene.context.pool) as connection:
        return underway.abandoned(connection, repo.id, began)


def test_a_reconciliation_is_abandoned_once_no_reader_holds_its_lock(two: Two) -> None:
    """Two readers begin one at the same time, over one connection each however many repositories they read; the first
    that ends leaves the other one alive, and neither says anything of a read that began a microsecond later."""
    scene, repo, docs = two.scene, two.scene.repo(), two.scene.repo(DOCS_NAME)
    first, second, pool = underway.UnderWay(), underway.UnderWay(), scene.context.pool
    one, other = (repo.id, FIXED_NOW), (docs.id, FIXED_NOW)
    try:
        first.keep(pool, {one, other})
        session = first.session
        second.keep(pool, {one})
        assert (free(scene, repo), free(scene, docs)) == (False, False)
        first.keep(pool, {one})
        assert first.session is session
        assert (free(scene, repo), free(scene, docs)) == (False, True)
        first.release()
        assert (free(scene, repo), free(scene, repo, FIXED_NOW + BEAT)) == (False, True)
        second.keep(pool, {(repo.id, FIXED_NOW + BEAT)})  # the next one replaces it
        assert (free(scene, repo), free(scene, repo, FIXED_NOW + BEAT)) == (True, False)
    finally:
        first.release()
        second.release()
    assert (first.session, second.session, free(scene, repo, FIXED_NOW + BEAT)) == (None, None, True)


def test_the_time_the_row_holds_names_the_lock_of_the_read_that_wrote_it(two: Two) -> None:
    """Who asks reads the begin back from the database, to the microsecond and in the time zone of its own session."""
    scene, repo, held = two.scene, two.scene.repo(), underway.UnderWay()
    began = FIXED_NOW.replace(microsecond=123457)
    try:
        held.keep(scene.context.pool, {(repo.id, began)})
        with scene.writer.transaction():
            scene.writer.execute("SET LOCAL TIME ZONE 'Asia/Kolkata'")
            scene.writer.execute("UPDATE hub.core_repo SET read_at = %s WHERE id = %s", (began, repo.id))
            assert store.covering(scene.writer, repo.id, began + BEAT) is None
            found = store.covering(scene.writer, repo.id, began)
            assert found == began
            assert found.utcoffset() == timedelta(hours=5, minutes=30)
            assert underway.abandoned(scene.writer, repo.id, found) is False
    finally:
        held.release()


def test_a_lock_that_is_not_granted_in_time_is_taken_with_the_next_look(
    two: Two, caplog: pytest.LogCaptureFixture
) -> None:
    """A question of another reader stands in the way for longer than `LOCK_TIMEOUT`."""
    scene, repo, held = two.scene, two.scene.repo(), underway.UnderWay()
    read = (repo.id, FIXED_NOW)
    try:
        with scene.writer.transaction():
            assert underway.abandoned(scene.writer, *read)
            held.keep(scene.context.pool, {read})
            assert (held.held, held.session) == (set(), None)
        assert "is read without its lock" in caplog.text
        held.keep(scene.context.pool, {read})
        assert held.held == {read}
    finally:
        held.release()


def test_a_lock_that_cannot_be_given_back_ends_with_its_session(two: Two) -> None:
    """The session does not hold what it should: it is closed, and what is still under way is held by a new one."""
    scene, repo, docs, held = two.scene, two.scene.repo(), two.scene.repo(DOCS_NAME), underway.UnderWay()
    pool, read = scene.context.pool, (repo.id, FIXED_NOW)
    try:
        held.keep(pool, {read, (docs.id, FIXED_NOW)})
        broken = held.session
        broken.execute("SELECT pg_advisory_unlock_all()")
        broken.commit()
        held.keep(pool, {read})
        assert broken.closed
        assert held.held == {read}
        assert free(scene, repo) is False
    finally:
        held.release()


def test_a_reconciliation_nobody_will_complete_holds_no_lock(two: Two) -> None:
    """A full queue refused the pull request it found, so this reader never reads it: no other reader waits for it."""
    scene, reading, repo = two.scene, two.scene.reader, two.scene.repo()
    for _ in range(4):
        two.both()
    reading.queue = DirtyQueue(bound=1, clock=scene.now)
    reading.queue.enqueue(Key.pull(repo.id, 99), "comment")
    change(scene, 12, "Refused by the queue", event=False)
    reading.loop.run_until_complete(reading.reconcile(scene.context, repo))
    assert reading.reconciling[repo.id].keys == {Key.pull(repo.id, 12)}
    assert (reading.under_way.held, reading.under_way.session) == (set(), None)


def test_a_reader_that_halts_gives_its_locks_back_and_takes_them_again_with_its_next_pass(two: Two) -> None:
    """The lane of the job halts (`Job.on_halt`), or the hub's own reader reconciles alone from now on."""
    scene, job, repo = two.scene, two.job, two.scene.repo()
    for _ in range(4):
        two.both()
    read = (repo.id, scene.clock())
    for reading in (job, scene.reader):
        change(scene, 12, f"Found {id(reading)}", event=False)
        reading.loop.run_until_complete(reading.reconcile(scene.context, repo))
        assert reading.under_way.held == {read}
    assert reconciler.JOB.on_halt is reconciler.rest
    reconciler.rest()
    assert (job.under_way.held, set(job.reconciling)) == (set(), {repo.id})
    job._say_under_way(scene.context)
    assert job.under_way.held == {read}
    reconciler.reset()
    assert job.under_way.held == set()
    reconciler.rest()  # there is none any more
    reader.set_apart(False)
    assert (scene.reader.under_way.held, free(scene, repo, read[1])) == (set(), True)
    scene.reader._say_under_way(scene.context)
    assert scene.reader.under_way.held == set()


def test_a_dropped_reconciliation_waits_for_what_the_later_one_found(two: Two, monkeypatch: pytest.MonkeyPatch) -> None:
    """The later one found a difference no event had brought and has not read it yet: it is neither lost nor is the list
    read again for it."""
    scene, job, repo = two.scene, two.job, two.scene.repo()
    for _ in range(4):
        two.both()
    scene.clock.advance(60)
    change(scene, 12, "Found by the later one", event=False)
    reading = scene.reader

    def later() -> None:
        scene.clock.advance(1)
        reading.loop.run_until_complete(reading.reconcile(scene.context, repo))

    overtake(two, monkeypatch, later)
    count = len(scene.github.queries)
    for _ in range(3):
        reconciler.reconcile(scene.context)
        scene.clock.advance(1)
    assert (lists(scene, count), set(job.dropped)) == (2, {repo.id})
    scene.run()  # the later one's read completes it
    assert scene.pull(12, "title") == ("Found by the later one",)
    reconciler.reconcile(scene.context)
    assert (lists(scene, count), job.dropped, job.repeated) == (2, {}, set())


@pytest.mark.parametrize("completes", [True, False])
def test_a_new_holder_repeats_a_dropped_reconciliation_only_where_the_later_one_did_not_complete(
    two: Two, monkeypatch: pytest.MonkeyPatch, completes: bool
) -> None:
    """What the last holder remembered of it ended with its process. The mark of the later one says enough: with it the
    repository is due a period after that one began, without it at once."""
    scene, repo, reading = two.scene, two.scene.repo(), two.scene.reader
    for _ in range(4):
        two.both()
    scene.clock.advance(56)

    def later() -> None:
        scene.clock.advance(1)
        reading.loop.run_until_complete(reading.reconcile(scene.context, repo))

    if not completes:
        monkeypatch.setattr(reading, "_listed_all", lambda *_args: None)
    overtake(two, monkeypatch, later)
    count = len(scene.github.queries)
    reconciler.reconcile(scene.context)
    assert (lists(scene, count), set(two.job.dropped)) == (2, {repo.id})
    two.taken_over()
    two.both()
    assert lists(scene, count) == (2 if completes else 3)
    for _ in range(58):
        two.both()
    assert lists(scene, count) == (2 if completes else 3)
    for _ in range(3):
        two.both()
    assert lists(scene, count) == (3 if completes else 4)


@pytest.mark.parametrize("drops", [1, 2])
@pytest.mark.parametrize("ends", ["failed", "refused", "unfinished"])
def test_a_dropped_reconciliation_is_repeated_once_when_the_later_one_did_not_complete(
    two: Two, monkeypatch: pytest.MonkeyPatch, ends: str, drops: int
) -> None:
    """The later one failed after its first page, GitHub refused it the repository, or it says nothing any more (its
    process ended). The first two are repeated in the next pass, the last after `COVERED_SECONDS`. A repeat that is
    dropped as well waits its period, so two readers never drive each other."""
    scene, job, repo = two.scene, two.job, two.scene.repo()
    for _ in range(4):
        two.both()
    scene.clock.advance(61)
    reading = scene.reader

    def unfinished(*_args: Any) -> None:
        if ends == "failed":
            raise GitHubAppError("unavailable", 502)

    def later() -> None:
        scene.clock.advance(1)
        if ends == "refused":
            with transaction(scene.context.pool) as connection:
                store.set_read_error(connection, repo, "forbidden", scene.clock())
            return
        work = partial(reading.reconcile, scene.context, repo)
        reading.loop.run_until_complete(reading._guarded(scene.context, work, repo, set()))

    monkeypatch.setattr(reading, "_listed_all", unfinished)
    overtake(two, monkeypatch, later, times=drops)
    count = len(scene.github.queries)

    def after(seconds: float) -> int:
        scene.clock.advance(seconds)
        reconciler.reconcile(scene.context)
        return lists(scene, count)

    each = 1 if ends == "refused" else 2  # the job's own request, and the later one's where it sent one
    assert after(0) == each
    if ends == "unfinished":
        assert after(reader.COVERED_SECONDS - 1) == each
    assert after(1) == (each + 1 if drops == 1 else 2 * each)  # the repeat, and the later one's beside it
    repeated, asked = scene.clock(), lists(scene, count)
    assert after(reader.COVERED_SECONDS) == asked
    assert (job.dropped, job.repeated) == ({}, set())
    marked = scene.one("SELECT reconciled_at FROM hub.core_repo WHERE id = %s", repo.id)
    assert (marked == (repeated,)) is (drops == 1)
    assert after(30) == asked + 1


def test_a_dropped_page_an_event_asked_for_is_not_repeated(two: Two, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub's reader reads a repository for an event, and the job's reconciliation, which began later, writes it."""
    scene, job, repo = two.scene, two.job, two.scene.repo()
    for _ in range(4):
        two.both()
    answers = scene.reader._answers

    async def overtaken(*args: Any, **kwargs: Any) -> Any:
        found = await answers(*args, **kwargs)
        scene.clock.advance(1)
        await asyncio.to_thread(job.loop.run_until_complete, job.reconcile(scene.context, repo))
        return found

    monkeypatch.setattr(scene.reader, "_answers", overtaken)
    scene.queue.enqueue(Key.repo(repo.id), "issues")
    count = len(scene.github.queries)
    scene.run()
    marked = scene.one("SELECT reconciled_at FROM hub.core_repo WHERE id = %s", repo.id)
    assert marked == (scene.clock(),)
    scene.run(1)
    assert scene.operations()[count:] == ["reconcile", "reconcile"]
    assert (scene.reader.due, scene.reader.dropped, scene.reader.repeated) == ({}, {}, set())


def test_the_first_page_locks_the_heads_of_the_branches_before_the_repository(
    two: Two, migrated_db: HubDatabase
) -> None:
    """A check's delivery takes the two locks in this order (`handoff.signs`); the other way round the two could wait
    for each other."""
    scene, repo = two.scene, two.scene.repo()
    for _ in range(4):
        two.both()
    scene.clock.advance(60)
    [head] = scene.one("SELECT head_sha FROM hub.core_branch WHERE repo_id = %s AND name = 'develop'", repo.id)
    waits = (
        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
        " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
    )
    reads = threading.Thread(target=reconciler.reconcile, args=(scene.context,))
    try:
        with migrated_db.connect(migrated_db.writer_role, autocommit=True) as watch, scene.writer.transaction():
            lock_head(scene.writer, repo.id, head)
            reads.start()
            deadline = time.monotonic() + 20
            while watch.execute(waits).fetchone() == (0,) and time.monotonic() < deadline:
                time.sleep(0.005)
            assert watch.execute(waits).fetchone() == (1,)
            scene.writer.execute("SELECT 1 FROM hub.core_repo WHERE id = %s FOR UPDATE NOWAIT", (repo.id,))
    finally:
        reads.join(20)
    assert scene.one("SELECT read_at FROM hub.core_repo WHERE id = %s", repo.id) == (scene.clock(),)


def test_the_lock_of_the_repository_lets_the_foreign_keys_of_other_writers_pass(
    two: Two, migrated_db: HubDatabase
) -> None:
    """The read of a pull request holds the heads of the repository and writes rows that name it, while the first page
    holds its row and waits for the heads (`agent_hub.pulls.locks`)."""
    scene, repo = two.scene, two.scene.repo()
    row = "SELECT 1 FROM hub.core_repo WHERE id = %s"
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as other, scene.writer.transaction():
        assert store.superseded(scene.writer, repo, scene.clock()) is False
        assert other.execute(f"{row} FOR KEY SHARE NOWAIT", (repo.id,)).fetchone() == (1,)
        with pytest.raises(psycopg.errors.LockNotAvailable):
            other.execute(f"{row} FOR NO KEY UPDATE NOWAIT", (repo.id,))


class Ticking:
    """The clock of the running hub: two looks at it never give the same time."""

    def __init__(self, scene: Scene) -> None:
        self.scene = scene

    def __call__(self) -> datetime:
        return self.scene.clock.advance(0.001)


@pytest.mark.parametrize(("status", "code"), [(502, "unavailable"), (429, "rate_limited")])
@pytest.mark.parametrize("overtaken", [False, True])
def test_a_failure_after_the_first_page_is_recorded_unless_a_later_reconciliation_succeeded(
    two: Two, monkeypatch: pytest.MonkeyPatch, status: int, code: str, overtaken: bool
) -> None:
    """The second of two pages fails. The first one of the same read has written the repository and hides nothing; that
    of a reconciliation that began later and succeeded does."""
    scene, app, repo = two.scene, two.scene.reader.app, two.scene.repo()
    assert app is not None
    scene.github.page = 2
    context = SimpleNamespace(**{**vars(scene.context), "clock": Ticking(scene)})
    graphql, failed = app.graphql, [False]

    def later() -> None:
        reading = scene.reader
        reading.loop.run_until_complete(reading.reconcile(context, repo))

    async def failing(query: str, asked: Any = None) -> Any:
        if asked.get("cursor") is not None and not failed[0]:
            failed[0] = True
            if overtaken:
                await asyncio.to_thread(later)
            headers = {"retry-after": "30"} if status == 429 else {}
            scene.github.answers.append(httpx.Response(status, headers=headers, json={"message": "Not now"}))
        return await graphql(query, asked)

    monkeypatch.setattr(app, "graphql", failing)
    reconciler.reconcile(context)
    assert failed == [True]
    kept = "SELECT read_failure, read_failure_at > read_at FROM hub.core_repo WHERE id = %s"
    assert scene.one(kept, repo.id) == ((None, None) if overtaken else (code, True))


def test_an_error_of_an_earlier_read_is_not_kept_over_a_later_success(two: Two) -> None:
    """The read error and the failure of a read that began before the stored one say nothing any more; a failure after a
    reconciliation began outlives its success, and a refusal of a later read is kept."""
    scene = two.scene
    two.both()
    repo, now = scene.repo(), scene.clock()
    [stored] = scene.one("SELECT read_at FROM hub.core_repo WHERE id = %s", repo.id)
    earlier = stored - timedelta(seconds=1)
    failure = store.Failure("unavailable", 502, "Server Error", 4000, None)
    kept = "SELECT read_error, read_failure, read_at FROM hub.core_repo WHERE id = %s"

    def facts(began: datetime) -> None:
        store.write_repo(
            scene.writer,
            repo,
            github_id=4242,
            private=False,
            default_branch="main",
            open_issues=3,
            one_review_authors=None,
            now=began,
        )

    with scene.writer.transaction():
        assert store.set_read_error(scene.writer, repo, "forbidden", earlier) is False
        store.set_read_failure(scene.writer, repo, failure, now, began=earlier)
    assert scene.one(kept, repo.id) == (None, None, stored)
    with scene.writer.transaction():
        store.set_read_failure(scene.writer, repo, failure, now, began=stored)
        facts(stored)
    assert scene.one(kept, repo.id) == (None, "unavailable", stored)
    with scene.writer.transaction():
        facts(now)
        assert store.set_read_error(scene.writer, repo, "forbidden", now) is True
    assert scene.one(kept, repo.id) == ("forbidden", None, now)


def test_a_hold_of_either_reader_stops_both_and_every_repository_follows_it_at_once(two: Two) -> None:
    """Both read under one guard. A refusal of GitHub ends the reconciliation's pass, no pass asks while it lasts, and
    then every repository is due, before what they queue."""
    scene = two.scene
    scene.github.answers.append(httpx.Response(429, headers={"retry-after": "30"}))
    assert reconciler.reconcile(scene.context) == set()
    assert (two.job.was_held, two.job.reconciling) == (True, {})
    count = len(scene.github.queries)
    scene.run(1)
    reconciler.reconcile(scene.context)
    assert scene.operations()[count:] == []
    scene.clock.advance(30)
    reconciler.reconcile(scene.context)
    assert scene.operations()[count:] == ["reconcile", "reconcile", "pull", "pull", "pull"]
    assert two.job.app is not None
    assert scene.reader.app is not None
    assert two.job.app.guard is scene.reader.app.guard


def test_without_a_client_the_job_reads_nothing(two: Two) -> None:
    two.job.app = None
    assert reconciler.reconcile(two.scene.context) == set()
    assert two.scene.github.queries == []


def test_the_mirror_process_takes_the_reached_repositories_from_the_database(
    two: Two, writer: psycopg.Connection[Any]
) -> None:
    """GitHub is asked for the list only without a kept answer or for one older than `REACH_SECONDS`; a newer kept
    answer replaces the earlier one, and only the repositories it names are read."""
    scene = two.scene
    asks: list[int] = []

    def ask() -> frozenset[str]:
        asks.append(1)
        return frozenset({NAME})

    two.job.scope = github_access.Scope(ORG, ask)
    two.job.kept_scope = True
    reconciler.reconcile(scene.context)
    assert (len(asks), scene.operations()) == (1, ["reconcile", "pull", "pull", "pull"])

    def keep(repos: list[str], age: float) -> None:
        with writer.transaction():
            writer.execute(
                "INSERT INTO hub.installation_reach (org_id, repos, read_at) VALUES (%s, %s, %s)"
                " ON CONFLICT (org_id) DO UPDATE SET repos = EXCLUDED.repos, read_at = EXCLUDED.read_at",
                (UUID(ORG), repos, scene.clock() - timedelta(seconds=age)),
            )

    keep([DOCS_NAME], 10)
    reconciler.reconcile(scene.context)
    assert two.job.scope.repos == {DOCS_NAME}
    reconciler.reconcile(scene.context)  # the same answer: taken once
    kept = two.job.kept_at
    keep([DOCS_NAME, NAME], 5)
    reconciler.reconcile(scene.context)
    assert two.job.scope.repos == {DOCS_NAME, NAME}
    assert two.job.kept_at != kept
    assert len(asks) == 1
    assert two.job._reach_read(scene.context, scene.clock() + timedelta(seconds=REACH_SECONDS)) is False
    two.job.kept_scope = False
    assert two.job._reach_read(scene.context, scene.clock()) is False


def test_the_job_makes_its_reader_once_and_waits_for_the_apps_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a client at first, as while the App's key has not arrived; each pass asks again, and the client it gets
    reads under the guard of the hub's reader."""
    made: list[Any] = [None]
    monkeypatch.setattr(reader, "app_of", lambda _config: made[0])
    monkeypatch.setattr(github_access, "scope_of", lambda _context: None)
    reader._state["reader"] = None
    reconciler.reset()
    context: Any = SimpleNamespace(config=SimpleNamespace(dfx_app=object()))
    try:
        reconciler.scope_kept(True)
        first = reconciler.reconciler_of(context)
        assert (first.app, first.kept_scope, first.beside) == (None, True, True)
        assert reconciler.current() is first
        guard = object()
        monkeypatch.setitem(reader._state, "reader", SimpleNamespace(app=SimpleNamespace(guard=guard)))
        made[0] = SimpleNamespace(guard=object())
        assert reconciler.reconciler_of(context) is first
        assert first.app is not None
        assert first.app.guard is guard
    finally:
        reconciler.scope_kept(False)
        reconciler.reset()


def test_the_hub_s_reader_leaves_the_reconciliation_while_it_runs_apart(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reader, "app_of", lambda _config: None)
    monkeypatch.setattr(github_access, "scope_of", lambda _context: None)
    reader._state["reader"] = None
    context: Any = SimpleNamespace(config=SimpleNamespace())
    try:
        reader.set_apart(True)
        found = reader.reader_of(context)
        assert (found.reconciles, found.beside) == (False, True)
        reader.set_apart(False)
        assert (found.reconciles, found.beside) == (True, False)
    finally:
        reader.set_apart(False)
        reader._state["reader"] = None
