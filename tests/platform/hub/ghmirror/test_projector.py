"""The projector of the mirror on a real PostgreSQL (ADR-2032 S3a, `agent_hub.ghmirror.projector` and `.store`).

The deliveries are what the GitHub double sends (`agent_doubles.github.webhooks`), each once through the organization's
webhook and once through the App's (plan section 5.2, "Comes twice over two hooks"), and the sequences are applied in
every order of their deliveries: the mirror must end in the same rows (section 5.2, "Comes out of order"), keep no
text, never stop at a delivery it cannot apply, and count what it skips by its name."""

from __future__ import annotations

import itertools
import json
import random
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import Repo
from agent_hub.automerge import asked
from agent_hub.features import FINDING_CLASSES, GITHUB_MIRROR, Switches
from agent_hub.ghmirror import facts, projector, store
from agent_hub.webhooks import store as webhook_store
from tests.platform.hub.conftest import FIXED_NOW, FixedClock
from tests.platform.hub.ghmirror.support import (
    APP_HOOK,
    MARKER,
    NEXT_HEAD,
    ORG_HOOK,
    Connection,
    Sent,
    both,
    counts,
    deliver,
    double,
    every_text,
    mirror,
    one,
    project_all,
    pull,
    review_text,
    stored,
    stored_body,
)

NOW = FIXED_NOW
SECOND = review_text("second-no-defect.txt")
FIRST = review_text("first-no-defect.txt")


def life() -> list[Sent]:
    """One pull request's life, each change once: opened, labeled, a new head, its text edited, converted to draft by a
    person, and merged; a Review 1 comment written and edited into Review 2, a plain issue comment deleted, and a label
    renamed."""
    repo = double()
    first = pull()
    labeled = pull(labels=["ci", "ready"])
    repo.refs["refs/heads/feature"] = NEXT_HEAD
    edited = pull(labels=["ci", "ready"], body=f"Fix.\nAuto-merge class: bugfix\n{MARKER}")
    draft = pull(labels=["ci", "ready"], body=f"Fix.\nAuto-merge class: bugfix\n{MARKER}", draft=True)
    merged = pull(
        labels=["ci", "ready"],
        body=f"Fix.\nAuto-merge class: bugfix\n{MARKER}",
        draft=True,
        state="merged",
        merged_at=7000,
        closed=7000,
        merged_sha="e" * 40,
    )
    head_repo = double()
    return [
        Sent("pull_request", gh.pull_request(head_repo, first, "opened", 2000, sender="dev-one")),
        Sent(
            "pull_request",
            gh.pull_request(
                head_repo, labeled, "labeled", 3000, sender="dev-one", label=gh.label_object(head_repo, "ready")
            ),
        ),
        Sent(
            "pull_request",
            gh.pull_request(repo, labeled, "synchronize", 4000, sender="dev-one", before="a" * 40, after=NEXT_HEAD),
        ),
        Sent(
            "pull_request",
            gh.pull_request(repo, edited, "edited", 5000, sender="dev-one", changes={"body": {"from": "old"}}),
        ),
        Sent("pull_request", gh.pull_request(repo, draft, "converted_to_draft", 6000, sender="maintainer")),
        Sent("pull_request", gh.pull_request(repo, merged, "closed", 7000, "maintainer", sender="maintainer")),
        Sent(
            "issue_comment",
            gh.issue_comment(repo, 12, "created", 3500, comment=41, body=FIRST, user="reviewer", created=3500),
        ),
        Sent(
            "issue_comment",
            gh.issue_comment(repo, 12, "edited", 4500, comment=41, body=SECOND, user="reviewer", created=3500),
        ),
        Sent(
            "issue_comment",
            gh.issue_comment(repo, 3, "created", 3600, pull=False, comment=42, body=f"A note {MARKER}", user="dev-two"),
        ),
        Sent(
            "issue_comment",
            gh.issue_comment(
                repo, 3, "deleted", 3700, pull=False, comment=42, body=f"A note {MARKER}", user="dev-two", created=3600
            ),
        ),
        Sent("label", gh.label(repo, "ready", "created")),
        Sent("label", gh.label(repo, "ready", "edited", color="00ff00", previous="ready")),
    ]


def doubled(sent: list[Sent]) -> list[Sent]:
    return [copy for item in sent for copy in both(item.event, item.payload)]


def in_order(writer: Connection, sent: list[Sent]) -> dict[str, list[tuple[Any, ...]]]:
    """The mirror after `sent` in this order, rolled back afterwards."""
    with writer.transaction(force_rollback=True):
        deliver(writer, sent, NOW)
        return mirror(writer)


def test_every_order_of_a_pull_request_s_life_over_both_hooks_ends_in_the_same_rows(writer: Connection) -> None:
    sent = life()
    expected = in_order(writer, sent)
    assert [row[3] for row in expected["gh_pull"]] == ["closed"]
    found = expected["gh_pull"][0]
    assert (found[4], found[5], found[9], found[21], found[22]) == (True, True, NEXT_HEAD, "bugfix", [])
    assert found[14] == ["ci", "ready"]
    assert [(row[3], row[6], row[7]) for row in expected["gh_pull_event"]] == [
        ("opened", "dev-one", None),
        ("labeled", "dev-one", "ready"),
        ("synchronize", "dev-one", NEXT_HEAD),
        ("edited", "dev-one", None),
        ("converted_to_draft", "maintainer", None),
        ("closed", "maintainer", None),
    ]
    assert [(row[0], row[3], row[7]) for row in expected["gh_comment"]] == [(41, "pull", False), (42, "issue", True)]
    review = expected["gh_a38_review"]
    assert [(row[0], row[3], row[5], row[7]) for row in review] == [
        (41, 2, "no_defect", "01a27476-3fa3-7a69-99dc-a9f86364b961")
    ]
    assert sorted((row[2], row[3]) for row in expected["gh_label"]) == [("ci", "ededed"), ("ready", "00ff00")]
    assert expected["open_reasons"] == []
    every = doubled(sent)
    shuffler = random.Random(2032)
    for _ in range(12):
        shuffler.shuffle(every)
        assert in_order(writer, every) == expected
    for order in itertools.permutations(sent[:5]):
        assert in_order(writer, list(order)) == in_order(writer, sent[:5])


