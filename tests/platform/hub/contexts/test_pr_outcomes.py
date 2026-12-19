"""U-HUB-tasks (completion, HOT-53): `POST /v1/device/pr-outcomes` - the device reports what became of the pull
requests its sessions opened, and the system books a task whose pull requests all ended and on which no agent works as
completed (`agent_hub.tasks.completion`)."""

from __future__ import annotations

import sys
from typing import Any
from uuid import UUID

import pytest

from agent_hub.central import store as central
from agent_hub.crypto import context
from agent_hub.db import unlocked
from agent_hub.device.access import device_view
from agent_hub.sessions.effects import Effects
from agent_hub.tasks import completion
from agent_hub.tasks import routes as task_routes
from tests.platform.hub.contexts.support import NOT_CONTRACT, WK, Checkpoints, error
from tests.platform.hub.contexts.test_pr_links import OTHER, TAG, sealed
from tests.platform.hub.contexts.test_pr_links import link as person_link
from tests.platform.hub.contexts.test_pr_links import post as link
from tests.platform.hub.merging.test_merge_requests import _while_held as while_held
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import audit_rows

TARGET = "/v1/device/pr-outcomes"
MERGED_AT = "2026-11-30T09:15:00.000Z"


def item(
    session: str, outcome: str = "merged", *, tag: str = TAG, epoch: int = 1, at: str = MERGED_AT
) -> dict[str, Any]:
    return {"session_id": session, "epoch": epoch, "tag": tag, "outcome": outcome, "at": at}


def report(
    checkpoints: Checkpoints, *items: dict[str, Any], device: Actor | None = None, **options: Any
) -> tuple[int, Any]:
    checkpoints.outbox.hub.clock.advance(1)
    return error(checkpoints.client(device).post(TARGET, json={"items": list(items)}, **options))


def idle(checkpoints: Checkpoints, task: str, session: str) -> None:
    """The agent finished its turn: the session and the task are idle (as the device's transition leaves them)."""
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.session SET state = 'idle' WHERE id = %s", session)
    desk.execute("UPDATE hub.task SET state = 'idle' WHERE id = %s", task)


def task_row(checkpoints: Checkpoints, task: str) -> dict[str, Any]:
    response = checkpoints.scene.writer.browser.get(f"/v1/tasks/{task}")
    assert response.status_code == 200, response.text
    return dict(response.json()["task"])


def answer(tag: str, task: str, state: str, waiting: str | None = None, epoch: int = 1) -> dict[str, Any]:
    found: dict[str, Any] = {"task_id": task, "state": state}
    if waiting is not None:
        found["waiting"] = waiting
    return {"epoch": epoch, "tag": tag, "found": True, "task": found}


def test_the_system_books_a_task_whose_pulls_ended(checkpoints: Checkpoints) -> None:
    desk = checkpoints.outbox.desk
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    assert link(checkpoints, session, tag=OTHER)[0] == 200
    # one pull request merged, the other still open: the task waits for it
    assert report(checkpoints, item(session)) == (200, {"items": [answer(TAG, task, "open", "pulls_open")]})
    # both ended, but the agent still works
    assert report(checkpoints, item(session, "closed", tag=OTHER)) == (
        200,
        {"items": [answer(OTHER, task, "open", "agent")]},
    )
    assert task_row(checkpoints, task)["state"] == "working"
    idle(checkpoints, task, session)
    status, body = report(checkpoints, item(session), item(session, "closed", tag=OTHER))
    assert (status, body) == (200, {"items": [answer(TAG, task, "completed"), answer(OTHER, task, "completed")]})
    found = task_row(checkpoints, task)
    assert (found["state"], found["status"], found["completed_by"]) == ("closed", "completed", "system")
    closes = audit_rows(desk, "task.close")
    assert [(row[0], row[3]) for row in closes] == [
        (
            "hub",
            {
                "by": "system",
                "reason": "pulls_done",
                "pulls": 2,
                "epoch": 1,
                "tag": OTHER,
                "outcome": "closed",
                "at": MERGED_AT,
            },
        )
    ]
    # every outcome is audited once, when it changed
    outcomes = audit_rows(desk, "pr.outcome")
    assert [(row[0], row[2], row[3]) for row in outcomes] == [
        ("device", TAG, {"epoch": 1, "outcome": "merged"}),
        ("device", OTHER, {"epoch": 1, "outcome": "closed"}),
    ]
    assert desk.rows("SELECT state FROM hub.session WHERE id = %s", session) == [("stopping",)]
    # reported again: closed, nothing changes
    assert report(checkpoints, item(session)) == (200, {"items": [answer(TAG, task, "closed")]})
    assert len(audit_rows(desk, "task.close")) == 1


