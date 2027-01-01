"""The hub keeps why GitHub refused a merge (ADR-1660 section 4): every refusal of the merge call and of the enqueue
keeps GitHub's HTTP status and one class of a closed list by GitHub's own words (`github_writer.CAUSES`) in the
request's audit row `pr.merge_request` (`github_status`, `github_cause`), never GitHub's text. Visible only: the outcome
of the writer and of the request is the same as without them."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from agent_hub.audit.detail_schemas import DETAIL_SCHEMAS
from agent_hub.merging import executor, requests
from agent_hub.merging.github_writer import CAUSES, enqueue_cause, refusal_cause
from agent_hub.merging.policy import WORKFLOWS_REFUSED, Pinned, TokenUnavailable, Written
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import Engine, Writer
from tests.platform.hub.merging.test_executor import queued, run, state
from tests.platform.hub.merging.test_github_writer import MERGE, REQUEST, GitHub, Tokens, pull, writer
from tests.platform.hub.tasks.support import audit_rows

WORKFLOWS_TEXT = (
    "refusing to allow a GitHub App to create or update workflow `.github/workflows/ci.yml` without `workflows`"
    " permission"
)
QUEUE_TEXT = "Changes must be made through the merge queue"
WORDS = [
    (403, WORKFLOWS_TEXT, None, "workflows"),
    (200, f"Pull request {WORKFLOWS_TEXT}", "FORBIDDEN", "workflows"),
    (405, QUEUE_TEXT, None, "queue"),
    (405, "Pull Request is still a draft", None, "draft"),
    (409, "Head branch was modified. Review and try the merge again.", None, "head_moved"),
    (405, "Base branch was modified. Review and try the merge again.", None, "base_moved"),
    (405, "At least 1 approving review is required by reviewers with write access.", None, "review_required"),
    (405, 'Required status check "test" is expected.', None, "required_check"),
    (405, "Merge commits are not allowed on this repository.", None, "merge_method"),
    (405, "Pull Request is not mergeable", None, "not_mergeable"),
    (403, "Resource not accessible by integration", None, "forbidden"),
    (404, "Not Found", None, "not_found"),
    (200, "Could not resolve to a node with the global id of 'x'", "NOT_FOUND", "not_found"),
    (405, None, None, "silent"),
    (422, "Something GitHub says for the first time", None, "other"),
]
"""GitHub's words of each class, as the REST merge call or a GraphQL error of the enqueue says them."""


@pytest.mark.parametrize(("status", "message", "kind", "cause"), WORDS)
def test_each_class_comes_from_githubs_words(status: int, message: str | None, kind: str | None, cause: str) -> None:
    assert refusal_cause(status, message, kind=kind) == cause


NO_MESSAGES = [None, "", "   ", {"text": WORKFLOWS_TEXT}, ["Pull Request is not mergeable"], 405]
"""What is no message of GitHub: none, an empty one, or no string - nothing nested is made text."""


def test_every_class_of_the_list_has_words_and_the_contract_names_the_same_list() -> None:
    assert {cause for *_, cause in WORDS} == set(CAUSES)
    [schema] = DETAIL_SCHEMAS["pr.merge_request"]["properties"]["github_cause"]
    assert schema["enum"] == list(CAUSES)


@pytest.mark.parametrize("message", NO_MESSAGES)
def test_a_missing_message_is_silent_whatever_the_status(message: object) -> None:
    """No string from GitHub, or an empty one: `silent`, also for a `403` or a `404`."""
    for status in (403, 404, 405, 422):
        assert refusal_cause(status, message) == "silent"


def test_a_foreign_message_is_other_unless_the_status_or_type_names_the_class() -> None:
    foreign = "Ein Text, den GitHub so nie schrieb"
    assert [refusal_cause(status, foreign) for status in (405, 409, 422)] == ["other"] * 3
    assert (refusal_cause(403, foreign), refusal_cause(404, foreign)) == ("forbidden", "not_found")
    assert refusal_cause(200, foreign, kind="UNPROCESSABLE") == "other"
    assert refusal_cause(200, foreign, kind="FORBIDDEN") == "forbidden"
    assert refusal_cause(200, foreign, kind=["FORBIDDEN"]) == "other"  # a malformed type is no type


