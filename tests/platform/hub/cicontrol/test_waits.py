"""The checks of a task that wait for a device, as its CI tab reads them (contracts/changes/CI-WAITS.md): why, with the
reason of each device, and the live frame `ci_waits` of every step that changes the list (KONZEPT E-105)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest

from agent_hub.cicontrol import STATUSES_JOB, jobs, statuses, waits
from agent_hub.ciplace import jobs as rounds
from agent_hub.ciplace import store as places
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.pulls.told import JOB as READY_JOB
from agent_hub.stream import publish
from tests.platform.hub.capacity.test_moves import ROOM
from tests.platform.hub.cicontrol.support import BACKEND, NUMBER, Scene, github, scene
from tests.platform.hub.cicontrol.test_controller import FULL, in_line, too_large
from tests.platform.hub.merging.support import HEAD
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import frames

__all__ = ["github", "scene"]


@pytest.fixture
def published() -> Iterator[publish.MemoryPublisher]:
    recorder = publish.MemoryPublisher()
    previous = publish.set_publisher(recorder)
    yield recorder
    publish.set_publisher(previous)


def read(scene: Scene, **asked: str) -> dict[str, Any]:
    """What a reader of the workgroup gets; the client holds the answer against its contract."""
    response = scene.checkpoints.scene.reader.browser.get(f"/v1/tasks/{scene.task}/ci-runs", params=asked)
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
    assert (answer["runs"], answer["waiting_next_before"]) == ([], None)
    [(run,)] = scene.desk.rows("SELECT id::text FROM hub.ci_head")
    of_run = {"run": run, "repo": BACKEND, "number": NUMBER, "head_sha": HEAD, "cpus": 1, "asked_at": asked}
    unknown = {**of_run, "why": None, "since": None, "devices": []}
    ahead, behind = in_line(scene)  # both came in the same pass, so their IDs alone order them
    assert {ahead, behind} == {"checks", "format"}
    assert answer["waiting"] == [{**unknown, "check": ahead}, {**unknown, "check": behind}]

    scene.hub.clock.advance(61)  # the other device has not reported since
    judged = format_time(scene.hub.clock())
    assert round_with(scene, FULL) == 0
    reasons = sorted(((first, "memory"), (other, places.OFFLINE)))
    devices = [{"device_id": device, "reason": reason} for device, reason in reasons]
    assert read(scene)["waiting"] == [
        {**of_run, "check": ahead, "why": "room", "since": judged, "devices": devices},
        {**of_run, "check": behind, "why": "queue", "since": judged, "devices": []},
    ]
    assert round_with(scene, ROOM) == 2
    assert read(scene)["waiting"] == []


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
    scene.bases()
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


def test_a_pass_that_fails_later_has_told_what_it_ended(
    scene: Scene, published: publish.MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The end of the head is committed when the pass fails, and no later pass finds it again."""
    scene.review()
    jobs.plan(scene.context)
    published.clear()
    scene.set(head_sha="d" * 40)
    real = jobs.Pass._standing
    reads: list[jobs.Pass] = []
    woken: list[tuple[str, float]] = []

    def standing(found: jobs.Pass) -> Any:
        reads.append(found)
        if len(reads) == 2:  # right after the heads that are over
            raise RuntimeError("invented")
        return real(found)

    monkeypatch.setattr(jobs.Pass, "_standing", standing)
    monkeypatch.setattr(jobs, "wake", lambda name, after=0.0: woken.append((name, after)))
    with pytest.raises(RuntimeError, match="invented"):
        jobs.plan(scene.context)
    assert scene.desk.rows("SELECT state FROM hub.ci_head") == [("ended",)]
    told = {"org_id": str(scene.desk.org), "wg_id": str(scene.desk.wg), "task_id": scene.task}
    assert frames(published, waits.FRAME) == [told]
    assert woken == [(STATUSES_JOB, 0.0), (READY_JOB, 0.0), (STATUSES_JOB, statuses.ROOM_AFTER.total_seconds())]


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
    assert len(read(scene)["waiting"]) == 2