def test_written_to_again_it_stays_open_until_a_pull_request_ends_again(checkpoints: Checkpoints) -> None:
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    idle(checkpoints, task, session)
    assert report(checkpoints, item(session))[1]["items"] == [answer(TAG, task, "completed")]
    # a person reopens it (as a prompt does)
    reopened = checkpoints.scene.writer.browser.put(f"/v1/tasks/{task}/fields", json={"status": "inProgress"})
    assert reopened.status_code == 200, reopened.text
    found = task_row(checkpoints, task)
    assert (found["state"], found["status"]) == ("idle", "inProgress")
    assert "completed_by" not in found
    assert report(checkpoints, item(session))[1]["items"] == [answer(TAG, task, "open", "reopened")]
    # the pull request is reopened and merged again: a new outcome books the task again
    assert report(checkpoints, item(session, "open"))[1]["items"] == [answer(TAG, task, "open", "pulls_open")]
    assert report(checkpoints, item(session))[1]["items"] == [answer(TAG, task, "completed")]


def test_a_person_closing_is_booked_as_the_user(checkpoints: Checkpoints) -> None:
    task, _session = checkpoints.outbox.session()
    assert checkpoints.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={}).status_code == 200
    assert task_row(checkpoints, task)["completed_by"] == "user"


def test_items_the_device_may_not_report_are_not_found(checkpoints: Checkpoints) -> None:
    scene, desk = checkpoints.scene, checkpoints.outbox.desk
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    _other_task, other_session = checkpoints.outbox.session()
    # a person's link to the task names no session of the device
    person = context.pr_link_tag(context.pr_link_key(WK), "example-org/example-repo", 99)
    assert (
        person_link(checkpoints, task, tag=person, sealed=sealed(task, f"user:{scene.writer.id}", tag=person))[0] == 201
    )
    missing = {"epoch": 1, "tag": TAG, "found": False}
    cases = [
        (item(new_id()), None),  # an unknown session
        (item(session), scene.other_device),  # a session of another device
        (item(other_session), None),  # the link belongs to another session
        (item(session, epoch=2), None),  # no link under that epoch
        (item(session, tag=person), None),  # a person's link
    ]
    for body, device in cases:
        status, found = report(checkpoints, body, device=device)
        assert (status, found["items"][0]) == (200, {**missing, "epoch": body["epoch"], "tag": body["tag"]})
    assert audit_rows(desk, "pr.outcome") == []
    assert task_row(checkpoints, task)["state"] == "working"


@pytest.mark.parametrize(
    ("items", "pointer"),
    [
        ([{"session_id": "x"}], None),
        ([], None),
        ([item(new_id(), at="2026-11-30T09:15:00Z")], "/items/0/at"),
    ],
)
def test_malformed_reports_are_refused(checkpoints: Checkpoints, items: list[Any], pointer: str | None) -> None:
    status, body = error(checkpoints.client().post(TARGET, json={"items": items}, extensions=NOT_CONTRACT))
    assert status == 400
    if pointer is not None:
        assert body == {"error": "request_invalid", "detail": {"pointers": [pointer]}}


class _Serves:
    """A device view that reads exactly the given workgroups (`DeviceView.reads_wg`) and is a member of no organization
    (`DeviceView.orgs`: a central executor reports for platform devices)."""

    def __init__(self, *wgs: str) -> None:
        self.wgs = set(wgs)
        self.orgs: tuple[object, ...] = ()

    def reads_wg(self, wg: object) -> bool:
        return str(wg) in self.wgs


