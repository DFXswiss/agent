"""U-HUB-scheduler (ADR-2431, ADR-1191 section 4): a request that would place a number of sessions leaves them waiting
and the scheduler's worker places them right after the answer, by the rule of `scheduler.reschedule`.

- `PUT /v1/tasks/{task}/placement` stores the choice and answers; the waiting sessions of the workgroup are placed by
  the worker afterwards (before ADR-2431 inside the request);
- `PUT /v1/me/credentials/{kind}` with a model credential creates the attempt of every task that failed for want of
  model access waiting (`core.AFTER_ANSWER`, the task `scheduling` with no reason yet: "queued") and answers; the
  worker places each attempt afterwards (before ADR-2431 each was placed inside the request); the write reads and
  continues at most `model_retry.IN_REQUEST` tasks itself, marks the write when a further task waits
  (`hub.model_retry_due`) and the worker continues the others; the job `scheduler.reschedule` continues those the
  worker never did (a process that ended before it ran, a task whose transaction raised there) from the open marks
  (`model_retry.catch_up`); a credential change that is no such write (a rotation, a transfer) starts nothing.

- `POST /v1/tasks` and a follow-up prompt that creates a main session (ADR-2431 decision 9 as amended) create it
  waiting and answer it so; the worker places it right after the answer by the rule of every waiting session (the
  chosen device of an operator first), a follow-up's session that waits for a device tells the prompt's author once
  (`prompt.waiting_for_device`, as the request did) - also the first prompt of a captured task and every follow-up
  that reached the session before the worker decided, each author once - while a new task notifies nobody, and the
  job `scheduler.reschedule` places a session whose worker never ran (the hub process ended between the answer and
  it).
- `PUT /v1/tasks/{task}/model` stores the choice with its open row (`hub.access_pending`) and answers; right after it the
  notification worker ends a start on a device without `task.model` and creates its successor waiting
  (`models.choice.after_choice`; in a test at once after the call), which the scheduler's worker places for the model;
  the job `models.access_pending` and the job `scheduler.reschedule` do each part when its worker never ran.

While the worker is held (`held`) the answer and the database show the state before the placement; once it ran, the
sessions are where the in-request path put them, with the same `session.start` hints, and a placement that fails
shows its reason as before. Outside `held` the test client waits for the worker after the routes of `PLACING_ROUTES`
(`tests/platform/hub/conftest.placed_after_the_answer`, `tests/platform/hub/scheduler_hold.py`). The starts of
`POST /v1/device/pr-watch` are tested in `tests/platform/hub/contexts/test_pr_watch.py`."""

from __future__ import annotations

import logging
import secrets
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto import credential as credential_format
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.models import pending
from agent_hub.scheduler import jobs, load
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.scheduler.core import CATEGORIES, WAITING_FOR_DEVICE
from agent_hub.sessions import model_retry, taskstate
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.placement.test_placement import grant_operator
from tests.platform.hub.scheduler.test_capacity_refusal import mains
from tests.platform.hub.scheduler_hold import held
from tests.platform.hub.sessions.test_overflowed_of import _generic_plan
from tests.platform.hub.tasks.support import Desk, hints

MODEL_KIND = "anthropic_api_key"
"""The model credential the owner stores (`model_retry.MODEL_KINDS`); the scene's owner holds none."""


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


@pytest.mark.parametrize("anywhere", [True, False], ids=["child_anywhere on", "child_anywhere off"])
def test_a_placement_choice_leaves_the_waiting_sessions_for_the_worker(
    desk: Desk, fleet: Fleet, published: MemoryPublisher, monkeypatch: pytest.MonkeyPatch, anywhere: bool
) -> None:
    """With the hub switch `child_anywhere` on and off (finding 3 of Review 1 at 30a48f7): either way the request only
    queues the pass, and the worker's pass places every waiting session of the workgroup end to end."""
    monkeypatch.setitem(load._bound, "child_anywhere", anywhere)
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


def marks(desk: Desk) -> list[tuple[str, bool, int]]:
    """`(owner, open, writes)` of every row of `hub.model_retry_due`."""
    return [
        (str(owner), done is None, int(writes))
        for owner, done, writes in desk.rows(
            "SELECT owner_id, done_at, writes FROM hub.model_retry_due ORDER BY owner_id"
        )
    ]