def test_the_second_hook_s_copy_writes_nothing(writer: Connection) -> None:
    payload = gh.pull_request(double(), pull(), "opened", 2000)
    first, second = both("pull_request", payload)
    deliver(writer, [first], NOW)
    before = one(writer, "SELECT seq, written_at, text_seq FROM hub.gh_pull")
    steps = deliver(writer, [second], NOW + timedelta(seconds=5))
    assert [(step.outcome, step.name) for step in steps] == [("projected", "pull_request")]
    assert one(writer, "SELECT seq, written_at, text_seq FROM hub.gh_pull") == before
    assert one(writer, "SELECT count(*) FROM hub.gh_pull_event") == (1,)
    assert one(writer, "SELECT seq FROM hub.gh_repo") == (before[0],)
    assert counts(writer) == {("projected", "pull_request"): 2}
    hook = one(writer, "SELECT r.hook_id FROM hub.github_delivery_raw r WHERE r.seq = %s", steps[0].seq)
    assert hook == (APP_HOOK,)  # the hook of a row's delivery is reachable from its seq (S2's binding, S5)


def test_an_older_fact_never_overwrites_a_newer_one(writer: Connection) -> None:
    newer = Sent("pull_request", gh.pull_request(double(), pull(draft=True), "converted_to_draft", 6000))
    older = Sent("pull_request", gh.pull_request(double(), pull(), "ready_for_review", 5000))
    deliver(writer, [newer, older], NOW)
    assert one(writer, "SELECT draft, as_of FROM hub.gh_pull")[0] is True
    assert one(writer, "SELECT count(*) FROM hub.gh_pull_event") == (2,)  # the older action is still an event


def test_a_tie_keeps_the_larger_digest_and_gets_a_reason_that_a_newer_fact_closes(writer: Connection) -> None:
    one_way = Sent("pull_request", gh.pull_request(double(), pull(labels=["a"]), "labeled", 3000))
    other = Sent("pull_request", gh.pull_request(double(), pull(labels=["b"]), "labeled", 3000))
    rows = []
    for order in ([one_way, other], [other, one_way]):
        rows.append(in_order(writer, order))
    assert rows[0] == rows[1]
    assert [(row[0], row[3]) for row in rows[0]["open_reasons"]] == [("pull", "tie")]
    deliver(writer, [one_way, other], NOW)
    assert counts(writer)[("tie", "gh_pull")] == 1
    seq = deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(), "unlabeled", 4000))], NOW)[0].seq
    assert one(writer, "SELECT closed_seq FROM hub.gh_sync_reason") == (seq,)


def _archived(repo: Repo) -> dict[str, Any]:
    payload = gh.event_payload("repository", repo, "archived")
    payload["repository"]["archived"] = True
    return payload


TIES = {
    "gh_repo": (
        ("repository", gh.event_payload("repository", double(), "edited")),
        ("repository", _archived(double())),
        "SELECT archived, fact_digest FROM hub.gh_repo",
    ),
    "gh_pull": (
        ("pull_request", gh.pull_request(double(), pull(labels=["a"]), "labeled", 3000)),
        ("pull_request", gh.pull_request(double(), pull(labels=["b"]), "labeled", 3000)),
        "SELECT array_to_string(labels, ','), fact_digest FROM hub.gh_pull",
    ),
    "gh_comment": (
        ("issue_comment", gh.issue_comment(double(), 12, "edited", 3600, comment=41, body=FIRST)),
        ("issue_comment", gh.issue_comment(double(), 12, "edited", 3600, comment=41, body=SECOND)),
        "SELECT text_digest, fact_digest FROM hub.gh_comment",
    ),
}


@pytest.mark.parametrize("table", sorted(TIES))
def test_a_tie_keeps_the_larger_digest_in_both_orders(writer: Connection, table: str) -> None:
    first, second, query = TIES[table]
    kept = []
    for order in ([first, second], [second, first]):
        with writer.transaction(force_rollback=True):
            deliver(writer, [Sent(*item) for item in order], NOW)
            kept.append(one(writer, query))
            assert counts(writer)[("tie", table)] == 1
            assert [row[3] for row in reasons_of(writer)] == ["tie"]
    assert kept[0] == kept[1]
    digests = [facts.fact_digest(found) for found in _facts_of(first, second)]
    assert bytes(kept[0][1]) == max(digests)


def _facts_of(*sent: tuple[str, dict[str, Any]]) -> list[Any]:
    found = [facts.read(event, payload) for event, payload in sent]
    return [item.comment or item.pull or item.repo for item in found]


def test_a_tie_over_both_hooks_opens_one_reason_and_counts_once_in_every_order(writer: Connection) -> None:
    """Plan section 5.2: the two facts of a tie, each over both hooks, in every order of the four deliveries."""
    one_way = gh.pull_request(double(), pull(labels=["a"]), "labeled", 3000)
    other = gh.pull_request(double(), pull(labels=["b"]), "labeled", 3000)
    sent = [*both("pull_request", one_way), *both("pull_request", other)]
    results = set()
    for order in itertools.permutations(sent):
        with writer.transaction(force_rollback=True):
            deliver(writer, list(order), NOW)
            reasons = writer.execute("SELECT kind, object_id, cause, closed_at FROM hub.gh_sync_reason").fetchall()
            assert reasons == [("pull", 1212, "tie", None)], order
            assert counts(writer)[("tie", "gh_pull")] == 1, order
            results.add(one(writer, "SELECT array_to_string(labels, ','), fact_digest FROM hub.gh_pull"))
    assert len(results) == 1


def test_a_deleted_comment_is_final_and_its_review_record_ends(writer: Connection) -> None:
    created = Sent("issue_comment", gh.issue_comment(double(), 12, "created", 3500, comment=41, body=FIRST))
    deleted = Sent("issue_comment", gh.issue_comment(double(), 12, "deleted", 3600, comment=41, body=FIRST))
    late_edit = Sent("issue_comment", gh.issue_comment(double(), 12, "edited", 9000, comment=41, body=SECOND))
    deliver(writer, [created], NOW)
    assert one(writer, "SELECT run, outcome, ended FROM hub.gh_a38_review") == (1, "no_defect", False)
    deliver(writer, [deleted, late_edit], NOW)
    assert one(writer, "SELECT deleted, as_of FROM hub.gh_comment")[0] is True
    assert one(writer, "SELECT run, ended FROM hub.gh_a38_review") == (1, True)


