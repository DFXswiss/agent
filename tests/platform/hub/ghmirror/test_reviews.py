"""The mirror of a pull request's reviews and review threads (ADR-2032 S3b, `agent_hub.ghmirror.reviews` and
`agent_hub.ghmirror.reviewstore`) on a real PostgreSQL: each kept field, the order of a review's facts with a dismissal
final, a thread's facts merged the same in every order with only `resolved` telling a resolved thread, the reasons of
a lost fact, the binding to the delivery's owner and a rebuild that ends in the same rows; and the pure reading."""

from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import Repo, iso
from agent_hub.ghmirror import cli, facts, reviews
from tests.platform.hub.conftest import FIXED_NOW
from tests.platform.hub.ghmirror.support import HEAD, Connection, Sent, counts, deliver, double, project_all
from tests.platform.hub.ghmirror.test_binding import FORGER, OWNER, forged

NOW = FIXED_NOW
REVIEW_ROW = (
    "SELECT owner, id, repository_id, number, author_id, author_login, state, commit_id, as_of, source"
    " FROM hub.gh_review ORDER BY id, owner"
)
THREAD_ROW = "SELECT owner, id, repository_id, number, resolution FROM hub.gh_review_thread ORDER BY id, owner"
OPEN = (
    "SELECT kind, object_id, owner, cause, detail FROM hub.gh_sync_reason WHERE closed_at IS NULL"
    " ORDER BY kind, object_id, owner, cause"
)