def test_a_device_lost_before_its_claim_is_named_like_one_that_refused(scene: Scene) -> None:
    """The first device was offline too long for the check it was given and refused nothing; it is back when the next
    one refuses. The hub keeps both as devices that did not take a VM, so `refused` says no more than that."""
    first, other = scene.checkpoints.outbox.device, scene.desk.scene.other_device
    scene.review()
    jobs.plan(scene.context)
    scene.hub.clock.advance(61)  # the other device has not reported since
    assert round_with(scene, ROOM) == 2
    scene.desk.execute(
        "UPDATE hub.device SET features = array_append(features, 'ci.hub_check') WHERE id = %s", other.id
    )
    scene.desk.offline(first)
    scene.hub.clock.advance(int(places.PLACED_LOST.total_seconds()) + 1)
    scene.desk.online(other, ROOM)
    assert rounds.run(scene.context) == 2
    placed = scene.desk.rows("SELECT id::text, target_id::text, refused::text[] FROM hub.ci_placement")
    assert [row[1:] for row in placed] == [(other.id, [first.id])] * 2
    for ident, *_ in placed:
        with transaction(scene.hub.pool) as connection:
            places.report(connection, UUID(other.id), {"id": ident, "state": "refused"}, scene.hub.clock())
    scene.desk.online(first, ROOM)
    assert rounds.run(scene.context) == 0
    [ahead, _behind] = read(scene)["waiting"]
    assert ahead["why"] == "room"
    assert ahead["devices"] == [{"device_id": ident, "reason": "refused"} for ident in sorted((first.id, other.id))]


def test_a_device_that_refused_the_vm_of_a_session_is_named_so_until_it_reports(scene: Scene) -> None:
    """It refused no check: its report is older than its refusal of the session's VM, so no check goes there either."""
    first, other = scene.checkpoints.outbox.device, scene.desk.scene.other_device
    scene.hub.clock.advance(61)  # the other device has not reported since
    scene.desk.online(first, ROOM)
    _task, session = scene.desk.started()
    scene.hub.clock.advance(1)
    scene.desk.transition(session, "failed", "capacity_exhausted", device=first)
    scene.review()
    jobs.plan(scene.context)
    assert rounds.run(scene.context) == 0
    assert scene.desk.rows("SELECT DISTINCT cardinality(refused) FROM hub.ci_placement") == [(0,)]
    reasons = sorted(((first.id, "refused"), (other.id, places.OFFLINE)))
    ahead = read(scene)["waiting"][0]
    assert ahead["devices"] == [{"device_id": device, "reason": reason} for device, reason in reasons]
    scene.hub.clock.advance(1)
    assert round_with(scene, ROOM) == 2


def test_a_frame_that_cannot_be_sent_fails_no_pass(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: object, **_named: object) -> None:
        raise RuntimeError("no stream")

    monkeypatch.setattr(waits, "publish", broken)
    scene.review()
    assert jobs.plan(scene.context) > 0
    assert len(read(scene)["waiting"]) == 2


def test_the_answer_gives_the_queue_page_by_page(scene: Scene) -> None:
    scene.review()
    jobs.plan(scene.context)
    too_large(scene, waits.WAITING_PAGE)
    first = read(scene)
    assert [item["cpus"] for item in first["waiting"]] == [64] * waits.WAITING_PAGE  # they stand before the two others
    behind = first["waiting_next_before"]
    second = read(scene, waiting_before=behind)
    assert [item["check"] for item in second["waiting"]] == in_line(scene)[waits.WAITING_PAGE :]
    assert len(second["waiting"]) == 2
    assert second["waiting_next_before"] is None
    # the check a page ended with waits no longer: the next page still goes on behind its place
    scene.desk.execute("UPDATE hub.ci_placement SET waits = NULL, state = 'gone' WHERE id = %s", behind)
    assert read(scene, waiting_before=behind) == second


def test_the_answer_gives_the_checks_of_one_run_alone(scene: Scene) -> None:
    scene.review()
    jobs.plan(scene.context)
    whole = read(scene)
    [run] = {item["run"] for item in whole["waiting"]}
    assert read(scene, waiting_run=run) == whole
    too_large(scene, waits.WAITING_PAGE)
    first = read(scene, waiting_run=run)
    assert first == read(scene)
    assert read(scene, waiting_run=run, waiting_before=first["waiting_next_before"])["waiting"] == whole["waiting"]
    none = read(scene, waiting_run=new_id())
    assert (none["waiting"], none["waiting_next_before"]) == ([], None)