def test_a_comment_edited_out_of_a_review_ends_its_record_and_a_new_one_starts_it_again(writer: Connection) -> None:
    deliver(
        writer, [Sent("issue_comment", gh.issue_comment(double(), 12, "created", 3500, comment=41, body=FIRST))], NOW
    )
    plain = Sent("issue_comment", gh.issue_comment(double(), 12, "edited", 3600, comment=41, body="Nothing here."))
    deliver(writer, [plain], NOW)
    assert one(writer, "SELECT ended, as_of FROM hub.gh_a38_review")[0] is True
    again = Sent("issue_comment", gh.issue_comment(double(), 12, "edited", 3700, comment=41, body=SECOND))
    deliver(writer, [again], NOW)
    assert one(writer, "SELECT run, ended FROM hub.gh_a38_review") == (2, False)


def test_a_label_follows_its_deliveries_and_a_deleted_label_stays_deleted(writer: Connection) -> None:
    repo = double()
    deliver(writer, [Sent("pull_request", gh.pull_request(repo, pull(labels=["ready"]), "opened", 2000))], NOW)
    label_id = one(writer, "SELECT id FROM hub.gh_label")[0]
    deliver(writer, [Sent("label", gh.label(repo, "ready", "edited", color="ff0000"))], NOW)
    assert one(writer, "SELECT id, color, deleted FROM hub.gh_label") == (label_id, "ff0000", False)
    deliver(
        writer,
        [
            Sent("label", gh.label(repo, "ready", "deleted", color="ff0000")),
            Sent("label", gh.label(repo, "ready", "edited", color="0000ff")),
        ],
        NOW,
    )
    assert one(writer, "SELECT color, deleted FROM hub.gh_label") == ("ff0000", True)
    deliver(writer, [Sent("pull_request", gh.pull_request(repo, pull(labels=["ready"]), "labeled", 3000))], NOW)
    assert one(writer, "SELECT deleted FROM hub.gh_label") == (True,)


def repository_event(repo: Repo, action: str, updated: str, hook: UUID = ORG_HOOK) -> Sent:
    payload = gh.event_payload("repository", repo, action)
    payload["repository"]["updated_at"] = updated
    return Sent("repository", payload, hook)


def reasons_of(writer: Connection) -> list[tuple[Any, ...]]:
    return writer.execute(
        "SELECT kind, object_id, repository_id, cause, detail FROM hub.gh_sync_reason WHERE closed_at IS NULL"
        " ORDER BY kind, object_id, cause"
    ).fetchall()


def test_a_restored_repository_opens_again_by_a_newer_fact_and_a_deletion_wins_at_the_same_time(
    writer: Connection,
) -> None:
    repo = double()
    deliver(writer, [repository_event(repo, "deleted", "2026-01-01T00:00:00Z")], NOW)
    deliver(writer, [repository_event(repo, "edited", "2025-12-31T00:00:00Z")], NOW)
    assert one(writer, "SELECT deleted FROM hub.gh_repo") == (True,)  # an older fact changes nothing
    deliver(writer, [repository_event(repo, "edited", "2026-01-01T00:00:00Z")], NOW)
    assert one(writer, "SELECT deleted FROM hub.gh_repo") == (True,)  # at the same time the deletion wins
    deliver(writer, [repository_event(repo, "created", "2026-02-01T00:00:00Z")], NOW)
    assert one(writer, "SELECT deleted, as_of FROM hub.gh_repo") == (False, datetime(2026, 2, 1, tzinfo=UTC))
    deliver(writer, [repository_event(repo, "deleted", "2026-02-01T00:00:00Z")], NOW)
    assert one(writer, "SELECT deleted FROM hub.gh_repo") == (True,)
    for order in itertools.permutations(
        [
            repository_event(repo, "deleted", "2026-03-01T00:00:00Z"),
            repository_event(repo, "edited", "2026-03-01T00:00:00Z"),
            repository_event(repo, "unarchived", "2026-02-15T00:00:00Z"),
        ]
    ):
        assert in_order(writer, list(order))["gh_repo"][0][8] is True


REPOS_BY_OWNER = "SELECT owner, owner_id, owner_login, full_name, as_of FROM hub.gh_repo ORDER BY owner"
OPEN_BY_OWNER = (
    "SELECT kind, object_id, owner, cause FROM hub.gh_sync_reason WHERE closed_at IS NULL"
    " ORDER BY kind, object_id, owner, cause"
)
"""The repositories and the open reasons with their owner (ADR-2032 S3b): `mirror` names no owner."""


def bound(writer: Connection, sent: list[Sent]) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    """The repositories and the open reasons with their owner after `sent` in this order, rolled back afterwards."""
    with writer.transaction(force_rollback=True):
        deliver(writer, sent, NOW)
        repos = [tuple(row) for row in writer.execute(REPOS_BY_OWNER).fetchall()]
        return repos, [tuple(row) for row in writer.execute(OPEN_BY_OWNER).fetchall()]


def _owned(repo: Repo, as_of: datetime) -> tuple[Any, ...]:
    login = repo.owner.lower()
    return (login, repo.owner_id, login, f"{repo.owner}/{repo.name}".lower(), as_of)


def test_a_transfer_writes_a_row_of_the_new_owner_and_marks_the_former_owner_s_in_both_orders(
    writer: Connection,
) -> None:
    """The order rule holds within the rows of one owner (ADR-2032 S3b): a transfer arrives under the new owner's login,
    so it writes a row of that owner beside the former owner's, and the older of the two gets the reason `moved`."""
    deliver(writer, [repository_event(double(), "edited", "2026-01-01T00:00:00Z")], NOW)
    moved = Repo("Moved-Org", "Mirror", 7, 90, "Organization", False, "main", None, 0)
    transfer = repository_event(moved, "transferred", "2026-01-02T00:00:00Z")
    edit = repository_event(moved, "edited", "2026-01-03T00:00:00Z", APP_HOOK)
    found = [bound(writer, order) for order in ([transfer, edit], [edit, transfer])]
    assert found[0] == found[1]
    assert found[0] == (
        [_owned(double(), datetime(2026, 1, 1, tzinfo=UTC)), _owned(moved, datetime(2026, 1, 3, tzinfo=UTC))],
        [("repository", 7, "invented-org", "moved")],
    )
    older_owner = repository_event(double(), "edited", "2026-01-02T12:00:00Z")
    repos, reasons = bound(writer, [edit, older_owner, transfer])
    # the former owner's newer fact replaces its own row and closes its reason, and the row is marked again at once:
    # the new owner's row is newer still; the new owner's row stays as it was
    assert repos == [
        _owned(double(), datetime(2026, 1, 2, 12, tzinfo=UTC)),
        _owned(moved, datetime(2026, 1, 3, tzinfo=UTC)),
    ]
    assert reasons == [("repository", 7, "invented-org", "moved")]