def test_the_class_of_an_enqueue_answer_is_its_first_error() -> None:
    unmergeable = {"type": "UNPROCESSABLE", "message": "Pull Request is not mergeable"}
    forbidden = {"type": "FORBIDDEN", "message": "Nope"}
    assert enqueue_cause({"errors": [unmergeable]}) == "not_mergeable"
    assert enqueue_cause({"errors": [forbidden, {"message": QUEUE_TEXT}]}) == "forbidden"
    answers: tuple[dict[str, Any], ...] = ({}, {"errors": None}, {"errors": []}, {"errors": ["text"]}, {"data": None})
    for done in answers:
        assert enqueue_cause(done) == "silent"


# --- the writer: the same outcome and code, now with GitHub's status and class ------------------------------------


def merged_with(*answers: httpx.Response, tokens: Tokens | None = None) -> Written:
    github = GitHub()
    github.on("PUT", MERGE, *answers)
    return writer(github, tokens).merge(REQUEST, "squash")


ANSWERS = [
    (405, "Pull Request is not mergeable", ("refused", "http_405", 405, "not_mergeable")),
    (409, "Head branch was modified. Review and try the merge again.", ("refused", "http_409", 409, "head_moved")),
    (405, 'Required status check "test" is expected.', ("refused", "http_405", 405, "required_check")),
    (403, "Resource not accessible by integration", ("refused", "http_403", 403, "forbidden")),
    (422, "Something new", ("refused", "http_422", 422, "other")),
    (405, "Base branch was modified. Review and try the merge again.", ("unclear", "base_moved", 405, "base_moved")),
    (502, "Bad Gateway", ("unclear", "http_502", None, None)),
]


@pytest.mark.parametrize(("status", "message", "expected"), ANSWERS)
def test_a_refused_merge_call_keeps_its_status_and_class_and_nothing_else_changes(
    status: int, message: str, expected: tuple[Any, ...]
) -> None:
    """A `5xx` is no refusal: it keeps nothing. A moved base stays unclear, with GitHub's words kept."""
    found = merged_with(httpx.Response(status, json={"message": message}))
    assert (found.outcome, found.code, found.status, found.cause) == expected
    assert found.merge_sha is None


def test_a_refusal_without_a_body_is_silent() -> None:
    found = merged_with(httpx.Response(405, content=b"<html>"))
    assert (found.outcome, found.code, found.status, found.cause) == ("refused", "http_405", 405, "silent")


def test_a_contradictory_answer_keeps_nothing() -> None:
    """A refusal beside a sign of a merge is unclear and no refusal of GitHub: nothing kept."""
    both = merged_with(httpx.Response(405, json={"message": "Pull Request is not mergeable", "merged": True}))
    assert (both.outcome, both.code, both.status, both.cause) == ("unclear", "contradictory_answer", None, None)


def test_the_second_refusal_for_workflows_keeps_its_status_and_the_class_workflows() -> None:
    refused = httpx.Response(403, json={"message": WORKFLOWS_TEXT})
    found = merged_with(refused, refused)
    assert (found.outcome, found.code, found.status, found.cause) == ("refused", WORKFLOWS_REFUSED, 403, "workflows")


class NoWorkflows(Tokens):
    """The installation lacks `workflows`: the source refuses that token for good, the smaller one it gives."""

    def token(self, repo: str, permissions: Mapping[str, str], *, org: str) -> str:
        if "workflows" in permissions:
            self.asked.append((repo, dict(permissions)))
            raise TokenUnavailable("permission_missing")
        return super().token(repo, permissions, org=org)


def test_a_refused_token_for_the_write_more_keeps_githubs_first_refusal() -> None:
    found = merged_with(httpx.Response(403, json={"message": WORKFLOWS_TEXT}), tokens=NoWorkflows())
    assert (found.outcome, found.code, found.status, found.cause) == ("refused", WORKFLOWS_REFUSED, 403, "workflows")


