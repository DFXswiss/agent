"""Transitions and notifications of milestones (ADR-1049 section 4): one transition and one notification per change of
state, never two for the job and a write that meet, at risk -> open -> at risk notifies twice, overdue and reached
once each, nobody who left the organization, the job's pages and its idleness while the feature is off, and a reported
outcome that reaches the state on the next pass."""

from __future__ import annotations

import threading
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.features import Switches
from agent_hub.milestones import jobs, service
from tests.platform.hub.milestones.support import Board
from tests.platform.hub.orgs.support import new_id

DAY = 86400.0


def _job(board: Board, switches: Switches | None = None) -> int:
    features = switches or board.hub.config.features
    context = SimpleNamespace(config=SimpleNamespace(features=features), pool=board.hub.pool, clock=board.hub.clock)
    return jobs.evaluate(context)


def test_the_job_is_registered() -> None:
    (job,) = jobs.JOBS
    assert (job.name, job.interval_seconds, job.initial_delay_seconds) == ("milestones.evaluate", 60.0, 30.0)


def test_creation_records_the_first_state_open_and_notifies_nobody(board: Board) -> None:
    scene = board.scene
    milestone = board.created(day="2027-06-01", responsible=scene.writer)
    # a new milestone has no scope yet: open, empty - never at risk at creation (Review 1 of ADR-1049)
    assert board.transitions(milestone) == [(1, "open", ["empty"], "write", False)]
    assert board.notifications(milestone) == []
    (row,) = board.audit("milestone.state")
    assert row[:3] == ("hub", None, milestone)
    assert row[4] == {"seq": 1, "from": None, "to": "open", "reasons": "empty", "cause": "write", "notified": None}
    # its first at-risk transition notifies the responsible person
    link = board.link()
    assert board.add_pr(scene.writer, milestone, link).status_code == 200
    board.watch(link, "closed")
    assert _job(board) == 1
    assert board.notifications(milestone) == [(scene.writer.id, "milestone.at_risk", f"{milestone}:2")]
    # the notification list answers the hub's split of the reference and its target
    listed = scene.writer.browser.get("/v1/notifications")
    assert listed.status_code == 200, listed.text
    (found,) = [item for item in listed.json()["notifications"] if item["kind"] == "milestone.at_risk"]
    assert found["detail"] == {"milestone": milestone, "seq": 2}
    assert found["target"] == {"kind": "milestone", "org": board.org, "milestone": milestone}


def test_an_empty_milestone_stays_open_until_it_is_overdue(board: Board) -> None:
    scene = board.scene
    milestone = board.created(day="2026-11-30", responsible=scene.writer)  # due 2026-12-01T00:00Z
    board.hub.clock.advance(7 * DAY)  # within 72 hours, but nothing is live: still open, no transition
    assert _job(board) == 0
    with board.hub.pool.connection() as connection:
        row = service.readable(connection, UUID(scene.admin.id), UUID(board.org), UUID(milestone))
        found = service.states_of(connection, [row], board.now())[row.id]
    assert (found.state, found.reasons) == ("open", ("due_soon", "empty"))
    board.hub.clock.advance(4 * DAY)  # past the due time
    assert _job(board) == 1
    assert [row[1:4] for row in board.transitions(milestone)] == [
        ("open", ["empty"], "write"),
        ("overdue", ["due_soon", "empty"], "job"),
    ]
    assert [kind for _, kind, _ in board.notifications(milestone)] == ["milestone.overdue"]


def test_a_change_of_reasons_alone_is_no_transition(board: Board) -> None:
    scene = board.scene
    milestone = board.created(day="2027-06-01")
    board.item(scene.writer, milestone)  # still open: items_open instead of empty
    assert [row[1:3] for row in board.transitions(milestone)] == [("open", ["empty"])]
    assert board.add_pr(scene.writer, milestone, board.link()).status_code == 200  # still open: prs_open, items_open
    assert _job(board) == 0
    assert [row[1:3] for row in board.transitions(milestone)] == [("open", ["empty"])]


def test_at_risk_open_at_risk_notifies_twice_and_open_nobody(board: Board) -> None:
    scene = board.scene
    milestone = board.created(day="2027-06-01", responsible=scene.writer)
    link = board.link()
    assert board.add_pr(scene.writer, milestone, link).status_code == 200
    board.watch(link, "closed")
    assert _job(board) == 1
    board.watch(link, "clean")  # reopened
    assert _job(board) == 1
    board.watch(link, "closed")
    assert _job(board) == 1
    assert _job(board) == 0
    assert [row[1:] for row in board.transitions(milestone)] == [
        ("open", ["empty"], "write", False),
        ("at_risk", ["pr_closed"], "job", True),
        ("open", ["prs_open"], "job", False),
        ("at_risk", ["pr_closed"], "job", True),
    ]
    assert [kind for _, kind, _ in board.notifications(milestone)] == ["milestone.at_risk"] * 2


def test_the_clock_turns_a_milestone_at_risk_then_overdue_once(board: Board) -> None:
    scene = board.scene
    milestone = board.created(day="2026-11-30", responsible=scene.writer)  # due 2026-12-01T00:00Z
    board.item(scene.writer, milestone)
    assert board.transitions(milestone)[-1][1] == "open"
    board.hub.clock.advance(6 * DAY)  # 2026-11-27T12:00: 84 hours before the due time, still open
    assert _job(board) == 0
    board.hub.clock.advance(DAY)  # 2026-11-28T12:00: within 72 hours
    assert _job(board) == 1
    board.hub.clock.advance(4 * DAY)  # past the due time
    assert _job(board) == 1
    assert _job(board) == 0
    assert [row[1:3] for row in board.transitions(milestone)] == [
        ("open", ["empty"]),
        ("at_risk", ["due_soon", "items_open"]),
        ("overdue", ["due_soon", "items_open"]),
    ]
    kinds = [kind for _, kind, _ in board.notifications(milestone)]
    assert kinds == ["milestone.at_risk", "milestone.overdue"]


