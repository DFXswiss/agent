"""U-HUB-github-echo (ADR-2032 package S1b, signal 4 of section 5.1 of `github-request-inventory.md`): the echo of the
hub's own writes, matched in memory and measured in comparison only.

Every rule of `agent_hub.github_echo` without a database: which request is a write, of which family, and what its
echo must name (`classify`); what a delivery names (`keys_of`) and when two deliveries are copies of one (`identity`);
the outcome of each write (echoed, late, missing, unhooked, unseen, none) on the relay's frontier; a foreign delivery
on the same object that settles nothing; the bounds, the switch, the failures and the lines of the textfile. The
relay's hand-over and the clients of the exits are tested against a hub in `monitoring/test_github_echo_relay.py`.
"""

from __future__ import annotations

import json
import weakref
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from agent_hub import github_echo
from agent_hub.github_echo import (
    COMMENT,
    DROPPED_NAME,
    ECHOED,
    FAILURES_NAME,
    LATE,
    MISSING,
    NONE,
    OPEN_NAME,
    OVERDUE_NAME,
    SECONDS_NAME,
    UNHOOKED,
    UNSEEN,
    WRITES_NAME,
    Arrival,
    Echo,
    Write,
    arrival_of,
    classify,
    identity,
    keys_of,
)

T0 = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
SHA = "A" * 40
LOW = SHA.lower()
REPO = "/repos/DFX-Org/Agent"
R = "dfx-org/agent"


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def body(value: object) -> bytes:
    return json.dumps(value).encode()


READY_QUERY = "mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id}) { clientMutationId } }"
DRAFT_QUERY = READY_QUERY.replace("markPullRequestReadyForReview", "convertPullRequestToDraft")


@pytest.mark.parametrize(
    ("method", "path", "content", "answer", "expected"),
    [
        ("GET", REPO + "/pulls/5", b"", None, None),
        ("POST", "/app/installations/7/access_tokens", b"", None, None),
        ("POST", "/app", b"", None, None),
        ("POST", "/graphql", body({"query": "query { viewer { login } }"}), None, None),
        ("POST", "/graphql", b"mutation but no JSON", None, None),
        ("POST", "/graphql", body({"query": 1, "x": "mutation"}), None, None),
        ("POST", "/graphql", body({"query": "a mutation without a field"}), None, None),
        (
            "POST",
            "/graphql",
            body({"query": READY_QUERY, "variables": {"id": "PR_1"}}),
            None,
            Write("ready", None, ("node:PR_1",)),
        ),
        (
            "POST",
            "/api/v3/graphql",
            body({"query": DRAFT_QUERY, "variables": {"id": "PR_2"}}),
            None,
            Write("draft", None, ("node:PR_2",)),
        ),
        ("POST", "/graphql", body({"query": READY_QUERY, "variables": {}}), None, Write("other")),
        (
            "POST",
            "/graphql",
            body({"query": "mutation($id: ID!) { dequeuePullRequest(input: {id: $id}) { x } }"}),
            None,
            Write("queue"),
        ),
        ("POST", "/graphql", body({"query": "mutation { addStar(input: {}) { x } }"}), None, Write("other")),
        ("PATCH", "/graphql", b"", None, Write("other")),
        ("PUT", "/user/starred/o/r", b"", None, Write("other")),
        ("POST", REPO + "/issues/5/comments", body({"body": "x"}), body({"id": 7}), Write("comment", R, ("id:7",))),
        ("POST", REPO + "/issues/5/comments", body({"body": "x"}), b"not json", Write("comment", R, ("#5",))),
        (
            "POST",
            REPO + "/issues/5/labels",
            body({"labels": ["CI", {"name": "x"}, 3, ""]}),
            None,
            Write("labels", R, ("labeled:#5:ci", "labeled:#5:x")),
        ),
        ("PUT", REPO + "/issues/5/labels", body({"labels": ["ci"]}), None, Write("labels", R, ("labeled:#5:ci",))),
        ("POST", REPO + "/issues/5/labels", b"", None, Write("other", R)),
        ("DELETE", REPO + "/issues/5/labels/a%20b", b"", None, Write("labels", R, ("unlabeled:#5:a b",))),
        # the raw path, decoded once: a `/` inside the name, and a `%` that stays
        ("DELETE", REPO + "/issues/5/labels/Area%2FHub", b"", None, Write("labels", R, ("unlabeled:#5:area/hub",))),
        ("DELETE", REPO + "/issues/5/labels/a%2520b", b"", None, Write("labels", R, ("unlabeled:#5:a%20b",))),
        ("DELETE", REPO + "/issues/5/labels", b"", None, Write("other", R)),
        ("PATCH", REPO + "/pulls/5", body({"title": "t"}), None, Write("text", R, ("edited:#5",))),
        (
            "PATCH",
            REPO + "/issues/6",
            body({"state": "closed", "labels": []}),
            None,
            Write("text", R, ("closed:#6", "labels:#6")),
        ),
        (
            "PATCH",
            REPO + "/issues/6",
            body({"state": "open", "body": "b"}),
            None,
            Write("text", R, ("edited:#6", "reopened:#6")),
        ),
        ("PATCH", REPO + "/issues/6", body({"state": "x"}), None, Write("other", R)),
        ("PATCH", REPO + "/pulls/5", b"", None, Write("other", R)),
        ("PUT", REPO + "/pulls/5/merge", b"", None, Write("merge", R, ("#5",))),
        ("POST", REPO + "/statuses/" + SHA, body({"context": "ci"}), body({"id": 9}), Write("status", R, ("id:9",))),
        ("POST", REPO + "/statuses/" + SHA, body({"context": "ci"}), None, Write("status", R, (f"{LOW}:ci",))),
        ("POST", REPO + "/statuses/" + SHA, body({"state": "success"}), None, Write("status", R, (f"{LOW}:default",))),
        ("PATCH", REPO + "/check-runs/77", b"", None, Write("check_run", R, ("id:77",))),
        (
            "POST",
            REPO + "/check-runs",
            body({"head_sha": SHA, "name": "b"}),
            body({"id": 8}),
            Write("check_run", R, ("id:8",)),
        ),
        (
            "POST",
            REPO + "/check-runs",
            body({"head_sha": SHA, "name": "b"}),
            None,
            Write("check_run", R, (f"sha:{LOW}:b",)),
        ),
        ("POST", REPO + "/check-runs", body({"head_sha": SHA}), None, Write("other", R)),
        (
            "POST",
            REPO + "/actions/workflows/ci.yml/dispatches",
            body({"ref": "refs/heads/dev"}),
            None,
            Write("dispatch", R, ("ci.yml@dev",)),
        ),
        (
            "POST",
            REPO + "/actions/workflows/7/dispatches",
            body({"ref": "main"}),
            None,
            Write("dispatch", R, ("7@main",)),
        ),
        ("POST", REPO + "/actions/workflows/ci.yml/dispatches", b"", None, Write("other", R)),
        ("POST", REPO + "/actions/runs/9/cancel", b"", None, Write("run", R, ("9:cancelled",))),
        ("POST", REPO + "/actions/runs/9/rerun", b"", None, Write("run", R, ("9:requested",))),
        ("POST", REPO + "/actions/runs/9/rerun-failed-jobs", b"", None, Write("run", R, ("9:requested",))),
        ("POST", REPO + "/actions/runs/9/approve", b"", None, Write("run", R, ("9:requested",))),
        ("PATCH", REPO + "/git/refs/heads/x", body({"sha": SHA}), None, Write("ref", R, (f"refs/heads/x@{LOW}",))),
        ("PATCH", REPO + "/git/refs/heads/x", b"", None, Write("other", R)),
        ("DELETE", REPO + "/git/refs/heads/x", b"", None, Write("ref", R, ("refs/heads/x@deleted",))),
        (
            "POST",
            REPO + "/git/refs",
            body({"ref": "refs/heads/y", "sha": SHA}),
            None,
            Write("ref", R, (f"refs/heads/y@{LOW}",)),
        ),
        ("POST", REPO + "/git/refs", body([1]), None, Write("other", R)),
        ("POST", REPO + "/git/trees", b"", None, Write("git", R)),
        ("POST", REPO + "/git/blobs", b"", None, Write("git", R)),
        ("DELETE", REPO + "/issues/5/comments", b"", None, Write("other", R)),
        ("POST", REPO + "/pulls", b"", None, Write("other", R)),
        ("POST", REPO, b"", None, Write("other", R)),
    ],
)
def test_a_request_is_a_write_of_its_family_named_by_what_its_echo_names(
    method: str, path: str, content: bytes, answer: bytes | None, expected: Write | None
) -> None:
    assert classify(method, path, content, answer) == expected