def at(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


def review(
    repo: Repo, action: str, seconds: int, state: str = "approved", *, review_id: int = 301, commit: str = HEAD
) -> Sent:
    """A `pull_request_review` of review `review_id` on pull request 12 by `reviewer`, submitted at `seconds`."""
    item = {
        "id": review_id,
        "state": state,
        "submitted_at": iso(seconds),
        "commit_id": commit,
        "user": gh.account("reviewer"),
        "body": "a review text no column holds",
    }
    pull = {"number": 12, "id": 1212}  # the reduced pull request of these events
    return Sent("pull_request_review", {"action": action, "review": item, "pull_request": pull, **gh.repository(repo)})


def comment(repo: Repo, comment_id: int, answers: int | None = None, action: str = "created") -> Sent:
    """A `pull_request_review_comment` on a line of pull request 12; `answers` the comment it answers."""
    item: dict[str, Any] = {"id": comment_id, "body": "a line comment no column holds", "user": gh.account("reviewer")}
    if answers is not None:
        item["in_reply_to_id"] = answers
    payload = {"action": action, "comment": item, "pull_request": {"number": 12, "id": 1212}, **gh.repository(repo)}
    return Sent("pull_request_review_comment", payload)


def thread(repo: Repo, action: str, *comments: tuple[int, int | None], number: int | None = 12) -> Sent:
    """A `pull_request_review_thread` of pull request `number` whose comments are `(id, answers)`."""
    items = [{"id": found, "in_reply_to_id": answers} for found, answers in comments]
    for item in items:
        if item["in_reply_to_id"] is None:
            del item["in_reply_to_id"]  # a thread's first comment answers none
    pull = {"id": 1212} if number is None else {"number": number, "id": 1212}
    payload = {"action": action, "thread": {"comments": items}, "pull_request": pull, **gh.repository(repo)}
    return Sent("pull_request_review_thread", payload)


def digest_of(sent: Sent) -> bytes:
    """The digest of the review fact `sent` holds, which decides a tie."""
    found = reviews.read(sent.event, sent.payload).pull_review
    assert found is not None
    return facts.fact_digest(found)


def rows(writer: Connection, query: str) -> list[tuple[Any, ...]]:
    return [tuple(row) for row in writer.execute(query).fetchall()]


def test_a_review_keeps_what_its_readers_read_and_no_text(writer: Connection) -> None:
    deliver(writer, [review(double(), "submitted", 2000, "changes_requested")], NOW)
    assert rows(writer, REVIEW_ROW) == [
        (OWNER, 301, 7, 12, gh.user_id("reviewer"), "reviewer", "CHANGES_REQUESTED", HEAD, at(2000), "delivery")
    ]
    assert counts(writer)[("projected", "pull_request_review")] == 1
    assert rows(writer, OPEN) == []


def test_the_later_submission_wins_and_a_dismissal_is_final(writer: Connection) -> None:
    repo = double()
    deliver(writer, [review(repo, "submitted", 2000, "commented"), review(repo, "edited", 3000, "approved")], NOW)
    deliver(writer, [review(repo, "submitted", 1500, "changes_requested")], NOW)  # older: skipped
    assert [row[6] for row in rows(writer, REVIEW_ROW)] == ["APPROVED"]
    deliver(writer, [review(repo, "dismissed", 3000, "dismissed")], NOW)
    # GitHub keeps the submission time of a dismissed review: no later or equal fact brings it back
    deliver(writer, [review(repo, "submitted", 5000, "approved"), review(repo, "edited", 3000, "approved")], NOW)
    assert [row[6] for row in rows(writer, REVIEW_ROW)] == ["DISMISSED"]
    assert rows(writer, OPEN) == []


@pytest.mark.parametrize("states", [("approved", "changes_requested"), ("changes_requested", "approved")])
def test_two_facts_of_one_time_are_a_tie_in_either_order(writer: Connection, states: tuple[str, str]) -> None:
    repo = double()
    deliver(writer, [review(repo, "submitted", 2000, state) for state in states], NOW)
    kept = {digest_of(review(repo, "submitted", 2000, state)): state.upper() for state in states}
    assert [row[6] for row in rows(writer, REVIEW_ROW)] == [kept[max(kept)]]  # the larger digest, in either order
    assert rows(writer, OPEN) == [("pull_review", 301, OWNER, "tie", None)]
    assert counts(writer)[("tie", "gh_review")] == 1


def test_a_review_from_the_future_writes_nothing_and_keeps_its_reason(writer: Connection) -> None:
    ahead = int((NOW + timedelta(hours=2)).timestamp())
    deliver(writer, [review(double(), "submitted", ahead)], NOW)
    assert rows(writer, REVIEW_ROW) == []
    assert rows(writer, OPEN) == [("pull_review", 301, OWNER, "future", "as_of")]


def test_a_review_comment_names_its_thread_and_leaves_it_unknown(writer: Connection) -> None:
    repo = double()
    deliver(writer, [comment(repo, 501), comment(repo, 502, answers=501), comment(repo, 503, answers=900)], NOW)
    # the first comment's thread, and the thread of a first comment the mirror never saw: both unknown, both block
    assert rows(writer, THREAD_ROW) == [(OWNER, 501, 7, 12, None), (OWNER, 900, 7, 12, None)]
    deliver(writer, [comment(repo, 502, answers=501, action="deleted")], NOW)
    assert rows(writer, THREAD_ROW) == [(OWNER, 501, 7, 12, None), (OWNER, 900, 7, 12, None)]


def test_a_thread_s_facts_end_in_the_same_row_in_every_order(writer: Connection) -> None:
    """A thread payload carries no time of its resolution: every order of the same deliveries ends in the same row,
    `resolved` only where every thread event named it, `conflict` once two named different states."""
    repo = double()
    cases = {
        ("created", "resolved"): "resolved",
        ("created", "unresolved"): "unresolved",
        ("created", "resolved", "unresolved"): "conflict",
        ("resolved", "unresolved", "resolved"): "conflict",
    }
    root = 600
    for events, expected in cases.items():
        for order in itertools.permutations(events):
            root += 1

            def sent(event: str, first: int = root) -> Sent:
                return comment(repo, first) if event == "created" else thread(repo, event, (first, None), (9, first))

            deliver(writer, [sent(event) for event in order], NOW)
            found = writer.execute("SELECT resolution FROM hub.gh_review_thread WHERE id = %s", (root,)).fetchone()
            assert found == (expected,), (order, found)
    assert rows(writer, OPEN) == []


def test_a_thread_whose_fact_was_lost_keeps_its_reason_open(writer: Connection) -> None:
    repo = double()
    deliver(writer, [thread(repo, "resolved", (501, None), number=None)], NOW)
    assert rows(writer, THREAD_ROW) == []
    assert rows(writer, OPEN) == [("review_thread", 501, OWNER, "field_missing", "pull_request.number")]
    # a later fact of the thread never closes it: the lost fact may have been the newer state
    deliver(writer, [thread(repo, "resolved", (501, None))], NOW)
    assert rows(writer, THREAD_ROW) == [(OWNER, 501, 7, 12, "resolved")]
    assert rows(writer, OPEN) == [("review_thread", 501, OWNER, "field_missing", "pull_request.number")]


def test_a_review_without_its_state_is_a_missing_field_of_the_review(writer: Connection) -> None:
    deliver(writer, [review(double(), "submitted", 2000, "")], NOW)
    assert rows(writer, REVIEW_ROW) == []
    assert rows(writer, OPEN) == [("pull_review", 301, OWNER, "field_missing", "review.state")]


def test_an_unknown_action_is_skipped_and_counted_by_its_name(writer: Connection) -> None:
    deliver(writer, [review(double(), "requested", 2000)], NOW)
    assert rows(writer, REVIEW_ROW) == []
    assert counts(writer)[("skipped", "pull_request_review.requested")] == 1


def test_another_owner_s_hook_never_writes_or_reads_the_owner_s_rows(writer: Connection) -> None:
    owned, other = double(), forged()
    deliver(writer, [review(owned, "submitted", 2000, "approved"), thread(owned, "resolved", (501, None))], NOW)
    # a newer dismissal and an opposite resolution of the same IDs through another owner's hook
    deliver(writer, [review(other, "dismissed", 3000, "dismissed"), thread(other, "unresolved", (501, None))], NOW)
    assert [(row[0], row[1], row[6]) for row in rows(writer, REVIEW_ROW)] == [
        (FORGER, 301, "DISMISSED"),
        (OWNER, 301, "APPROVED"),
    ]
    assert rows(writer, THREAD_ROW) == [(FORGER, 501, 7, 12, "unresolved"), (OWNER, 501, 7, 12, "resolved")]
    # the owner's next fact is decided against the owner's row alone: the other's dismissal does not hold it
    deliver(writer, [review(owned, "edited", 4000, "changes_requested")], NOW)
    states = [(row[0], row[6]) for row in rows(writer, REVIEW_ROW)]
    assert states == [(FORGER, "DISMISSED"), (OWNER, "CHANGES_REQUESTED")]


def test_a_rebuild_ends_in_the_same_rows_and_reasons(writer: Connection) -> None:
    repo = double()
    deliver(
        writer,
        [
            review(repo, "submitted", 2000, "approved"),
            review(repo, "submitted", 2000, "changes_requested"),  # a tie
            review(repo, "submitted", 2500, review_id=302),
            review(repo, "dismissed", 2500, "dismissed", review_id=302),
            review(forged(), "submitted", 2600, review_id=302),
            comment(repo, 501),
            thread(repo, "resolved", (501, None)),
            thread(repo, "unresolved", (501, None)),  # a conflict
            comment(repo, 503, answers=900),
            thread(repo, "resolved", (700, None), number=None),  # a lost fact
        ],
        NOW,
    )
    written = "SELECT id, owner, seq, written_at FROM hub.{table} ORDER BY id, owner"
    before = (
        rows(writer, REVIEW_ROW),
        rows(writer, THREAD_ROW),
        rows(writer, written.format(table="gh_review")),
        rows(writer, written.format(table="gh_review_thread")),
        rows(writer, OPEN),
    )
    assert [reason for reason in before[4] if reason[0] in ("pull_review", "review_thread")] == [
        ("pull_review", 301, OWNER, "tie", None),
        ("review_thread", 700, OWNER, "field_missing", "pull_request.number"),
    ]
    for minutes in (1, 2):  # twice: a second rebuild neither doubles nor loses a reason
        later = NOW + timedelta(minutes=minutes)
        with writer.transaction():
            cli.request_rebuild(writer, later)
        project_all(writer, later)
        after = (
            rows(writer, REVIEW_ROW),
            rows(writer, THREAD_ROW),
            rows(writer, written.format(table="gh_review")),
            rows(writer, written.format(table="gh_review_thread")),
            rows(writer, OPEN),
        )
        assert after == before


def test_the_reading_of_each_event() -> None:
    repo = double()
    found = reviews.read("pull_request_review", review(repo, "submitted", 2000, "approved").payload)
    assert found.pull_review == reviews.PullReviewFact(
        301, 7, 12, gh.user_id("reviewer"), "reviewer", "APPROVED", HEAD, at(2000)
    )
    assert found.thread is None
    assert reviews.read("pull_request_review_comment", comment(repo, 502, answers=501).payload).thread == (
        reviews.ThreadFact(501, 7, 12, None)
    )
    unresolved = thread(repo, "unresolved", (501, None), (502, 501)).payload
    assert reviews.read("pull_request_review_thread", unresolved).thread == reviews.ThreadFact(501, 7, 12, "unresolved")
    assert reviews.read("pull_request_review", review(repo, "requested", 2000).payload).skipped == (
        "pull_request_review.requested"
    )


def test_what_a_delivery_names() -> None:
    repo = double()
    assert reviews.named("pull_request_review", review(repo, "submitted", 2000).payload) == ("pull_review", 301, 7)
    assert reviews.named("pull_request_review_comment", comment(repo, 502, answers=501).payload) == (
        "review_thread",
        501,
        7,
    )
    # a thread whose comments name two threads, or none, names no object
    two = thread(repo, "resolved", (501, None), (601, None)).payload
    assert reviews.named("pull_request_review_thread", two) == ("delivery", None, 7)
    with pytest.raises(facts.Missing) as missing:
        reviews.read("pull_request_review_thread", two)
    assert (missing.value.field, missing.value.kind) == ("thread.comments", "delivery")
