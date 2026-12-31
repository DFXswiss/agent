"""A measuring run that stands still (`agent_hub.measuring.standstill`, ADR-2852): the hub notices it from its own rows,
keeps since when and why, tells one person once, and ends it when the run moves again or ends.

The scene of `test_place`: two devices with room that host measuring VMs, and the organization's task."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.ciplace import store as ciplace
from agent_hub.db.pool import transaction
from agent_hub.measuring import jobs as measuring_jobs
from agent_hub.measuring import read, rules, standstill, store
from agent_hub.scheduler import load
from agent_hub.stream import publish
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.measuring.test_place import (
    UNIT,
    bound,
    end,
    host,
    later,
    line,
    online,
    placed,
    run_of,
    scene,
    start,
    vm,
    vms,
    written,
)

__all__ = ["scene"]
SECOND = "invented-org/second"
MINUTE = timedelta(minutes=1)
TURN = timedelta(minutes=90)
"""As long as a test VM lives at most."""


@pytest.fixture
def frames() -> Iterator[publish.MemoryPublisher]:
    recorder = publish.MemoryPublisher()
    previous = publish.set_publisher(recorder)
    yield recorder
    publish.set_publisher(previous)


def watch(scene: Moves) -> int:
    """One pass of the job `measuring.standstill`."""
    return standstill.watch(scene.context)


def standing(scene: Moves) -> dict[UUID, tuple[datetime, datetime, str]]:
    """What the hub keeps of the runs that stand still."""
    kept = "SELECT id, stands_since, stands_at, stands_why FROM hub.measuring_run WHERE stands_at IS NOT NULL"
    return {row[0]: (row[1], row[2], row[3]) for row in scene.desk.rows(kept)}


def audited(scene: Moves) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in scene.desk.rows(
            "SELECT actor_kind, action, target_id, detail FROM hub.audit"
            " WHERE action IN ('measuring_run.standstill', 'measuring_run.standstill_over') ORDER BY seq"
        )
    ]


def notices(scene: Moves) -> list[tuple[Any, ...]]:
    kept = "SELECT recipient_id, org_id::text, wg_id::text, task_id, ref FROM hub.notification"
    return [tuple(row) for row in scene.desk.rows(kept + " WHERE kind = 'measuring.standstill' ORDER BY ref")]


def task_of(scene: Moves) -> tuple[UUID, UUID]:
    """The task of the organization's runs and its owner."""
    [found] = scene.desk.rows("SELECT t.id, t.owner_id FROM hub.task t JOIN hub.measuring_setting m ON m.task_id = t.id")
    return found[0], found[1]


def shown(scene: Moves) -> list[dict[str, Any] | None]:
    """What the page and the tool read of each run, the newest first."""
    with transaction(scene.context.pool) as connection:
        found, _next = read.runs(connection, UUID(scene.desk.org), None)
    return [run["stands"] for run in found]


def test_the_job_looks_every_minute_and_long_before_the_last_limits() -> None:
    [job] = [job for job in measuring_jobs.JOBS if job.name == "measuring.standstill"]
    assert (job.interval_seconds, job.run) == (60.0, standstill.watch)
    # longer than any VM may be waited for, so while one of the organization runs no run stands still
    assert rules.SILENT < rules.STANDS < rules.NO_ROOM < rules.MEASURED_WITHIN


def test_two_runs_whose_vms_all_wait_since_the_night_are_told_once(scene: Moves, frames: publish.MemoryPublisher) -> None:
    """The night to 2026-12-31: both runs measure since 02:00, every VM waits and none ever started."""
    begun = scene.now()
    runs = {run_of(scene, *vms(5, 2)), run_of(scene, *vms(3, 4), name=SECOND)}
    later(scene, rules.STANDS - MINUTE)
    online(scene)
    assert (watch(scene), standing(scene), shown(scene)) == (0, {}, [None, None])
    later(scene, MINUTE)
    online(scene)
    noticed = scene.now()
    assert watch(scene) == 2
    assert standing(scene) == dict.fromkeys(runs, (begun, noticed, standstill.NOT_PLACED))
    task, owner = task_of(scene)
    told = [(owner, scene.desk.org, scene.desk.wg, task, ref) for ref in sorted(map(str, runs))]
    assert notices(scene) == told
    sent = [item for item in frames.items() if item.frame == "notification"]
    assert [(item.audience.id, item.data["kind"]) for item in sent] == [(owner, "measuring.standstill")] * 2
    assert {item.data["detail"]["run"] for item in sent} == set(map(str, runs))
    assert [item.data["target"] for item in sent] == [{"kind": "measuring", "org": scene.desk.org}] * 2
    detail = {"reason": standstill.NOT_PLACED, "told": True}
    steps = audited(scene)
    assert {step[2] for step in steps} == set(map(str, runs))
    assert [(step[0], step[1], step[3]) for step in steps] == [("hub", "measuring_run.standstill", detail)] * 2
    # hours later nothing new is written, although no device is online any more
    later(scene, timedelta(hours=5))
    assert watch(scene) == 0
    assert standing(scene) == dict.fromkeys(runs, (begun, noticed, standstill.NOT_PLACED))
    assert (notices(scene), audited(scene)) == (told, steps)


