"""What a webhook delivery changes of a pull request of a covered repository (ADR-4518,
`agent_hub.pulls.covered.delivery`), on a real PostgreSQL with the payloads the GitHub double sends: the fields of a
`pull_request` at once, and for the rest one mark for the next read, at most one read a minute."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Mapping
from dataclasses import replace
from datetime import timedelta
from functools import partial
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import CheckRun, CommitStatus, Pull, Repo
from agent_hub.pulls import shown
from agent_hub.pulls import store as core_store
from agent_hub.pulls.covered import created, delivery, repos, store
from agent_hub.records import outside
from tests.platform.hub.pulls.covered.support import HEAD, HOME, ORG, OTHER, World, fact

NAME = "invented-org/tool"
SHOWN = "title, author, draft, labels, state, base, head_sha, ci, mergeable, merge_ready"


def github(name: str = "Tool", head: str = HEAD) -> Repo:
    found = Repo("Invented-Org", name, 71, 70, "Organization", True, "main", None, 0)  # 71: GitHub's ID of it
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
    assert covered.pull(12, "title, generation") == ("Add another thing", 3)  # each delivery that wrote took a turn
    hand(
        covered,
        "pull_request",
        gh.pull_request(github(), pull(state="merged", merged_at=3000, closed=3000), "closed", 3000),
    )
    assert covered.pull(12, "state, due_at, merge_ready, closed_at IS NOT NULL") == ("merged", None, False, True)
    assert covered.pull(12, "generation") == (4,)
    # one the hub does not hold is kept as ended: its first full read may be on its way with an older answer, which
    # finds this row then and writes nothing (`store.write_read`)
    hand(covered, "pull_request", gh.pull_request(github(), pull(13, state="closed", closed=3000), "closed", 3000))
    assert covered.pull(13, "state, due_at, generation") == ("closed", None, 5)  # one order across all of them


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


def test_a_pushs_delivery_names_the_head_of_the_platforms_row_until_the_pull_request_ends(covered: World) -> None:
    """What a review record outside the core repositories asks (`outside.told_at`, #5878): the delivery of a push names
    the new head with GitHub's own time, and that of the end names none any more."""
    row = covered.recorded_pull(NAME, 12, covered.task())
    opened(covered)
    ask = partial(outside.told_at, covered.writer, row)
    assert (ask(HEAD), ask(OTHER)) == (covered.pull(12, "updated_at")[0], None)
    opened(covered, at=1300, head=OTHER)
    assert (ask(HEAD), ask(OTHER)) == (None, covered.pull(12, "updated_at")[0])
    ended = pull(state="closed", closed=1400)
    hand(covered, "pull_request", gh.pull_request(github(head=OTHER), ended, "closed", 1400))
    assert ask(OTHER) is None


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


# --- a repository GitHub archives or takes out of the archive


def told(world: World, action: str, name: str = "Tool") -> list[UUID]:
    """GitHub delivers a `repository` event of the action now, as the relay hands it on."""
    payload = {"action": action, **gh.repository(github(name))}
    with world.writer.transaction():
        return delivery.repository_told(world.writer, action, payload, world.clock(), world.clock())


def kept_outside(world: World) -> dict[str, Any]:
    """The stored row a request reads of the repositories outside the figures, as an admin gets it."""
    return shown.outside(world.writer, UUID(ORG), True)


REPO_ROW = "SELECT state, archived, archive_told_at, due_at, reconciled_at, read_failure FROM hub.covered_repo"


def test_an_archived_repository_leaves_the_figures_with_its_delivery_and_comes_back_with_the_next(
    covered: World,
) -> None:
    """Review 2 of #4615 (the merge blocker): GitHub's word of the archive came only with the list of what the
    installations reach, every 300 s, and the minute job. Both actions change the repository, what is read of it and the
    stored row of the repositories outside the figures in the delivery's own transaction: no pass of a job and no moved
    clock lies between the delivery and what a request answers."""
    opened(covered)
    at = covered.clock()
    settled = "UPDATE hub.covered_repo SET reconciled_at = %s, read_at = %s, due_at = 'infinity'"
    covered.writer.execute(settled, (at, at))
    with covered.writer.transaction():
        shown.keep_outside(covered.writer, UUID(ORG))
    assert covered.countable() == [(NAME, True)]
    assert kept_outside(covered) == {"unreadable_total": 0, "unreadable": [], "pending_total": 0, "pending": []}

    assert told(covered, "archived") == [UUID(ORG)]
    assert covered.one(REPO_ROW) == ("archived", True, at, at, None, None)
    assert covered.countable() == []
    assert covered.unreadable() == [(NAME, "archived")]
    assert store.readable(covered.writer, ORG) == []
    assert store.named(covered.writer, NAME) == []  # no delivery of a pull request is taken over for it any more
    named = [{"name": NAME, "reason": "archived"}]
    assert kept_outside(covered) == {"unreadable_total": 1, "unreadable": named, "pending_total": 0, "pending": []}
    assert told(covered, "archived") == []  # said again: nothing changes, and nobody is told

    assert told(covered, "unarchived") == [UUID(ORG)]
    assert covered.one(REPO_ROW) == ("covered", False, at, at, None, None)  # read anew at once
    assert [repo.full_name for repo in store.readable(covered.writer, ORG)] == [NAME]
    assert covered.countable() == [(NAME, False)]  # counted again with its next complete reconciliation
    named = [{"name": NAME, "reason": "not_read_yet"}]
    assert kept_outside(covered) == {"unreadable_total": 0, "unreadable": [], "pending_total": 1, "pending": named}
    assert covered.one("SELECT count(*) FROM hub.core_repo WHERE full_name = %s", NAME) == (0,)


def test_a_repository_delivery_of_another_kind_changes_nothing(
    covered: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    before = covered.one(REPO_ROW)
    assert told(covered, "edited") == []
    assert told(covered, "archived", "Unknown") == []
    payload = {"action": "archived", **gh.repository(github())}
    with covered.writer.transaction():
        assert delivery.repository_told_safely(covered.writer, "push", payload, covered.clock(), covered.clock()) == []
        assert delivery.repository_told(covered.writer, "archived", {}, covered.clock(), covered.clock()) == []
    assert covered.one(REPO_ROW) == before
    # an older delivery that is relayed after a newer one does not take the newer word back
    assert told(covered, "unarchived") == []
    newer = covered.clock()
    with covered.writer.transaction():
        older = newer - timedelta(seconds=30)
        assert delivery.repository_told(covered.writer, "archived", payload, older, newer) == []
    assert covered.one("SELECT state, archived, archive_told_at FROM hub.covered_repo") == ("covered", False, newer)
    # a row that is not read keeps its state and takes the word for the pass that covers it again
    covered.clock.advance(60)
    covered.writer.execute("UPDATE hub.covered_repo SET state = 'not_installed'")
    assert told(covered, "archived") == []
    assert covered.one("SELECT state, archived FROM hub.covered_repo") == ("not_installed", True)
    # a failure rolls back alone and is logged
    with covered.writer.transaction():
        covered.writer.execute("UPDATE hub.covered_repo SET state = 'covered'")
        broken = {"action": "unarchived", "repository": {"full_name": "invented-org/tool"}}
        monkeypatch.setattr(delivery, "TOLD", "SELECT 1 / 0")
        with caplog.at_level(logging.WARNING, logger="agent_hub.pulls"):
            at = covered.clock()
            assert delivery.repository_told_safely(covered.writer, "repository", broken, at, at) == []
    assert covered.one("SELECT state, archived FROM hub.covered_repo") == ("covered", True)
    assert "pulls.covered event=repository failed (DivisionByZero)" in caplog.text


def test_a_delivery_of_another_repository_that_had_the_name_changes_nothing(covered: World) -> None:
    """Review 2 of #4657 at `da769804`: the delivery was matched by the name alone. GitHub gives the name of a renamed
    or deleted repository to another one, and a delivery can arrive late: the row that keeps GitHub's ID takes the
    word only of a delivery of that ID. Red before: the late delivery archived the repository that has the name now."""
    covered.facts = {NAME: fact(github_id=71)}
    covered.reach(HOME, NAME)
    covered.pass_()
    before = covered.one(REPO_ROW)
    assert covered.one("SELECT github_id FROM hub.covered_repo") == (71,)
    late = {"action": "archived", **gh.repository(github())}
    late["repository"] = {**late["repository"], "id": 72}
    with covered.writer.transaction():
        assert delivery.repository_told(covered.writer, "archived", late, covered.clock(), covered.clock()) == []
    assert covered.one(REPO_ROW) == before
    assert covered.unreadable() == []
    assert told(covered, "archived") == [UUID(ORG)]  # the delivery of the repository itself
    assert covered.unreadable() == [(NAME, "archived")]


def test_a_late_delivery_of_a_pull_request_of_the_repository_that_had_the_name_writes_nothing(covered: World) -> None:
    """Review 2 of #4657 at `54c571f6`: a `pull_request` delivery was taken by the name alone. A late close of a
    repository that had the name before wrote a row with a new turn for the repository that has it now, and the first
    read of that one's pull request of the same number, on its way, then wrote nothing. A row that keeps GitHub's ID
    takes only a delivery of that ID; a check of the other repository marks nothing either."""
    covered.facts = {NAME: fact(github_id=71)}
    covered.reach(HOME, NAME)
    covered.pass_()
    former = Repo("Invented-Org", "Tool", 72, 70, "Organization", True, "main", None, 0)
    former.refs |= {"refs/heads/feature": HEAD, "refs/heads/main": "d" * 40}
    hand(covered, "pull_request", gh.pull_request(former, pull(state="closed", closed=3000), "closed", 3000))
    assert covered.one("SELECT count(*) FROM hub.covered_pull") == (0,)
    opened(covered)  # the delivery of the repository itself
    assert covered.pull(12, "state") == ("open",)
    covered.writer.execute("UPDATE hub.covered_pull SET due_at = NULL")
    hand(covered, "pull_request", gh.pull_request(former, pull(state="closed", closed=3000), "closed", 3000))
    hand(covered, "check_run", gh.check_run(former, CheckRun(1, "test", HEAD, "completed", "failure"), "completed", 1))
    assert covered.pull(12, "state, due_at") == ("open", None)


def test_the_pull_requests_held_under_a_name_end_when_another_repository_takes_it(
    covered: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4657 at `470f8037`: the pull requests of a repository stayed under its name when another one took
    the name, and an ended one with a later `updated_at` kept the new repository's open pull request of the same
    number out for good. When GitHub's ID of a name changes, by the list of the installations or by the reader's own
    answer, the rows held under it are ended and step behind every answer of the new repository."""
    held = "SELECT array_agg(state ORDER BY number), max(updated_at) = 'epoch', max(generation) FROM hub.covered_pull"
    covered.facts = {NAME: fact(github_id=71)}
    covered.reach(HOME, NAME)
    covered.pass_()
    opened(covered, at=5000)
    hand(covered, "pull_request", gh.pull_request(github(), pull(13, state="closed", closed=9000), "closed", 9000))
    covered.facts = {NAME: fact(github_id=72)}
    covered.reach(HOME, NAME)
    covered.pass_(60)
    assert covered.one(held) == (["closed", "closed"], True, 0)
    other = Repo("Invented-Org", "Tool", 72, 70, "Organization", True, "main", None, 0)
    other.refs |= {"refs/heads/feature": HEAD, "refs/heads/main": "d" * 40}
    for number in (12, 13):  # older than the rows of the repository before were: written all the same
        hand(covered, "pull_request", gh.pull_request(other, pull(number), "opened", 1000))
    assert covered.one(held) == (["open", "open"], False, covered.pull(13, "generation")[0])
    # the reader learns of another ID with GitHub's answer of the list
    with covered.writer.transaction():
        at, kept = covered.clock(), covered.repo(NAME)
        store.write_listed(covered.writer, kept, github_id=73, private=True, default_branch="main", now=at)
    assert covered.one(held) == (["closed", "closed"], True, 0)
    assert covered.one("SELECT github_id FROM hub.covered_repo") == (73,)
    # Review 1 at `02071215`: a pass of the job that read the row before the reader wrote the new ID ends nothing a
    # second time; what the new repository's deliveries wrote since stays
    other = Repo("Invented-Org", "Tool", 73, 70, "Organization", True, "main", None, 0)
    other.refs |= {"refs/heads/feature": HEAD, "refs/heads/main": "d" * 40}
    hand(covered, "pull_request", gh.pull_request(other, pull(), "opened", 2000))
    covered.facts = {NAME: fact(github_id=73)}
    covered.reach(HOME, NAME)
    read = repos._rows

    def before(connection: Any, org: UUID) -> Any:
        return {name: replace(row, github_id=72) for name, row in read(connection, org).items()}

    monkeypatch.setattr(repos, "_rows", before)
    covered.pass_(60)
    assert covered.pull(12, "state, updated_at > 'epoch'") == ("open", True)


def registered(world: World, number: int, task: UUID, tag: str, *, named: bool = True) -> UUID:
    """A session of the task created the pull request `number` of `NAME` now: its link, with the name its device gave
    (`named`), and the involvement row of the operation, whose ID is the answer."""
    if named:
        world.linked(NAME, number, task, tag)
    row = uuid4()
    world.writer.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " VALUES (%s, %s, 1, %s, %s, %s, 'created', %s, %s, %s)",
        (row, ORG, tag * 42 + "A", task, uuid4(), "I" * 378 + "Q", world.clock(), world.clock()),
    )
    return row


def test_a_pull_request_of_the_same_number_and_head_inherits_nothing_of_the_repository_before(
    covered: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #4657 (to-do 01a2cd99-444e-74a6-bbc2-81886faae4e9, ADR-4675): the pull requests held under a name
    another repository took were ended, and kept that the platform created them and which task answered for them. The
    registration, the link and the review record name the pull request by the repository's name, so the first delivery
    of the new repository that reused the number and the head got all of it back. The row loses both now, and what
    those tables said before the name was taken is of the repository before. Red before: `platform` stayed on the
    ended row and came to the new pull request, with the task and the review of the one before."""
    monkeypatch.setattr(created, "STATE", created._State())
    monkeypatch.setattr(core_store, "review2_model", lambda repo, base: None)
    covered.facts = {NAME: fact(github_id=71)}
    covered.reach(HOME, NAME)
    covered.pass_()
    before, later = covered.task(1), covered.task(2)
    record = covered.recorded_pull(NAME, 12, before)
    covered.review(record, 1)
    registered(covered, 12, before, "b")
    opened(covered)
    row = "state, platform, responsible_task, review1_result"
    read: Any = SimpleNamespace(number=12, base="main", head_sha=HEAD)

    def review() -> Any:
        """What a read of the pull request, whose head is `HEAD` in both repositories, takes of the review records."""
        found = store.reviews(covered.writer, covered.repo(NAME), read, [])
        return found["review1_result"], found["review2_result"]

    def walked() -> None:
        """A hub that starts walks over every registration again, and the minute job takes the tasks over."""
        created.STATE.walks = created._State().walks
        created.run_job(covered.context)
        covered.pass_(60)

    walked()
    assert review() == ("no_defect", None)
    covered.writer.execute("UPDATE hub.covered_pull SET review1_result = 'no_defect', review1_head_sha = %s", (HEAD,))
    assert covered.pull(12, row) == ("open", True, before, "no_defect")
    # GitHub gives the name to another repository, and the job learns it
    covered.facts = {NAME: fact(github_id=72)}
    covered.reach(HOME, NAME)
    covered.pass_(60)
    taken = covered.clock()
    assert covered.one("SELECT github_id, name_taken_at FROM hub.covered_repo") == (72, taken)
    assert covered.pull(12, row + ", updated_at = 'epoch'") == ("closed", False, None, None, True)
    # its pull request of the same number, with the same commits pushed anew
    other = Repo("Invented-Org", "Tool", 72, 70, "Organization", True, "main", None, 0)
    other.refs |= {"refs/heads/feature": HEAD, "refs/heads/main": "d" * 40}
    hand(covered, "pull_request", gh.pull_request(other, pull(), "opened", 1000))
    assert covered.pull(12, row + ", head_sha") == ("open", False, None, None, HEAD)
    walked()
    assert covered.pull(12, row) == ("open", False, None, None)
    assert review() == (None, None)
    # what the platform registers of the repository that has the name counts as everywhere
    covered.writer.execute("UPDATE hub.pull_record_pull SET task_id = %s, head_at = %s", (later, covered.clock()))
    covered.review(record, 2, blockers=1)
    registered(covered, 12, later, "c")
    walked()
    assert covered.pull(12, "state, platform, responsible_task") == ("open", True, later)
    assert review() == (None, "defects")  # the record of the repository before still says nothing


def test_a_registration_whose_head_a_read_alone_names_counts_by_its_own_time(
    covered: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #4914: while a session's read alone names the head of a registered pull request, `head_at` is 1970
    and the time of the newest registration stands in `registered_at` (`agent_hub.records.outside`). The time a
    registration is compared by against the time the name was taken is that one. Red before: a registration in the
    repository that has the name now counted as one of 1970, so its pull request got no responsible task and was not
    taken in as one the platform created."""
    monkeypatch.setattr(created, "STATE", created._State())
    monkeypatch.setattr(core_store, "review2_model", lambda repo, base: None)
    covered.facts = {NAME: fact(github_id=71)}
    covered.reach(HOME, NAME)
    covered.pass_()
    opened(covered)
    covered.facts = {NAME: fact(github_id=72)}
    covered.reach(HOME, NAME)
    covered.pass_(60)
    taken = covered.clock()
    other = Repo("Invented-Org", "Tool", 72, 70, "Organization", True, "main", None, 0)
    other.refs |= {"refs/heads/feature": HEAD, "refs/heads/main": "d" * 40}
    hand(covered, "pull_request", gh.pull_request(other, pull(), "opened", 1000))
    # the platform registers the pull request of the repository that has the name; a session's read names its head
    covered.clock.advance(1)
    task = covered.task(1)
    covered.recorded_pull(NAME, 12, task)
    noted = registered(covered, 12, task, "b", named=False)
    aside = "UPDATE hub.pull_record_pull SET head_at = 'epoch', registered_at = %s, noted_by = %s"
    covered.writer.execute(aside, (covered.clock(), noted))
    row = "platform, responsible_task"

    def walked() -> Any:
        """A hub that starts walks over every registration, and the minute job takes the tasks over."""
        created.STATE.walks = created._State().walks
        created.run_job(covered.context)
        covered.pass_(60)
        return covered.pull(12, row)

    assert walked() == (True, task)
    # the same registration from before the name was taken is one of the repository before
    covered.writer.execute("UPDATE hub.pull_record_pull SET registered_at = %s", (taken - timedelta(seconds=1),))
    covered.writer.execute("UPDATE hub.covered_pull SET platform = false, responsible_task = NULL")
    assert walked() == (False, None)


def test_an_ended_link_of_the_repository_before_holds_back_no_registration_in_the_one_that_has_the_name(
    covered: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4914 (to-do 01a2d03b-ae3f-74f4-a612-80c67d66b27d): whether the platform knows a pull request as
    ended was asked of every link that names the repository and the number, also of one from before another repository
    took the name. Such an ended link alone kept a fresh registration in the repository that has the name now, which
    has no link yet, from being taken in. A link counts from the time the name was taken on, as for the end a device
    reports. Red before: the pull request stayed one the platform did not create."""
    monkeypatch.setattr(created, "STATE", created._State())
    monkeypatch.setattr(core_store, "review2_model", lambda repo, base: None)
    covered.facts = {NAME: fact(github_id=71)}
    covered.reach(HOME, NAME)
    covered.pass_()
    registered(covered, 12, covered.task(1), "b")
    opened(covered)

    def walked() -> Any:
        """A hub that starts walks over every registration again."""
        created.STATE.walks = created._State().walks
        created.run_job(covered.context)
        return covered.pull(12, "state, platform")

    assert walked() == ("open", True)
    # its link ends, and GitHub gives the name to another repository
    ended = "UPDATE hub.pr_link SET outcome = 'closed', outcome_at = %s, outcome_seen_at = %s"
    covered.writer.execute(ended, (covered.clock(), covered.clock()))
    covered.facts = {NAME: fact(github_id=72)}
    covered.reach(HOME, NAME)
    covered.pass_(60)
    other = Repo("Invented-Org", "Tool", 72, 70, "Organization", True, "main", None, 0)
    other.refs |= {"refs/heads/feature": HEAD, "refs/heads/main": "d" * 40}
    hand(covered, "pull_request", gh.pull_request(other, pull(), "opened", 1000))
    assert walked() == ("open", False)
    # the platform registers the pull request of that number in the repository that has the name: no link names it yet
    covered.clock.advance(1)
    later = covered.task(2)
    covered.recorded_pull(NAME, 12, later)
    noted = registered(covered, 12, later, "c", named=False)
    covered.writer.execute("UPDATE hub.pull_record_pull SET noted_by = %s, head_at = %s", (noted, covered.clock()))
    assert walked() == ("open", True)


def test_an_older_list_of_the_installations_never_takes_back_the_repository_the_reader_learned(
    covered: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4657 at `d568f9a9`: the reader learned with its own answer that another repository has the name,
    and the job then decided from the list of the installations it kept from before: it wrote the former ID back and
    ended the pull requests of the repository that has the name now. A list GitHub was asked for before the row was
    last read, or at a time nobody kept, says nothing of the ID any more; a pass that read the row before the reader
    wrote a third ID leaves the row to the reader's answer; a list asked later says it anew."""
    held = "SELECT c.github_id, p.state, p.updated_at > 'epoch' FROM hub.covered_repo c, hub.covered_pull p"
    covered.facts = {NAME: fact(github_id=71)}
    covered.reach(HOME, NAME)
    covered.pass_()
    with covered.writer.transaction():
        at, kept = covered.clock(), covered.repo(NAME)
        store.write_listed(covered.writer, kept, github_id=73, private=True, default_branch="main", now=at)
    other = Repo("Invented-Org", "Tool", 73, 70, "Organization", True, "main", None, 0)
    other.refs |= {"refs/heads/feature": HEAD, "refs/heads/main": "d" * 40}
    hand(covered, "pull_request", gh.pull_request(other, pull(), "opened", 2000))
    for asked in (at - timedelta(seconds=5), at, None):
        covered.facts = {NAME: fact(github_id=71, asked_at=asked)}
        covered.reach(HOME, NAME)
        covered.pass_()
        assert covered.one(held) == (73, "open", True), asked
    # the pass read the row when it kept 72, and its list names 74: the reader's 73 came between and stays
    later = at + timedelta(seconds=1)
    covered.facts = {NAME: fact(github_id=74, asked_at=later)}
    covered.reach(HOME, NAME)
    read = repos._rows

    def before(connection: Any, org: UUID) -> Any:
        return {name: replace(row, github_id=72) for name, row in read(connection, org).items()}

    monkeypatch.setattr(repos, "_rows", before)
    covered.pass_(60)
    assert covered.one(held) == (73, "open", True)
    monkeypatch.setattr(repos, "_rows", read)
    covered.pass_(60)  # the list GitHub was asked for after the reader's answer says it anew
    assert covered.one(held) == (74, "closed", False)


def test_a_late_answer_of_the_reader_never_takes_back_the_repository_the_job_learned(covered: World) -> None:
    """Review 2 of #4657 at `cbe34e4d`, the other order: the reader's pass read the row, asked GitHub for the list of
    the repository that had the name, and the job wrote the ID of the one that has it now before that answer was
    stored. The late answer wrote the former ID back and ended the new repository's pull requests. It stores nothing
    now, and a pass that reads the row anew decides. The job's write also starts the repository anew: what was read
    of the one before is no reconciliation of this one (to-do of the same record). Red before: 71 and `closed`."""
    held = "SELECT c.github_id, p.state, p.updated_at > 'epoch' FROM hub.covered_repo c, hub.covered_pull p"
    lane = "SELECT reconciled_at, incomplete_since, due_at <= %s FROM hub.covered_repo"
    covered.facts = {NAME: fact(github_id=71)}
    covered.reach(HOME, NAME)
    covered.pass_()
    read = covered.repo(NAME)  # the reader's pass reads the row and asks GitHub
    at = covered.clock()
    covered.writer.execute("UPDATE hub.covered_repo SET reconciled_at = %s, due_at = 'infinity'", (at,))
    covered.facts = {NAME: fact(github_id=72)}
    covered.reach(HOME, NAME)
    covered.pass_(60)
    assert covered.one(lane, covered.clock()) == (None, None, True)
    other = Repo("Invented-Org", "Tool", 72, 70, "Organization", True, "main", None, 0)
    other.refs |= {"refs/heads/feature": HEAD, "refs/heads/main": "d" * 40}
    hand(covered, "pull_request", gh.pull_request(other, pull(), "opened", 2000))
    with covered.writer.transaction():
        late = store.write_listed(covered.writer, read, github_id=71, private=True, default_branch="main", now=at)
    assert late is None
    assert covered.one(held) == (72, "open", True)
    with covered.writer.transaction():  # the same repository, read with the row as it is: written as ever
        now, kept = covered.clock(), covered.repo(NAME)
        same = store.write_listed(covered.writer, kept, github_id=72, private=True, default_branch="main", now=now)
    assert same is False
    assert covered.one(held) == (72, "open", True)


def test_a_writer_that_counted_before_a_delivery_never_stores_its_older_answer_after_it(
    covered: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4657 at `da769804` (rule E-105): the reader counted the repositories outside the figures, the
    relay committed an `archived` delivery with its own row, and the reader then stored its older answer over it; the
    frame's read named the repository as before until a timed pass. Each writer now takes the organization's turn
    before it reads (`shown.OUTSIDE_TURN`). Here the reader has read all but its last list when the delivery arrives on
    another connection: the delivery waits for the reader's commit and stores the newer answer after it. Red before:
    the delivery committed at once and the reader's row, without the archived repository, was the last one."""
    opened(covered)
    at = covered.clock()
    settled = "UPDATE hub.covered_repo SET reconciled_at = %s, read_at = %s, due_at = 'infinity'"
    covered.writer.execute(settled, (at, at))
    org, pending = UUID(ORG), repos.pending
    done = threading.Event()
    told_of: list[list[UUID]] = []
    threads: list[threading.Thread] = []
    waits = "SELECT count(*) FROM pg_catalog.pg_locks WHERE locktype = 'advisory' AND NOT granted"

    def deliver() -> None:
        payload = {"action": "archived", **gh.repository(github())}
        try:
            with covered.pool.connection() as connection, connection.transaction():
                told_of.append(delivery.repository_told(connection, "archived", payload, at, at))
        finally:
            done.set()

    def meanwhile(connection: Any, org_id: UUID) -> Any:
        found = pending(connection, org_id)
        if not threads:  # the reader has counted; now the delivery arrives
            threads.append(threading.Thread(target=deliver))
            threads[0].start()
            ends = time.monotonic() + 30
            while not done.is_set() and covered.one(waits) == (0,):
                assert time.monotonic() < ends, "the delivery neither ended nor waits"
                time.sleep(0.01)
        return found

    monkeypatch.setattr(repos, "pending", meanwhile)
    with covered.pool.connection() as reader, reader.transaction():
        shown.keep_outside(reader, org)
        assert not done.is_set()  # the delivery waits for this writer's commit
    threads[0].join(30)
    assert told_of == [[org]]
    named = [{"name": NAME, "reason": "archived"}]
    assert kept_outside(covered) == {"unreadable_total": 1, "unreadable": named, "pending_total": 0, "pending": []}


def test_a_repository_of_which_the_hub_keeps_only_what_the_platform_created(covered: World) -> None:
    """Review 1 of #4657 at `da769804`: in a repository without an owner webhook the hub keeps only the pull requests
    the platform created (ADR-4675). A delivery of one the hub does not hold adds no row there, open or ended; the row
    of one the platform created is written as everywhere and takes its turn."""
    opened(covered)
    covered.writer.execute("UPDATE hub.covered_pull SET platform = true")
    covered.writer.execute("UPDATE hub.covered_repo SET only_created = true")
    (first,) = covered.pull(12, "generation")
    opened(covered, 13)
    hand(covered, "pull_request", gh.pull_request(github(), pull(14, state="closed", closed=3000), "closed", 3000))
    assert covered.one("SELECT array_agg(number ORDER BY number) FROM hub.covered_pull") == ([12],)
    opened(covered, at=2000, title="Add another thing")
    assert covered.pull(12, f"title, generation > {int(first)}") == ("Add another thing", True)


def test_an_older_list_of_the_installations_does_not_undo_the_delivery(covered: World) -> None:
    """The safety net compares with the list of what the installations reach and never lets one GitHub was asked for
    before the delivery, or too shortly after it, or at a time nobody kept, take the delivery's word back; a list that
    is newer corrects a delivery that never came."""
    assert told(covered, "archived") == [UUID(ORG)]
    said = covered.clock()
    for asked in (said - timedelta(seconds=5), said + timedelta(seconds=repos.TOLD_SECONDS - 1), None):
        covered.facts = {NAME: fact(github_id=71, archived=False, asked_at=asked)}
        covered.reach(HOME, NAME)
        covered.pass_()
        assert covered.one("SELECT state, archived, github_id FROM hub.covered_repo") == ("archived", True, 71), asked
    assert covered.unreadable() == [(NAME, "archived")]
    # GitHub was asked long enough after the delivery: the repository is no longer archived, and no delivery said so
    covered.facts = {NAME: fact(github_id=71, archived=False, asked_at=said + timedelta(seconds=repos.TOLD_SECONDS))}
    covered.pass_()
    assert covered.states() == {NAME: "covered"}
    # the other way round
    covered.clock.advance(600)
    assert told(covered, "unarchived") == []  # it is covered already; the word and its time are kept
    covered.facts = {NAME: fact(github_id=71, archived=True, asked_at=covered.clock() - timedelta(seconds=1))}
    covered.pass_()
    assert covered.states() == {NAME: "covered"}
    covered.facts = {NAME: fact(github_id=71, archived=True, asked_at=covered.clock() + timedelta(seconds=90))}
    covered.pass_()
    assert covered.states() == {NAME: "archived"}


def test_a_pass_that_read_the_row_before_a_delivery_leaves_the_delivery_s_word(
    covered: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job reads the rows, decides and writes; a delivery that commits in between is the newer word. Red without the
    condition of `repos.KEEP`: `covered` again, written from the rows of before the delivery."""
    reached = repos._reached_ids
    done: list[Any] = []
    decisions: list[Any] = []

    def meanwhile(rows: Any, cover: Any) -> Any:
        decisions.append(cover)
        if len(decisions) == 2:  # the decision of the transaction that writes, after the one for new names
            done.append(told(covered, "archived"))
        return reached(rows, cover)

    monkeypatch.setattr(repos, "_reached_ids", meanwhile)
    covered.facts = {NAME: fact(github_id=71)}  # a change the pass wants to write
    covered.pass_()
    assert done == [[UUID(ORG)]]
    assert covered.one("SELECT state, archived, github_id FROM hub.covered_repo") == ("archived", True, None)
    covered.pass_()  # the next pass decides with the delivery's word
    assert covered.one("SELECT state, archived, github_id FROM hub.covered_repo") == ("archived", True, 71)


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
