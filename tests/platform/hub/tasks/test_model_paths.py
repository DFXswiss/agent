"""U-HUB-tasks (ADR-641 section 2 as amended 2026-12-12): every path that places a new main session of a task whose
model is chosen passes the model to the scheduler, each through its real entry point. The scene: `A` (the scene's
device) and `C` (a third device) announced `task.model`, `B` (`other_device`) did not and is always the idlest device,
so a path that forgot the model would pick `B`.

- the hub's next attempt after a refused start (`agent_hub.sessions.retry`, the device's `failed`/`capacity_exhausted`);
- the successor of an interrupted main session its restarted device reports `failed`/`device_shutdown`
  (`agent_hub.sessions.transitions._continue`);
- the carry-over of undelivered prompts when the device ends a session (`agent_hub.sessions.prompts.carry_over`).
"""

from __future__ import annotations

from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import Desk

MODEL = "claude-opus-4-8"


def _third(desk: Desk) -> Actor:
    """A further org device assigned to the workgroup, online."""
    world = desk.scene.world
    found = world.device()
    world.join(desk.scene.draft, found, wgs={desk.wg: "device"})
    desk.execute("UPDATE hub.device SET owner_org = %s WHERE id = %s", desk.org, found.id)
    desk.online(found)
    return found


def _scene(desk: Desk) -> tuple[Actor, Actor, Actor]:
    """`A` and `C` run the model, `B` does not and is the idlest; `A` the idler of the two that run it, so a task's
    first session goes there."""
    a, b = desk.scene.device, desk.scene.other_device
    c = _third(desk)
    desk.execute("UPDATE hub.device SET features = '{task.model}' WHERE id = ANY(%s::uuid[])", [a.id, c.id])
    desk.execute("UPDATE hub.device SET features = '{}' WHERE id = %s", b.id)
    desk.online(a, load=(30, 10))
    desk.online(b, load=(1, 1))
    desk.online(c, load=(60, 10))
    return a, b, c


def _task(desk: Desk, a: Actor) -> tuple[str, str]:
    """A task created with its model (`POST /v1/tasks`): its first session goes to `A`, the idler of the two that run
    it."""
    writer = desk.scene.writer
    task = new_id()
    body = {"task_id": task, "wg_id": desk.wg, "events": desk.task_events(writer, task), "model_id": MODEL}
    response = writer.browser.post("/v1/tasks", json=body, extensions={"contract": False})
    assert response.status_code == 200, response.text
    first = response.json()["session"]["session_id"]
    assert desk.session(first)["device_id"] == a.id
    return task, first


def _newest(desk: Desk, task: str) -> tuple[str, str | None]:
    ((session, device),) = desk.rows(
        "SELECT id::text, device_id::text FROM hub.session WHERE task_id = %s AND depth = 0"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        task,
    )
    return session, device


def test_the_attempt_after_a_refused_start_goes_to_a_device_that_runs_the_model(desk: Desk) -> None:
    a, _b, c = _scene(desk)
    task, first = _task(desk, a)
    desk.walk(first, "vm_assigning", device=a)
    desk.transition(first, "failed", "capacity_exhausted", device=a)
    attempt, device = _newest(desk, task)
    assert attempt != first
    assert device == c.id


def test_the_successor_after_a_device_restart_goes_to_a_device_that_runs_the_model(desk: Desk) -> None:
    a, _b, c = _scene(desk)
    task, first = _task(desk, a)
    desk.walk(first, "vm_assigning", "prompt_delivering", "working", device=a)
    desk.execute("UPDATE hub.session SET interrupted_at = %s WHERE id = %s", desk.hub.clock(), first)
    desk.measure(a, 90, 10)  # back, but the busiest
    desk.transition(first, "failed", "device_shutdown", device=a)
    successor, device = _newest(desk, task)
    assert successor != first
    assert device == c.id


def test_the_carried_over_prompt_starts_on_a_device_that_runs_the_model(desk: Desk) -> None:
    a, _b, c = _scene(desk)
    task, first = _task(desk, a)
    desk.walk(first, "vm_assigning", "prompt_delivering", "working", device=a)
    assert desk.prompt(desk.scene.writer, task).status_code == 200  # waits undelivered for the working session
    desk.measure(a, 90, 10)
    desk.transition(first, "stopped", device=a)
    carried, device = _newest(desk, task)
    assert carried != first
    assert device == c.id
