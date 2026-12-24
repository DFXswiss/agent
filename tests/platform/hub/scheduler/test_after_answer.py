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

While the worker is held (`held`) the answer and the database show the state before the placement; once it ran, the
sessions are where the in-request path put them, with the same `session.start` hints, and a placement that fails
shows its reason as before. The starts of `POST /v1/device/pr-watch` are tested in
`tests/platform/hub/contexts/test_pr_watch.py`."""

from __future__ import annotations

import logging
import secrets
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto import credential as credential_format
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.scheduler import jobs, load
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.sessions import model_retry, taskstate
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.placement.test_placement import grant_operator
from tests.platform.hub.scheduler.test_capacity_refusal import mains
from tests.platform.hub.sessions.test_overflowed_of import _generic_plan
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
    # the failed task keeps the mark open for the job
    assert marks(desk) == [(desk.scene.writer.id, True, 0)]
    monkeypatch.setattr(model_retry, "lock_task", real)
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


def cursor_of(desk: Desk) -> tuple[bool, int, str, bool]:
    """`(open, writes, after_id, raised)` of the owner's mark."""
    [(done, writes, after, raised)] = desk.rows(
        "SELECT done_at, writes, after_id::text, raised FROM hub.model_retry_due WHERE owner_id = %s",
        desk.scene.writer.id,
    )
    return done is None, int(writes), str(after), bool(raised)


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
    assert cursor_of(desk) == (False, 0, START, False)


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
    assert cursor_of(desk) == (True, 0, START, False)
    # a first pass: the two oldest are refused, the cursor moves past the second
    assert model_retry.continue_later(context, owner) == 0
    assert cursor_of(desk) == (True, 0, found[1][0], False)
    # a second write resets the cursor (it continues nothing itself: IN_REQUEST 0)
    desk.hub.clock.advance(1)
    put_credential(desk, record, 2)
    scheduler_signals.wait()
    assert cursor_of(desk) == (True, 1, START, False)
    # a third write lands during the next pass: the pass moves nothing, the mark stays open at the start
    real = model_retry._attempt

    def written(context: Any, owner: UUID, task_id: UUID, session_id: UUID) -> int | None:
        with desk.hub.pool.connection() as connection:
            connection.execute(model_retry.MARK_SQL, (owner, desk.hub.clock()))
        monkeypatch.setattr(model_retry, "_attempt", real)
        return real(context, owner, task_id, session_id)

    monkeypatch.setattr(model_retry, "_attempt", written)
    assert model_retry.continue_later(context, owner) == 0
    assert cursor_of(desk) == (True, 2, START, False)
    # the next passes go from the start: two refused, one refused and one continued, the last continued and done
    assert [model_retry.continue_later(context, owner) for _ in range(3)] == [0, 1, 1]
    assert cursor_of(desk) == (False, 2, START, False)
    scheduler_signals.wait()  # the placements the attempts queued
    assert [continued(desk, task) for task, _session in found] == [False] * 3 + [True] * 2


def test_a_pass_that_raised_keeps_the_mark_open_across_its_batches(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A task whose attempt raised in an early pass keeps the mark open after the last pass (`raised`), with its cursor
    at the start, so the next pass continues it; a task whose newest main session was created after the marked write
    (an attempt that failed again) is passed over without a transaction of its own."""
    monkeypatch.setattr(model_retry, "RETRY_BATCH", 1)
    monkeypatch.setattr(model_retry, "IN_REQUEST", 0)
    no_worker(monkeypatch)
    owner = UUID(desk.scene.writer.id)
    context = desk.hub.app.state.hub
    found = [failed(desk) for _ in range(2)]
    broken, real = found[0][0], taskstate.lock_task

    def lock(connection: Any, task_id: Any) -> Any:
        if str(task_id) == broken:
            raise RuntimeError("deadlock detected")
        return real(connection, task_id)

    monkeypatch.setattr(model_retry, "lock_task", lock)
    desk.hub.clock.advance(1)
    put_credential(desk, uuid7(), 1)
    scheduler_signals.wait()
    with caplog.at_level(logging.ERROR, logger="agent_hub.sessions.model_retry"):
        assert model_retry.continue_later(context, owner) == 0
    assert cursor_of(desk) == (True, 0, broken, True)
    assert model_retry.continue_later(context, owner) == 1
    assert cursor_of(desk) == (True, 0, START, False)
    monkeypatch.setattr(model_retry, "lock_task", real)
    assert [model_retry.continue_later(context, owner) for _ in range(2)] == [1, 0]
    assert cursor_of(desk) == (False, 0, START, False)
    scheduler_signals.wait()  # the placements the attempts queued
    assert all(continued(desk, task) for task, _session in found)
    # an attempt that failed again for the same reason (written as data) was created after the marked write: with the
    # mark open again it is passed over without a transaction of its own
    late = found[1][0]
    ended = "UPDATE hub.{} SET state = 'failed', state_reason = %s WHERE id = %s"
    desk.execute(ended.format("session"), model_retry.REASON, mains(desk, late)[1][0])
    desk.execute(ended.format("task"), model_retry.REASON, late)
    desk.execute("UPDATE hub.model_retry_due SET done_at = NULL WHERE owner_id = %s", owner)
    passed: list[str] = []
    monkeypatch.setattr(model_retry, "_attempt", lambda *args: passed.append(str(args[2])))
    assert model_retry.continue_later(context, owner) == 0
    assert passed == []
    assert cursor_of(desk) == (False, 0, START, False)
    assert len(mains(desk, late)) == 2


def test_the_reads_of_the_owners_failed_tasks_take_the_partial_index(desk: Desk) -> None:
    """`FAILED_SQL` and `DUE_SQL` name the state and the reason as constants, so even a prepared statement's generic
    plan reads `task_model_access_failed` (hub migration `20261224160513_task_model_access_failed`) and none of the
    owner's other tasks; the job's read of the marks takes `model_retry_due_open`."""
    failed(desk)
    owner = desk.scene.writer.id
    with desk.hub.pool.connection() as connection:
        plans = [
            _generic_plan(connection, model_retry.FAILED_SQL, ((owner, "uuid"), (6, "int"))),
            _generic_plan(
                connection, model_retry.DUE_SQL, ((owner, "uuid"), (owner, "uuid"), (owner, "uuid"), (21, "int"))
            ),
        ]
        marks_plan = _generic_plan(connection, model_retry.CATCH_UP_SQL, ((model_retry._FIRST, "uuid"), (20, "int")))
    assert all("task_model_access_failed" in plan for plan in plans), plans
    # the cursor of `DUE_SQL` is a condition of the index scan, so the read starts at it (finding 1 at 30a48f7)
    assert any("Index Cond" in line and "state_at" in line for line in plans[1].splitlines()), plans[1]
    assert "model_retry_due_open" in marks_plan, marks_plan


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
