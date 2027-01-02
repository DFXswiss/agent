"""The hand-off of a webhook delivery to the pull reader (ADR-1137 section 3, `agent_hub.pulls.handoff`), on a real
PostgreSQL: every event form, what it writes at once and the reads it queues. The payloads are what the GitHub double
sends (`agent_doubles.github.webhooks`); the repository names are invented."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import permutations
from types import MappingProxyType
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import CheckRun, CommitStatus, Pull, Repo
from agent_hub.automerge import review_columns
from agent_hub.coordinator import light
from agent_hub.dfx_app import display
from agent_hub.pulls import derive, device_pull, graphql, handoff, leftovers, moves, sync, told
from agent_hub.pulls import store as pull_store
from agent_hub.pulls.core_repos import CoreRepo
from agent_hub.pulls.graphql import Branch, Check
from agent_hub.pulls.handoff import Read
from agent_hub.pulls.queue import DirtyQueue, Key
from agent_hub.webhooks import store
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase

ORG = "01a274bd-0000-7000-8000-0000000000aa"
CORE = CoreRepo("Invented-Org/Core", None, ("develop", "staging", "main"))
NO_ALIASES: Mapping[str, str] = MappingProxyType({})
HEAD = "a" * 40
NEW_HEAD = "c" * 40
DEVELOP = "d" * 40
DEVELOP_NEXT = "e" * 40
FAR = "f" * 40

Connection = psycopg.Connection[Any]


def listed(writer: Connection, entries: tuple[CoreRepo, ...] = (CORE,)) -> UUID:
    with writer.transaction():
        sync.write_list(writer, ORG, entries, NO_ALIASES, FIXED_NOW)
    row = writer.execute("SELECT id FROM hub.core_repo WHERE full_name = 'invented-org/core'").fetchone()
    assert row is not None
    return UUID(str(row[0]))


def double(name: str = "Core") -> Repo:
    found = Repo("Invented-Org", name, 7, 70, "Organization", False, "main", None, 0)
    found.refs["refs/heads/feature"] = HEAD
    found.refs["refs/heads/develop"] = DEVELOP
    return found


def pull(number: int = 12, **change: Any) -> Pull:
    values: dict[str, Any] = {
        "number": number,
        "id": 1200 + number,
        "title": "01a274bd - Add a thing",
        "body": None,
        "head": "feature",
        "base": "develop",
        "draft": False,
        "state": "open",
        "user": "octocat",
        "created": 1000,
        "labels": ["ci"],
    }
    return Pull(**{**values, **change})


def hand(writer: Connection, event: str, payload: Mapping[str, Any], seq: int = 1, at: int = 0) -> list[Read]:
    with writer.transaction():
        return handoff.hand_off_safely(writer, event, payload, seq, FIXED_NOW + timedelta(seconds=at))


def row(writer: Connection, number: int = 12, columns: str = "*") -> dict[str, Any]:
    cursor = writer.execute(f"SELECT {columns} FROM hub.core_pull WHERE number = %s", (number,))
    found = cursor.fetchone()
    assert found is not None
    return dict(zip([item.name for item in cursor.description or []], found, strict=True))


def changes(writer: Connection, number: int = 12) -> list[tuple[Any, ...]]:
    """The change rows of a pull request, per delivery in the order of their kind."""
    return writer.execute(
        "SELECT kind, from_value, to_value, cause, delivery_seq FROM hub.core_pull_change WHERE number = %s"
        " ORDER BY delivery_seq, kind",
        (number,),
    ).fetchall()


def checks(writer: Connection) -> list[tuple[Any, ...]]:
    return writer.execute(
        "SELECT head_sha, kind, workflow, name, status, conclusion, github_id FROM hub.core_check"
        " ORDER BY kind, name, github_id"
    ).fetchall()


def opened(writer: Connection, number: int = 12, seq: int = 1, **change: Any) -> list[Read]:
    return hand(writer, "pull_request", gh.pull_request(double(), pull(number, **change), "opened", 1000), seq)


def at(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


# --- pull_request -------------------------------------------------------------------------------------------------


def test_a_pull_request_payload_is_written_at_once_and_its_read_queued(writer: Connection) -> None:
    repo = listed(writer)
    assert opened(writer, seq=7) == [Read(Key.pull(repo, 12), "pull_request")]
    found = row(writer)
    assert {name: found[name] for name in handoff.WRITTEN} == {
        "node_id": "PR_1212",
        "github_id": 1212,
        "title": "01a274bd - Add a thing",
        "author": "octocat",
        "draft": False,
        "labels": ["ci"],
        "state": "open",
        "base": "develop",
        "head": "feature",
        "head_sha": HEAD,
        "merged_by": None,
        "created_at": at(1000),
        "updated_at": at(1000),
        "merged_at": None,
        "closed_at": None,
        "mergeable_current": False,
        "ci": "none",
        "ci_counts": {},
        "class": "waiting",
        "counted": True,
        "merge_ready": False,
        "release": False,
        "review1_on_head": False,
        "review2_on_head": False,
    }
    assert (found["org_id"], found["repo_id"], found["read_at"]) == (UUID(ORG), repo, FIXED_NOW)
    assert (found["written_by"], found["delivery_seq"], found["mergeable"]) == ("delivery", 7, None)
    assert changes(writer) == [("class", None, "waiting", "delivery", 7), ("opened", None, "open", "delivery", 7)]


def ids(writer: Connection) -> tuple[Any, Any]:
    found = row(writer, columns="node_id, github_id")
    return found["node_id"], found["github_id"]


def test_a_delivery_never_gives_a_kept_row_the_ids_of_another_pull_request(writer: Connection) -> None:
    """ADR-1153: the IDs name whose release it is, and only a read gives a kept row other ones. After a delivery that
    names another pull request the row holds none until GitHub was read, whichever pull request the delivery is of and
    however many follow, while its other fields are written as ever."""
    repo = listed(writer)
    opened(writer)
    assert ids(writer) == ("PR_1212", 1212)
    assert opened(writer, seq=2, id=99, title="Replaced") == [Read(Key.pull(repo, 12), "pull_request")]
    assert ids(writer) == (None, None)
    assert row(writer, columns="title, written_by, delivery_seq") == {
        "title": "Replaced",
        "written_by": "delivery",
        "delivery_seq": 2,
    }
    for seq, named in ((3, 99), (4, 1212)):
        opened(writer, seq=seq, id=named)
        assert ids(writer) == (None, None)


def test_every_delivery_that_writes_the_row_counts_and_the_first_without_ids_dates_it(writer: Connection) -> None:
    """Hub migration `20270102060500_core_pull_identity_seq`: both are marks of a write, so a delivery that changes
    nothing else keeps no version of the row and moves no `changed_at`."""
    listed(writer)
    marks = "identity_seq, unidentified_since, changed_at"
    opened(writer)
    assert row(writer, columns=marks)["identity_seq"] == 1
    assert row(writer, columns=marks)["unidentified_since"] is None
    opened(writer, seq=2, id=99)
    taken = row(writer, columns=marks)
    assert (taken["identity_seq"], taken["unidentified_since"] is None) == (2, False)
    versions = "SELECT count(*) FROM hub.row_history WHERE table_name = 'core_pull'"
    before = writer.execute(versions).fetchone()
    payload = gh.pull_request(double(), pull(id=99), "opened", 1000)
    hand(writer, "pull_request", payload, 3, at=5)
    assert row(writer, columns=marks) == {**taken, "identity_seq": 3}
    assert writer.execute(versions).fetchone() == before


def test_a_delivery_completes_the_ids_of_the_pull_request_it_proves_the_same(writer: Connection) -> None:
    """One ID both name proves it: the other one is learned or kept. A payload that names none proves nothing."""
    listed(writer)
    opened(writer)
    for seq, missing in enumerate(("github_id", "node_id"), start=2):
        writer.execute(f"UPDATE hub.core_pull SET {missing} = NULL")
        opened(writer, seq=seq)
        assert ids(writer) == ("PR_1212", 1212)
    for seq, left_out, kept in ((4, ("id",), ("PR_1212", 1212)), (5, ("id", "node_id"), (None, None))):
        payload = gh.pull_request(double(), pull(), "edited", 1100)
        for name in left_out:
            del payload["pull_request"][name]
        hand(writer, "pull_request", payload, seq)
        assert ids(writer) == kept


def test_an_older_payload_of_another_pull_request_takes_the_ids_alone(writer: Connection) -> None:
    """A repository moved to the name can hold the older pull request of the number, so GitHub's times do not say which
    of the two is the present one. A read that began before this write is refused (`store.write_pull`)."""
    repo = listed(writer)
    hand(writer, "pull_request", gh.pull_request(double(), pull(), "opened", 2000), 1)
    before = row(writer)
    older = gh.pull_request(double(), pull(id=99, title="Older", draft=True), "edited", 1999)
    assert hand(writer, "pull_request", older, 2, at=5) == [Read(Key.pull(repo, 12), "pull_request")]
    after = row(writer)
    moved = {name for name, value in after.items() if before[name] != value}
    marks = {"read_at", "changed_at", "delivery_seq", "identity_seq", "unidentified_since", "decision_hold"}
    assert moved == {"node_id", "github_id", *marks}
    assert (ids(writer), after["read_at"]) == ((None, None), FIXED_NOW + timedelta(seconds=5))
    assert after["decision_hold"]["found"]["code"] == "facts_waiting"  # by the trigger, as `changed_at` moved


def test_an_older_payload_writes_nothing_and_one_of_the_same_time_writes(writer: Connection) -> None:
    listed(writer)
    hand(writer, "pull_request", gh.pull_request(double(), pull(), "opened", 2000), 1)
    older = gh.pull_request(double(), pull(title="Older"), "edited", 1999)
    assert hand(writer, "pull_request", older, 2) == [Read(Key.pull(row(writer)["repo_id"], 12), "pull_request")]
    assert (row(writer)["title"], row(writer)["delivery_seq"]) == ("01a274bd - Add a thing", 1)
    same = gh.pull_request(double(), pull(title="Superseded by #13"), "edited", 2000)
    hand(writer, "pull_request", same, 3)
    assert (row(writer)["title"], row(writer)["class"], row(writer)["delivery_seq"]) == (
        "Superseded by #13",
        "superseded",
        3,
    )
    assert changes(writer)[-1] == ("class", "waiting", "superseded", "delivery", 3)


def test_a_new_head_takes_its_ci_from_the_stored_checks_and_makes_the_merge_state_not_current(
    writer: Connection,
) -> None:
    repo = listed(writer)
    opened(writer)
    writer.execute(
        "UPDATE hub.core_pull SET mergeable = 'clean', mergeable_head_sha = %s, mergeable_base_sha = %s,"
        " mergeable_current = true",
        (HEAD, DEVELOP),
    )
    # a check run of the new head arrived first: the payload names the pull request, so it is kept
    run = CheckRun(50, "test", NEW_HEAD, "completed", "failure")
    assert hand(writer, "check_run", gh.check_run(double(), run, "completed", 1500, [12]), 2) == []
    moved = double()
    moved.refs["refs/heads/feature"] = NEW_HEAD
    hand(writer, "pull_request", gh.pull_request(moved, pull(), "synchronize", 1600), 3)
    found = row(writer)
    assert (found["head_sha"], found["ci"], found["ci_counts"], found["class"]) == (
        NEW_HEAD,
        "failure",
        {"failure": 1},
        "red",
    )
    assert (found["mergeable"], found["mergeable_current"]) == ("clean", False)
    assert changes(writer)[-3:] == [
        ("ci", "none", "failure", "delivery", 3),
        ("class", "waiting", "red", "delivery", 3),
        ("head", HEAD, NEW_HEAD, "delivery", 3),
    ]
    assert repo == found["repo_id"]


def test_a_new_base_makes_the_merge_state_not_current(writer: Connection) -> None:
    listed(writer)
    opened(writer)
    writer.execute("UPDATE hub.core_pull SET mergeable = 'clean', mergeable_current = true")
    hand(writer, "pull_request", gh.pull_request(double(), pull(base="main"), "edited", 1100), 2)
    found = row(writer)
    assert (found["base"], found["mergeable_current"], found["counted"]) == ("main", False, False)


def test_a_reopening_makes_the_merge_state_not_current(writer: Connection) -> None:
    """Review 2 of #4721, finding 2: a push outdates the open pull requests into its branch, so nothing says whether the
    base of a closed one moved meanwhile. A delivery that leaves it closed changes nothing of its merge state."""
    listed(writer)
    opened(writer)
    writer.execute("UPDATE hub.core_pull SET mergeable = 'clean', mergeable_current = true")
    closed = pull(state="closed", closed=1200)
    hand(writer, "pull_request", gh.pull_request(double(), closed, "closed", 1200), 2)
    hand(writer, "push", gh.push(double(), "refs/heads/develop", DEVELOP, DEVELOP_NEXT, 1250), 3)
    assert row(writer, columns="state, mergeable_current") == {"state": "closed", "mergeable_current": True}
    hand(writer, "pull_request", gh.pull_request(double(), pull(), "reopened", 1300), 4)
    assert row(writer, columns="state, mergeable, mergeable_current") == {
        "state": "open",
        "mergeable": "clean",
        "mergeable_current": False,
    }


def test_the_same_head_and_base_keep_the_merge_state_and_the_ci(writer: Connection) -> None:
    listed(writer)
    opened(writer)
    writer.execute("UPDATE hub.core_pull SET mergeable = 'clean', mergeable_current = true, ci = 'success'")
    hand(writer, "pull_request", gh.pull_request(double(), pull(labels=["x"]), "labeled", 1100), 2)
    found = row(writer)
    assert (found["labels"], found["mergeable_current"], found["ci"]) == (["x"], True, "success")


def test_merged_closed_reopened_and_draft_are_changes(writer: Connection) -> None:
    listed(writer)
    opened(writer)
    hand(writer, "pull_request", gh.pull_request(double(), pull(draft=True), "converted_to_draft", 1100), 2)
    hand(writer, "pull_request", gh.pull_request(double(), pull(state="closed", closed=1200), "closed", 1200), 3)
    hand(writer, "pull_request", gh.pull_request(double(), pull(), "reopened", 1300), 4)
    merged = pull(state="closed", closed=1400, merged_at=1400)
    hand(writer, "pull_request", gh.pull_request(double(), merged, "closed", 1400, merged_by="merger"), 5)
    found = row(writer)
    assert (found["state"], found["merged_by"], found["merged_at"], found["closed_at"]) == (
        "merged",
        "merger",
        at(1400),
        at(1400),
    )
    assert [item[:3] for item in changes(writer)] == [
        ("class", None, "waiting"),
        ("opened", None, "open"),
        ("class", "waiting", "draft"),
        ("draft", "false", "true"),
        ("class", "draft", "waiting"),
        ("closed", "open", "closed"),
        ("draft", "true", "false"),
        ("reopened", "closed", "open"),
        ("merged", "open", "merged"),
    ]


def test_a_closing_delivery_names_its_pull_request_closed(writer: Connection) -> None:
    """A pull request closed or merged by a delivery is named so (`Read.closed`): `enqueue` lets the hub decide the
    waiting links of its repository again at once (`automerge.hubdecide.again`), a later pull request that waited for
    it among them."""
    listed(writer)
    assert [read.closed for read in opened(writer)] == [False]
    closing = gh.pull_request(double(), pull(state="closed", closed=1200), "closed", 1200)
    assert [read.closed for read in hand(writer, "pull_request", closing, 2)] == [True]
    reopened = hand(writer, "pull_request", gh.pull_request(double(), pull(), "reopened", 1300), 3)
    assert [read.closed for read in reopened] == [False]
    merged = pull(state="closed", closed=1400, merged_at=1400)
    closed = hand(writer, "pull_request", gh.pull_request(double(), merged, "closed", 1400, merged_by="merger"), 4)
    assert [read.closed for read in closed] == [True]


def ready(writer: Connection, seq: int = 2, when: int = 1100, **change: Any) -> list[Read]:
    payload = gh.pull_request(double(), pull(**change), "ready_for_review", when)
    return hand(writer, "pull_request", payload, seq, at=seq)


def test_a_ready_alone_is_noted_with_the_times_around_it(writer: Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-3487: the kept facts of the draft may take its Ready only when nothing else changed between the two times."""
    repo = listed(writer)
    opened(writer, draft=True)
    before = row(writer)["changed_at"]
    [read] = ready(writer)
    assert read.readied == (before, row(writer)["changed_at"])
    assert before < row(writer)["changed_at"]
    [again] = ready(writer, 3)  # the same delivery once more takes nothing out of draft
    assert again.readied is None
    told.TOLD.clear()
    noted: list[Any] = []
    monkeypatch.setattr(told, "announce", lambda _keys: noted.append(told.TOLD.readied_of((repo, 12))))
    handoff.enqueue([read], DirtyQueue())
    assert noted == [read.readied]  # there before the build the announcement begins
    told.TOLD.clear()
    assert told.TOLD.readied_of((repo, 12)) is None


@pytest.mark.parametrize(
    "change",
    [
        {"title": "01a274bd - Another thing"},
        {"labels": ["ci", "waits-for:octocat"]},
        {"base": "main"},
        {"head": "other"},
        {"draft": True},
        {"state": "closed", "closed": 1100},
        {"id": 99},
    ],
    ids=["title", "label", "base", "head", "draft", "closed", "another pull request"],
)
def test_a_ready_with_another_change_is_not_noted(writer: Connection, change: dict[str, Any]) -> None:
    listed(writer)
    opened(writer, draft=True)
    moved = double()
    moved.refs["refs/heads/other"] = NEW_HEAD
    payload = gh.pull_request(moved, pull(**change), "ready_for_review", 1100)
    [read] = hand(writer, "pull_request", payload, 2, at=2)
    assert read.readied is None


def test_a_ready_that_only_brings_an_id_the_row_did_not_hold_yet_is_noted(writer: Connection) -> None:
    """Without any ID the row does not prove that the Ready is one of its pull request."""
    listed(writer)
    opened(writer, draft=True)
    writer.execute("UPDATE hub.core_pull SET github_id = NULL")
    [read] = ready(writer)
    assert read.readied is not None
    assert ids(writer) == ("PR_1212", 1212)
    writer.execute("UPDATE hub.core_pull SET node_id = NULL, github_id = NULL, draft = true")
    [read] = ready(writer, 3)
    assert (read.readied, ids(writer)) == (None, (None, None))


def test_a_ready_older_than_the_row_and_a_draft_are_not_noted(writer: Connection) -> None:
    listed(writer)
    opened(writer, draft=True)
    assert [read.readied for read in ready(writer, when=900)] == [None]
    assert row(writer)["draft"] is True
    ready(writer)
    back = gh.pull_request(double(), pull(draft=True), "converted_to_draft", 1200)
    assert [read.readied for read in hand(writer, "pull_request", back, 3, at=3)] == [None]


@pytest.mark.parametrize(
    ("change", "state", "kind"),
    [({"state": "closed", "closed": 1}, "closed", "closed"), ({"state": "merged", "merged_at": 1}, "merged", "merged")],
)
def test_a_pull_request_first_seen_closed_is_stored_with_its_end(
    writer: Connection, change: dict[str, Any], state: str, kind: str
) -> None:
    listed(writer)
    opened(writer, **change)
    assert row(writer)["state"] == state
    assert changes(writer)[1][:3] == (kind, None, state)


def test_a_long_title_is_cut_and_a_release_pull_request_is_no_count(writer: Connection) -> None:
    listed(writer)
    release = double()
    release.refs["refs/heads/staging"] = FAR
    payload = gh.pull_request(release, pull(title="x" * 400, head="develop", base="staging"), "opened", 1000)
    hand(writer, "pull_request", payload)
    found = row(writer)
    assert (len(found["title"]), found["release"], found["counted"], found["class"]) == (300, True, False, "release")


@pytest.mark.parametrize(
    "spoil",
    [
        lambda p: p.pop("user"),
        lambda p: p.update(draft="no"),
        lambda p: p.update(labels="ci"),
        lambda p: p.update(state="merged"),
        lambda p: p.update(head={"ref": "feature", "sha": "0" * 40}),
        lambda p: p.update(updated_at="yesterday"),
        lambda p: p.update(created_at="2026-01-01T00:00:00"),
        lambda p: p.update(title=None),
        lambda p: p.update(base={"ref": ""}),
    ],
)
def test_a_payload_without_a_field_it_needs_writes_nothing_but_is_read(writer: Connection, spoil: Any) -> None:
    """From a kept row it takes the IDs alone, where it names others (ADR-1153)."""
    repo = listed(writer)
    payload = gh.pull_request(double(), pull(), "opened", 1000)
    spoil(payload["pull_request"])
    assert hand(writer, "pull_request", payload) == [Read(Key.pull(repo, 12), "pull_request")]
    assert writer.execute("SELECT count(*) FROM hub.core_pull").fetchone() == (0,)
    opened(writer)
    before = row(writer)
    hand(writer, "pull_request", payload, 2, at=5)
    assert row(writer) == before  # it names the IDs of the kept one
    payload["pull_request"]["id"] = 99
    assert hand(writer, "pull_request", payload, 3, at=5) == [Read(Key.pull(repo, 12), "pull_request")]
    after = row(writer)
    marks = {"changed_at", "delivery_seq", "identity_seq", "unidentified_since", "decision_hold"}
    assert {name for name, value in after.items() if before[name] != value} == {"node_id", "github_id", *marks}
    assert after["changed_at"] == FIXED_NOW + timedelta(seconds=5)
    hand(writer, "pull_request", payload, 4, at=9)  # one more takes nothing, and a read under way is refused again
    assert row(writer) == {**after, "delivery_seq": 4, "identity_seq": 3}


def test_labels_without_a_name_are_left_out(writer: Connection) -> None:
    listed(writer)
    payload = gh.pull_request(double(), pull(), "opened", 1000)
    payload["pull_request"]["labels"] = [{"name": "a"}, {"color": "red"}, "b"]
    hand(writer, "pull_request", payload)
    assert row(writer)["labels"] == ["a"]


def test_a_payload_without_a_number_hands_nothing(writer: Connection) -> None:
    listed(writer)
    payload = gh.pull_request(double(), pull(), "opened", 1000)
    payload["pull_request"]["number"] = True
    assert hand(writer, "pull_request", payload) == []


# --- reviews, comments, issues ------------------------------------------------------------------------------------


def test_reviews_comments_and_issues_queue_their_reads(writer: Connection) -> None:
    repo = listed(writer)
    review = gh.pull_request_review(double(), pull(), "submitted", 1000)
    line = gh.pull_request_review_comment(double(), pull(), "created", 1000)
    assert hand(writer, "pull_request_review", review) == [Read(Key.pull(repo, 12), "review")]
    assert hand(writer, "pull_request_review_comment", line, 2) == [Read(Key.pull(repo, 12), "review")]
    assert hand(writer, "issue_comment", gh.issue_comment(double(), 12, "created", 1000), 3) == [
        Read(Key.pull(repo, 12), "comment")
    ]
    assert hand(writer, "issue_comment", gh.issue_comment(double(), 3, "created", 1000, pull=False), 4) == []
    broken = gh.issue_comment(double(), 12, "created", 1000)
    broken["issue"]["number"] = "12"
    assert hand(writer, "issue_comment", broken, 5) == []
    assert hand(writer, "issues", gh.issues(double(), 3, "opened", 1000), 6) == [Read(Key.repo(repo), "issues")]
    no_number = gh.pull_request_review(double(), pull(), "submitted", 1000)
    no_number["pull_request"].pop("number")
    assert hand(writer, "pull_request_review", no_number, 7) == []
    # the review payload carries the pull request, but only `pull_request` writes it
    assert writer.execute("SELECT count(*) FROM hub.core_pull").fetchone() == (0,)


@pytest.mark.parametrize("state", ["approved", "changes_requested", "commented"])
@pytest.mark.parametrize("action", ["submitted", "edited", "dismissed"])
def test_every_review_moves_changed_at_beyond_every_known_time(writer: Connection, action: str, state: str) -> None:
    """Review 1 of #3487, F1: the facts and a Ready's note compare with exactly these times, so a review moves the
    time also when the hub's clock did not move or the row was read later than the delivery came."""
    listed(writer)
    opened(writer)
    review = gh.pull_request_review(double(), pull(), action, 1100, state)
    hand(writer, "pull_request_review", review, 2)  # at the very time of the row
    first = row(writer)
    assert first["changed_at"] == FIXED_NOW + timedelta(microseconds=1)
    assert (first["read_at"], first["written_by"], first["delivery_seq"]) == (FIXED_NOW, "delivery", 1)
    writer.execute("UPDATE hub.core_pull SET read_at = %s", (FIXED_NOW + timedelta(seconds=9),))
    hand(writer, "pull_request_review", review, 3, at=5)
    assert row(writer)["changed_at"] == FIXED_NOW + timedelta(seconds=9, microseconds=1)
    hand(writer, "pull_request_review", review, 4, at=60)
    assert row(writer)["changed_at"] == FIXED_NOW + timedelta(seconds=60, microseconds=1)


def test_a_line_comment_and_a_review_of_a_closed_pull_request_move_nothing(writer: Connection) -> None:
    listed(writer)
    opened(writer)
    line = gh.pull_request_review_comment(double(), pull(), "created", 1100)
    hand(writer, "pull_request_review_comment", line, 2, at=5)  # its review is a delivery of its own
    assert row(writer)["changed_at"] == FIXED_NOW
    hand(writer, "pull_request", gh.pull_request(double(), pull(state="closed", closed=1200), "closed", 1200), 3, at=9)
    ended = row(writer)["changed_at"]
    hand(writer, "pull_request_review", gh.pull_request_review(double(), pull(), "submitted", 1300), 4, at=20)
    assert row(writer)["changed_at"] == ended


