"""U-HUB-contexts (ADR-608 with ADR-641 section 2 as amended 2026-12-12): the session the conflict watch starts for a
failed task whose model is chosen goes only to a device that announced `task.model` (`agent_hub.contexts.watch._start`),
through the real report `POST /v1/device/pr-watch`. The outdated device - the one that reports and the idler one - is
no candidate; with no device that runs the model the new session waits `device_outdated`."""

from __future__ import annotations

from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_watch import NOTICE, answer, failed, item, report, scene

pytestmark = without_auto_fix
"""The conflict watch as ADR-608 specifies it: auto-fix off (ADR-1088 section 1; `tests.platform.hub.autofix`)."""

MODEL = "claude-opus-4-8"


def _started(checkpoints: Checkpoints, *, announce: bool) -> tuple[str, str | None]:
    """A failed task with the model chosen whose conflict notice starts a new session: its task and the new session's
    device. The reporting device (outdated) is the idler one; `announce`: the other device runs the model."""
    desk = checkpoints.outbox.desk
    old, new = checkpoints.scene.device, checkpoints.scene.other_device
    task, session = scene(checkpoints)
    failed(checkpoints, session, "guest_unreachable")
    desk.execute("UPDATE hub.task SET model_id = %s WHERE id = %s", MODEL, task)
    desk.execute("UPDATE hub.device SET features = '{}' WHERE id = %s", old.id)
    desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", ["task.model"] if announce else [], new.id)
    desk.online(old, load=(1, 1))
    desk.online(new, load=(90, 20))
    assert report(checkpoints, item(notice=NOTICE)) == (200, {"items": [answer("started")]})
    ((started, device),) = desk.rows(
        "SELECT id::text, device_id::text FROM hub.session WHERE task_id = %s AND id <> %s", task, session
    )
    assert started
    return task, device


def test_the_started_session_goes_to_the_device_that_runs_the_model(checkpoints: Checkpoints) -> None:
    _task, device = _started(checkpoints, announce=True)
    assert device == checkpoints.scene.other_device.id


def test_without_a_device_that_runs_the_model_the_started_session_waits(checkpoints: Checkpoints) -> None:
    task, device = _started(checkpoints, announce=False)
    assert device is None
    detail = checkpoints.outbox.desk.task(task)
    assert (detail["state"], detail["state_reason"]) == ("scheduling", "device_outdated")
