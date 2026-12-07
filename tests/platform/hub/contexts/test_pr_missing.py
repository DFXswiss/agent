"""The "no PR" mark of a task (contracts/changes/DRAFT-PR.md; `agent_hub.contexts.outbox.pr_missing`,
`agent_hub.sessions.rows.NO_PR_AFTER`, `agent_hub.contexts.store.mark_frame`, `agent_hub.tasks.completion`).

A task session's first change of a repository without a pull request its guest knew makes the device send the audit
`session.pr_missing {since}`. The task row then names `no_pr_at` - the earliest report of its sessions plus ten minutes,
from when the task list shows "No PR" - until the task has a linked pull request that is open or merged; every change of
its links sends the task frame again (with the counts `pr_links` and `pr_open`, contracts/changes/PR-LINKS.md), so the
badge goes and comes back at once.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from agent_hub.contexts import outbox as handlers
from agent_hub.contexts import store
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.contexts.test_pr_links import OTHER, TAG, link, links
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows, frames

FIRST = "2026-12-02T09:00:00.000Z"
FIRST_DUE = "2026-12-02T09:10:00.000Z"
LATER = "2026-12-02T09:30:00.000Z"
LATER_DUE = "2026-12-02T09:40:00.000Z"


def missing(checkpoints: Checkpoints, seq: int, session: str | None, since: str) -> Any:
    extra = {} if session is None else {"session_id": session}
    return checkpoints.outbox.audit(seq, handlers.PR_MISSING, {"since": since}, **extra)


def device_link(checkpoints: Checkpoints, session: str) -> None:
    body = {"session_id": session, "epoch": 1, "tag": TAG}
    assert error(checkpoints.client().post("/v1/device/pr-links", json=body)) == (200, {"replayed": False})


def outcome(checkpoints: Checkpoints, session: str, value: str) -> None:
    item = {"session_id": session, "epoch": 1, "tag": TAG, "outcome": value, "at": LATER}
    found = checkpoints.client().post("/v1/device/pr-outcomes", json={"items": [item]})
    assert found.status_code == 200, found.text


def last_task(published: MemoryPublisher) -> dict[str, Any]:
    return frames(published, "task")[-1]


def subagent(checkpoints: Checkpoints, session: str) -> str:
    other = new_id()
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, parent_session_id, state,"
        " created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, 1, id, 'working', now()"
        " FROM hub.session WHERE id = %s",
        other,
        session,
    )
    return other


def test_a_report_marks_the_task_ten_minutes_after_the_first_change(
    checkpoints: Checkpoints, published: MemoryPublisher
) -> None:
    outbox, desk = checkpoints.outbox, checkpoints.outbox.desk
    task, session = outbox.session()
    assert "no_pr_at" not in desk.task(task)
    assert outbox.statuses(missing(checkpoints, 1, session, LATER)) == [(1, "ok", None)]
    assert desk.task(task)["no_pr_at"] == LATER_DUE
    assert last_task(published)["no_pr_at"] == LATER_DUE
    assert [item[3] for item in audit_rows(desk, handlers.PR_MISSING)] == [{"since": LATER}]
    # the first report of a session stays; another session of the task with an earlier change names the task's mark
    assert outbox.statuses(missing(checkpoints, 2, session, FIRST)) == [(2, "ok", None)]
    assert desk.task(task)["no_pr_at"] == LATER_DUE
    assert outbox.statuses(missing(checkpoints, 3, subagent(checkpoints, session), FIRST)) == [(3, "ok", None)]
    assert desk.task(task)["no_pr_at"] == FIRST_DUE
    # a closed task is no longer marked (its only pull request may have been closed without a merge for good)
    desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", task)
    assert "no_pr_at" not in desk.task(task)


def test_every_change_of_the_links_sends_the_frame_with_the_mark_or_without(
    checkpoints: Checkpoints, published: MemoryPublisher
) -> None:
    outbox, desk = checkpoints.outbox, checkpoints.outbox.desk
    task, session = outbox.session()
    assert outbox.statuses(missing(checkpoints, 1, session, FIRST)) == [(1, "ok", None)]
    # the device registers the pull request: the badge goes at once
    device_link(checkpoints, session)
    assert "no_pr_at" not in last_task(published)
    assert "no_pr_at" not in desk.task(task)
    # it was closed without a merge: the mark comes back; reopened: it goes again
    outcome(checkpoints, session, "closed")
    assert last_task(published)["no_pr_at"] == FIRST_DUE
    outcome(checkpoints, session, "open")
    assert "no_pr_at" not in last_task(published)
    count = len(frames(published, "task"))
    outcome(checkpoints, session, "open")  # the same outcome again changes nothing and sends nothing
    assert len(frames(published, "task")) == count


def test_a_subagents_pull_request_clears_the_mark_of_its_task(
    checkpoints: Checkpoints, published: MemoryPublisher
) -> None:
    """A subagent that writes first, is told and opens the draft: the runner registers the link with that subagent
    session, and the hub takes it for the task (it was refused before DRAFT-PR)."""
    outbox, desk = checkpoints.outbox, checkpoints.outbox.desk
    task, session = outbox.session()
    child = subagent(checkpoints, session)
    assert outbox.statuses(missing(checkpoints, 1, child, FIRST)) == [(1, "ok", None)]
    assert desk.task(task)["no_pr_at"] == FIRST_DUE
    device_link(checkpoints, child)
    assert "no_pr_at" not in desk.task(task)
    assert "no_pr_at" not in last_task(published)
    assert desk.rows("SELECT session_id::text FROM hub.pr_link") == [(child,)]


def test_a_persons_link_and_its_removal_send_the_frame(checkpoints: Checkpoints, published: MemoryPublisher) -> None:
    outbox, scene = checkpoints.outbox, checkpoints.scene
    task, session = outbox.session()
    assert outbox.statuses(missing(checkpoints, 1, session, FIRST)) == [(1, "ok", None)]
    assert link(checkpoints, task)[0] == 201
    assert "no_pr_at" not in last_task(published)
    assert scene.writer.browser.delete(f"{links(checkpoints)}/1/{TAG}").status_code == 200
    assert last_task(published)["no_pr_at"] == FIRST_DUE
    # the device's link replaces the person's: both tasks are framed (here one task)
    assert link(checkpoints, task)[0] == 201
    count = len(frames(published, "task"))
    device_link(checkpoints, session)
    assert len(frames(published, "task")) == count + 1
    assert "no_pr_at" not in last_task(published)


def test_every_change_of_the_links_sends_the_counts_of_the_task(
    checkpoints: Checkpoints, published: MemoryPublisher
) -> None:
    """Also a task without a first change gets its frame: its row carries the number of its links and of those
    without an outcome (`pr_links`, `pr_open`, contracts/changes/PR-LINKS.md)."""
    task, session = checkpoints.outbox.session()

    def counts() -> tuple[int, int]:
        row = last_task(published)
        assert row["task_id"] == task
        return row["pr_links"], row["pr_open"]

    device_link(checkpoints, session)
    assert counts() == (1, 1)
    assert link(checkpoints, task, tag=OTHER)[0] == 201
    assert counts() == (2, 2)
    outcome(checkpoints, session, "merged")
    assert counts() == (2, 1)
    assert scene_delete(checkpoints, OTHER) == 200
    assert counts() == (1, 0)
    assert "no_pr_at" not in last_task(published)
    count = len(frames(published, "task"))
    store.mark_frame(None, None, UUID(task))  # type: ignore[arg-type]  # without effects nothing is read or sent
    assert len(frames(published, "task")) == count


def scene_delete(checkpoints: Checkpoints, tag: str) -> int:
    return int(checkpoints.scene.writer.browser.delete(f"{links(checkpoints)}/1/{tag}").status_code)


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
    assert "no_pr_at" not in desk.task(task)
    assert audit_rows(desk, handlers.PR_MISSING) == []
    assert frames(published, "task") == []