@pytest.mark.parametrize("records", [False, True])
@pytest.mark.parametrize("action", ["created", "edited", "deleted"])
def test_a_changed_comment_moves_changed_at_only_while_comments_decide(
    writer: Connection, monkeypatch: pytest.MonkeyPatch, action: str, records: bool
) -> None:
    monkeypatch.setattr(review_columns, "_BOUND", [records])
    listed(writer)
    opened(writer)
    hand(writer, "issue_comment", gh.issue_comment(double(), 12, action, 1100), 2, at=5)
    moved = row(writer)["changed_at"] > FIXED_NOW
    assert moved is (action != "created" and not records)


def test_a_repository_that_is_not_listed_or_an_event_without_a_reader_hands_nothing(writer: Connection) -> None:
    listed(writer)
    other = gh.pull_request(double("Elsewhere"), pull(), "opened", 1000)
    assert hand(writer, "pull_request", other) == []
    assert hand(writer, "workflow_run", gh.workflow_run(double(), HEAD, "completed", 1000), 2) == []
    assert hand(writer, "ping", gh.ping("invented-org", 70), 3) == []
    assert hand(writer, "issues", {"action": "opened"}, 4) == []
    with writer.transaction():
        sync.write_list(writer, ORG, (), NO_ALIASES, FIXED_NOW + timedelta(seconds=1))
    assert hand(writer, "issues", gh.issues(double(), 3, "opened", 1000), 5) == []
    assert writer.execute("SELECT count(*) FROM hub.core_pull").fetchone() == (0,)


# --- checks -------------------------------------------------------------------------------------------------------


def test_a_check_of_an_unknown_head_is_not_kept(writer: Connection) -> None:
    listed(writer)
    run = CheckRun(1, "test", FAR, "completed", "success")
    assert hand(writer, "check_run", gh.check_run(double(), run, "completed", 1000)) == []
    assert hand(writer, "status", gh.status(double(), CommitStatus(2, FAR, "guard", "success"), 1000), 2) == []
    assert checks(writer) == []


def test_check_runs_go_into_core_check_and_a_changed_rollup_reads_the_pull_request(writer: Connection) -> None:
    repo = listed(writer)
    opened(writer)
    started = CheckRun(1, "test", HEAD, "in_progress", None)
    assert hand(writer, "check_run", gh.check_run(double(), started, "created", 1100), 2) == [
        Read(Key.pull(repo, 12), "check", throttled=True)
    ]
    assert (row(writer)["ci"], row(writer)["ci_counts"]) == ("pending", {"pending": 1})
    other = CheckRun(2, "lint", HEAD, "in_progress", None)
    # the rollup stays pending: the counts change, no read
    assert hand(writer, "check_run", gh.check_run(double(), other, "created", 1110), 3) == []
    assert row(writer)["ci_counts"] == {"pending": 2}
    for number, (run, when) in enumerate(
        [
            (CheckRun(1, "test", HEAD, "completed", "success"), 1200),
            (CheckRun(2, "lint", HEAD, "completed", "skipped"), 1210),
        ]
    ):
        reads = hand(writer, "check_run", gh.check_run(double(), run, "completed", when), 4 + number)
    assert reads == [Read(Key.pull(repo, 12), "check", throttled=True)]
    found = row(writer)
    # a check reads no field of the pull request: the row keeps the `seq` of the payload that did
    assert (found["ci"], found["ci_counts"], found["delivery_seq"]) == ("success", {"success": 1, "skipped": 1}, 1)
    assert checks(writer) == [
        (HEAD, "check_run", "", "lint", "completed", "skipped", 2),
        (HEAD, "check_run", "", "test", "completed", "success", 1),
    ]
    # an older delivery of a run the hub holds changes nothing
    assert hand(writer, "check_run", gh.check_run(double(), started, "created", 1100), 6) == []
    assert checks(writer)[1][4:] == ("completed", "success", 1)
    # the same delivery again rewrites the row but changes no rollup
    run = CheckRun(1, "test", HEAD, "completed", "success")
    assert hand(writer, "check_run", gh.check_run(double(), run, "completed", 1200), 7) == []


def test_a_check_that_ends_beside_running_ones_names_its_pull_request_without_a_read(writer: Connection) -> None:
    """The merge may wait for this check alone while others still run: the job of the merge facts hears of it at once,
    and GitHub is asked nothing. A check that only starts names nothing."""
    repo = listed(writer)
    opened(writer)
    for number, name in enumerate(("test", "lint"), 1):
        started = gh.check_run(double(), CheckRun(number, name, HEAD, "in_progress", None), "created", 1100)
        reads = hand(writer, "check_run", started, 1 + number)
        assert isinstance(reads, handoff.Reads)
        assert reads.unread == ()
    ended = gh.check_run(double(), CheckRun(1, "test", HEAD, "completed", "success"), "completed", 1200)
    reads = hand(writer, "check_run", ended, 4)
    assert isinstance(reads, handoff.Reads)
    assert (list(reads), reads.unread) == ([], ((repo, 12),))


def test_a_rerun_takes_the_row_of_its_name_and_an_older_run_does_not(writer: Connection) -> None:
    listed(writer)
    opened(writer)
    hand(
        writer,
        "check_run",
        gh.check_run(double(), CheckRun(1, "test", HEAD, "completed", "failure"), "completed", 1100),
        2,
    )
    assert row(writer)["class"] == "red"
    rerun = CheckRun(9, "test", HEAD, "completed", "success")
    hand(writer, "check_run", gh.check_run(double(), rerun, "completed", 1300), 3)
    assert checks(writer) == [(HEAD, "check_run", "", "test", "completed", "success", 9)]
    assert (row(writer)["ci"], row(writer)["class"]) == ("success", "waiting")
    stale = CheckRun(5, "test", HEAD, "completed", "failure")
    assert hand(writer, "check_run", gh.check_run(double(), stale, "completed", 1200), 4) == []
    assert checks(writer) == [(HEAD, "check_run", "", "test", "completed", "success", 9)]


def test_a_newer_run_keeps_the_row_when_an_older_one_ends_after_it_began(writer: Connection) -> None:
    """Two check runs of one name on one head, as when the CI controller starts a check anew: the one with the higher ID
    decides. Red on the old state: the later time won, so the end of the older run hid the newer one that runs, and a
    newer run whose start GitHub names earlier was dropped."""
    listed(writer)
    opened(writer)
    newer = CheckRun(9, "agent/ci", HEAD, "in_progress", None)
    hand(writer, "check_run", gh.check_run(double(), newer, "created", 1100), 2)
    older = CheckRun(5, "agent/ci", HEAD, "completed", "success")
    hand(writer, "check_run", gh.check_run(double(), older, "completed", 1200), 3)
    assert checks(writer) == [(HEAD, "check_run", "", "agent/ci", "in_progress", None, 9)]
    assert row(writer)["ci"] == "pending"
    newest = CheckRun(12, "agent/ci", HEAD, "completed", "failure")
    hand(writer, "check_run", gh.check_run(double(), newest, "completed", 1050), 4)
    assert checks(writer) == [(HEAD, "check_run", "", "agent/ci", "completed", "failure", 12)]


def test_a_run_the_reader_named_a_workflow_for_keeps_its_row(writer: Connection) -> None:
    listed(writer)
    opened(writer)
    hand(writer, "check_run", gh.check_run(double(), CheckRun(1, "test", HEAD, "queued", None), "created", 1100), 2)
    writer.execute("UPDATE hub.core_check SET workflow = 'CI', updated_at = NULL")
    hand(
        writer,
        "check_run",
        gh.check_run(double(), CheckRun(1, "test", HEAD, "completed", "success"), "completed", 1200),
        3,
    )
    assert checks(writer) == [(HEAD, "check_run", "CI", "test", "completed", "success", 1)]


def stored_check(writer: Connection, repo: UUID, check: tuple[str, str, str, int], kind: str = "check_run") -> None:
    """A row `(workflow, name, conclusion, github_id)` of `hub.core_check` of HEAD as a read a second ago wrote it."""
    workflow, name, conclusion, github_id = check
    writer.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
        " github_id, read_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 'completed', %s, %s, %s)",
        (
            sync.new_id(FIXED_NOW),
            ORG,
            repo,
            HEAD,
            kind,
            workflow,
            name,
            conclusion,
            github_id,
            FIXED_NOW - timedelta(seconds=1),
        ),
    )


def test_the_rollup_counts_only_the_newest_run_of_a_name(writer: Connection) -> None:
    """Review 2 of #1168: the reader's row of a failed run and the hand-off's row of its re-run (workflow unknown)."""
    repo = listed(writer)
    stored_check(writer, repo, ("CI", "test", "failure", 1))
    stored_check(writer, repo, ("", "test", "success", 9))
    assert sync.head_ci(writer, repo, HEAD) == ("success", {"success": 1})
    # a newer run of unknown workflow supersedes the older runs of its name in every workflow, and a newer named run an
    # older one of unknown workflow
    stored_check(writer, repo, ("Nightly", "test", "failure", 3))
    stored_check(writer, repo, ("", "lint", "failure", 4))
    stored_check(writer, repo, ("CI", "lint", "success", 5))
    assert sync.head_ci(writer, repo, HEAD) == ("success", {"success": 2})
    # runs of one name in two named workflows both count
    stored_check(writer, repo, ("Nightly", "build", "failure", 6))
    stored_check(writer, repo, ("CI", "build", "success", 7))
    assert sync.head_ci(writer, repo, HEAD) == ("failure", {"success": 3, "failure": 1})


@pytest.mark.parametrize("last_first", [False, True], ids=["in order", "the newer one first"])
@pytest.mark.parametrize("doubted", [40, 41])
def test_a_run_whose_app_contradicts_itself_takes_no_other_app_s_row(
    writer: Connection, doubted: int, last_first: bool
) -> None:
    """Review 2 of #4535, from the delivery to the CI of the pull request: run 40 failed, 41 of its name passed, one of
    them of an App and the other with the hub's ID beside another slug. Red before: they shared one row, so the pass
    alone was left."""
    listed(writer)
    opened(writer)
    apps = {40: {"id": 777, "slug": "vendor"}, 41: {"id": 777, "slug": "vendor"}}
    apps[doubted] = {"id": 6080269, "slug": "other-ci"}
    for seq, ident in enumerate(sorted(apps, reverse=last_first), start=2):
        ended = CheckRun(ident, "build", HEAD, "completed", "failure" if ident == 40 else "success")
        payload = gh.check_run(double(), ended, "completed", 1100 + ident, [12])
        payload["check_run"]["app"] = apps[ident]
        payload["check_run"]["check_suite"] = {"id": 500 + ident, "app": apps[ident]}
        hand(writer, "check_run", payload, seq)
    assert [(item[5], item[6]) for item in checks(writer)] == [("failure", 40), ("success", 41)]
    found = row(writer)
    assert (found["ci"], found["ci_counts"]) == ("failure", {"failure": 1, "success": 1})


VENDOR = {"id": 777, "slug": "vendor"}
TORN = {"id": 6080269, "slug": "other-ci"}


def deliver(
    writer: Connection,
    seq: int,
    ident: int,
    conclusion: str | None,
    app: dict[str, Any] | None,
    *,
    at: int,
    later: int = 0,
    name: str = "build",
    started: str | None = None,
    suite: int | None = None,
) -> list[Read]:
    """The delivery of the run `ident` of the check `name`, unfinished without a `conclusion`, as `app` posted it at
    GitHub's time `at`, `later` seconds after the first one at the hub; it began then, or at `started`. It belongs to
    the check suite `suite`, else to one the hub does not hold."""
    status = "in_progress" if conclusion is None else "completed"
    run = CheckRun(ident, name, HEAD, status, conclusion)
    payload = gh.check_run(double(), run, "created" if conclusion is None else "completed", at, [12])
    payload["check_run"]["app"] = app
    payload["check_run"]["started_at"] = started or payload["check_run"]["started_at"]
    if suite is not None:
        payload["check_run"]["check_suite"] = {"id": suite, "app": app}
    return hand(writer, "check_run", payload, seq, later)


@pytest.mark.parametrize("app", [None, {}, TORN, {"id": 777, "slug": "dfx-agent"}], ids=["none", "empty", "id", "slug"])
@pytest.mark.parametrize("workflow", ["CI", ""])
def test_a_run_that_loses_its_proof_no_longer_hides_an_older_failure(
    writer: Connection, app: dict[str, Any] | None, workflow: str
) -> None:
    """Review 2 of #4560: run 41 began as an ordinary one and ended without a proof of its App; it kept the row it had,
    so the failure of 40 in a named workflow stayed hidden."""
    repo = listed(writer)
    opened(writer)
    stored_check(writer, repo, ("Nightly", "build", "failure", 40))
    deliver(writer, 2, 41, None, VENDOR, at=1100)
    # the row as the reader names its workflow, or as an earlier version of the hub left it
    writer.execute("UPDATE hub.core_check SET workflow = %s WHERE github_id = 41", (workflow,))
    deliver(writer, 3, 41, "success", app, at=1200)
    assert [item[2:] for item in checks(writer)] == [
        ("Nightly", "build", "completed", "failure", 40),
        (derive.apart(41), "build", "completed", "success", 41),
    ]
    assert sync.head_ci(writer, repo, HEAD) == ("failure", {"failure": 1, "success": 1})
    # the start that arrives late neither takes the end back nor moves the run
    assert deliver(writer, 4, 41, None, VENDOR, at=1100) == []
    assert [item[2] for item in checks(writer)] == ["Nightly", derive.apart(41)]


def test_a_run_that_gets_its_proof_replaces_the_older_run_of_its_name(writer: Connection) -> None:
    repo = listed(writer)
    opened(writer)
    deliver(writer, 2, 40, "failure", VENDOR, at=1100)
    deliver(writer, 3, 41, None, TORN, at=1200)
    assert sync.head_ci(writer, repo, HEAD) == ("failure", {"failure": 1, "pending": 1})
    deliver(writer, 4, 41, "success", VENDOR, at=1300)
    assert [item[2:] for item in checks(writer)] == [("", "build", "completed", "success", 41)]
    assert (row(writer)["ci"], row(writer)["ci_counts"]) == ("success", {"success": 1})


def test_a_run_that_gets_its_proof_after_a_newer_one_leaves_the_rollup(writer: Connection) -> None:
    """The newer run keeps the row, and the CI is computed again although the delivery wrote no row."""
    repo = listed(writer)
    opened(writer)
    deliver(writer, 2, 41, None, TORN, at=1100)
    deliver(writer, 3, 42, "success", VENDOR, at=1200)
    assert row(writer)["ci"] == "pending"
    deliver(writer, 4, 41, "failure", VENDOR, at=1300, later=9)
    assert [item[2:] for item in checks(writer)] == [("", "build", "completed", "success", 42)]
    assert (row(writer)["ci"], sync.head_ci(writer, repo, HEAD)[0]) == ("success", "success")
    # the kept facts are from before it, so the merge waits for no aged build (Review 1 of #4628)
    assert row(writer)["changed_at"] == FIXED_NOW + timedelta(seconds=9)


def test_a_run_that_takes_a_row_of_the_same_result_makes_the_facts_due(writer: Connection) -> None:
    """Review 1 of #4628: the row of run 40 kept its result, so nothing said that the CI had turned green."""
    listed(writer)
    opened(writer)
    deliver(writer, 2, 40, "success", VENDOR, at=1100)
    deliver(writer, 3, 41, None, TORN, at=1200)
    assert row(writer)["ci"] == "pending"
    deliver(writer, 4, 41, "success", VENDOR, at=1300, later=9)
    assert [item[2:] for item in checks(writer)] == [("", "build", "completed", "success", 41)]
    assert (row(writer)["ci"], row(writer)["changed_at"]) == ("success", FIXED_NOW + timedelta(seconds=9))


@pytest.mark.parametrize("workflow", ["", "CI"])
def test_a_run_that_loses_its_proof_gives_back_the_row_it_had_taken(writer: Connection, workflow: str) -> None:
    """Review 1 of #4628: run 41 had replaced the failure of 40 in one row and lost its proof afterwards; the failure
    was in the history alone and the CI green. The mirror names it; a run that proves nothing (39) stands for none, and
    neither does an older one (38)."""
    repo = listed(writer)
    writer.execute("UPDATE hub.core_repo SET github_id = 7 WHERE id = %s", (repo,))
    opened(writer)
    for ident, conclusion, slug in ((38, "success", "vendor"), (39, "success", "dfx-agent"), (40, "failure", "vendor")):
        writer.execute(
            "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, app_id, app_slug, status, conclusion,"
            " fact_digest, seq, as_of, written_at, source, owner) VALUES (%s, 7, %s, 'build', 777, %s, 'completed', %s,"
            " sha256('f'), 1, %s, now(), 'delivery', 'invented-org')",
            (ident, HEAD, slug, conclusion, at(1100)),
        )
    # Review 2 of #4628: however many runs that prove nothing are newer than the failure
    writer.execute(
        "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, app_id, app_slug, status, conclusion,"
        " fact_digest, seq, as_of, written_at, source, owner) SELECT 1000 + i, 7, %s, 'build', 777, 'dfx-agent',"
        " 'completed', 'success', sha256('f'), 1, %s, now(), 'delivery', 'invented-org' FROM generate_series(1, 150) i",
        (HEAD, at(1100)),
    )
    deliver(writer, 2, 40, "failure", VENDOR, at=1100)
    deliver(writer, 3, 41, "success", VENDOR, at=1200)
    writer.execute("UPDATE hub.core_check SET workflow = %s", (workflow,))
    assert [item[6] for item in checks(writer)] == [41]
    deliver(writer, 4, 41, "success", TORN, at=1200)
    assert [item[2:] for item in checks(writer)] == [
        (workflow, "build", "completed", "failure", 40),
        (derive.apart(41), "build", "completed", "success", 41),
    ]
    assert (row(writer)["ci"], row(writer)["ci_counts"]) == ("failure", {"failure": 1, "success": 1})
    # said once more, nothing moves
    deliver(writer, 5, 41, "success", TORN, at=1200)
    assert [item[6] for item in checks(writer)] == [40, 41]


def test_a_delivery_ends_both_rows_of_one_run(writer: Connection) -> None:
    """Review 1 of #4628: beside the row of a delivery the reader wrote one with the workflow, and a delivery ended only
    the older of the two, so the CI stayed pending."""
    repo = listed(writer)
    opened(writer)
    deliver(writer, 2, 41, None, VENDOR, at=1100)
    stored_check(writer, repo, ("CI", "build", "neutral", 41))
    writer.execute("UPDATE hub.core_check SET status = 'in_progress', conclusion = NULL")
    deliver(writer, 3, 41, "success", VENDOR, at=1200)
    assert [item[2:] for item in checks(writer)] == [("CI", "build", "completed", "success", 41)]
    assert (row(writer)["ci"], row(writer)["ci_counts"]) == ("success", {"success": 1})


def read_head(
    connection: Connection,
    repo: UUID,
    kind: str,
    *,
    open_since: datetime | None = None,
    ended_at: datetime | None = None,
    ident: int = 41,
    conclusion: str = "success",
    also: tuple[graphql.Check, ...] = (),
    named: tuple[graphql.Check, ...] | None = None,
    now: datetime = FIXED_NOW,
) -> None:
    """The reader, which asked at `now`, writes the head as a pull request or as a listed branch: run `ident` of the
    workflow `CI` ended with `conclusion` (at `ended_at`), or 41 runs since `open_since`. As GitHub's list does, it
    names no other run of the name in that workflow; `also` are its other checks. `named` are all of its checks
    instead."""
    kept = pull_store.Repo(repo, UUID(ORG), "invented-org/core", None, "develop", None, "ok", None, None, ("develop",))
    run = graphql.Check("check_run", "build", "CI", "completed", conclusion, ident, None, ended_at)
    if open_since is not None:
        run = graphql.Check("check_run", "build", "CI", "in_progress", None, 41, open_since, None)
    answer = (run, *also) if named is None else named
    if kind == "branch":
        branch = graphql.Branch("develop", HEAD, None, answer)
        with connection.transaction():
            pull_store.lock_branches(connection, kept, (branch,))
            pull_store.write_branch(connection, kept, branch, now)
        return
    pull = graphql.Pull(
        number=12,
        title="Add a thing",
        author="dev-one",
        draft=False,
        labels=(),
        state="open",
        base="develop",
        head="feature",
        head_sha=HEAD,
        base_sha=DEVELOP,
        merged_by=None,
        created_at=at(1000),
        updated_at=at(1000),
        merged_at=None,
        closed_at=None,
        review_decision=None,
        mergeable="MERGEABLE",
        rollup=None,
        comment_count=0,
        comments=(),
        comments_cursor=None,
        checks=answer,
        checks_cursor=None,
    )
    with connection.transaction():
        pull_store.write_pull(connection, kept, pull, pull_store.Context(), cause="read", now=now)


def test_a_start_that_comes_after_the_reader_reopens_no_ended_run(writer: Connection) -> None:
    """Review 2 of #4628: the reader moved the ended run to the row of its workflow without its time, so the start that
    came late counted as newer and the run stood unfinished."""
    repo = listed(writer)
    opened(writer)
    deliver(writer, 2, 41, "success", VENDOR, at=1200)
    read_head(writer, repo, "pull")
    assert deliver(writer, 3, 41, None, VENDOR, at=1100) == []
    assert [item[2:] for item in checks(writer)] == [("CI", "build", "completed", "success", 41)]
    assert row(writer)["ci"] == "success"


def stored_ci(writer: Connection, kind: str) -> tuple[Any, ...] | None:
    """The CI of the head as `read_head` wrote it."""
    if kind == "pull":
        return writer.execute("SELECT ci, ci_counts FROM hub.core_pull WHERE number = 12").fetchone()
    return writer.execute("SELECT ci, ci_counts FROM hub.core_branch WHERE name = 'develop'").fetchone()


@pytest.mark.parametrize("ident", [41, 42])
@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_what_a_delivery_wrote_after_github_answered_stays(writer: Connection, kind: str, ident: int) -> None:
    """Review 2 of #4628: GitHub's answer named run 41 unfinished, and before it was written a delivery brought the
    failure - of the same run, or of a newer one of the name."""
    repo = listed(writer)
    opened(writer)
    writer.execute("UPDATE hub.core_branch SET head_sha = %s WHERE name = 'develop'", (HEAD,))
    deliver(writer, 2, 41, None, VENDOR, at=1100)
    writer.execute("UPDATE hub.core_check SET workflow = 'CI'")
    deliver(writer, 3, ident, "failure", VENDOR, at=1200, later=1)
    writer.execute("DELETE FROM hub.core_check WHERE github_id <> %s", (ident,))
    writer.execute("UPDATE hub.core_check SET workflow = 'CI'")
    read_head(writer, repo, kind, open_since=at(1100))
    assert [item[2:] for item in checks(writer)] == [("CI", "build", "completed", "failure", ident)]
    assert stored_ci(writer, kind) == ("failure", {"failure": 1})
    # the late start says nothing new either
    deliver(writer, 4, 41, None, VENDOR, at=1100)
    assert [item[6] for item in checks(writer) if item[5] == "failure"] == [ident]
    assert sync.head_ci(writer, repo, HEAD)[0] == "failure"
    # another read that asked before the delivery and is written last takes nothing back
    read_head(writer, repo, kind, open_since=at(1100))
    assert [item[6] for item in checks(writer) if item[5] == "failure"] == [ident]
    assert stored_ci(writer, kind) == ("failure", {"failure": 1})


@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_github_s_answer_decides_over_every_row_from_before_it(writer: Connection, kind: str) -> None:
    """Review 1 of #4628: GitHub names an end before the start, opens an ended run again, or lists an older run than a
    row holds. The hub believed its row for ever."""
    repo = listed(writer)
    opened(writer)
    writer.execute("UPDATE hub.core_branch SET head_sha = %s WHERE name = 'develop'", (HEAD,))
    deliver(writer, 2, 41, None, VENDOR, at=1100)
    read_head(writer, repo, kind, ended_at=at(1099))
    assert [item[2:] for item in checks(writer)] == [("CI", "build", "completed", "success", 41)]
    assert stored_ci(writer, kind) == ("success", {"success": 1})
    deliver(writer, 3, 41, "success", VENDOR, at=1200)
    read_head(writer, repo, kind, open_since=at(1100))
    assert [item[2:] for item in checks(writer)] == [("CI", "build", "in_progress", None, 41)]
    assert stored_ci(writer, kind) == ("pending", {"pending": 1})
    stored_check(writer, repo, ("Nightly", "build", "failure", 42))
    read_head(writer, repo, kind, ended_at=at(1300))
    assert stored_ci(writer, kind) == ("success", {"success": 1})


@pytest.mark.parametrize("ended", ["failure", "display"])
@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_read_ends_from_the_mirror_what_stands_apart(writer: Connection, kind: str, ended: str) -> None:
    """Review 1 of #4628: the start of run 41 was handed over before the mirror held its end, and GitHub lists 43 in its
    place, so nothing ended the row. An end that proves the run a display of the hub takes the row out."""
    repo = listed(writer)
    writer.execute("UPDATE hub.core_repo SET github_id = 7 WHERE id = %s", (repo,))
    opened(writer)
    writer.execute("UPDATE hub.core_branch SET head_sha = %s WHERE name = 'develop'", (HEAD,))
    deliver(writer, 2, 41, None, TORN, at=1200)
    read_head(writer, repo, kind, ident=43)
    assert stored_ci(writer, kind) == ("pending", {"pending": 1, "success": 1})
    conclusion, slug = ("failure", "other-ci") if ended == "failure" else ("success", "dfx-agent")
    writer.execute(
        "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, app_id, app_slug, status, conclusion,"
        " fact_digest, seq, as_of, written_at, source, owner) VALUES (41, 7, %s, 'build', 6080269, %s, 'completed', %s,"
        " sha256('f'), 1, %s, now(), 'delivery', 'invented-org')",
        (HEAD, slug, conclusion, at(1300)),
    )
    read_head(writer, repo, kind, ident=43)
    if ended == "display":
        assert [item[6] for item in checks(writer)] == [43]
        assert stored_ci(writer, kind) == ("success", {"success": 1})
        return
    assert {item[6]: item[5] for item in checks(writer)} == {41: "failure", 43: "success"}
    assert stored_ci(writer, kind) == ("failure", {"failure": 1, "success": 1})
    # the same start once more opens nothing again
    assert deliver(writer, 3, 41, None, TORN, at=1200) == []
    assert stored_ci(writer, kind) == ("failure", {"failure": 1, "success": 1})