def enqueued_with(*answers: dict[str, Any]) -> Written:
    github = GitHub()
    github.on("PUT", MERGE, httpx.Response(405, json={"message": QUEUE_TEXT}))
    github.on("POST", "/graphql", *(httpx.Response(200, json=found) for found in answers))
    return writer(github).merge(REQUEST, "squash")


def test_an_enqueue_github_dropped_keeps_the_class_of_its_error() -> None:
    error = {"errors": [{"type": "UNPROCESSABLE", "message": "Pull request is in draft state"}]}
    found = enqueued_with(pull(), error, pull())
    assert (found.outcome, found.code, found.status, found.cause) == ("refused", "queue_refused", 200, "draft")
    held = enqueued_with(pull(), error, pull("MQE_1"))
    assert (held.outcome, held.code, held.status, held.cause) == ("enqueued", None, None, None)


def test_an_unknown_pull_request_and_a_refusal_of_the_enqueue_for_workflows_keep_their_class() -> None:
    unknown = enqueued_with(pull(ident=None))
    assert (unknown.outcome, unknown.code, unknown.status, unknown.cause) == (
        "refused",
        "queue_pull_unknown",
        200,
        "not_found",
    )
    lacking = {"errors": [{"type": "FORBIDDEN", "path": ["enqueuePullRequest"], "message": WORKFLOWS_TEXT}]}
    found = enqueued_with(pull(), lacking, lacking)
    assert (found.outcome, found.code, found.status, found.cause) == ("refused", WORKFLOWS_REFUSED, 200, "workflows")


SPENT = {"x-ratelimit-remaining": "0"}
"""GitHub's header of a spent quota, which it sends with every answer of the hour."""


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (httpx.Response(403, json={"message": "Resource not accessible by integration"}), (403, "forbidden")),
        (httpx.Response(422, json={"message": "Something new"}), (422, "other")),
        (httpx.Response(403, headers={"x-ratelimit-remaining": "0"}, json={"message": "API rate limit"}), (None, None)),
        (httpx.Response(403, headers={"retry-after": "60"}, json={"message": "secondary rate limit"}), (None, None)),
        (httpx.Response(429, headers={"retry-after": "60"}, json={"message": "secondary rate limit"}), (None, None)),
        (httpx.Response(502, json={"message": "Bad Gateway"}), (None, None)),
        # GitHub's refusal of the call while the quota happens to be spent: a refusal all the same
        (httpx.Response(422, headers=SPENT, json={"message": "Something new"}), (422, "other")),
        (httpx.Response(404, headers={"retry-after": "60"}, json={"message": "Not Found"}), (404, "not_found")),
    ],
)
def test_an_enqueue_call_github_refused_stays_unclear_and_keeps_its_status_and_class(
    answer: httpx.Response, expected: tuple[int | None, str | None]
) -> None:
    """Follow-up of #4428 (Review 2): the enqueue mutation was sent and GitHub refused the call (a `4xx` that is no rate
    limit): still `enqueued` with `unclear`, as before, now with GitHub's status and class; a rate limit (`403` or `429`
    with GitHub's headers of it) and a `5xx` refuse nothing and keep nothing. Review 2 of #4445 at 3f45d4e5, finding 5:
    the headers of a spent quota beside another status (a `422`, a `404`) make no rate limit of GitHub's refusal. Red at
    3f45d4e5: both kept neither status nor class."""
    github = GitHub()
    github.on("PUT", MERGE, httpx.Response(405, json={"message": QUEUE_TEXT}))
    github.on("POST", "/graphql", httpx.Response(200, json=pull()), answer)
    found = writer(github).merge(REQUEST, "squash")
    assert (found.outcome, found.code, found.status, found.cause) == ("enqueued", "unclear", *expected)


# --- the executor: the audit row shows it, the request ends as before -------------------------------------------


