"""What a webhook delivery changes of a pull request of a covered repository (ADR-4518,
`agent_hub.pulls.covered.delivery`), on a real PostgreSQL with the payloads the GitHub double sends: the fields of a
`pull_request` at once, and for the rest one mark for the next read, at most one read a minute."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import timedelta
from typing import Any

import pytest

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import CheckRun, CommitStatus, Pull, Repo
from agent_hub.pulls.covered import delivery, store
from tests.platform.hub.pulls.covered.support import HEAD, HOME, ORG, OTHER, World

NAME = "invented-org/tool"
SHOWN = "title, author, draft, labels, state, base, head_sha, ci, mergeable, merge_ready"


def github(name: str = "Tool", head: str = HEAD) -> Repo:
    found = Repo("Invented-Org", name, 7, 70, "Organization", True, "main", None, 0)
    found.refs["refs/heads/feature"] = head
    found.refs["refs/heads/main"] = "d" * 40
    return found


def pull(number: int = 12, **change: Any) -> Pull:
    values: dict[str, Any] = {
        "number": number,
        "id": 1200 + number,
        "title": "Add a thing",
        "body": None,
        "head": "feature",
        "base": "main",
        "draft": False,
        "state": "open",
        "user": "octocat",
        "created": 1000,
        "labels": ["ci"],
    }
    return Pull(**{**values, **change})


@pytest.fixture
def covered(world: World) -> World:
    world.hook("invented-org")
    world.core(HOME)
    world.reach(HOME, NAME)
    world.pass_()
    return world


def hand(world: World, event: str, payload: Mapping[str, Any]) -> None:
    with world.writer.transaction():
        delivery.from_delivery(world.writer, event, payload, world.clock())


def opened(world: World, number: int = 12, at: int = 1000, head: str = HEAD, **change: Any) -> None:
    hand(world, "pull_request", gh.pull_request(github(head=head), pull(number, **change), "opened", at))


def seconds(world: World, number: int = 12) -> float | None:
    """The seconds until the pull request is read."""
    (at,) = world.pull(number, "due_at")
    return None if at is None else (at - world.clock()).total_seconds()


def claimed(world: World, number: int = 12) -> None:
    store.claim(world.writer, world.repo(NAME), number, world.clock())


def test_an_opened_pull_request_shows_at_once_and_is_read_at_once(covered: World) -> None:
    opened(covered)
    row = covered.pull(12, SHOWN)
    assert row == ("Add a thing", "octocat", False, ["ci"], "open", "main", HEAD, "none", None, False)
    assert covered.pull(12, "read_at, asked_at, changed_at = updated_at, org_id::text") == (None, None, True, ORG)
    assert seconds(covered) == 0
    assert covered.one("SELECT count(*) FROM hub.core_pull") == (0,)


def test_an_edited_and_a_closed_pull_request(covered: World) -> None:
    opened(covered)
    covered.clock.advance(10)
    opened(covered, at=2000, title="Add another thing")
    assert covered.pull(12, "title, changed_at") == ("Add another thing", covered.clock())
    changed = covered.pull(12, "changed_at")
    covered.clock.advance(10)
    opened(covered, at=2100, title="Add another thing")  # nothing a list shows changed
    assert covered.pull(12, "changed_at") == changed
    opened(covered, at=1500, title="An older delivery that came late")
    assert covered.pull(12, "title") == ("Add another thing",)
    hand(
        covered,
        "pull_request",
        gh.pull_request(github(), pull(state="merged", merged_at=3000, closed=3000), "closed", 3000),
    )
    assert covered.pull(12, "state, due_at, merge_ready, closed_at IS NOT NULL") == ("merged", None, False, True)
    # one the hub does not hold is no open pull request: nothing to keep
    hand(covered, "pull_request", gh.pull_request(github(), pull(13, state="closed"), "closed", 3000))
    assert covered.one("SELECT count(*) FROM hub.covered_pull") == (1,)


def test_a_new_head_has_no_check_and_no_merge_state_yet(covered: World) -> None:
    opened(covered)
    covered.writer.execute(
        "UPDATE hub.covered_pull SET ci = 'success', rollup = 'SUCCESS', mergeable = 'clean', mergeable_current = true"
    )
    opened(covered, at=1100)
    assert covered.pull(12, "ci, mergeable_current") == ("success", True)
    opened(covered, at=1200, base="release")  # another base: the merge state is worked out anew
    assert covered.pull(12, "ci, mergeable, mergeable_current") == ("success", "clean", False)
    opened(covered, at=1300, base="release", head=OTHER)
    assert covered.pull(12, "head_sha, ci, rollup, mergeable") == (OTHER, "none", None, None)


def test_a_payload_without_a_field_marks_the_read(covered: World) -> None:
    opened(covered)
    covered.writer.execute("UPDATE hub.covered_pull SET due_at = NULL")
    payload = gh.pull_request(github(), pull(title="Another"), "edited", 1200)
    del payload["pull_request"]["user"]
    hand(covered, "pull_request", payload)
    assert covered.pull(12, "title") == ("Add a thing",)
    assert seconds(covered) == 0
    del payload["pull_request"]["number"]
    payload.pop("number", None)
    hand(covered, "pull_request", payload)


def test_a_check_marks_the_pull_requests_of_its_head(covered: World) -> None:
    opened(covered)
    opened(covered, 13, head=OTHER)
    done = {
        "check_run": gh.check_run(github(), CheckRun(5, "test", HEAD, "completed", "failure"), "completed", 1500),
        "check_suite": gh.check_suite(github(), HEAD, "completed", 1500, conclusion="success"),
        "status": gh.status(github(), CommitStatus(5, HEAD, "lint", "success"), 1500),
    }
    for event, payload in done.items():
        covered.writer.execute("UPDATE hub.covered_pull SET due_at = NULL")
        hand(covered, event, payload)
        assert (seconds(covered), seconds(covered, 13)) == (0, None), event
    covered.writer.execute("UPDATE hub.covered_pull SET due_at = NULL")
    hand(covered, "status", {**done["status"], "sha": None})
    assert seconds(covered) is None


def test_a_review_and_a_comment_mark_the_read_at_most_once_a_minute(covered: World) -> None:
    opened(covered)
    base = {"repository": gh.repository(github())["repository"]}
    told = {
        "pull_request_review": {**base, "pull_request": {"number": 12}},
        "pull_request_review_comment": {**base, "pull_request": {"number": 12}},
        "issue_comment": {**base, "issue": {"number": 12, "pull_request": {"url": "x"}}},
    }
    for event, payload in told.items():
        covered.writer.execute("UPDATE hub.covered_pull SET due_at = NULL, asked_at = NULL")
        hand(covered, event, payload)
        assert seconds(covered) == 0, event
        # GitHub was asked 20 seconds ago: the next read waits for the minute, however many deliveries come
        claimed(covered)
        assert seconds(covered) == store.CLAIM_SECONDS
        covered.clock.advance(20)
        for _again in range(3):
            hand(covered, event, payload)
        assert seconds(covered) == 40, event
        opened(covered, at=1200)
        assert seconds(covered) == 40
    covered.writer.execute("UPDATE hub.covered_pull SET due_at = NULL")
    for payload in ({**base, "issue": {"number": 12}}, base):  # a comment of an issue is of no pull request
        hand(covered, "issue_comment", payload)
    hand(covered, "push", {**base, "ref": "refs/heads/main"})
    hand(covered, "pull_request_review", {"pull_request": {"number": 12}})
    assert seconds(covered) is None


def test_a_repository_that_is_not_covered_changes_nothing(covered: World) -> None:
    hand(covered, "pull_request", gh.pull_request(github("Unknown"), pull(), "opened", 1000))
    covered.writer.execute("UPDATE hub.covered_repo SET state = 'retired'")
    opened(covered)
    assert covered.one("SELECT count(*) FROM hub.covered_pull") == (0,)


def test_a_failure_leaves_the_relay_s_transaction_whole(
    covered: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    payload = gh.pull_request(github(), pull(), "opened", 1000)

    def failing(connection: Any, *_: Any) -> None:
        connection.execute("UPDATE hub.covered_repo SET state = 'retired'")
        connection.execute("SELECT 1 / 0")

    with covered.writer.transaction():
        delivery.from_delivery_safely(covered.writer, "pull_request", payload, 7, covered.clock())
        monkeypatch.setattr(delivery, "from_delivery", failing)
        with caplog.at_level(logging.WARNING, logger="agent_hub.pulls"):
            delivery.from_delivery_safely(covered.writer, "pull_request", payload, 8, covered.clock())
    assert covered.states() == {NAME: "covered"}
    assert covered.pull(12, "state") == ("open",)
    assert "pulls.covered event=pull_request seq=8 failed (DivisionByZero)" in caplog.text


def test_the_read_of_a_pull_request_is_due_when_a_minute_has_passed(covered: World) -> None:
    opened(covered)
    claimed(covered)
    covered.clock.advance(3)
    opened(covered, at=1300, title="Another")
    assert seconds(covered) == 57
    covered.clock.advance(100)
    opened(covered, at=1400, title="Yet another")
    due = covered.pull(12, "due_at")[0]
    assert due <= covered.clock()
    repo = covered.repo(NAME)
    store.mark(covered.writer, repo, [], covered.clock())  # nothing to mark
    waiting = store.due(covered.writer, ORG, [repo.id], covered.clock(), 5)
    assert waiting == [(repo.id, 12)]
    assert store.due(covered.writer, ORG, [], covered.clock(), 5) == []
    assert store.due(covered.writer, ORG, [repo.id], covered.clock() - timedelta(hours=1), 5) == []