@pytest.mark.parametrize("workflow", ["", "CI"])
@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_an_old_row_github_leaves_out_hides_no_failure_beside_a_run_apart(
    writer: Connection, kind: str, workflow: str
) -> None:
    """Review 2 of #4628: GitHub names the failure of 41; beside an unrelated run that stands apart, the row of 42 from
    before the read made the CI green."""
    repo = listed(writer)
    opened(writer)
    writer.execute("UPDATE hub.core_branch SET head_sha = %s WHERE name = 'develop'", (HEAD,))
    stored_check(writer, repo, (workflow, "build", "success", 42))
    stored_check(writer, repo, (derive.apart(50), "other", "success", 50))
    read_head(writer, repo, kind, conclusion="failure")
    assert stored_ci(writer, kind) == ("failure", {"failure": 1, "success": 1})


@pytest.mark.parametrize("passed_in", ["CI", ""])
@pytest.mark.parametrize("beside", ["none", "apart", "later"])
@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_every_run_github_names_counts_whatever_stands_beside(
    writer: Connection, kind: str, beside: str, passed_in: str
) -> None:
    """Review 1 of #4628: GitHub names the failure of 40 without a workflow and the pass of 41 in `CI`, or two Apps'
    runs of one name without one; an unrelated run that stood apart or came after the request let the pass hide the
    failure."""
    repo = listed(writer)
    opened(writer)
    writer.execute("UPDATE hub.core_branch SET head_sha = %s WHERE name = 'develop'", (HEAD,))
    if beside == "apart":
        stored_check(writer, repo, (derive.apart(50), "other", "success", 50))
    if beside == "later":
        stored_check(writer, repo, ("", "other", "success", 50))
        writer.execute("UPDATE hub.core_check SET read_at = %s", (FIXED_NOW + timedelta(seconds=1),))
    failed = graphql.Check("check_run", "lint", "", "completed", "failure", 40, None, None)
    passed = graphql.Check("check_run", "lint", passed_in, "completed", "success", 41, None, None)
    read_head(writer, repo, kind, ident=30, also=(failed, passed))
    assert stored_ci(writer, kind) == ("failure", {"failure": 1, "success": 2 + (beside != "none")})


@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_run_from_after_the_request_supersedes_what_github_named(writer: Connection, kind: str) -> None:
    """The other side of the test above: the re-run 42 came after GitHub was asked, which names 40 as failed."""
    repo = listed(writer)
    opened(writer)
    writer.execute("UPDATE hub.core_branch SET head_sha = %s WHERE name = 'develop'", (HEAD,))
    deliver(writer, 2, 42, "success", VENDOR, at=1200, later=1)
    read_head(writer, repo, kind, ident=40, conclusion="failure")
    assert stored_ci(writer, kind) == ("success", {"success": 1})


@pytest.mark.parametrize("beside", ["Nightly", "apart"])
@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_newer_run_of_another_workflow_opens_no_row_to_an_older_run(
    writer: Connection, kind: str, beside: str
) -> None:
    """Review 2 of #4628: the failure of 41 in `CI` came after GitHub was asked, which names 40 there and 42 of the same
    name in another workflow; 40 took the row of 41."""
    repo = listed(writer)
    opened(writer)
    writer.execute("UPDATE hub.core_branch SET head_sha = %s WHERE name = 'develop'", (HEAD,))
    deliver(writer, 2, 41, "failure", VENDOR, at=1200, later=1)
    writer.execute("UPDATE hub.core_check SET workflow = 'CI'")
    if beside == "apart":
        stored_check(writer, repo, (derive.apart(42), "build", "success", 42))
    other = graphql.Check("check_run", "build", "Nightly", "completed", "success", 42, None, None)
    read_head(writer, repo, kind, ident=40, also=(other,))
    assert {item[6]: item[5] for item in checks(writer)} == {41: "failure", 42: "success"}
    assert stored_ci(writer, kind) == ("failure", {"failure": 1, "success": 1})


def test_a_check_s_delivery_locks_its_head_before_the_repository(writer: Connection, migrated_db: HubDatabase) -> None:
    """Review 1 of #4628: a delivery that names another repository ID held the repository's row and wanted the lock of
    the head, the reader the other way round, and PostgreSQL ended the hand-off."""
    repo = listed(writer)
    writer.execute("UPDATE hub.core_repo SET github_id = 7 WHERE id = %s", (repo,))
    opened(writer)
    payload = gh.check_run(double(), CheckRun(1, "test", HEAD, "completed", "success"), "completed", 1200)
    payload["repository"] = {**payload["repository"], "id": 8}

    def deliver_it() -> None:
        with migrated_db.connect(migrated_db.writer_role, autocommit=True) as other, other.transaction():
            handoff.hand_off_safely(other, "check_run", payload, 2, FIXED_NOW)

    delivery = threading.Thread(target=deliver_it)
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as watch, writer.transaction():
        sync.lock_head(writer, repo, HEAD)
        delivery.start()
        waits = "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'"
        deadline = time.monotonic() + 20
        while watch.execute(waits).fetchall() == [(0,)] and time.monotonic() < deadline:
            time.sleep(0.005)
        writer.execute("SELECT 1 FROM hub.core_repo WHERE id = %s FOR UPDATE NOWAIT", (repo,))
    delivery.join(20)
    assert [item[6] for item in checks(writer)] == [1]


def mirrored_end(
    writer: Connection,
    conclusion: str,
    app: dict[str, Any],
    *,
    ident: int = 41,
    written: datetime | None = None,
    name: str = "build",
) -> None:
    """The mirror holds the run `ident` of the check `name` as ended by `app` at 1300; the end came three seconds after
    the first delivery, or at `written`."""
    writer.execute(
        "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, app_id, app_slug, status, conclusion,"
        " fact_digest, seq, as_of, written_at, source, owner) VALUES (%s, 7, %s, %s, %s, %s, 'completed', %s,"
        " sha256('f'), 1, %s, %s, 'delivery', 'invented-org')",
        (
            ident,
            HEAD,
            name,
            app["id"],
            app["slug"],
            conclusion,
            at(1300),
            written or FIXED_NOW + timedelta(seconds=3),
        ),
    )


def branch_too(writer: Connection) -> UUID:
    """The listed repository with GitHub's ID 7, its pull request 12 and develop, both at `HEAD`."""
    repo = listed(writer)
    writer.execute("UPDATE hub.core_repo SET github_id = 7 WHERE id = %s", (repo,))
    opened(writer)
    writer.execute("UPDATE hub.core_branch SET head_sha = %s WHERE name = 'develop'", (HEAD,))
    return repo


@pytest.mark.parametrize("known", [True, False], ids=["row", "mirror alone"])
@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_run_github_opened_again_ends_by_a_later_end_alone(writer: Connection, kind: str, known: bool) -> None:
    """Review 2 of #4628: a read saw the ended run 41 opened again, the next one names 43 in its place; the mirror's
    old end made the head green."""
    repo = branch_too(writer)
    if known:
        deliver(writer, 2, 41, "success", TORN, at=1300)
    else:
        deliver(writer, 2, 41, None, TORN, at=1100)
    mirrored_end(writer, "success", TORN, written=FIXED_NOW - timedelta(seconds=9))
    read_head(writer, repo, kind, open_since=at(1100))
    read_head(writer, repo, kind, ident=43)
    assert stored_ci(writer, kind) == ("pending", {"pending": 1, "success": 1})
    # neither does the delivery of the old end count once more
    deliver(writer, 3, 41, "success", TORN, at=1300)
    assert stored_ci(writer, kind) == ("pending", {"pending": 1, "success": 1})
    writer.execute(
        "UPDATE hub.gh_check_run SET conclusion = 'failure', as_of = %s, written_at = %s",
        (at(1400), FIXED_NOW + timedelta(seconds=9)),
    )
    read_head(writer, repo, kind, ident=43)
    assert stored_ci(writer, kind) == ("failure", {"failure": 1, "success": 1})


@pytest.mark.parametrize("reader_first", [True, False])
@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_the_end_of_a_run_counts_although_its_clock_is_before_the_start(
    writer: Connection, kind: str, reader_first: bool
) -> None:
    """Review 2 of #4628: the run began at 1100 and its end says 1099. The time of the start refused the end, and the CI
    stayed pending."""
    repo = branch_too(writer)
    began = at(1100).isoformat()
    if reader_first:
        read_head(writer, repo, kind, open_since=at(1100))
    deliver(writer, 2, 41, "failure", VENDOR, at=1099, later=1, started=began)
    if not reader_first:
        read_head(writer, repo, kind, open_since=at(1100))
    ended = [("CI", "build", "completed", "failure", 41)]
    assert [item[2:] for item in checks(writer)] == ended
    assert stored_ci(writer, kind) == ("failure", {"failure": 1})
    # the start that comes late says nothing new, neither does a read that asked before the end
    assert deliver(writer, 3, 41, None, VENDOR, at=1100, later=2) == []
    read_head(writer, repo, kind, open_since=at(1100))
    assert [item[2:] for item in checks(writer)] == ended


def test_the_late_start_of_an_ended_run_opens_nothing_although_its_clock_is_after_the_end(writer: Connection) -> None:
    """The other side: the end at 1099 came first, and the start of the same run names 1100."""
    repo = branch_too(writer)
    deliver(writer, 2, 41, "success", VENDOR, at=1099, started=at(1100).isoformat())
    assert deliver(writer, 3, 41, None, VENDOR, at=1100, later=1) == []
    assert sync.head_ci(writer, repo, HEAD) == ("success", {"success": 1})


@pytest.mark.parametrize("app", [VENDOR, TORN], ids=["proven", "apart"])
@pytest.mark.parametrize("by", ["delivery", "pull", "branch"])
def test_a_renamed_run_keeps_one_row(writer: Connection, by: str, app: dict[str, Any]) -> None:
    """Review 2 of #4628: neither writer compared the name, so run 41 stood unfinished under the old one for ever."""
    repo = branch_too(writer)
    deliver(writer, 2, 41, None, app, at=1100, name="lint")
    if by == "delivery":
        writer.execute("UPDATE hub.core_check SET workflow = 'CI' WHERE workflow = ''")
        deliver(writer, 3, 41, "success", app, at=1200)
    else:
        read_head(writer, repo, by, ended_at=at(1200))
    workflow = "CI" if app is VENDOR else derive.apart(41)
    assert [item[2:] for item in checks(writer)] == [(workflow, "build", "completed", "success", 41)]
    assert sync.head_ci(writer, repo, HEAD) == ("success", {"success": 1})


def test_a_renamed_run_gives_back_the_row_of_its_old_name(writer: Connection) -> None:
    """Run 41 had replaced the failure of 40 and is called `lint` now: the failure stands again."""
    repo = branch_too(writer)
    deliver(writer, 2, 40, "failure", VENDOR, at=1100)
    deliver(writer, 3, 41, None, VENDOR, at=1200)
    mirrored_end(writer, "failure", VENDOR, ident=40)
    deliver(writer, 4, 41, "success", VENDOR, at=1300, name="lint")
    assert {(item[3], item[5], item[6]) for item in checks(writer)} == {
        ("build", "failure", 40),
        ("lint", "success", 41),
    }
    assert sync.head_ci(writer, repo, HEAD) == ("failure", {"failure": 1, "success": 1})


@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_read_keeps_the_name_a_delivery_gave_after_github_was_asked(writer: Connection, kind: str) -> None:
    repo = branch_too(writer)
    deliver(writer, 2, 41, "success", VENDOR, at=1200, later=1, name="lint")
    read_head(writer, repo, kind, open_since=at(1100))
    assert [item[2:] for item in checks(writer)] == [("CI", "lint", "completed", "success", 41)]


@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_failure_counts_whose_place_a_run_took_that_the_answer_skips(writer: Connection, kind: str) -> None:
    """Review 1 of #4628: GitHub names the App's ID alone, so `parse_checks` takes run 41 for a display of the hub; the
    failure of 40 it displaced counted no more after the read."""
    repo = branch_too(writer)
    stored_check(writer, repo, ("CI", "build", "failure", 40))
    deliver(writer, 2, 41, "success", TORN, at=1200)
    node = {"__typename": "CheckRun", "name": "build", "checkSuite": {"app": {"databaseId": TORN["id"]}}}
    answer = tuple(graphql.parse_checks([node]))
    assert answer == ()
    for _ in range(2):
        read_head(writer, repo, kind, named=answer)
        assert stored_ci(writer, kind) == ("failure", {"failure": 1, "success": 1}) == sync.head_ci(writer, repo, HEAD)


@pytest.mark.parametrize("second", [False, True], ids=["one row", "two rows"])
@pytest.mark.parametrize("app", [{"id": 6080269, "slug": "dfx-agent"}, TORN], ids=["proven", "apart"])
@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_an_end_from_the_mirror_names_the_run_as_it_is_called_then(
    writer: Connection, kind: str, app: dict[str, Any], second: bool
) -> None:
    """Review 2 of #4628: run 41 began as `lint` and failed as the hub's verdict `agent/ci`. Its row's old name made it
    a display, so the failure went and the CI turned green. An earlier version may have left it a second row."""
    repo = branch_too(writer)
    deliver(writer, 2, 41, None, TORN, at=1100, name="lint")
    if second:
        stored_check(writer, repo, (derive.apart(41), "agent/ci", "neutral", 41))
        writer.execute("UPDATE hub.core_check SET status = 'in_progress', conclusion = NULL")
    mirrored_end(writer, "failure", app, name="agent/ci")
    read_head(writer, repo, kind, ident=42)
    workflow = "" if app is not TORN else derive.apart(41)
    assert {item[2:] for item in checks(writer)} == {
        (workflow, "agent/ci", "completed", "failure", 41),
        ("CI", "build", "completed", "success", 42),
    }
    assert stored_ci(writer, kind) == ("failure", {"failure": 1, "success": 1})


@pytest.mark.parametrize("first", [40, 41])
@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_of_two_runs_a_rename_gives_one_name_the_newer_has_the_row(writer: Connection, kind: str, first: int) -> None:
    """Review 1 of #4628: GitHub named 40 `build` and 41 `lint`; then a delivery brought the failure of 41 as `build`,
    and the pass of 40 took its row."""
    repo = branch_too(writer)
    deliver(writer, 2, 41, "failure", VENDOR, at=1200, later=1)
    passed = graphql.Check("check_run", "build", "CI", "completed", "success", 40, None, at(1100))
    running = graphql.Check("check_run", "lint", "CI", "in_progress", None, 41, at(1100), None)
    read_head(writer, repo, kind, named=(passed, running) if first == 40 else (running, passed))
    assert [item[2:] for item in checks(writer)] == [("CI", "build", "completed", "failure", 41)]
    assert stored_ci(writer, kind)[0] == sync.head_ci(writer, repo, HEAD)[0] == "failure"  # type: ignore[index]


@pytest.mark.parametrize("app", [VENDOR, TORN], ids=["proven", "apart"])
@pytest.mark.parametrize("own_row", [True, False], ids=["a row of its own", "back from the mirror"])
@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_failure_counts_whose_place_a_run_left_after_github_was_asked(
    writer: Connection, kind: str, own_row: bool, app: dict[str, Any]
) -> None:
    """Review 1 of #4628: GitHub's list named 41 as `build` in the place of the failed 40; then a delivery called 41
    `lint`, and the read counted 40 no more."""
    repo = branch_too(writer)
    if own_row:
        stored_check(writer, repo, ("CI", "build", "failure", 40))
    else:
        deliver(writer, 2, 40, "failure", VENDOR, at=1100)
        mirrored_end(writer, "failure", VENDOR, ident=40)
    deliver(writer, 3, 41, None, app, at=1200)
    deliver(writer, 4, 41, "success", app, at=1300, later=1, name="lint")
    read_head(writer, repo, kind, open_since=at(1200))
    assert {(item[3], item[5], item[6]) for item in checks(writer)} == {
        ("build", "failure", 40),
        ("lint", "success", 41),
    }
    assert stored_ci(writer, kind) == ("failure", {"failure": 1, "success": 1})


@pytest.mark.parametrize(("displaced", "nightly"), [("failure", "success"), ("success", "failure")])
@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_displaced_run_and_an_older_one_of_another_workflow_hide_no_failure(
    writer: Connection, kind: str, displaced: str, nightly: str
) -> None:
    """Review 1 of #4628: run 41 stands apart in the place of 40, whose workflow is not known, and GitHub also names the
    older 39 of the name in another workflow. Both count."""
    repo = branch_too(writer)
    stored_check(writer, repo, ("", "build", displaced, 40))
    deliver(writer, 2, 41, "success", TORN, at=1200)
    older = graphql.Check("check_run", "build", "Nightly", "completed", nightly, 39, None, None)
    read_head(writer, repo, kind, also=(older,))
    assert stored_ci(writer, kind) == ("failure", {"failure": 1, "success": 2})


@pytest.mark.parametrize("state", ["failure", "pending"])
@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_an_older_run_takes_no_row_of_a_displaced_one_that_did_not_pass(
    writer: Connection, kind: str, state: str
) -> None:
    """Reviews 1 of #4865: neither 40, which failed or still runs, nor the older pass 39 that GitHub names names its
    workflow, so 39 took the row, and the CI turned green."""
    repo = branch_too(writer)
    stored_check(writer, repo, ("", "build", "failure", 40))
    if state == "pending":
        writer.execute("UPDATE hub.core_check SET status = 'in_progress', conclusion = NULL")
    deliver(writer, 2, 41, "success", TORN, at=1200)
    older = graphql.Check("check_run", "build", "", "completed", "success", 39, None, None)
    for _ in range(2):
        read_head(writer, repo, kind, named=(older,))
        assert stored_ci(writer, kind)[0] == sync.head_ci(writer, repo, HEAD)[0] == state  # type: ignore[index]
        assert {item[6] for item in checks(writer)} == {40, 41}


@pytest.mark.parametrize("written", [timedelta(seconds=-9), timedelta(seconds=9)], ids=["known", "new"])
@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_pass_the_mirror_proves_hides_no_failure_github_names(
    writer: Connection, kind: str, written: timedelta
) -> None:
    """Review 1 of #4865: run 41 began apart and its end proves it as a pass, whose workflow is not known; it superseded
    the failed 40 of `CI` that GitHub names, and that one got no row. 43 has the place of 41 and is skipped."""
    repo = branch_too(writer)
    deliver(writer, 2, 41, None, TORN, at=1100)
    deliver(writer, 3, 43, "success", TORN, at=1400)
    mirrored_end(writer, "success", VENDOR, written=FIXED_NOW + written)
    for _ in range(2):
        read_head(writer, repo, kind, ident=40, conclusion="failure")
        assert stored_ci(writer, kind)[0] == "failure"  # type: ignore[index]
        assert ("CI", "build", "completed", "failure", 40) in [item[2:] for item in checks(writer)]


@pytest.mark.parametrize("name", ["build", "lint"])
@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_late_start_of_a_pass_the_mirror_proves_hides_no_failure_github_names(
    writer: Connection, kind: str, name: str
) -> None:
    """Review 2 of #4865: the start of run 41, which stands apart, came after GitHub was asked, and the mirror held its
    end, which proves it as a pass; it superseded the failed 40 of `CI` that GitHub names."""
    repo = branch_too(writer)
    deliver(writer, 2, 41, None, TORN, at=1100, later=1, name=name)
    mirrored_end(writer, "success", VENDOR)
    # Review 1 of #4928: nor does it in another read that asked at the same time, as for two branches at one commit
    for _ in range(2):
        read_head(writer, repo, kind, ident=40, conclusion="failure")
        # Review 2 of #4974: its end counts at once
        assert stored_ci(writer, kind) == ("failure", {"failure": 1, "success": 1}) == sync.head_ci(writer, repo, HEAD)
        assert {item[2:] for item in checks(writer)} == {
            ("CI", "build", "completed", "failure", 40),
            (derive.apart(41), "build", "completed", "success", 41),
        }
    # the next read asks GitHub after that delivery, and it gives the run its place
    read_head(writer, repo, kind, ident=40, conclusion="failure", now=FIXED_NOW + timedelta(seconds=2))
    assert stored_ci(writer, kind) == ("failure", {"failure": 1, "success": 1})
    assert ("", "build", "completed", "success", 41) in [item[2:] for item in checks(writer)]


LINT = graphql.Check("check_run", "lint", "CI", "completed", "success", 7, None, None)
"""An unrelated pass of the head."""


@pytest.mark.parametrize("named", [True, False], ids=["the answer", "an earlier read"])
@pytest.mark.parametrize(("first", "last"), [("pull", "branch"), ("branch", "pull")])
def test_two_reads_of_one_moment_know_the_workflow_of_a_late_pass_from_its_suite(
    writer: Connection, first: str, last: str, named: bool
) -> None:
    """Review 2 of #4974: GitHub's answer names the suite of run 41, which the first read had not stored yet; that one
    kept the run unfinished and the second one did not."""
    repo = branch_too(writer)
    if not named:
        stored_check(writer, repo, ("CI", "Vendor", "success", 500), kind="check_suite")
    deliver(writer, 2, 41, None, TORN, at=1100, later=1)
    mirrored_end(writer, "success", VENDOR)
    writer.execute("UPDATE hub.gh_check_run SET suite_id = 500")
    suite = graphql.Check("check_suite", "Vendor", "CI", "completed", "success", 500, None, None)
    for kind in (first, last):
        read_head(writer, repo, kind, named=(LINT, suite) if named else (LINT,))
        assert stored_ci(writer, kind) == ("success", {"success": 2})
        assert ("CI", "build", "completed", "success", 41) in [item[2:] for item in checks(writer)]


@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_late_pass_beside_no_other_run_of_its_name_counts_at_once(writer: Connection, kind: str) -> None:
    """Review 2 of #4974: nothing competes with run 41, yet it stayed unfinished, and no delivery orders a read of a
    branch."""
    repo = branch_too(writer)
    deliver(writer, 2, 41, None, TORN, at=1100, later=1)
    mirrored_end(writer, "success", VENDOR)
    for _ in range(2):
        read_head(writer, repo, kind, named=(LINT,))
        assert stored_ci(writer, kind) == ("success", {"success": 2}) == sync.head_ci(writer, repo, HEAD)


