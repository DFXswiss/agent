"""The job `pulls.red_branches` (ADR-4679): an announced repository is judged at once, the sweep judges every branch, a
branch that fails holds up no other, and a branch the hub no longer follows loses its state."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.pulls import handoff, jobs, sync
from agent_hub.pulls.core_repos import CoreRepo
from agent_hub.pulls.queue import DirtyQueue
from agent_hub.pulls.redbranch import jobs as red_jobs
from agent_hub.pulls.redbranch import store, told
from agent_hub.stream.publish import MemoryPublisher, set_publisher
from tests.platform.hub.pulls.redbranch.support import World, sha
from tests.platform.hub.pulls.test_core_handoff import ORG


@pytest.fixture(autouse=True)
def woken(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The jobs woken, with an empty set of announced repositories."""
    found: list[str] = []
    monkeypatch.setattr(told, "wake", found.append)
    monkeypatch.setattr(told, "TOLD", told.Told())
    return found


@pytest.fixture
def frames() -> Iterator[MemoryPublisher]:
    found = MemoryPublisher()
    previous = set_publisher(found)
    try:
        yield found
    finally:
        set_publisher(previous)


@pytest.fixture
def context(world: World, pool: Any) -> Any:
    return SimpleNamespace(pool=pool, clock=world.clock)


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


def test_a_push_and_a_result_of_a_listed_branch_name_its_repository(world: World, monkeypatch: Any) -> None:
    named: list[tuple[UUID, ...]] = []
    real = handoff.Reads.__init__

    def kept(self: Any, reads: Any = (), frames: Any = None, unread: Any = (), branches: Any = ()) -> None:
        named.append(tuple(branches))
        real(self, reads, frames, unread, branches)

    monkeypatch.setattr(handoff.Reads, "__init__", kept)
    world.push("a")
    world.check("a", types="failure")
    world.check("a", types="failure")  # the same rollup: nothing of the branch changed
    world.check("b", types="failure")  # a commit of no branch
    assert named == [(world.repo,), (world.repo,), (), ()]


def test_the_sweep_judges_every_branch_and_a_wake_only_the_announced_ones(
    world: World, context: Any, frames: MemoryPublisher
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


def test_a_branch_the_hub_no_longer_follows_loses_its_state(
    world: World, context: Any, frames: MemoryPublisher
) -> None:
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


def test_the_job_belongs_to_the_pulls_area(world: World, context: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    assert red_jobs.JOB in jobs.JOBS
    assert (red_jobs.JOB.name, red_jobs.JOB.wakeable) == ("pulls.red_branches", True)
    monkeypatch.setattr(red_jobs, "PASSES", red_jobs.Passes())
    world.push("a")
    assert red_jobs.run_job(context) == 1
    assert world.rows("SELECT head_sha, kinds FROM hub.core_branch_head") == [(sha("a"), None)]