def test_a_model_credential_creates_a_bounded_number_and_the_worker_the_rest(
    desk: Desk, published: MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The write itself reads, locks and continues at most `IN_REQUEST` tasks, oldest failure first, and marks the write
    in its own transaction; the scheduler's worker creates the others right after the answer by the same rules, then
    places every one, and marks the row done."""
    count = model_retry.IN_REQUEST + 2
    tasks = [failed(desk)[0] for _ in range(count)]
    locked: list[str] = []
    real = taskstate.lock_task

    def lock(connection: Any, task_id: Any) -> Any:
        locked.append(str(task_id))
        return real(connection, task_id)

    monkeypatch.setattr(model_retry, "lock_task", lock)
    published.clear()
    desk.hub.clock.advance(1)
    with held():
        put_credential(desk, uuid7(), 1)
        # the request read and locked only the tasks it continued: its cost does not grow with the owner's failures
        assert locked == tasks[: model_retry.IN_REQUEST]
        assert [len(mains(desk, task)) for task in tasks] == [2] * model_retry.IN_REQUEST + [1] * 2
        assert [desk.task(task)["state"] for task in tasks[model_retry.IN_REQUEST :]] == ["failed"] * 2
        assert marks(desk) == [(desk.scene.writer.id, True, 0)]
    found = [mains(desk, task) for task in tasks]
    assert [[(state, reason) for _, state, _device, reason in sessions] for sessions in found] == [
        [("failed", None), ("requested", model_retry.REASON)]
    ] * count
    assert all(sessions[1][2] is not None for sessions in found)
    assert {hint["session_id"] for hint in hints(published, kind="session.start")} == {s[1][0] for s in found}
    # the mark is done, and a later pass of the job creates no second attempt (one attempt per task and credential)
    assert marks(desk) == [(desk.scene.writer.id, False, 0)]
    assert model_retry.catch_up(desk.hub.app.state.hub) == 0
    assert [len(mains(desk, task)) for task in tasks] == [2] * count


def test_a_write_that_leaves_nothing_writes_no_mark(desk: Desk) -> None:
    """At most `IN_REQUEST` tasks: the write continues every one itself and writes no mark."""
    tasks = [failed(desk)[0] for _ in range(model_retry.IN_REQUEST)]
    desk.hub.clock.advance(1)
    put_credential(desk, uuid7(), 1)
    scheduler_signals.wait()
    assert all(continued(desk, task) for task in tasks)
    assert marks(desk) == []


@pytest.fixture
def cursor(monkeypatch: pytest.MonkeyPatch) -> None:
    """The cursor of `model_retry.catch_up` from the first owner, as in a new hub process."""
    monkeypatch.setattr(model_retry._Cursor, "last", model_retry._FIRST)


def continued(desk: Desk, task: str) -> bool:
    """The task's newest main session is the placed attempt after its model-access failure."""
    found = mains(desk, task)
    return len(found) == 2 and found[1][1:4:2] == ("requested", model_retry.REASON) and found[1][2] is not None


def no_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub process ends between the answer and the worker: the worker's task of `sessions.model_retry` never
    runs (the job's own `catch_up` still does)."""
    monkeypatch.setattr(scheduler_signals, "model_retry", lambda _owner: None)


def test_attempts_the_worker_never_created_are_created_by_the_job(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, cursor: None
) -> None:
    """The hub process ends between the answer and the worker (the worker never continues the rest): the tasks
    beyond `IN_REQUEST` stay `failed` and the write's mark stays open; the job `scheduler.reschedule` continues the
    marked owner's tasks and places them, once, and marks the row done."""
    count = model_retry.IN_REQUEST + 2
    tasks = [failed(desk)[0] for _ in range(count)]
    no_worker(monkeypatch)
    desk.hub.clock.advance(1)
    put_credential(desk, uuid7(), 1)
    scheduler_signals.wait()
    assert [continued(desk, task) for task in tasks] == [True] * model_retry.IN_REQUEST + [False] * 2
    assert [desk.task(task)["state"] for task in tasks[model_retry.IN_REQUEST :]] == ["failed"] * 2
    assert marks(desk) == [(desk.scene.writer.id, True, 0)]
    context = desk.hub.app.state.hub
    jobs.sweep(context)
    scheduler_signals.wait()
    assert all(continued(desk, task) for task in tasks)
    assert marks(desk) == [(desk.scene.writer.id, False, 0)]
    assert model_retry.catch_up(context) == 0  # nothing is due any more: no second attempt
    assert [len(mains(desk, task)) for task in tasks] == [2] * count


def due_rows(desk: Desk) -> list[tuple[Any, ...]]:
    """Every row of `hub.model_retry_due` with all its columns."""
    return desk.rows("SELECT owner_id, written_at, done_at, writes FROM hub.model_retry_due ORDER BY owner_id")


def test_the_worker_continues_nothing_for_an_owner_without_an_open_mark(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect of Review 1 at 3c4e9bf: the worker's `continue_later` for an owner whose mark is done - a second write
    continued the rest and closed it before the worker ran - or who has no mark at all creates nothing and changes no
    row: it answers 0, every task keeps its sessions, and the mark stays as it was."""
    owner = UUID(desk.scene.writer.id)
    context = desk.hub.app.state.hub
    count = model_retry.IN_REQUEST + 2
    tasks = [failed(desk)[0] for _ in range(count)]
    # no mark: the owner's tasks wait for a write, and the worker creates none of their attempts
    assert model_retry.continue_later(context, owner) == 0
    scheduler_signals.wait()
    assert [len(mains(desk, task)) for task in tasks] == [1] * count
    assert due_rows(desk) == []
    # the first write leaves two tasks and marks itself; its worker never runs
    no_worker(monkeypatch)
    desk.hub.clock.advance(1)
    record = uuid7()
    put_credential(desk, record, 1)
    scheduler_signals.wait()
    assert marks(desk) == [(str(owner), True, 0)]
    # the second write continues the two and closes the mark before the worker runs
    desk.hub.clock.advance(1)
    put_credential(desk, record, 2)
    scheduler_signals.wait()
    assert all(continued(desk, task) for task in tasks)
    assert marks(desk) == [(str(owner), False, 0)]
    kept = due_rows(desk)
    # the first write's worker runs now: the mark is done, so it creates nothing and changes nothing
    assert model_retry.continue_later(context, owner) == 0
    scheduler_signals.wait()
    assert [len(mains(desk, task)) for task in tasks] == [2] * count
    assert due_rows(desk) == kept


@pytest.mark.parametrize("moved", ["rotation", "transfer"])
def test_a_credential_change_that_is_no_write_starts_no_attempt(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, cursor: None, moved: str
) -> None:
    """Only a credential write that left tasks marks them (ADR-2431 decision 8, ADR-079 section 4). A key rotation
    (`POST /v1/me/credentials/rotate`) and the re-seal of an org's key move the stored credential's `updated_at`; an
    org-owned subscription moving to a user (`subscriptions.orgowned`) gives the user a credential row stored now.
    Both are written here as their data, after the owner's tasks failed for want of model access (a rotation of a
    subscription record stored before the failures): the job starts no attempt, and the next real write starts one per
    task."""
    count = model_retry.IN_REQUEST + 2
    tasks = [failed(desk)[0] for _ in range(count)]
    at = desk.hub.clock.advance(1)
    stored = at - timedelta(hours=1) if moved == "rotation" else at
    desk.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
        " created_at, is_primary) VALUES (%s, %s, 'claude_subscription', 1, 1, '{}', %s, %s, %s, %s, false)",
        uuid7(),
        desk.scene.writer.id,
        b"ct",
        b"s" * 64,
        stored,
        stored,
    )
    if moved == "rotation":
        desk.execute("UPDATE hub.credential SET updated_at = %s WHERE owner_id = %s", at, desk.scene.writer.id)
    context = desk.hub.app.state.hub
    jobs.sweep(context)
    scheduler_signals.wait()
    assert model_retry.catch_up(context) == 0
    assert [len(mains(desk, task)) for task in tasks] == [1] * count
    assert [desk.task(task)["state"] for task in tasks] == ["failed"] * count
    assert marks(desk) == []
    no_worker(monkeypatch)
    desk.hub.clock.advance(1)
    put_credential(desk, uuid7(), 1)
    scheduler_signals.wait()
    jobs.sweep(context)
    scheduler_signals.wait()
    assert all(continued(desk, task) for task in tasks)
    assert marks(desk) == [(desk.scene.writer.id, False, 0)]


def test_a_task_whose_attempt_fails_on_the_worker_does_not_stop_the_others(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, cursor: None
) -> None:
    """One task's transaction raises on the worker: it is logged and the worker goes on with the next task; the job
    creates the failed one's attempt at its next run."""
    count = model_retry.IN_REQUEST + 2
    tasks = [failed(desk)[0] for _ in range(count)]
    broken, real = tasks[model_retry.IN_REQUEST], taskstate.lock_task

    def lock(connection: Any, task_id: Any) -> Any:
        if str(task_id) == broken:
            raise RuntimeError("deadlock detected")
        return real(connection, task_id)

    monkeypatch.setattr(model_retry, "lock_task", lock)
    desk.hub.clock.advance(1)
    with caplog.at_level(logging.ERROR, logger="agent_hub.sessions.model_retry"):
        put_credential(desk, uuid7(), 1)
        scheduler_signals.wait()
    assert f"model_retry_failed owner_id={desk.scene.writer.id} task_id={broken}" in caplog.text
    assert [continued(desk, task) for task in tasks] == [True] * model_retry.IN_REQUEST + [False, True]
    assert desk.task(broken)["state"] == "failed"
    # the failed task keeps the mark open for the job, which retries it once its back-off is over
    assert marks(desk) == [(desk.scene.writer.id, True, 0)]
    monkeypatch.setattr(model_retry, "lock_task", real)
    assert model_retry.catch_up(desk.hub.app.state.hub) == 0
    later(desk, model_retry.RETRY_BACKOFF.total_seconds())
    assert model_retry.catch_up(desk.hub.app.state.hub) == 1
    scheduler_signals.wait()
    assert all(continued(desk, task) for task in tasks)
    assert marks(desk) == [(desk.scene.writer.id, False, 0)]


def test_the_job_passes_over_a_task_the_rules_refuse_and_an_attempt_that_failed_again(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, cursor: None
) -> None:
    """The job continues a marked owner's tasks: a task whose attempt the rules refuse (its prompt counts as delivered)
    is passed over and never keeps the mark open; an attempt that failed again for the same reason was created after
    the marked write and waits for the next write (ADR-079 section 4), which starts exactly one more."""
    no_worker(monkeypatch)
    found = sorted(failed(desk) for _ in range(model_retry.IN_REQUEST + 2))
    refused, due = found[0], found[1]
    desk.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)"
        " SELECT %s, max(seq) + 1, 'working', now(), now() FROM hub.session_transition WHERE session_id = %s",
        refused[1],
        refused[1],
    )
    # the write leaves every task to the worker, which never runs: the job alone continues them
    monkeypatch.setattr(model_retry, "IN_REQUEST", 0)
    record = uuid7()
    desk.hub.clock.advance(1)
    put_credential(desk, record, 1)
    scheduler_signals.wait()
    assert marks(desk) == [(desk.scene.writer.id, True, 0)]
    context = desk.hub.app.state.hub
    assert model_retry.catch_up(context) == len(found) - 1
    scheduler_signals.wait()
    assert marks(desk) == [(desk.scene.writer.id, False, 0)]
    assert all(continued(desk, task) for task, _first in found[1:])
    assert not continued(desk, refused[0])
    # the attempt of `due` ends failed for the same reason (written as data: the platform's own attempts of HOT-51 gave
    # up): it was created after the marked write, so it waits for the next write
    attempt = mains(desk, due[0])[1][0]
    ended = "UPDATE hub.{} SET state = 'failed', state_reason = %s WHERE id = %s"
    desk.execute(ended.format("session"), model_retry.REASON, attempt)
    desk.execute(ended.format("task"), model_retry.REASON, due[0])
    assert [model_retry.catch_up(context) for _ in range(3)] == [0, 0, 0]
    assert len(mains(desk, due[0])) == 2
    assert len(mains(desk, refused[0])) == 1
    # the next write marks again and gives `due` exactly one more attempt
    desk.hub.clock.advance(1)
    put_credential(desk, record, 2)
    scheduler_signals.wait()
    assert marks(desk) == [(desk.scene.writer.id, True, 1)]
    assert model_retry.catch_up(context) == 1
    scheduler_signals.wait()
    assert len(mains(desk, due[0])) == 3
    assert marks(desk) == [(desk.scene.writer.id, False, 1)]
    assert model_retry.catch_up(context) == 0