def pull(action: str, **item: Any) -> dict[str, Any]:
    return {"action": action, "pull_request": {"number": 5, "node_id": "PR_1", **item}}


def flow(**extra: Any) -> dict[str, Any]:
    return {"workflow_run": {"id": 9, "path": ".github/workflows/ci.yml", "workflow_id": 3, **extra}}


@pytest.mark.parametrize(
    ("event", "action", "payload", "expected"),
    [
        (
            "issue_comment",
            "created",
            {"comment": {"id": 3}, "issue": {"number": 5}},
            [("comment", "id:3"), ("comment", "#5")],
        ),
        ("issue_comment", "created", {"issue": {"number": 5}}, [("comment", "#5")]),
        ("issue_comment", "edited", {"comment": {"id": 3}, "issue": {"number": 5}}, []),
        ("issue_comment", "created", {"issue": {"number": True}}, []),
        (
            "pull_request",
            "labeled",
            {**pull("labeled"), "label": {"name": "ci"}},
            [("text", "labels:#5"), ("labels", "labeled:#5:ci")],
        ),
        ("pull_request", "unlabeled", pull("unlabeled"), [("text", "labels:#5")]),
        ("pull_request", "edited", pull("edited"), [("text", "edited:#5")]),
        ("pull_request", "closed", pull("closed", merged=True), [("merge", "#5")]),
        ("pull_request", "closed", pull("closed", merged=False), [("text", "closed:#5")]),
        ("pull_request", "reopened", pull("reopened"), [("text", "reopened:#5")]),
        ("pull_request", "ready_for_review", pull("ready_for_review"), [("ready", "node:PR_1")]),
        ("pull_request", "converted_to_draft", pull("converted_to_draft"), [("draft", "node:PR_1")]),
        ("pull_request", "ready_for_review", {"pull_request": {"number": 5}}, []),
        ("pull_request", "opened", pull("opened"), []),
        ("pull_request", "edited", {"number": 8, "pull_request": {}}, [("text", "edited:#8")]),
        (
            "issues",
            "labeled",
            {"issue": {"number": 6}, "label": {"name": "x"}},
            [("text", "labels:#6"), ("labels", "labeled:#6:x")],
        ),
        ("issues", "closed", {"issue": {"number": 6, "merged": True, "node_id": "I_1"}}, [("text", "closed:#6")]),
        ("issues", "edited", {"issue": "x"}, []),
        ("push", None, {"ref": "refs/heads/x", "after": SHA}, [("ref", f"refs/heads/x@{LOW}")]),
        ("push", None, {"ref": "refs/heads/x", "after": "0" * 40, "deleted": True}, [("ref", "refs/heads/x@deleted")]),
        ("push", None, {"ref": "refs/heads/x"}, []),
        ("push", None, {"after": SHA}, []),
        ("status", None, {"id": 9, "sha": SHA, "context": "ci"}, [("status", "id:9"), ("status", f"{LOW}:ci")]),
        ("status", None, {"sha": SHA, "context": "ci"}, [("status", f"{LOW}:ci")]),
        ("status", None, {"id": 9, "sha": SHA}, [("status", "id:9")]),
        ("status", None, {"sha": ""}, []),
        (
            "check_run",
            "created",
            {"check_run": {"id": 77, "head_sha": SHA, "name": "b"}},
            [("check_run", "id:77"), ("check_run", f"sha:{LOW}:b")],
        ),
        ("check_run", "created", {"check_run": {"id": 77, "head_sha": SHA}}, [("check_run", "id:77")]),
        ("check_run", "completed", {"check_run": {"id": 0}}, []),
        (
            "workflow_run",
            "requested",
            flow(event="workflow_dispatch", head_branch="dev"),
            [("run", "9:requested"), ("dispatch", "ci.yml@dev"), ("dispatch", "3@dev")],
        ),
        ("workflow_run", "requested", flow(event="push", head_branch="dev"), [("run", "9:requested")]),
        ("workflow_run", "requested", flow(event="workflow_dispatch"), [("run", "9:requested")]),
        ("workflow_run", "completed", flow(conclusion="cancelled"), [("run", "9:cancelled")]),
        ("workflow_run", "completed", flow(conclusion="success"), []),
        ("workflow_run", "requested", {"workflow_run": {"event": "workflow_dispatch", "head_branch": "dev"}}, []),
        ("star", "created", {}, []),
    ],
)
def test_a_delivery_names_the_writes_it_may_echo(
    event: str, action: str | None, payload: dict[str, Any], expected: list[tuple[str, str]]
) -> None:
    found = keys_of(event, action, R, payload)
    assert [(family, key) for family, _repo, key in found] == expected
    # a node of GraphQL is keyed without its repository, every other key with it
    repos = ["" if key.startswith("node:") else R for _family, key in expected]
    assert [repo for _family, repo, _key in found] == repos


