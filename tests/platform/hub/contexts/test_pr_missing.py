"""The "no PR" mark of a task (contracts/changes/DRAFT-PR.md; `agent_hub.contexts.outbox.pr_missing`,
`agent_hub.sessions.rows`).

A task session that changed a repository for ten minutes without a pull request makes its device send the audit
`session.pr_missing {since}`. The task row then names `pr_missing_since` - the earliest report of its sessions - and
the task list shows "No PR", until the task has a linked pull request.
"""

from __future__ import annotations

from typing import Any

from agent_hub.contexts import outbox as handlers
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows, frames

FIRST = "2026-12-02T09:00:00.000Z"
LATER = "2026-12-02T09:30:00.000Z"
TAG = "A" * 43


def missing(checkpoints: Checkpoints, seq: int, session: str | None, since: str) -> Any:
    extra = {} if session is None else {"session_id": session}
    return checkpoints.outbox.audit(seq, handlers.PR_MISSING, {"since": since}, **extra)


def test_a_report_marks_the_task_until_it_has_a_linked_pull_request(
    checkpoints: Checkpoints, published: MemoryPublisher
) -> None:
    outbox, desk = checkpoints.outbox, checkpoints.outbox.desk
    task, session = outbox.session()
    assert "pr_missing_since" not in desk.task(task)
    assert outbox.statuses(missing(checkpoints, 1, session, LATER)) == [(1, "ok", None)]
    assert desk.task(task)["pr_missing_since"] == LATER
    assert frames(published, "task")[-1]["pr_missing_since"] == LATER
    assert [item[3] for item in audit_rows(desk, handlers.PR_MISSING)] == [{"since": LATER}]
    # the first report of a session stays; another session of the task with an earlier change names the task's mark
    assert outbox.statuses(missing(checkpoints, 2, session, FIRST)) == [(2, "ok", None)]
    assert desk.task(task)["pr_missing_since"] == LATER
    other = new_id()
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, parent_session_id, state,"
        " created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, 1, id, 'working', now()"
        " FROM hub.session WHERE id = %s",
        other,
        session,
    )
    assert outbox.statuses(missing(checkpoints, 3, other, FIRST)) == [(3, "ok", None)]
    assert desk.task(task)["pr_missing_since"] == FIRST
    # a linked pull request clears the mark without a write of the mark - not one that was closed without a merge
    desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at, outcome, outcome_at,"
        " outcome_seen_at) VALUES (%s, 1, %s, %s, %s, now(), 'closed', now(), now())",
        checkpoints.scene.wg,
        "B" * 43,
        task,
        session,
    )
    assert desk.task(task)["pr_missing_since"] == FIRST
    desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        " VALUES (%s, 1, %s, %s, %s, now())",
        checkpoints.scene.wg,
        TAG,
        task,
        session,
    )
    assert "pr_missing_since" not in desk.task(task)


def test_refused_reports_change_nothing(checkpoints: Checkpoints, published: MemoryPublisher) -> None:
    outbox, desk = checkpoints.outbox, checkpoints.outbox.desk
    task, session = outbox.session()
    _task, foreign = outbox.session(checkpoints.scene.other_device)
    response = outbox.push(
        missing(checkpoints, 1, None, FIRST),
        missing(checkpoints, 2, foreign, FIRST),
        missing(checkpoints, 3, new_id(), FIRST),
        missing(checkpoints, 4, session, "ten minutes ago"),
        outbox.audit(5, handlers.PR_MISSING, {"since": FIRST, "repo": "example-org/example-repo"}, session_id=session),
        extensions=NOT_CONTRACT,
    )
    assert [(found["status"], found.get("error")) for found in response.json()["results"]] == [
        ("rejected", "request_invalid"),
        ("rejected", "forbidden"),
        ("rejected", "not_found"),
        ("rejected", "request_invalid"),
        ("rejected", "request_invalid"),
    ]
    assert "pr_missing_since" not in desk.task(task)
    assert audit_rows(desk, handlers.PR_MISSING) == []
    assert frames(published, "task") == []
