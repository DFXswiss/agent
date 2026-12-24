"""U-HUB-scheduler (ADR-2431, ADR-1191 section 4): a request that would place a number of sessions leaves them waiting
and the scheduler's worker places them right after the answer, by the rule of `scheduler.reschedule`.

- `PUT /v1/tasks/{task}/placement` stores the choice and answers; the waiting sessions of the workgroup are placed by
  the worker afterwards (before ADR-2431 inside the request);
- `PUT /v1/me/credentials/{kind}` with a model credential creates the attempt of every task that failed for want of
  model access waiting (`core.AFTER_ANSWER`, the task `scheduling` with no reason yet: "queued") and answers; the
  worker places each attempt afterwards (before ADR-2431 each was placed inside the request); the write creates at
  most `model_retry.IN_REQUEST` attempts itself and the worker the others.

While the worker is held (`held`) the answer and the database show the state before the placement; once it ran, the
sessions are where the in-request path put them, with the same `session.start` hints, and a placement that fails
shows its reason as before. The starts of `POST /v1/device/pr-watch` are tested in
`tests/platform/hub/contexts/test_pr_watch.py`."""

from __future__ import annotations

import secrets
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from agent_hub.crypto import credential as credential_format
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.sessions import model_retry
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.placement.test_placement import grant_operator
from tests.platform.hub.scheduler.test_capacity_refusal import mains
from tests.platform.hub.tasks.support import Desk, hints

MODEL_KIND = "anthropic_api_key"
"""The model credential the owner stores (`model_retry.MODEL_KINDS`); the scene's owner holds none."""


@contextmanager
def held() -> Iterator[None]:
    """The scheduler's worker held until the block ends: what a request leaves for it is not done yet; then it runs
    and is drained (`signals.wait`)."""
    gate = threading.Event()
    blocker = scheduler_signals._worker.submit(gate.wait)
    try:
        yield
    finally:
        gate.set()
        blocker.result()
        scheduler_signals.wait()


def device_of(desk: Desk, session: str) -> str | None:
    [(device,)] = desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", session)
    return None if device is None else str(device)


def put_placement(desk: Desk, task: str, device: str | None = None) -> dict[str, Any]:
    response = desk.scene.writer.browser.put(f"/v1/tasks/{task}/placement", json={"device_id": device, "vm_id": None})
    assert response.status_code == 200, response.text
    return dict(response.json()["task"])


def all_offline(desk: Desk) -> None:
    desk.offline(desk.scene.device)
    desk.offline(desk.scene.other_device)


def test_a_placement_choice_leaves_the_waiting_sessions_for_the_worker(
    desk: Desk, fleet: Fleet, published: MemoryPublisher
) -> None:
    # only a platform operator chooses a device (rule E-78 point 6); the grant's own re-scheduling is finished first
    grant_operator(desk, fleet, desk.scene.writer)
    scheduler_signals.wait()
    all_offline(desk)
    task, session = desk.started()
    other_task, other = desk.started()
    waiting = desk.task(task)["state_reason"]
    assert waiting is not None
    assert (device_of(desk, session), device_of(desk, other)) == (None, None)
    desk.online(desk.scene.device)
    desk.online(desk.scene.other_device)
    published.clear()
    with held():
        # the choice is stored and answered; nothing is placed yet: the task is the committed one, still waiting
        answered = put_placement(desk, task, desk.scene.other_device.id)
        assert (answered["state"], answered["state_reason"]) == ("scheduling", waiting)
        assert (device_of(desk, session), device_of(desk, other)) == (None, None)
        assert hints(published, kind="session.start") == []
    # the worker placed every waiting session of the workgroup, the chosen task's on its chosen device (the rule)
    assert device_of(desk, session) == desk.scene.other_device.id
    assert device_of(desk, other) in {desk.scene.device.id, desk.scene.other_device.id}
    started = {hint["session_id"] for hint in hints(published, kind="session.start")}
    assert started == {session, other}
    assert desk.task(task)["state"] == "starting"
    assert desk.task(other_task)["state"] == "starting"


def test_a_placement_choice_without_a_device_keeps_the_reason(desk: Desk, published: MemoryPublisher) -> None:
    """The failure stays visible: no device is online, so the worker finds the reason the task already shows and
    leaves it; no session starts."""
    all_offline(desk)
    task, session = desk.started()
    waiting = desk.task(task)["state_reason"]
    published.clear()
    with held():
        answered = put_placement(desk, task)
        assert (answered["state"], answered["state_reason"]) == ("scheduling", waiting)
    assert (desk.task(task)["state"], desk.task(task)["state_reason"]) == ("scheduling", waiting)
    assert device_of(desk, session) is None
    assert hints(published, kind="session.start") == []


