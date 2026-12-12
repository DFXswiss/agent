"""U-HUB-milestones (ADR-1049 sections 3, 4 and 12): a milestone end to end at the hub. A person creates it, adds a
checklist item, links the pull request a session's device registered for its task and ticks the item; the device
reports what became of the pull request through `POST /v1/device/pr-outcomes` (closed, reopened, merged - what its
GitHub client found); each pass of the job `milestones.evaluate` turns the state, records each transition once and
notifies the responsible person of each transition to at risk and reached exactly once."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from agent_hub.milestones import jobs
from tests.platform.hub.milestones.support import Board, Link, at
from tests.platform.hub.stream.support import device_key


def _job(board: Board) -> int:
    """One pass of the job with the hub's own configuration (the feature on), pool and clock."""
    hub = board.hub
    return jobs.evaluate(SimpleNamespace(config=hub.config, pool=hub.pool, clock=hub.clock))


def _report(board: Board, session: str, link: Link, outcome: str) -> Any:
    """The device of the session reports the outcome of the pull request of its link row."""
    board.hub.clock.advance(1)
    item = {"session_id": session, "epoch": link.epoch, "tag": link.tag, "outcome": outcome, "at": at(board.now())}
    client = board.hub.client(device_key(board.hub.keys, board.scene.device, board.org))
    response = client.post("/v1/device/pr-outcomes", json={"items": [item]})
    assert response.status_code == 200, response.text
    return response.json()


def test_reported_outcomes_turn_a_milestone_until_it_is_reached(board: Board) -> None:
    scene = board.scene
    task, session = scene.start_session()
    link = board.link(task, session=session)
    milestone = board.created(day="2027-06-01", responsible=scene.writer)
    item = board.item(scene.writer, milestone)
    assert board.add_pr(scene.writer, milestone, link).json()["created"] is True
    assert board.add_task(scene.writer, milestone, task).json()["created"] is True
    ticked = board.tick(scene.writer, milestone, item).json()["milestone"]
    assert (ticked["state"], ticked["reasons"]) == ("open", ["prs_open"])
    assert _job(board) == 0

    # closed without a merge: at risk on the next pass, whatever the date
    _report(board, session, link, "closed")
    assert _job(board) == 1
    shown = board.shown(scene.writer, milestone)
    assert (shown["milestone"]["state"], shown["milestone"]["reasons"]) == ("at_risk", ["pr_closed"])
    assert [pr["state"] for pr in shown["prs"]] == ["closed"]
    assert shown["missing"] == {"prs": [shown["prs"][0]["id"]], "items": []}

    # reopened: open again, nobody is told
    _report(board, session, link, "open")
    assert _job(board) == 1
    assert board.shown(scene.writer, milestone)["milestone"]["state"] == "open"

    # merged: reached, once
    _report(board, session, link, "merged")
    assert _job(board) == 1
    assert _job(board) == 0
    shown = board.shown(scene.writer, milestone)
    assert shown["milestone"]["state"] == "reached"
    assert shown["milestone"]["reached_at"] == at(board.now())
    assert shown["milestone"]["figures"]["prs"] == {"total": 1, "merged": 1, "open": 0, "closed": 0, "missing": 0}
    assert shown["missing"] == {"prs": [], "items": []}

    assert [row[1:4] for row in board.transitions(milestone)] == [
        ("at_risk", ["empty"], "write"),
        ("open", ["items_open"], "write"),
        ("at_risk", ["pr_closed"], "job"),
        ("open", ["prs_open"], "job"),
        ("reached", [], "job"),
    ]
    assert [kind for _, kind, _ in board.notifications(milestone)] == [
        "milestone.at_risk",
        "milestone.at_risk",
        "milestone.reached",
    ]
    assert {recipient for recipient, _, _ in board.notifications(milestone)} == {scene.writer.id}

    # latched: a later report changes nothing, and the overview lists it among the ended ones
    _report(board, session, link, "closed")
    assert _job(board) == 0
    assert board.shown(scene.writer, milestone)["milestone"]["state"] == "reached"
    assert [found["id"] for found in board.listed(scene.writer, state="ended").json()["items"]] == [milestone]
    assert board.listed(scene.writer).json()["items"] == []
