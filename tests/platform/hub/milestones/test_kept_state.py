"""The kept state of a pull request of a milestone (`hub.milestone_pr.state`, migration
`20261226105659_milestone_pr_state`): it follows every write of the link row and of its watch, equals the state
`rule.pr_state` names, an ended row keeps its last one, the job corrects a row that differs, and the milestone list
counts what the milestone itself shows."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent_hub.milestones import jobs
from agent_hub.milestones import state as rule
from tests.platform.hub.milestones.support import Board, Link


def _linked(board: Board, milestone: str, link: Link) -> str:
    response = board.add_pr(board.scene.admin, milestone, link)
    assert response.status_code == 200, response.text
    return str(response.json()["pr"]["id"])


def _kept(board: Board, link: Link) -> list[str]:
    return [row[0] for row in board.rows("SELECT state FROM hub.milestone_pr WHERE tag = %s ORDER BY id", link.tag)]


def _same_as_shown(board: Board, milestone: str) -> None:
    """The list and the milestone name the same state, reasons and figures."""
    shown = board.shown(board.scene.admin, milestone)["milestone"]
    (listed,) = [item for item in board.listed(board.scene.admin).json()["items"] if item["id"] == milestone]
    assert listed == shown


def test_the_kept_state_follows_the_link_and_its_watch(board: Board) -> None:
    milestone, link = board.created(), board.link()
    _linked(board, milestone, link)
    assert _kept(board, link) == [rule.PR_OPEN]
    for watched, state in (
        ("clean", rule.PR_OPEN),
        ("closed", rule.CLOSED),
        ("clean", rule.PR_OPEN),
        ("merged", rule.MERGED),
        ("closed", rule.CLOSED),
    ):
        board.watch(link, watched)
        assert _kept(board, link) == [state], watched
        _same_as_shown(board, milestone)
    board.execute("DELETE FROM hub.pr_link_watch WHERE tag = %s", link.tag)
    assert _kept(board, link) == [rule.PR_OPEN]
    for outcome, state in (("closed", rule.CLOSED), ("merged", rule.MERGED), (None, rule.PR_OPEN)):
        board.outcome(link, outcome)
        assert _kept(board, link) == [state], outcome
        _same_as_shown(board, milestone)
    board.remove_link(link)
    assert _kept(board, link) == [rule.MISSING]
    _same_as_shown(board, milestone)
    board.link(link.task)
    assert _kept(board, link) == [rule.PR_OPEN]


@pytest.mark.parametrize("ended", ["merged", "closed"])
def test_a_pull_request_that_ended_before_is_kept_as_ended(board: Board, ended: str) -> None:
    milestone, reported, watched = board.created(), board.link(number=1), board.link(number=2)
    board.outcome(reported, ended)
    board.watch(watched, ended)
    board.item(board.scene.admin, milestone)  # an item that is not done keeps the milestone from being reached
    _linked(board, milestone, reported)
    _linked(board, milestone, watched)
    assert (_kept(board, reported), _kept(board, watched)) == ([ended], [ended])


def test_a_watch_first_written_as_ended_is_kept(board: Board) -> None:
    milestone, link = board.created(), board.link()
    _linked(board, milestone, link)
    board.watch(link, "merged")
    assert _kept(board, link) == [rule.MERGED]


def test_an_ended_row_keeps_its_last_state_and_every_milestone_gets_the_new_one(board: Board) -> None:
    first, second, link = board.created(), board.created(), board.link()
    ended = _linked(board, first, link)
    _linked(board, second, link)
    assert board.end_pr(board.scene.admin, first, ended).status_code == 200
    third = board.created()
    _linked(board, third, link)
    board.outcome(link, "closed")
    kept = dict(board.rows("SELECT id::text, state FROM hub.milestone_pr WHERE tag = %s", link.tag))
    assert kept.pop(ended) == rule.PR_OPEN
    assert sorted(kept.values()) == [rule.CLOSED, rule.CLOSED]


def test_the_job_corrects_a_state_that_differs_from_the_link(board: Board) -> None:
    """Two transactions that did not see each other leave such a row (the migration's head)."""
    milestone, link, right = board.created(), board.link(number=1), board.link(number=2)
    _linked(board, milestone, link)
    _linked(board, milestone, right)
    board.execute("UPDATE hub.milestone_pr SET state = 'closed' WHERE tag = %s", link.tag)
    context = SimpleNamespace(
        config=SimpleNamespace(features=board.hub.config.features), pool=board.hub.pool, clock=board.hub.clock
    )
    jobs.evaluate(context)
    assert (_kept(board, link), _kept(board, right)) == ([rule.PR_OPEN], [rule.PR_OPEN])
    _same_as_shown(board, milestone)


def test_the_list_counts_the_parts_of_every_milestone(board: Board) -> None:
    admin = board.scene.admin
    full, empty = board.created(), board.created()
    for number, outcome in enumerate(("merged", "closed", None), start=1):
        link = board.link(number=number)
        _linked(board, full, link)
        board.outcome(link, outcome)
    board.remove_link(board.link(number=9))  # a removed link outside every milestone changes nothing
    done, _open = board.item(admin, full), board.item(admin, full)
    assert board.tick(admin, full, done).status_code == 200
    assert board.add_task(admin, full, board.task()).status_code == 200
    items = {item["id"]: item for item in board.listed(admin).json()["items"]}
    assert set(items) == {full, empty}
    for milestone in (full, empty):
        assert items[milestone] == board.shown(admin, milestone)["milestone"]