def test_a_long_run_and_one_that_waits_for_its_turn_are_healthy(scene: Moves) -> None:
    """One VM of the organization runs at a time: the first run takes 13.5 hours, and the second gets none all along."""
    bound(scene, total_vms=1)
    run_of(scene, *vms(9, 2, seconds=300))
    waits = run_of(scene, *vms(2, 2), name=SECOND)
    for _turn in range(9):
        online(scene)
        assert placed(scene) == 1
        device, job = host(scene)
        assert start(scene, device, job) is not None
        later(scene, TURN)
        assert watch(scene) == 0
        assert end(scene, device, job)
    assert watch(scene) == 0
    assert scene.desk.rows("SELECT sum(attempts)::integer FROM hub.measuring_job WHERE run_id = %s", waits) == [(0,)]
    assert (standing(scene), notices(scene), audited(scene)) == ({}, [], [])


def test_a_lost_vm_was_a_turn(scene: Moves) -> None:
    """Its start moved every run of the organization, its loss the run it belongs to."""
    bound(scene, total_vms=1)
    run_of(scene, vm(2, UNIT))
    run_of(scene, vm(2, UNIT), name=SECOND)
    later(scene, rules.STANDS - MINUTE)
    online(scene)
    assert placed(scene) == 1
    device, job = host(scene)
    assert start(scene, device, job) is not None
    later(scene, MINUTE)
    assert end(scene, device, job, "lost", reason="vm_lost")
    later(scene, rules.STANDS - 2 * MINUTE)
    assert watch(scene) == 0
    later(scene, MINUTE)
    assert watch(scene) == 1
    later(scene, MINUTE)
    assert watch(scene) == 1
    assert len(standing(scene)) == 2


def test_a_run_that_moves_again_stands_no_more_and_can_stand_again(scene: Moves) -> None:
    run = run_of(scene, *vms(2, 4))
    bound(scene, total_vms=1)
    later(scene, rules.STANDS)
    online(scene)
    assert watch(scene) == 1
    first = standing(scene)[run]
    assert placed(scene) == 1
    assert watch(scene) == 0  # a placement alone moves nothing: the device may never start it
    device, job = host(scene)
    assert start(scene, device, job) is not None
    moved = scene.now()
    assert watch(scene) == 1
    assert (standing(scene), shown(scene)) == ({}, [None])
    assert watch(scene) == 0
    [(kept,)] = scene.desk.rows(
        "SELECT old_values->>'stands_why' FROM hub.row_history WHERE table_name = 'measuring_run'"
        " AND old_values->>'stands_at' IS NOT NULL"
    )
    assert kept == first[2]  # the standstill that is over
    later(scene, rules.STANDS)
    online(scene)
    assert watch(scene) == 1
    assert standing(scene)[run] == (moved, scene.now(), standstill.NOT_PLACED)
    assert len(notices(scene)) == 2  # one per standstill
    assert [(step[1], step[3].get("ended")) for step in audited(scene)] == [
        ("measuring_run.standstill", None),
        ("measuring_run.standstill_over", False),
        ("measuring_run.standstill", None),
    ]


def test_the_end_of_the_run_ends_its_standstill(scene: Moves) -> None:
    begun = scene.now()
    run = run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    assert watch(scene) == 1
    [stands] = shown(scene)
    assert stands is not None
    assert datetime.fromisoformat(stands["since"]) == begun
    assert datetime.fromisoformat(stands["at"]) == scene.now()
    assert stands["reason"] == standstill.NOT_PLACED
    person = UUID(str(scene.desk.scene.writer.id))
    written(scene, lambda connection: store.stop(connection, run, person, scene.now(), org_id=UUID(scene.desk.org)))
    assert shown(scene) == [None]  # at once, before the next pass
    assert watch(scene) == 1
    assert standing(scene) == {}
    assert audited(scene)[-1] == ("hub", "measuring_run.standstill_over", str(run), {"ended": True})
    assert watch(scene) == 0


