"""U-HUB-tasks (completion, HOT-53): `POST /v1/device/pr-outcomes` - the device reports what became of the pull
requests its sessions opened, and the system books a task whose pull requests all ended and on which no agent works as
completed (`agent_hub.tasks.completion`)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto import context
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


def test_the_outcomes_take_the_audit_lock_before_the_task_row(checkpoints: Checkpoints) -> None:
    """ADR-608 (defect 1 of review 1 round 11): while another writer holds the audit lock, a report of outcomes holds
    no task row yet - the order of `tasks.service.add_prompt` and of the conflict watch's report (audit lock, then the
    task row), so neither waits for the other's lock while it holds its own (no deadlock)."""
    import threading  # noqa: PLC0415
    import time  # noqa: PLC0415
    from typing import cast  # noqa: PLC0415

    from agent_hub.audit.chain import AUDIT_LOCK  # noqa: PLC0415

    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    found: dict[str, Any] = {}

    def run() -> None:
        found["answer"] = report(checkpoints, item(session))

    pool = checkpoints.outbox.desk.hub.pool
    with pool.connection() as blocker, pool.connection() as probe, blocker.transaction():
        kept = probe.autocommit
        probe.autocommit = True
        blocker.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        worker = threading.Thread(target=run)
        worker.start()
        waiting = 0
        for _ in range(100):
            waiting = cast(
                tuple[int],
                probe.execute(
                    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted AND objid = %s",
                    (AUDIT_LOCK,),
                ).fetchone(),
            )[0]
            if waiting:
                break
            time.sleep(0.05)
        assert waiting == 1  # the report waits for the audit lock ...
        with probe.transaction():
            probe.execute("SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE NOWAIT", (task,))  # ... holding no task row
        probe.autocommit = kept
    worker.join(10)
    assert found["answer"] == (200, {"items": [answer(TAG, task, "open", "agent")]})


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


def test_an_open_outcome_on_an_open_link_changes_nothing(checkpoints: Checkpoints) -> None:
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    assert report(checkpoints, item(session, "open"))[1]["items"] == [answer(TAG, task, "open", "pulls_open")]
    assert audit_rows(checkpoints.outbox.desk, "pr.outcome") == []
    assert UUID(task)