def test_the_job_reads_a_bounded_batch_of_marks_from_its_cursor(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """A pass reads at most `CATCH_UP_BATCH` open marks after its cursor, in the order of their owners, so an owner
    whose task keeps failing never keeps the others waiting; done marks are not read again."""
    monkeypatch.setattr(model_retry, "CATCH_UP_BATCH", 2)
    monkeypatch.setattr(model_retry._Cursor, "last", model_retry._FIRST)
    owners = sorted(str(uuid7()) for _ in range(3))
    for owner in owners:
        desk.execute("INSERT INTO hub.model_retry_due (owner_id, written_at) VALUES (%s, %s)", owner, desk.hub.clock())
    seen: list[str] = []
    real = model_retry.continue_later

    def spy(context: Any, owner: UUID) -> int:
        seen.append(str(owner))
        return real(context, owner)

    monkeypatch.setattr(model_retry, "continue_later", spy)
    context = desk.hub.app.state.hub
    assert model_retry.catch_up(context) == 0
    assert seen == owners[:2]
    assert model_retry._Cursor.last == UUID(owners[1])
    assert model_retry.catch_up(context) == 0
    assert seen == owners
    assert model_retry._Cursor.last == model_retry._FIRST
    # an owner without due tasks: its mark is done, and the next pass reads none
    assert [is_open for _owner, is_open, _writes in marks(desk)] == [False] * 3
    assert model_retry.catch_up(context) == 0
    assert seen == owners


def refuse(desk: Desk, session: str) -> None:
    """The rules refuse the attempt after `session`: its prompt counts as delivered (a `working` transition)."""
    desk.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)"
        " SELECT %s, max(seq) + 1, 'working', now(), now() FROM hub.session_transition WHERE session_id = %s",
        session,
        session,
    )


def cursor_of(desk: Desk) -> tuple[bool, int, str, tuple[str, ...]]:
    """`(open, writes, after_id, raised_ids)` of the owner's mark."""
    [(done, writes, after, raised)] = desk.rows(
        "SELECT done_at, writes, after_id::text, raised_ids::text[] FROM hub.model_retry_due WHERE owner_id = %s",
        desk.scene.writer.id,
    )
    return done is None, int(writes), str(after), tuple(raised)


def backoff_of(desk: Desk) -> tuple[int, Any]:
    """`(failures, due_at)` of the owner's mark."""
    [(failures, due)] = desk.rows(
        "SELECT failures, due_at FROM hub.model_retry_due WHERE owner_id = %s", desk.scene.writer.id
    )
    return int(failures), due


START = str(UUID(int=0))
"""`after_id` of a mark whose cursor is at the start."""


