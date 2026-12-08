"""U-HUB-handover (ADR-631 section 8): no workspace copy stays in use, and none is deleted (KONZEPT E-66) - an expired
or failed-over handed run releases its copy, a copy no open run or check names is released after `checks.ORPHAN` (a
registration that never reached the hub, a failed `POST /v1/device/ci-handovers`) and a stale upload after
`STALE_UPLOAD`, the cleanups of develop leave every copy stored, and a check `running` without a report ends `gone`
after `checks.RUNNING_MAX`. Also the scheduler's candidates off a device (`load.elsewhere`) for a device of no
organization."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from uuid import UUID

import pytest

from agent_hub.contexts import store as contexts_store
from agent_hub.contexts.store import STALE_UPLOAD
from agent_hub.device.features import CI_CHECKS
from agent_hub.failover import sweep
from agent_hub.handover import checks, runs
from agent_hub.handover import jobs as handover_jobs
from agent_hub.operations import jobs as operation_jobs
from agent_hub.scheduler import load
from agent_hub.sessions.effects import Effects
from agent_hub.storage import contexts as contexts_retention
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


def test_an_expired_handed_run_releases_its_copy(scene: Scene) -> None:
    task, session = scene.session()
    sealed = scene.copy(task, session)
    operation, answer = scene.run(session, sealed)
    assert answer["handed_to"] == scene.room.id
    old = scene.now() - operation_jobs.ACCEPTED_LIMIT - timedelta(minutes=1)
    scene.desk.execute("UPDATE hub.operation SET decided_at = %s WHERE id = %s", old, operation)
    operation_jobs.expire(scene.desk.hub.app.state.hub)
    assert scene.ops.state(operation) == "expired"
    assert scene.released(sealed.object_id)


def test_a_failed_over_handed_run_releases_its_copy(scene: Scene) -> None:
    task, session = scene.session()
    sealed = scene.copy(task, session)
    operation, _answer = scene.run(session, sealed)
    with scene.desk.hub.pool.connection() as connection, connection.transaction():
        assert sweep.end_operations(connection, [UUID(session)], scene.now(), Effects()) >= 1
    assert scene.ops.state(operation) == "failed"
    assert scene.released(sealed.object_id)


def test_copies_no_run_or_check_names_are_released(scene: Scene) -> None:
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
    assert scene.released(unregistered.object_id)
    assert scene.released(refused.object_id)
    for kept in (named, booked, young):
        assert scene.exists(kept.object_id)
        assert not scene.released(kept.object_id)
    assert handover_jobs.expire(context) == 0  # a released copy is not released again
    with scene.desk.hub.pool.connection() as connection:
        # without the bound the young one is released too
        later = scene.now() + timedelta(seconds=1)
        assert runs.release_orphans(connection, scene.now(), before=later, stale_before=later) == 1
    assert scene.released(young.object_id)


def test_a_stale_workspace_upload_is_released_and_kept(scene: Scene) -> None:
    """An upload of a copy that never completed: `contexts.expire` keeps it (E-66), `handover.expire` releases it
    after `STALE_UPLOAD`, and it takes no further chunk; a checkpoint upload still goes as before."""
    task, session = scene.session()
    partial = replace(scene.objects.seal(task, session, [b"work", b"space"]), kind="workspace")
    put = scene.objects.put(partial.object_id, 0, session, partial.chunks[0], kind="workspace")
    assert put.status_code == 200, put.text
    checkpoint = scene.objects.seal(task, session, [b"context", b"more"])
    assert scene.objects.put(checkpoint.object_id, 0, session, checkpoint.chunks[0]).status_code == 200
    old = scene.now() - STALE_UPLOAD - timedelta(minutes=1)
    scene.desk.execute("UPDATE hub.context_object SET updated_at = %s", old)
    with scene.desk.hub.pool.connection() as connection, connection.transaction():
        assert contexts_store.expire(connection, scene.now()) == 1  # only the checkpoint upload
    assert not scene.exists(checkpoint.object_id)
    assert scene.exists(partial.object_id)
    assert handover_jobs.expire(scene.desk.hub.app.state.hub) == 1
    assert scene.released(partial.object_id)
    late = scene.objects.put(partial.object_id, 1, session, partial.chunks[1], kind="workspace")
    assert late.status_code == 409


def test_the_retention_of_closed_tasks_keeps_workspace_copies(scene: Scene) -> None:
    task, session = scene.session()
    sealed = scene.copy(task, session)
    logged = scene.objects.logged(task, session)
    scene.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = %s WHERE id = %s", scene.now(), task)
    rule = contexts_retention.closed(scene.now() + timedelta(seconds=1))
    with scene.desk.hub.pool.connection() as connection:
        found = contexts_retention.find(connection, rule, 10)
    assert found == [UUID(logged.object_id)]  # the log goes as before (an open deviation of develop), never the copy
    assert contexts_retention.delete(scene.desk.hub.pool, rule, found).events == 1
    assert scene.exists(sealed.object_id)


def test_a_check_running_without_a_report_ends_gone(scene: Scene) -> None:
    task, session = scene.session()
    sealed = scene.copy(task, session)
    handover, _answer = scene.check(session, sealed)
    assert scene.report(handover, {"state": "running"}).status_code == 200
    old = scene.now() - checks.RUNNING_MAX - timedelta(minutes=1)
    scene.desk.execute("UPDATE hub.ci_handover SET updated_at = %s", old)
    assert handover_jobs.expire(scene.desk.hub.app.state.hub) == 1
    assert scene.desk.rows("SELECT state FROM hub.ci_handover") == [("gone",)]
    assert scene.released(sealed.object_id)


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