@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_an_end_is_written_as_its_proof_was_judged(
    writer: Connection, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4974: after the proven failure of run 41 was read, the mirror's writer stored a later pass that
    proves nothing; the pass took the proof of the failure."""
    repo = branch_too(writer)
    stored_check(writer, repo, ("CI", "Vendor", "success", 500), kind="check_suite")
    stored_check(writer, repo, ("CI", "build", "failure", 40))
    deliver(writer, 2, 41, None, TORN, at=1100)
    mirrored_end(writer, "failure", VENDOR)
    writer.execute("UPDATE hub.gh_check_run SET suite_id = 500")
    judge = display.unproven

    def meanwhile(app_id: Any, slug: Any) -> bool:
        writer.execute(
            "UPDATE hub.gh_check_run SET conclusion = 'success', app_id = %s, app_slug = %s, as_of = %s WHERE id = 41",
            (TORN["id"], TORN["slug"], at(1400)),
        )
        return judge(app_id, slug)

    monkeypatch.setattr(display, "unproven", meanwhile)
    read_head(writer, repo, kind, named=(LINT,))
    assert ("CI", "build", "completed", "failure", 41) in [item[2:] for item in checks(writer)]
    assert stored_ci(writer, kind) == ("failure", {"failure": 1, "success": 1})


@pytest.mark.parametrize(("first", "last"), [("pull", "branch"), ("branch", "pull")])
def test_two_reads_of_one_moment_count_the_failure_the_first_took_from_the_mirror(
    writer: Connection, first: str, last: str
) -> None:
    """Review 2 of #4974: GitHub leaves run 41 out; the first read gave its failure a place, and the second one dropped
    it."""
    repo = branch_too(writer)
    deliver(writer, 2, 41, None, TORN, at=1100)
    mirrored_end(writer, "failure", VENDOR)
    for kind in (first, last):
        read_head(writer, repo, kind, named=(LINT,))
        assert stored_ci(writer, kind) == ("failure", {"failure": 1, "success": 1})


@pytest.mark.parametrize(("first", "last"), [("pull", "branch"), ("branch", "pull")])
def test_an_earlier_read_that_is_written_last_hides_no_failure(writer: Connection, first: str, last: str) -> None:
    """Review 1 of #4974: a read that asked after the start of run 41 ended it beside the failed 40; then one that had
    asked before the start found 41 written after it asked, and its pull request or branch turned green."""
    repo = branch_too(writer)
    deliver(writer, 2, 41, None, TORN, at=1100, later=1)
    mirrored_end(writer, "success", VENDOR)
    both = ("failure", {"failure": 1, "success": 1})
    read_head(writer, repo, first, ident=40, conclusion="failure", now=FIXED_NOW + timedelta(seconds=5))
    assert stored_ci(writer, first) == both
    read_head(writer, repo, last, ident=40, conclusion="failure")
    assert (stored_ci(writer, first), stored_ci(writer, last)) == (both, both)


@pytest.mark.parametrize(("first", "last"), [("pull", "branch"), ("branch", "pull")])
def test_an_earlier_read_that_names_neither_run_hides_no_failure(writer: Connection, first: str, last: str) -> None:
    """Review 1 of #4974: the failed 39 began after the earlier read asked too, so its answer names neither run."""
    repo = branch_too(writer)
    deliver(writer, 2, 41, None, TORN, at=1100, later=1)
    mirrored_end(writer, "success", VENDOR)
    both = ("failure", {"failure": 1, "success": 1})
    read_head(writer, repo, first, ident=39, conclusion="failure", now=FIXED_NOW + timedelta(seconds=5))
    read_head(writer, repo, last, named=())
    assert (stored_ci(writer, first), stored_ci(writer, last)) == (both, both)


@pytest.mark.parametrize("known", [True, False], ids=["named", "left out"])
@pytest.mark.parametrize(("first", "last"), [("pull", "branch"), ("branch", "pull")])
def test_an_earlier_read_hides_no_failure_a_delivery_brought_before_the_later_one_was_written(
    writer: Connection, first: str, last: str, known: bool
) -> None:
    """Review 1 of #4974: both reads asked while 39 ran, and a delivery brought its failure after the later one asked,
    so its row had a later `read_at` than that of run 41, which the later read ended."""
    repo = branch_too(writer)
    stored_check(writer, repo, ("CI", "build", "failure", 39))
    writer.execute("UPDATE hub.core_check SET status = 'in_progress', conclusion = NULL")
    deliver(writer, 2, 41, None, TORN, at=1100, later=1)
    mirrored_end(writer, "success", VENDOR)
    deliver(writer, 3, 39, "failure", VENDOR, at=1200, later=7)
    running = graphql.Check("check_run", "build", "CI", "in_progress", None, 39, at(1050), None)
    both = ("failure", {"failure": 1, "success": 1})
    read_head(writer, repo, first, named=(running,), now=FIXED_NOW + timedelta(seconds=5))
    read_head(writer, repo, last, named=(running,) if known else ())
    assert (stored_ci(writer, first), stored_ci(writer, last)) == (both, both)


RUNNING_39 = graphql.Check("check_run", "build", "CI", "in_progress", None, 39, at(1050), None)
FAILED_39 = graphql.Check("check_run", "build", "CI", "completed", "failure", 39, at(1050), None)


@pytest.mark.parametrize("known", [True, False], ids=["named", "left out"])
@pytest.mark.parametrize(("first", "last"), [("pull", "branch"), ("branch", "pull")])
def test_an_earlier_read_hides_no_failure_beside_a_pass_the_later_one_named(
    writer: Connection, first: str, last: str, known: bool
) -> None:
    """Review 1 of #5177: no run stands apart. The later answer names 39 as running and the pass 41 without a workflow,
    and a delivery brought the failure of 39 before it was written."""
    repo = branch_too(writer)
    stored_check(writer, repo, ("CI", "build", "failure", 39))
    writer.execute("UPDATE hub.core_check SET status = 'in_progress', conclusion = NULL")
    deliver(writer, 2, 39, "failure", VENDOR, at=1200, later=7)
    passed = graphql.Check("check_run", "build", "", "completed", "success", 41, None, None)
    both = ("failure", {"failure": 1, "success": 1})
    read_head(writer, repo, first, named=(RUNNING_39, passed), now=FIXED_NOW + timedelta(seconds=5))
    read_head(writer, repo, last, named=(RUNNING_39,) if known else ())
    assert (stored_ci(writer, first), stored_ci(writer, last)) == (both, both)


@pytest.mark.parametrize("known", [True, False], ids=["named", "left out"])
@pytest.mark.parametrize(("first", "last"), [("pull", "branch"), ("branch", "pull")])
def test_an_earlier_read_hides_no_failure_the_second_of_two_later_ones_named(
    writer: Connection, first: str, last: str, known: bool
) -> None:
    """Review 1 of #5177: one read ended the pass 41 beside the failed 39, and the next one named 39 alone."""
    repo = branch_too(writer)
    deliver(writer, 2, 41, None, TORN, at=1100, later=1)
    mirrored_end(writer, "success", VENDOR)
    for seconds in (5, 10):
        read_head(writer, repo, first, named=(FAILED_39,), now=FIXED_NOW + timedelta(seconds=seconds))
        assert stored_ci(writer, first)[0] == "failure"  # type: ignore[index]
    read_head(writer, repo, last, named=(FAILED_39,) if known else ())
    assert stored_ci(writer, last) == ("failure", {"failure": 1, "success": 1})


@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_read_moves_no_time_of_a_run_that_stands_apart(writer: Connection, kind: str) -> None:
    """Review 1 of #5177: the answer names 42, which stands apart, as running. Its end, whose clock is before its start,
    came into the mirror alone; the read gave the row of 42 the later time of the delivery of 39, so that the end never
    counted."""
    repo = branch_too(writer)
    stored_check(writer, repo, ("CI", "build", "success", 39))
    writer.execute("UPDATE hub.core_check SET status = 'in_progress', conclusion = NULL")
    deliver(writer, 2, 41, None, TORN, at=1100, later=1)
    mirrored_end(writer, "success", VENDOR)
    deliver(writer, 3, 42, None, TORN, at=1400, later=2)
    mirrored_end(writer, "success", VENDOR, ident=42, written=FIXED_NOW + timedelta(seconds=6))
    deliver(writer, 4, 39, "success", VENDOR, at=1200, later=7)
    running = graphql.Check("check_run", "build", "CI", "in_progress", None, 42, at(1400), None)
    read_head(writer, repo, kind, named=(RUNNING_39, running), now=FIXED_NOW + timedelta(seconds=5))
    assert stored_ci(writer, kind)[0] == "pending"  # type: ignore[index]
    passed = graphql.Check("check_run", "build", "CI", "completed", "success", 39, at(1050), at(1200))
    for seconds in (20, 30):
        read_head(writer, repo, kind, named=(passed,), now=FIXED_NOW + timedelta(seconds=seconds))
        assert stored_ci(writer, kind)[0] == "success"  # type: ignore[index]


@pytest.mark.parametrize(("first", "last"), [("pull", "branch"), ("branch", "pull")])
def test_a_delivery_since_the_later_read_takes_back_nothing_that_read_counted(
    writer: Connection, first: str, last: str
) -> None:
    """A delivery named the failed 39 once more after the later read. The CI it computes from the rows follows the newer
    run 41, but a read keeps the failure GitHub names."""
    repo = branch_too(writer)
    deliver(writer, 2, 41, None, TORN, at=1100, later=1)
    mirrored_end(writer, "success", VENDOR)
    both = ("failure", {"failure": 1, "success": 1})
    read_head(writer, repo, first, named=(FAILED_39,), now=FIXED_NOW + timedelta(seconds=5))
    assert stored_ci(writer, first) == both
    deliver(writer, 3, 39, "failure", VENDOR, at=1250, later=8)
    assert sync.head_ci(writer, repo, HEAD) == ("success", {"success": 1})
    read_head(writer, repo, last, named=(FAILED_39,))
    assert stored_ci(writer, last) == both
    read_head(writer, repo, last, named=(FAILED_39,), now=FIXED_NOW + timedelta(seconds=20))
    assert stored_ci(writer, last)[0] == "failure"  # type: ignore[index]


def nightly(status: str, conclusion: str | None, ident: int = 41) -> graphql.Check:
    """Run `ident` of `build` in the workflow `Nightly`, which began at 1060 and, once it ended, did so at 1150."""
    return graphql.Check(
        "check_run", "build", "Nightly", status, conclusion, ident, at(1060), at(1150) if conclusion else None
    )


@pytest.mark.parametrize(
    ("newer", "ci"),
    [
        (nightly("completed", "failure"), ("failure", {"failure": 1, "success": 1})),
        (nightly("in_progress", None), ("pending", {"pending": 1, "success": 1})),
    ],
    ids=["failed", "opened again"],
)
@pytest.mark.parametrize(("first", "last"), [("pull", "branch"), ("branch", "pull"), ("pull", "pull")])
def test_a_counted_pass_looks_no_newer_than_it_is(
    writer: Connection, first: str, last: str, newer: graphql.Check, ci: tuple[str, dict[str, int]]
) -> None:
    """Review 2 of #5177: a read that asked at 5 counted the pass 41 beside 39, whose own pass a delivery brought at 7.
    That gave 41 the time 7 too, so a read that asked at 6 and names 41 in another state, of the same times at GitHub,
    lost against the old pass, and the head stayed green."""
    repo = branch_too(writer)
    stored_check(writer, repo, ("CI", "build", "success", 39))
    writer.execute("UPDATE hub.core_check SET status = 'in_progress', conclusion = NULL")
    deliver(writer, 2, 39, "success", VENDOR, at=1200, later=7)
    passed = nightly("completed", "success")
    read_head(writer, repo, first, named=(RUNNING_39, passed), now=FIXED_NOW + timedelta(seconds=5))
    assert stored_ci(writer, first) == ("success", {"success": 2})
    read_head(writer, repo, last, named=(RUNNING_39, newer), now=FIXED_NOW + timedelta(seconds=6))
    assert stored_ci(writer, last) == ci


@pytest.mark.parametrize(("first", "last"), [("pull", "branch"), ("branch", "pull"), ("pull", "pull")])
def test_an_old_pass_no_read_counted_hides_no_failure(writer: Connection, first: str, last: str) -> None:
    """Review 2 of #5177: both answers leave out the old pass 41 without a workflow. The read that asked at 5 gave it
    the time 7 of the delivery of 39, as if it were as new, and it hid the failed 40 that a read names which asked at
    6."""
    repo = branch_too(writer)
    stored_check(writer, repo, ("", "build", "success", 41))
    stored_check(writer, repo, ("CI", "build", "success", 39))
    writer.execute("UPDATE hub.core_check SET status = 'in_progress', conclusion = NULL WHERE github_id = 39")
    deliver(writer, 2, 39, "success", VENDOR, at=1200, later=7)
    read_head(writer, repo, first, named=(RUNNING_39,), now=FIXED_NOW + timedelta(seconds=5))
    assert stored_ci(writer, first) == ("success", {"success": 1})
    failed = nightly("completed", "failure", 40)
    read_head(writer, repo, last, named=(RUNNING_39, failed), now=FIXED_NOW + timedelta(seconds=6))
    assert stored_ci(writer, last) == ("failure", {"failure": 1, "success": 1})


@pytest.mark.parametrize(("first", "last"), [("pull", "branch"), ("branch", "pull"), ("pull", "pull")])
def test_an_earlier_read_that_names_the_newer_run_alone_hides_no_failure(
    writer: Connection, first: str, last: str
) -> None:
    """Review 1 of #5177 at 5a3b3b34: the later read counts the failed 39 of `CI` beside the pass 41 without a workflow;
    the earlier one, written last, names 41 alone."""
    repo = branch_too(writer)
    passed = graphql.Check("check_run", "build", "", "completed", "success", 41, None, None)
    both = ("failure", {"failure": 1, "success": 1})
    read_head(writer, repo, first, named=(FAILED_39, passed), now=FIXED_NOW + timedelta(seconds=5))
    assert stored_ci(writer, first) == both
    read_head(writer, repo, last, named=(passed,))
    assert stored_ci(writer, last) == both
    read_head(writer, repo, last, named=(passed,), now=FIXED_NOW + timedelta(seconds=9))
    assert stored_ci(writer, last) == ("success", {"success": 1})


@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_run_that_takes_the_row_of_another_takes_no_mark_of_it(writer: Connection, kind: str) -> None:
    """A delivery about a run keeps the mark of the read that counted it; another run in its row was counted by none."""
    repo = branch_too(writer)
    read_head(writer, repo, kind, named=(graphql.Check("check_run", "build", "", "in_progress", None, 39, None, None),))
    mark = "SELECT github_id, counted_at, known_at FROM hub.core_check"
    assert writer.execute(mark).fetchall() == [(39, FIXED_NOW, FIXED_NOW)]
    deliver(writer, 2, 39, "failure", VENDOR, at=1200, later=1)
    assert writer.execute(mark).fetchall() == [(39, FIXED_NOW, FIXED_NOW)]
    deliver(writer, 3, 41, "success", VENDOR, at=1300, later=2)
    assert writer.execute(mark).fetchall() == [(41, None, None)]


@pytest.mark.parametrize("apart", [None, 2, 6], ids=["left out", "apart before both", "apart between them"])
@pytest.mark.parametrize("late", [True, False], ids=["pass before the first is written", "pass after it"])
@pytest.mark.parametrize(("first", "last"), [("pull", "branch"), ("branch", "pull"), ("pull", "pull")])
def test_a_run_an_earlier_read_counted_hides_no_failure_the_last_one_names(
    writer: Connection, first: str, last: str, late: bool, apart: int | None
) -> None:
    """Review 1 of #5233: the read that asked at 5 counted the failed 39 and the running 41 without a workflow beside
    each other, and a delivery brought the pass of 41 at 8. The read that asked at 7 names 39 alone; 41 had a row from
    after that and turned the head green. In two cases 42, which stands apart, has the place of 41."""
    repo = branch_too(writer)
    deliver(writer, 2, 41, None, VENDOR, at=1060, later=1)
    if apart is not None:
        deliver(writer, 3, 42, None, TORN, at=1100, later=apart)
    running = graphql.Check("check_run", "build", "", "in_progress", None, 41, at(1060), None)
    if late:
        deliver(writer, 4, 41, "success", VENDOR, at=1200, later=8)
    read_head(
        writer,
        repo,
        first,
        named=(FAILED_39,) if apart == 2 else (FAILED_39, running),
        now=FIXED_NOW + timedelta(seconds=5),
    )
    # the limit until the next read: no read had counted 41, and its row came after this one asked
    unknown = late and apart == 2
    assert stored_ci(writer, first)[0] == ("pending" if unknown else "failure")  # type: ignore[index]
    if not late:
        deliver(writer, 4, 41, "success", VENDOR, at=1200, later=8)
    read_head(writer, repo, last, named=(FAILED_39,), now=FIXED_NOW + timedelta(seconds=7))
    beside = {} if apart is None else {"pending": 1}
    if unknown:
        assert stored_ci(writer, last) == ("pending", {"success": 1, "pending": 1})
        read_head(writer, repo, last, named=(FAILED_39,), now=FIXED_NOW + timedelta(seconds=9))
    assert stored_ci(writer, last) == ("failure", {"failure": 1, "success": 1} | beside)


@pytest.mark.parametrize(("first", "last"), [("pull", "branch"), ("branch", "pull"), ("pull", "pull")])
def test_a_re_run_that_came_after_the_reads_asked_replaces_the_older_one(
    writer: Connection, first: str, last: str
) -> None:
    """Review 1 of #5233 at d1e18543: the re-run 41 came after both reads asked, so the failed 39 they name is out of
    date. The read that asked at 5 marked 41 as if it had known it, and the one that asked at 7 showed the failure."""
    repo = branch_too(writer)
    deliver(writer, 2, 41, "success", VENDOR, at=1200, later=8)
    for kind, seconds in ((first, 5), (last, 7)):
        read_head(writer, repo, kind, named=(FAILED_39,), now=FIXED_NOW + timedelta(seconds=seconds))
        assert stored_ci(writer, kind) == ("success", {"success": 1})
        # counted, but no read knew it when it asked
        assert marks(writer, 41) == [(FIXED_NOW + timedelta(seconds=seconds), None)]


NAMELESS_39 = graphql.Check("check_run", "build", "", "completed", "failure", 39, at(1050), None)


@pytest.mark.parametrize(("first", "last"), [("pull", "branch"), ("branch", "pull")])
def test_a_pass_of_a_known_workflow_a_later_read_counted_hides_no_failure(
    writer: Connection, first: str, last: str
) -> None:
    """Review 1 of #5233 at 0dff7e6d: the read that asked at 5 names the failed 39 without a workflow, and the pass 40
    of `Nightly` came at 8, before it was written, so it counted both. The one that asked at 0 names neither and is
    written last; 40 superseded 39 there, and the head turned green."""
    repo = branch_too(writer)
    deliver(writer, 2, 39, "failure", VENDOR, at=1100, later=1)
    stored_check(writer, repo, ("Nightly", "build", "success", 40))
    writer.execute("UPDATE hub.core_check SET read_at = %s WHERE github_id = 40", (FIXED_NOW + timedelta(seconds=8),))
    both = ("failure", {"failure": 1, "success": 1})
    read_head(writer, repo, first, named=(NAMELESS_39,), now=FIXED_NOW + timedelta(seconds=5))
    assert stored_ci(writer, first) == both
    read_head(writer, repo, last, named=())
    assert stored_ci(writer, last) == both


@pytest.mark.parametrize(("first", "last"), [("pull", "branch"), ("branch", "pull")])
def test_a_re_run_that_stood_apart_when_a_read_counted_the_older_one_replaces_it(
    writer: Connection, first: str, last: str
) -> None:
    """Review 1 of #5233 at 0dff7e6d: the read that asked at 5 names neither the running 39 nor its re-run 41, which
    stood apart. The mirror alone proves the pass of 41, in `Nightly`; the time of its row from when it stood apart
    kept the failed 39 red in the read that asked at 0 and is written last."""
    repo = branch_too(writer)
    stored_check(writer, repo, ("Nightly", "Vendor", "success", 500), kind="check_suite")
    deliver(writer, 2, 39, None, VENDOR, at=1050, later=1)
    deliver(writer, 3, 41, None, TORN, at=1100, later=2)
    read_head(writer, repo, first, named=(), now=FIXED_NOW + timedelta(seconds=5))
    assert stored_ci(writer, first) == ("pending", {"pending": 2})
    deliver(writer, 4, 39, "failure", VENDOR, at=1200, later=6)
    mirrored_end(writer, "success", VENDOR)
    writer.execute("UPDATE hub.gh_check_run SET suite_id = 500")
    read_head(writer, repo, last, named=())
    assert stored_ci(writer, last) == ("success", {"success": 1})


@pytest.mark.parametrize("by", ["delivery", "mirror"])
@pytest.mark.parametrize("workflow", ["CI", ""])
@pytest.mark.parametrize(("first", "last"), [("pull", "branch"), ("branch", "pull")])
def test_a_failure_counted_apart_gives_way_to_its_passed_re_run_once_it_is_proven(
    writer: Connection, first: str, last: str, workflow: str, by: str
) -> None:
    """Review 1 of #5233 at d1e18543: a read that asked at 5 counted 38, which stood apart, and marked it. Once proven,
    it stood red beside its passed re-run 39 in a read that asked earlier and is written last."""
    repo = branch_too(writer)
    deliver(writer, 2, 38, None, TORN, at=1100, later=1)
    read_head(writer, repo, first, named=(), now=FIXED_NOW + timedelta(seconds=5))
    assert stored_ci(writer, first) == ("pending", {"pending": 1})
    if by == "delivery":
        deliver(writer, 3, 38, "failure", VENDOR, at=1200, later=6)
    else:
        mirrored_end(writer, "failure", VENDOR, ident=38)
    passed = graphql.Check("check_run", "build", workflow, "completed", "success", 39, None, None)
    read_head(writer, repo, last, named=(passed,))
    assert stored_ci(writer, last) == ("success", {"success": 1})


@pytest.mark.parametrize("by", ["mirror", "delivery"])
@pytest.mark.parametrize("apart", [41, 39], ids=["the newer one apart", "the older one apart"])
@pytest.mark.parametrize(("first", "last"), [("pull", "branch"), ("branch", "pull"), ("branch", "branch")])
def test_a_run_one_answer_named_apart_beside_another_of_its_name_hides_no_failure_once_proven(
    writer: Connection, first: str, last: str, apart: int, by: str
) -> None:
    """Review 1 of #5233 at e0533bf1: the answer of the read that asked at 9 names both runs, one of them apart, and
    shows the failure. The end of that run then proves it, and the read that asked at 3 names neither and is written
    last; the pass 41 superseded the failed 39 there, and the head turned green."""
    repo = branch_too(writer)
    stored_check(writer, repo, ("CI", "Vendor", "success", 500), kind="check_suite")
    deliver(writer, 2, apart, None, TORN, at=1100, later=8)
    failed, passed = (
        graphql.Check("check_run", "build", "", "completed", conclusion, ident, None, None)
        for conclusion, ident in (("failure", 39), ("success", 41))
    )
    running = replace(passed if apart == 41 else failed, status="in_progress", conclusion=None)
    named = (failed, running) if apart == 41 else (running, replace(passed, workflow="CI"))
    read_head(writer, repo, first, named=named, now=FIXED_NOW + timedelta(seconds=9))
    asked = FIXED_NOW + timedelta(seconds=9)
    assert (marks(writer, apart), paired(writer, apart)) == ([(None, None)], [(asked,)])
    conclusion = "success" if apart == 41 else "failure"
    if by == "delivery":
        deliver(writer, 3, apart, conclusion, VENDOR, at=1300, later=11, suite=500 if apart == 41 else None)
    else:
        mirrored_end(writer, conclusion, VENDOR, ident=apart, written=FIXED_NOW + timedelta(seconds=11))
        writer.execute("UPDATE hub.gh_check_run SET suite_id = 500 WHERE id = 41")
    read_head(writer, repo, last, named=(), now=FIXED_NOW + timedelta(seconds=3))
    assert stored_ci(writer, last) == ("failure", {"failure": 1, "success": 1})
    assert paired(writer, apart) == [(asked,)]


@pytest.mark.parametrize(("first", "last"), [("pull", "branch"), ("branch", "pull"), ("branch", "branch")])
def test_a_pass_a_read_counted_beside_a_pair_hides_no_failure_of_it(writer: Connection, first: str, last: str) -> None:
    """Review 2 of #5233 at d2160b0e: the read that asked at 7 names the failed 39 and the passed 40, which stands
    apart, and counts the pass 41 of `Nightly` a delivery brought at 8. Only 39 and 40 are a pair, but it counted 39
    and 41 beside each other too. The read that asked at 1 names none and is written last; 41 superseded 39 there, and
    the head turned green."""
    repo = branch_too(writer)
    stored_check(writer, repo, ("Nightly", "Vendor", "success", 501), kind="check_suite")
    deliver(writer, 2, 40, "success", TORN, at=1100, later=4)
    passed = graphql.Check("check_run", "build", "CI", "completed", "success", 40, None, None)
    asked = FIXED_NOW + timedelta(seconds=7)
    deliver(writer, 3, 41, "success", VENDOR, at=1200, later=8, suite=501)
    for kind, named, now in ((first, (NAMELESS_39, passed), asked), (last, (), FIXED_NOW + timedelta(seconds=1))):
        read_head(writer, repo, kind, named=named, now=now)
        assert stored_ci(writer, kind) == ("failure", {"failure": 1, "success": 2})
    assert [(marks(writer, run), paired(writer, run)) for run in (40, 41)] == [
        ([(None, None)], [(asked,)]),
        ([(asked, None)], [(None,)]),
    ]


@pytest.mark.parametrize(("workflow", "by"), [("", "mirror"), ("", "delivery"), ("CI", "delivery")])
@pytest.mark.parametrize("again", [True, False], ids=["a later read names 41 alone", "no later read"])
@pytest.mark.parametrize("reads", [("pull", "branch"), ("branch", "pull"), ("branch", "branch")])
def test_a_re_run_named_apart_beside_an_unrelated_run_replaces_the_one_the_answer_left_out(
    writer: Connection, reads: tuple[str, str], workflow: str, again: bool, by: str
) -> None:
    """Review 1 of #5233 at 9c099acd: the answer of the read that asked at 9 names the re-run 41, apart, and 38 of
    `Nightly`; the failed 39 has no place beside 41 and counted only as long as that stood apart. Once the pass of 41
    was proven, 39 stood red beside it in the read that asked at 3 and is written last."""
    (first, last), repo = reads, branch_too(writer)
    suite = None if workflow else 500
    if suite:
        stored_check(writer, repo, ("CI", "Vendor", "success", 500), kind="check_suite")
    stored_check(writer, repo, (workflow, "build", "failure", 39))
    deliver(writer, 2, 41, None, TORN, at=1100, later=8)
    running = graphql.Check("check_run", "build", "", "in_progress", None, 41, None, None)
    other = nightly("completed", "success", 38)
    read_head(writer, repo, first, named=(other, running), now=FIXED_NOW + timedelta(seconds=9))
    assert stored_ci(writer, first) == ("failure", {"failure": 1, "pending": 1, "success": 1})
    if again:
        read_head(writer, repo, first, named=(running,), now=FIXED_NOW + timedelta(seconds=10))
    if by == "delivery":
        deliver(writer, 3, 41, "success", VENDOR, at=1300, later=11, suite=suite)
    else:
        mirrored_end(writer, "success", VENDOR, written=FIXED_NOW + timedelta(seconds=11))
        writer.execute("UPDATE hub.gh_check_run SET suite_id = %s", (suite,))
    read_head(writer, repo, last, named=(), now=FIXED_NOW + timedelta(seconds=3))
    assert stored_ci(writer, last)[0] == "success"  # type: ignore[index]


@pytest.mark.parametrize("conclusion", ["failure", None])
@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_run_that_a_newer_one_supersedes_hides_no_failure_the_answer_names(
    writer: Connection, kind: str, conclusion: str | None
) -> None:
    """An own comparison of #5233 with develop: after the read asked, 40 came without a known workflow and the pass 41
    of `Nightly`. 40 hid the failed 39 of `CI` and 41 hid 40, so the head was green; 40 belongs to one of the two, and
    `CI` has no pass either way."""
    repo = branch_too(writer)
    stored_check(writer, repo, ("Nightly", "Vendor", "success", 501), kind="check_suite")
    deliver(writer, 2, 40, conclusion, VENDOR, at=1100, later=6)
    deliver(writer, 3, 41, "success", VENDOR, at=1200, later=7, suite=501)
    read_head(writer, repo, kind, named=(FAILED_39,), now=FIXED_NOW + timedelta(seconds=5))
    assert stored_ci(writer, kind) == ("failure", {"failure": 1, "success": 1})


def test_a_run_that_loses_its_proof_loses_its_marks(writer: Connection) -> None:
    """An own comparison of #5233 with develop: a read knew 41 before its delivery stood it apart. The mark said of
    every older run of the name that it has a place beside 41, also once 41 was proven as its passed re-run."""
    repo = branch_too(writer)
    asked = FIXED_NOW + timedelta(seconds=3)
    running = graphql.Check("check_run", "build", "CI", "in_progress", None, 41, None, None)
    read_head(writer, repo, "pull", named=(running,), now=asked)
    assert marks(writer, 41) == [(asked, asked)]
    deliver(writer, 2, 41, None, TORN, at=1100, later=4)
    assert marks(writer, 41) == [(None, None)]


@pytest.mark.parametrize(("first", "last"), [("pull", "branch"), ("branch", "pull")])
def test_a_re_run_an_answer_named_apart_without_the_older_one_replaces_it(
    writer: Connection, first: str, last: str
) -> None:
    """The other side of Review 1 of #5233 at e0533bf1: the answer names the re-run 41 alone, which proves no place
    beside the failed 39, so its pass replaces that one in the read that is written last."""
    repo = branch_too(writer)
    stored_check(writer, repo, ("CI", "Vendor", "success", 500), kind="check_suite")
    deliver(writer, 2, 39, "failure", VENDOR, at=1050, later=1)
    deliver(writer, 3, 41, None, TORN, at=1100, later=8)
    running = graphql.Check("check_run", "build", "", "in_progress", None, 41, None, None)
    read_head(writer, repo, first, named=(running,), now=FIXED_NOW + timedelta(seconds=9))
    assert marks(writer, 41) == [(None, None)]
    mirrored_end(writer, "success", VENDOR, written=FIXED_NOW + timedelta(seconds=11))
    writer.execute("UPDATE hub.gh_check_run SET suite_id = 500 WHERE id = 41")
    read_head(writer, repo, last, named=(), now=FIXED_NOW + timedelta(seconds=3))
    assert stored_ci(writer, last) == ("success", {"success": 1})


@pytest.mark.parametrize(("first", "last"), [("pull", "branch"), ("branch", "pull")])
def test_a_run_proven_after_a_read_counted_it_apart_looks_new_until_the_next_read(
    writer: Connection, first: str, last: str
) -> None:
    """The limit the data model names: counted apart, 41 has no mark, so nothing says to the read that asked at 0 that
    it has a place beside the failed 39."""
    repo = branch_too(writer)
    deliver(writer, 2, 41, None, TORN, at=1100, later=1)
    read_head(writer, repo, first, named=(FAILED_39,), now=FIXED_NOW + timedelta(seconds=5))
    assert stored_ci(writer, first) == ("failure", {"failure": 1, "pending": 1})
    deliver(writer, 3, 41, "success", VENDOR, at=1200, later=7)
    read_head(writer, repo, last, named=(FAILED_39,))
    assert stored_ci(writer, last) == ("success", {"success": 1})
    read_head(writer, repo, last, named=(FAILED_39,), now=FIXED_NOW + timedelta(seconds=9))
    assert stored_ci(writer, last) == ("failure", {"failure": 1})


@pytest.mark.parametrize(("first", "last"), [("pull", "branch"), ("branch", "pull"), ("branch", "branch")])
def test_a_failure_that_came_into_the_mirror_after_a_read_asked_counts_in_it(
    writer: Connection, first: str, last: str
) -> None:
    """An own comparison of #5233 with develop: the read that asked at 2 took the failure of 41 from the mirror, which
    had got it at 8. The one that asked at 7 found the row as old as 2 and, as its answer leaves 41 out, was green."""
    repo = branch_too(writer)
    deliver(writer, 2, 41, None, TORN, at=1100, later=1)
    mirrored_end(writer, "failure", VENDOR, written=FIXED_NOW + timedelta(seconds=8))
    for kind, seconds in ((first, 2), (last, 7)):
        read_head(writer, repo, kind, named=(LINT,), now=FIXED_NOW + timedelta(seconds=seconds))
        assert stored_ci(writer, kind) == ("failure", {"failure": 1, "success": 1})


@pytest.mark.parametrize(("first", "last"), [("pull", "branch"), ("branch", "pull"), ("branch", "branch")])
def test_a_run_a_read_knew_and_did_not_count_hides_no_failure_it_counted(
    writer: Connection, first: str, last: str
) -> None:
    """An own comparison of #5233 with develop: the read that asked at 5 names the failed 39 of `Nightly` and 42 of
    `CI`, which supersedes the pass 41 without a workflow. The one that asked at 2 names 39 alone and is written last;
    41 came at 4 and hid the failure."""
    repo = branch_too(writer)
    failed = nightly("completed", "failure", 39)
    newer = graphql.Check("check_run", "build", "CI", "in_progress", None, 42, at(1250), None)
    deliver(writer, 2, 41, "success", VENDOR, at=1200, later=4)
    read_head(writer, repo, first, named=(failed, newer), now=FIXED_NOW + timedelta(seconds=5))
    assert stored_ci(writer, first) == ("failure", {"failure": 1, "pending": 1})
    read_head(writer, repo, last, named=(failed,), now=FIXED_NOW + timedelta(seconds=2))
    assert stored_ci(writer, last)[0] == "failure"  # type: ignore[index]


@pytest.mark.parametrize("kind", ["pull", "branch"])
@pytest.mark.parametrize("failed", [39, 40])
def test_two_runs_that_stood_apart_until_one_read_ended_them_count_beside_each_other(
    writer: Connection, kind: str, failed: int
) -> None:
    """An own comparison of #5233 with develop: the mirror proves 39 in `CI` and 40 in no known workflow, and nothing
    says that 40 is the re-run of 39; its pass hid the failure."""
    repo = branch_too(writer)
    stored_check(writer, repo, ("CI", "Vendor", "success", 500), kind="check_suite")
    for ident in (39, 40):
        deliver(writer, ident, ident, None, TORN, at=1100 + ident, later=1)
        mirrored_end(writer, "failure" if ident == failed else "success", VENDOR, ident=ident)
    writer.execute("UPDATE hub.gh_check_run SET suite_id = 500 WHERE id = 39")
    read_head(writer, repo, kind, named=(), now=FIXED_NOW + timedelta(seconds=5))
    assert stored_ci(writer, kind) == ("failure", {"failure": 1, "success": 1})


@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_re_run_that_began_after_the_read_asked_replaces_an_older_one_it_ended_too(
    writer: Connection, kind: str
) -> None:
    """An own comparison of #5233 with develop: the read asked at 2, both runs began apart at 3, and it takes both ends
    from the mirror. The passed 40 of `CI` is the newer one; the failed 39 stayed red beside it."""
    repo = branch_too(writer)
    stored_check(writer, repo, ("CI", "Vendor", "success", 500), kind="check_suite")
    for ident in (39, 40):
        deliver(writer, ident, ident, None, TORN, at=1100 + ident, later=3)
        mirrored_end(writer, "failure" if ident == 39 else "success", VENDOR, ident=ident)
    writer.execute("UPDATE hub.gh_check_run SET suite_id = 500 WHERE id = 40")
    read_head(writer, repo, kind, named=(), now=FIXED_NOW + timedelta(seconds=2))
    assert stored_ci(writer, kind) == ("success", {"success": 1})


@pytest.mark.parametrize(("first", "last"), [("pull", "branch"), ("branch", "pull")])
def test_a_re_run_an_earlier_read_counted_since_replaces_the_older_one(
    writer: Connection, first: str, last: str
) -> None:
    """An own comparison of #5233 with develop: a read that asked at 5 counted the failed 39, and the pass of its re-run
    41 came at 6. The one that asked at 1 counted 41, which says nothing of the read before; 39 stayed red in the one
    that asked at 2."""
    repo = branch_too(writer)
    read_head(writer, repo, "branch", named=(FAILED_39,), now=FIXED_NOW + timedelta(seconds=5))
    deliver(writer, 2, 41, "success", VENDOR, at=1200, later=6)
    read_head(writer, repo, first, named=(), now=FIXED_NOW + timedelta(seconds=1))
    read_head(writer, repo, last, named=(FAILED_39,), now=FIXED_NOW + timedelta(seconds=2))
    assert stored_ci(writer, last) == ("success", {"success": 1})


def marks(writer: Connection, ident: int) -> list[tuple[datetime | None, datetime | None]]:
    """The `counted_at` and `known_at` of the rows of the run `ident`."""
    return writer.execute("SELECT counted_at, known_at FROM hub.core_check WHERE github_id = %s", (ident,)).fetchall()


def paired(writer: Connection, ident: int) -> list[tuple[datetime | None]]:
    """The `paired_at` of the rows of the run `ident`."""
    return writer.execute("SELECT paired_at FROM hub.core_check WHERE github_id = %s", (ident,)).fetchall()


def test_a_run_keeps_its_newest_count_and_its_first_time_known_and_a_superseded_one_is_not_counted(
    writer: Connection,
) -> None:
    """Of a pull request an earlier read writes nothing after a later one, so the branch is read here."""
    repo = branch_too(writer)
    five = FIXED_NOW + timedelta(seconds=5)
    for seconds, known in ((5, five), (0, FIXED_NOW), (3, FIXED_NOW)):
        read_head(writer, repo, "branch", named=(FAILED_39,), now=FIXED_NOW + timedelta(seconds=seconds))
        assert marks(writer, 39) == [(five, known)]
    deliver(writer, 2, 41, "success", VENDOR, at=1200, later=8)
    read_head(writer, repo, "branch", named=(FAILED_39,), now=FIXED_NOW + timedelta(seconds=7))
    assert stored_ci(writer, "branch") == ("success", {"success": 1})
    assert marks(writer, 39) == [(five, FIXED_NOW)]


def test_a_run_the_mirror_proves_takes_no_mark_of_the_run_it_replaces(writer: Connection) -> None:
    """Run 41 stood apart when a read counted both, and takes the row of 39."""
    repo = branch_too(writer)
    passed = graphql.Check("check_run", "build", "", "completed", "success", 39, None, None)
    deliver(writer, 2, 41, None, TORN, at=1100, later=1)
    read_head(writer, repo, "pull", named=(passed,), now=FIXED_NOW + timedelta(seconds=3))
    asked = FIXED_NOW + timedelta(seconds=3)
    assert (marks(writer, 39), marks(writer, 41)) == ([(asked, asked)], [(None, None)])
    mirrored_end(writer, "success", VENDOR)
    sync.end_apart(writer, repo, HEAD, FIXED_NOW + timedelta(seconds=5), besides=())
    assert (marks(writer, 39), marks(writer, 41)) == ([], [(None, None)])


@pytest.mark.parametrize(("first", "last"), [("pull", "branch"), ("branch", "pull"), ("branch", "branch")])
def test_an_earlier_read_written_last_keeps_a_failure_a_later_one_counted(
    writer: Connection, first: str, last: str
) -> None:
    """Review 2 of #5233: the read that asked at 5 counted the failed 39 of `CI`, whose place 42 left as `lint` at 7.
    The one that asked at 3 finds nothing in the place of 39 and dropped it, since its row was older than that read."""
    repo = branch_too(writer)
    stored_check(writer, repo, ("CI", "build", "failure", 39))
    passed = nightly("completed", "success", 41)
    renamed = graphql.Check("check_run", "build", "CI", "completed", "success", 42, None, at(1300))
    deliver(writer, 2, 42, "success", VENDOR, at=1300, later=7, name="lint")
    read_head(writer, repo, first, named=(passed, renamed), now=FIXED_NOW + timedelta(seconds=5))
    assert stored_ci(writer, first) == ("failure", {"failure": 1, "success": 2})
    lint = replace(renamed, name="lint")
    read_head(writer, repo, last, named=(passed, lint), now=FIXED_NOW + timedelta(seconds=3))
    assert stored_ci(writer, last) == ("failure", {"failure": 1, "success": 2}) == sync.head_ci(writer, repo, HEAD)
    # a read that asks later and names none in that place drops it, as GitHub has it no more
    read_head(writer, repo, last, named=(passed, lint), now=FIXED_NOW + timedelta(seconds=9))
    assert stored_ci(writer, last) == ("success", {"success": 2})


@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_failure_stays_that_only_a_superseded_failure_hides(writer: Connection, kind: str) -> None:
    """Review 1 of #5233: 41 of `CI`, whose pass this read takes from the mirror, supersedes the failed 40 without a
    workflow, which superseded the failed 39 of `Nightly` GitHub names: no failure was left, and the CI was green."""
    repo = branch_too(writer)
    stored_check(writer, repo, ("CI", "Vendor", "success", 500), kind="check_suite")
    deliver(writer, 2, 41, None, TORN, at=1100, later=1)
    mirrored_end(writer, "success", VENDOR)
    writer.execute("UPDATE hub.gh_check_run SET suite_id = 500")
    deliver(writer, 3, 40, "failure", VENDOR, at=1050, later=3)
    failed = nightly("completed", "failure", 39)
    read_head(writer, repo, kind, named=(failed,), now=FIXED_NOW + timedelta(seconds=2))
    assert stored_ci(writer, kind) == ("failure", {"failure": 1, "success": 1})


@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_run_renamed_after_github_was_asked_is_no_pair_under_its_new_name(writer: Connection, kind: str) -> None:
    """Review 1 of #5233: the answer names 39 and 41 as `build`; a delivery called 41, which stands apart, `lint`."""
    repo = branch_too(writer)
    deliver(writer, 2, 41, None, TORN, at=1100, later=1)
    deliver(writer, 3, 41, "success", TORN, at=1200, later=6, name="lint")
    running = graphql.Check("check_run", "build", "CI", "in_progress", None, 41, at(1100), None)
    named = (nightly("completed", "failure", 39), running)
    read_head(writer, repo, kind, named=named, now=FIXED_NOW + timedelta(seconds=5))
    assert [item[3] for item in checks(writer) if item[6] == 41] == ["lint"]
    assert (marks(writer, 41), paired(writer, 41)) == ([(None, None)], [(None,)])


@pytest.mark.parametrize("app", [VENDOR, TORN], ids=["proven", "apart"])
@pytest.mark.parametrize("by", ["pull", "branch", "mirror"])
def test_a_run_with_another_name_loses_its_marks(writer: Connection, by: str, app: dict[str, Any]) -> None:
    """Review 2 of #5233: one answer named 39 and 41 as `lint`; then GitHub's answer, or the end in the mirror, called
    41 `build`, which kept what the first read had said of its place beside 39."""
    repo = branch_too(writer)
    deliver(writer, 2, 41, None, TORN if by == "mirror" else app, at=1100, name="lint")
    older = graphql.Check("check_run", "lint", "Nightly", "completed", "failure", 39, None, None)
    running = graphql.Check("check_run", "lint", "CI", "in_progress", None, 41, at(1100), None)
    first, then = (FIXED_NOW + timedelta(seconds=seconds) for seconds in (3, 5))
    kind = "pull" if by == "mirror" else by
    read_head(writer, repo, kind, named=(older, running), now=first)
    assert paired(writer, 41) == paired(writer, 39) == [(first,)]
    if by == "mirror":
        mirrored_end(writer, "success", app)
        sync.end_apart(writer, repo, HEAD, then, besides=())
        known = None
    else:
        read_head(writer, repo, kind, ended_at=at(1200), now=then)
        known = then if app is VENDOR else None
    assert [item[3] for item in checks(writer) if item[6] == 41] == ["build"]
    assert (marks(writer, 41), paired(writer, 41)) == ([(known, known)], [(None,)])


@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_read_marks_a_run_it_counts_although_its_answer_leaves_it_out(writer: Connection, kind: str) -> None:
    """Run 42, which stands apart, has the place of 41; of the two only 41 has a place of its own to mark."""
    repo = branch_too(writer)
    deliver(writer, 2, 41, None, VENDOR, at=1060, later=1)
    deliver(writer, 3, 42, None, TORN, at=1100, later=2)
    asked = FIXED_NOW + timedelta(seconds=5)
    read_head(writer, repo, kind, named=(), now=asked)
    assert (marks(writer, 41), marks(writer, 42)) == ([(asked, asked)], [(None, None)])


@pytest.mark.parametrize(
    ("older", "newer", "beside"),
    [
        # when each was counted and known. The newer one: no row; counted; known alone; neither; both only since then
        ((5, 5), None, True),
        ((5, 5), (5, None), True),
        ((5, 5), (None, 5), True),
        ((5, 5), (None, None), False),
        ((5, 5), (6, 6), False),
        ((5, 5), (4, None), False),  # an earlier read counted it, where a delivery had brought it since
        # the older one: no row; counted by none; by an earlier read alone
        (None, (5, 5), False),
        ((None, 1), (5, 1), False),
        ((2, 1), (1, 1), False),
        # when one answer paired them: both, since counted alone or not; at other times; before the read asked
        ((None, None, 5), (None, None, 5), True),
        ((6, 1, 5), (None, None, 5), True),
        ((None, None, 5), (None, None, 4), False),
        ((5, 5, None), (None, None, 5), False),
        ((None, None, 2), (None, None, 2), False),
    ],
)
def test_two_runs_stand_beside_each_other_where_a_read_knew_both(
    older: tuple[int | None, ...] | None, newer: tuple[int | None, ...] | None, beside: bool
) -> None:
    def stored(times: tuple[int | None, ...] | None) -> tuple[Any, ...] | None:
        if times is None:
            return None
        times = (*times, None)[:3]
        return (*[None] * 11, *(None if time is None else FIXED_NOW + timedelta(seconds=time) for time in times))

    assert pull_store._beside(stored(older), stored(newer), FIXED_NOW + timedelta(seconds=3)) is beside


@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_later_read_gives_no_time_to_a_failure_it_did_not_count(writer: Connection, kind: str) -> None:
    """The other side: the later read names 40 in the place of the failed 38, whose row it left alone. An earlier read
    that is written last does not count 38 either."""
    repo = branch_too(writer)
    stored_check(writer, repo, ("Nightly", "build", "failure", 38))
    deliver(writer, 2, 41, None, TORN, at=1100, later=1)
    mirrored_end(writer, "success", VENDOR)
    for later in (5, 0):
        read_head(writer, repo, kind, ident=40, now=FIXED_NOW + timedelta(seconds=later))
        assert stored_ci(writer, kind) == ("success", {"success": 2})


@pytest.mark.parametrize(("first", "last"), [("pull", "branch"), ("branch", "pull")])
def test_of_two_runs_without_a_workflow_an_earlier_read_shows_the_newer_until_the_next_read(
    writer: Connection, first: str, last: str
) -> None:
    """The limit `_write_checks` names: both have one key, so the failed 37 that the later read counted has no row."""
    repo = branch_too(writer)
    deliver(writer, 2, 41, None, TORN, at=1100, later=1)
    mirrored_end(writer, "success", VENDOR)
    failed = graphql.Check("check_run", "build", "", "completed", "failure", 37, None, None)
    passed = graphql.Check("check_run", "build", "", "completed", "success", 41, None, None)
    both = ("failure", {"failure": 1, "success": 1})
    read_head(writer, repo, first, named=(failed, passed), now=FIXED_NOW + timedelta(seconds=5))
    assert stored_ci(writer, first) == both
    read_head(writer, repo, last, named=(failed,))
    assert stored_ci(writer, last) == ("success", {"success": 1})
    read_head(writer, repo, last, named=(failed, passed), now=FIXED_NOW + timedelta(seconds=9))
    assert stored_ci(writer, last) == both


@pytest.mark.parametrize("other", ["success", "failure"])
@pytest.mark.parametrize("workflow", ["Nightly", ""])
@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_passed_rerun_supersedes_its_own_failure_beside_an_older_run_of_the_name(
    writer: Connection, kind: str, workflow: str, other: str
) -> None:
    """Review 1 of #4974: the re-run 41 passed after GitHub was asked, and the answer names the failed 39 of `CI` and 38
    of the name in another workflow or in none. 38 kept 41 from superseding 39 as well; only 38 itself counts."""
    repo = branch_too(writer)
    older = graphql.Check("check_run", "build", workflow, "completed", other, 38, None, None)
    failed = graphql.Check("check_run", "build", "CI", "completed", "failure", 39, None, None)
    if workflow:
        # a read that asked after the re-run is written first
        passed = graphql.Check("check_run", "build", "CI", "completed", "success", 41, None, None)
        first = "branch" if kind == "pull" else "pull"
        read_head(writer, repo, first, named=(older, passed), now=FIXED_NOW + timedelta(seconds=5))
    else:
        stored_check(writer, repo, ("CI", "Vendor", "success", 500), kind="check_suite")
        rerun = CheckRun(41, "build", HEAD, "completed", "success")
        hand(writer, "check_run", gh.check_run(double(), rerun, "completed", 1300, [12], suite_id=500), 2, 1)
    read_head(writer, repo, kind, named=(older, failed))
    both = ("success", {"success": 2}) if other == "success" else ("failure", {"failure": 1, "success": 1})
    assert stored_ci(writer, kind) == both


@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_late_start_of_a_failure_the_mirror_proves_counts_at_once(writer: Connection, kind: str) -> None:
    """The other side: no read waits for a run that failed."""
    repo = branch_too(writer)
    deliver(writer, 2, 41, None, TORN, at=1100, later=1)
    mirrored_end(writer, "failure", VENDOR)
    for _ in range(2):
        read_head(writer, repo, kind, ident=40)
        assert stored_ci(writer, kind) == ("failure", {"failure": 1})


@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_late_start_of_a_pass_that_github_names_supersedes_the_failure_before_it(
    writer: Connection, kind: str
) -> None:
    """Review 1 of #4974: GitHub's answer names run 41 of `CI` as passed, so its workflow is known and no read waits for
    it. It stayed apart for good, and the failed 40 of `CI` before it kept the head red."""
    repo = branch_too(writer)
    stored_check(writer, repo, ("CI", "build", "failure", 40))
    deliver(writer, 2, 41, None, TORN, at=1100, later=1)
    mirrored_end(writer, "success", VENDOR)
    for _ in range(2):
        read_head(writer, repo, kind, ended_at=at(1300))
        assert stored_ci(writer, kind) == ("success", {"success": 1}) == sync.head_ci(writer, repo, HEAD)
        assert [item[2:] for item in checks(writer)] == [("CI", "build", "completed", "success", 41)]
        # the next read asks GitHub after that delivery
        writer.execute("UPDATE hub.core_check SET read_at = %s", (FIXED_NOW,))


@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_later_pass_hides_no_failure_without_a_workflow_that_has_its_name_since(
    writer: Connection, kind: str
) -> None:
    """Review 1 of #4928: GitHub names the failed 40 as `lint` and without a workflow; then a delivery called it
    `build`, as run 41 of `CI` is called, which began apart and passed by the mirror."""
    repo = branch_too(writer)
    stored_check(writer, repo, ("CI", "Vendor", "success", 500), kind="check_suite")
    deliver(writer, 2, 40, "failure", VENDOR, at=1050, later=1)
    deliver(writer, 3, 41, None, TORN, at=1100, later=1)
    mirrored_end(writer, "success", VENDOR)
    writer.execute("UPDATE hub.gh_check_run SET suite_id = 500")
    failed = graphql.Check("check_run", "lint", "", "completed", "failure", 40, None, at(1040))
    for _ in range(2):
        read_head(writer, repo, kind, named=(failed,))
        assert stored_ci(writer, kind) == ("failure", {"failure": 1, "success": 1})


@pytest.mark.parametrize(("workflow", "ci"), [("CI", "success"), ("", "failure"), ("Nightly", "failure")])
@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_late_start_of_a_pass_the_mirror_proves_supersedes_only_its_own_workflow(
    writer: Connection, kind: str, workflow: str, ci: str
) -> None:
    """Review 1 of #4928: the suite of run 41 names its workflow, `CI`, so 41 is the newer run of a failed 40 of `CI`
    that GitHub still names, which took its row. A failed 40 of no known or another workflow counts."""
    repo = branch_too(writer)
    stored_check(writer, repo, ("CI", "Vendor", "success", 500), kind="check_suite")
    deliver(writer, 2, 41, None, TORN, at=1100, later=1)
    mirrored_end(writer, "success", VENDOR)
    writer.execute("UPDATE hub.gh_check_run SET suite_id = 500")
    failed = graphql.Check("check_run", "build", workflow, "completed", "failure", 40, None, None)
    for _ in range(2):
        read_head(writer, repo, kind, named=(failed,))
        assert stored_ci(writer, kind)[0] == ci  # type: ignore[index]
        assert ("CI", "build", "completed", "success", 41) in [item[2:] for item in checks(writer)]


@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_failure_counts_whose_place_a_skipped_run_left_after_github_was_asked(writer: Connection, kind: str) -> None:
    """Review 1 of #4865: run 41, which the answer skips, had the place of the failed 40; then a delivery called it
    `lint`, and the read counted 40 no more."""
    repo = branch_too(writer)
    stored_check(writer, repo, ("CI", "build", "failure", 40))
    deliver(writer, 2, 41, "success", TORN, at=1200)
    deliver(writer, 3, 41, "success", TORN, at=1300, later=1, name="lint")
    read_head(writer, repo, kind, named=())
    assert stored_ci(writer, kind) == ("failure", {"failure": 1, "success": 1})


@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_the_end_from_the_mirror_goes_over_a_second_row_that_had_ended(writer: Connection, kind: str) -> None:
    """Review 1 of #4865: an earlier version left run 41 a second row, which said success; the unfinished one went, and
    the failure with it."""
    repo = branch_too(writer)
    deliver(writer, 2, 41, None, TORN, at=1100, name="lint")
    stored_check(writer, repo, (derive.apart(41), "build", "success", 41))
    mirrored_end(writer, "failure", TORN)
    read_head(writer, repo, kind, ident=42)
    assert {(item[3], item[5], item[6]) for item in checks(writer)} == {
        ("build", "failure", 41),
        ("build", "success", 42),
    }
    assert stored_ci(writer, kind) == ("failure", {"failure": 1, "success": 1})


@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_of_two_displaced_runs_the_newer_counts(writer: Connection, kind: str) -> None:
    """The failed 38 had been superseded by 40 before run 41, which stands apart, took their place."""
    repo = branch_too(writer)
    stored_check(writer, repo, ("CI", "build", "failure", 38))
    stored_check(writer, repo, ("", "build", "success", 40))
    deliver(writer, 2, 41, "success", TORN, at=1200)
    read_head(writer, repo, kind)
    assert stored_ci(writer, kind) == ("success", {"success": 2})


@pytest.mark.parametrize("known", ["row", "mirror"])
@pytest.mark.parametrize("app", [VENDOR, TORN], ids=["proven", "apart"])
@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_second_copy_of_an_end_before_the_start_ends_no_reopened_run(
    writer: Connection, kind: str, app: dict[str, Any], known: str
) -> None:
    """Review 1 of #4628: the run began at 1400 and its end says 1300; GitHub opened it again. The row took the time of
    the start, so the same end once more completed it."""
    repo = branch_too(writer)
    began = at(1400).isoformat()
    if known == "row":
        deliver(writer, 2, 41, "success", app, at=1300, started=began)
    else:
        mirrored_end(writer, "success", app, written=FIXED_NOW - timedelta(seconds=9))
    for _ in range(2):
        read_head(writer, repo, kind, open_since=at(1400))
    assert deliver(writer, 3, 41, "success", app, at=1300, later=1, started=began) == []
    assert stored_ci(writer, kind) == ("pending", {"pending": 1})
    deliver(writer, 4, 41, "failure", app, at=1500, later=2, started=began)
    assert stored_ci(writer, kind) == ("failure", {"failure": 1})


@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_second_copy_of_an_end_ends_no_reopened_run_whose_row_held_no_start(writer: Connection, kind: str) -> None:
    """Review 2 of #4865: the row held the end at 1300 without a start, and GitHub's answer names the start, 1400."""
    repo = branch_too(writer)
    began = at(1400).isoformat()
    stored_check(writer, repo, ("CI", "build", "success", 41))
    writer.execute("UPDATE hub.core_check SET updated_at = %s WHERE github_id = 41", (at(1300),))
    for _ in range(2):
        read_head(writer, repo, kind, open_since=at(1400))
    assert deliver(writer, 2, 41, "success", VENDOR, at=1300, later=1, started=began) == []
    assert stored_ci(writer, kind) == ("pending", {"pending": 1})
    deliver(writer, 3, 41, "failure", VENDOR, at=1500, later=2, started=began)
    assert stored_ci(writer, kind) == ("failure", {"failure": 1})


@pytest.mark.parametrize("known", ["mirror", "display"])
@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_read_makes_no_check_of_a_run_that_is_a_display(writer: Connection, kind: str, known: str) -> None:
    """Review 1 of #4628: GitHub was asked before run 41 ended, and its end proved it a display of the hub; the read
    wrote it unfinished, and nothing ended that row. The older run whose place it has in GitHub's list counts."""
    repo = branch_too(writer)
    stored_check(writer, repo, ("CI", "build", "failure", 40))
    if known == "mirror":
        mirrored_end(writer, "success", {"id": 6080269, "slug": "dfx-agent"})
    else:
        writer.execute(
            "INSERT INTO hub.core_run_check (repo_id, run_id, org_id, head_sha, attempt, name, check_run_id)"
            " VALUES (%s, 1, %s, %s, 1, 'build', 41)",
            (repo, ORG, HEAD),
        )
    read_head(writer, repo, kind, open_since=at(1100))
    assert [item[6] for item in checks(writer)] == [40]
    assert stored_ci(writer, kind) == ("failure", {"failure": 1})


@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_late_read_stores_no_run_a_later_one_supersedes(writer: Connection, kind: str) -> None:
    """Review 1 of #4628: run 42 came after GitHub was asked and stands without its workflow; the read stored 41
    unfinished under `CI` beside it, and once 42 lost its proof the CI was pending for good."""
    repo = branch_too(writer)
    deliver(writer, 2, 42, "success", VENDOR, at=1200, later=1)
    read_head(writer, repo, kind, open_since=at(1100))
    assert [item[2:] for item in checks(writer)] == [("", "build", "completed", "success", 42)]
    assert stored_ci(writer, kind) == ("success", {"success": 1})
    deliver(writer, 3, 42, "success", TORN, at=1200, later=2)
    assert sync.head_ci(writer, repo, HEAD) == ("success", {"success": 1})


@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_the_mirror_ends_no_run_github_names_unfinished(writer: Connection, kind: str) -> None:
    """Review 1 of #4628: GitHub opened the run again, and the mirror's old end made the CI green."""
    repo = listed(writer)
    writer.execute("UPDATE hub.core_repo SET github_id = 7 WHERE id = %s", (repo,))
    opened(writer)
    writer.execute("UPDATE hub.core_branch SET head_sha = %s WHERE name = 'develop'", (HEAD,))
    deliver(writer, 2, 41, "success", TORN, at=1200)
    mirrored_end(writer, "success", TORN)
    for _ in range(2):
        read_head(writer, repo, kind, open_since=at(1100))
        assert [item[2:] for item in checks(writer)] == [(derive.apart(41), "build", "in_progress", None, 41)]
        assert stored_ci(writer, kind) == ("pending", {"pending": 1})


@pytest.mark.parametrize("mirror_first", [True, False])
@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_an_end_that_proves_the_app_takes_the_run_back(writer: Connection, kind: str, mirror_first: bool) -> None:
    """Review 1 of #4628: run 41 failed and a newer one of its App passed; a late start that contradicts itself, handed
    over before the mirror held the end, let the failure count for good."""
    repo = listed(writer)
    writer.execute("UPDATE hub.core_repo SET github_id = 7 WHERE id = %s", (repo,))
    opened(writer)
    writer.execute("UPDATE hub.core_branch SET head_sha = %s WHERE name = 'develop'", (HEAD,))
    deliver(writer, 2, 41, "failure", VENDOR, at=1300)
    deliver(writer, 3, 42, "success", VENDOR, at=1400)
    if mirror_first:
        mirrored_end(writer, "failure", VENDOR)
    deliver(writer, 4, 41, None, TORN, at=1200)
    if not mirror_first:
        assert row(writer)["ci"] == "pending"
        mirrored_end(writer, "failure", VENDOR)
    read_head(writer, repo, kind, ident=42)
    assert [item[2:] for item in checks(writer)] == [("CI", "build", "completed", "success", 42)]
    assert stored_ci(writer, kind) == ("success", {"success": 1}) == sync.head_ci(writer, repo, HEAD)


@pytest.mark.parametrize("alone", [False, True])
def test_a_proven_run_from_the_mirror_stands_where_a_proven_run_does(writer: Connection, alone: bool) -> None:
    """The newest run of its name takes the row of the older one, `alone` without GitHub's answer that names it."""
    repo = listed(writer)
    writer.execute("UPDATE hub.core_repo SET github_id = 7 WHERE id = %s", (repo,))
    opened(writer)
    deliver(writer, 2, 40, "failure", VENDOR, at=1100)
    deliver(writer, 3, 41, None, TORN, at=1200)
    mirrored_end(writer, "success", VENDOR)
    if alone:
        with writer.transaction():
            assert sync.end_apart(writer, repo, HEAD, FIXED_NOW, besides=())
        assert [item[2:] for item in checks(writer)] == [("", "build", "completed", "success", 41)]
        assert sync.head_ci(writer, repo, HEAD) == ("success", {"success": 1})
        return
    read_head(writer, repo, "pull")
    assert [item[2:] for item in checks(writer)] == [("CI", "build", "completed", "success", 41)]
    assert row(writer)["ci"] == "success"


@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_the_reader_hides_no_failure_behind_a_run_that_stands_apart(writer: Connection, kind: str) -> None:
    """Review 2 of #4628: GitHub's list names run 41 alone, so the read called the head green, although the failure of
    40 counts beside a run that does not prove its App."""
    repo = listed(writer)
    opened(writer)
    writer.execute("UPDATE hub.core_branch SET head_sha = %s WHERE name = 'develop'", (HEAD,))
    stored_check(writer, repo, ("CI", "build", "failure", 40))
    deliver(writer, 2, 41, "success", TORN, at=1200)
    read_head(writer, repo, kind)
    assert [item[6] for item in checks(writer)] == [40, 41]
    assert stored_ci(writer, kind) == ("failure", {"failure": 1, "success": 1}) == sync.head_ci(writer, repo, HEAD)


def test_a_run_that_proves_to_be_a_display_leaves_the_head(writer: Connection) -> None:
    """Review 2 of #4628: a display is no check, so its end wrote nothing and the row it had got before stayed pending
    for ever."""
    listed(writer)
    opened(writer)
    display = {"id": 6080269, "slug": "dfx-agent"}
    deliver(writer, 2, 40, "success", VENDOR, at=1100)
    deliver(writer, 3, 41, None, TORN, at=1200)
    assert row(writer)["ci"] == "pending"
    deliver(writer, 4, 41, None, display, at=1100)  # older than what the hub holds
    assert row(writer)["ci"] == "pending"
    assert deliver(writer, 5, 41, "success", display, at=1300, later=9) != []
    assert [item[6] for item in checks(writer)] == [40]
    assert (row(writer)["ci"], row(writer)["changed_at"]) == ("success", FIXED_NOW + timedelta(seconds=9))
    assert deliver(writer, 6, 41, "success", display, at=1300) == []


def test_a_run_that_proves_to_be_a_display_names_the_repository_of_its_branch(writer: Connection) -> None:
    repo = listed(writer)
    writer.execute("UPDATE hub.core_branch SET head_sha = %s WHERE name = 'develop'", (HEAD,))
    deliver(writer, 1, 40, "success", VENDOR, at=1100)
    deliver(writer, 2, 41, None, TORN, at=1200)
    payload = gh.check_run(double(), CheckRun(41, "build", HEAD, "completed", "success"), "completed", 1300, [12])
    payload["check_run"]["app"] = {"id": 6080269, "slug": "dfx-agent"}
    named: list[UUID] = []
    with writer.transaction():
        handoff.hand_off(writer, "check_run", payload, 3, FIXED_NOW, branches=named)
    assert named == [repo]


@pytest.mark.parametrize("known", ["mirror", "display", "light"])
def test_a_start_that_comes_after_the_display_leaves_no_row(writer: Connection, known: str) -> None:
    """Review 2 of #4628: the row of the run was gone, so a late start that contradicts itself stood pending for ever.
    The mirror holds the end, or the hub knows the run as the display it posted."""
    repo = listed(writer)
    writer.execute("UPDATE hub.core_repo SET github_id = 7 WHERE id = %s", (repo,))
    opened(writer)
    if known == "mirror":
        writer.execute(
            "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, app_id, app_slug, status, conclusion,"
            " fact_digest, seq, as_of, written_at, source, owner) VALUES (41, 7, %s, 'build', 6080269, 'dfx-agent',"
            " 'completed', 'success', sha256('f'), 1, %s, now(), 'delivery', 'invented-org')",
            (HEAD, at(1300)),
        )
    elif known == "display":
        writer.execute(
            "INSERT INTO hub.core_run_check (repo_id, run_id, org_id, head_sha, attempt, name, check_run_id)"
            " VALUES (%s, 1, %s, %s, 1, 'build', 41)",
            (repo, ORG, HEAD),
        )
    else:
        writer.execute(
            "INSERT INTO hub.core_head_light (repo_id, head_sha, org_id, number, workflows, check_run_id)"
            " VALUES (%s, %s, %s, 12, ARRAY['CI'], 41)",
            (repo, HEAD, ORG),
        )
    assert deliver(writer, 2, 41, None, TORN, at=1200) == []
    assert checks(writer) == []
    deliver(writer, 3, 42, None, TORN, at=1200)
    assert [item[6] for item in checks(writer)] == [42]


@pytest.mark.parametrize("kind", ["pull", "branch"])
def test_a_delivery_and_the_reader_never_wait_for_each_other(
    writer: Connection, migrated_db: HubDatabase, kind: str
) -> None:
    """Review 1 of #4628: the delivery held the check's row and wanted the pull request's, the reader the other way
    round, and PostgreSQL ended one of them. Both take the lock of the head first, so the reader waits with no row."""
    repo = listed(writer)
    opened(writer)
    writer.execute("UPDATE hub.core_branch SET head_sha = %s WHERE name = 'develop'", (HEAD,))
    deliver(writer, 2, 41, None, VENDOR, at=1100)
    [handed] = handoff.listed_repos(writer, "invented-org/core")
    failed: list[BaseException] = []

    def read() -> None:
        try:
            with migrated_db.connect(migrated_db.writer_role, autocommit=True) as other:
                read_head(other, repo, kind)
        except psycopg.Error as error:
            failed.append(error)

    reader = threading.Thread(target=read)
    ended = handoff.Check("check_run", HEAD, "build", "completed", "failure", 41, at(1100), at(1200), at(1200))
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as watch:
        with writer.transaction():
            assert handoff.write_check(writer, handed, ended, FIXED_NOW)
            reader.start()
            waits = "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'"
            deadline = time.monotonic() + 20
            while watch.execute(waits).fetchall() == [(0,)] and time.monotonic() < deadline:
                time.sleep(0.005)
            handoff.recompute_head(writer, handed, HEAD, 3, FIXED_NOW)
        reader.join(20)
    assert (failed, reader.is_alive()) == ([], False)
    assert [item[2:] for item in checks(writer)] == [("CI", "build", "completed", "success", 41)]


def kept_facts(writer: Connection, repo: UUID, number: int, heavy: list[str] | None, head: str = HEAD) -> None:
    """The kept facts of `head` with the heavy checks the base's definition names, None for a build that read none."""
    writer.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, %s, %s, %s, 'develop', %s, true, %s, %s) ON CONFLICT (repo_id, number)"
        " DO UPDATE SET head_sha = EXCLUDED.head_sha, facts = EXCLUDED.facts",
        (repo, number, ORG, head, Jsonb({} if heavy is None else {leftovers.KEY: heavy}), FIXED_NOW, FIXED_NOW),
    )


