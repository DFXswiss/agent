"""U-HUB-handover (ADR-631 section 8): no workspace copy is left behind - an expired or failed-over handed run takes
its copy along, a copy no open run or check names is swept after `checks.ORPHAN` (a registration that never reached
the hub, a failed `POST /v1/device/ci-handovers`), and a check `running` without a report ends `gone` after
`checks.RUNNING_MAX`. Also the scheduler's candidates off a device (`load.elsewhere`) for a device of no
organization."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from uuid import UUID

import pytest

from agent_hub.device.features import CI_CHECKS
from agent_hub.failover import sweep
from agent_hub.handover import checks, runs
from agent_hub.handover import jobs as handover_jobs
from agent_hub.operations import jobs as operation_jobs
from agent_hub.scheduler import load
from agent_hub.sessions.effects import Effects
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.handover.test_handover import ROOM, SHORT, Scene, gate
from tests.platform.hub.orgs.support import World, new_id
from tests.platform.hub.tasks.support import Desk


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Iterator[Scene]:
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, SHORT)
    desk.online(desk.scene.other_device, ROOM)
    desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", [CI_CHECKS], desk.scene.other_device.id)
    found = Scene(desk, fleet)
    found.queue(found.short)
    original = desk.hub.app.state.hub
    gate(desk, True)
    yield found
    desk.hub.app.state.hub = original


def age(scene: Scene, object_id: str) -> None:
    old = scene.now() - checks.ORPHAN - timedelta(minutes=1)
    scene.desk.execute("UPDATE hub.context_object SET completed_at = %s WHERE id = %s", old, object_id)


def test_an_expired_handed_run_takes_its_copy_along(scene: Scene) -> None:
    task, session = scene.session()
    sealed = scene.copy(task, session)
    operation, answer = scene.run(session, sealed)
    assert answer["handed_to"] == scene.room.id
    old = scene.now() - operation_jobs.ACCEPTED_LIMIT - timedelta(minutes=1)
    scene.desk.execute("UPDATE hub.operation SET decided_at = %s WHERE id = %s", old, operation)
    operation_jobs.expire(scene.desk.hub.app.state.hub)
    assert scene.ops.state(operation) == "expired"
    assert not scene.exists(sealed.object_id)


def test_a_failed_over_handed_run_takes_its_copy_along(scene: Scene) -> None:
    task, session = scene.session()
    sealed = scene.copy(task, session)
    operation, _answer = scene.run(session, sealed)
    with scene.desk.hub.pool.connection() as connection, connection.transaction():
        assert sweep.end_operations(connection, [UUID(session)], scene.now(), Effects()) >= 1
    assert scene.ops.state(operation) == "failed"
    assert not scene.exists(sealed.object_id)


def test_copies_no_run_or_check_names_are_swept(scene: Scene) -> None:
    task, session = scene.session()
    unregistered = scene.copy(task, session)  # the registration never reached the hub
    refused = scene.copy(task, session)  # the handover of a check failed
    body = {"handover_id": new_id(), "session_id": session, "object_id": refused.object_id, "memory_mib": 8192}
    assert scene.hand(body, device=scene.room).status_code == 403
    named = scene.copy(task, session)
    _operation, answer = scene.run(session, named)  # an open handed run names it
    assert answer["handed_to"] == scene.room.id
    booked = scene.copy(task, session)
    scene.check(session, booked)  # a booked check names it
    young = scene.copy(task, session)
    for sealed in (unregistered, refused, named, booked):
        age(scene, sealed.object_id)
    context = scene.desk.hub.app.state.hub
    assert handover_jobs.expire(context) == 2
    assert not scene.exists(unregistered.object_id)
    assert not scene.exists(refused.object_id)
    for kept in (named, booked, young):
        assert scene.exists(kept.object_id)
    with scene.desk.hub.pool.connection() as connection:
        # without the bound the young one goes too
        assert runs.sweep_orphans(connection, scene.now() + timedelta(seconds=1)) == 1


def test_a_check_running_without_a_report_ends_gone(scene: Scene) -> None:
    task, session = scene.session()
    sealed = scene.copy(task, session)
    handover, _answer = scene.check(session, sealed)
    assert scene.report(handover, {"state": "running"}).status_code == 200
    old = scene.now() - checks.RUNNING_MAX - timedelta(minutes=1)
    scene.desk.execute("UPDATE hub.ci_handover SET updated_at = %s", old)
    assert handover_jobs.expire(scene.desk.hub.app.state.hub) == 1
    assert scene.desk.rows("SELECT state FROM hub.ci_handover") == [("gone",)]
    assert not scene.exists(sealed.object_id)


def test_elsewhere_keeps_every_candidate_off_a_device_of_no_organization(scene: Scene) -> None:
    task, _session = scene.session()
    owner = scene.desk.scene.writer.id
    with scene.desk.hub.pool.connection() as connection:
        shared = load.elsewhere(
            connection,
            scene.desk.wg,
            load.Source(scene.short.id, "platform", None),
            scene.now(),
            task_id=task,
            owner=owner,
            online_seconds=600,
        )
        alone = load.elsewhere(
            connection,
            scene.desk.wg,
            load.Source(scene.short.id, "org", scene.desk.org),
            scene.now(),
            task_id=task,
            owner=owner,
            online_seconds=1,
        )
    assert scene.room.id in [item.device_id for item in shared.candidates]
    assert isinstance(alone.candidates, list)