def test_the_worker_continues_a_bounded_batch_per_pass_from_the_marks_cursor(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 1 of Review 1 at 30a48f7: one pass of the worker reads at most `RETRY_BATCH + 1` of the owner's due tasks
    from the mark's cursor and continues at most `RETRY_BATCH`; while more remain it moves the cursor past the last one
    and queues the owner again, so the tasks the rules refuse never hold the others back and no pass grows with the
    owner's tasks. The last pass marks the row done."""
    monkeypatch.setattr(model_retry, "RETRY_BATCH", 2)
    monkeypatch.setattr(model_retry, "IN_REQUEST", 0)
    found = [failed(desk) for _ in range(5)]  # oldest failure first: the order of `DUE_SQL`
    for _task, session in found[:3]:
        refuse(desk, session)
    passes: list[int] = []
    attempts: list[str] = []
    real_attempt, real_pass = model_retry._attempt, model_retry.continue_later

    def attempt(context: Any, owner: UUID, task_id: UUID, session_id: UUID) -> int | None:
        attempts.append(str(task_id))
        return real_attempt(context, owner, task_id, session_id)

    def one_pass(context: Any, owner: UUID) -> int:
        before = len(attempts)
        created = real_pass(context, owner)
        passes.append(len(attempts) - before)
        return created

    monkeypatch.setattr(model_retry, "_attempt", attempt)
    monkeypatch.setattr(model_retry, "continue_later", one_pass)
    desk.hub.clock.advance(1)
    put_credential(desk, uuid7(), 1)
    scheduler_signals.wait()
    # three passes of the worker, at most two tasks each, every task once, oldest failure first
    assert passes == [2, 2, 1]
    assert attempts == [task for task, _session in found]
    assert [continued(desk, task) for task, _session in found] == [False] * 3 + [True] * 2
    # the cursor stays past the last task read
    assert cursor_of(desk) == (False, 0, found[4][0], ())


def test_a_write_during_a_pass_keeps_the_mark_open_from_the_start(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The race safety of the mark across bounded passes: a pass moves the cursor and closes the mark only while
    `writes` is the one it read. A write during a pass resets the cursor itself, and the pass then changes nothing; the
    next passes go through every task again from the start until none remains."""
    monkeypatch.setattr(model_retry, "RETRY_BATCH", 2)
    monkeypatch.setattr(model_retry, "IN_REQUEST", 0)
    no_worker(monkeypatch)
    owner = UUID(desk.scene.writer.id)
    context = desk.hub.app.state.hub
    found = [failed(desk) for _ in range(5)]
    for _task, session in found[:3]:
        refuse(desk, session)
    desk.hub.clock.advance(1)
    record = uuid7()
    put_credential(desk, record, 1)
    scheduler_signals.wait()
    assert cursor_of(desk) == (True, 0, START, ())
    # a first pass: the two oldest are refused, the cursor moves past the second
    assert model_retry.continue_later(context, owner) == 0
    assert cursor_of(desk) == (True, 0, found[1][0], ())
    # a second write resets the cursor (it continues nothing itself: IN_REQUEST 0)
    desk.hub.clock.advance(1)
    put_credential(desk, record, 2)
    scheduler_signals.wait()
    assert cursor_of(desk) == (True, 1, START, ())
    # a third write lands during the next pass: the pass moves nothing, the mark stays open at the start
    real = model_retry._attempt

    def written(context: Any, owner: UUID, task_id: UUID, session_id: UUID) -> int | None:
        with desk.hub.pool.connection() as connection:
            connection.execute(model_retry.MARK_SQL, (owner, desk.hub.clock()))
        monkeypatch.setattr(model_retry, "_attempt", real)
        return real(context, owner, task_id, session_id)

    monkeypatch.setattr(model_retry, "_attempt", written)
    assert model_retry.continue_later(context, owner) == 0
    assert cursor_of(desk) == (True, 2, START, ())
    # the next passes go from the start: two refused, one refused and one continued, the last continued and done
    assert [model_retry.continue_later(context, owner) for _ in range(3)] == [0, 1, 1]
    assert cursor_of(desk) == (False, 2, found[4][0], ())
    scheduler_signals.wait()  # the placements the attempts queued
    assert [continued(desk, task) for task, _session in found] == [False] * 3 + [True] * 2


def later(desk: Desk, seconds: float) -> None:
    """The clock `seconds` on (a back-off), both devices still connected with a fresh heartbeat."""
    desk.hub.clock.advance(seconds)
    desk.online(desk.scene.device)
    desk.online(desk.scene.other_device)


def raising(monkeypatch: pytest.MonkeyPatch, broken: str) -> None:
    """The transaction of every attempt of the task `broken` raises (its task lock)."""
    real = taskstate.lock_task

    def lock(connection: Any, task_id: Any) -> Any:
        if str(task_id) == broken:
            raise RuntimeError("deadlock detected")
        return real(connection, task_id)

    monkeypatch.setattr(model_retry, "lock_task", lock)


def spied(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The task of every attempt `continue_later` tries from now on, in order."""
    attempts: list[str] = []
    real = model_retry._attempt

    def attempt(context: Any, owner: UUID, task_id: UUID, session_id: UUID) -> int | None:
        attempts.append(str(task_id))
        return real(context, owner, task_id, session_id)

    monkeypatch.setattr(model_retry, "_attempt", attempt)
    return attempts


def test_a_task_whose_attempt_keeps_raising_is_retried_alone_with_a_back_off(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, cursor: None
) -> None:
    """Defect of Review 1 at 8c3b007: a task whose attempt raises on every try no longer reopens the walk from the
    start. The walk goes on past it and remembers it (`raised_ids`), the cursor stays where it is, and once no task
    remains the mark waits `RETRY_BACKOFF`: the job's runs during the back-off try nothing, each retry tries the raising
    task alone and doubles the wait (`failures`, `due_at`), and after `MAX_RETRIES` retries it is given up and the mark
    done, without a second walk over the owner's other tasks. A new write resets the mark."""
    monkeypatch.setattr(model_retry, "RETRY_BATCH", 2)
    monkeypatch.setattr(model_retry, "IN_REQUEST", 0)
    no_worker(monkeypatch)
    owner = UUID(desk.scene.writer.id)
    context = desk.hub.app.state.hub
    found = [failed(desk) for _ in range(5)]
    for _task, session in found[2:4]:
        refuse(desk, session)
    broken = found[0][0]
    raising(monkeypatch, broken)
    attempts = spied(monkeypatch)
    record = uuid7()
    desk.hub.clock.advance(1)
    put_credential(desk, record, 1)
    scheduler_signals.wait()
    with caplog.at_level(logging.ERROR, logger="agent_hub.sessions.model_retry"):
        # the walk: the raising task, then the others, every one once
        assert [model_retry.continue_later(context, owner) for _ in range(3)] == [1, 0, 1]
        assert attempts == [task for task, _session in found]
        assert cursor_of(desk) == (True, 0, found[4][0], (broken,))
        assert backoff_of(desk) == (0, desk.hub.clock() + model_retry.RETRY_BACKOFF)
        del attempts[:]
        # during the back-off the job's runs try nothing
        assert model_retry.catch_up(context) == 0
        later(desk, model_retry.RETRY_BACKOFF.total_seconds() - 1)
        assert model_retry.catch_up(context) == 0
        assert attempts == []
        # each retry tries the raising task alone and doubles the wait
        later(desk, 1)
        assert model_retry.catch_up(context) == 0
        assert attempts == [broken]
        assert backoff_of(desk) == (1, desk.hub.clock() + 2 * model_retry.RETRY_BACKOFF)
        later(desk, 2 * model_retry.RETRY_BACKOFF.total_seconds())
        assert model_retry.catch_up(context) == 0
        assert backoff_of(desk) == (2, desk.hub.clock() + 4 * model_retry.RETRY_BACKOFF)
        assert cursor_of(desk) == (True, 0, found[4][0], (broken,))
        # the last retry gives it up; the walk goes on from the cursor, finds nothing after it, and the mark is done
        later(desk, 4 * model_retry.RETRY_BACKOFF.total_seconds())
        assert model_retry.catch_up(context) == 0
        assert cursor_of(desk) == (True, 0, found[4][0], ())
        assert backoff_of(desk) == (0, None)
        assert model_retry.catch_up(context) == 0
    assert attempts == [broken] * model_retry.MAX_RETRIES
    assert f"model_retry_gave_up owner_id={owner} task_ids={broken}" in caplog.text
    assert cursor_of(desk) == (False, 0, found[4][0], ())
    assert model_retry.catch_up(context) == 0
    _rewritten(desk, monkeypatch, record, found)


def _rewritten(desk: Desk, monkeypatch: pytest.MonkeyPatch, record: str, found: list[tuple[str, str]]) -> None:
    """A new write resets the mark: the task whose attempt raised, its lock working again, is continued with the
    refused ones passed over."""
    owner = UUID(desk.scene.writer.id)
    context = desk.hub.app.state.hub
    monkeypatch.setattr(model_retry, "lock_task", taskstate.lock_task)
    desk.hub.clock.advance(1)
    put_credential(desk, record, 2)
    scheduler_signals.wait()
    assert cursor_of(desk) == (True, 1, START, ())
    assert backoff_of(desk) == (0, None)
    assert [model_retry.continue_later(context, owner) for _ in range(2)] == [1, 0]
    assert cursor_of(desk) == (False, 1, found[3][0], ())
    scheduler_signals.wait()  # the placements the attempts queued
    assert [continued(desk, task) for task, _session in found] == [True, True, False, False, True]


def test_a_full_list_of_raising_tasks_stops_the_walk_until_the_back_off(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Every attempt raises (the database fails): once `RAISED_MAX` tasks raised, the walk stops with its cursor where
    it is and waits for the back-off, so a failure of every attempt costs no walk over the owner's other tasks; a retry
    whose tasks no longer raise lets the walk go on from the cursor."""
    monkeypatch.setattr(model_retry, "RETRY_BATCH", 1)
    monkeypatch.setattr(model_retry, "RAISED_MAX", 2)
    monkeypatch.setattr(model_retry, "IN_REQUEST", 0)
    owner = UUID(desk.scene.writer.id)
    context = desk.hub.app.state.hub
    found = [failed(desk) for _ in range(4)]
    real = taskstate.lock_task

    def lock(connection: Any, task_id: Any) -> Any:
        raise RuntimeError("database gone")

    monkeypatch.setattr(model_retry, "lock_task", lock)
    attempts = spied(monkeypatch)
    desk.hub.clock.advance(1)
    with caplog.at_level(logging.ERROR, logger="agent_hub.sessions.model_retry"):
        put_credential(desk, uuid7(), 1)
        scheduler_signals.wait()  # the worker walks until the list is full
    assert attempts == [found[0][0], found[1][0]]
    assert cursor_of(desk) == (True, 0, found[1][0], tuple(sorted([found[0][0], found[1][0]])))
    assert backoff_of(desk) == (0, desk.hub.clock() + model_retry.RETRY_BACKOFF)
    monkeypatch.setattr(model_retry, "lock_task", real)
    later(desk, model_retry.RETRY_BACKOFF.total_seconds())
    # the retry continues both and queues the walk, which continues the rest and closes the mark
    assert model_retry.continue_later(context, owner) == 2
    scheduler_signals.wait()
    assert all(continued(desk, task) for task, _session in found)
    assert cursor_of(desk) == (False, 0, found[3][0], ())


def test_a_write_during_a_retry_keeps_the_mark_the_write_reset(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The race safety of the retry: it changes the mark only while `writes` is the one it read, so a write during it
    keeps its reset - the cursor at the start, no raised task, no back-off."""
    monkeypatch.setattr(model_retry, "IN_REQUEST", 0)
    no_worker(monkeypatch)
    owner = UUID(desk.scene.writer.id)
    context = desk.hub.app.state.hub
    found = [failed(desk) for _ in range(2)]
    broken = found[0][0]
    raising(monkeypatch, broken)
    desk.hub.clock.advance(1)
    put_credential(desk, uuid7(), 1)
    scheduler_signals.wait()
    assert model_retry.continue_later(context, owner) == 1
    assert cursor_of(desk) == (True, 0, found[1][0], (broken,))
    real = model_retry._attempt

    def written(context: Any, owner: UUID, task_id: UUID, session_id: UUID) -> int | None:
        desk.execute(model_retry.MARK_SQL, owner, desk.hub.clock())
        return real(context, owner, task_id, session_id)

    monkeypatch.setattr(model_retry, "_attempt", written)
    later(desk, model_retry.RETRY_BACKOFF.total_seconds())
    assert model_retry.continue_later(context, owner) == 0
    assert cursor_of(desk) == (True, 1, START, ())
    assert backoff_of(desk) == (0, None)


def test_the_cursor_only_moves_forward(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Hint 2 of Review 1 at 8c3b007: a pass of the job and one of the worker overlap; the slower one read the cursor
    before the other moved it on, and its update never moves the cursor back."""
    monkeypatch.setattr(model_retry, "RETRY_BATCH", 2)
    monkeypatch.setattr(model_retry, "IN_REQUEST", 0)
    no_worker(monkeypatch)
    owner = UUID(desk.scene.writer.id)
    context = desk.hub.app.state.hub
    found = [failed(desk) for _ in range(5)]
    desk.hub.clock.advance(1)
    put_credential(desk, uuid7(), 1)
    scheduler_signals.wait()
    real = model_retry._attempt
    overlapping: list[int] = []

    def overlapped(context: Any, owner: UUID, task_id: UUID, session_id: UUID) -> int | None:
        monkeypatch.setattr(model_retry, "_attempt", real)
        # the other pass runs twice meanwhile: the same two tasks first, then the next two
        overlapping.extend(model_retry.continue_later(context, owner) for _ in range(2))
        return real(context, owner, task_id, session_id)

    monkeypatch.setattr(model_retry, "_attempt", overlapped)
    # the slower pass finds its two tasks continued by the other, and leaves the cursor past the fourth
    assert model_retry.continue_later(context, owner) == 0
    assert overlapping == [2, 2]
    assert cursor_of(desk) == (True, 0, found[3][0], ())
    assert model_retry.continue_later(context, owner) == 1
    assert cursor_of(desk) == (False, 0, found[4][0], ())
    scheduler_signals.wait()  # the placements the attempts queued
    assert all(continued(desk, task) for task, _session in found)


def test_an_attempt_created_after_the_marked_write_is_passed_over(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """A task whose newest main session was created after the marked write (an attempt that failed again for the same
    reason) is passed over without a transaction of its own and keeps no mark open."""
    monkeypatch.setattr(model_retry, "IN_REQUEST", 0)
    no_worker(monkeypatch)
    owner = UUID(desk.scene.writer.id)
    context = desk.hub.app.state.hub
    found = [failed(desk) for _ in range(2)]
    desk.hub.clock.advance(1)
    put_credential(desk, uuid7(), 1)
    scheduler_signals.wait()
    assert model_retry.continue_later(context, owner) == 2
    scheduler_signals.wait()  # the placements the attempts queued
    assert all(continued(desk, task) for task, _session in found)
    # the attempt fails again for the same reason (written as data), and the mark is open again from the start
    late = found[1][0]
    ended = "UPDATE hub.{} SET state = 'failed', state_reason = %s WHERE id = %s"
    desk.execute(ended.format("session"), model_retry.REASON, mains(desk, late)[1][0])
    desk.execute(ended.format("task"), model_retry.REASON, late)
    desk.execute(
        "UPDATE hub.model_retry_due SET done_at = NULL, after_at = DEFAULT, after_id = DEFAULT WHERE owner_id = %s",
        owner,
    )
    passed: list[str] = []
    monkeypatch.setattr(model_retry, "_attempt", lambda *args: passed.append(str(args[2])))
    assert model_retry.continue_later(context, owner) == 0
    assert passed == []
    assert cursor_of(desk) == (False, 0, late, ())
    assert len(mains(desk, late)) == 2


def test_the_reads_of_the_owners_failed_tasks_take_the_partial_index(desk: Desk) -> None:
    """`FAILED_SQL` and `DUE_SQL` name the state and the reason as constants, so even a prepared statement's generic
    plan reads `task_model_access_failed` (hub migration `20261224160513_task_model_access_failed`) and none of the
    owner's other tasks; the job's read of the marks takes `model_retry_due_open`."""
    task, _session = failed(desk)
    owner = desk.scene.writer.id
    with desk.hub.pool.connection() as connection:
        # a retry reads only the tasks that raised, by their primary key (defect of Review 1 at 8c3b007)
        raised_plan = _generic_plan(connection, model_retry.RAISED_SQL, (([task], "uuid[]"), (owner, "uuid")))
        plans = [
            _generic_plan(connection, model_retry.FAILED_SQL, ((owner, "uuid"), (model_retry.IN_REQUEST + 1, "int"))),
            _generic_plan(
                connection, model_retry.DUE_SQL, ((owner, "uuid"), (owner, "uuid"), (owner, "uuid"), (21, "int"))
            ),
        ]
        marks_plan = _generic_plan(connection, model_retry.CATCH_UP_SQL, ((model_retry._FIRST, "uuid"), (20, "int")))
    assert all("task_model_access_failed" in plan for plan in plans), plans
    # the cursor of `DUE_SQL` is a condition of the index scan, so the read starts at it (finding 1 at 30a48f7)
    assert any("Index Cond" in line and "state_at" in line for line in plans[1].splitlines()), plans[1]
    assert "model_retry_due_open" in marks_plan, marks_plan
    assert "task_pkey" in raised_plan, raised_plan


def waiting_notices(desk: Desk) -> list[tuple[str, str]]:
    """`(recipient, prompt event)` of every `prompt.waiting_for_device` row, oldest first."""
    found = desk.rows(
        "SELECT recipient_id::text, ref FROM hub.notification WHERE kind = 'prompt.waiting_for_device'"
        " ORDER BY created_at, ref"
    )
    return [(str(recipient), str(ref)) for recipient, ref in found]


def ended(desk: Desk, session: str) -> None:
    """The placed main session `session` ended by its device before it delivered a prompt: the next prompt creates a
    new main session (no session is carried over)."""
    on = desk.scene.device if device_of(desk, session) == desk.scene.device.id else desk.scene.other_device
    desk.walk(session, "vm_assigning", device=on)
    desk.hub.clock.advance(1)
    desk.transition(session, "stopped", device=on)


def test_a_new_task_leaves_its_main_session_for_the_worker(desk: Desk, published: MemoryPublisher) -> None:
    """ADR-2431 decision 9 as amended: the request answers the task `scheduling` without a reason and its main session
    without a device; nothing is placed and no device is told before the worker ran; then the session is placed, its
    device gets `session.start` and the task is `starting`, as the request did before."""
    published.clear()
    with held():
        response = desk.create(desk.scene.writer)
        assert response.status_code == 200, response.text
        body = response.json()
        task, session = body["task"]["task_id"], body["session"]["session_id"]
        assert (body["task"]["state"], body["task"]["state_reason"]) == ("scheduling", None)
        assert (body["session"]["state"], body["session"]["device_id"]) == ("requested", None)
        assert device_of(desk, session) is None
        assert hints(published, kind="session.start") == []
    assert device_of(desk, session) in {desk.scene.device.id, desk.scene.other_device.id}
    assert [hint["session_id"] for hint in hints(published, kind="session.start")] == [session]
    assert desk.task(task)["state"] == "starting"


def test_a_follow_up_leaves_its_new_main_session_for_the_worker(desk: Desk, published: MemoryPublisher) -> None:
    """A follow-up after the main session ended: the request routes the prompt to a new main session that waits without
    a device; the worker places it right after the answer."""
    task, first = desk.started()
    ended(desk, first)
    published.clear()
    with held():
        response = desk.prompt(desk.scene.writer, task)
        assert response.status_code == 200, response.text
        session = response.json()["session_id"]
        assert session != first
        assert device_of(desk, session) is None
        assert (desk.task(task)["state"], desk.task(task)["state_reason"]) == ("scheduling", None)
        assert hints(published, kind="session.start") == []
    assert device_of(desk, session) in {desk.scene.device.id, desk.scene.other_device.id}
    assert [hint["session_id"] for hint in hints(published, kind="session.start")] == [session]
    assert desk.task(task)["state"] == "starting"


def test_the_worker_places_a_new_task_on_the_operators_chosen_device(desk: Desk, fleet: Fleet) -> None:
    """The chosen device of a `POST /v1/tasks` (an operator's preference, rule E-78 point 6) is checked in the request
    and stored with the task; the worker places the session there, as the request's own placement did."""
    grant_operator(desk, fleet, desk.scene.writer)
    scheduler_signals.wait()
    writer = desk.scene.writer
    for device in (desk.scene.other_device, desk.scene.device):
        task = str(uuid7())
        body = {
            "task_id": task,
            "wg_id": desk.wg,
            "events": desk.task_events(writer, task, None),
            "placement": {"device_id": device.id},
        }
        response = writer.browser.post("/v1/tasks", json=body)
        assert response.status_code == 200, response.text
        assert device_of(desk, response.json()["session"]["session_id"]) == device.id


def test_a_follow_up_that_waits_for_a_device_tells_its_author(desk: Desk) -> None:
    """The failure the request reported stays visible from the worker: no device is online, so the follow-up's new
    main session waits with a reason of the category `waiting_for_device`, and the prompt's author gets
    `prompt.waiting_for_device` once, as the request gave it before; a new task in the same state notifies nobody (its
    creator sees the reason with the task), as before."""
    writer = desk.scene.writer
    task, first = desk.started()
    ended(desk, first)
    all_offline(desk)
    created, _session = desk.started()
    expected = desk.task(created)["state_reason"]
    assert CATEGORIES.get(expected) == WAITING_FOR_DEVICE
    assert waiting_notices(desk) == []
    event = desk.prompt_event(writer, task)
    with held():
        response = desk.prompt(writer, task, event)
        assert response.status_code == 200, response.text
        assert (desk.task(task)["state"], desk.task(task)["state_reason"]) == ("scheduling", None)
        assert waiting_notices(desk) == []
    assert (desk.task(task)["state"], desk.task(task)["state_reason"]) == ("scheduling", expected)
    assert device_of(desk, response.json()["session_id"]) is None
    assert waiting_notices(desk) == [(writer.id, event["header"]["id"])]
    # a later pass of the job finds the same reason and tells nobody again
    jobs.sweep(desk.hub.app.state.hub)
    scheduler_signals.wait()
    assert waiting_notices(desk) == [(writer.id, event["header"]["id"])]


def captured(desk: Desk) -> str:
    """A task captured without an agent (only its `task.meta`, ADR-107): it has no main session before its first
    prompt."""
    writer, task = desk.scene.writer, str(uuid7())
    events = desk.task_events(writer, task)[:1]
    response = writer.browser.post("/v1/tasks", json={"task_id": task, "wg_id": desk.wg, "events": events})
    assert response.status_code == 200, response.text
    assert response.json()["session"] is None
    return task


def test_a_captured_tasks_first_prompt_that_waits_for_a_device_tells_its_author(desk: Desk) -> None:
    """Finding 1 of Review 2 of #2763: the first prompt of a captured task creates the task's first main session, so
    there is no main session before it; when no device is online, the worker leaves it waiting and tells the prompt's
    author once, as the request did before ADR-2431 decision 9 was amended; a later pass of the job tells nobody
    again."""
    writer = desk.scene.writer
    all_offline(desk)
    task = captured(desk)
    desk.hub.clock.advance(1)  # the first prompt comes with a later request, as the hub's clock is in production
    event = desk.prompt_event(writer, task)
    with held():
        response = desk.prompt(writer, task, event)
        assert response.status_code == 200, response.text
        assert waiting_notices(desk) == []
    session = response.json()["session_id"]
    assert device_of(desk, session) is None
    assert CATEGORIES.get(desk.task(task)["state_reason"]) == WAITING_FOR_DEVICE
    assert waiting_notices(desk) == [(writer.id, event["header"]["id"])]
    jobs.sweep(desk.hub.app.state.hub)
    scheduler_signals.wait()
    assert waiting_notices(desk) == [(writer.id, event["header"]["id"])]


def test_every_follow_up_before_the_placement_tells_its_author_once(desk: Desk) -> None:
    """Finding 2 of Review 2 of #2763: two follow-ups of two authors after the main session ended, both before the
    worker decided (it is held, and no device is online): the first creates the new main session, the second reaches
    it while the task shows no waiting reason yet, so its request tells nobody; the worker that leaves the session
    waiting tells both authors, each once, and a later pass of the job tells nobody again."""
    writer, admin = desk.scene.writer, desk.scene.admin
    task, first = desk.started()
    ended(desk, first)
    all_offline(desk)
    events = [desk.prompt_event(writer, task), desk.prompt_event(admin, task)]
    with held():
        sessions = []
        for author, event in zip((writer, admin), events, strict=True):
            response = desk.prompt(author, task, event)
            assert response.status_code == 200, response.text
            sessions.append(response.json()["session_id"])
        assert sessions[0] == sessions[1] != first
        assert waiting_notices(desk) == []
    assert device_of(desk, sessions[0]) is None
    assert CATEGORIES.get(desk.task(task)["state_reason"]) == WAITING_FOR_DEVICE
    expected = sorted([(writer.id, events[0]["header"]["id"]), (admin.id, events[1]["header"]["id"])])
    assert sorted(waiting_notices(desk)) == expected
    jobs.sweep(desk.hub.app.state.hub)
    scheduler_signals.wait()
    assert sorted(waiting_notices(desk)) == expected


def test_a_main_session_whose_worker_never_ran_is_placed_by_the_job(desk: Desk, published: MemoryPublisher) -> None:
    """The hub process ends between the answer and the worker (its queue lives in memory, so the queued placement is
    lost): the new task's main session and a follow-up's stay waiting without a reason; the job `scheduler.reschedule`
    (every 15 s, also right after a start) places both, from the waiting sessions themselves."""
    task, first = desk.started()
    ended(desk, first)
    with pytest.MonkeyPatch.context() as lost:
        lost.setattr(scheduler_signals, "_queue", lambda *_args: None)  # nothing reaches the worker any more
        created, session = desk.started()
        response = desk.prompt(desk.scene.writer, task)
        assert response.status_code == 200, response.text
        follow_up = response.json()["session_id"]
        scheduler_signals.wait()
        assert (device_of(desk, session), device_of(desk, follow_up)) == (None, None)
        for waiting in (created, task):
            assert (desk.task(waiting)["state"], desk.task(waiting)["state_reason"]) == ("scheduling", None)
    # a new hub process: its job runs
    published.clear()
    assert jobs.sweep(desk.hub.app.state.hub) >= 2
    scheduler_signals.wait()
    assert device_of(desk, session) is not None
    assert device_of(desk, follow_up) is not None
    assert {hint["session_id"] for hint in hints(published, kind="session.start")} == {session, follow_up}
    assert desk.task(created)["state"] == "starting"
    assert desk.task(task)["state"] == "starting"


CHOSEN = "claude-opus-4-8"
"""The model the owner chooses for a task whose start waits on a device without `task.model`."""


def outdated_start(desk: Desk, *, capable: bool = True) -> tuple[str, str]:
    """A task and its main session, placed on the scene's other device, which has not announced `task.model`, its
    start not seen; the scene's device runs a chosen model (`capable`) or does not either."""
    current, old = desk.scene.device, desk.scene.other_device
    desk.execute("UPDATE hub.device SET features = '{}' WHERE id = ANY(%s::uuid[])", [current.id, old.id])
    if capable:
        desk.execute("UPDATE hub.device SET features = '{task.model}' WHERE id = %s", current.id)
    desk.online(old, load=(1, 1))
    desk.online(current, load=(90, 20))
    task, session = desk.started()
    assert device_of(desk, session) == old.id
    return task, session


def choose_model(desk: Desk, task: str) -> None:
    response = desk.scene.writer.browser.put(f"/v1/tasks/{task}/model", json={"model_id": CHOSEN})
    assert response.status_code == 200, response.text


def successor_of(desk: Desk, task: str, ended_start: str) -> tuple[str, str | None]:
    """The one successor of the start the model choice ended, and its device."""
    first, second = mains(desk, task)
    assert (first[0], first[1]) == (ended_start, "failed")
    assert (second[1], second[3]) == ("requested", "model_outdated")
    return second[0], second[2]


def test_a_model_choice_leaves_the_successor_for_the_worker(
    desk: Desk, published: MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The start on the device without `task.model` is ended and its successor created waiting, the task `scheduling`
    without a reason ("queued"); neither decides a placement (`load.decide` never runs). The scheduler's worker places
    the successor on the device that runs the model, with one `session.start`."""
    task, session = outdated_start(desk)
    published.clear()

    def decided(*_args: Any, **_options: Any) -> Any:
        raise AssertionError("nothing but the scheduler's worker decides the placement")

    with held():
        with monkeypatch.context() as request:
            request.setattr(load, "decide", decided)
            choose_model(desk, task)
        successor, device = successor_of(desk, task, session)
        assert device is None
        assert (desk.task(task)["state"], desk.task(task)["state_reason"]) == ("scheduling", None)
        assert hints(published, kind="session.start") == []
    assert successor_of(desk, task, session) == (successor, desk.scene.device.id)
    assert [hint["session_id"] for hint in hints(published, kind="session.start")] == [successor]
    assert desk.task(task)["state"] == "starting"


def test_a_model_choice_without_a_device_that_runs_it_shows_the_reason(desk: Desk) -> None:
    """The failure stays visible: no device runs the model, so the worker leaves the successor waiting and the task
    shows `device_outdated`, as the request did."""
    task, session = outdated_start(desk, capable=False)
    with held():
        choose_model(desk, task)
        assert (desk.task(task)["state"], desk.task(task)["state_reason"]) == ("scheduling", None)
    assert (desk.task(task)["state"], desk.task(task)["state_reason"]) == ("scheduling", "device_outdated")
    assert successor_of(desk, task, session)[1] is None


def test_the_successor_of_a_model_choice_whose_worker_never_ran_is_placed_by_the_job(desk: Desk) -> None:
    """The hub process ends between the answer and the worker: the successor waits, and the job places it."""
    task, session = outdated_start(desk)
    with pytest.MonkeyPatch.context() as lost:
        lost.setattr(scheduler_signals, "_queue", lambda *_args: None)  # nothing reaches the worker any more
        choose_model(desk, task)
        scheduler_signals.wait()
        assert successor_of(desk, task, session)[1] is None
    assert jobs.sweep(desk.hub.app.state.hub) >= 1
    scheduler_signals.wait()
    assert successor_of(desk, task, session)[1] == desk.scene.device.id
    assert desk.task(task)["state"] == "starting"


class Lost:
    """A notification worker whose hub process ended before it ran: queued work is gone."""

    def queue(self, _work: Any) -> None:
        """Nothing runs."""


def open_decisions(desk: Desk) -> int:
    """The owner's changes the hub has not acted on yet, as `GET /v1/me` serves them (`access_decisions`)."""
    response = desk.scene.writer.browser.get("/v1/me")
    assert response.status_code == 200, response.text
    return int(response.json()["access_decisions"]["pending"])


def test_a_model_choice_answers_before_the_start_is_ended_and_the_job_ends_it(
    desk: Desk, published: MemoryPublisher
) -> None:
    """The request stores the model and its open row and ends no start itself; the outdated device gets no hint while
    its start still stands. The hub process ends before the worker ran: `GET /v1/me` counts the open change, and the job
    `models.access_pending` ends the start and creates the successor, which is then placed."""
    task, session = outdated_start(desk)
    published.clear()
    with pytest.MonkeyPatch.context() as lost:
        lost.setattr(pending, "worker", Lost())
        choose_model(desk, task)
        scheduler_signals.wait()
    assert desk.rows("SELECT model_id FROM hub.task WHERE id = %s", task) == [(CHOSEN,)]
    assert [(found[0], found[1]) for found in mains(desk, task)] == [(session, "requested")]
    assert hints(published, kind="reconcile") == []
    assert open_decisions(desk) == 1
    later(desk, pending.GRACE_SECONDS + 1)
    assert pending.left_over(desk.hub.app.state.hub) == 1
    scheduler_signals.wait()
    assert successor_of(desk, task, session)[1] == desk.scene.device.id
    assert desk.task(task)["state"] == "starting"
    assert open_decisions(desk) == 0


def test_a_model_cleared_before_the_worker_ran_ends_no_start(desk: Desk) -> None:
    """The model is chosen and cleared again before the worker ran: any device may run the task, so the start stays."""
    task, session = outdated_start(desk)
    with pytest.MonkeyPatch.context() as lost:
        lost.setattr(pending, "worker", Lost())
        choose_model(desk, task)
    response = desk.scene.writer.browser.put(f"/v1/tasks/{task}/model", json={"model_id": None})
    assert response.status_code == 200, response.text
    assert [(found[0], found[1]) for found in mains(desk, task)] == [(session, "requested")]
    assert device_of(desk, session) == desk.scene.other_device.id
    assert open_decisions(desk) == 0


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