def test_what_a_heavy_check_left_does_not_count_in_the_ci(writer: Connection) -> None:
    """ADR-4552: a red status of a heavy check of the base's definition is no check of the head. It counts while the
    hub does not know that it is one: without facts of exactly this head, or without the definition."""
    repo = listed(writer)
    opened(writer)
    stored_check(writer, repo, ("CI", "lint", "success", 1))
    stored_check(writer, repo, ("", "agent/coverage", "error", 2), "status")
    red = ("failure", {"success": 1, "error": 1})
    assert sync.head_ci(writer, repo, HEAD) == red
    kept_facts(writer, repo, 12, ["agent/coverage"], NEW_HEAD)
    assert sync.head_ci(writer, repo, HEAD) == red
    kept_facts(writer, repo, 12, None)
    assert sync.head_ci(writer, repo, HEAD) == red
    kept_facts(writer, repo, 12, ["agent/coverage"])
    assert sync.head_ci(writer, repo, HEAD) == ("success", {"success": 1})
    # another open pull request of the same head has no facts yet: its CI is written with the same state
    opened(writer, 13, seq=2)
    assert sync.head_ci(writer, repo, HEAD) == red
    kept_facts(writer, repo, 13, ["agent/coverage", "agent/test"])
    assert sync.head_ci(writer, repo, HEAD) == ("success", {"success": 1})