def test_said_is_the_audit_detail_of_a_refusal_and_nothing_for_any_other_answer() -> None:
    assert executor.said(Written("refused", code="http_405", status=405, cause="not_mergeable")) == {
        "github_status": 405,
        "github_cause": "not_mergeable",
    }
    for written in (Written("refused", code="http_405"), Written("merged", merge_sha="c" * 40), Written("unclear")):
        assert executor.said(written) is None


@dataclass
class Saying(Writer):
    """A fake writer whose every write answers `written`."""

    written: Written = field(default_factory=lambda: Written("refused", code="http_405"))

    def merge(self, request: Pinned, method: str) -> Written:
        self.calls.append((request.id, request.head_sha, method))
        return self.written


def details(checkpoints: Checkpoints, ident: str) -> list[dict[str, Any]]:
    """The audit details of request `ident`, each checked against the contract (`audit_rows`)."""
    return [row[3] for row in audit_rows(checkpoints.outbox.desk, requests.AUDIT) if str(row[2]) == ident]


def test_a_refusal_ends_the_request_as_before_and_its_audit_row_names_why(checkpoints: Checkpoints) -> None:
    engine = Engine()
    plain = queued(checkpoints, 481, engine)
    run(checkpoints, engine, Saying(written=Written("refused", code="http_405")))
    told = queued(checkpoints, 482, engine)
    run(checkpoints, engine, Saying(written=Written("refused", code="http_405", status=405, cause="not_mergeable")))
    assert state(checkpoints, plain) == state(checkpoints, told) == ("refused", "github_refused", 0, None)
    assert "github_cause" not in details(checkpoints, plain)[-1]
    last = details(checkpoints, told)[-1]
    assert (last["event"], last["github_status"], last["github_cause"]) == ("refused", 405, "not_mergeable")
    assert [set(row) & {"github_status", "github_cause"} for row in details(checkpoints, told)[:-1]] == [set(), set()]


def test_a_refusal_for_workflows_keeps_its_reason_and_names_the_class(checkpoints: Checkpoints) -> None:
    engine = Engine()
    ident = queued(checkpoints, 483, engine)
    run(checkpoints, engine, Saying(written=Written("refused", code=WORKFLOWS_REFUSED, status=403, cause="workflows")))
    assert state(checkpoints, ident)[:2] == ("refused", WORKFLOWS_REFUSED)
    assert details(checkpoints, ident)[-1]["github_cause"] == "workflows"


def test_a_moved_base_goes_back_as_before_and_its_requeued_row_names_why(checkpoints: Checkpoints) -> None:
    engine = Engine()
    ident = queued(checkpoints, 484, engine)
    run(checkpoints, engine, Saying(written=Written("unclear", code="base_moved", status=405, cause="base_moved")))
    assert state(checkpoints, ident)[:3] == ("queued", "unclear", 1)
    last = details(checkpoints, ident)[-1]
    assert (last["event"], last["github_status"], last["github_cause"]) == ("requeued", 405, "base_moved")


def test_a_refusal_that_may_hide_a_merge_waits_as_before_and_its_row_names_why(checkpoints: Checkpoints) -> None:
    """After an unclear first write the refusal is settled by the hub's facts alone, unchanged; the row of its wait
    keeps what GitHub said."""
    engine = Engine()
    ident = queued(checkpoints, 485, engine)
    writer_ = Saying(written=Written("unclear", code="timeout"))
    run(checkpoints, engine, writer_)
    assert "github_cause" not in details(checkpoints, ident)[-1]  # no answer of GitHub: nothing kept
    writer_.written = Written("refused", code="http_409", status=409, cause="head_moved")
    checkpoints.outbox.hub.clock.advance(executor.RECHECK_SECONDS + 1)
    run(checkpoints, engine, writer_)
    assert state(checkpoints, ident) == ("queued", executor.MERGE_UNCONFIRMED, 1, None)
    last = details(checkpoints, ident)[-1]
    waited = ("requeued", executor.MERGE_UNCONFIRMED, 409, "head_moved")
    assert (last["event"], last["reason"], last["github_status"], last["github_cause"]) == waited