def test_a_run_another_transaction_holds_is_left_to_the_next_pass(scene: Moves) -> None:
    run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    with scene.context.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.measuring_run FOR UPDATE")
        assert watch(scene) == 0
    assert watch(scene) == 1


def test_a_run_that_writes_its_pull_request_waits_for_no_turn(scene: Moves) -> None:
    """The VMs of other runs say nothing about it."""
    run = run_of(scene, vm(4, UNIT))
    online(scene)
    assert placed(scene) == 1
    device, job = host(scene)
    assert start(scene, device, job) is not None
    assert end(scene, device, job, rows=[line(UNIT)])
    assert placed(scene) == 1
    device, job = host(scene)
    assert start(scene, device, job) is not None
    assert end(scene, device, job)
    ended = scene.now()
    assert placed(scene) == 0
    run_of(scene, vm(4, UNIT), name=SECOND)
    later(scene, rules.STANDS - MINUTE)
    online(scene)
    assert placed(scene) == 1
    device, job = host(scene)
    assert start(scene, device, job) is not None
    assert watch(scene) == 0
    later(scene, MINUTE)
    assert watch(scene) == 1
    assert standing(scene) == {run: (ended, scene.now(), "not_published")}


def _no_setting(scene: Moves) -> None:
    scene.desk.execute("UPDATE hub.measuring_setting SET org_id = gen_random_uuid()")  # another organization's


def _no_session(scene: Moves) -> None:
    task, _owner = task_of(scene)
    scene.desk.execute("UPDATE hub.session SET task_id = gen_random_uuid() WHERE task_id = %s", task)


def _no_plan(scene: Moves) -> None:
    scene.desk.execute("UPDATE hub.measuring_run SET state = 'listing'")


def _offline(scene: Moves) -> None:
    scene.desk.offline(scene.short)
    scene.desk.offline(scene.room)


def _not_hosting(scene: Moves) -> None:
    scene.desk.execute("UPDATE hub.device SET features = '{}'")


def _checks(scene: Moves) -> None:
    """A check waits at the CI controller of each device."""
    scene.desk.execute("UPDATE hub.device SET features = features || %s::text[]", [ciplace.FEATURE])
    kept = "INSERT INTO hub.ci_wait (source_id, wg_id, cpus, asked_at) VALUES (%s, %s, 16, %s)"
    for device in (scene.short, scene.room):
        scene.desk.execute(kept, device.id, scene.desk.wg, scene.now())


def _given_back(scene: Moves) -> None:
    assert placed(scene) == 1
    device, job = host(scene)
    assert end(scene, device, job, "refused", reason="no_capacity")


@pytest.mark.parametrize(
    ("cause", "reason", "told"),
    [
        (_no_setting, "no_task", False),
        (_no_session, "no_task", True),
        (_no_plan, "not_planned", True),
        (_offline, "no_device", True),
        (_not_hosting, "no_device", True),
        (_checks, "checks_first", True),
        (_given_back, "not_started", True),
    ],
)
def test_the_hub_says_why_as_far_as_it_knows(
    scene: Moves, cause: Callable[[Moves], None], reason: str, told: bool
) -> None:
    run = run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    online(scene)
    cause(scene)
    assert watch(scene) == 1
    assert standing(scene)[run][2] == reason
    assert audited(scene) == [("hub", "measuring_run.standstill", str(run), {"reason": reason, "told": told})]
    assert len(notices(scene)) == int(told)


def test_an_error_of_the_search_for_the_reason_takes_no_notice_away(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)

    def broken(connection: store.Connection, *_given: Any, **_by: Any) -> Any:
        return connection.execute("SELECT no_column FROM hub.device")

    monkeypatch.setattr(load, "candidates", broken)
    assert watch(scene) == 1
    assert standing(scene)[run][2] == standstill.UNKNOWN
    assert len(notices(scene)) == 1


def test_the_assignee_is_told_instead_of_the_owner(scene: Moves) -> None:
    run = run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    task, _owner = task_of(scene)
    reader = UUID(str(scene.desk.scene.reader.id))
    scene.desk.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", reader, task)
    assert watch(scene) == 1
    assert notices(scene) == [(reader, scene.desk.org, scene.desk.wg, task, str(run))]


def test_a_person_who_does_not_read_the_workgroup_is_not_told(scene: Moves) -> None:
    run = run_of(scene, vm(4, UNIT))
    later(scene, rules.STANDS)
    task, _owner = task_of(scene)
    scene.desk.execute("UPDATE hub.task SET assignee_id = gen_random_uuid() WHERE id = %s", task)
    assert watch(scene) == 1
    assert notices(scene) == []
    assert [step[3]["told"] for step in audited(scene)] == [False]
    assert list(standing(scene)) == [run]  # the page still says it