@pytest.mark.parametrize("name", ["agent/format", "agent/ci", "agent/unknown", "heavy test rows"])
def test_every_other_red_status_still_counts_in_the_ci(writer: Connection, name: str) -> None:
    repo = listed(writer)
    opened(writer)
    kept_facts(writer, repo, 12, ["agent/coverage"])
    stored_check(writer, repo, ("", "agent/coverage", "failure", 1), "status")
    stored_check(writer, repo, ("", name, "failure", 2), "status")
    assert sync.head_ci(writer, repo, HEAD) == ("failure", {"failure": 1})


def test_a_check_run_of_a_heavy_check_s_name_still_counts(writer: Connection) -> None:
    """The CI controller may report check runs as well (ADR-4550), so a run of that name is its leftover or another
    App's check; the stored checks do not say which App posted it, so it counts."""
    repo = listed(writer)
    opened(writer)
    kept_facts(writer, repo, 12, ["agent/coverage"])
    stored_check(writer, repo, ("CI", "agent/coverage", "failure", 1))
    assert sync.head_ci(writer, repo, HEAD) == ("failure", {"failure": 1})


@pytest.mark.parametrize("event", ["check", "push"])
def test_a_listed_branch_at_the_head_of_a_pull_request_counts_what_the_reader_counts(
    writer: Connection, event: str
) -> None:
    """Review 2 of #4599: a branch has no base that names a heavy check, so its CI counts every status, from a webhook
    as from the reader's reconciliation; the pull request of the same commit leaves the leftover out. Red before: the
    webhooks wrote the CI of the pull request to the branch, and the next reconciliation wrote the other one."""
    repo = listed(writer)
    opened(writer)
    kept_facts(writer, repo, 12, ["agent/coverage"])
    stored_check(writer, repo, ("", "agent/coverage", "error", 2), "status")
    before = HEAD if event == "check" else DEVELOP
    writer.execute("UPDATE hub.core_branch SET head_sha = %s, ci = 'none' WHERE name = 'develop'", (before,))
    if event == "check":
        green = CheckRun(1, "test", HEAD, "completed", "success")
        hand(writer, "check_run", gh.check_run(double(), green, "completed", 1100), 2)
        assert (row(writer)["ci"], row(writer)["ci_counts"]) == ("success", {"success": 1})
    else:
        hand(writer, "push", gh.push(double(), "refs/heads/develop", DEVELOP, HEAD, 1100), 2)

    def branch() -> tuple[Any, ...] | None:
        return writer.execute("SELECT head_sha, ci, ci_counts FROM hub.core_branch WHERE name = 'develop'").fetchone()

    told = branch()
    assert told == (HEAD, "failure", {"error": 1, **({"success": 1} if event == "check" else {})})
    found = writer.execute(
        "SELECT kind, name, workflow, status, conclusion, github_id FROM hub.core_check WHERE head_sha = %s", (HEAD,)
    ).fetchall()
    checks = tuple(
        Check(kind, name, workflow, status, conclusion, github_id, None, None)
        for kind, name, workflow, status, conclusion, github_id in found
    )
    read = Branch("develop", HEAD, None, checks)
    [of_reader] = [one for one in pull_store.listed(writer) if one.id == repo]
    with writer.transaction():
        pull_store.write_branch(writer, of_reader, read, FIXED_NOW)
    assert branch() == told


def test_a_read_from_the_rows_leaves_out_what_a_heavy_check_left(writer: Connection) -> None:
    """Beside a run that stands apart and that GitHub leaves out the reader counts the statuses of its answer, for a
    pull request without the leftovers and for a branch with them."""
    repo = listed(writer)
    opened(writer)
    writer.execute("UPDATE hub.core_branch SET head_sha = %s WHERE name = 'develop'", (HEAD,))
    kept_facts(writer, repo, 12, ["agent/coverage"])
    left = graphql.Check("status", "agent/coverage", "", "completed", "error", 2, None, None)
    deliver(writer, 2, 40, "success", TORN, at=1200)
    read_head(writer, repo, "pull", also=(left,))
    assert stored_ci(writer, "pull") == ("success", {"success": 2})
    read_head(writer, repo, "branch", also=(left,))
    assert stored_ci(writer, "branch") == ("failure", {"error": 1, "success": 2})


def test_a_check_that_leaves_the_rollup_reads_and_locks_no_pull_request(
    writer: Connection, migrated_db: HubDatabase
) -> None:
    """V50 of the hub call inventory (ADR-1191): the checks of one CI run arrive at once and mostly leave the rollup as
    it is; such a check computes the rollup again but reads and locks none of the pull requests of its head, so the
    deliveries behind it under the delivery lock wait for no read of every pull request of that head."""
    repo = listed(writer)
    opened(writer, 12, seq=1)
    opened(writer, 13, seq=2)
    green = CheckRun(1, "test", HEAD, "completed", "success")
    assert hand(writer, "check_run", gh.check_run(double(), green, "completed", 1100), 3) == [
        Read(Key.pull(repo, 12), "check", throttled=True),
        Read(Key.pull(repo, 13), "check", throttled=True),
    ]
    assert [row(writer, number, "ci")["ci"] for number in (12, 13)] == ["success", "success"]
    written = writer.execute("SELECT count(*) FROM hub.core_pull_change").fetchone()
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as other, writer.transaction():
        again = handoff.hand_off(
            writer, "check_run", gh.check_run(double(), green, "completed", 1200), 4, FIXED_NOW + timedelta(seconds=9)
        )
        assert again == []
        assert checks(writer) == [(HEAD, "check_run", "", "test", "completed", "success", 1)]
        # no pull request row of the head is locked by the hand-off still open in `writer`
        free = other.execute(
            "SELECT number FROM hub.core_pull WHERE repo_id = %s ORDER BY number FOR UPDATE NOWAIT", (repo,)
        ).fetchall()
        assert [item[0] for item in free] == [12, 13]
    assert writer.execute("SELECT count(*) FROM hub.core_pull_change").fetchone() == written


def test_a_rerun_of_a_run_the_reader_named_a_workflow_for_turns_the_ci_green(writer: Connection) -> None:
    listed(writer)
    opened(writer)
    failed = CheckRun(1, "test", HEAD, "completed", "failure")
    hand(writer, "check_run", gh.check_run(double(), failed, "completed", 1100), 2)
    writer.execute("UPDATE hub.core_check SET workflow = 'CI'")  # the reader's read
    assert row(writer)["class"] == "red"
    rerun = CheckRun(9, "test", HEAD, "completed", "success")
    hand(writer, "check_run", gh.check_run(double(), rerun, "completed", 1300), 3)
    # the payload names no suite the hub holds: a second row, but only the newest run counts
    assert [item[2:] for item in checks(writer)] == [
        ("CI", "test", "completed", "failure", 1),
        ("", "test", "completed", "success", 9),
    ]
    assert (row(writer)["ci"], row(writer)["ci_counts"], row(writer)["class"]) == ("success", {"success": 1}, "waiting")


def test_a_rerun_takes_the_row_of_its_check_suite_s_workflow(writer: Connection) -> None:
    repo = listed(writer)
    opened(writer)
    stored_check(writer, repo, ("CI", "GitHub Actions", "failure", 77), kind="check_suite")
    stored_check(writer, repo, ("CI", "test", "failure", 1))
    rerun = CheckRun(9, "test", HEAD, "completed", "success")
    hand(writer, "check_run", gh.check_run(double(), rerun, "completed", 1300, [12], suite_id=77), 2)
    assert [item[1:] for item in checks(writer) if item[1] == "check_run"] == [
        ("check_run", "CI", "test", "completed", "success", 9)
    ]
    assert (row(writer)["ci"], row(writer)["ci_counts"]) == ("success", {"success": 1})
    # a suite the hub does not hold, or none: the run is stored with workflow ''
    other = CheckRun(10, "lint", HEAD, "completed", "success")
    hand(writer, "check_run", gh.check_run(double(), other, "completed", 1400, [12], suite_id=78), 3)
    assert ("check_run", "", "lint", "completed", "success", 10) in [item[1:] for item in checks(writer)]


def test_commit_statuses_count_by_their_context(writer: Connection) -> None:
    repo = listed(writer)
    opened(writer)
    pending = CommitStatus(1, HEAD, "agent/migrations", "pending")
    assert hand(writer, "status", gh.status(double(), pending, 1100), 2) == [
        Read(Key.pull(repo, 12), "check", throttled=True)
    ]
    failed = CommitStatus(2, HEAD, "agent/migrations", "error")
    hand(writer, "status", gh.status(double(), failed, 1200), 3)
    assert checks(writer) == [(HEAD, "status", "", "agent/migrations", "completed", "error", 2)]
    assert (row(writer)["ci"], row(writer)["class"]) == ("failure", "red")
    nameless = gh.status(double(), CommitStatus(3, HEAD, "x", "success"), 1300)
    nameless.pop("context")
    assert hand(writer, "status", nameless, 4) == []


def test_check_suites_are_kept_beside_the_rollup_and_a_completed_one_reads_its_pull_requests(
    writer: Connection,
) -> None:
    repo = listed(writer)
    opened(writer)
    opened(writer, 13, seq=2)
    hand(writer, "pull_request", gh.pull_request(double(), pull(13, state="closed", closed=1), "closed", 1001), 3)
    requested = gh.check_suite(double(), HEAD, "requested", 1100)
    assert hand(writer, "check_suite", requested, 4) == []
    completed = gh.check_suite(double(), HEAD, "completed", 1200, conclusion="success")
    assert hand(writer, "check_suite", completed, 5) == [Read(Key.pull(repo, 12), "check")]
    assert checks(writer) == [(HEAD, "check_suite", "", "GitHub Actions", "completed", "success", 1)]
    assert row(writer)["ci"] == "none"  # a suite is no check of the rollup
    # a suite without an app name is not kept, but its completion still reads the pull requests
    anonymous = gh.check_suite(double(), HEAD, "completed", 1300, conclusion="success", suite_id=2)
    anonymous["check_suite"]["app"] = {"slug": "only-slug"}
    hand(writer, "check_suite", anonymous, 6)
    assert [item[3] for item in checks(writer)] == ["GitHub Actions", "only-slug"]
    anonymous["check_suite"]["app"] = {}
    assert hand(writer, "check_suite", anonymous, 7) == [Read(Key.pull(repo, 12), "check")]
    anonymous["check_suite"]["head_sha"] = "nope"
    assert hand(writer, "check_suite", anonymous, 8) == []