def model_record(desk: Desk, record: str, version: int) -> dict[str, Any]:
    """Version `version` of the owner's model credential `MODEL_KIND`, sealed under the owner's `CK` epoch 1 and signed
    by the owner's identity (as `tests/platform/hub/credentials/support.Desk.record`)."""
    writer = desk.scene.writer
    desk.execute(
        "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, 1, %s)"
        " ON CONFLICT DO NOTHING",
        writer.id,
        desk.hub.clock(),
    )
    fields = credential_format.new_header(
        id=record,
        owner=writer.id,
        kind=MODEL_KIND,
        version=version,
        epoch=1,
        author=writer.id,
        ts=format_time(desk.hub.clock()),
    )
    sealed: dict[str, Any] = credential_format.seal_credential(
        secrets.token_bytes(32), fields, b'{"key":"k"}', writer.identity.sig
    )
    return sealed


def put_credential(desk: Desk, record: str, version: int) -> None:
    body = {"record": model_record(desk, record, version), "expected_version": version - 1}
    response = desk.scene.writer.browser.put(f"/v1/me/credentials/{MODEL_KIND}", json=body)
    assert response.status_code == 200, response.text


def failed(desk: Desk) -> tuple[str, str]:
    """A task whose main session failed for want of model access before it delivered its prompt."""
    task, first = desk.started()
    on = desk.scene.device if device_of(desk, first) == desk.scene.device.id else desk.scene.other_device
    desk.walk(first, "vm_assigning", device=on)
    desk.hub.clock.advance(1)
    desk.transition(first, "failed", model_retry.REASON, device=on)
    assert (desk.task(task)["state"], desk.task(task)["state_reason"]) == ("failed", model_retry.REASON)
    return task, first


def test_a_model_credential_leaves_its_attempts_for_the_worker(desk: Desk, published: MemoryPublisher) -> None:
    tasks = [failed(desk) for _ in range(2)]
    published.clear()
    desk.hub.clock.advance(1)
    with held():
        put_credential(desk, uuid7(), 1)
        # each attempt exists, waiting: its task is `scheduling` without a reason ("queued"), nothing started yet
        for task, _first in tasks:
            found = mains(desk, task)
            assert [(state, reason) for _, state, _device, reason in found] == [
                ("failed", None),
                ("requested", model_retry.REASON),
            ]
            assert found[1][2] is None
            assert (desk.task(task)["state"], desk.task(task)["state_reason"]) == ("scheduling", None)
        assert hints(published, kind="session.start") == []
    attempts = {mains(desk, task)[1][0] for task, _ in tasks}
    for task, _first in tasks:
        assert mains(desk, task)[1][2] is not None
        assert desk.task(task)["state"] == "starting"
    assert {hint["session_id"] for hint in hints(published, kind="session.start")} == attempts


def test_a_model_credential_creates_a_bounded_number_and_the_worker_the_rest(
    desk: Desk, published: MemoryPublisher
) -> None:
    """The write itself creates at most `IN_REQUEST` attempts, oldest failure first; the scheduler's worker creates the
    others right after the answer by the same rules, then places every one."""
    count = model_retry.IN_REQUEST + 2
    tasks = [failed(desk)[0] for _ in range(count)]
    published.clear()
    desk.hub.clock.advance(1)
    with held():
        put_credential(desk, uuid7(), 1)
        assert [len(mains(desk, task)) for task in tasks] == [2] * model_retry.IN_REQUEST + [1] * 2
        assert [desk.task(task)["state"] for task in tasks[model_retry.IN_REQUEST :]] == ["failed"] * 2
    found = [mains(desk, task) for task in tasks]
    assert [[(state, reason) for _, state, _device, reason in sessions] for sessions in found] == [
        [("failed", None), ("requested", model_retry.REASON)]
    ] * count
    assert all(sessions[1][2] is not None for sessions in found)
    assert {hint["session_id"] for hint in hints(published, kind="session.start")} == {s[1][0] for s in found}


def test_a_model_credential_without_a_device_shows_the_reason(desk: Desk) -> None:
    """The failure stays visible: no device is online when the worker places the attempt, so the task gets the reason
    a new task gets in the same state (the same rule)."""
    task, _first = failed(desk)
    all_offline(desk)
    compared, _session = desk.started()
    expected = desk.task(compared)["state_reason"]
    assert expected is not None
    desk.hub.clock.advance(1)
    with held():
        put_credential(desk, uuid7(), 1)
        assert (desk.task(task)["state"], desk.task(task)["state_reason"]) == ("scheduling", None)
    assert (desk.task(task)["state"], desk.task(task)["state_reason"]) == ("scheduling", expected)
    assert mains(desk, task)[1][2] is None
