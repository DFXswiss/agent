"""ADR-691: the hub's binding of a `ci.check` event (`agent_hub.events.store.ci_run_binding`) through the real event
store and PostgreSQL. A device assigned to the workgroup writes the checks of a session that runs on it or that
registered a pull-request link (the binding of the check's log, CI-02); the first event of a run binds the run to its
device and task, so no device writes into another device's run and a run never moves to another task. A device never
pulls `ci.check` (`GET /v1/device/pull`)."""

from __future__ import annotations

import threading
import time
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.device.pull import WG_KINDS, allowed_kinds, check_kinds
from agent_hub.errors import HubError
from agent_hub.events.store import CI_CHECK, append_events
from tests.platform.hub.events.support import Scene
from tests.platform.hub.orgs.support import new_id

Json = dict[str, Any]


def _link(scene: Scene, task: str, session: str) -> None:
    """The session registered a pull-request link (CI-02: a pull request a session of another device created)."""
    with scene.world.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
            " VALUES (%s, 1, %s, %s, %s, %s)",
            (scene.wg, "tag-" + new_id(), task, session, scene.world.hub.clock()),
        )


def root(scene: Scene) -> bytes:
    return scene.world.hub.config.platform_root_key


def _check(scene: Scene, device: Any, task: str, session: str, run: str) -> Json:
    return scene.wg_event(device, CI_CHECK, task=task, session=session, ref=run)


def _refusal(scene: Scene, device: Any, event: Json) -> str:
    with pytest.raises(HubError) as refused:
        scene.append(device, event)
    return refused.value.code


def _stored(scene: Scene, run: str) -> list[tuple[Any, ...]]:
    return scene.rows(
        "SELECT author_id::text, task_id::text FROM hub.event WHERE kind = %s AND ref = %s", CI_CHECK, run
    )


def test_a_device_writes_the_states_of_a_run_of_a_session_it_runs(scene: Scene) -> None:
    task, session = scene.start_session()
    run = new_id()
    for _state in ("held", "running", "passed"):
        assert len(scene.append(scene.device, _check(scene, scene.device, task, session, run))) == 1
    assert _stored(scene, run) == [(str(scene.device.id), task)] * 3


def test_a_session_of_another_device_needs_a_pull_request_link(scene: Scene) -> None:
    task, session = scene.start_session(scene.other_device)
    assert _refusal(scene, scene.device, _check(scene, scene.device, task, session, new_id())) == "author_not_writer"
    _link(scene, task, session)
    assert len(scene.append(scene.device, _check(scene, scene.device, task, session, new_id()))) == 1


@pytest.mark.parametrize("reason", ["device_failed", "runner_not_updated"])
def test_a_session_the_hub_moved_goes_on_bearing_the_checks_of_its_device(scene: Scene, reason: str) -> None:
    """A repository's fixed session bears the checks of its release pull requests (production 2026-12-28: every check
    after the move was refused, so the run's page stayed empty). The move takes the session's own output from the
    device, not the checks its CI controller runs; a device the session never ran on still writes none."""
    task, session = scene.start_session()
    with scene.world.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "UPDATE hub.session SET state = 'stopped', state_reason = %s, ended_at = %s WHERE id = %s",
            (reason, scene.world.hub.clock() - timedelta(days=13), session),
        )
    run = new_id()
    for _state in ("queued", "failed"):
        assert len(scene.append(scene.device, _check(scene, scene.device, task, session, run))) == 1
    assert _stored(scene, run) == [(str(scene.device.id), task)] * 2
    assert _refusal(scene, scene.device, scene.session_event(scene.device, session)) == "author_not_writer"
    assert _refusal(scene, scene.other_device, _check(scene, scene.other_device, task, session, new_id())) == (
        "author_not_writer"
    )


def test_a_device_is_refused_for_a_run_that_is_not_its_own(scene: Scene) -> None:
    """The rule of ADR-691 section 3: both devices may write checks of this session, but a run belongs to the device
    that wrote its first event."""
    task, session = scene.start_session()
    _link(scene, task, session)
    run = new_id()
    scene.append(scene.device, _check(scene, scene.device, task, session, run))
    assert _refusal(scene, scene.other_device, _check(scene, scene.other_device, task, session, run)) == (
        "author_not_writer"
    )
    assert _stored(scene, run) == [(str(scene.device.id), task)]
    own = new_id()
    assert len(scene.append(scene.other_device, _check(scene, scene.other_device, task, session, own))) == 1


