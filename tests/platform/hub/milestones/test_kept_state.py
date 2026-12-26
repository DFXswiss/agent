"""The kept state of a pull request of a milestone (`hub.milestone_pr.state`, migration
`20261226105659_milestone_pr_state`): it follows every write of the link row and of its watch, equals the state
`rule.pr_state` names, an ended row keeps its last one, the job corrects a row that differs, and the milestone list
counts what the milestone itself shows.

The races have two connections and an order the test decides: a writer of link rows never waits for a row of
`hub.milestone_pr`, and nobody waits for one under the audit lock. A `statement_timeout` ends a wait the design
forbids, so such a test fails instead of hanging."""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.contexts import store
from agent_hub.milestones import jobs
from agent_hub.milestones import state as rule
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.milestones.support import SEALED, Board, Link
from tests.platform.hub.milestones.test_migration import MIGRATIONS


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


def _job(board: Board) -> int:
    """One pass of the job."""
    return jobs.evaluate(
        SimpleNamespace(
            config=SimpleNamespace(features=board.hub.config.features), pool=board.hub.pool, clock=board.hub.clock
        )
    )


@contextmanager
def _open_transaction(board: Board) -> Iterator[Any]:
    """A connection of its own in an open transaction whose statements wait 5 seconds at most."""
    with board.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL statement_timeout = '5s'")
        yield connection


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
    _job(board)
    assert (_kept(board, link), _kept(board, right)) == ([rule.PR_OPEN], [rule.PR_OPEN])
    _same_as_shown(board, milestone)


@pytest.mark.parametrize("written", ["unlink", "link"])
def test_a_persons_link_and_the_end_in_the_milestone_never_deadlock(
    board: Board, monkeypatch: pytest.MonkeyPatch, written: str
) -> None:
    """`pr unlink` and `pr link` hold the milestone's row through the trigger and take the audit lock next. Between the
    two `unlink_pr` ends that row: it waits for it before the audit lock, so the person's write takes the lock and
    commits, and the end goes through after it."""
    milestone, link = board.created(), board.link()
    ended = _linked(board, milestone, link)
    if written == "link":
        board.remove_link(link)
    real = store._org_of
    ends: list[Future[Any]] = []

    def between(connection: Any, wg_id: UUID) -> UUID:
        """Called after the write of the link row and before its audit row."""
        ends.append(worker.submit(board.end_pr, board.scene.admin, milestone, ended))
        until_waiting(board.hub.pool, what="the end of the pull request in the milestone")
        return real(connection, wg_id)

    monkeypatch.setattr(store, "_org_of", between)
    key: dict[str, Any] = {"epoch": link.epoch, "tag": link.tag, "now": board.now()}
    person, wg = UUID(board.scene.writer.id), UUID(link.wg)
    with ThreadPoolExecutor(max_workers=1) as worker:
        with _open_transaction(board) as connection:
            if written == "unlink":
                store.unlink(connection, person, wg, **key)
            else:
                store.link_by_user(connection, person, wg, sealed=SEALED, task_id=link.task, **key)
        (end,) = ends
        response = end.result(timeout=10)
    assert response.status_code == 200, response.text
    assert board.shown(board.scene.admin, milestone)["prs"] == []
    state = rule.MISSING if written == "unlink" else rule.PR_OPEN
    assert _kept(board, link) == [state]  # the trigger wrote it before the row ended


def test_two_writers_of_the_same_links_in_another_order_never_wait(board: Board) -> None:
    """An outcome report and a watch report over the same two pull requests: each skips the row the other holds, and the
    job corrects what was skipped."""
    milestone, first, second = board.created(), board.link(number=1), board.link(number=2)
    board.item(board.scene.admin, milestone)  # an item that is not done keeps the milestone from being reached
    _linked(board, milestone, first)
    _linked(board, milestone, second)
    with _open_transaction(board) as outcomes, _open_transaction(board) as watch:
        board.outcome(first, "closed", outcomes)
        board.watch(second, "merged", watch)
        board.outcome(second, "closed", outcomes)
        board.watch(first, "merged", watch)
    assert (_kept(board, first), _kept(board, second)) == ([rule.CLOSED], [rule.MERGED])  # merged is the state of both
    _job(board)
    assert (_kept(board, first), _kept(board, second)) == ([rule.MERGED], [rule.MERGED])
    _same_as_shown(board, milestone)


def test_a_held_row_is_skipped_by_the_trigger_and_by_the_job(board: Board) -> None:
    milestone, link = board.created(), board.link()
    _linked(board, milestone, link)
    with ThreadPoolExecutor(max_workers=1) as worker, _open_transaction(board) as holder:
        holder.execute("SELECT 1 FROM hub.milestone_pr WHERE tag = %s FOR NO KEY UPDATE", (link.tag,))
        with _open_transaction(board) as report:
            board.outcome(link, "closed", report)
        assert _kept(board, link) == [rule.PR_OPEN]
        assert worker.submit(_job, board).result(timeout=5) == 1  # the transition comes from the link row
        assert _kept(board, link) == [rule.PR_OPEN]
    _job(board)
    assert _kept(board, link) == [rule.CLOSED]
    _same_as_shown(board, milestone)


def test_an_ended_milestone_is_listed_by_its_link_rows(board: Board) -> None:
    """No job corrects the kept state of a reached or cancelled milestone, so its list does not read it."""
    admin = board.scene.admin
    milestone, empty = board.created(), board.created()
    links = [board.link(number=number) for number in range(1, 7)]
    for link in links:
        _linked(board, milestone, link)
    assert board.add_task(admin, milestone, links[0].task).status_code == 200
    for ended in (milestone, empty):
        assert board.cancel(admin, ended).status_code == 200
    reported, watched, closed, both, _open, removed = links
    board.outcome(reported, "merged")
    board.watch(watched, "merged")
    board.watch(closed, "closed")
    board.outcome(both, "closed")
    board.watch(both, "merged")
    board.remove_link(removed)
    board.execute("UPDATE hub.milestone_pr SET state = 'closed'")
    listed = {item["id"]: item for item in board.listed(admin, state="ended").json()["items"]}
    assert listed == {ended: board.shown(admin, ended)["milestone"] for ended in (milestone, empty)}
    assert listed[milestone]["figures"]["prs"] == {"total": 6, "merged": 3, "open": 1, "closed": 1, "missing": 1}


def test_the_migration_fills_the_state_after_its_triggers() -> None:
    """An end between the fill and the triggers would be lost (the migration's head)."""
    text = (MIGRATIONS / "20261226105659_milestone_pr_state.sql").read_text(encoding="utf-8")
    statements = [line for line in text.splitlines() if line.startswith(("UPDATE ", "CREATE TRIGGER "))]
    assert [line.split()[0] for line in statements] == ["CREATE"] * 6 + ["UPDATE"]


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