@pytest.mark.parametrize(
    ("event", "action", "payload", "expected"),
    [
        ("push", None, {"ref": "refs/heads/x", "before": "b", "after": "a"}, "push:None:refs/heads/x:b:a"),
        ("push", None, {"after": "a"}, None),
        ("status", None, {"id": 9, "state": "success", "updated_at": "t"}, "status:None:9:success:t"),
        ("status", None, {"id": True}, None),
        ("issue_comment", "created", {"comment": {"id": "c3", "updated_at": "t"}}, "issue_comment:created:c3:t"),
        (
            "pull_request",
            "labeled",
            {**pull("labeled", id=1, updated_at="t"), "label": {"name": "ci"}},
            "pull_request:labeled:1:t:ci",
        ),
        ("pull_request", "edited", pull("edited"), None),
        ("issues", "closed", {"issue": {"id": 6, "updated_at": "t"}}, "issues:closed:6:t:None"),
        (
            "check_run",
            "completed",
            {"check_run": {"id": 7, "status": "completed"}},
            "check_run:completed:7:completed:None:None:None",
        ),
        (
            "workflow_run",
            "requested",
            {"workflow_run": {"id": 9, "run_attempt": 2}},
            "workflow_run:requested:9:2:None:None",
        ),
        ("star", "created", {"id": 1}, None),
    ],
)
def test_two_copies_of_a_delivery_have_one_identity(
    event: str, action: str | None, payload: dict[str, Any], expected: str | None
) -> None:
    assert identity(event, action, payload) == expected


def test_a_delivery_without_a_repository_keys_its_writes_without_one() -> None:
    payload = {"ref": "r", "after": "a"}
    assert keys_of("push", None, None, payload) == (("ref", "", "r@a"),)
    assert arrival_of("push", None, None, payload, T0) == Arrival(None, T0, (("ref", "", "r@a"),), "push:None:r:None:a")
    assert arrival_of("status", None, R, {}, T0) == Arrival("dfx-org", T0, (), None)
    sent = arrival_of("status", None, R, {"sender": {"login": "DFX-Agent[bot]"}}, T0)
    assert sent.sender == "dfx-agent[bot]"
    assert arrival_of("status", None, R, {"sender": {"id": 1}}, T0).sender is None


SEQS: weakref.WeakKeyDictionary[Echo, int] = weakref.WeakKeyDictionary()


def echo() -> Echo:
    found = Echo(clock=lambda: T0)
    found.switch(True)
    return found


def heard(
    found: Echo,
    seconds: float,
    *keys: tuple[str, str, str],
    owner: str | None = "dfx-org",
    same: str | None = None,
    seq: int | None = None,
    sender: str | None = None,
) -> None:
    """A delivery stored at `seconds`, the next `seq` of `found` unless one is named; `same` is its identity, `sender`
    the login of the account that acted."""
    number = SEQS.get(found, 0) + 1 if seq is None else seq
    SEQS[found] = number
    found.arrived(number, at(seconds), Arrival(owner, at(seconds), keys, same, sender))


COMMENT_5 = Write(COMMENT, R, ("id:5",))
KEY_5 = COMMENT_5.matches[0]


def test_off_nothing_is_recorded_and_no_line_is_written() -> None:
    found = Echo(clock=lambda: T0)
    assert found.started() is None
    found.record("dfx_app", COMMENT_5, T0)
    heard(found, 1, KEY_5)
    found.judge(at(1000), caught_up=True)
    assert (found.writes(), found.open_count(), found.lines()) == ({}, 0, [])
    found.switch(True)
    assert found.started() == T0
    found.record("dfx_app", COMMENT_5, T0)
    assert found.open_count() == 1
    found.switch(False)  # off drops the open writes and every figure
    found.switch(True)
    assert (found.writes(), found.open_count()) == ({}, 0)


def test_an_echo_within_the_bound_is_echoed_and_after_it_late() -> None:
    found = echo()
    found.record("merge_writer", COMMENT_5, T0)
    found.record("merge_writer", COMMENT_5, at(1))
    heard(found, 3, KEY_5)  # the write sent first
    heard(found, 90, KEY_5)
    heard(found, 91, KEY_5)  # nothing more is open
    assert found.writes() == {("merge_writer", COMMENT, ECHOED): 1, ("merge_writer", COMMENT, LATE): 1}
    assert found.open_count() == 0
    lines = found.lines()
    assert f'{SECONDS_NAME}_bucket{{family="comment",le="2"}} 0' in lines
    assert f'{SECONDS_NAME}_bucket{{family="comment",le="5"}} 1' in lines
    assert f'{SECONDS_NAME}_bucket{{family="comment",le="120"}} 2' in lines
    assert f'{SECONDS_NAME}_bucket{{family="comment",le="+Inf"}} 2' in lines
    assert f'{SECONDS_NAME}_sum{{family="comment"}} 92.0' in lines
    assert f'{SECONDS_NAME}_count{{family="comment"}} 2' in lines
    # the bound itself is still on time, a moment after it is late
    edge = echo()
    edge.record("dfx_app", COMMENT_5, T0)
    edge.record("dfx_app", COMMENT_5, T0)
    heard(edge, github_echo.MISSING_SECONDS, KEY_5)
    heard(edge, github_echo.MISSING_SECONDS + 0.001, KEY_5)
    assert edge.writes() == {("dfx_app", COMMENT, ECHOED): 1, ("dfx_app", COMMENT, LATE): 1}


def foreign(found: Echo, write: Write, *keys: tuple[str, str, str]) -> None:
    """`write` is open, a foreign delivery on the same object settles nothing, and its own delivery settles it."""
    found.record("dfx_app", write, T0)
    heard(found, 1, *keys)
    assert (found.open_count(), found.writes()) == (1, {}), write