def test_a_rename_under_the_same_login_keeps_the_row_and_one_under_another_login_writes_its_own(
    writer: Connection,
) -> None:
    deliver(writer, [repository_event(double(), "edited", "2026-01-01T00:00:00Z")], NOW)
    same_login = Repo("Invented-Org", "Renamed", 7, 70, "Organization", False, "main", None, 0)
    deliver(writer, [repository_event(same_login, "renamed", "2026-01-02T00:00:00Z")], NOW)
    first = _owned(same_login, datetime(2026, 1, 2, tzinfo=UTC))
    assert [tuple(row) for row in writer.execute(REPOS_BY_OWNER).fetchall()] == [first]
    assert reasons_of(writer) == []
    renamed = Repo("Renamed-Org", "Renamed", 7, 70, "Organization", False, "main", None, 0)
    deliver(writer, [repository_event(renamed, "renamed", "2026-01-03T00:00:00Z")], NOW)
    second = _owned(renamed, datetime(2026, 1, 3, tzinfo=UTC))
    assert [tuple(row) for row in writer.execute(REPOS_BY_OWNER).fetchall()] == [first, second]
    assert [tuple(row) for row in writer.execute(OPEN_BY_OWNER).fetchall()] == [
        ("repository", 7, "invented-org", "moved")
    ]
    deliver(writer, [Sent("issue_comment", gh.issue_comment(renamed, 12, "created", 3500, comment=41))], NOW)
    deliver(writer, [Sent("issue_comment", gh.issue_comment(renamed, 12, "deleted", 3600, comment=41))], NOW)
    # the renamed owner's comment and its deletion land in the renamed owner's rows
    assert writer.execute("SELECT owner, deleted FROM hub.gh_comment").fetchall() == [("renamed-org", True)]


def test_a_deletion_through_the_app_s_hook_alone_is_taken(writer: Connection) -> None:
    repo = double()
    deliver(
        writer,
        [
            Sent("issue_comment", gh.issue_comment(repo, 12, "created", 3500, comment=41, body=FIRST)),
            Sent("label", gh.label(repo, "ready", "created")),
        ],
        NOW,
    )
    deletions = [
        Sent("issue_comment", gh.through_app(gh.issue_comment(repo, 12, "deleted", 3600, comment=41), 1), APP_HOOK),
        Sent("label", gh.through_app(gh.label(repo, "ready", "deleted"), 1), APP_HOOK),
        repository_event(repo, "deleted", "1970-01-01T00:00:00Z", APP_HOOK),
    ]
    deliver(writer, deletions, NOW)
    assert one(writer, "SELECT deleted FROM hub.gh_comment") == (True,)
    assert one(writer, "SELECT deleted FROM hub.gh_label") == (True,)
    assert one(writer, "SELECT deleted FROM hub.gh_repo") == (True,)
    assert one(writer, "SELECT ended FROM hub.gh_a38_review") == (True,)
    assert reasons_of(writer) == []


def test_a_fact_of_another_owner_s_repository_writes_its_own_row_and_leaves_the_owner_s(writer: Connection) -> None:
    """The binding of ADR-2032 S3b (plan section 4.1, amendment of 2026-12-23): a delivery is authenticated by its
    hook's secret alone, so a newer fact another owner's hook sends about a held object lands in a row of that owner
    and never changes the owner's row."""
    deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(), "opened", 2000))], NOW)
    other = Repo("Other-Org", "Copy", 8, 80, "Organization", False, "main", None, 0)
    deliver(writer, [Sent("pull_request", gh.pull_request(other, pull(), "edited", 9000))], NOW)
    rows = writer.execute("SELECT owner, repository_id, as_of FROM hub.gh_pull WHERE id = 1212 ORDER BY owner")
    assert rows.fetchall() == [
        ("invented-org", 7, datetime.fromtimestamp(2000, UTC)),
        ("other-org", 8, datetime.fromtimestamp(9000, UTC)),
    ]
    assert reasons_of(writer) == []


def test_a_fact_whose_time_lies_after_its_arrival_gets_a_reason_instead_of_the_row(writer: Connection) -> None:
    repo = double()
    deliver(
        writer,
        [
            Sent("pull_request", gh.pull_request(repo, pull(), "opened", 2000)),
            Sent("issue_comment", gh.issue_comment(repo, 12, "created", 3500, comment=41, body=FIRST)),
        ],
        NOW,
    )
    before = mirror(writer)
    at = 1_800_000_000  # whole seconds, as GitHub names a time
    fact_time = datetime.fromtimestamp(at, UTC)
    just_outside = fact_time - store.FUTURE_MARGIN - timedelta(microseconds=1)
    future = [
        Sent("pull_request", gh.pull_request(repo, pull(draft=True), "converted_to_draft", at)),
        Sent("issue_comment", gh.issue_comment(repo, 12, "edited", at, comment=41, body=SECOND)),
        repository_event(repo, "edited", fact_time.isoformat()),
    ]
    deliver(writer, future, just_outside)
    after = mirror(writer)
    for table in ("gh_repo", "gh_pull", "gh_comment", "gh_a38_review"):
        assert after[table] == before[table], table
    assert [row[3] for row in after["gh_pull_event"]] == ["opened", "converted_to_draft"]  # the event is kept
    assert after["open_reasons"] == [
        ("comment", 41, 7, "future", "as_of"),
        ("pull", 1212, 7, "future", "as_of"),
        ("repository", 7, 7, "future", "as_of"),
    ]
    just_inside = fact_time - store.FUTURE_MARGIN
    deliver(writer, future, just_inside)
    assert one(writer, "SELECT draft, as_of FROM hub.gh_pull") == (True, fact_time)
    assert one(writer, "SELECT as_of FROM hub.gh_comment") == (fact_time,)
    assert one(writer, "SELECT as_of FROM hub.gh_repo") == (fact_time,)
    assert reasons_of(writer) == []
    assert timedelta(minutes=5) == store.FUTURE_MARGIN