def test_a_central_executor_reports_for_sessions_on_platform_devices(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-538 section 4, step P1: a device named in a valid central certificate may report for a session that ran on
    a platform device in a workgroup it serves - never for one on a device of an organization (D-538-1)."""
    desk = checkpoints.outbox.desk
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    wg, device = desk.rows("SELECT wg_id::text, device_id::text FROM hub.session WHERE id = %s", session)[0]
    executor = UUID(new_id())
    monkeypatch.setattr(central, "is_executor", lambda _connection, found, _root: found == executor)
    hub = checkpoints.outbox.hub

    def found(view: Any, reporter: UUID = executor, root: bytes | None = b"root") -> bool:
        merged = completion.Item(session, 1, TAG, "merged", hub.clock())
        with hub.pool.connection() as connection, connection.transaction():
            answer = completion.report(
                connection, view, reporter, [merged], now=hub.clock(), effects=Effects(), root_key=root
            )
        return bool(answer["items"][0]["found"])

    assert not found(_Serves(wg))  # the session ran on a device of an organization
    desk.execute("UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = %s", device)
    assert not found(_Serves())  # a workgroup the executor does not serve
    assert not found(_Serves(wg), reporter=UUID(new_id()))  # a device that is no central executor
    assert not found(_Serves(wg), root=None)  # a caller that does not judge central certificates
    assert found(_Serves(wg))
    assert task_row(checkpoints, task)["state"] == "working"

    # the request's first step reads the kept outcome of a central executor's link in a statement of its own (its
    # session is no session of the calling device): the outcome stored above changes nothing, another one changes it
    def changes(outcome: str) -> bool:
        report = [completion.Item(session, 1, TAG, outcome, hub.clock())]
        view: Any = _Serves(wg)
        with hub.pool.connection() as connection:
            return completion.changes_an_outcome(
                connection, view, executor, report, now=hub.clock(), root_key=b"root", scoped=completion.Scoped()
            )

    assert not changes("merged")
    assert changes("closed")


def test_a_report_that_changes_nothing_gets_no_transaction_id(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191 section 4 (violation V9): a report that stores an outcome, its audit row or a close runs with its locks
    and gets a transaction ID; the same report again changes nothing and is answered from the unlocked read, whose
    transaction gets none - no row lock, no write, no commit that waits for the log's flush (`agent_hub.db.unlocked`,
    `completion` module docstring, "A report that changes nothing")."""
    desk = checkpoints.outbox.desk
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    ids: list[Any] = []
    reported = completion.report

    def watched(connection: Any, *args: Any, **kwargs: Any) -> Any:
        found = reported(connection, *args, **kwargs)
        ids.append(connection.execute("SELECT pg_catalog.pg_current_xact_id_if_assigned()").fetchone()[0])
        return found

    monkeypatch.setattr(completion, "report", watched)
    waiting = (200, {"items": [answer(TAG, task, "open", "agent")]})
    assert report(checkpoints, item(session)) == waiting  # the outcome and its audit row are stored
    assert report(checkpoints, item(session)) == waiting  # the same again: nothing changes
    assert len(audit_rows(desk, "pr.outcome")) == 1
    idle(checkpoints, task, session)
    assert report(checkpoints, item(session)) == (200, {"items": [answer(TAG, task, "completed")]})
    assert report(checkpoints, item(session)) == (200, {"items": [answer(TAG, task, "closed")]})
    # a report that changes something ends its unlocked read before `report` returns: only its locked run is seen
    assert [found is not None for found in ids] == [True, False, True, False]


def test_a_report_that_changes_nothing_takes_no_row_lock(checkpoints: Checkpoints) -> None:
    """ADR-1191 section 4: the same report again answers while another transaction holds its task and the task's
    attention row `FOR UPDATE` - it reads them without a lock. Before, it locked both and waited for that
    transaction."""
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    waiting = (200, {"items": [answer(TAG, task, "open", "agent")]})
    assert report(checkpoints, item(session)) == waiting
    held = "SELECT 1 FROM hub.task t JOIN hub.task_attention a ON a.task_id = t.id WHERE t.id = %s FOR UPDATE OF t, a"
    assert while_held(checkpoints, held, (task,), lambda: report(checkpoints, item(session))) == waiting


def test_a_missing_attention_record_is_a_change(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """A task without its attention record: the unlocked read ends there (its insert is a change), and the report's run
    with the locks inserts the record and answers as before."""
    desk = checkpoints.outbox.desk
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    waiting = (200, {"items": [answer(TAG, task, "open", "agent")]})
    assert report(checkpoints, item(session)) == waiting
    desk.execute("DELETE FROM hub.task_attention WHERE task_id = %s", task)
    ended: list[bool] = []  # per `report` that answered: whether it was the unlocked read
    reported = completion.report

    def watched(connection: Any, *args: Any, **kwargs: Any) -> Any:
        found = reported(connection, *args, **kwargs)
        ended.append(unlocked.active())
        return found

    monkeypatch.setattr(completion, "report", watched)
    assert report(checkpoints, item(session)) == waiting
    assert ended == [False]  # the read ended at the missing record; the run with the locks answered
    assert desk.rows("SELECT count(*) FROM hub.task_attention WHERE task_id = %s", task) == [(1,)]
    assert report(checkpoints, item(session)) == waiting  # the record is back: the read answers again
    assert ended == [False, True]


def test_an_error_of_the_unlocked_read_is_the_requests_error(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An error of the unlocked read that is no change (`unlocked.would_change`) is the request's own: the route fails
    with it and runs no second time with the locks."""
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    waiting = (200, {"items": [answer(TAG, task, "open", "agent")]})
    assert report(checkpoints, item(session)) == waiting  # stored: the same report again reaches the unlocked read
    runs: list[bool] = []

    def failing(*_args: Any, **_kwargs: Any) -> Any:
        runs.append(unlocked.active())
        raise RuntimeError("a defect of the report")

    monkeypatch.setattr(completion, "report", failing)
    status, _body = report(checkpoints, item(session))
    assert status == 503
    assert runs == [True]  # the unlocked read alone
    assert len(audit_rows(checkpoints.outbox.desk, "pr.outcome")) == 1


def another_report(checkpoints: Checkpoints, device: UUID, items: list[completion.Item], now: Any) -> None:
    """The same report, made and committed by another request (with its locks)."""
    hub = checkpoints.outbox.hub
    root = hub.config.platform_root_key
    with hub.pool.connection() as other, other.transaction():
        view = device_view(other, device, root)
        completion.report(other, view, device, items, now=now, effects=Effects(), root_key=root)


def test_a_change_after_the_first_reads_is_decided_again_under_the_locks(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191 section 4: a report whose first reads find a change runs with its locks and decides again there. When
    another report stored the same change between those reads and the locks - the outcome, after the first step
    (`completion.changes_an_outcome`); the close, after the unlocked read - the run with the locks finds it stored and
    changes nothing more: one audit row of the outcome, one close, and the answer of a report that came second."""
    desk = checkpoints.outbox.desk
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    decide, read = completion.changes_an_outcome, task_routes._unchanged
    raced: list[str] = []

    def outcome_raced(connection: Any, view: Any, device: UUID, items: Any, **kept: Any) -> bool:
        found = decide(connection, view, device, items, **kept)
        if found and "outcome" not in raced:
            raced.append("outcome")
            another_report(checkpoints, device, list(items), kept["now"])
        return found

    def close_raced(connection: Any, context: Any, device: UUID, items: Any, **kept: Any) -> Any:
        found = read(connection, context, device, items, **kept)
        if found is None and "close" not in raced:
            raced.append("close")
            another_report(checkpoints, device, list(items), kept["now"])
        return found

    monkeypatch.setattr(completion, "changes_an_outcome", outcome_raced)
    monkeypatch.setattr(task_routes, "_unchanged", close_raced)
    assert report(checkpoints, item(session)) == (200, {"items": [answer(TAG, task, "open", "agent")]})
    assert raced == ["outcome"]
    assert len(audit_rows(desk, "pr.outcome")) == 1
    idle(checkpoints, task, session)
    # the read finds the close; the other report closes the task first: this one finds it closed
    assert report(checkpoints, item(session)) == (200, {"items": [answer(TAG, task, "closed")]})
    assert raced == ["outcome", "close"]
    assert len(audit_rows(desk, "task.close")) == 1


def test_an_outcome_changed_after_the_first_step_ends_the_unlocked_read(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191 section 4: a report whose first step finds its outcome stored reaches the unlocked read; when another
    report stored another outcome of the link in between, the read finds the change in its own snapshot and stops before
    the tasks are read (`completion._report`, `unlocked.changes`), and the run with the locks stores the outcome again,
    audited."""
    desk = checkpoints.outbox.desk
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    waiting = (200, {"items": [answer(TAG, task, "open", "agent")]})
    assert report(checkpoints, item(session)) == waiting
    decide = completion.changes_an_outcome
    stopped: list[str] = []
    write = unlocked.changes

    def closed_meanwhile(connection: Any, view: Any, device: UUID, items: Any, **kept: Any) -> bool:
        found = decide(connection, view, device, items, **kept)
        assert not found  # the outcome is stored: the report goes on to the unlocked read
        other = [completion.Item(item.session_id, item.epoch, item.tag, "closed", item.at) for item in items]
        another_report(checkpoints, device, other, kept["now"])
        return found

    def changes() -> None:
        if unlocked.active():
            stopped.append(sys._getframe(1).f_code.co_name)  # the writer that stopped the unlocked read
        write()

    monkeypatch.setattr(completion, "changes_an_outcome", closed_meanwhile)
    monkeypatch.setattr(unlocked, "changes", changes)
    assert report(checkpoints, item(session)) == waiting
    assert stopped == ["_report"]  # before `_record` and the tasks: at the outcome its own snapshot found changed
    assert [row[3]["outcome"] for row in audit_rows(desk, "pr.outcome")] == ["merged", "closed", "merged"]


def test_an_open_outcome_on_an_open_link_changes_nothing(checkpoints: Checkpoints) -> None:
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    assert report(checkpoints, item(session, "open"))[1]["items"] == [answer(TAG, task, "open", "pulls_open")]
    assert audit_rows(checkpoints.outbox.desk, "pr.outcome") == []
    assert UUID(task)