@pytest.mark.parametrize(
    ("write", "foreign_keys", "own_keys"),
    [
        # another actor's comment on the same number; the write is known by the ID of its answer
        (
            classify("POST", REPO + "/issues/5/comments", b"{}", body({"id": 7})),
            keys_of("issue_comment", "created", R, {"comment": {"id": 8}, "issue": {"number": 5}}),
            keys_of("issue_comment", "created", R, {"comment": {"id": 7}, "issue": {"number": 5}}),
        ),
        # a status of another context on the same commit
        (
            classify("POST", REPO + "/statuses/" + SHA, body({"context": "ci"}), None),
            keys_of("status", None, R, {"id": 1, "sha": SHA, "context": "other"}),
            keys_of("status", None, R, {"id": 2, "sha": SHA, "context": "ci"}),
        ),
        # another status with the same context, when the answer named the write's own ID
        (
            classify("POST", REPO + "/statuses/" + SHA, body({"context": "ci"}), body({"id": 9})),
            keys_of("status", None, R, {"id": 1, "sha": SHA, "context": "ci"}),
            keys_of("status", None, R, {"id": 9, "sha": SHA, "context": "ci"}),
        ),
        # another App's check run on the head commit
        (
            classify("POST", REPO + "/check-runs", body({"head_sha": SHA, "name": "b"}), body({"id": 8})),
            keys_of("check_run", "created", R, {"check_run": {"id": 70, "head_sha": SHA, "name": "lint"}}),
            keys_of("check_run", "created", R, {"check_run": {"id": 8, "head_sha": SHA, "name": "b"}}),
        ),
        # a run of the same workflow that a push started
        (
            classify("POST", REPO + "/actions/workflows/ci.yml/dispatches", body({"ref": "dev"}), None),
            keys_of("workflow_run", "requested", R, flow(event="push", head_branch="dev")),
            keys_of("workflow_run", "requested", R, flow(event="workflow_dispatch", head_branch="dev")),
        ),
        # a label delivery for a text change that carried no labels
        (
            classify("PATCH", REPO + "/pulls/5", body({"title": "t"}), None),
            keys_of("pull_request", "labeled", R, {**pull("labeled"), "label": {"name": "ci"}}),
            keys_of("pull_request", "edited", R, pull("edited")),
        ),
        # a merge is no closing text change
        (
            classify("PATCH", REPO + "/pulls/5", body({"state": "closed"}), None),
            keys_of("pull_request", "closed", R, pull("closed", merged=True)),
            keys_of("pull_request", "closed", R, pull("closed", merged=False)),
        ),
        # another label on the same pull request
        (
            classify("POST", REPO + "/issues/5/labels", body({"labels": ["ci"]}), None),
            keys_of("pull_request", "labeled", R, {**pull("labeled"), "label": {"name": "other"}}),
            keys_of("pull_request", "labeled", R, {**pull("labeled"), "label": {"name": "ci"}}),
        ),
        # a push of another commit to the same branch
        (
            classify("PATCH", REPO + "/git/refs/heads/x", body({"sha": SHA}), None),
            keys_of("push", None, R, {"ref": "refs/heads/x", "after": "b" * 40}),
            keys_of("push", None, R, {"ref": "refs/heads/x", "after": SHA}),
        ),
        # the run's own end is no cancel
        (
            classify("POST", REPO + "/actions/runs/9/cancel", b"", None),
            keys_of("workflow_run", "completed", R, flow(conclusion="failure")),
            keys_of("workflow_run", "completed", R, flow(conclusion="cancelled")),
        ),
    ],
)
def test_a_foreign_delivery_on_the_same_object_settles_nothing(
    write: Write | None, foreign_keys: tuple[tuple[str, str, str], ...], own_keys: tuple[tuple[str, str, str], ...]
) -> None:
    assert write is not None
    found = echo()
    foreign(found, write, *foreign_keys)
    heard(found, 2, *own_keys)
    assert found.writes() == {("dfx_app", write.family, ECHOED): 1}


def test_a_label_settles_a_text_change_only_when_it_carried_labels() -> None:
    found = echo()
    text = classify("PATCH", REPO + "/pulls/5", body({"title": "t", "labels": ["ci"]}), None)
    label = classify("POST", REPO + "/issues/5/labels", body({"labels": ["ci"]}), None)
    assert text is not None
    assert label is not None
    found.record("dfx_app", text, T0)
    found.record("dfx_app", label, at(1))
    # one delivery settles one write of each of its keys: the label and the text change that carried labels
    heard(found, 2, *keys_of("pull_request", "labeled", R, {**pull("labeled"), "label": {"name": "ci"}}))
    assert found.writes() == {("dfx_app", "text", ECHOED): 1, ("dfx_app", "labels", ECHOED): 1}
    # the text change is settled once: its other key now finds nothing open and waits
    heard(found, 3, *keys_of("pull_request", "edited", R, pull("edited")))
    assert found.open_count() == 0


def test_a_second_copy_of_a_delivery_settles_nothing_more() -> None:
    found = echo()
    found.record("dfx_app", COMMENT_5, T0)
    found.record("dfx_app", COMMENT_5, T0)
    heard(found, 1, KEY_5, same="issue_comment:created:5:t")
    heard(found, 2, KEY_5, same="issue_comment:created:5:t")  # the same delivery through the other hook
    assert (found.writes(), found.open_count()) == ({("dfx_app", COMMENT, ECHOED): 1}, 1)
    heard(found, 3, KEY_5)  # a delivery without an identity is never a copy
    assert found.open_count() == 0


def test_a_delivery_settles_the_write_sent_first_whatever_order_their_answers_came_in() -> None:
    found = echo()
    later = Write(COMMENT, R, ("#5",))
    found.record("dfx_app", later, at(10))  # sent at 10, answered first
    found.record("merge_writer", later, at(5))  # sent at 5, answered after it
    heard(found, 7, *later.matches)
    assert found.writes() == {("merge_writer", COMMENT, ECHOED): 1}
    heard(found, 12, *later.matches)
    assert found.writes() == {("merge_writer", COMMENT, ECHOED): 1, ("dfx_app", COMMENT, ECHOED): 1}
    # both sent before the delivery: the one sent first is settled, though its answer came second
    both = echo()
    both.record("dfx_app", later, at(10))
    both.record("merge_writer", later, at(5))
    heard(both, 12, *later.matches)
    assert both.writes() == {("merge_writer", COMMENT, ECHOED): 1}


def test_a_decided_write_leaves_by_its_identity() -> None:
    found = echo()
    found.record("dfx_app", COMMENT_5, T0)
    found.record("dfx_app", COMMENT_5, at(200))  # equal in every field but its time
    heard(found, 1)
    found.judge(at(301), caught_up=True)
    assert found.writes() == {("dfx_app", COMMENT, MISSING): 1}
    heard(found, 302, KEY_5)
    assert found.writes() == {("dfx_app", COMMENT, MISSING): 1, ("dfx_app", COMMENT, LATE): 1}


def test_a_delivery_stored_before_the_write_was_sent_echoes_nothing() -> None:
    found = echo()
    heard(found, -5, KEY_5)
    found.record("dfx_app", COMMENT_5, T0)
    assert found.open_count() == 1
    six = Write(COMMENT, R, ("id:6",))
    found.record("dfx_app", six, at(10))
    heard(found, 5, *six.matches)  # stored before that write was sent
    assert (found.open_count(), found.writes()) == (2, {})


def test_bounds_at_exactly_their_value() -> None:
    # a delivery stored at the very time of the send echoes it, waiting or not
    found = echo()
    heard(found, 0, KEY_5)
    found.record("dfx_app", COMMENT_5, T0)
    found.record("dfx_app", COMMENT_5, at(1))
    heard(found, 1, KEY_5)
    assert found.writes() == {("dfx_app", COMMENT, ECHOED): 2}
    # an owner heard of exactly `HOOKED_SECONDS` before the frontier is still hooked
    hooked = echo()
    heard(hooked, 0)
    frontier = github_echo.HOOKED_SECONDS
    hooked.record("dfx_app", COMMENT_5, at(frontier - github_echo.MAX_AGE_SECONDS - 1))
    hooked.judge(at(frontier), caught_up=True)
    assert hooked.writes() == {("dfx_app", COMMENT, MISSING): 1}
    # a delivery waits exactly `EARLY_SECONDS`
    waiting = echo()
    heard(waiting, 0, KEY_5)
    waiting.judge(at(github_echo.EARLY_SECONDS), caught_up=True)
    waiting.record("dfx_app", COMMENT_5, T0)
    assert waiting.writes() == {("dfx_app", COMMENT, ECHOED): 1}
    # a write is overdue only beyond `MISSING_SECONDS`
    overdue = echo()
    overdue.record("dfx_app", COMMENT_5, T0)
    overdue.judge(at(github_echo.MISSING_SECONDS), caught_up=True)
    assert f'{OVERDUE_NAME}{{family="comment"}} 0' in overdue.lines()
    overdue.judge(at(github_echo.MISSING_SECONDS + 0.001), caught_up=True)
    assert f'{OVERDUE_NAME}{{family="comment"}} 1' in overdue.lines()