def test_a_comment_s_deletion_wins_also_at_the_time_of_the_held_fact_and_before_it(writer: Connection) -> None:
    for at in (3500, 3400):
        with writer.transaction(force_rollback=True):
            created = Sent("issue_comment", gh.issue_comment(double(), 12, "created", 3500, comment=41, body=FIRST))
            deleted = Sent("issue_comment", gh.issue_comment(double(), 12, "deleted", at, comment=41, body=FIRST))
            steps = deliver(writer, [created, deleted], NOW)
            assert one(writer, "SELECT deleted, seq, as_of FROM hub.gh_comment") == (
                True,
                steps[1].seq,
                datetime.fromtimestamp(at, UTC),
            )
            assert one(writer, "SELECT ended FROM hub.gh_a38_review") == (True,)


def test_an_overwrite_writes_every_column_of_the_newer_fact(writer: Connection) -> None:
    first_repo = double()
    deliver(
        writer,
        [
            Sent("pull_request", gh.pull_request(first_repo, pull(), "opened", 2000)),
            Sent("issue_comment", gh.issue_comment(first_repo, 12, "created", 3500, comment=41, body=FIRST)),
        ],
        NOW,
    )
    later = NOW + timedelta(seconds=30)
    renamed = Repo("Invented-Org", "Renamed", 7, 70, "Organization", True, "trunk", None, 0)
    renamed.refs["refs/heads/other"] = NEXT_HEAD
    renamed.refs["refs/heads/main"] = "f" * 40
    fork = Repo("Fork-Owner", "Mirror", 9, 90, "User", False, "main", None, 0)
    changed = pull(
        head="other",
        base="main",
        draft=True,
        state="merged",
        merged_at=8000,
        closed=8000,
        merged_sha="e" * 40,
        user="dev-two",
        labels=["new"],
        body="Fix.\nAuto-merge class: bugfix",
        source=fork,
    )
    payload = gh.pull_request(renamed, changed, "closed", 8000, "maintainer")
    payload["repository"]["updated_at"] = "1970-01-01T00:00:01Z"
    payload["pull_request"]["auto_merge"] = {"merge_method": "squash"}
    edited = gh.issue_comment(renamed, 12, "edited", 9000, comment=41, body=SECOND, user="reviewer", created=3500)
    edited["repository"]["updated_at"] = "1970-01-01T00:00:01Z"
    seqs = [stored(writer, Sent("pull_request", payload), later), stored(writer, Sent("issue_comment", edited), later)]
    project_all(writer, NOW)
    assert one(
        writer,
        "SELECT full_name, private, default_ref, seq, written_at, as_of FROM hub.gh_repo",
    ) == ("invented-org/renamed", True, "trunk", seqs[0], later, datetime(1970, 1, 1, 0, 0, 1, tzinfo=UTC))
    found = facts.read("pull_request", payload).pull
    assert found is not None
    row = one(
        writer,
        "SELECT state, merged, draft, author_id, author_login, head_ref, head_sha, head_repository_id, base_ref,"
        " base_sha, label_ids, labels, created_at, closed_at, merged_at, merged_by, merge_sha, auto_merge,"
        " declared_class, declared_switches, text_seq, text_digest, fact_digest, seq, as_of, written_at"
        " FROM hub.gh_pull",
    )
    assert row == (
        "closed",
        True,
        True,
        gh.user_id("dev-two"),
        "dev-two",
        "other",
        NEXT_HEAD,
        9,
        "main",
        "f" * 40,
        list(found.label_ids),
        ["new"],
        found.created_at,
        datetime.fromtimestamp(8000, UTC),
        datetime.fromtimestamp(8000, UTC),
        "maintainer",
        "e" * 40,
        True,
        "bugfix",
        [],
        seqs[0],
        found.text_digest,
        facts.fact_digest(found),
        seqs[0],
        datetime.fromtimestamp(8000, UTC),
        later,
    )
    comment = one(
        writer,
        "SELECT author_login, text_seq, text_digest, seq, as_of, written_at FROM hub.gh_comment",
    )
    assert comment == ("reviewer", seqs[1], facts.digest(SECOND), seqs[1], datetime.fromtimestamp(9000, UTC), later)
    review = one(writer, "SELECT run, author_login, at, seq, as_of, written_at, ended FROM hub.gh_a38_review")
    edited_at = datetime.fromtimestamp(9000, UTC)
    assert review == (2, "reviewer", datetime.fromtimestamp(3500, UTC), seqs[1], edited_at, later, False)


def test_an_ended_review_record_keeps_the_delivery_that_ended_it(writer: Connection) -> None:
    created = Sent("issue_comment", gh.issue_comment(double(), 12, "created", 3500, comment=41, body=FIRST))
    plain = Sent("issue_comment", gh.issue_comment(double(), 12, "edited", 3600, comment=41, body="Nothing here."))
    again = Sent("issue_comment", gh.issue_comment(double(), 12, "edited", 3700, comment=41, body="Still nothing."))
    ended = deliver(writer, [created, plain], NOW)[1].seq
    deliver(writer, [again], NOW + timedelta(seconds=5))
    assert one(writer, "SELECT ended, seq, as_of, written_at FROM hub.gh_a38_review") == (
        True,
        ended,
        datetime.fromtimestamp(3600, UTC),
        NOW,
    )


def test_a_reason_is_closed_by_a_new_or_newer_fact_only_and_once(writer: Connection) -> None:
    one_way = Sent("pull_request", gh.pull_request(double(), pull(labels=["a"]), "labeled", 3000))
    other = Sent("pull_request", gh.pull_request(double(), pull(labels=["b"]), "labeled", 3000))
    deliver(writer, [one_way, other], NOW)
    older = Sent("pull_request", gh.pull_request(double(), pull(), "unlabeled", 2500))
    deliver(writer, [older, one_way, other], NOW)  # skipped, kept and written ties close nothing
    assert one(writer, "SELECT count(*) FROM hub.gh_sync_reason WHERE closed_at IS NULL") == (1,)
    newer = deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(), "unlabeled", 4000))], NOW)[0].seq
    deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(labels=["c"]), "labeled", 5000))], NOW)
    assert one(writer, "SELECT closed_seq, closed_at FROM hub.gh_sync_reason") == (newer, NOW)


