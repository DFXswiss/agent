"""The checks of a task that wait for a device, as its CI tab reads them (contracts/changes/CI-WAITS.md): why, with the
reason of each device, and the live frame `ci_waits` of every step that changes the list (KONZEPT E-105)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from agent_hub.cicontrol import jobs, waits
from agent_hub.ciplace import jobs as rounds
from agent_hub.ciplace import store as places
from agent_hub.crypto.encoding import format_time
from agent_hub.stream import publish
from tests.platform.hub.capacity.test_moves import ROOM
from tests.platform.hub.cicontrol.support import BACKEND, NUMBER, Scene, github, scene
from tests.platform.hub.cicontrol.test_controller import FULL, too_large
from tests.platform.hub.merging.support import HEAD
from tests.platform.hub.tasks.support import frames

__all__ = ["github", "scene"]


@pytest.fixture
def published() -> Iterator[publish.MemoryPublisher]:
    recorder = publish.MemoryPublisher()
    previous = publish.set_publisher(recorder)
    yield recorder
    publish.set_publisher(previous)


def read(scene: Scene) -> dict[str, Any]:
    """What a reader of the workgroup gets; the client holds the answer against its contract."""
    response = scene.checkpoints.scene.reader.browser.get(f"/v1/tasks/{scene.task}/ci-runs")
    assert response.status_code == 200, response.text
    return dict(response.json())


def round_with(scene: Scene, capacity: dict[str, Any]) -> int:
    """The next round of the placements, the scene's device with this room."""
    scene.desk.online(scene.checkpoints.outbox.device, capacity)
    return rounds.run(scene.context)


def test_a_reader_sees_for_each_device_why_a_check_waits(scene: Scene) -> None:
    """A check that waits has no event yet, so its run stands in no list of runs: this is the only place for it."""
    first, other = scene.checkpoints.outbox.device.id, scene.desk.scene.other_device.id
    jobs.plan(scene.context)
    assert read(scene)["waiting"] == []  # held until its Review 1: it waits for no device
    scene.review()
    jobs.plan(scene.context)
    asked = format_time(scene.hub.clock())
    answer = read(scene)
    assert (answer["runs"], answer["waiting_total"]) == ([], 2)
    [(run,)] = scene.desk.rows("SELECT id::text FROM hub.ci_head")
    of_run = {"run": run, "repo": BACKEND, "number": NUMBER, "head_sha": HEAD, "cpus": 1, "asked_at": asked}
    unknown = {**of_run, "why": None, "since": None, "devices": []}
    assert answer["waiting"] == [{**unknown, "check": "checks"}, {**unknown, "check": "format"}]

    scene.hub.clock.advance(61)
    judged = format_time(scene.hub.clock())
    assert round_with(scene, FULL) == 0
    reasons = sorted(((first, "memory"), (other, places.NO_FEATURE)))
    devices = [{"device_id": device, "reason": reason} for device, reason in reasons]
    assert read(scene)["waiting"] == [
        {**of_run, "check": "checks", "why": "room", "since": judged, "devices": devices},
        {**of_run, "check": "format", "why": "queue", "since": judged, "devices": []},
    ]
    assert round_with(scene, ROOM) == 2
    answer = read(scene)
    assert (answer["waiting"], answer["waiting_total"]) == ([], 0)


def test_every_step_that_changes_the_list_tells_the_open_pages_at_once(
    scene: Scene, published: publish.MemoryPublisher
) -> None:
    told = {"org_id": str(scene.desk.org), "wg_id": str(scene.desk.wg), "task_id": scene.task}

    def new_frames() -> list[Any]:
        found = frames(published, waits.FRAME)
        assert {str(item.wg_id) for item in published.items() if item.frame == waits.FRAME} <= {told["wg_id"]}
        published.clear()
        return found

    jobs.plan(scene.context)
    assert new_frames() == []  # held until its Review 1
    scene.review()
    jobs.plan(scene.context)
    assert new_frames() == [told]  # its checks came into the queue
    scene.hub.clock.advance(61)
    round_with(scene, FULL)
    assert new_frames() == [told] * 2  # the first has a reason, then the one behind it
    round_with(scene, FULL)
    assert new_frames() == []  # and keep it
    round_with(scene, ROOM)
    assert new_frames() == [told] * 2  # each has a device
    jobs.links(scene.context)
    [order, _other] = scene.orders()
    published.clear()
    scene.report(order, "running")
    assert new_frames() == []
    scene.report(order, "refused")
    assert new_frames() == [told]  # its device gave it back
    scene.set(head_sha="d" * 40)
    jobs.plan(scene.context)
    assert new_frames() == [told]  # the head is over
    assert read(scene)["waiting"] == []


def test_a_lost_device_gives_its_check_back_to_the_list(scene: Scene, published: publish.MemoryPublisher) -> None:
    scene.review()
    jobs.plan(scene.context)
    scene.hub.clock.advance(61)
    assert round_with(scene, ROOM) == 2
    assert read(scene)["waiting"] == []
    scene.desk.offline(scene.checkpoints.outbox.device)
    scene.hub.clock.advance(int(places.PLACED_LOST.total_seconds()) + 1)
    published.clear()
    rounds.run(scene.context)
    assert len(frames(published, waits.FRAME)) == 2  # one for each step that took a check back
    assert read(scene)["waiting_total"] == 2


def test_a_frame_that_cannot_be_sent_fails_no_pass(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: object, **_named: object) -> None:
        raise RuntimeError("no stream")

    monkeypatch.setattr(waits, "publish", broken)
    scene.review()
    assert jobs.plan(scene.context) > 0
    assert read(scene)["waiting_total"] == 2


def test_the_answer_names_the_first_of_the_queue_and_says_how_many_wait(scene: Scene) -> None:
    scene.review()
    jobs.plan(scene.context)
    too_large(scene, waits.WAITING_MAX)
    answer = read(scene)
    assert (len(answer["waiting"]), answer["waiting_total"]) == (waits.WAITING_MAX, waits.WAITING_MAX + 2)
    assert {item["cpus"] for item in answer["waiting"]} == {64}  # they stand before the two others
