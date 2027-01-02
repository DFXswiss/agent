"""The job `pulls.red_branches` (ADR-4679): an announced repository is judged at once, the sweep judges every branch, a
branch that fails holds up no other, and a branch the hub no longer follows loses its state."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager, contextmanager
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_doubles.github import webhooks as gh
from agent_hub.db.pool import transaction
from agent_hub.features import GITHUB_MIRROR, GITHUB_MIRROR_CHECKS_MODEL, Switches
from agent_hub.ghmirror import projector
from agent_hub.mirror.duty import HUB
from agent_hub.mirror.link import Link
from agent_hub.pulls import core_repos, handoff, jobs, read, sync
from agent_hub.pulls.core_repos import CoreRepo
from agent_hub.pulls.queue import DirtyQueue
from agent_hub.pulls.redbranch import jobs as red_jobs
from agent_hub.pulls.redbranch import store, told
from agent_hub.redrepair import store as repairs
from agent_hub.stream.publish import MemoryPublisher, Published, set_publisher
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.measuring.support import Heard, heard
from tests.platform.hub.mirror.support import as_the_mirror
from tests.platform.hub.pulls.redbranch.support import MAX_AGE, Stopped, World, sha
from tests.platform.hub.pulls.test_core_handoff import ORG, double, pull
from tests.platform.hub.test_volume_cache import Director, script


@pytest.fixture
def timed() -> list[float]:
    """The delays of the wakes for a later time."""
    return []


@pytest.fixture(autouse=True)
def woken(monkeypatch: pytest.MonkeyPatch, timed: list[float]) -> list[str]:
    """The jobs woken at once, with an empty set of announced repositories."""
    found: list[str] = []

    def wake(name: str, after: float = 0.0) -> bool:
        if after:
            timed.append(after)
        else:
            found.append(name)
        return True

    monkeypatch.setattr(told, "wake", wake)
    monkeypatch.setattr(told, "TOLD", told.Told())
    return found


class Frames:
    """The frames `pulls` the pages get, whichever way: published after a commit, or sent with it over the bus."""

    def __init__(self, after: MemoryPublisher, bus: Heard) -> None:
        self._after, self._bus = after, bus
        self._cleared = 0

    def _with_commits(self) -> list[Published]:
        return [item for item in self._bus.items() if item.frame == "pulls"]

    def items(self) -> list[Published]:
        return [*self._after.items(), *self._with_commits()[self._cleared :]]

    def clear(self) -> None:
        self._after.clear()
        self._cleared = len(self._with_commits())


@pytest.fixture
def frames(migrated_db: HubDatabase) -> Iterator[Frames]:
    after = MemoryPublisher()
    previous = set_publisher(after)
    try:
        with heard(migrated_db.writer_url) as bus:
            yield Frames(after, bus)
    finally:
        set_publisher(previous)


def stopping(
    asked: Callable[[], bool], *, committed: bool, error: type[BaseException] = Stopped
) -> Callable[[Any], AbstractContextManager[Any]]:
    """`transaction` of a process that ends right after the commit, or right before it, once `asked` says so; with
    another `error` the process goes on and only the answer of the commit is lost."""

    @contextmanager
    def stops(pool: Any) -> Iterator[Any]:
        with transaction(pool) as connection:
            yield connection
            if asked() and not committed:
                raise error
        if asked():
            raise error

    return stops


@pytest.fixture
def context(world: World, pool: Any) -> Any:
    features = Switches("local", frozenset({GITHUB_MIRROR, GITHUB_MIRROR_CHECKS_MODEL}))
    return SimpleNamespace(pool=pool, clock=world.clock, config=SimpleNamespace(features=features))


def shown(world: World) -> dict[str, Any] | None:
    """`light` of the branch as `GET /v1/orgs/{org}/pulls/summary` answers it."""
    with world.writer.transaction():
        answer = read.summary(world.writer, world.org, UUID(int=1))
    (found,) = [branch for branch in answer["repos"][0]["branches"] if branch["name"] == world.branch]
    light: dict[str, Any] | None = found["light"]
    return light


def missed(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if "no event announced it" in record.getMessage()]


def state(world: World) -> str | None:
    light = world.light()
    return None if light is None else light.state


def test_an_announcement_wakes_the_job_and_is_taken_once(woken: list[str]) -> None:
    told.announce([])
    assert woken == []
    told.announce([UUID(ORG), UUID(ORG)])
    assert woken == [red_jobs.JOB.name]
    assert told.TOLD.take() == {UUID(ORG)}
    assert told.TOLD.take() == set()


def test_a_delivery_announces_the_repository_after_its_commit(world: World, woken: list[str]) -> None:
    repo = world.repo
    handoff.enqueue(handoff.Reads(branches=[repo]), queue=DirtyQueue(clock=lambda: 0.0))
    assert (woken, told.TOLD.take()) == ([red_jobs.JOB.name], {repo})
    handoff.enqueue(handoff.Reads(), queue=DirtyQueue(clock=lambda: 0.0))
    assert woken == [red_jobs.JOB.name]


@pytest.mark.parametrize(
    ("list_rows", "count", "named"), [(0, 12, None), (1, 0, None), (1, 12, 12), (1, 250, 200)], ids=str
)
def test_the_red_branch_of_the_volume_seed_stays_red(
    world: World,
    context: Any,
    pool: Any,
    monkeypatch: pytest.MonkeyPatch,
    *,
    list_rows: int,
    count: int,
    named: int | None,
) -> None:
    """`Seeder.red_branch` of `scripts/hub_test_volume.py`: the list page of the branches has its rows in the volume
    gate, also when the judge looked at the branch before and after, and the hub orders no repair there."""
    volume: Any = script("hub_test_volume")
    monkeypatch.setattr(volume, "now", world.clock)
    seeder, org = volume.Seeder(Director(pool)), SimpleNamespace(id=ORG)
    seeder.core_pulls(org, "abcdef03-0000-7000-8000-000000000003", 3, list_rows=list_rows)
    red_jobs.Passes().run(context)
    seeder.red_branch(org, count)
    world.clock.advance(3600)
    red_jobs.Passes().run(context)
    due = repairs.due(world.writer)
    hub: Any = None  # a decision that asked for anything of the hub would fail here
    assert {repairs.step(world.writer, cause, repo, world.clock(), hub).kind for cause, repo, _new in due} <= {"left"}
    assert len(due) == (named is not None)
    found = [light for light in store.lights(world.writer, world.org) if light.branch == "main"]
    if named is None:
        assert found == []
        return
    [light] = found
    assert light.red is not None
    [cause] = light.red.causes
    assert (light.state, light.red.checks_total, cause.kind, cause.pulls_total) == ("red", 12, "code", named)


def test_a_push_and_a_result_of_a_listed_branch_name_its_repository(world: World, monkeypatch: Any) -> None:
    named: list[tuple[UUID, ...]] = []
    real = handoff.Reads.__init__

    def kept(self: Any, *args: Any, **named_args: Any) -> None:
        real(self, *args, **named_args)
        named.append(self.branches)

    monkeypatch.setattr(handoff.Reads, "__init__", kept)
    world.push("a")
    world.check("a", types="failure")
    world.check("a", types="failure")  # the same rollup: nothing of the branch changed
    world.check("b", types="failure")  # a commit of no branch
    assert named == [(world.repo,), (world.repo,), (), ()]


def test_the_sweep_judges_every_branch_and_a_wake_only_the_announced_ones(
    world: World, context: Any, frames: Frames
) -> None:
    world.push("a")
    world.check("a", types="success")
    passes = red_jobs.Passes()
    assert passes.run(context) == 1  # the other listed branches have no commit yet
    assert (state(world), frames.items()) == (None, [])
    world.clock.advance(30)
    assert passes.run(context) == 0  # woken without an announcement, and no sweep is due
    world.clock.advance(30)
    assert passes.run(context) == 1
    assert state(world) == "green"
    assert [(item.frame, item.data) for item in frames.items()] == [("pulls", {"org_id": ORG})]
    world.push("b", "a")
    world.check("b", types="failure")
    world.clock.advance(1)
    told.announce([world.repo])
    assert passes.run(context) == 1
    assert state(world) == "red"
    assert len(frames.items()) == 2
    world.clock.advance(60)
    assert passes.run(context) == 1
    assert len(frames.items()) == 2  # nothing changed, so no page reads again


@pytest.mark.parametrize("result", ["success", "failure"])
def test_the_end_of_a_run_brings_the_verdict_to_the_page_without_the_sweep(
    world: World, context: Any, frames: Frames, woken: list[str], result: str
) -> None:
    passes = red_jobs.Passes()
    passes.run(context)  # the sweep; the next one is a minute away
    world.push("a")
    world.workflow("a", "in_progress")
    assert projector.drain(context) == 1
    world.check("a", types=result)
    told.announce([world.repo])  # what the hand-over of the check does
    assert passes.run(context) == 1
    assert (shown(world), woken) == (None, [red_jobs.JOB.name])  # the run goes on: more may come
    world.clock.advance(5)
    world.workflow("a", "completed")
    assert projector.drain(context) == 1
    assert woken == [red_jobs.JOB.name] * 2
    assert passes.run(context) == 1
    light = shown(world)
    assert light is not None
    assert light["state"] == {"success": "green", "failure": "red"}[result]
    # a failed check blocks the repository before there is a verdict, which the page is told as well
    told_pages = {"success": 1, "failure": 2}[result]
    assert [(item.frame, item.data) for item in frames.items()] == [("pulls", {"org_id": ORG})] * told_pages


def test_a_run_that_ended_in_the_mirror_process_reaches_the_judge_in_the_hub(
    world: World, context: Any, migrated_db: HubDatabase, woken: list[str]
) -> None:
    """The mirror process projects the delivery and has no job that judges (ADR-4716). Red on the old state: the
    announcement stayed in its memory, and only the sweep brought the verdict."""
    passes = red_jobs.Passes()
    passes.run(context)  # the sweep; the next one is a minute away
    world.push("a")
    world.check("a", types="success")
    world.clock.advance(5)
    world.workflow("a", "completed")
    with as_the_mirror(context, migrated_db, "branches") as said:
        assert projector.drain(context) == 1
    assert (woken, passes.run(context), shown(world)) == ([], 0, None)
    (text,) = said
    Link(context, HUB).take(text)
    assert woken == [red_jobs.JOB.name]
    assert passes.run(context) == 1
    assert state(world) == "green"


@pytest.mark.parametrize("broken", [False, True])
def test_a_pass_of_the_projector_tells_all_its_ended_runs_at_once(
    world: World, context: Any, monkeypatch: pytest.MonkeyPatch, broken: bool
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(told, "ended", lambda _pool, commits: calls.append([commit.sha for commit in commits]))
    for head in ("a", "b"):
        world.workflow(head, "completed")
    if broken:
        project = projector.project_one
        seen: list[Any] = []

        def fails(*args: Any, **named: Any) -> Any:
            seen.append(args)
            if len(seen) > 2:
                raise RuntimeError("invented")
            return project(*args, **named)

        monkeypatch.setattr(projector, "project_one", fails)
        with pytest.raises(RuntimeError, match="invented"):
            projector.drain(context)
    else:
        assert projector.drain(context) == 2
    assert calls == [[sha("a"), sha("b")]]


def test_only_the_owner_of_the_repository_ends_a_run_of_its_branch(
    world: World, context: Any, woken: list[str]
) -> None:
    world.push("a")
    told.ended(context.pool, [told.Commit(7, "someone-else", sha("a")), told.Commit(7, "invented-org", sha("b"))])
    told.ended(context.pool, [])
    assert (woken, told.TOLD.take()) == ([], set())
    told.ended(context.pool, [told.Commit(7, "invented-org", sha("a"))])
    assert told.TOLD.take() == {world.repo}


def test_the_end_of_a_run_on_a_merge_result_names_the_repository_of_its_base(world: World, context: Any) -> None:
    """The commit of a group is no head of a listed branch; the check of the merge result waits for it."""
    commit = told.Commit(7, "invented-org", sha("group"))
    told.ended(context.pool, [commit])
    assert told.TOLD.take() == set()
    world.writer.execute(
        "UPDATE hub.core_branch SET merge_check = jsonb_build_object('commit', %s::text) WHERE repo_id = %s",
        (commit.sha, world.repo),
    )
    told.ended(context.pool, [commit])
    assert told.TOLD.take() == {world.repo}


@pytest.mark.parametrize(("base", "listed"), [("develop", True), ("feature-two", False)])
def test_a_merge_into_a_listed_branch_names_its_repository(world: World, base: str, listed: bool) -> None:
    named: list[UUID] = []
    found = pull(base=base, state="merged", merged_at=1000, closed=1000, merged_sha=sha("b"))
    payload = gh.pull_request(double(), found, "closed", world.at)
    with world.writer.transaction():
        handoff.hand_off(world.writer, "pull_request", payload, 1, world.clock(), branches=named)
    assert named == ([world.repo] if listed else [])


def test_a_verdict_that_waits_for_a_time_wakes_the_job_then(world: World, context: Any, timed: list[float]) -> None:
    passes = red_jobs.Passes()
    world.push("a")
    world.check("a", types="success")
    passes.run(context)
    world.clock.advance(20)
    told.announce([world.repo])
    passes.run(context)
    assert timed == [60 + told.MARGIN]  # one wake for the one time
    world.clock.advance(41)
    passes.swept_at = world.clock()  # no sweep is due
    assert passes.run(context) == 1
    assert state(world) == "green"


def test_the_sweep_names_what_no_event_announced(world: World, context: Any, caplog: pytest.LogCaptureFixture) -> None:
    passes = red_jobs.Passes()
    passes.run(context)
    world.push("a")
    world.check("a", types="failure")  # nobody announces it
    world.clock.advance(60)
    assert passes.run(context) == 1
    assert state(world) == "red"
    assert missed(caplog) == []  # its announcement may still be on its way
    world.clock.advance(60)
    passes.run(context)
    (line,) = missed(caplog)
    assert line == (
        f"pulls.red_branches repo={world.repo} branch={world.id()} head={sha('a')} judged by the timer,"
        " no event announced it"
    )
    world.clock.advance(60)
    passes.run(context)
    assert len(missed(caplog)) == 1


def test_an_announcement_on_its_way_is_no_missed_event(
    world: World, context: Any, caplog: pytest.LogCaptureFixture
) -> None:
    passes = red_jobs.Passes()
    passes.run(context)
    world.push("a")
    world.check("a", types="failure")
    world.clock.advance(60)
    passes.run(context)  # the sweep comes between the commit and the announcement
    world.clock.advance(1)
    told.announce([world.repo])
    passes.run(context)
    for _ in range(2):
        world.clock.advance(60)
        passes.run(context)
    assert missed(caplog) == []


def test_the_first_sweep_after_a_start_names_nothing(
    world: World, context: Any, caplog: pytest.LogCaptureFixture
) -> None:
    world.push("a")
    world.check("a", types="failure")
    passes = red_jobs.Passes()
    for _ in range(3):
        passes.run(context)
        world.clock.advance(60)
    assert state(world) == "red"
    assert missed(caplog) == []


def test_what_time_alone_brings_is_no_missed_event(
    world: World, context: Any, caplog: pytest.LogCaptureFixture
) -> None:
    world.rule(stuck=60)
    world.push("a")
    world.light_checks("a")
    world.runs(contracts=MAX_AGE - timedelta(minutes=10))
    passes = red_jobs.Passes()
    minute = timedelta(minutes=1)
    for _ in range(12):
        world.clock.advance(minute.total_seconds())
        passes.run(context)
    assert set(world.causes()) == {"rows"}
    world.push("b", "a")
    world.running("b", "in_progress")
    world.check("b", types=None)
    told.announce([world.repo])
    for _ in range(63):
        world.clock.advance(minute.total_seconds())
        passes.run(context)
    assert set(world.causes()) == {"rows", "infrastructure"}
    assert missed(caplog) == []


def test_a_run_open_too_long_beside_a_stopped_one_is_no_missed_event(
    world: World, context: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """The stopped run names the cause, but time alone brought the verdict. Red on the old state: logged as missed."""
    world.rule(stuck=60)
    passes = red_jobs.Passes()
    passes.run(context)
    world.push("a")
    world.running("a", "in_progress")
    world.check("a", types="timed_out")
    told.announce([world.repo])
    for _ in range(64):
        world.clock.advance(60)
        passes.run(context)
    assert [(cause.kind, cause.reason) for cause in world.causes().values()] == [("infrastructure", "stopped_run")]
    assert missed(caplog) == []


@pytest.mark.parametrize("judged", [False, True])
def test_a_run_first_seen_after_its_time_is_a_missed_event(
    world: World, context: Any, caplog: pytest.LogCaptureFixture, judged: bool
) -> None:
    """Its time passed many sweeps ago, so no clock brought it since the last one. Red on the old state: any run open
    too long read as brought by time."""
    world.rule(stuck=60)
    if judged:
        world.green("a")
    passes = red_jobs.Passes()
    passes.run(context)
    if not judged:
        world.push("a")
    world.running("a", "in_progress")  # nobody announces it
    world.writer.execute("UPDATE hub.gh_workflow_run SET as_of = as_of - interval '2 hours'")
    for _ in range(2):
        world.clock.advance(60)
        passes.run(context)
    assert [cause.reason for cause in world.causes().values()] == ["unfinished_run"]
    (line,) = missed(caplog)
    assert f"head={sha('a')} " in line


@pytest.mark.parametrize("told_of", [False, True])
def test_a_merge_missed_beside_a_run_that_timed_out_is_a_missed_event(
    world: World, context: Any, caplog: pytest.LogCaptureFixture, told_of: bool
) -> None:
    """A red head gets a new run that never ends, and the merge behind its commit is named only in the minute the run
    times out. Red on the old state: the timeout explained both. An announced merge is named at once, although the run
    holds the verdict back."""
    world.rule(stuck=60)
    world.green("a")
    world.push("b", "a")
    world.check("b", types="failure")
    passes = red_jobs.Passes()
    passes.run(context)
    world.running("b", "in_progress")
    for _ in range(59):
        world.clock.advance(60)
        passes.run(context)
    assert set(world.causes()) == {"code"}
    world.merged(12, "b")
    if told_of:
        told.announce([world.repo])
        passes.run(context)
        assert world.causes()["code"].came.pulls == (12,)
    world.clock.advance(60)
    passes.run(context)
    assert set(world.causes()) == {"code", "infrastructure"}
    assert world.causes()["code"].came.pulls == (12,)
    world.clock.advance(60)
    passes.run(context)
    assert len(missed(caplog)) == (0 if told_of else 1)


def test_a_wait_that_ends_with_the_sweep_is_no_missed_event(
    world: World, context: Any, caplog: pytest.LogCaptureFixture
) -> None:
    passes = red_jobs.Passes()
    passes.run(context)
    world.push("a")
    world.check("a", types="success")
    told.announce([world.repo])
    passes.run(context)  # green a minute after its checks, which is when the sweep comes
    for _ in range(3):
        world.clock.advance(60)
        passes.run(context)
    assert (state(world), missed(caplog)) == ("green", [])


def test_a_reminder_is_no_announcement(world: World, context: Any, caplog: pytest.LogCaptureFixture) -> None:
    """A time that comes while a find waits for its announcement. Red on the old state: it cleared the find."""
    passes = red_jobs.Passes()
    passes.run(context)
    world.push("a")
    world.check("a", types="failure")  # nobody announces it
    world.clock.advance(60)
    told.TOLD.remind(world.repo, world.clock() + timedelta(seconds=3), world.clock())
    passes.run(context)
    assert set(passes.finds) == {world.id()}
    world.clock.advance(3)
    assert passes.run(context) == 1  # the reminder; within `QUEUED`
    assert set(passes.finds) == {world.id()}
    world.clock.advance(60)
    passes.run(context)
    assert len(missed(caplog)) == 1


def test_a_reminder_hides_no_event_missed_beside_it(
    world: World, context: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """Red on the old state: the sweep took the repository of a time that came as announced."""
    passes = red_jobs.Passes()
    passes.run(context)
    world.push("a")
    world.check("a", types="failure")  # nobody announces it
    told.TOLD.remind(world.repo, world.clock() + timedelta(seconds=60), world.clock())
    for _ in range(2):
        world.clock.advance(60)
        passes.run(context)
    assert len(missed(caplog)) == 1


def test_a_merge_named_late_without_its_announcement_is_a_missed_event(
    world: World, context: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """The sweep alone completes the origin. Red on the old state: nothing new in the causes read as brought by time."""
    world.green("a")
    world.push("b", "a")
    world.check("b", types="failure")
    passes = red_jobs.Passes()
    passes.run(context)
    assert world.causes()["code"].came.unnamed == 1
    world.merged(12, "b")  # nobody announces it
    world.clock.advance(60)
    passes.run(context)
    assert world.causes()["code"].came.pulls == (12,)
    world.clock.advance(60)
    passes.run(context)
    (line,) = missed(caplog)
    assert f"head={sha('b')} " in line


def test_a_row_that_expires_hides_no_event_missed_beside_it(
    world: World, context: Any, caplog: pytest.LogCaptureFixture
) -> None:
    world.rule()
    world.push("a")
    world.light_checks("a")
    world.runs(contracts=MAX_AGE - timedelta(seconds=90))
    passes = red_jobs.Passes()
    world.clock.advance(60)
    passes.run(context)
    world.check("a", lint="failure")  # nobody announces it, and the row expires before the sweep
    world.clock.advance(60)
    passes.run(context)
    assert set(world.causes()) == {"rows", "unclear"}
    world.clock.advance(60)
    passes.run(context)
    assert len(missed(caplog)) == 1


def test_a_list_taken_over_unannounced_with_a_row_expired_long_before_is_a_missed_event(
    world: World, context: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """The row expired after the head's check judged the list, but many sweeps ago: no clock brought it since the last
    one, the list did, and its event was lost."""
    world.rule()
    world.push("a")
    world.light_checks("a")
    world.runs(contracts=timedelta(hours=1))
    passes = red_jobs.Passes()
    for _ in range(60):
        world.clock.advance(60)
        passes.run(context)
    assert state(world) == "green"
    world.runs(contracts=MAX_AGE + timedelta(minutes=30))  # nobody announces it
    world.clock.advance(60)
    passes.run(context)
    assert set(world.causes()) == {"rows"}
    for _ in range(2):
        world.clock.advance(60)
        passes.run(context)
    assert len(missed(caplog)) == 1


def test_a_pass_without_a_change_writes_nothing_and_waits_for_no_lock(
    world: World, context: Any, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    world.rule()
    world.push("a")
    world.light_checks("a", types="failure")
    passes = red_jobs.Passes()
    passes.run(context)
    assert state(world) == "red"
    before = world.written()
    stepped: list[UUID] = []
    monkeypatch.setattr(store, "step", lambda connection, branch, now: stepped.append(branch))
    with owner.transaction():
        for table in ("core_branch", "core_branch_head", "core_branch_red", "core_branch_red_cause"):
            owner.execute(f"LOCK TABLE hub.{table} IN SHARE ROW EXCLUSIVE MODE")  # as a writer holds its rows, or more
        world.clock.advance(60)
        assert passes.run(context) == 1
    assert (stepped, world.written()) == ([], before)


def test_a_pass_reads_every_branch_in_the_same_statements(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    class Counting:
        def execute(self, query: str, params: Any = None) -> Any:
            asked.append(query)
            return world.writer.execute(query, params)

    world.push("a")
    world.light_checks("a")
    assert len(store.standings(Counting(), world.clock())) == 1
    one = len(asked)
    for branch in ("staging", "main"):
        world.branch = branch
        world.push("a")
    asked.clear()
    assert len(store.standings(Counting(), world.clock())) == 3
    assert (len(asked), one) == (6, 6)


def test_a_branch_that_cannot_be_judged_holds_up_no_other(
    world: World, context: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    for branch in ("develop", "main"):
        world.branch = branch
        world.push("a")
    world.check("a", types="success")
    world.clock.advance(60)
    world.branch = "develop"
    broken, step = world.id(), store.step

    def fails(connection: Any, branch: UUID, now: Any) -> Any:
        if branch == broken:
            raise RuntimeError("invented")
        return step(connection, branch, now)

    monkeypatch.setattr(store, "step", fails)
    with caplog.at_level(logging.ERROR, "agent_hub.pulls"):
        assert red_jobs.Passes().run(context) == 2
    assert f"branch={broken} not judged" in caplog.text
    assert state(world) is None
    world.branch = "main"
    assert state(world) == "green"


def test_a_branch_the_hub_no_longer_follows_loses_its_state(world: World, context: Any, frames: Frames) -> None:
    for branch, result in (("develop", "failure"), ("main", "success")):
        world.branch = branch
        world.push("a" if branch == "main" else "b")
        world.check("a" if branch == "main" else "b", types=result)
    passes = red_jobs.Passes()
    world.clock.advance(60)
    assert passes.run(context) == 2
    frames.clear()
    with world.writer.transaction():
        sync.write_list(world.writer, ORG, (CoreRepo("Invented-Org/Core", None, ("staging",)),), {}, world.clock())
    world.clock.advance(60)
    assert passes.run(context) == 0
    assert store.lights(world.writer, world.org) == []
    assert world.rows("SELECT light_state FROM hub.core_branch WHERE light_state IS NOT NULL") == []
    assert world.rows("SELECT ended_at, green_sha FROM hub.core_branch_red") == [(world.clock(), None)]
    assert world.audit()[-1] == ("closed", "unlisted", "code:failed_check", "none")
    assert len(frames.items()) == 1  # the green branch had no red phase to end


@pytest.mark.parametrize("entries", [(CoreRepo("invented-org/core", None, ("staging", "main")),), ()])
def test_a_branch_or_a_repository_taken_off_the_list_ends_its_red_phase_at_once(
    world: World, context: Any, frames: Frames, monkeypatch: pytest.MonkeyPatch, entries: tuple[CoreRepo, ...]
) -> None:
    """The synchronization announces it after its commit. Red on the old state: only the sweep closed the phase."""
    world.push("a")
    world.check("a", types="failure")
    passes = red_jobs.Passes()
    passes.run(context)
    assert state(world) == "red"
    told.TOLD.take()
    frames.clear()
    monkeypatch.setattr(core_repos, "load", lambda: entries)
    context.config.core_repos_org, context.config.core_repo_aliases = ORG, {}
    world.clock.advance(1)
    assert sync.sync_repos(context) is not None
    passes.run(context)  # no sweep is due
    assert world.rows("SELECT ended_at FROM hub.core_branch_red") == [(world.clock(),)]
    assert world.rows("SELECT light_state FROM hub.core_branch WHERE light_state IS NOT NULL") == []
    assert world.audit()[-1] == ("closed", "unlisted", "code:failed_check", "none")
    # one for the changed list, one for the end of the red phase
    assert [(item.frame, item.data) for item in frames.items()] == [("pulls", {"org_id": ORG})] * 2


@pytest.mark.parametrize("judged", [True, False])
@pytest.mark.parametrize("entries", [(CoreRepo("invented-org/core", None, ("staging", "main")),), ()])
def test_a_branch_that_was_not_red_leaves_the_pages_with_the_list(
    world: World,
    context: Any,
    frames: Frames,
    monkeypatch: pytest.MonkeyPatch,
    *,
    judged: bool,
    entries: tuple[CoreRepo, ...],
) -> None:
    """Red on the old state: without a red phase to end nothing told an open page of the changed list."""
    if judged:
        world.green("a")
    else:
        world.push("a")
    passes = red_jobs.Passes()
    passes.run(context)
    told.TOLD.take()
    frames.clear()
    monkeypatch.setattr(core_repos, "load", lambda: entries)
    context.config.core_repos_org, context.config.core_repo_aliases = ORG, {}
    assert sync.sync_repos(context) is not None
    assert [(item.frame, item.data) for item in frames.items()] == [("pulls", {"org_id": ORG})]
    passes.run(context)  # at the same time: no sweep is due
    assert sync.sync_repos(context) is not None  # the same list again
    assert len(frames.items()) == 1
    assert store.lights(world.writer, world.org) == []


@pytest.mark.parametrize("committed", [True, False])
@pytest.mark.parametrize("synchronize", [sync.sync_repos, sync.sync_overview])
def test_a_process_that_stops_around_the_commit_of_the_list_tells_the_pages_once(
    world: World,
    context: Any,
    frames: Frames,
    monkeypatch: pytest.MonkeyPatch,
    *,
    synchronize: Callable[[Any], sync.SyncResult | None],
    committed: bool,
) -> None:
    """The frame goes with the commit that changes the list. Red on the old state: it followed the commit, and no later
    pass found the change again."""
    world.writer.execute(
        "INSERT INTO hub.core_pull_overview (org_id, repos, set_by, set_at) VALUES (%s, %s, %s, %s)",
        (ORG, ["Invented-Org/Extra"], ORG, world.clock()),
    )
    monkeypatch.setattr(core_repos, "load", lambda: (CoreRepo("invented-org/core", None, ("staging", "main")),))
    context.config.core_repos_org, context.config.core_repo_aliases = ORG, {}
    with monkeypatch.context() as ending:
        ending.setattr(sync, "transaction", stopping(lambda: True, committed=committed))
        with pytest.raises(Stopped):
            synchronize(context)
    once = [("pulls", {"org_id": ORG})]
    assert [(item.frame, item.data) for item in frames.items()] == (once if committed else [])
    synchronize(context)  # another hub
    assert [(item.frame, item.data) for item in frames.items()] == once


def unlist(world: World) -> None:
    """Take the branch `develop` off the list and announce it, as the synchronization does."""
    with world.writer.transaction():
        sync.write_list(world.writer, ORG, (CoreRepo("Invented-Org/Core", None, ("staging",)),), {}, world.clock())
    told.announce([world.repo])


def test_a_held_branch_off_the_list_ends_its_red_phase_once_its_lock_is_gone(
    world: World, context: Any, owner: psycopg.Connection[Any], timed: list[float], caplog: pytest.LogCaptureFixture
) -> None:
    """Another transaction holds the branch and ends without a change, so it announces nothing. Red on the old state:
    the red phase stayed open until the next sweep."""
    world.push("a")
    world.check("a", types="failure")
    passes = red_jobs.Passes()
    passes.run(context)
    unlist(world)
    with owner.transaction():
        owner.execute("SELECT 1 FROM hub.core_branch WHERE id = %s FOR UPDATE", (world.id(),))
        passes.run(context)
    ended = "SELECT ended_at FROM hub.core_branch_red"
    assert (world.rows(ended), timed) == ([(None,)], [1 + told.MARGIN])
    world.clock.advance(1)
    passes.run(context)  # the reminder; no sweep is due
    assert (world.rows(ended), passes.busy) == ([(world.clock(),)], {})
    for _ in range(3):
        world.clock.advance(60)
        passes.run(context)
    assert missed(caplog) == []


def test_a_held_branch_is_asked_for_only_so_often(
    world: World, context: Any, owner: psycopg.Connection[Any], timed: list[float], caplog: pytest.LogCaptureFixture
) -> None:
    world.push("a")
    world.check("a", types="failure")
    passes = red_jobs.Passes()
    passes.run(context)
    unlist(world)
    with owner.transaction():
        owner.execute("SELECT 1 FROM hub.core_branch WHERE id = %s FOR UPDATE", (world.id(),))
        for _ in range(130):
            passes.run(context)
            world.clock.advance(1)
    assert timed == [seconds + told.MARGIN for seconds in (1, 2, 4, 8, 16)]
    world.clock.advance(60)
    passes.run(context)  # the sweep
    assert world.audit()[-1][:2] == ("closed", "unlisted")
    world.clock.advance(60)
    passes.run(context)
    assert missed(caplog) == []  # it was announced


def test_an_announced_branch_that_is_held_is_judged_once_its_lock_is_gone(
    world: World, context: Any, owner: psycopg.Connection[Any], timed: list[float]
) -> None:
    passes = red_jobs.Passes()
    passes.run(context)
    world.push("a")
    world.check("a", types="failure")
    told.announce([world.repo])
    with owner.transaction():
        owner.execute("SELECT 1 FROM hub.core_branch WHERE id = %s FOR UPDATE", (world.id(),))
        passes.run(context)
    assert (state(world), timed) == (None, [1 + told.MARGIN])
    world.clock.advance(1)
    passes.run(context)  # the reminder; no sweep is due
    assert (state(world), passes.busy) == ("red", {})


def test_a_held_branch_hides_no_event_missed_on_another_one(
    world: World, context: Any, owner: psycopg.Connection[Any], caplog: pytest.LogCaptureFixture
) -> None:
    """`develop` was announced and is held while `staging` turns red unannounced. Red on the old state: the held branch
    counted as an announcement of the whole repository, and the sweep logged nothing."""
    passes = red_jobs.Passes()
    passes.run(context)
    world.push("a")
    world.check("a", types="failure")
    told.announce([world.repo])
    with owner.transaction():
        owner.execute("SELECT 1 FROM hub.core_branch WHERE id = %s FOR UPDATE", (world.id(),))
        passes.run(context)
        assert passes.held == {world.id()}
        world.branch = "staging"
        world.push("b")
        world.check("b", types="failure")  # nobody announces it
        world.clock.advance(60)
        passes.run(context)  # the sweep
        assert state(world) == "red"
    for _ in range(2):
        world.clock.advance(60)
        passes.run(context)
    (line,) = missed(caplog)
    assert f"branch={world.id()} head={sha('b')} " in line
    world.branch = "develop"
    assert (state(world), passes.held) == ("red", set())


def test_a_figure_beside_a_held_branch_is_no_missed_event_of_its_own(
    world: World, context: Any, owner: psycopg.Connection[Any], caplog: pytest.LogCaptureFixture
) -> None:
    """Another hub holds the branch the sweep finds red, and the figure follows from that branch. Red on the old state:
    the sweep logged the figure as a second missed event."""
    passes = red_jobs.Passes()
    passes.run(context)
    world.push("a")
    world.check("a", types="failure")  # nobody announces it
    world.clock.advance(60)
    with owner.transaction():
        owner.execute("SELECT 1 FROM hub.core_branch WHERE id = %s FOR UPDATE", (world.id(),))
        passes.run(context)  # the sweep
    assert (state(world), blocked(world), set(passes.finds)) == (None, True, {world.id()})
    for _ in range(2):
        world.clock.advance(60)
        passes.run(context)
    (line,) = missed(caplog)
    assert f"branch={world.id()} head={sha('a')} " in line


def test_the_sweep_names_an_unlisted_branch_that_nobody_announced(
    world: World, context: Any, caplog: pytest.LogCaptureFixture
) -> None:
    world.push("a")
    world.check("a", types="failure")
    passes = red_jobs.Passes()
    passes.run(context)
    with world.writer.transaction():
        sync.write_list(world.writer, ORG, (CoreRepo("Invented-Org/Core", None, ("staging",)),), {}, world.clock())
    for _ in range(3):
        world.clock.advance(60)
        passes.run(context)
    assert world.audit()[-1][:2] == ("closed", "unlisted")
    (line,) = missed(caplog)
    assert f"branch={world.id()} head={sha('a')} " in line


def blocked(world: World) -> bool:
    """`blocked` of the repository as it is stored."""
    return bool(world.rows("SELECT blocked FROM hub.core_repo WHERE id = %s", world.repo)[0][0])


def announced(world: World, context: Any, passes: red_jobs.Passes, seconds: float = 1) -> None:
    """A pass an event of the repository woke; no sweep is due."""
    world.clock.advance(seconds)
    passes.swept_at = world.clock()
    told.announce([world.repo])
    passes.run(context)


@pytest.mark.parametrize(("branch", "blocks"), [("develop", True), ("staging", True), ("main", False)])
def test_the_job_stores_whether_a_repository_is_blocked(
    world: World, context: Any, frames: Frames, branch: str, blocks: bool
) -> None:
    """KONZEPT E-101: the verdict of a red `develop` or `staging` is stored on the repository with the pass that brought
    it, and taken back with the one that finds the branch green. Red on the old state: each request worked it out."""
    passes = red_jobs.Passes()
    passes.run(context)
    world.branch = branch
    world.push("a")
    world.check("a", types="failure")
    announced(world, context, passes)
    assert (state(world), blocked(world)) == ("red", blocks)
    assert len(frames.items()) == 1  # the verdict and the figure go to the page in one frame
    world.push("b", "a")
    world.check("b", types="success")
    announced(world, context, passes, 61)
    assert (state(world), blocked(world)) == ("green", False)
    assert len(frames.items()) == 2


@pytest.mark.parametrize("committed", [True, False])
def test_a_process_that_stops_around_the_commit_of_the_figure_tells_the_pages_once(
    world: World, context: Any, frames: Frames, monkeypatch: pytest.MonkeyPatch, *, committed: bool
) -> None:
    """The frame goes with the commit that stores `blocked`. Red on the old state: it followed the commit, and no later
    pass found the change again."""
    passes, block, stored = red_jobs.Passes(), store.block, list[UUID]()
    passes.run(context)
    world.push("a")
    world.running("a", "in_progress")  # no verdict yet: only the figure changes
    world.check("a", types="failure")

    def storing(connection: Any, repo: UUID) -> UUID | None:
        stored.append(repo)
        return block(connection, repo)

    with monkeypatch.context() as ending:
        ending.setattr(store, "block", storing)
        ending.setattr(red_jobs, "transaction", stopping(lambda: bool(stored), committed=committed))
        with pytest.raises(Stopped):
            announced(world, context, passes)
    once = [("pulls", {"org_id": ORG})]
    assert blocked(world) is committed
    assert [(item.frame, item.data) for item in frames.items()] == (once if committed else [])
    announced(world, context, red_jobs.Passes())  # another hub
    assert blocked(world) is True
    assert [(item.frame, item.data) for item in frames.items()] == once


@pytest.mark.parametrize("committed", [True, False])
def test_a_verdict_is_told_at_least_once_when_the_commit_of_the_figure_gives_no_answer(
    world: World, context: Any, frames: Frames, monkeypatch: pytest.MonkeyPatch, *, committed: bool
) -> None:
    """One pass brings the verdict and the figure, and the connection breaks at the commit of the figure. Whether that
    one held and sent its frame is unknown, so the verdict has a frame of its own: a second one only makes the page read
    again. Nothing later sends one without need."""
    passes, block, stored = red_jobs.Passes(), store.block, list[UUID]()
    passes.run(context)
    world.push("a")
    world.check("a", types="failure")

    def storing(connection: Any, repo: UUID) -> UUID | None:
        stored.append(repo)
        return block(connection, repo)

    lost = stopping(lambda: bool(stored), committed=committed, error=psycopg.OperationalError)
    with monkeypatch.context() as breaking:
        breaking.setattr(store, "block", storing)
        breaking.setattr(red_jobs, "transaction", lost)
        announced(world, context, passes)
    assert (state(world), blocked(world), passes.owed) == ("red", committed, {world.repo})
    once = [("pulls", {"org_id": ORG})]
    assert [(item.frame, item.data) for item in frames.items()] == once * (2 if committed else 1)
    for _ in range(2):
        world.clock.advance(1)
        passes.run(context)  # the next pass, whatever woke it
        assert (blocked(world), passes.owed) == (True, set())
        assert [(item.frame, item.data) for item in frames.items()] == once * 2


def test_the_ci_blocks_a_repository_only_while_there_is_no_verdict(world: World, context: Any) -> None:
    passes = red_jobs.Passes()
    passes.run(context)
    world.push("a")
    world.running("a", "in_progress")  # more may come, so there is no verdict yet
    world.check("a", types="failure")
    announced(world, context, passes)
    assert (state(world), blocked(world)) == (None, True)
    world.writer.execute("UPDATE hub.core_branch SET light_state = 'green', light_since = now()")
    announced(world, context, passes)
    assert blocked(world) is False


@pytest.mark.parametrize("entries", [(CoreRepo("invented-org/core", None, ("main",)),), ()])
def test_a_branch_taken_off_the_list_blocks_no_longer(
    world: World, context: Any, frames: Frames, monkeypatch: pytest.MonkeyPatch, entries: tuple[CoreRepo, ...]
) -> None:
    """E-105: the synchronization announces the repository after its commit, and the pass it wakes frees it. Red on the
    old state: it stayed blocked until the sweep."""
    world.push("a")
    world.check("a", types="failure")
    passes = red_jobs.Passes()
    passes.run(context)
    assert blocked(world) is True
    told.TOLD.take()
    frames.clear()
    monkeypatch.setattr(core_repos, "load", lambda: entries)
    context.config.core_repos_org, context.config.core_repo_aliases = ORG, {}
    assert sync.sync_repos(context) is not None
    passes.run(context)  # at the same time: no sweep is due
    assert blocked(world) is False
    # one for the changed list, one for the end of the red phase
    assert [(item.frame, item.data) for item in frames.items()] == [("pulls", {"org_id": ORG})] * 2


def test_the_sweep_names_a_blocked_repository_that_nobody_announced(
    world: World, context: Any, caplog: pytest.LogCaptureFixture
) -> None:
    passes = red_jobs.Passes()
    passes.run(context)
    world.push("a")
    world.running("a", "in_progress")  # no verdict yet, so no branch is named either
    world.check("a", types="failure")  # nobody announces it
    world.clock.advance(60)
    passes.run(context)
    assert (state(world), blocked(world), missed(caplog)) == (None, True, [])  # its announcement may be on its way
    for _ in range(2):
        world.clock.advance(60)
        passes.run(context)
    assert missed(caplog) == [
        f"pulls.red_branches repo={world.repo} stored as blocked or free by the timer, no event announced it"
    ]


def test_a_held_branch_hides_no_figure_missed_because_of_another_one(
    world: World, context: Any, owner: psycopg.Connection[Any], caplog: pytest.LogCaptureFixture
) -> None:
    """`staging` was announced and is held while the CI of `develop` fails unannounced. Red on the old state: a held
    branch explained every wrong figure of its repository, and nothing was logged."""
    passes = red_jobs.Passes()
    passes.run(context)
    world.branch = "staging"
    world.push("b")
    world.check("b", types="success")
    with owner.transaction():
        owner.execute("SELECT 1 FROM hub.core_branch WHERE id = %s FOR UPDATE", (world.id(),))
        announced(world, context, passes, 61)  # sooner there is no verdict, and the pass asks for no lock
        assert passes.held == {world.id()}
        world.branch = "develop"
        world.push("a")
        world.running("a", "in_progress")  # no verdict, so no branch is named
        world.check("a", types="failure")  # nobody announces it
        world.clock.advance(60)
        passes.run(context)  # the sweep
        assert (state(world), blocked(world)) == (None, True)
    for _ in range(2):
        world.clock.advance(60)
        passes.run(context)
    (line,) = missed(caplog)
    assert f"repo={world.repo} stored as blocked or free" in line


def test_a_verdict_of_another_hub_on_a_branch_held_before_is_no_missed_event(
    world: World, context: Any, owner: psycopg.Connection[Any], caplog: pytest.LogCaptureFixture
) -> None:
    """Another hub held the announced branch, judged it green and ended before it wrote that the repository is free; the
    retry writes that. Red on the old state: only a branch that is held now explained it, so an event was missing."""
    passes = red_jobs.Passes()
    world.push("a")
    world.check("a", types="failure")
    passes.run(context)
    assert (state(world), blocked(world)) == ("red", True)
    world.push("b", "a")
    world.check("b", types="success")
    with owner.transaction():
        owner.execute("SELECT 1 FROM hub.core_branch WHERE id = %s FOR UPDATE", (world.id(),))
        announced(world, context, passes, 61)
    assert passes.held == {world.id()}
    with world.writer.transaction():
        store.step(world.writer, world.id(), world.clock())
    assert (state(world), blocked(world)) == ("green", True)
    world.clock.advance(1)
    passes.run(context)  # the retry; no sweep is due
    assert (blocked(world), passes.finds) == (False, {})
    for _ in range(2):
        world.clock.advance(60)
        passes.run(context)
    assert missed(caplog) == []


def test_a_branch_held_before_hides_no_missed_end_of_its_failed_ci(
    world: World, context: Any, owner: psycopg.Connection[Any], caplog: pytest.LogCaptureFixture
) -> None:
    """`develop` blocks by its CI alone and is held when its run ends; then a new attempt passes its check and nobody
    announces it. Red on the old state: the branch held before explained the figure, and nothing was logged."""
    passes = red_jobs.Passes()
    passes.run(context)
    world.push("a")
    world.running("a", "in_progress")  # no verdict yet
    world.check("a", types="failure")
    announced(world, context, passes)
    world.running("a", "completed")
    with owner.transaction():
        owner.execute("SELECT 1 FROM hub.core_branch WHERE id = %s FOR UPDATE", (world.id(),))
        announced(world, context, passes)
    assert (state(world), blocked(world), passes.held) == (None, True, {world.id()})
    assert passes.blocking == {world.repo: {world.id(): True}}
    world.clock.advance(1)
    world.running("a", "in_progress", attempt=2)
    world.check("a", types="success")  # nobody announces it
    passes.run(context)  # the retry; no sweep is due
    assert (state(world), blocked(world), set(passes.finds)) == (None, False, {world.repo})
    for _ in range(2):
        world.clock.advance(60)
        passes.run(context)
    (line,) = missed(caplog)
    assert f"repo={world.repo} stored as blocked or free" in line


def test_a_figure_that_could_not_be_written_is_still_a_missed_event(
    world: World, context: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Red on the old state: the next pass took the repository as one it owed, and nothing was logged."""

    def fails(_connection: Any, _repo: UUID) -> Any:
        raise RuntimeError("invented")

    passes = red_jobs.Passes()
    passes.run(context)
    world.push("a")
    world.running("a", "in_progress")
    world.check("a", types="failure")  # nobody announces it
    world.clock.advance(60)
    with monkeypatch.context() as failing:
        failing.setattr(store, "block", fails)
        passes.run(context)
    assert blocked(world) is False
    for _ in range(2):
        world.clock.advance(60)
        passes.run(context)
    assert (blocked(world), len(missed(caplog))) == (True, 1)