def test_the_position_only_moves_forward(writer: Connection) -> None:
    deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(), "opened", 2000))], NOW)
    writer.execute(projector.ADVANCE, (5, NOW + timedelta(seconds=1), 5, 5))
    writer.execute(projector.ADVANCE, (3, NOW + timedelta(seconds=2), 3, 3))
    assert one(writer, "SELECT seq, moved_at FROM hub.gh_position WHERE name = 'projector'") == (
        5,
        NOW + timedelta(seconds=1),
    )
    assert one(writer, "SELECT seq FROM hub.gh_position WHERE name = 'compare_pull'") == (0,)


def test_the_same_delivery_id_twice_is_stored_and_applied_once(writer: Connection) -> None:
    body = json.dumps(gh.pull_request(double(), pull(), "opened", 2000)).encode("utf-8")
    owner, repository = "invented-org", "invented-org/mirror"  # as the webhook route stores them (ADR-2032 S3b)
    digest = b"\x00" * 32
    raw = webhook_store.Raw("same-delivery", ORG_HOOK, "pull_request", "opened", owner, repository, {}, body, digest)
    assert webhook_store.store_raw(writer, raw, NOW) is not None
    assert webhook_store.store_raw(writer, raw, NOW) is None
    assert [step.outcome for step in project_all(writer, NOW)] == ["projected"]
    assert one(writer, "SELECT count(*) FROM hub.gh_pull_event") == (1,)
    assert counts(writer) == {("projected", "pull_request"): 1}


def test_no_text_is_a_column(writer: Connection) -> None:
    deliver(writer, doubled(life()), NOW)
    assert MARKER not in every_text(writer)
    assert "Second review with" not in every_text(writer)
    assert one(writer, "SELECT text_digest FROM hub.gh_comment WHERE id = 42") == (facts.digest(f"A note {MARKER}"),)


def test_a_delivery_it_cannot_apply_never_stops_the_projector(
    writer: Connection, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    good = Sent("pull_request", gh.pull_request(double(), pull(), "opened", 2000))
    broken = dict(gh.pull_request(double(), pull(number=13), "opened", 2000))
    broken["pull_request"] = {**broken["pull_request"], "updated_at": None}
    no_id = dict(gh.issue_comment(double(), 12, "created", 2000))
    no_id["comment"] = {**no_id["comment"], "id": None}
    stored_body(writer, "pull_request", b"not json", NOW)
    stored_body(writer, "pull_request", b"[1, 2]", NOW)
    steps = deliver(writer, [Sent("pull_request", broken), Sent("issue_comment", no_id), good], NOW)
    assert [(step.outcome, step.name) for step in steps] == [
        ("unreadable", "pull_request"),
        ("unreadable", "pull_request"),
        ("failed", "pull_request"),
        ("failed", "issue_comment"),
        ("projected", "pull_request"),
    ]
    reasons = writer.execute(
        "SELECT kind, object_id, repository_id, cause, detail FROM hub.gh_sync_reason ORDER BY seq"
    ).fetchall()
    assert reasons == [
        ("delivery", None, None, "unreadable", None),
        ("delivery", None, None, "unreadable", None),
        ("pull", 1213, 7, "field_missing", "pull_request.updated_at"),
        ("delivery", None, 7, "field_missing", "comment.id"),
    ]
    assert one(writer, "SELECT seq FROM hub.gh_position WHERE name = 'projector'") == (steps[-1].seq,)
    assert one(writer, "SELECT count(*) FROM hub.gh_pull") == (1,)

    # a reason of kind `delivery` is a recorded event, closed as it is recorded; the object's reason stays open
    assert reasons_of(writer) == [("pull", 1213, 7, "field_missing", "pull_request.updated_at")]
    caplog.set_level("WARNING", logger="agent_hub.ghmirror")
    failed_first = 0
    for index, error in enumerate(DELIVERY_ERRORS):

        def fail(*_: Any, error: type[BaseException] = error, **__: Any) -> None:
            raise error("boom")

        monkeypatch.setattr(store, "apply", fail)
        number = 20 + index
        failed = deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(number), "opened", 2000))], NOW)
        assert [(step.outcome, step.name) for step in failed] == [("failed", "pull_request")]
        failed_first = failed_first or failed[0].seq  # the delivery of pull request 20
        last = "SELECT kind, object_id, repository_id, cause, detail FROM hub.gh_sync_reason ORDER BY seq DESC LIMIT 1"
        assert one(writer, last) == ("pull", 1200 + number, 7, "failed", error.__name__)
        assert one(writer, "SELECT seq FROM hub.gh_position WHERE name = 'projector'") == (failed[0].seq,)
    assert "ghmirror.project seq=" in caplog.text
    again = deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(20), "edited", 2500))], NOW)
    assert again[0].outcome == "failed"
    # one open while it fails, naming the newest failing delivery: the earlier reason is superseded, closed by it
    superseded = "SELECT seq, closed_seq FROM hub.gh_sync_reason WHERE object_id = 1220 ORDER BY seq"
    assert writer.execute(superseded).fetchall() == [(failed_first, again[0].seq), (again[0].seq, None)]
    nothing = deliver(writer, [Sent("check_run", gh.event_payload("check_run", double()))], NOW)
    assert one(writer, last) == ("delivery", None, 7, "failed", DELIVERY_ERRORS[-1].__name__)
    assert one(writer, "SELECT closed_seq FROM hub.gh_sync_reason WHERE seq = %s", nothing[0].seq) == (nothing[0].seq,)


DELIVERY_ERRORS: list[type[Exception]] = [
    ValueError,
    TypeError,
    AttributeError,
    KeyError,
    RuntimeError,
    OverflowError,
    psycopg.DataError,
    psycopg.IntegrityError,
    psycopg.ProgrammingError,
]
"""Errors that are deterministic in a delivery: each fails the delivery alone, the projector goes on."""