def test_a_check_run_of_the_hub_that_only_shows_a_run_writes_nothing_and_reads_nothing(writer: Connection) -> None:
    """ADR-3794: the hub makes two of them for each dispatched run, and neither costs a read of the pull request; the
    App's verdict beside them counts as before."""
    repo = listed(writer)
    opened(writer)
    app = {"id": 6080269, "slug": "dfx-agent", "name": "DFX Agent"}
    seq = 1
    for name in ("test", "agent/light-checks"):
        for state, conclusion in (("in_progress", None), ("completed", "failure")):
            seq += 1
            payload = gh.check_run(double(), CheckRun(seq, name, HEAD, state, conclusion), "created", 1100 + seq, [12])
            payload["check_run"]["app"] = app
            assert hand(writer, "check_run", payload, seq) == []
    suite = gh.check_suite(double(), HEAD, "completed", 1200, conclusion="failure")
    suite["check_suite"]["app"] = app
    assert hand(writer, "check_suite", suite, 10) == []
    assert checks(writer) == []
    assert row(writer)["ci"] == "none"
    verdict = gh.check_run(double(), CheckRun(20, "agent/approval", HEAD, "completed", "failure"), "completed", 1300)
    verdict["check_run"]["app"] = app
    assert hand(writer, "check_run", verdict, 11) == [Read(Key.pull(repo, 12), "check", throttled=True)]
    assert row(writer)["ci"] == "failure"
    # neither is one of the hub where a part of it names another App
    suite["check_suite"]["app"] = {**app, "slug": "other-ci"}
    assert hand(writer, "check_suite", suite, 12) == [Read(Key.pull(repo, 12), "check")]
    build = gh.check_run(double(), CheckRun(21, "build", HEAD, "completed", "failure"), "completed", 1400, [12])
    build["check_run"]["app"] = app
    build["check_run"]["check_suite"] = {"id": 5, "app": {"slug": "other-ci"}}
    hand(writer, "check_run", build, 13)
    assert "build" in [item[3] for item in checks(writer)]


def test_the_suites_of_one_app_on_one_head_share_one_row_and_leave_the_rollup(writer: Connection) -> None:
    """The documented gap of ADR-1137: a suite is named by its app, so one workflow's suite overwrites another's."""
    listed(writer)
    opened(writer)
    passed = CheckRun(1, "test", HEAD, "completed", "success")
    hand(writer, "check_run", gh.check_run(double(), passed, "completed", 1001), 2)
    rollup = (row(writer)["ci"], row(writer)["ci_counts"])
    assert rollup == ("success", {"success": 1})
    first = gh.check_suite(double(), HEAD, "completed", 1100, conclusion="failure", suite_id=10)
    second = gh.check_suite(double(), HEAD, "completed", 1200, conclusion="success", suite_id=11)
    hand(writer, "check_suite", first, 3)
    hand(writer, "check_suite", second, 4)
    suites = [item for item in checks(writer) if item[1] == "check_suite"]
    # one row: the newest suite's state and ID
    assert suites == [(HEAD, "check_suite", "", "GitHub Actions", "completed", "success", 11)]
    # an older suite of the same app does not overwrite the newer one
    older = gh.check_suite(double(), HEAD, "completed", 1150, conclusion="failure", suite_id=12)
    hand(writer, "check_suite", older, 5)
    assert [item for item in checks(writer) if item[1] == "check_suite"] == suites
    # suites do not count in the CI rollup of the head
    assert (row(writer)["ci"], row(writer)["ci_counts"]) == rollup


@pytest.mark.parametrize(
    "spoil",
    [
        lambda c: c.update(head_sha=None),
        lambda c: c.update(status="Queued"),
        lambda c: c.update(status=None),
        lambda c: c.update(id=0),
        lambda c: c.update(name=""),
    ],
)
def test_a_check_run_without_a_field_it_needs_is_not_kept(writer: Connection, spoil: Any) -> None:
    listed(writer)
    opened(writer)
    payload = gh.check_run(double(), CheckRun(1, "test", HEAD, "completed", "success"), "completed", 1100, [12])
    spoil(payload["check_run"])
    assert hand(writer, "check_run", payload, 2) == []
    assert checks(writer) == []


def test_a_check_of_a_listed_branch_head_sets_the_branch_ci(writer: Connection) -> None:
    listed(writer)
    hand(writer, "push", gh.push(double(), "refs/heads/develop", "0" * 40, DEVELOP, 1000))
    hand(
        writer,
        "check_run",
        gh.check_run(double(), CheckRun(1, "test", DEVELOP, "completed", "failure"), "completed", 1100),
        2,
    )
    branch = writer.execute("SELECT head_sha, ci, ci_counts FROM hub.core_branch WHERE name = 'develop'").fetchone()
    assert branch == (DEVELOP, "failure", {"failure": 1})


# --- push ---------------------------------------------------------------------------------------------------------


def test_a_push_to_a_listed_branch_marks_the_merge_state_of_its_pull_requests_not_current(writer: Connection) -> None:
    repo = listed(writer)
    opened(writer)
    opened(writer, 13, seq=2)
    release = double()
    release.refs["refs/heads/staging"] = FAR
    hand(writer, "pull_request", gh.pull_request(release, pull(14, head="develop", base="staging"), "opened", 1000), 3)
    writer.execute(
        "UPDATE hub.core_pull SET mergeable = 'clean', mergeable_current = true, ci = 'success',"
        " review1_result = 'no_defect', review1_head_sha = head_sha, review2_result = 'no_defect',"
        " review2_head_sha = head_sha, merge_ready = true, class = 'merge_ready' WHERE number = 12"
    )
    payload = gh.push(double(), "refs/heads/develop", DEVELOP, DEVELOP_NEXT, 1100)
    assert hand(writer, "push", payload, 4) == [
        Read(Key.branch_of(repo, "develop"), "push"),
        Read(Key.pull(repo, 12), "base_moved"),
        Read(Key.pull(repo, 13), "base_moved"),
        Read(Key.pull(repo, 14), "push"),
    ]
    found = row(writer)
    # the push reads no field of the pull request: the row keeps the `seq` of the payload that did
    assert (found["mergeable_current"], found["merge_ready"], found["class"], found["delivery_seq"]) == (
        False,
        False,
        "waiting",
        1,
    )
    assert changes(writer)[-1] == ("class", "merge_ready", "waiting", "delivery", 4)
    assert row(writer, 13)["delivery_seq"] == 2  # its merge state was not current: nothing to write
    branch = writer.execute(
        "SELECT head_sha, ci, read_at, lists_sha FROM hub.core_branch WHERE name = 'develop'"
    ).fetchone()
    assert branch == (DEVELOP_NEXT, "none", FIXED_NOW, None)  # the push names no list of the new head


READY = (
    "UPDATE hub.core_pull SET mergeable = 'clean', mergeable_current = true, ci = 'success',"
    " review1_result = 'no_defect', review1_head_sha = head_sha, review1_on_head = true, review2_result = 'no_defect',"
    " review2_head_sha = head_sha, review2_on_head = true, merge_ready = true, class = 'merge_ready'"
    " WHERE number = ANY(%s)"
)


class Counting:
    """A connection that counts the statements it runs."""

    def __init__(self, connection: Connection) -> None:
        self.connection, self.count = connection, 0

    def execute(self, *args: Any) -> Any:
        self.count += 1
        return self.connection.execute(*args)


@pytest.mark.parametrize("platform", [True, False], ids=["the platform runs the light checks", "GitHub runs them"])
@pytest.mark.parametrize("base", ["develop", "release/next"], ids=["a listed base", "an unlisted base"])
def test_a_push_writes_the_pull_requests_into_its_base_in_the_same_few_statements_however_many(
    writer: Connection, monkeypatch: pytest.MonkeyPatch, base: str, *, platform: bool
) -> None:
    """The push holds the rows of these pull requests until its end, and a device's report or the close of a task waits
    for them in a request (`agent_hub.pulls.locks`). Each of them is still judged by itself: one that was ready loses
    its class, a draft keeps its own, one whose merge state was not current only grows old."""
    monkeypatch.setattr(light, "platform_runs", lambda repo: platform)
    listed(writer)
    for seq, number in enumerate(range(12, 20), start=1):
        opened(writer, number, seq=seq, base=base, draft=number == 18)

    def push(seq: int, ready: list[int]) -> int:
        writer.execute("UPDATE hub.core_pull SET mergeable_current = false")
        writer.execute(READY, (ready,))
        writer.execute("UPDATE hub.core_pull SET merge_ready = false, class = 'draft' WHERE number = 18")
        payload = gh.push(double(), f"refs/heads/{base}", DEVELOP, DEVELOP_NEXT, 1000 + seq)
        with writer.transaction():
            counting = Counting(writer)
            reads = handoff.hand_off(counting, "push", payload, seq, FIXED_NOW + timedelta(seconds=seq))
        assert [read.key.number for read in reads if read.reason == "base_moved"] == list(range(12, 20))
        return counting.count

    one = push(100, [12])
    assert push(200, [12, 13, 14, 15, 16, 18]) == one
    for number in (12, 13, 14, 15, 16):
        found = row(writer, number)
        assert (found["mergeable_current"], found["merge_ready"], found["class"]) == (False, False, "waiting")
        assert (found["review1_on_head"], found["review2_on_head"], found["counted"]) == (True, True, base == "develop")
        assert changes(writer, number)[-1] == ("class", "merge_ready", "waiting", "delivery", 200)
    assert row(writer, 18, "mergeable_current, class") == {"mergeable_current": False, "class": "draft"}
    assert all(item[4] != 200 for number in (17, 18, 19) for item in changes(writer, number))
    pushed = FIXED_NOW + timedelta(seconds=200)
    outdated = pushed + timedelta(microseconds=1)
    assert row(writer, 12)["changed_at"] == (outdated if platform else pushed)
    # not current before: what the push does to it is the outdating alone, if any
    later = row(writer, 19)["changed_at"]
    assert later == outdated if platform else later < pushed


UPDATED = "SELECT pg_catalog.pg_stat_get_xact_tuples_updated('hub.core_pull'::regclass)"
"""How many rows of pull requests the session wrote that the statistics do not hold yet, a row written twice counted
twice: what a transaction wrote is the difference between two counts inside it."""


def updated(writer: Connection) -> int:
    found = writer.execute(UPDATED).fetchone()
    assert found is not None
    return int(found[0])


@pytest.mark.parametrize("platform", [True, False], ids=["the platform runs the light checks", "GitHub runs them"])
def test_a_push_writes_each_pull_request_into_its_base_once(
    writer: Connection, monkeypatch: pytest.MonkeyPatch, *, platform: bool
) -> None:
    """Each write of a row runs the triggers of the table and keeps its history, while a device's report or the close of
    a task waits for it. Red before: the merge state and the time of the change were two writes of every row."""
    monkeypatch.setattr(light, "platform_runs", lambda repo: platform)
    listed(writer)
    for seq, number in enumerate(range(12, 17), start=1):
        opened(writer, number, seq=seq)
    writer.execute(READY, ([12, 13, 14],))
    payload = gh.push(double(), "refs/heads/develop", DEVELOP, DEVELOP_NEXT, 1100)
    pushed = FIXED_NOW + timedelta(seconds=60)
    with writer.transaction():
        before = updated(writer)
        handoff.hand_off(writer, "push", payload, 9, pushed)
        assert updated(writer) - before == (5 if platform else 3)
    moved = pushed + timedelta(microseconds=1) if platform else pushed
    assert [row(writer, number)["changed_at"] for number in (12, 13, 14)] == [moved] * 3
    assert [row(writer, number)["changed_at"] for number in (15, 16)] == [moved if platform else FIXED_NOW] * 2


def test_a_later_time_of_its_own_stays_beside_another_change_and_an_earlier_one_does_not(writer: Connection) -> None:
    """The trigger `hub.core_pull_changed()`. Red before hub migration `20270101031900_core_pull_own_change`: a change
    of another column put `read_at` in place of the time the writer named."""
    listed(writer)
    opened(writer)
    change = "UPDATE hub.core_pull SET mergeable_current = %s, changed_at = %s WHERE number = 12"
    later = FIXED_NOW + timedelta(seconds=60)
    writer.execute(change, (True, later))
    assert row(writer, columns="mergeable_current, changed_at") == {"mergeable_current": True, "changed_at": later}
    writer.execute(change, (False, FIXED_NOW - timedelta(seconds=60)))
    assert row(writer, columns="mergeable_current, changed_at") == {"mergeable_current": False, "changed_at": later}
    # a writer that names no time: the change is as new as its read
    read = later + timedelta(seconds=60)
    writer.execute("UPDATE hub.core_pull SET title = 'Another title', read_at = %s WHERE number = 12", (read,))
    assert row(writer)["changed_at"] == read


def test_a_stored_hold_alone_moves_no_time_and_stays_after_a_later_read(writer: Connection) -> None:
    """`hub.core_pull_changed()` keeps the four derived columns of hub migration `20261231145500_core_pull_merge_state`
    out of its comparison. Red while `20270101031900_core_pull_own_change`, which runs later, replaced the function
    without them: the hold moved `changed_at` to the later `read_at`, and `core_pull_merge_state` then took the hold
    back."""
    listed(writer)
    opened(writer)
    read = FIXED_NOW + timedelta(seconds=60)
    writer.execute("UPDATE hub.core_pull SET read_at = %s WHERE number = 12", (read,))
    assert row(writer, columns="read_at, changed_at") == {"read_at": read, "changed_at": FIXED_NOW}
    hold = {"kind": "same_policy", "found": {"code": "policy_changed", "values": {}}}
    writer.execute("UPDATE hub.core_pull SET decision_hold = %s WHERE number = 12", (Jsonb(hold),))
    assert row(writer, columns="decision_hold, changed_at") == {"decision_hold": hold, "changed_at": FIXED_NOW}


def test_a_push_to_the_base_keeps_the_marks_of_the_last_read_and_no_bound_takes_it_for_fresh(
    writer: Connection,
) -> None:
    """A push of the base reads no field of the pull request: its write keeps `read_at`, `written_by` and
    `delivery_seq` of the payload that did and moves only `changed_at`, so the device's bound (`device_pull._why`) and
    the supervision (`hub.core_pull.read_at` against the turn end) find the row as old as that payload."""
    listed(writer)
    opened(writer)
    writer.execute("UPDATE hub.core_pull SET mergeable = 'clean', mergeable_current = true WHERE number = 12")
    writer.execute(
        "UPDATE hub.core_repo SET reader = 'ok', reconcile_seconds = 60, reconciled_at = NULL, coordinated = true"
    )
    later = device_pull.FRESH_S + 60
    pushed = FIXED_NOW + timedelta(seconds=later)
    hand(writer, "push", gh.push(double(), "refs/heads/develop", DEVELOP, DEVELOP_NEXT, 1100), 2, at=later)
    assert row(writer, columns="mergeable_current, read_at, written_by, delivery_seq, changed_at") == {
        "mergeable_current": False,
        "read_at": FIXED_NOW,
        "written_by": "delivery",
        "delivery_seq": 1,
        "changed_at": pushed,
    }
    kept = writer.execute(device_pull._PULL, (12, ORG, "invented-org/core")).fetchone()
    assert device_pull._why(kept, pushed, merge=False) == "stale"


@pytest.mark.parametrize("platform", [True, False], ids=["the platform runs the light checks", "GitHub runs them"])
def test_a_second_push_to_the_base_outdates_the_facts_where_the_platform_runs_the_light_checks(
    writer: Connection, monkeypatch: pytest.MonkeyPatch, *, platform: bool
) -> None:
    """The definition of the checks may change with any push to the base (#4579). A push while the merge state is not
    current changes no column, so facts built since the push before stayed fresh and could merge under the old
    definition until the queued read. Where the platform runs the light checks `changed_at` moves now, for open pull
    requests into that base alone; the marks of the last read stay, and any other repository is as before."""
    asked: list[str] = []

    def runs(repo: str) -> bool:
        asked.append(repo.lower())
        return platform

    monkeypatch.setattr(light, "platform_runs", runs)
    listed(writer)
    opened(writer)
    opened(writer, 13, seq=2, base="staging")
    assert row(writer)["mergeable_current"] is False
    hand(writer, "push", gh.push(double(), "refs/heads/develop", DEVELOP, DEVELOP_NEXT, 1100), 3, at=60)
    moved = FIXED_NOW + timedelta(seconds=60, microseconds=1)
    assert row(writer, columns="mergeable_current, read_at, delivery_seq, changed_at") == {
        "mergeable_current": False,
        "read_at": FIXED_NOW,
        "delivery_seq": 1,
        "changed_at": moved if platform else FIXED_NOW,
    }
    assert row(writer, 13)["changed_at"] == FIXED_NOW
    assert asked == ["invented-org/core"]


@pytest.mark.parametrize("platform", [True, False], ids=["the platform runs the light checks", "GitHub runs them"])
def test_a_push_to_an_unlisted_base_outdates_its_pull_requests_as_one_to_a_listed_base(
    writer: Connection, monkeypatch: pytest.MonkeyPatch, *, platform: bool
) -> None:
    """#4601: the merge state and the definition of the checks are those of the base's tip, whether the hub lists the
    branch or not. Before, the push to a base outside the list left both as they were, so facts judged under the old
    definition stayed fresh. The branch itself has no row, so there is no read of it."""
    monkeypatch.setattr(light, "platform_runs", lambda repo: platform)
    repo = listed(writer)
    opened(writer, base="release/next")
    opened(writer, 13, seq=2)
    writer.execute("UPDATE hub.core_pull SET mergeable = 'clean', mergeable_current = true")
    pushed = gh.push(double(), "refs/heads/release/next", DEVELOP, DEVELOP_NEXT, 1100)
    assert hand(writer, "push", pushed, 3, at=60) == [Read(Key.pull(repo, 12), "base_moved")]
    assert row(writer, columns="mergeable_current, read_at, delivery_seq") == {
        "mergeable_current": False,
        "read_at": FIXED_NOW,
        "delivery_seq": 1,
    }
    assert row(writer)["changed_at"] >= FIXED_NOW + timedelta(seconds=60)
    assert row(writer, 13, "mergeable_current, changed_at") == {"mergeable_current": True, "changed_at": FIXED_NOW}
    assert writer.execute("SELECT count(*) FROM hub.core_branch WHERE name = 'release/next'").fetchone() == (0,)
    # the merge state is not current any more: only the outdating itself is left to do, where the platform runs the
    # light checks. What tells a read under way of the push is the number of the move, of any branch (`moves.move`)
    marks = [moves.newest(writer, repo)]
    hand(writer, "push", gh.push(double(), "refs/heads/release/next", DEVELOP_NEXT, FAR, 1200), 4, at=120)
    assert (row(writer)["changed_at"] >= FIXED_NOW + timedelta(seconds=120)) is platform
    marks.append(moves.newest(writer, repo))
    assert marks == [1, 2]
    assert moves.since(writer, repo, ["develop", "release/next"], 1) == {"release/next"}


def test_a_push_is_numbered_once_also_while_its_repository_is_not_listed(writer: Connection) -> None:
    """A read that began before the repository left the list may write after it came back (follow-up of #5195): only the
    number tells it of the push in between. Nothing else of the pull requests is written for it, a tag moves no branch,
    and a repository the hub never listed has no row to number."""
    repo = listed(writer)
    opened(writer, base="release/next")
    hand(writer, "push", gh.push(double(), "refs/heads/develop", DEVELOP, DEVELOP_NEXT, 1100), 2)
    assert moves.newest(writer, repo) == 1
    writer.execute("UPDATE hub.core_repo SET unlisted_at = %s", (FIXED_NOW,))
    before = row(writer)
    assert hand(writer, "push", gh.push(double(), "refs/heads/release/next", DEVELOP, FAR, 1200), 3, at=60) == []
    assert row(writer) == before
    assert moves.newest(writer, repo) == 2
    assert moves.since(writer, repo, ["develop", "release/next"], 1) == {"release/next"}
    hand(writer, "push", gh.push(double(), "refs/tags/v1", "0" * 40, FAR, 1300), 4)
    hand(writer, "push", gh.push(double("Other"), "refs/heads/develop", DEVELOP, FAR, 1400), 5)
    assert moves.newest(writer, repo) == 2
    assert writer.execute("SELECT count(DISTINCT repo_id) FROM hub.core_base_move").fetchone() == (1,)


def test_a_check_keeps_the_marks_of_the_last_read(writer: Connection) -> None:
    """A check reads no field of the pull request: its CI is written with a change row of the check's delivery, while
    `read_at`, `written_by` and `delivery_seq` stay; `changed_at` is the time of the new check row (the trigger
    `hub.core_pull_changed_by()` of `hub.core_check`)."""
    listed(writer)
    opened(writer)
    run = CheckRun(1, "test", HEAD, "completed", "failure")
    hand(writer, "check_run", gh.check_run(double(), run, "completed", 1100), 2, at=600)
    assert row(writer, columns="ci, read_at, written_by, delivery_seq, changed_at") == {
        "ci": "failure",
        "read_at": FIXED_NOW,
        "written_by": "delivery",
        "delivery_seq": 1,
        "changed_at": FIXED_NOW + timedelta(seconds=600),
    }
    assert ("ci", "none", "failure", "delivery", 2) in changes(writer)


def test_a_check_that_changes_a_derived_column_moves_changed_at_but_not_the_read_marks(writer: Connection) -> None:
    """A check write that changes `counted` (the counting base moved since the row was written) moves `changed_at`
    to its time, while `read_at`, `written_by` and `delivery_seq` stay: the derived columns are not quiet. The check
    row itself changes no status, so its trigger moves nothing."""
    listed(writer)
    opened(writer)
    run = CheckRun(1, "test", HEAD, "completed", "failure")
    hand(writer, "check_run", gh.check_run(double(), run, "completed", 1100), 2)
    # a stale rollup (a quiet column) and develop no longer listed: the counting base is now the default branch
    writer.execute("UPDATE hub.core_pull SET ci = 'none' WHERE number = 12")
    writer.execute("UPDATE hub.core_branch SET unlisted_at = %s WHERE name = 'develop'", (FIXED_NOW,))
    writer.execute("UPDATE hub.core_repo SET default_branch = 'main'")
    assert row(writer, columns="counted, changed_at") == {"counted": True, "changed_at": FIXED_NOW}
    hand(writer, "check_run", gh.check_run(double(), run, "completed", 1200), 3, at=600)
    assert row(writer, columns="ci, counted, read_at, written_by, delivery_seq, changed_at") == {
        "ci": "failure",
        "counted": False,
        "read_at": FIXED_NOW,
        "written_by": "delivery",
        "delivery_seq": 1,
        "changed_at": FIXED_NOW + timedelta(seconds=600),
    }


def test_a_deleted_branch_a_tag_and_another_branch(writer: Connection) -> None:
    repo = listed(writer)
    opened(writer)
    deleted = gh.push(double(), "refs/heads/staging", FAR, "0" * 40, 1000)
    assert hand(writer, "push", deleted, 2) == [Read(Key.branch_of(repo, "staging"), "push")]
    assert writer.execute("SELECT head_sha FROM hub.core_branch WHERE name = 'staging'").fetchone() == (None,)
    assert hand(writer, "push", gh.push(double(), "refs/tags/v1", "0" * 40, FAR, 1000), 3) == []
    assert hand(writer, "push", gh.push(double(), "refs/heads/", "0" * 40, FAR, 1000), 4) == []
    assert hand(writer, "push", gh.push(double(), "refs/heads/feature", HEAD, NEW_HEAD, 1000), 5) == [
        Read(Key.pull(repo, 12), "push")
    ]
    assert hand(writer, "push", gh.push(double(), "refs/heads/lonely", HEAD, NEW_HEAD, 1000), 6) == []


def test_a_late_older_push_never_sets_the_branch_head_back(writer: Connection) -> None:
    """Review 2 of #1168: pushes 0->A and A->B, then GitHub's late delivery of 0->A keeps B."""
    repo = listed(writer)

    def head() -> object:
        found = writer.execute("SELECT head_sha FROM hub.core_branch WHERE name = 'develop'").fetchone()
        assert found is not None
        return found[0]

    hand(writer, "push", gh.push(double(), "refs/heads/develop", "0" * 40, DEVELOP, 1000), 1)
    assert head() == DEVELOP
    hand(writer, "push", gh.push(double(), "refs/heads/develop", DEVELOP, DEVELOP_NEXT, 1100), 2)
    assert head() == DEVELOP_NEXT
    late = gh.push(double(), "refs/heads/develop", "0" * 40, DEVELOP, 1000)
    assert hand(writer, "push", late, 3) == [Read(Key.branch_of(repo, "develop"), "push")]
    assert head() == DEVELOP_NEXT
    # a push that does not start at the stored head (a missed delivery between) is left to the branch read
    hand(writer, "push", gh.push(double(), "refs/heads/develop", FAR, HEAD, 1200), 4)
    assert head() == DEVELOP_NEXT


def chain(writer: Connection) -> tuple[Any, Any]:
    """The kept chain of the pushes of develop (`handoff.LINEAR`)."""
    found = writer.execute("SELECT pushed_sha, linear_since FROM hub.core_branch WHERE name = 'develop'").fetchone()
    assert found is not None
    return found[0], found[1]


def test_the_chain_of_a_branch_starts_anew_with_every_push_that_does_not_follow_the_one_before(
    writer: Connection,
) -> None:
    """ADR-1661, the full writer: `linear_since` proves that the base was not rewritten after a fork's run was made."""
    listed(writer)
    assert chain(writer) == (None, None)

    def push(before: str, after: str, seq: int, at: int, *, forced: Any = False) -> tuple[Any, Any]:
        payload = {**gh.push(double(), "refs/heads/develop", before, after, 1000 + seq), "forced": forced}
        hand(writer, "push", payload, seq, at=at)
        return chain(writer)

    def since(seconds: int) -> Any:
        return FIXED_NOW + timedelta(seconds=seconds)

    assert push("0" * 40, DEVELOP, 1, 10) == (DEVELOP, since(10))
    assert push(DEVELOP, DEVELOP_NEXT, 2, 20) == (DEVELOP_NEXT, since(10))
    assert push(DEVELOP, DEVELOP_NEXT, 3, 30) == (DEVELOP_NEXT, since(10))  # the second hook's copy of the newest push
    assert push(DEVELOP_NEXT, FAR, 4, 40, forced=True) == (FAR, since(40))
    assert push(FAR, DEVELOP, 5, 50, forced=None) == (DEVELOP, since(50))  # a payload that does not say it
    assert push(FAR, HEAD, 6, 60) == (HEAD, since(60))  # a delivery between is missing
    assert push(DEVELOP_NEXT, FAR, 7, 70) == (FAR, since(70))  # an older push that comes late
    assert push(FAR, "0" * 40, 8, 80) == (None, since(80))  # deleted