def test_an_older_arrival_never_moves_the_frontier_back() -> None:
    found = echo()
    found.record("dfx_app", COMMENT_5, at(-250))
    heard(found, 100)
    heard(found, 10)
    found.judge(at(0), caught_up=False)  # the frontier is the newest arrival, 100
    assert found.writes() == {("dfx_app", COMMENT, MISSING): 1}


def test_a_write_without_its_echo_is_missing_or_unhooked_on_the_relay_s_frontier() -> None:
    found = echo()
    found.record("dfx_app", COMMENT_5, T0)
    found.record("dfx_app", COMMENT_5, at(1))
    found.record("dfx_app", Write(COMMENT, "other-org/x", ("#1",)), at(2))
    found.record("dfx_app", Write("ready", None, ("node:PR_1",)), at(3))
    heard(found, 4)
    found.judge(at(200), caught_up=False)  # the relay's frontier is the newest arrival: nothing is decided yet
    assert found.writes() == {}
    assert f'{OVERDUE_NAME}{{family="comment"}} 0' in found.lines()
    found.judge(at(100), caught_up=True)  # a caught-up pass moves the frontier: overdue, not decided
    lines = found.lines()
    assert f'{OVERDUE_NAME}{{family="comment"}} 3' in lines
    assert f'{OVERDUE_NAME}{{family="ready"}} 1' in lines
    found.judge(at(303), caught_up=True)  # the write at 3 s is still inside its window
    assert len([key for key, n in found.writes().items() if n]) == 2
    found.judge(at(304), caught_up=True)
    assert found.writes() == {
        ("dfx_app", COMMENT, MISSING): 2,  # its owner sent a delivery: hooked
        ("dfx_app", COMMENT, UNHOOKED): 1,  # an owner heard of never
        ("dfx_app", "ready", MISSING): 1,  # a node names no owner: the hub writes only what it reads
    }
    assert found.open_count() == 0


def test_an_owner_heard_of_too_long_ago_is_unhooked() -> None:
    found = echo()
    heard(found, 0)
    later = github_echo.HOOKED_SECONDS + 10
    found.record("dfx_app", COMMENT_5, at(later))
    found.judge(at(later + 301), caught_up=True)
    assert found.writes() == {("dfx_app", COMMENT, UNHOOKED): 1}


def test_deliveries_another_hub_process_relayed_make_the_writes_before_them_unseen() -> None:
    found = echo()
    heard(found, 0, seq=1)
    found.record("dfx_app", COMMENT_5, at(1))
    found.record("dfx_app", Write(COMMENT, R, ("id:6",)), at(2))
    found.record("dfx_app", Write(COMMENT, R, ("id:7",)), at(20))
    found.record("dfx_app", Write(COMMENT, R, ("id:8",)), at(10))  # sent at the very time of the next delivery
    heard(found, 5, seq=2)  # the next seq: nothing missed
    assert found.open_count() == 4
    heard(found, 10, KEY_5, seq=9)  # 3 to 8 went to another process; this one still settles its own write
    assert found.writes() == {("dfx_app", COMMENT, ECHOED): 1, ("dfx_app", COMMENT, UNSEEN): 2}
    assert found.open_count() == 1  # sent after that delivery: still open
    found.arrived(20, None, None)  # a gap without a time decides nothing
    assert found.open_count() == 1
    found.arrived(21, at(30), None)  # a step the echo took nothing of still counts in the order
    assert found.open_count() == 1


def test_a_write_that_expects_no_echo_counts_none() -> None:
    found = echo()
    found.judge(at(1), caught_up=False)  # no arrival and no caught-up pass yet: no frontier, nothing to decide
    for family in ("git", "queue", "other"):
        found.record("merge_writer", Write(family), T0)
    assert found.writes() == {("merge_writer", family, NONE): 1 for family in ("git", "queue", "other")}
    assert found.open_count() == 0