def test_a_reported_merge_reaches_the_milestone_on_the_next_pass_once(board: Board) -> None:
    scene = board.scene
    milestone = board.created(day="2027-06-01", responsible=scene.writer)
    link = board.link(session=new_id())
    assert board.add_pr(scene.writer, milestone, link).status_code == 200
    board.outcome(link, "merged")
    assert _job(board) == 1
    assert _job(board) == 0
    shown = board.shown(scene.writer, milestone)["milestone"]
    assert (shown["state"], shown["reached_at"]) == ("reached", "2026-11-21T12:00:00.123Z")
    assert board.notifications(milestone) == [(scene.writer.id, "milestone.reached", f"{milestone}:2")]
    # latched: the outcome taken back changes nothing, the milestone is ended
    board.outcome(link, None)
    assert _job(board) == 0
    assert board.shown(scene.writer, milestone)["milestone"]["state"] == "reached"
    ended = board.listed(scene.writer, state="ended").json()["items"]
    assert [item["id"] for item in ended] == [milestone]


def test_a_write_that_reaches_the_milestone_records_it(board: Board) -> None:
    scene = board.scene
    milestone = board.created(day="2027-06-01", responsible=scene.writer)
    item = board.item(scene.writer, milestone)
    response = board.tick(scene.writer, milestone, item)
    assert response.json()["milestone"]["state"] == "reached"
    assert board.transitions(milestone)[-1] == (2, "reached", [], "write", True)
    assert _job(board) == 0


def test_no_notification_for_a_person_who_left(board: Board) -> None:
    scene = board.scene
    milestone = board.created(day="2027-06-01", responsible=scene.writer)
    board.item(scene.writer, milestone)
    board.execute(
        "UPDATE hub.org_member SET removed_seq = 1000 WHERE org_id = %s AND principal_id = %s",
        board.org,
        scene.writer.id,
    )
    board.hub.clock.advance(400 * DAY)
    assert _job(board) == 1
    assert board.transitions(milestone)[-1][1:] == ("overdue", ["due_soon", "items_open"], "job", False)
    assert board.notifications(milestone) == []


def test_no_notification_for_a_person_who_no_longer_reads_the_workgroup(board: Board) -> None:
    scene = board.scene
    milestone = board.created(scene.writer, wg=board.wg, day="2027-06-01", responsible=scene.writer)
    board.item(scene.writer, milestone, wg=board.wg)
    board.execute(
        "UPDATE hub.wg_access SET revoked_seq = 1000 WHERE wg_id = %s AND user_id = %s", board.wg, scene.writer.id
    )
    board.hub.clock.advance(400 * DAY)
    assert _job(board) == 1
    assert board.transitions(milestone)[-1][4] is False


def test_the_job_pages_by_due_time(board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "JOB_PAGE", 2)
    milestones = [board.created(day=day) for day in ("2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03")]
    board.hub.clock.advance(30 * DAY)
    assert _job(board) == 4
    assert all(board.transitions(milestone)[-1][1] == "overdue" for milestone in milestones)


def test_the_job_leaves_a_milestone_that_ended_meanwhile(board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    milestone = board.created(day="2026-11-30")
    board.hub.clock.advance(30 * DAY)
    real = service._lock

    def cancelled_meanwhile(connection: Any, milestone_id: Any) -> service.Row:
        connection.execute(
            "UPDATE hub.milestone SET cancelled_at = %s, cancelled_by = created_by WHERE id = %s",
            (board.now(), milestone_id),
        )
        return real(connection, milestone_id)

    monkeypatch.setattr(service, "_lock", cancelled_meanwhile)
    assert _job(board) == 0
    assert [row[1] for row in board.transitions(milestone)] == ["open"]


def test_the_job_does_nothing_while_the_feature_is_off(board: Board) -> None:
    milestone = board.created(day="2026-11-30")
    board.hub.clock.advance(30 * DAY)
    assert _job(board, Switches("stg")) == 0
    assert [row[1] for row in board.transitions(milestone)] == ["open"]
    assert _job(board) == 1


def test_the_job_and_a_write_that_meet_record_one_transition(board: Board) -> None:
    scene = board.scene
    milestone = board.created(day="2027-06-01", responsible=scene.writer)
    link = board.link()
    assert board.add_pr(scene.writer, milestone, link).status_code == 200
    board.watch(link, "closed")
    barrier = threading.Barrier(3)
    errors: list[BaseException] = []

    def job() -> None:
        try:
            barrier.wait(timeout=60)
            _job(board)
        except BaseException as error:
            errors.append(error)

    def write() -> None:
        try:
            barrier.wait(timeout=60)
            board.item(scene.writer, milestone)
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=job), threading.Thread(target=job), threading.Thread(target=write)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    assert errors == []
    states = [row[1] for row in board.transitions(milestone)]
    assert states == ["open", "at_risk"]
    assert [kind for _, kind, _ in board.notifications(milestone)] == ["milestone.at_risk"]