@pytest.mark.parametrize(
    "error",
    [
        psycopg.OperationalError,
        psycopg.errors.QueryCanceled,
        psycopg.errors.LockNotAvailable,
        psycopg.errors.DeadlockDetected,
        psycopg.errors.SerializationFailure,
        psycopg.errors.DiskFull,
        psycopg.InterfaceError,
        psycopg.InternalError,
        psycopg.errors.UndefinedTable,
        psycopg.errors.UndefinedColumn,
        psycopg.errors.InsufficientPrivilege,
        MemoryError,
    ],
)
def test_an_error_of_the_database_inside_the_savepoint_leaves_the_position(
    writer: Connection, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    stored(writer, Sent("pull_request", gh.pull_request(double(), pull(), "opened", 2000)), NOW)

    def fail(*_: Any, **__: Any) -> None:
        raise error("the database's own failure")

    monkeypatch.setattr(store, "apply", fail)
    with pytest.raises(error), writer.transaction():
        projector.project_one(writer, NOW)
    assert one(writer, "SELECT seq FROM hub.gh_position WHERE name = 'projector'") == (0,)
    assert one(writer, "SELECT count(*) FROM hub.gh_sync_reason") == (0,)
    assert counts(writer) == {}


@pytest.mark.parametrize(
    ("statement", "error"),
    [
        ("SELECT 1 FROM hub.gh_table_scope", psycopg.errors.UndefinedTable),  # a migration not applied yet
        ("SELECT not_yet_a_column FROM hub.gh_pull", psycopg.errors.UndefinedColumn),
        ("TRUNCATE hub.gh_count", psycopg.errors.InsufficientPrivilege),  # a grant missing
    ],
)
def test_a_schema_or_grant_error_inside_the_savepoint_leaves_the_position(
    writer: Connection, monkeypatch: pytest.MonkeyPatch, statement: str, error: type[Exception]
) -> None:
    stored(writer, Sent("pull_request", gh.pull_request(double(), pull(), "opened", 2000)), NOW)

    def half_applied(connection: Connection, *_: Any, **__: Any) -> None:
        connection.execute(statement)

    monkeypatch.setattr(store, "apply", half_applied)
    with pytest.raises(error), writer.transaction():
        projector.project_one(writer, NOW)
    assert one(writer, "SELECT seq FROM hub.gh_position WHERE name = 'projector'") == (0,)
    assert one(writer, "SELECT count(*) FROM hub.gh_sync_reason") == (0,)


def test_a_cancelled_statement_inside_the_savepoint_leaves_the_position(
    writer: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored(writer, Sent("pull_request", gh.pull_request(double(), pull(), "opened", 2000)), NOW)
    applied = store.apply

    def cancelled(connection: Connection, *_: Any, **__: Any) -> None:
        connection.execute("SET LOCAL statement_timeout = '10ms'")
        connection.execute("SELECT pg_sleep(1)")

    monkeypatch.setattr(store, "apply", cancelled)
    with pytest.raises(psycopg.errors.QueryCanceled), writer.transaction():
        projector.project_one(writer, NOW)
    assert one(writer, "SELECT seq FROM hub.gh_position WHERE name = 'projector'") == (0,)
    assert one(writer, "SELECT count(*) FROM hub.gh_sync_reason") == (0,)
    monkeypatch.setattr(store, "apply", applied)
    assert [step.outcome for step in project_all(writer, NOW)] == ["projected"]


@pytest.mark.parametrize("edge", ["0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-12:00"])
def test_a_time_outside_python_s_range_fails_its_delivery_alone(writer: Connection, edge: str) -> None:
    broken = gh.pull_request(double(), pull(), "opened", 2000)
    broken["pull_request"] = {**broken["pull_request"], "updated_at": edge}
    odd_repo = gh.pull_request(double(), pull(13), "opened", 2000)
    odd_repo["repository"] = {**odd_repo["repository"], "updated_at": edge}
    good = Sent("pull_request", gh.pull_request(double(), pull(14), "opened", 2000))
    steps = deliver(writer, [Sent("pull_request", broken), Sent("pull_request", odd_repo), good], NOW)
    assert [step.outcome for step in steps] == ["failed", "failed", "projected"]
    assert reasons_of(writer) == [("pull", 1212, 7, "field_missing", "pull_request.updated_at")]
    recorded = "SELECT kind, repository_id, cause, detail FROM hub.gh_sync_reason WHERE seq = %s"
    assert one(writer, recorded, steps[1].seq) == ("delivery", 7, "field_missing", "repository")


def test_a_constraint_violation_is_the_delivery_s_own_error(writer: Connection) -> None:
    first = Sent("pull_request", gh.pull_request(double(), pull(), "opened", 2000))
    clash = Sent("pull_request", gh.pull_request(double(), pull(id=9999), "opened", 2000))  # same repository, number
    after = Sent("pull_request", gh.pull_request(double(), pull(14), "opened", 2000))
    steps = deliver(writer, [first, clash, after], NOW)
    assert [step.outcome for step in steps] == ["projected", "failed", "projected"]
    assert reasons_of(writer) == [("pull", 9999, 7, "failed", "UniqueViolation")]
    assert one(writer, "SELECT seq FROM hub.gh_position WHERE name = 'projector'") == (steps[-1].seq,)


def test_a_reason_opened_before_its_object_exists_is_closed_by_the_fact_that_inserts_it(writer: Connection) -> None:
    broken = gh.pull_request(double(), pull(), "opened", 2000)
    broken["pull_request"] = {**broken["pull_request"], "updated_at": None}
    no_time = gh.issue_comment(double(), 12, "created", 3500, comment=41, body=FIRST)
    no_time["comment"] = {**no_time["comment"], "created_at": None}
    steps = deliver(writer, [Sent("pull_request", broken), Sent("issue_comment", no_time)], NOW)
    assert [step.outcome for step in steps] == ["failed", "failed"]
    open_reasons = "SELECT kind, object_id, cause FROM hub.gh_sync_reason WHERE closed_at IS NULL ORDER BY kind"
    assert writer.execute(open_reasons).fetchall() == [
        ("comment", 41, "field_missing"),
        ("pull", 1212, "field_missing"),
    ]
    complete = [
        Sent("pull_request", gh.pull_request(double(), pull(), "opened", 2000)),
        Sent("issue_comment", gh.issue_comment(double(), 12, "created", 3500, comment=41, body=FIRST)),
    ]
    closing = deliver(writer, complete, NOW)
    assert writer.execute(open_reasons).fetchall() == []
    closed = "SELECT kind, closed_seq FROM hub.gh_sync_reason ORDER BY kind"
    assert writer.execute(closed).fetchall() == [("comment", closing[1].seq), ("pull", closing[0].seq)]


def test_a_failure_of_the_database_leaves_the_position(writer: Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    good = Sent("pull_request", gh.pull_request(double(), pull(), "opened", 2000))
    stored(writer, good, NOW)

    def broken_count(*_: Any, **__: Any) -> None:
        raise RuntimeError("database gone")

    monkeypatch.setattr(projector, "count", broken_count)
    with pytest.raises(RuntimeError), writer.transaction():
        projector.project_one(writer, NOW)
    assert one(writer, "SELECT seq FROM hub.gh_position WHERE name = 'projector'") == (0,)
    assert one(writer, "SELECT count(*) FROM hub.gh_pull") == (0,)


def test_an_unknown_event_or_action_is_counted_by_name_and_skipped(writer: Connection) -> None:
    repo = double()
    sent = [
        Sent("check_run", gh.event_payload("check_run", repo)),
        Sent("projects_v3_item", gh.event_payload("projects_v3_item", repo, "invented")),
        Sent("pull_request", gh.pull_request(repo, pull(), "stacked", 2000)),
        Sent("issue_comment", gh.issue_comment(repo, 12, "pinned", 2000)),
        Sent("installation", gh.event_payload("installation", repo)),
    ]
    steps = deliver(writer, sent, NOW)
    assert [(step.outcome, step.name) for step in steps] == [
        ("skipped", "check_run"),
        ("skipped", "projects_v3_item"),
        ("skipped", "pull_request.stacked"),
        ("skipped", "issue_comment.pinned"),
        ("skipped", "installation"),
    ]
    assert one(writer, "SELECT count(*) FROM hub.gh_pull") == (0,)
    assert one(writer, "SELECT full_name FROM hub.gh_repo") == ("invented-org/mirror",)
    assert counts(writer)[("skipped", "check_run")] == 1


def test_a_second_projector_never_waits_and_projects_nothing(migrated_db: Any, writer: Connection) -> None:
    stored(writer, Sent("pull_request", gh.pull_request(double(), pull(), "opened", 2000)), NOW)
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as other, other.transaction():
        assert other.execute(projector.LOCK).fetchone() == (True,)
        with writer.transaction():
            assert projector.project_one(writer, NOW) is None
    assert project_all(writer, NOW) != []


def _context(pool: ConnectionPool[Any], on: bool) -> SimpleNamespace:
    features = Switches("local", frozenset({GITHUB_MIRROR}) if on else frozenset())
    return SimpleNamespace(pool=pool, clock=FixedClock(NOW), config=SimpleNamespace(features=features))


def test_the_job_projects_in_passes_and_nothing_while_switched_off(
    hub_pool: ConnectionPool[Any], writer: Connection
) -> None:
    for number in range(1, 6):
        stored(writer, Sent("pull_request", gh.pull_request(double(), pull(number), "opened", 2000)), NOW)
    projector.run_job(_context(hub_pool, on=False))
    assert one(writer, "SELECT seq FROM hub.gh_position WHERE name = 'projector'") == (0,)
    assert projector.drain(_context(hub_pool, on=True), limit=2) == 2
    assert one(writer, "SELECT seq FROM hub.gh_position WHERE name = 'projector'") == (2,)
    projector.run_job(_context(hub_pool, on=True))
    assert one(writer, "SELECT count(*) FROM hub.gh_pull") == (5,)
    assert projector.drain(_context(hub_pool, on=True), clock=lambda: NOW) == 0


def test_a_pull_request_the_mirror_did_not_know_asks_what_its_page_shows(
    hub_pool: ConnectionPool[Any], writer: Connection
) -> None:
    """The author GitHub names decides whose a pull request without a task is (ADR-1153): its first row asks for the
    stored answer after the step's commit (`agent_hub.automerge.asked`), a later delivery of it for none."""
    asked.ASKED.clear()
    for number, action, at in ((1, "opened", 2000), (2, "opened", 2000), (1, "edited", 2100)):
        stored(writer, Sent("pull_request", gh.pull_request(double(), pull(number), action, at)), NOW)
    assert projector.drain(_context(hub_pool, on=True)) == 3
    for number in (1, 2):
        assert asked.ASKED.take() == ((asked.MIRRORED, double().id, number), frozenset())
    assert asked.ASKED.take() is None


def test_the_merge_commit_of_a_known_pull_request_asks_after_its_commit(
    hub_pool: ConnectionPool[Any], writer: Connection
) -> None:
    """Review 2 of #5209 (KONZEPT E-105): a merge request may wait for the merge commit the mirror names, so the
    delivery that brings it asks (`mergestore` then begins the merge executor's pass); a close without a merge does not.
    Red before: only the first row of a pull request asked."""
    repo = double()
    merged = pull(1, state="merged", merged_at=3000, closed=3000, merged_sha="e" * 40)
    for number in (1, 2):
        stored(writer, Sent("pull_request", gh.pull_request(repo, pull(number), "opened", 2000)), NOW)
    assert projector.drain(_context(hub_pool, on=True)) == 2
    asked.ASKED.clear()
    closed = pull(2, state="closed", closed=3000)
    stored(writer, Sent("pull_request", gh.pull_request(repo, closed, "closed", 3000)), NOW)
    stored(writer, Sent("pull_request", gh.pull_request(repo, merged, "closed", 3000, "maintainer")), NOW)
    assert projector.drain(_context(hub_pool, on=True)) == 2
    assert asked.ASKED.take() == ((asked.MIRRORED, repo.id, 1), frozenset())
    assert asked.ASKED.take() is None
    assert one(writer, "SELECT merge_sha FROM hub.gh_pull WHERE number = 1") == ("e" * 40,)


@pytest.mark.parametrize("classes", [False, True])
def test_the_job_reads_a_review_2_by_the_switch_finding_classes(
    hub_pool: ConnectionPool[Any], writer: Connection, classes: bool
) -> None:
    """Review 1 of #2294 (D2): the job takes the switch `finding_classes` from its features, so a Review 2 that names
    `merge_blockers` is a valid review record with the switch on and an invalid one with it off, as the
    core's reader keeps it."""
    body = review_text("blockers-second-two.txt")
    stored(writer, Sent("issue_comment", gh.issue_comment(double(), 12, "created", 3500, comment=41, body=body)), NOW)
    switches = Switches("local", frozenset({GITHUB_MIRROR, FINDING_CLASSES} if classes else {GITHUB_MIRROR}))
    context = SimpleNamespace(pool=hub_pool, clock=FixedClock(NOW), config=SimpleNamespace(features=switches))
    assert projector.drain(context) == 1
    found = writer.execute("SELECT outcome, defects, blocks_merge FROM hub.gh_a38_review WHERE id = 41").fetchall()
    assert found == ([("defects", 2, True)] if classes else [("invalid", None, None)])