def test_the_bounds_hold(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(github_echo, "MAX_OWNERS", 2)
    monkeypatch.setattr(github_echo, "MAX_EARLY", 2)
    monkeypatch.setattr(github_echo, "MAX_SEEN", 1)
    found = Echo(clock=lambda: T0, max_open=2)
    found.switch(True)
    for n in range(3):
        found.record("dfx_app", Write(COMMENT, R, (f"#{n}",)), T0)
    assert (found.open_count(), found.dropped) == (2, 1)
    assert f"{DROPPED_NAME} 1" in found.lines()
    for n, owner in enumerate(("a", "b", "a", "c")):
        heard(found, n, ("status", f"{owner}/r", f"{n}"), owner=owner)
    # the oldest waiting delivery is forgotten first: the newest two still wait
    found.record("dfx_app", Write("status", "a/r", ("2",)), T0)
    assert found.writes() == {("dfx_app", "status", ECHOED): 1}
    found.record("dfx_app", Write("status", "b/r", ("1",)), T0)  # its delivery was forgotten, and two writes are open
    assert (found.open_count(), found.dropped) == (2, 2)
    found.judge(at(1000), caught_up=True)
    assert found.writes() == {("dfx_app", "status", ECHOED): 1, ("dfx_app", COMMENT, UNHOOKED): 2}
    # and so is the owner heard of longest ago: of `a`, `b`, `a`, `c` the two kept are `a` and `c`
    owners = echo()
    for n, owner in enumerate(("a", "b", "a", "c")):
        heard(owners, n, owner=owner)
    owners.record("dfx_app", Write("status", "a/r", ("x",)), at(10))
    owners.record("dfx_app", Write("status", "b/r", ("y",)), at(10))
    owners.judge(at(400), caught_up=True)
    assert owners.writes() == {("dfx_app", "status", MISSING): 1, ("dfx_app", "status", UNHOOKED): 1}
    # one identity is kept: the older one is forgotten, so its copy settles again
    copies = echo()
    for _ in range(3):
        copies.record("dfx_app", COMMENT_5, T0)
    heard(copies, 1, KEY_5, same="a")
    heard(copies, 2, KEY_5, same="b")
    heard(copies, 3, KEY_5, same="a")
    assert copies.open_count() == 0


def test_waiting_deliveries_and_identities_end_after_their_time() -> None:
    found = echo()
    heard(found, 0, KEY_5, owner=None, same="x")  # one without a repository names no owner
    found.judge(at(github_echo.EARLY_SECONDS + 1), caught_up=True)
    assert found._senders == {}  # a forgotten delivery leaves nothing of its key behind in the index (the bound)
    found.record("dfx_app", COMMENT_5, at(-1))  # the delivery that would have echoed it waits no more
    assert found.open_count() == 1
    found.record("dfx_app", COMMENT_5, at(github_echo.MAX_AGE_SECONDS))
    found.judge(at(github_echo.MAX_AGE_SECONDS + 1), caught_up=True)
    assert found.writes() == {("dfx_app", COMMENT, UNHOOKED): 1}
    heard(found, github_echo.MAX_AGE_SECONDS + 2, KEY_5, same="x")  # no copy any more: its identity is forgotten
    assert (found.open_count(), found.writes()[("dfx_app", COMMENT, ECHOED)]) == (0, 1)


class Unread(httpx.SyncByteStream):
    def __iter__(self) -> Any:
        yield b"{}"


def request(method: str, path: str, content: bytes | None = b"") -> httpx.Request:
    if content is None:
        return httpx.Request(method, "https://api.github.test" + path, stream=Unread())
    return httpx.Request(method, "https://api.github.test" + path, content=content)


def test_an_answered_write_is_recorded_and_everything_else_is_left_alone() -> None:
    found = echo()
    ok = httpx.Response(201, content=body({"id": 5}))
    found.sent("dfx_app", request("POST", REPO + "/issues/5/comments"), ok, None)  # the switch was off at the send
    found.sent("dfx_app", request("GET", REPO + "/pulls/5"), httpx.Response(200), T0)
    found.sent("dfx_app", request("POST", REPO + "/issues/5/comments"), httpx.Response(422), T0)
    found.sent("dfx_app", request("POST", "/graphql", body({"query": "query { x }"})), httpx.Response(200), T0)
    errors = httpx.Response(200, content=body({"errors": [{"message": "no"}]}))
    ready = request("POST", "/graphql", body({"query": READY_QUERY, "variables": {"id": "P"}}))
    found.sent("dfx_app", ready, errors, T0)
    assert found.open_count() == 0
    found.sent("dfx_app", request("POST", REPO + "/issues/5/comments"), ok, T0)
    found.sent("dfx_app", request("POST", REPO + "/git/refs", None), httpx.Response(201), T0)  # no body read: no ref
    no_errors = httpx.Response(200, content=body({"errors": [], "data": {}}))
    found.sent(
        "dfx_app", request("POST", "/graphql", body({"query": READY_QUERY, "variables": {"id": "Q"}})), no_errors, T0
    )
    assert found.open_count() == 2
    assert found.writes() == {("dfx_app", "other", NONE): 1}
    heard(found, 1, KEY_5)
    assert found.writes()[("dfx_app", COMMENT, ECHOED)] == 1


def test_a_streamed_answer_waits_until_its_caller_read_the_body() -> None:
    found = echo()
    ready = request("POST", "/graphql", body({"query": READY_QUERY, "variables": {"id": "P"}}))
    refused = httpx.Response(200, stream=Unread(), request=ready)
    found.sent("dfx_app", ready, refused, T0)
    assert found.open_count() == 0  # nothing is known before the caller read the body
    found.read(refused, body({"errors": [{"message": "no"}]}))
    assert found.open_count() == 0  # a refused mutation changed nothing
    answered = httpx.Response(200, stream=Unread(), request=ready)
    found.sent("dfx_app", ready, answered, T0)
    found.read(answered, body({"data": {}}))
    found.read(answered, body({"data": {}}))  # read once: the second hand-over finds nothing waiting
    found.read(httpx.Response(200, request=ready), b"{}")  # an answer that waited for nothing
    assert found.open_count() == 1


def test_a_failure_of_the_measurement_never_reaches_the_request(monkeypatch: pytest.MonkeyPatch) -> None:
    found = echo()

    def broken(*_args: Any) -> None:
        raise RuntimeError("broken")

    monkeypatch.setattr(found, "record", broken)
    found.sent("dfx_app", request("POST", REPO + "/issues/5/comments"), httpx.Response(201), T0)
    streamed = httpx.Response(201, stream=Unread(), request=request("POST", REPO + "/issues/5/comments"))
    found.sent("dfx_app", streamed.request, streamed, T0)
    found.read(streamed, b"{}")
    assert found.open_count() == 0
    lines = found.lines()
    assert f'{FAILURES_NAME}{{stage="sent"}} 1' in lines
    assert f'{FAILURES_NAME}{{stage="read"}} 1' in lines
    found.failed("judge", ValueError("x"))
    assert f'{FAILURES_NAME}{{stage="judge"}} 1' in found.lines()


def test_the_lines_write_every_series_from_zero() -> None:
    found = echo()
    found.record("dfx_app", COMMENT_5, T0)
    found.record("merge_writer", Write("git", R), T0)
    heard(found, 0.5, KEY_5)
    found.record("dfx_app", Write("merge", R, ("#5",)), T0)
    found.judge(at(61), caught_up=True)
    lines = found.lines(exits=("dfx_app", "merge_writer"))
    writes = [line for line in lines if line.startswith(WRITES_NAME + "{")]
    # every exit with every family that expects an echo and its five outcomes, and every silent one with `none`
    assert len(writes) == 2 * (len(github_echo.ECHOING) * 5 + len(github_echo.SILENT))
    assert f'{WRITES_NAME}{{exit="dfx_app",family="comment",outcome="echoed"}} 1' in writes
    assert f'{WRITES_NAME}{{exit="dfx_app",family="dispatch",outcome="unseen"}} 0' in writes
    assert f'{WRITES_NAME}{{exit="merge_writer",family="git",outcome="none"}} 1' in writes
    assert f'{WRITES_NAME}{{exit="merge_writer",family="queue",outcome="none"}} 0' in writes
    assert f'{SECONDS_NAME}_bucket{{family="comment",le="1"}} 1' in lines
    for family in github_echo.ECHOING:
        assert f'{SECONDS_NAME}_count{{family="{family}"}} {int(family == COMMENT)}' in lines
    assert f'{OVERDUE_NAME}{{family="merge"}} 1' in lines
    assert f"{OPEN_NAME} 1" in lines
    assert [line for line in lines if line.startswith(FAILURES_NAME + "{")] == [
        f'{FAILURES_NAME}{{stage="{stage}"}} 0' for stage in github_echo.STAGES
    ]
    # by default the exits are those of S0's counter
    every = found.lines()
    assert f'{WRITES_NAME}{{exit="release_facts",family="run",outcome="missing"}} 0' in every


def labeled(action: str, name: str) -> tuple[tuple[str, str, str], ...]:
    return keys_of("pull_request", action, R, {**pull(action), "label": {"name": name}})


def test_a_label_is_compared_without_its_case_and_by_its_action() -> None:
    found = echo()
    write = classify("POST", REPO + "/issues/5/labels", body({"labels": ["ci"]}), None)
    assert write is not None
    found.record("dfx_app", write, T0)
    heard(found, 1, *labeled("unlabeled", "ci"))  # the label taken off: no echo of adding it
    assert found.open_count() == 1
    heard(found, 2, *labeled("labeled", "CI"))  # GitHub's spelling of the repository's label
    assert found.writes() == {("dfx_app", "labels", ECHOED): 1}


def test_a_label_in_the_path_is_taken_from_the_raw_path_and_decoded_once() -> None:
    found = echo()
    url = "https://api.github.test" + REPO + "/issues/5/labels/area%2Fhub"
    found.sent("dfx_app", httpx.Request("DELETE", url), httpx.Response(200, content=b"[]"), T0)
    heard(found, 1, *labeled("unlabeled", "Area/Hub"))
    assert found.writes() == {("dfx_app", "labels", ECHOED): 1}


@pytest.mark.parametrize(
    ("write", "first", "second"),
    [
        # two labels in one request: the echo of the first settles it, the second finds nothing open
        (
            classify("POST", REPO + "/issues/5/labels", body({"labels": ["a", "b"]}), None),
            labeled("labeled", "a"),
            labeled("labeled", "b"),
        ),
        # a title and a state in one PATCH
        (
            classify("PATCH", REPO + "/pulls/5", body({"title": "t", "state": "closed"}), None),
            keys_of("pull_request", "edited", R, pull("edited")),
            keys_of("pull_request", "closed", R, pull("closed", merged=False)),
        ),
    ],
)
def test_a_settled_write_leaves_every_one_of_its_keys(
    write: Write | None, first: tuple[tuple[str, str, str], ...], second: tuple[tuple[str, str, str], ...]
) -> None:
    assert write is not None
    found = echo()
    found.record("dfx_app", write, T0)
    heard(found, 1, *first)
    heard(found, 2, *second)
    assert found.writes() == {("dfx_app", write.family, ECHOED): 1}
    assert f'{SECONDS_NAME}_count{{family="{write.family}"}} 1' in found.lines()


def test_a_write_takes_the_earliest_of_the_deliveries_that_wait_for_it() -> None:
    found = echo()
    write = classify("PATCH", REPO + "/pulls/5", body({"title": "t", "state": "closed"}), None)
    assert write is not None
    heard(found, 3, *keys_of("pull_request", "edited", R, pull("edited")))
    heard(found, 1, *keys_of("pull_request", "closed", R, pull("closed", merged=False)))
    found.record("dfx_app", write, T0)
    lines = found.lines()
    assert f'{SECONDS_NAME}_bucket{{family="text",le="1"}} 1' in lines
    assert f'{SECONDS_NAME}_sum{{family="text"}} 1.0' in lines


SENDER_CASES = [
    (Write(COMMENT, R, ("id:5",)), (("comment", R, "id:5"),)),
    (Write("labels", R, ("labeled:#5:ci",)), (("labels", R, "labeled:#5:ci"),)),
    (Write("text", R, ("edited:#12",)), (("text", R, "edited:#12"),)),
    (Write("text", R, ("closed:#12",)), (("text", R, "closed:#12"),)),
    (Write("ready", None, ("node:PR_1",)), (("ready", "", "node:PR_1"),)),
    (Write("draft", None, ("node:PR_1",)), (("draft", "", "node:PR_1"),)),
    (Write("merge", R, ("#5",)), (("merge", R, "#5"),)),
    (Write("ref", R, ("refs/heads/x@a",)), (("ref", R, "refs/heads/x@a"),)),
    (Write("status", R, ("id:9",)), (("status", R, "id:9"),)),
    (Write("check_run", R, ("id:8",)), (("check_run", R, "id:8"),)),
    (Write("dispatch", R, ("ci.yml@dev",)), (("dispatch", R, "ci.yml@dev"),)),
    (Write("run", R, ("9:requested",)), (("run", R, "9:requested"),)),
]


@pytest.mark.parametrize(("write", "keys"), SENDER_CASES, ids=[write.keys[0] for write, _ in SENDER_CASES])
def test_another_account_s_delivery_settles_no_write_of_a_known_actor(
    write: Write, keys: tuple[tuple[str, str, str], ...]
) -> None:
    found = echo()
    found.actor("dfx_app", "DFX-Agent[bot]")
    found.record("dfx_app", write, T0)
    heard(found, 1, *keys, sender="a-person")
    assert found.open_count() == 1
    heard(found, 2, *keys, sender="dfx-agent[bot]")
    assert found.writes() == {("dfx_app", write.family, ECHOED): 1}
    # a delivery of another account waits as one of that account: the next write of the actor does not take it
    heard(found, 3, *keys, sender="a-person")
    found.record("dfx_app", write, at(2))
    assert found.open_count() == 1


def test_without_a_known_actor_or_sender_the_sender_is_not_compared() -> None:
    found = echo()
    found.record("merge_writer", Write("merge", R, ("#5",)), T0)
    heard(found, 1, ("merge", R, "#5"), sender="a-person")  # the merge writer's actor is not known
    found.actor("dfx_app", "dfx-agent[bot]")
    found.record("dfx_app", COMMENT_5, T0)
    heard(found, 2, KEY_5)  # a delivery without a sender
    assert found.writes() == {("merge_writer", "merge", ECHOED): 1, ("dfx_app", COMMENT, ECHOED): 1}
    off = Echo(clock=lambda: T0)
    off.actor("dfx_app", "x")  # learned nothing while off
    off.switch(True)
    off.record("dfx_app", COMMENT_5, T0)
    heard(off, 1, KEY_5, sender="y")
    assert off.open_count() == 0


def test_the_actor_of_an_exit_is_learned_from_answers_that_name_it() -> None:
    found = echo()
    app = httpx.Request("GET", "https://api.github.test/app")
    found.sent("dfx_app", app, httpx.Response(200, content=body({"slug": "DFX-Agent"})), T0)
    found.sent("reader", app, httpx.Response(200, content=body({"id": 1})), T0)  # no slug: nothing learned
    found.sent("dfx_app", httpx.Request("GET", "https://api.github.test/app/installations"), httpx.Response(200), T0)
    comment = request("POST", REPO + "/issues/5/comments")
    found.sent("merge_writer", comment, httpx.Response(201, content=body({"id": 6, "user": {"login": "Merger"}})), T0)
    status = request("POST", REPO + "/statuses/" + SHA, body({"context": "ci"}))
    found.sent("release_facts", status, httpx.Response(201, content=body({"id": 9, "creator": {"login": "Rel"}})), T0)
    found.record("dfx_app", COMMENT_5, T0)
    found.record("reader", Write(COMMENT, R, ("id:7",)), T0)
    heard(found, 1, KEY_5, ("comment", R, "id:7"), ("comment", R, "id:6"), ("status", R, "id:9"), sender="merger")
    # the App's bot is `dfx_app`'s actor; the reader learned none; the comment and the status named theirs
    assert found.writes() == {
        ("reader", COMMENT, ECHOED): 1,
        ("merge_writer", COMMENT, ECHOED): 1,
    }
    heard(found, 2, KEY_5, ("status", R, "id:9"), sender="dfx-agent[bot]")
    assert found.writes()[("dfx_app", COMMENT, ECHOED)] == 1
    heard(found, 3, ("status", R, "id:9"), sender="rel")
    assert found.writes()[("release_facts", "status", ECHOED)] == 1


def test_a_position_past_the_last_relayed_seq_makes_the_open_writes_unseen() -> None:
    found = echo()
    found.record("dfx_app", COMMENT_5, T0)
    found.judge(at(1), caught_up=True, position=4)  # the first position: nothing to compare with
    heard(found, 2, seq=5)
    found.judge(at(3), caught_up=True, position=5)  # this process relayed up to it
    assert found.open_count() == 1
    found.record("dfx_app", Write(COMMENT, R, ("id:6",)), at(9))  # sent after the pass: not before the gap
    found.judge(at(4), caught_up=True, position=7)  # another process relayed 6 and 7
    assert found.writes() == {("dfx_app", COMMENT, UNSEEN): 1}
    assert found.open_count() == 1
    found.judge(at(10), caught_up=True, position=7)
    assert found.open_count() == 1


def test_a_cancel_is_settled_whoever_its_echo_names_as_sender() -> None:
    """The echo of a cancel, the run `completed` as `cancelled`, may name the run's starter as its sender."""
    found = echo()
    found.actor("dfx_app", "dfx-agent[bot]")
    cancel = classify("POST", REPO + "/actions/runs/9/cancel", b"", None)
    assert cancel is not None
    assert cancel.any_sender
    assert not Write("run", R, ("9:requested",)).any_sender
    assert not Write("ref", R, ("refs/heads/x:cancelled",)).any_sender  # only a run's cancel
    found.record("dfx_app", cancel, T0)
    heard(found, 1, *keys_of("workflow_run", "completed", R, flow(conclusion="cancelled")), sender="the-starter")
    assert found.writes() == {("dfx_app", "run", ECHOED): 1}
    # a waiting one as well
    heard(found, 2, *keys_of("workflow_run", "completed", R, flow(conclusion="cancelled")), sender="the-starter")
    found.record("dfx_app", cancel, at(1))
    assert found.writes() == {("dfx_app", "run", ECHOED): 2}


@pytest.mark.parametrize(
    ("method", "raw", "body_of", "push"),
    [
        ("PATCH", "refs/heads/f%C3%BCr", {"sha": SHA}, {"ref": "refs/heads/für", "after": SHA}),
        ("PATCH", "refs/heads/a%23b", {"sha": SHA}, {"ref": "refs/heads/a#b", "after": SHA}),
        ("DELETE", "refs/heads/a%2523b", {}, {"ref": "refs/heads/a%23b", "after": "0" * 40, "deleted": True}),
    ],
)
def test_a_ref_in_the_raw_path_is_decoded_exactly_once(
    method: str, raw: str, body_of: dict[str, Any], push: dict[str, Any]
) -> None:
    found = echo()
    url = "https://api.github.test" + REPO + "/git/" + raw
    found.sent("dfx_app", httpx.Request(method, url, content=body(body_of)), httpx.Response(200, content=b"{}"), T0)
    assert found.open_count() == 1
    heard(found, 1, *keys_of("push", None, R, push))
    assert found.writes() == {("dfx_app", "ref", ECHOED): 1}


def test_another_account_s_waiting_delivery_never_replaces_the_own_one() -> None:
    """The own `edited` waits for its write's answer; a person's `edited` of the same object arrives before the answer;
    the answer comes: the own delivery still settles the write."""
    found = echo()
    found.actor("dfx_app", "dfx-agent[bot]")
    edited = keys_of("pull_request", "edited", R, pull("edited"))
    heard(found, 2, *edited, sender="dfx-agent[bot]")
    heard(found, 3, *edited, sender="a-person")
    write = classify("PATCH", REPO + "/pulls/5", body({"title": "t"}), None)
    assert write is not None
    found.record("dfx_app", write, T0)
    assert found.writes() == {("dfx_app", "text", ECHOED): 1}
    assert f'{SECONDS_NAME}_sum{{family="text"}} 2.0' in found.lines()
    # the person's still waits, and settles no further write of the actor
    found.record("dfx_app", write, at(1))
    assert found.open_count() == 1
    # the opposite order: the person's `edited` waits first, then the own one; the answer is settled by the own
    other = echo()
    other.actor("dfx_app", "dfx-agent[bot]")
    heard(other, 2, *edited, sender="a-person")
    heard(other, 3, *edited, sender="dfx-agent[bot]")
    other.record("dfx_app", write, T0)
    assert other.writes() == {("dfx_app", "text", ECHOED): 1}
    assert f'{SECONDS_NAME}_sum{{family="text"}} 3.0' in other.lines()


def test_a_delivery_that_waits_again_moves_to_the_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """A waiting delivery of the same key and sender that comes again is the newest: it is not the one forgotten at
    `MAX_EARLY`, and its old place does not hold the prune of the older ones behind it."""
    monkeypatch.setattr(github_echo, "MAX_EARLY", 2)
    one, two, three = ("comment", R, "id:1"), ("comment", R, "id:2"), ("comment", R, "id:3")
    found = echo()
    heard(found, 0, one)
    heard(found, 1, two)
    heard(found, 2, one)  # again: now behind `two`
    heard(found, 3, three)  # beyond the bound: the oldest, `two`, is forgotten
    found.record("dfx_app", Write(COMMENT, R, ("id:1",)), T0)
    assert (found.writes(), found.open_count()) == ({("dfx_app", COMMENT, ECHOED): 1}, 0)
    found.record("dfx_app", Write(COMMENT, R, ("id:2",)), T0)
    assert found.open_count() == 1
    pruned = echo()
    heard(pruned, 0, one)
    heard(pruned, 1, two)
    heard(pruned, 5, one)  # again: its new time stands behind `two`
    pruned.judge(at(github_echo.EARLY_SECONDS + 3), caught_up=True)  # waits end before 3 s: `two` is pruned
    pruned.record("dfx_app", Write(COMMENT, R, ("id:2",)), T0)
    pruned.record("dfx_app", Write(COMMENT, R, ("id:1",)), T0)
    assert (pruned.writes(), pruned.open_count()) == ({("dfx_app", COMMENT, ECHOED): 1}, 1)


def test_an_exit_learns_its_actor_from_its_comment_s_answer_and_from_get_app_only() -> None:
    found = echo()
    comment = request("POST", REPO + "/issues/5/comments")
    answer = httpx.Response(201, content=body({"id": 6, "user": {"login": "Merger"}}))
    found.sent("merge_writer", comment, answer, T0)
    heard(found, 1, ("comment", R, "id:6"), sender="a-person")  # not the comment's own account
    assert found.open_count() == 1
    # a GET other than `GET /app` names no actor, whatever its answer holds
    repo = httpx.Request("GET", "https://api.github.test" + REPO)
    found.sent("reader", repo, httpx.Response(200, content=body({"slug": "not-an-app"})), T0)
    found.record("reader", Write(COMMENT, R, ("id:7",)), T0)
    heard(found, 2, ("comment", R, "id:7"), sender="a-person")
    assert found.writes() == {("reader", COMMENT, ECHOED): 1}


def test_the_process_has_one_echo_that_starts_off() -> None:
    assert isinstance(github_echo.ECHO, Echo)
    assert github_echo.ECHO.lines() == []
    assert abs((github_echo.Echo().clock() - datetime.now(UTC)).total_seconds()) < 60