def test_every_delivered_push_of_a_listed_branch_counts_whatever_it_changed(writer: Connection) -> None:
    """Follow-up of #4838: `delivered_pushes` counts each push the hand-off takes for a listed branch, also one that
    leaves the kept head and the chain as they were - the plain push forward to the kept head again after a push forced
    back to an ancestor that was never delivered. A check of the branch counts nothing."""
    listed(writer)

    def delivered() -> Any:
        found = writer.execute("SELECT delivered_pushes FROM hub.core_branch WHERE name = 'develop'").fetchone()
        assert found is not None
        return found[0]

    assert delivered() == 0
    hand(writer, "push", gh.push(double(), "refs/heads/develop", "0" * 40, DEVELOP, 1001), 1)
    before = (chain(writer), delivered())
    assert before == ((DEVELOP, FIXED_NOW), 1)
    # the forced push back to FAR was never delivered; the plain one from FAR to the kept head again is
    hand(writer, "push", {**gh.push(double(), "refs/heads/develop", FAR, DEVELOP, 1002), "forced": False}, 2)
    assert (chain(writer), delivered()) == ((DEVELOP, FIXED_NOW), 2)
    checked = gh.check_run(double(), CheckRun(1, "test", DEVELOP, "completed", "success"), "completed", 1003)
    hand(writer, "check_run", checked, 3)
    assert delivered() == 2


# --- no one-review waiver for merge_ready (ADR-1153) ----------------------------------------------------------------


def one_review_ready(writer: Connection, authors: list[str] | None) -> None:
    """Pull request 12 merge-ready with only its Review 1, as a reader stored it under the waiver of before ADR-1153;
    the repository's waiver list."""
    opened(writer)
    hand(
        writer,
        "check_run",
        gh.check_run(double(), CheckRun(1, "test", HEAD, "completed", "success"), "completed", 1001),
        2,
    )
    writer.execute(
        "UPDATE hub.core_pull SET mergeable = 'clean', mergeable_current = true, review1_count = 1,"
        " review1_result = 'no_defect', review1_head_sha = head_sha, review1_on_head = true, merge_ready = true,"
        " class = 'merge_ready'"
    )
    writer.execute("UPDATE hub.core_repo SET one_review_authors = %s", (authors,))


WAIVER_LISTS = [
    # the author is in the list (GitHub's logins ignore case), a list without the author, a list not read yet: no
    # merge waives Review 2 (ADR-1153), so none of them keeps a row ready to merge with Review 1 alone
    ["OctoCat", "other"],
    ["other"],
    None,
]


@pytest.mark.parametrize("authors", WAIVER_LISTS)
def test_a_payload_write_waives_no_review_2_whatever_the_list(writer: Connection, authors: list[str] | None) -> None:
    listed(writer)
    one_review_ready(writer, authors)
    hand(writer, "pull_request", gh.pull_request(double(), pull(labels=["ci", "x"]), "labeled", 1100), 3)
    found = row(writer)
    assert (found["labels"], found["class"], found["merge_ready"]) == (["ci", "x"], "waiting", False)
    assert [item[:3] for item in changes(writer) if item[4] == 3] == [("class", "merge_ready", "waiting")]


@pytest.mark.parametrize("authors", WAIVER_LISTS)
def test_a_check_write_waives_no_review_2_whatever_the_list(writer: Connection, authors: list[str] | None) -> None:
    listed(writer)
    one_review_ready(writer, authors)
    hand(writer, "status", gh.status(double(), CommitStatus(5, HEAD, "agent/migrations", "success"), 1100), 3)
    found = row(writer)
    assert (found["ci_counts"], found["class"], found["merge_ready"]) == ({"success": 2}, "waiting", False)
    assert [item[:3] for item in changes(writer) if item[4] == 3] == [("class", "merge_ready", "waiting")]


def test_without_the_list_a_change_the_waiver_does_not_decide_is_written(writer: Connection) -> None:
    listed(writer)
    one_review_ready(writer, None)
    hand(writer, "status", gh.status(double(), CommitStatus(5, HEAD, "agent/migrations", "failure"), 1100), 3)
    assert (row(writer)["class"], row(writer)["merge_ready"]) == ("red", False)
    assert ("class", "merge_ready", "red") in [item[:3] for item in changes(writer)]


def test_without_the_list_a_draft_marked_ready_leaves_its_draft_class(writer: Connection) -> None:
    listed(writer)
    one_review_ready(writer, None)
    # the reader stored the draft: not merge-ready
    writer.execute("UPDATE hub.core_pull SET draft = true, class = 'draft', merge_ready = false")
    hand(writer, "pull_request", gh.pull_request(double(), pull(), "ready_for_review", 1100), 3)
    found = row(writer)
    # Review 1 alone: not ready to merge, the class is derived again
    assert (found["draft"], found["class"], found["merge_ready"]) == (False, "waiting", False)
    assert [item[:3] for item in changes(writer) if item[4] == 3] == [
        ("class", "draft", "waiting"),
        ("draft", "true", "false"),
    ]


def test_without_the_list_a_red_pull_request_turned_green_leaves_its_red_class(writer: Connection) -> None:
    listed(writer)
    one_review_ready(writer, None)
    failed = CheckRun(1, "test", HEAD, "completed", "failure")
    hand(writer, "check_run", gh.check_run(double(), failed, "completed", 1100), 3)
    assert (row(writer)["ci"], row(writer)["class"], row(writer)["merge_ready"]) == ("failure", "red", False)
    passed = CheckRun(1, "test", HEAD, "completed", "success")
    hand(writer, "check_run", gh.check_run(double(), passed, "completed", 1200), 4)
    found = row(writer)
    # Review 1 alone: not ready to merge, the class is derived again
    assert (found["ci"], found["class"], found["merge_ready"]) == ("success", "waiting", False)
    assert [item[:3] for item in changes(writer) if item[4] == 4] == [
        ("ci", "failure", "success"),
        ("class", "red", "waiting"),
    ]


# --- safety, throttle, queue --------------------------------------------------------------------------------------


def test_a_database_error_rolls_back_the_hand_off_only(
    writer: Connection, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    listed(writer)

    def broken(hand: handoff.Hand) -> list[Read]:
        hand.connection.execute("UPDATE hub.core_repo SET open_issues = 1")
        hand.connection.execute("SELECT 1 / 0")
        return []

    monkeypatch.setitem(handoff.HANDLERS, "issues", broken)
    with writer.transaction():
        with caplog.at_level(logging.WARNING, logger="agent_hub.pulls"):
            assert handoff.hand_off_safely(writer, "issues", gh.issues(double(), 1, "opened", 1), 9, FIXED_NOW) == []
        # the caller's transaction goes on and commits what it writes after the hand-off
        writer.execute("UPDATE hub.core_repo SET read_at = %s", (FIXED_NOW,))
    assert writer.execute("SELECT open_issues, read_at FROM hub.core_repo").fetchone() == (None, FIXED_NOW)
    assert "pulls.handoff event=issues seq=9 failed (DivisionByZero)" in caplog.text
    assert failures(writer) == [("issues", 1)]


def failures(writer: Connection) -> list[tuple[Any, ...]]:
    return writer.execute(
        "SELECT reason, count FROM hub.github_delivery_count WHERE outcome = 'handoff_failed' ORDER BY reason"
    ).fetchall()


@pytest.mark.parametrize("error", [UnicodeEncodeError("utf-8", "\ud800", 0, 1, "surrogates"), OverflowError("x")])
def test_any_error_rolls_back_the_hand_off_only_and_is_counted(
    writer: Connection, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    """Review 2 of #1168: not only a database error - any exception leaves the caller's transaction usable."""
    listed(writer)

    def broken(hand: handoff.Hand) -> list[Read]:
        hand.connection.execute("UPDATE hub.core_repo SET open_issues = 1")
        raise error

    monkeypatch.setitem(handoff.HANDLERS, "issues", broken)
    with writer.transaction():
        with caplog.at_level(logging.WARNING, logger="agent_hub.pulls"):
            assert handoff.hand_off_safely(writer, "issues", gh.issues(double(), 1, "opened", 1), 4, FIXED_NOW) == []
            assert handoff.hand_off_safely(writer, "issues", gh.issues(double(), 1, "opened", 1), 5, FIXED_NOW) == []
        writer.execute("UPDATE hub.core_repo SET read_at = %s", (FIXED_NOW,))
    assert writer.execute("SELECT open_issues, read_at FROM hub.core_repo").fetchone() == (None, FIXED_NOW)
    assert f"pulls.handoff event=issues seq=4 failed ({type(error).__name__})" in caplog.text
    assert failures(writer) == [("issues", 2)]


def test_a_count_that_fails_is_logged_and_never_fails_the_delivery(
    writer: Connection, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Review 2 of #1232: the count of a failed hand-off runs in its own savepoint; when it fails as well, the caller's
    transaction stays usable and the line says the failure was not counted."""
    listed(writer)

    def broken(hand: handoff.Hand) -> list[Read]:
        raise OverflowError("x")

    def count_fails(connection: Any, *_: Any) -> None:
        connection.execute("SELECT 1 / 0")

    monkeypatch.setitem(handoff.HANDLERS, "issues", broken)
    monkeypatch.setattr(store, "count", count_fails)
    with writer.transaction():
        with caplog.at_level(logging.WARNING, logger="agent_hub.pulls"):
            assert handoff.hand_off_safely(writer, "issues", gh.issues(double(), 1, "opened", 1), 6, FIXED_NOW) == []
        writer.execute("UPDATE hub.core_repo SET read_at = %s", (FIXED_NOW,))
    assert writer.execute("SELECT read_at FROM hub.core_repo").fetchone() == (FIXED_NOW,)
    assert "pulls.handoff event=issues seq=6 failed (OverflowError)" in caplog.text
    assert "pulls.handoff event=issues not counted (DivisionByZero)" in caplog.text
    assert failures(writer) == []


def test_a_lone_surrogate_or_a_nul_counts_as_a_missing_field(writer: Connection) -> None:
    repo = listed(writer)
    for seq, title in enumerate(["\ud800 broken", "nul \x00"], start=1):
        payload = gh.pull_request(double(), pull(), "opened", 1000)
        payload["pull_request"]["title"] = title
        assert hand(writer, "pull_request", payload, seq) == [Read(Key.pull(repo, 12), "pull_request")]
    assert writer.execute("SELECT count(*) FROM hub.core_pull").fetchone() == (0,)
    payload = gh.pull_request(double(), pull(), "opened", 1000)
    payload["pull_request"]["labels"] = [{"name": "ok"}, {"name": "bad \udc00"}]
    hand(writer, "pull_request", payload, 3)
    assert row(writer)["labels"] == ["ok"]
    named = gh.check_run(double(), CheckRun(1, "t\udc00", HEAD, "completed", "success"), "completed", 1100, [12])
    assert hand(writer, "check_run", named, 4) == []
    assert checks(writer) == []
    assert failures(writer) == []


def test_a_time_without_a_utc_value_counts_as_missing(writer: Connection) -> None:
    listed(writer)
    payload = gh.pull_request(double(), pull(state="closed", closed=1100), "closed", 1100)
    payload["pull_request"]["closed_at"] = "0001-01-01T00:00:00+05:00"
    hand(writer, "pull_request", payload)
    assert (row(writer)["state"], row(writer)["closed_at"]) == ("closed", None)
    # at the other end of the range: an `updated_at` without a UTC value is missing, so nothing is written
    late = gh.pull_request(double(), pull(title="Later"), "edited", 1200)
    late["pull_request"]["updated_at"] = "9999-12-31T23:00:00-05:00"
    hand(writer, "pull_request", late, 2)
    assert row(writer)["title"] == "01a274bd - Add a thing"
    assert failures(writer) == []


def test_the_check_throttle_allows_one_read_per_thirty_seconds_and_drops_none() -> None:
    throttle = handoff.CheckThrottle()
    key, other = Key.pull(UUID(ORG), 1), Key.pull(UUID(ORG), 2)
    assert throttle.delay(key, 100.0) == 0.0
    assert throttle.delay(key, 105.0) == 25.0  # delayed to the end of the 30 seconds
    assert throttle.delay(key, 106.0) == 24.0  # the same delayed read
    assert throttle.delay(key, 131.0) == 29.0  # one more after the delayed one
    assert throttle.delay(other, 131.0) == 0.0
    assert throttle.delay(key, 500.0) == 0.0  # long past: forgotten, read at once


def test_enqueue_puts_the_reads_into_the_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [1000.0]
    queue = DirtyQueue(bound=2, clock=lambda: now[0])
    monkeypatch.setattr(handoff, "QUEUE", queue)
    monkeypatch.setattr(handoff, "THROTTLE", handoff.CheckThrottle())
    repo = UUID(ORG)
    reads = [
        Read(Key.pull(repo, 1), "check", throttled=True),
        Read(Key.pull(repo, 1), "check", throttled=True),
        Read(Key.repo(repo), "issues"),
        Read(Key.pull(repo, 3), "comment"),
    ]
    assert handoff.enqueue(reads, clock=lambda: now[0]) == 3  # the third key does not fit
    assert queue.stats() == {"waiting": 2, "reading": 0, "dropped": 1}
    taken = queue.take()
    assert [(item.key, item.reasons) for item in taken] == [
        (Key.pull(repo, 1), frozenset({"check"})),
        (Key.repo(repo), frozenset({"issues"})),
    ]


def test_a_push_says_where_its_branch_is_whatever_else_fails(
    writer: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #4995: a hand-off that is rolled back, and a time in which the repository is not listed, lose no
    deletion; the same row is listed again later."""
    listed(writer)

    def pushed(after: str, at: int) -> dict[str, Any]:
        payload = gh.push(double(), "refs/heads/work", HEAD, after, 1000)
        return {**payload, "repository": {**payload["repository"], "pushed_at": at}}

    def broken(_hand: handoff.Hand) -> list[Read]:
        raise OverflowError("x")

    def place() -> tuple[Any, ...] | None:
        return writer.execute("SELECT name, present FROM hub.core_branch_place").fetchone()

    hand(writer, "push", pushed(NEW_HEAD, 5000))
    assert place() == ("work", True)
    with monkeypatch.context() as patched:
        patched.setitem(handoff.HANDLERS, "push", broken)
        assert hand(writer, "push", pushed("0" * 40, 5100), 2) == []
    assert failures(writer) == [("push", 1)]
    assert place() == ("work", False)
    hand(writer, "push", pushed(NEW_HEAD, 5200), 3)
    writer.execute("UPDATE hub.core_repo SET unlisted_at = %s", (FIXED_NOW,))
    assert hand(writer, "push", pushed("0" * 40, 5300), 4) == []
    assert place() == ("work", False)


def test_a_push_and_a_deletion_of_every_branch_say_whether_it_is_there(writer: Connection) -> None:
    """`hub.core_branch_place` (HOT-33 addendum of 2026-12-31): also of a branch that is not listed, in the order GitHub
    made the pushes in, whatever order they are delivered in. One without GitHub's time can have happened until the hub
    received it: a push then proves the branch once GitHub made it after every deletion."""
    listed(writer)
    gone = "0" * 40
    start = int(FIXED_NOW.timestamp())

    def moved(name: str, after: str, seconds: int, pushed: int | None = None) -> None:
        payload = gh.push(double(), f"refs/heads/{name}", HEAD, after, 1000)
        if pushed is not None:
            payload = {**payload, "repository": {**payload["repository"], "pushed_at": pushed}}
        hand(writer, "push", payload, at=seconds)

    def places() -> dict[str, tuple[bool | None, int]]:
        rows = writer.execute("SELECT name, present, at FROM hub.core_branch_place").fetchall()
        return {name: (present, int((when - FIXED_NOW).total_seconds())) for name, present, when in rows}

    moved("work", NEW_HEAD, 1, start)
    moved("develop", DEVELOP_NEXT, 2)
    assert places() == {"work": (True, 1), "develop": (True, 2)}
    moved("work", gone, 3, start + 2)
    assert places()["work"] == (False, 3)
    moved("work", NEW_HEAD, 4, start + 1)  # a push from before the deletion, delivered after it
    assert places()["work"] == (False, 4)
    moved("work", NEW_HEAD, 5)  # no time of GitHub: nothing says which of the two was later
    assert places()["work"] == (None, 5)
    moved("work", NEW_HEAD, 6, start + 2)  # nor in the second of the deletion
    assert places()["work"] == (None, 6)
    moved("work", NEW_HEAD, 7, start + 3)  # the other push had no time, but this one is later than the deletion
    assert places()["work"] == (True, 7)
    moved("work", gone, 8, start + 6)
    assert places()["work"] == (False, 8)
    hand(writer, "push", gh.push(double(), "refs/tags/v1", HEAD, NEW_HEAD, 1000))
    hand(writer, "push", gh.push(double("Other"), "refs/heads/elsewhere", HEAD, NEW_HEAD, 1000))
    assert set(places()) == {"work", "develop"}


def test_the_deletion_of_every_branch_an_operation_can_write_is_kept(writer: Connection) -> None:
    """Review 2 of #4995: an operation counts the characters of a name, and so does its place. A name that is longer
    or that the database cannot hold is left out, and the delivery is taken all the same."""
    listed(writer)
    longest = "\u00e4" * handoff.BRANCH_MAX
    for name in (longest, longest + "x", "a\x00b"):
        for after, pushed in ((NEW_HEAD, 5000), ("0" * 40, 5100)):
            payload = gh.push(double(), f"refs/heads/{name}", HEAD, after, 1000)
            hand(writer, "push", {**payload, "repository": {**payload["repository"], "pushed_at": pushed}})
    assert writer.execute("SELECT name, present FROM hub.core_branch_place").fetchall() == [(longest, False)]
    assert failures(writer) == []


@pytest.mark.parametrize("timed", [True, False], ids=["in the same second", "without GitHub's time"])
def test_a_deletion_delivered_late_does_not_erase_a_branch_made_again(writer: Connection, timed: bool) -> None:
    """Review 2 of #4995: the branch was deleted and made again at once, and its deletion is delivered last. Nothing
    proves the order, so the place is not known; the same twice and the next second are."""
    listed(writer)
    start = int(FIXED_NOW.timestamp())
    pushed = start if timed else None

    def moved(before: str, after: str, seconds: int, at: int | None) -> bool | None:
        payload = gh.push(double(), "refs/heads/work", before, after, 1000)
        times = {} if at is None else {"pushed_at": at}
        kept = {name: value for name, value in payload["repository"].items() if name != "pushed_at"}
        hand(writer, "push", {**payload, "repository": {**kept, **times}}, at=seconds)
        row = writer.execute("SELECT present FROM hub.core_branch_place").fetchone()
        assert row is not None
        found: bool | None = row[0]
        return found

    gone = "0" * 40
    assert moved(gone, NEW_HEAD, 1, pushed) is True
    assert moved(gone, NEW_HEAD, 2, pushed) is True  # a second hook's copy
    assert moved(HEAD, gone, 3, pushed) is None
    assert moved(HEAD, gone, 4, pushed) is None
    assert moved(HEAD, gone, 5, start - 1) is None
    if pushed is None:  # every push was received by 2, so a deletion GitHub made after that is the later one
        assert moved(HEAD, gone, 6, start + 2) is None
        assert moved(HEAD, gone, 7, start + 3) is False
    assert moved(NEW_HEAD, gone, 7, start + 5) is False


@pytest.mark.parametrize("late", [False, True], ids=["the deletion is the later one", "the push names its time last"])
def test_an_order_nobody_knows_keeps_the_latest_time_it_can_have(writer: Connection, late: bool) -> None:
    """Review 2 of #5185: a deletion without GitHub's time can have been made until its delivery, whichever of the two
    is delivered first. A write of a task from before that proves nothing (`device_writer.READ`)."""
    listed(writer)
    start = int(FIXED_NOW.timestamp())
    pushed = gh.push(double(), "refs/heads/work", HEAD, NEW_HEAD, 1000)
    deleted = gh.push(double(), "refs/heads/work", HEAD, "0" * 40, 1000)
    untimed = {name: value for name, value in deleted["repository"].items() if name != "pushed_at"}
    first = ({**pushed, "repository": {**pushed["repository"], "pushed_at": start + 10}}, 30 if late else 10)
    second = ({**deleted, "repository": untimed}, 20)
    for payload, seconds in sorted((first, second), key=lambda item: item[1]):
        hand(writer, "push", payload, at=seconds)
    row = writer.execute("SELECT present, pushed_at FROM hub.core_branch_place").fetchone()
    assert row == (None, FIXED_NOW + timedelta(seconds=20))


SECOND = FIXED_NOW.replace(microsecond=0)
"""GitHub names its times in whole seconds, so the seconds of these tests count from one."""
BOUNDS = "present, pushed_from, pushed_until, deleted_from, deleted_until"
Delivery = tuple[bool, int | None, int]
"""A push (True) or a deletion of the branch `work`, GitHub's time of it or None, and when the hub received it."""


def delivered(writer: Connection, delivery: Delivery, *, relayed: int | None = None, branch: str = "work") -> None:
    there, pushed, seconds = delivery
    payload = gh.push(double(), f"refs/heads/{branch}", HEAD, NEW_HEAD if there else "0" * 40, 1000)
    repo = {name: value for name, value in payload["repository"].items() if name != "pushed_at"}
    if pushed is not None:
        repo["pushed_at"] = int(SECOND.timestamp()) + pushed
    now = SECOND + timedelta(seconds=seconds if relayed is None else relayed)
    received = None if relayed is None else SECOND + timedelta(seconds=seconds)
    handoff.hand_off_safely(writer, "push", {**payload, "repository": repo}, 1, now, received=received)


def bounds(writer: Connection, branch: str = "work") -> tuple[Any, ...]:
    """Whether the branch is there, and the four bounds in seconds."""
    found = writer.execute(f"SELECT {BOUNDS} FROM hub.core_branch_place WHERE name = %s", (branch,)).fetchone()
    assert found is not None
    return (found[0], *(None if when is None else int((when - SECOND).total_seconds()) for when in found[1:]))


@pytest.mark.parametrize(
    ("deliveries", "expected"),
    [
        # an untimed push beside a proven deletion, and the later push that proves the branch again
        (((False, 10, 10), (True, None, 20)), (None, None, 20, 10, 10)),
        (((False, 10, 10), (True, None, 20), (True, 15, 15)), (True, 15, 20, 10, 10)),
        # an untimed deletion, and the push GitHub made after the hub had received it
        (((True, 5, 5), (False, None, 10)), (None, 5, 5, None, 10)),
        (((True, 5, 5), (False, None, 10), (True, 20, 20)), (True, 20, 20, None, 10)),
        (((True, 5, 5), (False, None, 10), (True, 10, 11)), (None, 10, 10, None, 10)),
        # the same second, a second hook's copy, and the deletion after it
        (((True, 7, 7), (False, 7, 8), (False, 7, 9)), (None, 7, 7, 7, 7)),
        (((True, 7, 7), (False, 7, 8), (False, 9, 9), (True, None, 8)), (False, 7, 8, 9, 9)),
        (((False, None, 4), (False, 9, 9)), (False, None, None, 9, 9)),
    ],
)
def test_the_place_of_a_branch_is_the_same_in_whatever_order_its_deliveries_come(
    writer: Connection, deliveries: tuple[Delivery, ...], expected: tuple[Any, ...]
) -> None:
    """Review 2 of #5282: what one delivery proved, no other one takes away, and none counts for more by its order."""
    listed(writer)
    for number, order in enumerate(permutations(deliveries)):
        for delivery in order:
            delivered(writer, delivery, branch=f"work-{number}")
        assert bounds(writer, f"work-{number}") == expected


def test_a_delivery_without_githubs_time_counts_from_when_the_hub_received_it(writer: Connection) -> None:
    """Review 2 of #5282: pushed at 10, deleted and received at 12, made again by a task at 15, and relayed at 20. With
    the time of the relay the write of 15 would count as older than the deletion."""
    listed(writer)
    delivered(writer, (True, 10, 10))
    delivered(writer, (False, None, 12), relayed=20)
    assert bounds(writer) == (None, 10, 10, None, 12)


@pytest.mark.parametrize(
    ("kept", "pushed", "delivery", "expected"),
    [
        (None, 10, (True, 15, 30), (None, 15, 20, None, 20)),
        (None, 10, (True, 21, 30), (True, 21, 21, None, 20)),
        (None, 10, (False, 21, 30), (False, None, 20, 21, 21)),
        (True, 10, (False, 11, 30), (False, 10, 10, 11, 11)),
        (True, None, (False, 15, 30), (None, None, 20, 15, 15)),
        (False, 10, (True, 11, 30), (True, 11, 11, 10, 10)),
        (False, None, (True, 15, 30), (None, 15, 15, None, 20)),
    ],
)
def test_the_first_delivery_after_a_hub_of_before_the_bounds_takes_them_from_its_row(
    writer: Connection, kept: bool | None, pushed: int | None, delivery: Delivery, expected: tuple[Any, ...]
) -> None:
    """A hub of before writes `present`, `at` and `pushed_at` alone, also over a row that had bounds (a release in
    steps): they are taken from it, never from what the row had before."""
    listed(writer)
    delivered(writer, (False, 1, 1))
    delivered(writer, (True, None, 2))
    when = None if pushed is None else SECOND + timedelta(seconds=pushed)
    writer.execute(
        "UPDATE hub.core_branch_place SET present = %s, at = %s, pushed_at = %s",
        (kept, SECOND + timedelta(seconds=20), when),
    )
    delivered(writer, delivery)
    assert bounds(writer) == expected
