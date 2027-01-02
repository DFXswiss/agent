"""U-HUB-tasks (completion, HOT-53): `POST /v1/device/pr-outcomes` - the device reports what became of the pull
requests its sessions opened, and the system books a task whose pull requests all ended and on which no agent works as
completed (`agent_hub.tasks.completion`)."""

from __future__ import annotations

import threading
from typing import Any
from uuid import UUID

import pytest

from agent_hub.central import store as central
from agent_hub.crypto import context
from agent_hub.sessions import taskstate
from agent_hub.sessions.effects import Effects
from agent_hub.tasks import completion
from tests.platform.hub.contexts.support import NOT_CONTRACT, WK, Checkpoints, error
from tests.platform.hub.contexts.test_pr_links import OTHER, TAG, sealed
from tests.platform.hub.contexts.test_pr_links import link as person_link
from tests.platform.hub.contexts.test_pr_links import post as link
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


def test_an_unchanged_report_of_a_closed_task_locks_nothing(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #2562: the report reads first and locks only the tasks it may change (`completion._quiet`); a closed
    task whose items change nothing takes neither its row nor the global audit lock, which an empty list never takes
    (`taskstate.lock_tasks_sent`), and is answered `closed` as before. An item that changes locks its task again."""
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    idle(checkpoints, task, session)
    assert report(checkpoints, item(session))[1]["items"] == [answer(TAG, task, "completed")]
    locked: list[list[str]] = []
    lock = taskstate.lock_tasks_sent

    def spied(connection: Any, task_ids: Any, **options: Any) -> Any:
        locked.append([str(task_id) for task_id in task_ids])
        return lock(connection, task_ids, **options)

    monkeypatch.setattr(completion, "lock_tasks_sent", spied)
    assert report(checkpoints, item(session)) == (200, {"items": [answer(TAG, task, "closed")]})
    assert locked == [[]]
    # the same outcome at another time of GitHub's changes the link: its task is locked
    later = item(session, at="2026-11-30T09:16:00.000Z")
    assert report(checkpoints, later)[1]["items"] == [answer(TAG, task, "closed")]
    assert locked == [[], [task]]


def test_a_report_never_waits_for_the_key_share_of_a_watch_report(checkpoints: Checkpoints) -> None:
    """`POST /v1/device/pr-watch` holds its links `FOR KEY SHARE` while it waits for the audit lock (`watch._lock`),
    which this report holds when it writes its links (`completion._STORE_ALL`): it takes a lock that share does not
    conflict with, else the two deadlock."""
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    assert link(checkpoints, session, tag=OTHER)[0] == 200
    found: list[tuple[int, Any]] = []
    worker = threading.Thread(target=lambda: found.append(report(checkpoints, item(session), item(session, tag=OTHER))))
    with checkpoints.outbox.hub.pool.connection() as watching:
        with watching.transaction():
            watching.execute("SELECT 1 FROM hub.pr_link WHERE wg_id = %s FOR KEY SHARE", (checkpoints.outbox.desk.wg,))
            worker.start()
            worker.join(5)
            finished = not worker.is_alive()
        worker.join(10)
    assert finished
    assert found == [(200, {"items": [answer(TAG, task, "open", "agent"), answer(OTHER, task, "open", "agent")]})]


def test_no_task_to_lock_takes_no_audit_lock(checkpoints: Checkpoints) -> None:
    """`taskstate.lock_tasks_sent` of no task takes no lock: no global audit lock for nothing (Review 1 of #2562)."""
    held = "SELECT count(*) FROM pg_catalog.pg_locks WHERE locktype = 'advisory' AND pid = pg_catalog.pg_backend_pid()"
    with checkpoints.outbox.hub.pool.connection() as connection, connection.transaction():
        assert taskstate.lock_tasks_sent(connection, [])() == {}
        assert connection.execute(held).fetchone() == (0,)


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


def test_an_open_outcome_on_an_open_link_changes_nothing(checkpoints: Checkpoints) -> None:
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    assert report(checkpoints, item(session, "open"))[1]["items"] == [answer(TAG, task, "open", "pulls_open")]
    assert audit_rows(checkpoints.outbox.desk, "pr.outcome") == []
    assert UUID(task)
