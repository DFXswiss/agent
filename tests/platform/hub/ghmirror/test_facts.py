"""What one stored GitHub delivery says to the mirror (ADR-2032 S3a, `agent_hub.ghmirror.facts`): pure, no database.

The payloads are what the GitHub double sends (`agent_doubles.github.webhooks`), changed where a test needs a payload
GitHub could send that the double does not build (a field missing, a value out of form)."""

from __future__ import annotations

import copy
from datetime import UTC, datetime
from typing import Any

import pytest

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import Label
from agent_hub.ghmirror import facts
from tests.platform.hub.ghmirror.support import HEAD, MARKER, NEXT_HEAD, double, pull, review_text


def at(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


def opened(**change: Any) -> dict[str, Any]:
    return gh.pull_request(double(), pull(**change), "opened", 2000, sender="dev-one")


def test_a_pull_request_gives_its_facts_its_event_and_its_labels() -> None:
    repo = double()
    repo.labels["ci"] = Label(31, "ci", "00FF00")
    found = facts.read("pull_request", gh.pull_request(repo, pull(), "opened", 2000, sender="dev-one"))
    assert found.skipped is None
    assert found.comment is None
    assert found.repo == facts.RepoFact(
        7, 70, "invented-org", "invented-org/mirror", False, False, False, "main", False, at(0)
    )
    pulled = found.pull
    assert pulled is not None
    assert (pulled.id, pulled.repository_id, pulled.number, pulled.state, pulled.merged, pulled.draft) == (
        1212,
        7,
        12,
        "open",
        False,
        False,
    )
    assert (pulled.author_login, pulled.author_id) == ("dev-one", gh.user_id("dev-one"))
    assert (pulled.head_ref, pulled.head_sha, pulled.head_repository_id) == ("feature", HEAD, 7)
    assert (pulled.base_ref, pulled.label_ids, pulled.labels) == ("develop", (31,), ("ci",))
    assert (pulled.created_at, pulled.as_of, pulled.closed_at, pulled.merged_at) == (at(1000), at(2000), None, None)
    assert (pulled.merged_by, pulled.merge_sha, pulled.auto_merge) == (None, None, False)
    assert (pulled.declared_class, pulled.declared_switches) == (None, ())
    assert pulled.text_digest == facts.digest(f"Add a thing {MARKER}", f"What it does. {MARKER}")
    assert found.labels == (facts.LabelFact(31, 7, "ci", "00ff00", False),)
    assert found.pull_event == facts.PullEventFact(
        1212, 7, 12, "opened", at(2000), gh.user_id("dev-one"), "dev-one", None
    )


@pytest.mark.parametrize(
    ("body", "declared", "switches"),
    [
        ("Fix.\n\n<details>\nAuto-merge class: bugfix\n</details>", "bugfix", ()),
        ("- Auto-merge class: `feature_off`\n- Feature flag: github_mirror", "feature_off", ("github_mirror",)),
        ("Auto-merge class: feature_off", "class_declaration", ()),
        ("Auto-merge class: everything", "class_declaration", ()),
        (None, None, ()),
    ],
)
def test_the_declared_class_is_read_by_the_hub_s_own_parser(
    body: str | None, declared: str | None, switches: tuple[str, ...]
) -> None:
    found = facts.read("pull_request", opened(body=body)).pull
    assert found is not None
    assert (found.declared_class, found.declared_switches) == (declared, switches)


def test_a_merged_pull_request_names_its_merge() -> None:
    merged = pull(state="merged", merged_at=5000, closed=5000, merged_sha="e" * 40)
    found = facts.read("pull_request", gh.pull_request(double(), merged, "closed", 5000, "maintainer")).pull
    assert found is not None
    assert (found.state, found.merged, found.merged_by, found.merge_sha) == ("closed", True, "maintainer", "e" * 40)
    assert (found.closed_at, found.merged_at) == (at(5000), at(5000))
    payload = gh.pull_request(double(), pull(), "auto_merge_enabled", 2000)
    payload["pull_request"]["auto_merge"] = {"merge_method": "merge"}
    enabled = facts.read("pull_request", payload).pull
    assert enabled is not None
    assert enabled.auto_merge


@pytest.mark.parametrize(
    ("action", "extra", "detail"),
    [
        ("labeled", {"label": {"id": 5, "name": "waits-for:someone"}}, "waits-for:someone"),
        ("unlabeled", {"label": {"id": 5, "name": "ci"}}, "ci"),
        ("review_requested", {"requested_reviewer": {"login": "rev-one"}}, "rev-one"),
        ("review_request_removed", {"requested_team": {"slug": "core-team"}}, "core-team"),
        ("synchronize", {"before": HEAD, "after": NEXT_HEAD}, NEXT_HEAD),
        ("synchronize", {}, HEAD),
        ("edited", {"changes": {"base": {"ref": {"from": "main"}}}}, "main"),
        ("edited", {"changes": {"body": {"from": "old"}}}, None),
        ("assigned", {"assignee": {"login": "dev-two"}}, "dev-two"),
        ("converted_to_draft", {}, None),
    ],
)
def test_each_action_names_what_it_changed(action: str, extra: dict[str, Any], detail: str | None) -> None:
    found = facts.read("pull_request", gh.pull_request(double(), pull(), action, 2000, sender="dev-two", **extra))
    assert found.pull_event is not None
    assert (found.pull_event.action, found.pull_event.detail, found.pull_event.actor_login) == (
        action,
        detail,
        "dev-two",
    )


def _without(payload: dict[str, Any], *path: str) -> dict[str, Any]:
    changed = copy.deepcopy(payload)
    item = changed
    for key in path[:-1]:
        item = item[key]
    del item[path[-1]]
    return changed


@pytest.mark.parametrize(
    ("path", "field", "kind", "object_id"),
    [
        (("pull_request", "id"), "pull_request.id", "delivery", None),
        (("pull_request", "number"), "pull_request.number", "pull", 1212),
        (("pull_request", "state"), "pull_request.state", "pull", 1212),
        (("pull_request", "updated_at"), "pull_request.updated_at", "pull", 1212),
        (("pull_request", "draft"), "pull_request.draft", "pull", 1212),
        (("pull_request", "head", "sha"), "pull_request.head.sha", "pull", 1212),
        (("pull_request", "base", "ref"), "pull_request.base.ref", "pull", 1212),
        (("pull_request", "created_at"), "pull_request.created_at", "pull", 1212),
        (("pull_request", "labels"), "pull_request.labels", "pull", 1212),
        (("repository", "updated_at"), "repository", "delivery", None),
    ],
)
def test_a_known_event_without_a_field_it_needs_names_the_field(
    path: tuple[str, ...], field: str, kind: str, object_id: int | None
) -> None:
    with pytest.raises(facts.Missing) as raised:
        facts.read("pull_request", _without(opened(), *path))
    assert (raised.value.field, raised.value.kind, raised.value.object_id) == (field, kind, object_id)


def test_a_label_out_of_form_is_a_missing_field_and_a_colour_out_of_form_is_none() -> None:
    payload = opened()
    payload["pull_request"]["labels"] = [{"name": "no-id"}]
    with pytest.raises(facts.Missing, match=r"^pull_request\.labels$"):
        facts.read("pull_request", payload)
    assert facts.label({"id": 3, "name": "x", "color": "zz00zz"}, 7) == facts.LabelFact(3, 7, "x", None, False)
    assert facts.label({"id": 3, "name": "x", "color": 7}, 7) == facts.LabelFact(3, 7, "x", None, False)
    assert facts.label({"id": 3, "name": ""}, 7) is None


def test_a_repository_is_kept_only_when_it_names_itself_completely() -> None:
    payload = opened()
    assert facts.repository(payload) is not None
    other = copy.deepcopy(payload)
    other["repository"]["owner"]["login"] = "another-owner"
    assert facts.repository(other) is None  # the name and the owner disagree
    for key in ("id", "full_name", "updated_at"):
        assert facts.repository(_without(payload, "repository", key)) is None
    unparsed = copy.deepcopy(payload)
    unparsed["repository"]["updated_at"] = "yesterday"
    assert facts.repository(unparsed) is None
    naive = copy.deepcopy(payload)
    naive["repository"]["updated_at"] = "2026-12-22T10:00:00"
    assert facts.repository(naive) is None
    deleted = facts.read("repository", gh.event_payload("repository", double(), "deleted"))
    assert deleted.repo is not None
    assert deleted.repo.deleted
    renamed = facts.read("repository", gh.event_payload("repository", double(), "renamed"))
    assert renamed.repo is not None
    assert not renamed.repo.deleted
    with pytest.raises(facts.Missing, match="repository"):
        facts.read("repository", _without(gh.event_payload("repository", double(), "edited"), "repository", "id"))


def test_every_other_event_and_action_is_skipped_by_its_name_and_keeps_its_repository() -> None:
    check = facts.read("check_run", gh.event_payload("check_run", double()))
    assert (check.skipped, check.repo is not None, check.pull) == ("check_run", True, None)
    unnamed = facts.read("installation", gh.event_payload("installation", double()))
    assert (unnamed.skipped, unnamed.repo) == ("installation", None)
    later = facts.read("push", gh.push(double(), "refs/heads/feature", HEAD, NEXT_HEAD, 3000))
    assert (later.skipped, later.repo is not None) == ("push", True)
    stacked = facts.read("pull_request", gh.pull_request(double(), pull(), "stacked", 2000))
    assert (stacked.skipped, stacked.pull) == ("pull_request.stacked", None)
    pinned = facts.read("issue_comment", gh.issue_comment(double(), 12, "pinned", 2000))
    assert pinned.skipped == "issue_comment.pinned"
    for odd in ("Opened", None, 7, "x" * 65):
        payload = opened()
        payload["action"] = odd
        assert facts.read("pull_request", payload).skipped == "pull_request.unknown"


def test_a_comment_gives_its_facts_the_digest_of_its_text_and_its_review_record() -> None:
    plain = facts.read(
        "issue_comment",
        gh.issue_comment(
            double(), 3, "created", 2500, pull=False, comment=9, body=f"Hello {MARKER}", user="dev-two", created=2400
        ),
    )
    comment = plain.comment
    assert comment is not None
    assert (comment.id, comment.number, comment.target, comment.deleted) == (9, 3, "issue", False)
    assert (comment.author_login, comment.created_at, comment.as_of) == ("dev-two", at(2400), at(2500))
    assert (comment.text_digest, comment.review) == (facts.digest(f"Hello {MARKER}"), None)
    second = review_text("second-no-defect.txt")
    reviewed = facts.read("issue_comment", gh.issue_comment(double(), 12, "created", 2500, comment=10, body=second))
    assert reviewed.comment is not None
    assert reviewed.comment.review == facts.ReviewFact(
        2, "4c1f0e6a9b2d3c5e7f8091a2b3c4d5e6f7a8b9c0", "no_defect", 0, "01a27476-3fa3-7a69-99dc-a9f86364b961", False
    )
    assert reviewed.comment.target == "pull"
    invalid = facts.read(
        "issue_comment", gh.issue_comment(double(), 12, "created", 2500, body=review_text("first-defects.txt"))
    )
    assert invalid.comment is not None
    assert invalid.comment.review is not None
    assert (invalid.comment.review.outcome, invalid.comment.review.defects) == ("invalid", None)
    gone = facts.read("issue_comment", gh.issue_comment(double(), 12, "deleted", 2600, body=second))
    assert gone.comment is not None
    assert (gone.comment.deleted, gone.comment.review) == (True, None)
    blank = facts.read("issue_comment", gh.issue_comment(double(), 12, "created", 2500))
    assert blank.comment is not None
    assert blank.comment.text_digest == facts.digest(None)


def test_a_comment_s_review_is_read_by_the_switch_finding_classes() -> None:
    """Review 1 of #2294 (D2): the mirror reads a comment's review as the hub's reader of pull requests reads it - with
    the switch `finding_classes` on, a Review 2 by its `merge_blockers` and one that names `blocks_merge` as
    invalid; off, the other way round - so the comparison with the core finds no difference the reading made."""
    counted = review_text("blockers-second-two.txt")
    flagged = review_text("second-no-defect.txt")

    def review(body: str, **named: bool) -> facts.ReviewFact | None:
        payload = gh.issue_comment(double(), 12, "created", 2500, comment=10, body=body)
        found = facts.read("issue_comment", payload, **named).comment
        assert found is not None
        return found.review

    head, number = "4c1f0e6a9b2d3c5e7f8091a2b3c4d5e6f7a8b9c0", "01a27476-3fa3-7a69-99dc-a9f86364b961"
    assert review(counted, classes=True) == facts.ReviewFact(2, head, "defects", 2, number, True)
    invalid = facts.ReviewFact(2, head, "invalid", None, None, None)
    assert review(flagged, classes=True) == invalid
    assert review(counted) == invalid
    assert review(counted, classes=False) == invalid
    assert review(flagged) == facts.ReviewFact(2, head, "no_defect", 0, number, False)


@pytest.mark.parametrize(
    ("path", "field"),
    [
        (("comment", "id"), "comment.id"),
        (("issue", "number"), "issue.number"),
        (("comment", "created_at"), "comment.created_at"),
        (("comment", "updated_at"), "comment.updated_at"),
    ],
)
def test_a_comment_without_a_field_it_needs_names_the_field(path: tuple[str, ...], field: str) -> None:
    payload = gh.issue_comment(double(), 12, "created", 2500, comment=9)
    with pytest.raises(facts.Missing) as raised:
        facts.read("issue_comment", _without(payload, *path))
    assert raised.value.field == field
    assert (raised.value.kind, raised.value.object_id) == (
        ("delivery", None) if field == "comment.id" else ("comment", 9)
    )


def test_a_label_event_gives_the_label_and_its_deletion() -> None:
    created = facts.read("label", gh.label(double(), "ready", "created", color="AABBCC"))
    assert created.label is None
    assert created.labels[0].name == "ready"
    assert created.labels[0].color == "aabbcc"
    deleted = facts.read("label", gh.label(double(), "ready", "deleted"))
    assert deleted.labels == ()
    assert deleted.label is not None
    assert deleted.label.deleted
    edited = facts.read("label", gh.label(double(), "ready", "edited", previous="old"))
    assert edited.label is not None
    assert not edited.label.deleted
    payload = gh.label(double(), "ready", "created")
    del payload["label"]["id"]
    with pytest.raises(facts.Missing, match="label"):
        facts.read("label", payload)


@pytest.mark.parametrize("edge", ["0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-12:00"])
def test_a_time_outside_python_s_range_is_no_time(edge: str) -> None:
    assert facts._time(edge) is None
    payload = opened()
    payload["pull_request"]["updated_at"] = edge
    with pytest.raises(facts.Missing, match=r"^pull_request\.updated_at$"):
        facts.read("pull_request", payload)


def test_a_merge_time_alone_names_a_merge_and_only_a_merge_keeps_its_commit() -> None:
    payload = opened()
    payload["pull_request"].update({"merged": False, "merged_at": "1970-01-01T01:00:00Z", "merge_commit_sha": "E" * 40})
    found = facts.read("pull_request", payload).pull
    assert found is not None
    assert (found.merged, found.merge_sha) == (True, None)  # GitHub's test merge commit of an open pull request
    payload["pull_request"].update({"merged": True})
    merged = facts.read("pull_request", payload).pull
    assert merged is not None
    assert merged.merge_sha == "e" * 40
    payload["pull_request"].update({"merged": None, "merged_at": None})
    plain = facts.read("pull_request", payload).pull
    assert plain is not None
    assert (plain.merged, plain.merge_sha) == (False, None)


def test_a_sha_is_kept_in_lower_case_and_only_in_its_two_lengths() -> None:
    assert facts._sha("ABCDEF" + "0" * 34) == "abcdef" + "0" * 34
    assert facts._sha("A" * 64) == "a" * 64
    for odd in ("a" * 39, "a" * 41, "a" * 63, "g" * 40, None, 7):
        assert facts._sha(odd) is None
    payload = opened()
    payload["pull_request"]["head"]["sha"] = "C" * 40
    found = facts.read("pull_request", payload).pull
    assert found is not None
    assert found.head_sha == "c" * 40


@pytest.mark.parametrize(
    ("value", "kept"),
    [(0, None), (1, 1), (2**63 - 1, 2**63 - 1), (2**63, None), (-1, None), (True, None), ("1", None)],
)
def test_the_bounds_of_an_id(value: object, kept: int | None) -> None:
    assert facts._id(value) == kept


@pytest.mark.parametrize(
    ("value", "kept"),
    [(0, None), (1, 1), (2**31 - 1, 2**31 - 1), (2**31, None), (False, None), (1.0, None)],
)
def test_the_bounds_of_a_number(value: object, kept: int | None) -> None:
    assert facts._number(value) == kept


def test_the_bounds_of_a_text_a_login_and_a_colour() -> None:
    assert facts._text("x" * 255) == "x" * 255
    assert facts._text("x" * 256) is None
    assert facts._text("ä" * 127) == "ä" * 127  # 254 bytes
    assert facts._text("ä" * 128) is None  # 256 bytes: the bound is UTF-8 bytes
    assert facts._text("") is None
    assert facts._text(5) is None
    assert facts._text("x" * 100, 100) == "x" * 100
    assert facts._text("x" * 101, 100) is None
    payload = opened(user="u" * 100)
    found = facts.read("pull_request", payload).pull
    assert found is not None
    assert found.author_login == "u" * 100
    long_login = opened()
    long_login["pull_request"]["user"]["login"] = "u" * 101
    found = facts.read("pull_request", long_login).pull
    assert found is not None
    assert found.author_login is None
    for colour, kept in (("ABCDEF", "abcdef"), ("abcde", None), ("abcdeff", None), ("", None)):
        assert facts.label({"id": 3, "name": "x", "color": colour}, 7) == facts.LabelFact(3, 7, "x", kept, False)


def test_the_repository_names_its_settings() -> None:
    payload = opened()
    payload["repository"].update({"private": True, "fork": True, "archived": True, "default_branch": "trunk"})
    found = facts.repository(payload)
    assert found is not None
    assert (found.private, found.fork, found.archived, found.default_ref) == (True, True, True, "trunk")
    payload["repository"].update({"private": "yes", "fork": 1, "archived": None, "default_branch": ""})
    odd = facts.repository(payload)
    assert odd is not None
    assert (odd.private, odd.fork, odd.archived, odd.default_ref) == (False, False, False, None)


@pytest.mark.parametrize(
    ("action", "extra", "detail"),
    [
        (
            "review_requested",
            {"requested_reviewer": {"login": "rev-one"}, "requested_team": {"slug": "core-team"}},
            "rev-one",
        ),
        ("review_requested", {"requested_reviewer": None, "requested_team": {"slug": "core-team"}}, "core-team"),
        ("review_request_removed", {"requested_reviewer": {"login": "rev-two"}}, "rev-two"),
        ("unassigned", {"assignee": {"login": "dev-three"}}, "dev-three"),
        ("unlabeled", {"label": {"id": 5, "name": "x" * 256}}, None),
        ("closed", {"assignee": {"login": "dev-three"}}, None),
    ],
)
def test_the_reviewer_comes_before_the_team_and_every_other_action_names_its_own(
    action: str, extra: dict[str, Any], detail: str | None
) -> None:
    found = facts.read("pull_request", gh.pull_request(double(), pull(), action, 2000, **extra))
    assert found.pull_event is not None
    assert found.pull_event.detail == detail


def test_a_delivery_names_its_object_and_repository_as_far_as_they_can_be_read() -> None:
    assert facts.named("pull_request", opened()) == ("pull", 1212, 7)
    comment = gh.issue_comment(double(), 12, "created", 2500, comment=9)
    assert facts.named("issue_comment", comment) == ("comment", 9, 7)
    assert facts.named("label", gh.label(double(), "ready", "edited")) == (
        "label",
        gh.label_object(double(), "ready")["id"],
        7,
    )
    assert facts.named("repository", gh.event_payload("repository", double(), "edited")) == ("repository", 7, 7)
    assert facts.named("check_run", gh.event_payload("check_run", double())) == ("delivery", None, 7)
    assert facts.named("pull_request", _without(opened(), "pull_request", "id")) == ("delivery", None, 7)
    assert facts.named("pull_request", {"pull_request": {"id": True}}) == ("delivery", None, None)


def test_the_digest_of_a_fact_leaves_out_its_time() -> None:
    first = facts.read("pull_request", opened()).pull
    later = facts.read("pull_request", gh.pull_request(double(), pull(), "edited", 9000)).pull
    assert first is not None
    assert later is not None
    assert first.as_of != later.as_of
    assert facts.fact_digest(first) == facts.fact_digest(later)
    assert facts.fact_digest(first) != facts.fact_digest(facts.read("pull_request", opened(draft=True)).pull)
    assert facts.digest(at(0), b"\x01", (1, 2)) == facts.digest(at(0).isoformat(), "01", [1, 2])