def test_two_devices_bringing_the_first_event_of_one_run_at_once_bind_it_once(scene: Scene) -> None:
    """The binding is checked again under the run's lock: the second call waits for the first, sees its event and is
    refused, although both passed the first check before either had stored anything. The first commits as soon as the
    second waits for its lock, read from `pg_locks`, so the wait stays far below the statement budget (a fixed sleep
    made it a hub statement of 500 ms, `tests/platform/hub/statement_budget.py`)."""
    task, session = scene.start_session()
    _link(scene, task, session)
    run = new_id()
    hub = scene.world.hub
    first, second = (
        _check(scene, scene.device, task, session, run),
        _check(scene, scene.other_device, task, session, run),
    )
    entered = threading.Event()
    outcome: dict[str, str] = {}
    pid: list[int] = []

    def late() -> None:
        try:
            with hub.pool.connection() as connection, connection.transaction():
                pid.append(connection.info.backend_pid)
                entered.set()
                append_events(connection, [second], scene.other_device.id, now=hub.clock(), root_key=root(scene))
        except HubError as error:
            outcome["code"] = error.code

    with hub.pool.connection() as connection, connection.transaction():
        append_events(connection, [first], scene.device.id, now=hub.clock(), root_key=root(scene))
        thread = threading.Thread(target=late)
        thread.start()
        assert entered.wait(10)
        deadline = time.monotonic() + 10
        with hub.pool.connection() as probe:  # the second call passed its first check and waits for the scope
            while probe.execute("SELECT 1 FROM pg_locks WHERE pid = %s AND NOT granted", pid).fetchone() is None:
                assert time.monotonic() < deadline, "the second call never waited for the first one's lock"
                time.sleep(0.002)
        assert thread.is_alive()
    thread.join(10)
    assert outcome == {"code": "author_not_writer"}
    assert _stored(scene, run) == [(str(scene.device.id), task)]


def test_devices_get_no_hint_of_a_check(scene: Scene) -> None:
    task, session = scene.start_session()
    stored = scene.append(scene.device, _check(scene, scene.device, task, session, new_id()))
    assert stored[0].devices == frozenset()
    output = scene.append(scene.device, scene.session_event(scene.device, session))
    assert output[0].devices == frozenset({str(scene.other_device.id)})


def test_a_run_never_moves_to_another_task(scene: Scene) -> None:
    task, session = scene.start_session()
    other_task, other_session = scene.start_session()
    run = new_id()
    scene.append(scene.device, _check(scene, scene.device, task, session, run))
    assert _refusal(scene, scene.device, _check(scene, scene.device, other_task, other_session, run)) == (
        "author_not_writer"
    )
    assert _stored(scene, run) == [(str(scene.device.id), task)]


def test_a_run_never_moves_to_another_task_within_one_call(scene: Scene) -> None:
    """The new events of a call are written together after their checks: the second event of a run in the same call
    is checked against the first one all the same, so a run named with two tasks in one call is refused and nothing of
    the call is stored; the same run twice with its one task is taken."""
    task, session = scene.start_session()
    other_task, other_session = scene.start_session()
    run = new_id()
    both = (
        _check(scene, scene.device, task, session, run),
        _check(scene, scene.device, other_task, other_session, run),
    )
    with pytest.raises(HubError) as refused:
        scene.append(scene.device, *both)
    assert refused.value.code == "author_not_writer"
    assert _stored(scene, run) == []
    same = (_check(scene, scene.device, task, session, run), _check(scene, scene.device, task, session, run))
    assert len(scene.append(scene.device, *same)) == 2
    assert _stored(scene, run) == [(str(scene.device.id), task)] * 2


def test_the_session_belongs_to_the_task_and_runs_somewhere_the_device_may_write(scene: Scene) -> None:
    task, session = scene.start_session()
    assert _refusal(scene, scene.device, _check(scene, scene.device, new_id(), session, new_id())) == (
        "author_not_writer"
    )
    assert _refusal(scene, scene.device, _check(scene, scene.device, task, new_id(), new_id())) == "author_not_writer"
    unplaced_task, unplaced = scene.start_session(placed=False)
    assert _refusal(scene, scene.device, _check(scene, scene.device, unplaced_task, unplaced, new_id())) == (
        "author_not_writer"
    )


def test_a_run_is_named_in_the_header(scene: Scene) -> None:
    task, session = scene.start_session()
    assert _refusal(scene, scene.device, _check(scene, scene.device, task, session, "")) == "header_invalid"


def test_a_person_never_writes_a_check(scene: Scene) -> None:
    task, session = scene.start_session()
    assert _refusal(scene, scene.writer, _check(scene, scene.writer, task, session, new_id())) == "kind_not_allowed"


def test_a_device_never_pulls_check_events() -> None:
    """The CI page of the web reads `ci.check`; no device needs it, and an older device knows no such kind."""
    assert CI_CHECK not in WG_KINDS
    check_kinds([CI_CHECK])  # a known kind: asking for it is no error, it just returns nothing
    assert allowed_kinds("wg", [CI_CHECK, "session.output"]) == ["session.output"]
