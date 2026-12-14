"""ADR-1153 (owner decision of 2026-12-14): a merge never waives Review 2 or its fixes. A merge of a task's pull request
outside the platform - whoever merged it - whose A38 reviews at the merged head were not complete and clean opens an
obligation (`agent_hub.tasks.obligations`) through `POST /v1/device/pr-outcomes`: the answer orders the instruction to
the task, the task is not done while it is open, the pull-request list shows it, and it closes only with the reviews
and, after a Review 2 defect, a merged fix pull request of the task. Nothing of it is ever removed (E-66)."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.contexts.test_pr_links import OTHER, TAG, links
from tests.platform.hub.contexts.test_pr_links import post as link
from tests.platform.hub.contexts.test_pr_outcomes import answer, idle, item, report, task_row

OTHER_ID = "01930033-0000-7000-8000-000000000099"
"""An obligation the link does not have."""


def merged(session: str, review1: str = "ok", review2: str = "clean", *, tag: str = TAG, **more: Any) -> dict[str, Any]:
    """A `merged` item with the review facts at the merged head."""
    return {**item(session, tag=tag), "reviews": {"review1": review1, "review2": review2}, **more}


def obligation(found: dict[str, Any]) -> dict[str, Any]:
    return dict(found["items"][0]["obligation"])


def steps(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in checkpoints.outbox.desk.rows(
            "SELECT s.seq, s.kind, s.review1, s.review2, s.fix_tag FROM hub.merge_obligation_step s"
            " JOIN hub.merge_obligation o ON o.id = s.obligation_id ORDER BY o.opened_at, s.seq"
        )
    ]


def listed(checkpoints: Checkpoints, state: str | None = None) -> list[dict[str, Any]]:
    params = {} if state is None else {"state": state}
    status, page = error(checkpoints.scene.reader.browser.get(links(checkpoints), params=params))
    assert status == 200, page
    return list(page["items"])


def test_a_merge_with_complete_and_clean_reviews_opens_nothing(checkpoints: Checkpoints) -> None:
    """A merge that `github.merge` allowed has both reviews at the head: no obligation, the task is booked."""
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    idle(checkpoints, task, session)
    assert report(checkpoints, merged(session)) == (200, {"items": [answer(TAG, task, "completed")]})
    assert steps(checkpoints) == []
    assert [entry["obligation"] for entry in listed(checkpoints)] == [None]


def test_a_merge_without_review_2_opens_an_obligation_and_instructs_the_task(checkpoints: Checkpoints) -> None:
    """#1016, #1046, #1105, #1108, #1133, #1142: merged without any Review 2. The obligation opens whoever merged, the
    answer orders the instruction once, and the task stays open ("merged, review pending")."""
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    idle(checkpoints, task, session)
    status, body = report(checkpoints, merged(session, review2="missing"))
    assert status == 200
    assert body["items"][0]["task"] == {"task_id": task, "state": "open", "waiting": "obligation"}
    owed = obligation(body)
    assert (owed["state"], owed["instruct"]) == ("review", True)
    assert task_row(checkpoints, task)["state"] == "idle"
    assert [row[:4] for row in steps(checkpoints)] == [(1, "facts", "ok", "missing")]
    # the same facts again change nothing; the device names the instruction it handed, which stops the order
    assert obligation(report(checkpoints, merged(session, review2="missing"))[1])["instruct"] is True
    handed = merged(session, review2="missing", instructed=owed["id"])
    assert obligation(report(checkpoints, handed)[1]) == {**owed, "instruct": False}
    assert obligation(report(checkpoints, handed)[1]) == {**owed, "instruct": False}  # recorded once
    assert [row[1] for row in steps(checkpoints)] == ["facts", "instructed"]
    # the owner's list: "merged, review pending"
    [entry] = listed(checkpoints, "obligation")
    assert (entry["tag"], entry["obligation"]["state"], entry["obligation"]["fix"]) == (TAG, "review", None)
    # Review 2 posted at the merged head and clean: met, the task is booked
    status, body = report(checkpoints, merged(session))
    assert body["items"][0]["task"] == {"task_id": task, "state": "completed"}
    assert obligation(body) == {**owed, "state": "met", "instruct": False}
    assert listed(checkpoints, "obligation") == []
    assert [row[1] for row in steps(checkpoints)] == ["facts", "instructed", "facts", "met"]
    # met stays met: later facts change nothing
    assert obligation(report(checkpoints, merged(session, review2="missing"))[1])["state"] == "met"
    assert [row[1] for row in steps(checkpoints)] == ["facts", "instructed", "facts", "met"]


def test_one_report_of_several_tasks_opens_each_tasks_obligation(checkpoints: Checkpoints) -> None:
    """One request names links of two tasks and an unknown session: each task is judged on its own items."""
    first, first_session = checkpoints.outbox.session()
    second, second_session = checkpoints.outbox.session()
    assert link(checkpoints, first_session)[0] == 200
    assert link(checkpoints, second_session, tag=OTHER)[0] == 200
    status, body = report(
        checkpoints,
        merged(first_session, review2="missing"),
        merged(OTHER_ID),
        merged(second_session, review2="defects", tag=OTHER),
    )
    assert status == 200
    found = [(entry["found"], entry.get("obligation", {}).get("state")) for entry in body["items"]]
    assert found == [(True, "review"), (False, None), (True, "fix")]
    assert {entry["task"]["task_id"] for entry in body["items"] if entry["found"]} == {first, second}


def test_a_review_2_defect_needs_a_merged_fix_pull_request_of_the_task(checkpoints: Checkpoints) -> None:
    """#1103: merged with an open Review 2 defect. The review is there, the fix is pending ("merged, fix pending")
    until a later pull request of the task merges - also when a newer Review 2 of the merged head says clean."""
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    idle(checkpoints, task, session)
    owed = obligation(report(checkpoints, merged(session, review2="defects"))[1])
    assert owed["state"] == "fix"
    assert obligation(report(checkpoints, merged(session))[1])["state"] == "fix"  # a defect seen once stays owed
    # the fix pull request is opened: the task waits for its merge
    assert link(checkpoints, session, tag=OTHER)[0] == 200
    assert report(checkpoints, item(session, "open", tag=OTHER))[1]["items"][0]["task"]["waiting"] == "pulls_open"
    [entry] = listed(checkpoints, "obligation")
    assert entry["obligation"]["state"] == "fix"
    _status, body = report(checkpoints, merged(session, tag=OTHER))
    assert body["items"][0]["task"] == {"task_id": task, "state": "completed"}
    first = next(entry for entry in listed(checkpoints) if entry["tag"] == TAG)
    assert first["obligation"]["state"] == "met"
    assert first["obligation"]["fix"] == {"epoch": 1, "tag": OTHER}
    assert [row[1] for row in steps(checkpoints)] == ["facts", "facts", "fixed", "met"]
    assert steps(checkpoints)[2][4] == OTHER


@pytest.mark.parametrize(
    ("review1", "review2", "state"),
    [
        ("missing", "missing", "review"),
        ("stale", "clean", "review"),  # #947, #1137: reviews of an older head
        ("ok", "stale", "review"),
        ("ok", "model", "review"),  # #1087: Review 2 of another model than the rules name
        ("ok", "unread", "review"),
        ("ok", "defects", "fix"),
    ],
)
def test_every_incomplete_review_opens_its_state(
    checkpoints: Checkpoints, review1: str, review2: str, state: str
) -> None:
    _task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    assert obligation(report(checkpoints, merged(session, review1, review2))[1])["state"] == state


def test_an_older_device_without_facts_opens_nothing_and_an_open_obligation_keeps_its_facts(
    checkpoints: Checkpoints,
) -> None:
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    assert link(checkpoints, session, tag=OTHER)[0] == 200
    idle(checkpoints, task, session)
    assert "obligation" not in report(checkpoints, item(session, tag=OTHER))[1]["items"][0]
    owed = obligation(report(checkpoints, merged(session, review2="missing"))[1])
    # a report without facts (a read that did not happen) changes nothing; an instruction of another obligation either
    found = report(checkpoints, {**item(session), "instructed": OTHER_ID})[1]
    assert obligation(found) == owed
    assert [row[1] for row in steps(checkpoints)] == ["facts"]
    # a fix merged before the obligation opened is no fix of it
    assert obligation(report(checkpoints, merged(session, review2="defects"))[1])["state"] == "fix"


def test_an_obligation_of_a_closed_task_is_kept_and_listed(checkpoints: Checkpoints) -> None:
    """A person closed the task before the merge: the obligation is still recorded and listed for the owner."""
    task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    assert checkpoints.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={}).status_code == 200
    _status, body = report(checkpoints, merged(session, review2="missing"))
    assert body["items"][0]["task"] == {"task_id": task, "state": "closed"}
    assert obligation(body)["state"] == "review"
    assert [entry["tag"] for entry in listed(checkpoints, "obligation")] == [TAG]


def test_the_hub_never_changes_or_removes_an_obligation(checkpoints: Checkpoints) -> None:
    _task, session = checkpoints.outbox.session()
    assert link(checkpoints, session)[0] == 200
    report(checkpoints, merged(session, review2="missing"))
    desk = checkpoints.outbox.desk
    for statement in (
        "DELETE FROM hub.merge_obligation_step",
        "UPDATE hub.merge_obligation_step SET kind = 'met'",
        "DELETE FROM hub.merge_obligation",
    ):
        # the hub's role may only add rows (the grant), and the triggers refuse every change of anybody (E-66);
        # `tests/platform/hub/storage/test_history.py` proves the triggers with the owner
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            desk.execute(statement)


def test_malformed_facts_are_refused(checkpoints: Checkpoints) -> None:
    _task, session = checkpoints.outbox.session()
    for body in (
        merged(session, review2="fine"),
        {**merged(session), "reviews": {"review1": "ok"}},
        merged(session, instructed="not-a-uuid"),
    ):
        status, found = report(checkpoints, body, extensions=NOT_CONTRACT)
        assert status == 400, found