@pytest.mark.parametrize("late", [False, True])
def test_a_retry_between_two_sweeps_names_the_event_it_found_first(
    world: World, context: Any, owner: psycopg.Connection[Any], caplog: pytest.LogCaptureFixture, *, late: bool
) -> None:
    """`develop` was announced and is held, so its repository is taken again: that pass stores the red `staging` nobody
    announced, and no sweep finds it again. Red on the old state: nothing was logged. An announcement that was only
    `late` explains it."""
    passes = red_jobs.Passes()
    passes.run(context)
    world.push("a")
    world.check("a", types="failure")
    told.announce([world.repo])
    with owner.transaction():
        owner.execute("SELECT 1 FROM hub.core_branch WHERE id = %s FOR UPDATE", (world.id(),))
        passes.run(context)
    world.branch = "staging"
    world.push("b")
    world.check("b", types="failure")
    world.clock.advance(1)
    passes.run(context)  # the retry; no sweep is due
    assert (state(world), set(passes.finds)) == ("red", {world.id()})
    if late:
        announced(world, context, passes)
    for _ in range(2):
        world.clock.advance(60)
        passes.run(context)
    assert [f"branch={world.id()} head={sha('b')} " in line for line in missed(caplog)] == ([] if late else [True])


def test_an_announced_or_failed_figure_is_no_missed_event(
    world: World, context: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    passes, block = red_jobs.Passes(), store.block
    passes.run(context)
    world.push("a")
    world.running("a", "in_progress")
    world.check("a", types="failure")
    world.clock.advance(60)
    passes.run(context)  # the sweep comes between the commit and the announcement
    announced(world, context, passes)
    world.writer.execute("UPDATE hub.core_repo SET blocked = false")

    def fails(_connection: Any, _repo: UUID) -> Any:
        raise RuntimeError("invented")

    monkeypatch.setattr(store, "block", fails)
    announced(world, context, passes)
    monkeypatch.setattr(store, "block", block)
    for _ in range(3):
        world.clock.advance(60)
        passes.run(context)
    assert (blocked(world), missed(caplog)) == (True, [])


def test_a_verdict_goes_to_the_page_although_the_figure_cannot_be_read(
    world: World, context: Any, frames: Frames, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red on the old state: the verdict was committed and no page was told."""
    passes, unsettled = red_jobs.Passes(), store.unsettled
    passes.run(context)
    world.push("a")
    world.check("a", types="failure")

    def fails(_connection: Any, _repos: Any) -> Any:
        raise RuntimeError("invented")

    monkeypatch.setattr(store, "unsettled", fails)
    with pytest.raises(RuntimeError, match="invented"):
        announced(world, context, passes)
    assert (state(world), blocked(world)) == ("red", False)
    assert [(item.frame, item.data) for item in frames.items()] == [("pulls", {"org_id": ORG})]
    monkeypatch.setattr(store, "unsettled", unsettled)
    world.clock.advance(1)
    passes.run(context)  # the next pass, whatever woke it
    assert blocked(world) is True
    assert len(frames.items()) == 2


def test_a_lost_connection_to_the_mirror_process_brings_a_sweep_at_once(
    world: World, context: Any, woken: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    passes = red_jobs.Passes()
    passes.run(context)
    world.push("a")
    world.check("a", types="failure")  # announced on a connection that was lost
    world.clock.advance(1)
    told.again()
    assert woken == [red_jobs.JOB.name]
    assert passes.run(context) == 1
    assert state(world) == "red"
    for _ in range(2):
        world.clock.advance(60)
        passes.run(context)
    assert missed(caplog) == []


def test_a_lost_connection_names_nothing_the_sweep_before_found(
    world: World, context: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """Red on the old state: a find of the last seconds of the connection was logged as a missed event."""
    passes = red_jobs.Passes()
    passes.run(context)
    world.push("a")
    world.check("a", types="failure")  # its announcement is lost with the connection
    world.clock.advance(60)
    passes.run(context)
    assert set(passes.finds) == {world.id()}
    told.again()
    world.clock.advance(11)  # longer than an announcement may take
    passes.run(context)
    for _ in range(2):
        world.clock.advance(60)
        passes.run(context)
    assert (state(world), missed(caplog)) == ("red", [])


@pytest.mark.parametrize("read", ["close_unlisted", "standings", "unsettled"])
@pytest.mark.parametrize("lost", [False, True])
def test_a_sweep_that_fails_forgets_no_announced_repository(
    world: World,
    context: Any,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    read: str,
    lost: bool,
) -> None:
    """Red on the old state: `blocked` waited for the next sweep, which logged it as a missed event. The same holds for
    a sweep after a lost connection, to which nothing was announced."""

    def fails(*_args: Any) -> Any:
        raise RuntimeError("invented")

    passes = red_jobs.Passes()
    passes.run(context)
    world.push("a")
    world.running("a", "in_progress")  # no verdict yet: only the figure changes
    world.check("a", types="failure")
    told.TOLD.take()
    if lost:
        told.again()
    else:
        told.announce([world.repo])
    world.clock.advance(60)
    with monkeypatch.context() as failing:
        failing.setattr(store, read, fails)
        with pytest.raises(RuntimeError, match="invented"):
            passes.run(context)
    assert blocked(world) is False
    world.clock.advance(1)
    passes.run(context)  # the next pass, whatever woke it
    assert (blocked(world), passes.owed) == (True, set())
    for _ in range(2):
        world.clock.advance(60)
        passes.run(context)
    assert missed(caplog) == []


def test_a_pass_without_a_change_waits_for_no_repository_either(
    world: World, context: Any, owner: psycopg.Connection[Any]
) -> None:
    world.push("a")
    world.check("a", types="failure")
    passes = red_jobs.Passes()
    passes.run(context)
    query = "SELECT ctid::text, xmin::text FROM hub.core_repo"
    before = world.rows(query)
    with owner.transaction():
        owner.execute("LOCK TABLE hub.core_repo IN SHARE ROW EXCLUSIVE MODE")
        announced(world, context, passes)
    assert (blocked(world), world.rows(query)) == (True, before)


def test_a_held_repository_is_stored_once_its_lock_is_gone(
    world: World,
    context: Any,
    frames: Frames,
    owner: psycopg.Connection[Any],
    *,
    timed: list[float],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Red on the old state: the pass waited for the lock, and no page was told of the committed verdict before."""
    passes = red_jobs.Passes()
    passes.run(context)
    world.push("a")
    world.check("a", types="failure")
    with ThreadPoolExecutor(max_workers=1) as threads, owner.transaction():
        owner.execute("SELECT 1 FROM hub.core_repo WHERE id = %s FOR NO KEY UPDATE", (world.repo,))
        threads.submit(announced, world, context, passes).result(20)
        assert (state(world), blocked(world), len(frames.items())) == ("red", False, 1)
    assert (timed, passes.owed) == ([1 + told.MARGIN], {world.repo})
    world.clock.advance(1)
    passes.run(context)  # the reminder; no sweep is due
    assert (blocked(world), passes.owed, passes.busy, len(frames.items())) == (True, set(), {}, 2)
    for _ in range(2):
        world.clock.advance(60)
        passes.run(context)
    assert missed(caplog) == []


def test_two_hubs_leave_no_repository_blocked_by_a_branch_that_is_green(
    world: World, context: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One hub has written `blocked` for the red branch and not committed it, when another one judges the branch green
    and still reads the value of before. Red on the old state: it stayed blocked until a sweep."""
    here, there, block = red_jobs.Passes(), red_jobs.Passes(), store.block
    here.run(context)
    there.run(context)
    world.push("a")
    world.check("a", types="failure")
    beside: list[tuple[str | None, bool]] = []

    def slow(connection: Any, repo: UUID) -> UUID | None:
        org = block(connection, repo)
        if not beside:
            beside.append(("", False))
            world.push("b", "a")
            world.check("b", types="success")
            announced(world, context, there, 61)
            beside[0] = (state(world), blocked(world))
        return org

    monkeypatch.setattr(store, "block", slow)
    announced(world, context, here)
    assert beside == [("green", False)]  # the other hub had nothing to write
    assert (state(world), blocked(world), here.owed, here.busy) == ("green", False, set(), {})


def test_a_figure_that_differs_again_after_each_commit_is_left_to_the_next_try(
    world: World, context: Any, monkeypatch: pytest.MonkeyPatch, timed: list[float]
) -> None:
    passes = red_jobs.Passes()
    passes.run(context)
    world.push("a")
    world.check("a", types="failure")
    asked: list[Any] = []

    def differs(_connection: Any, repos: Any) -> list[UUID]:
        asked.append(repos)
        world.writer.execute("UPDATE hub.core_repo SET blocked = false")
        return [world.repo]

    with monkeypatch.context() as never:
        never.setattr(store, "unsettled", differs)
        announced(world, context, passes)
    assert asked == [[world.repo]] * (1 + red_jobs.LOOKS)
    assert (timed, passes.owed) == ([1 + told.MARGIN], {world.repo})
    world.clock.advance(1)
    passes.run(context)
    assert (blocked(world), passes.owed, passes.busy) == (True, set(), {})


def test_a_repository_that_cannot_be_written_ends_no_pass(
    world: World, context: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def fails(_connection: Any, _repo: UUID) -> Any:
        raise RuntimeError("invented")

    world.push("a")
    world.check("a", types="failure")
    passes, block = red_jobs.Passes(), store.block
    monkeypatch.setattr(store, "block", fails)
    assert passes.run(context) == 1
    assert f"repo={world.repo} not stored as blocked or free" in caplog.text
    assert (state(world), blocked(world)) == ("red", False)
    monkeypatch.setattr(store, "block", block)
    announced(world, context, passes)
    assert blocked(world) is True


def test_the_job_belongs_to_the_pulls_area(world: World, context: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    assert red_jobs.JOB in jobs.JOBS
    assert (red_jobs.JOB.name, red_jobs.JOB.wakeable) == ("pulls.red_branches", True)
    monkeypatch.setattr(red_jobs, "PASSES", red_jobs.Passes())
    world.push("a")
    assert red_jobs.run_job(context) == 1
    assert world.rows("SELECT head_sha, kinds FROM hub.core_branch_head") == [(sha("a"), None)]
