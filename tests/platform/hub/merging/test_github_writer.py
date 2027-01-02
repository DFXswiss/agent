"""U-HUB-merging (ADR-1660 section 7): the hub's merge writer merges exactly the pinned head with the one App of DFX
Agent through the hub's shared credential provider - a token per repository and operation, never installation-wide
and never exchanged by the writer itself -, enqueues into a base's merge queue, never takes a refusal or a lost answer
for a merge, and reads the merge for the executor."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

import httpx
import pytest

from agent_hub.config import ConfigError, load_config
from agent_hub.github_budgets import hub_meter
from agent_hub.merging import policy
from agent_hub.merging.github_writer import (
    READ,
    WORKFLOWS,
    WRITE,
    AppWriter,
    WriterError,
    enqueue_refused_for_workflows,
    workflows_refusal,
)
from agent_hub.merging.policy import WORKFLOWS_REFUSED, Pinned, ProofLost, TokenUnavailable
from tests.platform.hub.conftest import hub_environ

HEAD = "b" * 40
MERGED = "c" * 40
REQUEST = Pinned(
    id="r",
    org="o",
    repo="dfxswiss/agent",
    number=7,
    base="develop",
    head_sha=HEAD,
    policy_version="v",
    attempts=0,
    workflows=False,  # the kept facts rule out a change of a workflow file: the smaller token (ADR-1759)
)
WORKFLOW_HEAD = replace(REQUEST, workflows=True)
"""A head that changes a file below `.github/workflows/`."""
UNKNOWN_HEAD = replace(REQUEST, workflows=None)
"""A head whose kept facts do not tell (a cut or unread file list, facts of another head or none)."""


class Tokens:
    """A fake of the shared credential provider: a new token per ask, every ask and drop recorded with its scope."""

    def __init__(self, refuse: str | None = None, *, ready: bool = True) -> None:
        self.refuse = refuse
        self.is_ready = ready
        self.asked: list[tuple[str, dict[str, str]]] = []
        self.dropped: list[tuple[str, dict[str, str], str]] = []
        self.orgs: list[str] = []

    def ready(self) -> bool:
        return self.is_ready

    def organizations(self) -> frozenset[str]:
        return frozenset({"o"}) if self.is_ready else frozenset()

    def token(self, repo: str, permissions: Mapping[str, str], *, org: str) -> str:
        self.asked.append((repo, dict(permissions)))
        self.orgs.append(org)
        if self.refuse is not None:
            raise TokenUnavailable(self.refuse)
        return f"t{len(self.asked)}"

    def drop(self, repo: str, permissions: Mapping[str, str], token: str, *, org: str) -> None:
        self.dropped.append((repo, dict(permissions), token))
        self.orgs.append(org)


class GitHub:
    """A fake of the GitHub API: answers by method and path, records every request."""

    def __init__(self) -> None:
        self.answers: dict[tuple[str, str], list[httpx.Response | Exception]] = {}
        self.seen: list[httpx.Request] = []

    def on(self, method: str, path: str, *answers: httpx.Response | Exception) -> None:
        self.answers[(method, path)] = list(answers)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        assert "access_tokens" not in request.url.path  # the writer never exchanges a token itself
        queued = self.answers.get((request.method, request.url.path))
        if not queued:
            return httpx.Response(599)
        answer = queued.pop(0) if len(queued) > 1 else queued[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


def writer(github: GitHub, tokens: Tokens | None = None) -> AppWriter:
    # every request of these tests is in the organization's scope; `test_github_access.py` tests the refusals
    return AppWriter(
        Tokens() if tokens is None else tokens, access=lambda _org, _repo: True, transport=httpx.MockTransport(github)
    )


MERGE = "/repos/dfxswiss/agent/pulls/7/merge"


def test_a_merge_sends_exactly_the_pinned_head_with_a_token_of_the_repository_and_the_write() -> None:
    github, tokens = GitHub(), Tokens()
    github.on("PUT", MERGE, httpx.Response(200, json={"merged": True, "sha": MERGED}))
    found = writer(github, tokens).merge(REQUEST, "squash")
    assert (found.outcome, found.merge_sha) == ("merged", MERGED)
    [put] = github.seen
    assert put.headers["Authorization"] == "token t2"
    assert json.loads(put.content) == {"sha": HEAD, "merge_method": "squash"}
    # exactly the request's repository and the merge's permissions, asked before the write and for it
    assert tokens.asked == [("dfxswiss/agent", dict(WRITE))] * 2
    assert tokens.orgs == ["o", "o"]  # always for the organization that asked (the request's)
    assert dict(WRITE) == {"contents": "write", "metadata": "read", "pull_requests": "write"}
    assert repr(writer(github)) == "AppWriter(shared provider)"  # never a token
    assert writer(github).available() is True
    # a provider that cannot give a token yet makes the writer unavailable, read from memory: nothing is sent
    assert writer(github, Tokens(ready=False)).available() is False
    assert writer(github).organizations() == frozenset({"o"})
    assert writer(github, Tokens(ready=False)).organizations() == frozenset()
    assert len(github.seen) == 1


def test_every_read_asks_only_the_read_and_every_mutation_the_write() -> None:
    """Least privilege per operation: `merged_at` and the queue's state read with `READ`, the dequeue mutation writes
    with `WRITE`, each for the request's repository alone."""
    github, tokens = GitHub(), Tokens()
    github.on("GET", PULL, httpx.Response(200, json={"merged": False}))
    writer(github, tokens).merged_at(REQUEST)
    github.on(
        "POST",
        "/graphql",
        httpx.Response(200, json=pull("MQE_1")),
        httpx.Response(200, json={"data": {"dequeuePullRequest": {"mergeQueueEntry": {"id": "MQE_1"}}}}),
    )
    writer(github, tokens).dequeue(REQUEST)
    assert dict(READ) == {"metadata": "read", "pull_requests": "read"}
    assert tokens.asked == [
        ("dfxswiss/agent", dict(READ)),
        ("dfxswiss/agent", dict(READ)),
        ("dfxswiss/agent", dict(WRITE)),
    ]


@pytest.mark.parametrize("code", ["unconfigured", "identity_mismatch", "scope_refused", "repository_refused"])
def test_a_token_the_provider_does_not_give_raises_before_anything_is_sent(code: str) -> None:
    """No fallback: a provider that cannot give exactly the scope stops the writer before any call to GitHub."""
    github = GitHub()
    with pytest.raises(WriterError, match=f"token_{code}"):
        writer(github, Tokens(refuse=code)).merge(REQUEST, "squash")
    with pytest.raises(WriterError, match=f"token_{code}"):
        writer(github, Tokens(refuse=code)).merged_at(REQUEST)
    assert github.seen == []


@pytest.mark.parametrize("status", [403, 404, 405, 409, 422])
def test_a_refusal_of_github_is_refused(status: int) -> None:
    github = GitHub()
    github.on("PUT", MERGE, httpx.Response(status, json={"message": "Head branch was modified"}))
    found = writer(github).merge(REQUEST, "squash")
    assert (found.outcome, found.code) == ("refused", f"http_{status}")


@pytest.mark.parametrize(
    "answer",
    [httpx.Response(502), httpx.ReadTimeout("slow"), httpx.ConnectError("down"), httpx.Response(200, json={})],
)
def test_a_lost_or_odd_answer_is_unclear(answer: httpx.Response | Exception) -> None:
    github = GitHub()
    github.on("PUT", MERGE, answer)
    assert writer(github).merge(REQUEST, "squash").outcome == "unclear"


def test_a_401_drops_that_token_at_the_provider_and_asks_once_more() -> None:
    github, tokens = GitHub(), Tokens()
    github.on("PUT", MERGE, httpx.Response(401), httpx.Response(200, json={"merged": True, "sha": MERGED}))
    found = writer(github, tokens).merge(REQUEST, "squash")
    assert found.outcome == "merged"
    assert tokens.dropped == [("dfxswiss/agent", dict(WRITE), "t2")]
    assert [request.headers["Authorization"] for request in github.seen] == ["token t2", "token t3"]
    refusing = GitHub()
    refusing.on("PUT", MERGE, httpx.Response(401))
    assert writer(refusing).merge(REQUEST, "squash").code == "http_401"  # a second 401 is GitHub's refusal


class Proof:
    """The executor's check of the exemption (`Pinned.check`, `executor._proof`): it holds `holds` times, then raises
    `ProofLost`; each call keeps how many tokens were asked by then."""

    def __init__(self, tokens: Tokens, holds: int) -> None:
        self.tokens, self.holds = tokens, holds
        self.calls: list[int] = []

    def __call__(self) -> None:
        self.calls.append(len(self.tokens.asked))
        if len(self.calls) > self.holds:
            raise ProofLost("owner_changed")


def test_s4_the_check_runs_right_before_every_send_of_the_merge_also_after_a_401() -> None:
    """Follow-up of #4526, point S4 (HIGH): the writer took a token, or a new one after a 401, and sent the merge
    without asking the exemption again. Now it calls the request's check after the token and right before each send:
    a sign that came while the token was renewed sends nothing more. Red on develop: `Pinned` had no check."""
    github, tokens = GitHub(), Tokens()
    github.on("PUT", MERGE, httpx.Response(401), httpx.Response(200, json={"merged": True, "sha": MERGED}))
    proof = Proof(tokens, holds=1)
    with pytest.raises(ProofLost):
        writer(github, tokens).merge(replace(REQUEST, check=proof), "squash")
    assert [request.headers["Authorization"] for request in github.seen] == ["token t2"], "sent after the sign"
    assert proof.calls == [2, 3], "the check did not run after each token and before each send"
    held, sent = GitHub(), Tokens()
    held.on("PUT", MERGE, httpx.Response(200, json={"merged": True, "sha": MERGED}))
    with pytest.raises(ProofLost):
        writer(held, sent).merge(replace(REQUEST, check=Proof(sent, holds=0)), "squash")
    assert held.seen == [], "the merge was sent although the check failed"


def test_s4_the_check_runs_right_before_the_enqueue_mutation() -> None:
    """Follow-up of #4526, point S4: on a base with a merge queue the enqueue mutation is the merge write too: the
    check runs right before it, and a sign after the merge call sends no mutation (the read of the pull request's node
    is no write and is asked all the same)."""
    github, tokens = GitHub(), Tokens()
    github.on("PUT", MERGE, httpx.Response(405, json=QUEUE))
    github.on(
        "POST",
        "/graphql",
        httpx.Response(200, json=pull()),
        httpx.Response(200, json={"data": {"enqueuePullRequest": {"mergeQueueEntry": {"id": "MQE_1"}}}}),
    )
    proof = Proof(tokens, holds=1)
    with pytest.raises(ProofLost):
        writer(github, tokens).merge(replace(REQUEST, check=proof), "squash")
    assert [request.method for request in github.seen] == ["PUT", "POST"]
    assert "enqueuePullRequest" not in github.seen[-1].content.decode()
    assert len(proof.calls) == 2


def test_a_refusal_without_a_json_body_is_refused() -> None:
    github = GitHub()
    github.on("PUT", MERGE, httpx.Response(405, content=b"<html>"))
    assert (writer(github).merge(REQUEST, "squash").code) == "http_405"


QUEUE = {"message": "Pull request must be merged through the merge queue."}


def pull(entry: str | None = None, ident: str | None = "PR_1") -> dict[str, Any]:
    """GitHub's GraphQL answer of the pull request: its node ID and its merge queue entry."""
    if ident is None:
        return {"data": {"repository": {"pullRequest": None}}}
    found = None if entry is None else {"id": entry}
    return {"data": {"repository": {"pullRequest": {"id": ident, "mergeQueueEntry": found}}}}


def test_a_base_with_a_merge_queue_enqueues_the_pinned_head() -> None:
    github = GitHub()
    github.on("PUT", MERGE, httpx.Response(405, json=QUEUE))
    github.on(
        "POST",
        "/graphql",
        httpx.Response(200, json=pull()),
        httpx.Response(200, json={"data": {"enqueuePullRequest": {"mergeQueueEntry": {"id": "MQE_1"}}}}),
    )
    assert writer(github).merge(REQUEST, "squash").outcome == "enqueued"
    mutation = json.loads(github.seen[-1].content)
    assert mutation["variables"] == {"id": "PR_1", "head": HEAD}
    assert "enqueuePullRequest" in mutation["query"]


ERROR = {"errors": [{"type": "UNPROCESSABLE", "message": "Head sha did not match"}]}
LIMIT = {"errors": [{"type": "RATE_LIMITED", "message": "API rate limit exceeded"}]}
BROKEN = {"data": None, "errors": [{"message": "Something went wrong while executing your query."}]}
FORBIDDEN = {"data": {"repository": None}, "errors": [{"type": "FORBIDDEN", "message": "Resource not accessible"}]}
UNKNOWN = {"data": {"repository": {"pullRequest": None}}, "errors": [{"type": "NOT_FOUND", "message": "Could not"}]}
GONE = {"data": {"repository": None}, "errors": [{"type": "NOT_FOUND", "message": "Could not resolve"}]}
NO_ID = {"data": {"repository": {"pullRequest": {"id": "", "mergeQueueEntry": None}}}}
NOT_AN_OBJECT = {"data": {"repository": {"pullRequest": "x"}}}
NO_REPOSITORY: tuple[dict[str, Any], ...] = (
    {},
    {"data": None},
    {"data": []},
    {"data": {}},
    {"data": {"repository": "x"}},
    {"data": {"repository": []}},
    {"data": {"repository": {}}},
)
"""Answers that leave the repository out or name it in another form than an object with the pull request or null."""


@pytest.mark.parametrize(
    ("answers", "outcome", "code"),
    [
        ([pull("MQE_1")], "enqueued", None),  # it waits there already: no second mutation
        ([pull(), ERROR, pull("MQE_1")], "enqueued", None),  # the mutation erred, GitHub's read shows it queued
        ([pull(), ERROR, pull()], "refused", "queue_refused"),
        ([pull(ident=None)], "refused", "queue_pull_unknown"),
        ([UNKNOWN], "refused", "queue_pull_unknown"),
        ([pull(), LIMIT], "enqueued", "unclear"),  # sent: GitHub may hold it, so it is looked at as enqueued
        # an answer that tells nothing is no unknown pull request: unclear before the mutation, enqueued after it
        ([BROKEN], "unclear", "graphql_error"),
        ([FORBIDDEN], "unclear", "graphql_error"),
        ([{"data": {}}], "unclear", "invalid_answer"),
        ([NO_ID], "unclear", "invalid_answer"),
        ([NOT_AN_OBJECT], "unclear", "invalid_answer"),
        ([pull(), ERROR, BROKEN], "enqueued", "unclear"),
    ],
)
def test_the_queue_answers(answers: list[dict[str, Any]], outcome: str, code: str | None) -> None:
    github = GitHub()
    github.on("PUT", MERGE, httpx.Response(405, json=QUEUE))
    github.on("POST", "/graphql", *(httpx.Response(200, json=answer) for answer in answers))
    found = writer(github).merge(REQUEST, "squash")
    assert (found.outcome, found.code) == (outcome, code)


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (httpx.Response(502), "http_502"),
        (httpx.ReadTimeout("slow"), "timeout"),
        (httpx.ConnectError("x"), "unreachable"),
    ],
)
def test_a_failed_enqueue_is_unclear(failure: httpx.Response | Exception, code: str) -> None:
    github = GitHub()
    github.on("PUT", MERGE, httpx.Response(405, json=QUEUE))
    github.on("POST", "/graphql", failure)  # before the mutation: nothing was sent
    found = writer(github).merge(REQUEST, "squash")
    assert (found.outcome, found.code) == ("unclear", code)
    github.on("POST", "/graphql", httpx.Response(200, json=pull()), failure)  # the mutation's answer was lost
    found = writer(github).merge(REQUEST, "squash")
    assert (found.outcome, found.code) == ("enqueued", "unclear")


def test_a_403_of_the_rate_limit_is_no_refusal() -> None:
    for headers in ({"x-ratelimit-remaining": "0"}, {"retry-after": "60"}):
        github = GitHub()
        github.on("PUT", MERGE, httpx.Response(403, headers=headers, json={"message": "limit"}))
        found = writer(github).merge(REQUEST, "squash")
        assert (found.outcome, found.code) == ("unclear", "rate_limited")


@pytest.mark.parametrize(
    ("answers", "queued", "leaves"),
    [
        ([pull()], False, policy.GONE),  # not in the queue any more: its queue may have merged it
        (
            [pull("MQE_1"), {"data": {"dequeuePullRequest": {"mergeQueueEntry": {"id": "MQE_1"}}}}],
            True,
            policy.REMOVED,
        ),
        ([pull("MQE_1"), ERROR], True, None),  # the mutation erred: not known to be out, and nothing is read for it
        ([pull(ident=None)], False, policy.GONE),
    ],
)
def test_queued_and_dequeue(answers: list[dict[str, Any]], queued: bool, leaves: str | None) -> None:
    github = GitHub()
    github.on("POST", "/graphql", httpx.Response(200, json=answers[0]))
    assert writer(github).queued(REQUEST) is queued
    github.on("POST", "/graphql", *(httpx.Response(200, json=answer) for answer in answers))
    assert writer(github).dequeue(REQUEST) == leaves


@pytest.mark.parametrize(
    "answer",
    [
        {},
        {"data": None},
        {"data": []},
        {"data": {"dequeuePullRequest": None}},
        {"data": {"dequeuePullRequest": "x"}},
        {"data": {"dequeuePullRequest": {"mergeQueueEntry": None}}},
        {"data": {"dequeuePullRequest": {"mergeQueueEntry": {"id": ""}}}},
        {"data": {"dequeuePullRequest": {"mergeQueueEntry": {"id": "MQE_2"}}}},  # another entry than the one it held
        {"data": {"dequeuePullRequest": {"mergeQueueEntry": {"id": "MQE_1"}}}, "errors": "x"},
    ],
)
@pytest.mark.parametrize("after", [None, "MQE_1"])
def test_a_dequeue_counts_only_with_the_entry_it_removed(answer: dict[str, Any], after: str | None) -> None:
    """Review 2 of #5144: HTTP 200 without errors whose data is missing, malformed or names another entry says nothing
    of the removal, so the pull request is not known to be out, whatever a further read would show (`after`). Review 2
    of #5209: none is made (KONZEPT E-93). Red before: the pull request was read a second time, and one that read shows
    outside the queue was `GONE`."""
    github = GitHub()
    github.on("POST", "/graphql", *(httpx.Response(200, json=found) for found in (pull("MQE_1"), answer, pull(after))))
    assert writer(github).dequeue(REQUEST) is None
    assert len(github.seen) == 2  # the read before the removal and the removal


@pytest.mark.parametrize("entry", [{}, {"id": None}, {"id": ""}, {"id": 7}, "MQE_1", []])
def test_a_queue_entry_without_its_id_is_never_taken_for_none(entry: object) -> None:
    """Review 2 of #5209: GitHub names a queue entry, but not by an ID. The pull request waits in the queue then, so a
    dequeue is never `GONE`, sends nothing and keeps the request enqueued. Red before: it was taken for no entry."""
    answer: dict[str, Any] = pull()
    answer["data"]["repository"]["pullRequest"]["mergeQueueEntry"] = entry
    github = GitHub()
    github.on("POST", "/graphql", httpx.Response(200, json=answer))
    assert writer(github).dequeue(REQUEST) is None
    assert len(github.seen) == 1
    with pytest.raises(WriterError, match="invalid_answer"):
        writer(github).queued(REQUEST)


@pytest.mark.parametrize("repository", [{}, {"pullRequest": {"id": "PR_1"}}], ids=["pull request", "queue entry"])
def test_an_answer_that_leaves_a_field_out_is_no_absence(repository: dict[str, Any]) -> None:
    """Review 2 of #5251: GitHub's answer leaves out the pull request or its queue entry instead of naming it null. It
    tells nothing, so the request stays enqueued and nothing is sent. Red before: it was taken for out of the queue."""
    github = GitHub()
    github.on("POST", "/graphql", httpx.Response(200, json={"data": {"repository": repository}}))
    assert writer(github).dequeue(REQUEST) is None
    assert len(github.seen) == 1
    with pytest.raises(WriterError, match="invalid_answer"):
        writer(github).queued(REQUEST)


def test_a_dequeue_github_does_not_answer_is_not_known_to_be_out() -> None:
    github = GitHub()
    github.on("POST", "/graphql", httpx.Response(502))
    assert writer(github).dequeue(REQUEST) is None
    with pytest.raises(WriterError, match="http_502"):
        writer(github).queued(REQUEST)


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (BROKEN, "graphql_error"),
        (FORBIDDEN, "graphql_error"),
        ({"data": {}}, "invalid_answer"),
        (NO_ID, "invalid_answer"),
        (NOT_AN_OBJECT, "invalid_answer"),
        # `NOT_FOUND` without a repository named null (Review 2 of #5291; red before: taken for out of the queue)
        *(({**answer, "errors": GONE["errors"]}, "invalid_answer") for answer in NO_REPOSITORY),
    ],
)
def test_an_answer_that_tells_nothing_is_never_out_of_the_queue(answer: dict[str, Any], code: str) -> None:
    """HTTP 200 with errors and no pull request is no unknown pull request: the request stays enqueued."""
    github = GitHub()
    github.on("POST", "/graphql", httpx.Response(200, json=answer))
    assert writer(github).dequeue(REQUEST) is None
    with pytest.raises(WriterError, match=code):
        writer(github).queued(REQUEST)


@pytest.mark.parametrize("answer", [UNKNOWN, GONE])
def test_a_pull_request_github_does_not_know_is_out_of_the_queue(answer: dict[str, Any]) -> None:
    github = GitHub()
    github.on("POST", "/graphql", httpx.Response(200, json=answer))
    assert writer(github).queued(REQUEST) is False
    github.on("POST", "/graphql", httpx.Response(200, json=answer))
    assert writer(github).dequeue(REQUEST) == policy.GONE


PULL = "/repos/dfxswiss/agent/pulls/7"


@pytest.mark.parametrize(
    ("body", "found"),
    [
        ({"merged": True, "head": {"sha": HEAD}, "merge_commit_sha": MERGED}, MERGED),
        ({"merged": True, "head": {"sha": "d" * 40}, "merge_commit_sha": MERGED}, None),
        ({"merged": False, "head": {"sha": HEAD}, "merge_commit_sha": None}, None),
        ({"merged": True, "head": "x", "merge_commit_sha": MERGED}, None),
        ({"merged": 1, "head": {"sha": HEAD}, "merge_commit_sha": MERGED}, None),
    ],
)
def test_merged_at_names_only_a_merge_of_the_pinned_head(body: dict[str, Any], found: str | None) -> None:
    github = GitHub()
    github.on("GET", PULL, httpx.Response(200, json=body))
    assert writer(github).merged_at(REQUEST) == found


@pytest.mark.parametrize(
    "sha", ["not-a-sha", None, "missing", 7, MERGED.upper()], ids=["invalid", "null", "missing", "number", "upper"]
)
def test_a_merge_of_the_pinned_head_without_a_valid_commit_tells_nothing(sha: Any) -> None:
    """Review 2 of #4187 at 515e2272: GitHub says merged at exactly the pinned head, but names no valid merge commit.
    That is no "not merged": the read raises `invalid_answer`, so no caller records a refusal of a pull request
    GitHub merged (the executor leaves the request to its lease or reads again). Red at 515e2272: it answered None."""
    body: dict[str, Any] = {"merged": True, "head": {"sha": HEAD}}
    if sha != "missing":
        body["merge_commit_sha"] = sha
    github = GitHub()
    github.on("GET", PULL, httpx.Response(200, json=body))
    with pytest.raises(WriterError, match="invalid_answer"):
        writer(github).merged_at(REQUEST)


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (httpx.Response(500), "http_500"),
        (httpx.ReadTimeout("slow"), "timeout"),
        (httpx.ConnectError("x"), "unreachable"),
        (httpx.Response(200, json=[1]), "invalid_answer"),
    ],
)
def test_a_failed_read_raises(answer: httpx.Response | Exception, code: str) -> None:
    github = GitHub()
    github.on("GET", PULL, answer)
    with pytest.raises(WriterError, match=code):
        writer(github).merged_at(REQUEST)


def test_there_is_no_separate_merge_app() -> None:
    """One App of DFX Agent (the owner's decision of 2026-12-19): the hub knows no variable of a separate merge App,
    so setting one refuses its start like any unknown `AGENT_HUB_*` name."""
    environ = hub_environ()
    assert not hasattr(load_config(environ), "merge_app")
    for name in ("AGENT_HUB_MERGE_APP_ID", "AGENT_HUB_MERGE_APP_INSTALLATION_ID", "AGENT_HUB_MERGE_APP_KEY"):
        with pytest.raises(ConfigError, match=name):
            load_config({**environ, name: "11"})


class MeteredTokens(Tokens):
    """The fake provider with the installation the hub's meter names (`HubTokens.meter_identity`)."""

    meter_identity = "installation:6080269"


def test_every_answer_and_every_rate_limit_of_the_writer_is_in_the_hub_meter(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1914 section 2a (review finding 1): the writer's credential appears in the capacity view and a rate limit of
    its merge is a held write, a defect; red before, when the hub's own clients were measured nowhere."""
    meter = hub_meter.Meter()
    monkeypatch.setattr(hub_meter, "METER", meter)
    github = GitHub()
    reset = "1800000900"
    limited = {"x-ratelimit-limit": "5000", "x-ratelimit-remaining": "0", "x-ratelimit-reset": reset}
    github.on("PUT", MERGE, httpx.Response(403, headers={**limited, "x-ratelimit-resource": "core"}, json={}))
    assert writer(github, MeteredTokens()).merge(REQUEST, "squash").code == "rate_limited"
    github.on("POST", "/graphql", httpx.Response(200, headers={"x-ratelimit-remaining": "40"}, json=LIMIT))
    with pytest.raises(WriterError, match="rate_limited"):
        writer(github, MeteredTokens()).queued(REQUEST)
    taken = {(item.identity, item.resource): item for item in meter.drain()}
    core = taken[("installation:6080269", "core")]
    assert (core.limit, core.remaining, core.reset) == (5000, 0, int(reset))
    # the `403` of GitHub's rate limit is no counted request (ADR-2032 S0, the one count the meter takes), but a hold
    assert (dict(core.counted), dict(core.held)) == ({}, {"write": 1})
    graphql = taken[("installation:6080269", "graphql")]  # a `200` with `RATE_LIMITED`: counted, and a hold
    assert (dict(graphql.counted), dict(graphql.held)) == ({"write": 1}, {"write": 1})
    # a token source without an installation (a test's fake) is measured nowhere
    github.on("PUT", MERGE, httpx.Response(200, json={"merged": True, "sha": MERGED}))
    writer(github).merge(REQUEST, "squash")
    assert meter.drain() == []


class TwoInstallations(MeteredTokens):
    """The fake provider with a further installation (`HubTokens.metered_token`, ADR-2842)."""

    further = "installation:7373"

    def metered_token(self, repo: str, permissions: Mapping[str, str], *, org: str) -> tuple[str, str]:
        served = self.further if repo.startswith("gift-org/") else self.meter_identity
        return self.token(repo, permissions, org=org), served


def test_each_request_is_metered_under_the_installation_of_its_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    meter = hub_meter.Meter()
    monkeypatch.setattr(hub_meter, "METER", meter)
    github, gift = GitHub(), replace(REQUEST, repo="gift-org/shop")
    limited = {"x-ratelimit-limit": "5000", "x-ratelimit-remaining": "0", "x-ratelimit-reset": "1800000900"}
    github.on("PUT", MERGE.replace("dfxswiss/agent", gift.repo), httpx.Response(403, headers=limited, json={}))
    assert writer(github, TwoInstallations()).merge(gift, "squash").code == "rate_limited"
    github.on("POST", "/graphql", httpx.Response(200, headers={"x-ratelimit-remaining": "40"}, json=LIMIT))
    with pytest.raises(WriterError, match="rate_limited"):
        writer(github, TwoInstallations()).queued(gift)
    taken = {(item.identity, item.resource): dict(item.held) for item in meter.drain()}
    assert taken == {("installation:7373", "core"): {"write": 1}, ("installation:7373", "graphql"): {"write": 1}}
    merged = httpx.Response(200, headers={"x-ratelimit-remaining": "9"}, json={"merged": True, "sha": MERGED})
    github.on("PUT", MERGE, merged)
    writer(github, TwoInstallations()).merge(REQUEST, "squash")
    assert {item.identity for item in meter.drain()} == {"installation:6080269"}


def test_an_answer_is_metered_under_the_installation_of_its_token_also_when_that_ended_meanwhile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The further installation ends while GitHub is asked: its answer and its rate limit stay its own; before, both
    went to the provider's own installation."""
    meter = hub_meter.Meter()
    monkeypatch.setattr(hub_meter, "METER", meter)
    github, gift, tokens = GitHub(), replace(REQUEST, repo="gift-org/shop"), TwoInstallations()

    def ended_meanwhile(request: httpx.Request) -> httpx.Response:
        tokens.further = tokens.meter_identity
        return github(request)

    told = {"x-ratelimit-limit": "5000", "x-ratelimit-remaining": "40", "x-ratelimit-reset": "1800000900"}
    github.on("POST", "/graphql", httpx.Response(200, headers=told, json=LIMIT))
    asking = AppWriter(tokens, access=lambda _org, _repo: True, transport=httpx.MockTransport(ended_meanwhile))
    with pytest.raises(WriterError, match="rate_limited"):
        asking.queued(gift)
    taken = {(item.identity, item.resource): (item.remaining, dict(item.held)) for item in meter.drain()}
    assert taken == {("installation:7373", "graphql"): (40, {"write": 1})}


def test_a_second_attempt_with_a_token_of_another_installation_is_metered_there(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GitHub answers `401` to the token of an installation that another one replaced meanwhile: each answer goes to
    the installation of its own token; before, both went to the first one's."""
    meter = hub_meter.Meter()
    monkeypatch.setattr(hub_meter, "METER", meter)
    github, gift, tokens = GitHub(), replace(REQUEST, repo="gift-org/shop"), TwoInstallations()

    def replaced_meanwhile(request: httpx.Request) -> httpx.Response:
        tokens.further = "installation:8484"
        return github(request)

    def told(status: int, remaining: int) -> httpx.Response:
        left = {"x-ratelimit-limit": "5000", "x-ratelimit-remaining": str(remaining), "x-ratelimit-reset": "1800000900"}
        return httpx.Response(status, headers=left, json={"merged": False})

    github.on("GET", PULL.replace("dfxswiss/agent", gift.repo), told(401, 70), told(200, 4000))
    asking = AppWriter(tokens, access=lambda _org, _repo: True, transport=httpx.MockTransport(replaced_meanwhile))
    assert asking.merged_at(gift) is None
    assert {item.identity: item.remaining for item in meter.drain()} == {
        "installation:7373": None,  # counted there, but a `401` tells nothing about the rate limit (`Meter.headers`)
        "installation:8484": 4000,
    }


WORKFLOW_WORDS = (
    "refusing to allow a GitHub App to create or update workflow `.github/workflows/ci.yml` without `workflows`"
    " permission"
)
"""GitHub's refusal of a GitHub App's write of a workflow file without the permission `workflows`."""


def test_a_head_that_changes_a_workflow_file_asks_for_merge_workflows_and_every_other_for_merge() -> None:
    """ADR-1759 section 3: `workflows` write for a head that changes a file below `.github/workflows/` and for one not
    known, the smaller token of `merge` for every other head, whatever the merge method (least privilege); the shared
    provider maps each set to its operation of `dfx_app.json`. The token of `merge.workflows` is asked once, right
    before the merge call, and used for it (the provider never keeps it, so each ask is an exchange); the kept token of
    `merge` is asked before the write and for it."""
    from agent_hub.dfx_app.tokens import HubTokens  # noqa: PLC0415

    assert dict(WORKFLOWS) == {"contents": "write", "metadata": "read", "pull_requests": "write", "workflows": "write"}
    operations = HubTokens(lambda: None)
    assert (operations._operation(WORKFLOWS), operations._operation(WRITE)) == ("merge.workflows", "merge")
    for method in ("squash", "merge", "rebase"):
        for request, scope in ((WORKFLOW_HEAD, WORKFLOWS), (UNKNOWN_HEAD, WORKFLOWS), (REQUEST, WRITE)):
            github, tokens = GitHub(), Tokens()
            github.on("PUT", MERGE, httpx.Response(200, json={"merged": True, "sha": MERGED}))
            assert writer(github, tokens).merge(request, method).outcome == "merged"
            asks = 1 if scope is WORKFLOWS else 2
            assert tokens.asked == [("dfxswiss/agent", dict(scope))] * asks, (method, request.workflows)
            assert [sent.headers["Authorization"] for sent in github.seen] == [f"token t{asks}"]
    # the default of a request whose facts nobody read is the third state: not known
    assert Pinned("r", "dfxswiss/agent", 7, "develop", HEAD, "v", 0).workflows is None


def tokens_of(seen: list[httpx.Request], tokens: Tokens) -> list[dict[str, str]]:
    """The permissions of the token each write in `seen` was sent with (`Tokens` names its tokens `t<ask>`)."""
    return [tokens.asked[int(request.headers["Authorization"].removeprefix("token t")) - 1][1] for request in seen]


@pytest.mark.parametrize("method", ["merge", "rebase", "squash"])
def test_a_refusal_naming_workflows_leads_to_exactly_one_more_write_with_the_larger_token(method: str) -> None:
    """A merge commit or a rebase carries every commit of the head while the file list shows only their sum: GitHub may
    refuse the write with `merge` of a head whose fact is false. Only its refusal naming `workflows` leads to exactly
    one more write, with `merge.workflows`, at the same pinned head (`AppWriter._again`); its second refusal naming
    `workflows` ends by name, and nothing goes a third time."""
    github, tokens = GitHub(), Tokens()
    named = httpx.Response(403, json={"message": WORKFLOW_WORDS})
    github.on("PUT", MERGE, named, httpx.Response(200, json={"merged": True, "sha": MERGED}))
    found = writer(github, tokens).merge(REQUEST, method)
    assert (found.outcome, found.merge_sha) == ("merged", MERGED)
    assert tokens_of(github.seen, tokens) == [dict(WRITE), dict(WORKFLOWS)]
    assert [json.loads(put.content) for put in github.seen] == [{"sha": HEAD, "merge_method": method}] * 2
    github, tokens = GitHub(), Tokens()
    github.on("PUT", MERGE, httpx.Response(422, json={"message": WORKFLOW_WORDS}))
    found = writer(github, tokens).merge(REQUEST, method)
    assert (found.outcome, found.code) == ("refused", WORKFLOWS_REFUSED)
    assert tokens_of(github.seen, tokens) == [dict(WRITE), dict(WORKFLOWS)]  # the second refusal ends it


@pytest.mark.parametrize(
    "first",
    [
        httpx.Response(403, json={"message": "Resource not accessible by integration"}),
        httpx.Response(405, json={"message": "Pull Request is not mergeable"}),
        httpx.Response(502),
        httpx.Response(403, headers={"retry-after": "60"}, json={"message": WORKFLOW_WORDS}),
        httpx.ReadTimeout("slow"),
    ],
)
def test_no_other_answer_leads_to_a_write_with_the_larger_token(first: httpx.Response | Exception) -> None:
    """A refusal for another reason, a `5xx`, the rate limit and a timeout never lead to the second write: `workflows`
    write stays bound to GitHub's own word that the merge changes a workflow file."""
    github, tokens = GitHub(), Tokens()
    github.on("PUT", MERGE, first)
    found = writer(github, tokens).merge(REQUEST, "merge")
    assert found.code != WORKFLOWS_REFUSED
    assert len(github.seen) == 1
    assert dict(WORKFLOWS) not in [scope for _repo, scope in tokens.asked]


@pytest.mark.parametrize("code", ["permission_missing", "not_granted", "scope_refused"])
def test_the_token_of_the_second_write_refused(code: str) -> None:
    """GitHub named `workflows`, but the source does not give `merge.workflows`: for good it ends by name, a passing
    refusal is unclear - nothing written a second time either way."""
    github = GitHub()
    github.on("PUT", MERGE, httpx.Response(403, json={"message": WORKFLOW_WORDS}))
    found = writer(github, WithoutWorkflows(code)).merge(REQUEST, "merge")
    lasting = code != "scope_refused"
    expected = ("refused", WORKFLOWS_REFUSED) if lasting else ("unclear", f"token_{code}")
    assert (found.outcome, found.code) == expected
    assert len(github.seen) == 1


@pytest.mark.parametrize(
    ("request_", "scope"), [(WORKFLOW_HEAD, WORKFLOWS), (UNKNOWN_HEAD, WORKFLOWS), (REQUEST, WRITE)]
)
def test_the_enqueue_takes_the_token_of_the_merge_and_the_dequeue_the_smaller_one(
    request_: Pinned, scope: Mapping[str, str]
) -> None:
    github, tokens = GitHub(), Tokens()
    github.on("PUT", MERGE, httpx.Response(405, json=QUEUE))
    github.on(
        "POST",
        "/graphql",
        httpx.Response(200, json=pull()),
        httpx.Response(200, json={"data": {"enqueuePullRequest": {"mergeQueueEntry": {"id": "MQE_1"}}}}),
    )
    assert writer(github, tokens).merge(request_, "squash").outcome == "enqueued"
    # the token before the write (for the merge itself with `WORKFLOWS`, never kept), the merge, the read, the enqueue
    before = [dict(scope)] if scope is WORKFLOWS else [dict(scope), dict(scope)]
    assert [found for _repo, found in tokens.asked] == [*before, dict(READ), dict(scope)]
    github.on(
        "POST",
        "/graphql",
        httpx.Response(200, json=pull("MQE_1")),
        httpx.Response(200, json={"data": {"dequeuePullRequest": {"mergeQueueEntry": {"id": "MQE_1"}}}}),
    )
    tokens.asked.clear()
    assert writer(github, tokens).dequeue(request_) == policy.REMOVED
    assert [found for _repo, found in tokens.asked] == [dict(READ), dict(WRITE)]  # it changes no file


@pytest.mark.parametrize("request_", [WORKFLOW_HEAD, REQUEST])
@pytest.mark.parametrize("status", [403, 422])
def test_github_s_refusal_for_the_missing_workflows_permission_is_named(request_: Pinned, status: int) -> None:
    """The refusal ends the request with its own reason (`policy.WORKFLOWS_REFUSED`): at once after a write with
    `merge.workflows`, after the one write more where the kept facts said that the head changes no workflow file."""
    github = GitHub()
    github.on("PUT", MERGE, httpx.Response(status, json={"message": WORKFLOW_WORDS, "status": str(status)}))
    found = writer(github).merge(request_, "squash")
    assert (found.outcome, found.code) == ("refused", WORKFLOWS_REFUSED)
    assert len(github.seen) == (1 if request_.workflows else 2)
    # a 403 of the rate limit stays unclear, whatever its words
    github = GitHub()
    github.on("PUT", MERGE, httpx.Response(403, headers={"retry-after": "60"}, json={"message": WORKFLOW_WORDS}))
    assert writer(github).merge(request_, "squash").code == "rate_limited"


ENQUEUE_REFUSED = {
    "data": {"enqueuePullRequest": None},
    "errors": [{"type": "FORBIDDEN", "path": ["enqueuePullRequest"], "message": WORKFLOW_WORDS}],
}
"""GitHub's error of an enqueue it refuses for the missing permission `workflows`."""


def enqueues(github: GitHub) -> list[httpx.Request]:
    """The enqueue mutations among the requests `github` saw."""
    return [sent for sent in github.seen if b"enqueuePullRequest" in sent.content]


def reads(github: GitHub) -> int:
    """How often the writer read the pull request at GitHub (`AppWriter._pull`)."""
    return sum(b"pullRequest(number" in sent.content for sent in github.seen)


def test_an_enqueue_refused_for_the_missing_workflows_permission_is_named_without_a_read() -> None:
    """GitHub's error naming `workflows` is its definite refusal: classed at once, with no read after it (KONZEPT
    E-93), so neither a read that fails nor one that answers anything hides it; only an error for another reason is
    settled by the one read as before."""
    github = GitHub()
    github.on("PUT", MERGE, httpx.Response(405, json=QUEUE))
    github.on("POST", "/graphql", *(httpx.Response(200, json=found) for found in (pull(), ENQUEUE_REFUSED)))
    found = writer(github).merge(WORKFLOW_HEAD, "squash")
    assert (found.outcome, found.code) == ("refused", WORKFLOWS_REFUSED)
    assert reads(github) == 1  # the read before the mutation alone
    other = {"errors": [{"type": "UNPROCESSABLE", "message": "Pull request is in clean status"}]}
    github = GitHub()
    github.on("PUT", MERGE, httpx.Response(405, json=QUEUE))
    github.on("POST", "/graphql", *(httpx.Response(200, json=found) for found in (pull(), other, pull("MQE_1"))))
    assert writer(github).merge(WORKFLOW_HEAD, "squash").outcome == "enqueued"  # GitHub's read shows it queued
    assert reads(github) == 2
    github = GitHub()
    github.on("PUT", MERGE, httpx.Response(405, json=QUEUE))
    lost = (httpx.Response(200, json=pull()), httpx.Response(200, json=other), httpx.Response(502))
    github.on("POST", "/graphql", *lost)
    found = writer(github).merge(WORKFLOW_HEAD, "squash")
    assert (found.outcome, found.code) == ("enqueued", "unclear")  # the executor's look settles it (`executor._look`)
    assert reads(github) == 2


def test_an_enqueue_refusal_naming_workflows_leads_to_exactly_one_more_enqueue_with_the_larger_token() -> None:
    """At the enqueue as at the merge call: an error naming `workflows` of the enqueue with `merge` leads to exactly one
    enqueue more with `merge.workflows` of the same pinned head; its second such error ends by name, an error for
    another reason leads to none. The pull request is read once before the first enqueue and never after an error
    naming `workflows`."""
    done = {"data": {"enqueuePullRequest": {"mergeQueueEntry": {"id": "MQE_1"}}}}
    github, tokens = GitHub(), Tokens()
    github.on("PUT", MERGE, httpx.Response(405, json=QUEUE))
    github.on("POST", "/graphql", *(httpx.Response(200, json=found) for found in (pull(), ENQUEUE_REFUSED, done)))
    assert writer(github, tokens).merge(REQUEST, "merge").outcome == "enqueued"
    assert tokens_of(enqueues(github), tokens) == [dict(WRITE), dict(WORKFLOWS)]
    assert [json.loads(sent.content)["variables"]["head"] for sent in enqueues(github)] == [HEAD, HEAD]
    assert reads(github) == 1
    github, tokens = GitHub(), Tokens()
    github.on("PUT", MERGE, httpx.Response(405, json=QUEUE))
    answers = (pull(), ENQUEUE_REFUSED, ENQUEUE_REFUSED)
    github.on("POST", "/graphql", *(httpx.Response(200, json=found) for found in answers))
    found = writer(github, tokens).merge(REQUEST, "merge")
    assert (found.outcome, found.code) == ("refused", WORKFLOWS_REFUSED)
    assert tokens_of(enqueues(github), tokens) == [dict(WRITE), dict(WORKFLOWS)]
    assert reads(github) == 1  # a definite second refusal is never read again, so a failed read cannot hide it
    other = {"errors": [{"type": "UNPROCESSABLE", "message": "Pull request is in clean status"}]}
    github, tokens = GitHub(), Tokens()
    github.on("PUT", MERGE, httpx.Response(405, json=QUEUE))
    github.on("POST", "/graphql", *(httpx.Response(200, json=found) for found in (pull(), other, pull())))
    found = writer(github, tokens).merge(REQUEST, "merge")
    assert (found.outcome, found.code) == ("refused", "queue_refused")
    assert len(enqueues(github)) == 1
    assert reads(github) == 2
    assert dict(WORKFLOWS) not in [scope for _repo, scope in tokens.asked]


class Changing(Tokens):
    """A token source whose answer changes: the asks named in `refused` (counted from 1) are refused with their code,
    every other ask is given."""

    def __init__(self, refused: Mapping[int, str]) -> None:
        super().__init__()
        self.refused = dict(refused)

    def token(self, repo: str, permissions: Mapping[str, str], *, org: str) -> str:
        found = super().token(repo, permissions, org=org)
        code = self.refused.get(len(self.asked))
        if code is not None:
            raise TokenUnavailable(code)
        return found


@pytest.mark.parametrize(("code", "expected"), [("permission_missing", "refused"), ("throttled", "unclear")])
@pytest.mark.parametrize("ask", [3, 4])
def test_the_larger_token_refused_where_the_second_merge_call_is_sent(code: str, expected: str, ask: int) -> None:
    """The one write more asks its token where it sends (ask 3), and again after GitHub's `401` (ask 4): a refusal for
    good there ends by name, a passing one is unclear - never `WriterError`, which the executor would record as
    unwritten and try again without end. Asks: the check of `_chosen` (1), the first merge call (2)."""
    github, tokens = GitHub(), Changing({ask: code})
    named = httpx.Response(403, json={"message": WORKFLOW_WORDS})
    github.on("PUT", MERGE, named, httpx.Response(401, json={"message": "Bad credentials"}))
    found = writer(github, tokens).merge(REQUEST, "squash")
    lasting = (expected, WORKFLOWS_REFUSED if expected == "refused" else f"token_{code}")
    assert (found.outcome, found.code) == lasting
    assert len(github.seen) == ask - 2  # the refused ask sends nothing
    assert tokens.asked[2][1] == dict(WORKFLOWS)


@pytest.mark.parametrize(("code", "expected"), [("not_granted", "refused"), ("unreachable", "unclear")])
@pytest.mark.parametrize("ask", [5, 6])
def test_the_larger_token_refused_where_the_second_enqueue_is_sent(code: str, expected: str, ask: int) -> None:
    """The same at the enqueue: a refused token of the second enqueue (ask 5, or ask 6 after GitHub's `401`) means it
    was not sent, so it is never `enqueued`. Asks: `_chosen` (1), the merge call (2), the read (3), the first enqueue
    (4)."""
    github, tokens = GitHub(), Changing({ask: code})
    github.on("PUT", MERGE, httpx.Response(405, json=QUEUE))
    github.on(
        "POST",
        "/graphql",
        httpx.Response(200, json=pull()),
        httpx.Response(200, json=ENQUEUE_REFUSED),
        httpx.Response(401, json={"message": "Bad credentials"}),
    )
    found = writer(github, tokens).merge(REQUEST, "squash")
    assert (found.outcome, found.code) == (expected, WORKFLOWS_REFUSED if expected == "refused" else f"token_{code}")
    assert len(enqueues(github)) == ask - 4
    assert reads(github) == 1


class Revoked(Tokens):
    """A token source that gives `merge.workflows` for the first `given` asks and refuses it for good after them, as
    an installation whose organization took `workflows` back between two asks; `merge` stays given."""

    def __init__(self, given: int) -> None:
        super().__init__()
        self.given = given

    def token(self, repo: str, permissions: Mapping[str, str], *, org: str) -> str:
        found = super().token(repo, permissions, org=org)
        if "workflows" in permissions and len(self.asked) > self.given:
            raise TokenUnavailable("permission_missing")
        return found


def test_the_larger_token_taken_back_at_the_write_of_a_workflow_head_ends_by_name() -> None:
    """The same mistake at the first write of a head that changes a workflow file: `_chosen` got `merge.workflows` for
    the merge call, the write's second ask after GitHub's `401` is refused for good. Nothing was sent with it, and the
    rule of `_chosen` decides as before the write: refused by name, never unwritten to be tried again without end."""
    github, tokens = GitHub(), Revoked(given=1)
    github.on("PUT", MERGE, httpx.Response(401, json={"message": "Bad credentials"}))
    found = writer(github, tokens).merge(WORKFLOW_HEAD, "squash")
    assert (found.outcome, found.code) == ("refused", WORKFLOWS_REFUSED)
    assert len(github.seen) == 1
    # a head whose facts do not tell is decided by GitHub's answer instead: unwritten, asked again
    github = GitHub()
    github.on("PUT", MERGE, httpx.Response(401, json={"message": "Bad credentials"}))
    with pytest.raises(WriterError, match="token_permission_missing"):
        writer(github, Revoked(given=1)).merge(UNKNOWN_HEAD, "squash")


def test_a_refused_token_of_the_first_enqueue_is_unwritten_never_enqueued() -> None:
    """The mutation's token refused (ask 4) means nothing was sent: `WriterError`, which the executor records as
    unwritten, never `enqueued`, which would make it wait for a queue entry GitHub never got."""
    github = GitHub()
    github.on("PUT", MERGE, httpx.Response(405, json=QUEUE))
    github.on("POST", "/graphql", httpx.Response(200, json=pull()))
    with pytest.raises(WriterError, match="token_throttled"):
        writer(github, Changing({4: "throttled"})).merge(REQUEST, "squash")
    assert enqueues(github) == []


@pytest.mark.parametrize(
    "message",
    [
        {"text": WORKFLOW_WORDS},
        [WORKFLOW_WORDS],
        "refusing to allow a GitHub App to create or update workflow `a.yml` without `workflows` permissions",
        "without `workflows` permission",
        "the workflow `a.yml` changed without workflow permission",
    ],
)  # fmt: skip
def test_no_other_message_asks_for_the_larger_token(message: object) -> None:
    """Only GitHub's own refusal text counts: a message that is no string (its words inside a nested object), a word
    that only begins like GitHub's (`permissions`) and another wording never lead to the write with `merge.workflows`;
    the larger token is never asked."""
    github, tokens = GitHub(), Tokens()
    github.on("PUT", MERGE, httpx.Response(403, json={"message": message}))
    found = writer(github, tokens).merge(REQUEST, "squash")
    assert (found.outcome, found.code) == ("refused", "http_403")
    assert len(github.seen) == 1
    assert dict(WORKFLOWS) not in [scope for _repo, scope in tokens.asked]
    refused = {"errors": [{"type": "FORBIDDEN", "message": message}]}
    github, tokens = GitHub(), Tokens()
    github.on("PUT", MERGE, httpx.Response(405, json=QUEUE))
    github.on("POST", "/graphql", *(httpx.Response(200, json=found) for found in (pull(), refused, pull())))
    found = writer(github, tokens).merge(REQUEST, "squash")
    assert (found.outcome, found.code) == ("refused", "queue_refused")
    assert len(enqueues(github)) == 1
    assert dict(WORKFLOWS) not in [scope for _repo, scope in tokens.asked]


@pytest.mark.parametrize(
    "message",
    [
        f"Merge refused by a required check: '{WORKFLOW_WORDS}'",
        f"Repository rule violations found; {WORKFLOW_WORDS}",
        f"{WORKFLOW_WORDS} (quoted from the pull request's body)",
        f"{WORKFLOW_WORDS}\n{WORKFLOW_WORDS}",
        f"Pull request {WORKFLOW_WORDS} (enqueuePullRequest)",
    ],
)
def test_a_quoted_or_embedded_refusal_never_asks_for_the_larger_token(message: str) -> None:
    """Security (Review 2 of #4101, finding 1): GitHub's words count only as the whole message. A message that quotes
    them, embeds them in other text or repeats them is no refusal for the missing permission `workflows`: the merge
    call ends `http_403` and the enqueue is settled by the one read, and `merge.workflows` is never asked."""
    github, tokens = GitHub(), Tokens()
    github.on("PUT", MERGE, httpx.Response(403, json={"message": message}))
    found = writer(github, tokens).merge(REQUEST, "squash")
    assert (found.outcome, found.code) == ("refused", "http_403")
    assert len(github.seen) == 1
    assert dict(WORKFLOWS) not in [scope for _repo, scope in tokens.asked]
    refused = {"data": {"enqueuePullRequest": None}, "errors": [{"type": "FORBIDDEN", "message": message}]}
    github, tokens = GitHub(), Tokens()
    github.on("PUT", MERGE, httpx.Response(405, json=QUEUE))
    github.on("POST", "/graphql", *(httpx.Response(200, json=found) for found in (pull(), refused, pull())))
    found = writer(github, tokens).merge(REQUEST, "squash")
    assert (found.outcome, found.code) == ("refused", "queue_refused")
    assert len(enqueues(github)) == 1
    assert dict(WORKFLOWS) not in [scope for _repo, scope in tokens.asked]


REFUSAL_ITEM = {"type": "FORBIDDEN", "path": ["enqueuePullRequest"], "message": WORKFLOW_WORDS}
MALFORMED: tuple[Any, ...] = ({}, False, 0, [], "")
"""Values of `enqueuePullRequest` that are neither absent nor null: malformed enqueue data (Review 2 of #4187)."""
CONTRADICTING: tuple[dict[str, Any], ...] = (
    {"type": "NOT_FOUND", "path": ["dequeuePullRequest"], "message": WORKFLOW_WORDS},
    {"type": "FORBIDDEN", "path": ["dequeuePullRequest"], "message": WORKFLOW_WORDS},
    {"type": "NOT_FOUND", "path": ["enqueuePullRequest"], "message": WORKFLOW_WORDS},
    {"type": "NOT_FOUND", "message": WORKFLOW_WORDS},
    {"type": "FORBIDDEN", "path": ["enqueuePullRequest", "mergeQueueEntry"], "message": WORKFLOW_WORDS},
    {"type": "FORBIDDEN", "path": "enqueuePullRequest", "message": WORKFLOW_WORDS},
    {"type": "FORBIDDEN", "path": [], "message": WORKFLOW_WORDS},
    {"type": ["FORBIDDEN"], "path": ["enqueuePullRequest"], "message": WORKFLOW_WORDS},
)
"""Errors with GitHub's exact words of the refusal that still are not the enqueue's refusal: an error of another field
(`dequeuePullRequest`), of a type that says something else (`NOT_FOUND`), of a field below the enqueue's, or with a
malformed path or type (Review 2 of #4187 at 1b96196d, finding 1)."""


@pytest.mark.parametrize(
    ("answer", "queued"),
    [
        # contradictory: the refusal beside a queue entry GitHub reports as made
        ({"data": {"enqueuePullRequest": {"mergeQueueEntry": {"id": "MQE_1"}}}, "errors": [REFUSAL_ITEM]}, True),
        ({"data": {"enqueuePullRequest": {"mergeQueueEntry": {"id": "MQE_1"}}}, "errors": [REFUSAL_ITEM]}, False),
        ({"data": {"enqueuePullRequest": {"mergeQueueEntry": None}}, "errors": [REFUSAL_ITEM]}, False),
        ({"data": {"enqueuePullRequest": None, "other": {"id": "x"}}, "errors": [REFUSAL_ITEM]}, False),
        ({"data": "enqueued", "errors": [REFUSAL_ITEM]}, False),
        # malformed enqueue data (Review 2 of #4187, finding 1): only an absent field or null is no enqueue data
        *(({"data": {"enqueuePullRequest": value}, "errors": [REFUSAL_ITEM]}, False) for value in MALFORMED),
        # partial: the refusal and another error
        ({"errors": [REFUSAL_ITEM, {"type": "UNPROCESSABLE", "message": "Pull request is in clean status"}]}, False),
        # malformed: an item that is no object, or a message that is no string
        ({"errors": [REFUSAL_ITEM, WORKFLOW_WORDS]}, False),
        ({"errors": [REFUSAL_ITEM, {"type": "FORBIDDEN", "message": None}]}, False),
        # contradictory (Review 2 of #4187 at 1b96196d, finding 1): GitHub's exact words on another field or of a type
        # that says something else
        *(({"data": None, "errors": [REFUSAL_ITEM, item]}, False) for item in CONTRADICTING),
        *(({"data": None, "errors": [item]}, False) for item in CONTRADICTING),
    ],
)
def test_an_enqueue_answer_that_is_no_unambiguous_refusal_is_never_written_again(
    answer: dict[str, Any], queued: bool
) -> None:
    """Security (Review 2 of #4101, finding 1): only an enqueue answer whose every error is GitHub's refusal for the
    missing permission `workflows` and that carries no enqueue data leads to the one enqueue more. A contradictory,
    partial or malformed answer is unclear: one read settles it, the enqueue is never sent a second time and
    `merge.workflows` is never asked."""
    github, tokens = GitHub(), Tokens()
    github.on("PUT", MERGE, httpx.Response(405, json=QUEUE))
    read = pull("MQE_1") if queued else pull()
    github.on("POST", "/graphql", *(httpx.Response(200, json=found) for found in (pull(), answer, read)))
    found = writer(github, tokens).merge(REQUEST, "squash")
    assert found.outcome == ("enqueued" if queued else "refused")
    assert found.code != WORKFLOWS_REFUSED
    assert len(enqueues(github)) == 1
    assert reads(github) == 2
    assert dict(WORKFLOWS) not in [scope for _repo, scope in tokens.asked]


@pytest.mark.parametrize(
    ("data", "refused"),
    [
        ({"absent": True}, True),
        (None, True),
        ({}, True),
        ({"enqueuePullRequest": None}, True),
        *(({"enqueuePullRequest": value}, False) for value in (*MALFORMED, {"mergeQueueEntry": None})),
    ],
)
def test_only_an_absent_or_null_enqueue_field_is_no_enqueue_data(data: Any, refused: bool) -> None:
    """Security (Review 2 of #4187, finding 1): beside GitHub's exact refusal, only an absent `data`, a null one, an
    absent `enqueuePullRequest` or a null one is no enqueue data; every other value of the field is malformed data,
    so the answer is unclear and never leads to `merge.workflows`. Red at f3c694c5 for `{}`, `false`, `0`, `[]`, `""`:
    the truthiness check took them for no data."""
    answer: dict[str, Any] = {"errors": [REFUSAL_ITEM]}
    if data != {"absent": True}:
        answer["data"] = data
    assert enqueue_refused_for_workflows(answer) is refused


@pytest.mark.parametrize(
    ("item", "refused"),
    [
        (REFUSAL_ITEM, True),
        ({"message": WORKFLOW_WORDS}, True),
        ({"type": "UNPROCESSABLE", "message": WORKFLOW_WORDS}, True),
        ({"path": ["enqueuePullRequest"], "message": WORKFLOW_WORDS}, True),
        *((item, False) for item in CONTRADICTING),
    ],
)
def test_every_error_must_be_the_refusal_of_the_enqueue_field_itself(item: dict[str, Any], refused: bool) -> None:
    """Security (Review 2 of #4187 at 1b96196d, finding 1): beside GitHub's exact words, an error counts as the
    enqueue's refusal only when it names no path or exactly `enqueuePullRequest` and no type or a refusal's
    (`FORBIDDEN`, `UNPROCESSABLE`). Red at 1b96196d for every contradicting error: the words alone counted."""
    assert enqueue_refused_for_workflows({"data": None, "errors": [item]}) is refused
    assert enqueue_refused_for_workflows({"data": None, "errors": [REFUSAL_ITEM, item]}) is refused


@pytest.mark.parametrize("request_", [REQUEST, WORKFLOW_HEAD])
@pytest.mark.parametrize("status", [403, 422])
@pytest.mark.parametrize(
    "signs",
    [
        {"merged": True},
        {"merged": True, "sha": MERGED},
        {"sha": MERGED},
        {"merge_commit_sha": MERGED},
        {"merged": "true"},
        {"merged": 1},
    ],
)
def test_a_merge_refusal_beside_a_sign_of_a_merge_is_unclear(
    request_: Pinned, status: int, signs: dict[str, Any]
) -> None:
    """Security (Review 2 of #4187 at 1b96196d, finding 1): GitHub's exact words of the refusal in an answer that also
    says the pull request was merged (`merged`) or names a commit SHA are no refusal as a whole: `unclear`, which the
    executor settles by one read, never the write with `merge.workflows` and never `policy.WORKFLOWS_REFUSED`. Red at
    1b96196d: the words alone led to the wider write."""
    github, tokens = GitHub(), Tokens()
    github.on("PUT", MERGE, httpx.Response(status, json={"message": WORKFLOW_WORDS, **signs}))
    found = writer(github, tokens).merge(request_, "squash")
    assert (found.outcome, found.code) == ("unclear", "contradictory_answer")
    assert len(github.seen) == 1
    if request_ is REQUEST:
        assert dict(WORKFLOWS) not in [scope for _repo, scope in tokens.asked]


class WithoutWorkflows(Tokens):
    """A token source of an installation that grants `merge` but not `workflows`, refusing with `code`."""

    def __init__(self, code: str) -> None:
        super().__init__()
        self.code = code

    def token(self, repo: str, permissions: Mapping[str, str], *, org: str) -> str:
        found = super().token(repo, permissions, org=org)
        if "workflows" in permissions:
            raise TokenUnavailable(self.code)
        return found


@pytest.mark.parametrize("code", ["permission_missing", "not_granted"])
def test_a_workflows_token_the_installation_does_not_grant_ends_the_merge_by_name(code: str) -> None:
    """The shared provider (`permission_missing`) or GitHub's `422` to the exchange (`not_granted`, also of the
    organization's own installation) refuses `merge.workflows` for good while `merge` is given: a head that changes a
    workflow file is refused by name before anything is sent, never put back as `writer_unavailable` to ask again
    without end."""
    github, tokens = GitHub(), WithoutWorkflows(code)
    found = writer(github, tokens).merge(WORKFLOW_HEAD, "squash")
    assert (found.outcome, found.code) == ("refused", WORKFLOWS_REFUSED)
    assert [found for _repo, found in tokens.asked] == [dict(WORKFLOWS), dict(WRITE)]
    assert github.seen == []
    # a head that changes no workflow file merges with the smaller token as before
    github.on("PUT", MERGE, httpx.Response(200, json={"merged": True, "sha": MERGED}))
    assert writer(github, WithoutWorkflows(code)).merge(REQUEST, "squash").outcome == "merged"


@pytest.mark.parametrize("code", ["permission_missing", "not_granted"])
def test_a_head_not_known_is_written_with_merge_and_github_decides(code: str) -> None:
    """A head whose facts do not tell, on an installation without `workflows`: written with `merge`, so a merge that
    changes no workflow file goes through as today, and GitHub's own refusal of one that does ends it by name; the
    writer never gets a right GitHub would not give."""
    github, tokens = GitHub(), WithoutWorkflows(code)
    github.on("PUT", MERGE, httpx.Response(200, json={"merged": True, "sha": MERGED}))
    assert writer(github, tokens).merge(UNKNOWN_HEAD, "squash").outcome == "merged"
    assert [found for _repo, found in tokens.asked] == [dict(WORKFLOWS), dict(WRITE), dict(WRITE)]
    assert [request.headers["Authorization"] for request in github.seen] == ["token t3"]  # the token of `merge`
    github = GitHub()
    github.on("PUT", MERGE, httpx.Response(403, json={"message": WORKFLOW_WORDS}))
    found = writer(github, WithoutWorkflows(code)).merge(UNKNOWN_HEAD, "squash")
    assert (found.outcome, found.code) == ("refused", WORKFLOWS_REFUSED)
    assert len(github.seen) == 1


@pytest.mark.parametrize("request_", [WORKFLOW_HEAD, UNKNOWN_HEAD])
@pytest.mark.parametrize("code", ["scope_refused", "unreachable", "throttled"])
def test_a_passing_refusal_of_the_workflows_token_is_retried_not_ended(request_: Pinned, code: str) -> None:
    """A refusal that is not lasting - the organization's own installation answers a `5xx`, a `429`, a rate-limit `403`
    and a malformed answer with `scope_refused` or `unreachable` (`test_github_access.py`) - raises as before while
    `merge` is given, so the executor puts the request back and asks again; nothing is sent, nothing ends."""
    github = GitHub()
    with pytest.raises(WriterError, match=f"token_{code}"):
        writer(github, WithoutWorkflows(code)).merge(request_, "squash")
    assert github.seen == []


@pytest.mark.parametrize("code", ["permission_missing", "scope_refused", "throttled", "unreachable"])
def test_a_source_that_gives_no_write_token_at_all_raises_as_before(code: str) -> None:
    """Where `merge` is not given either, or the refusal is no refusal for good (`throttled`), the writer could not
    begin: `WriterError`, nothing written, the executor puts it back as before."""
    github = GitHub()
    for request in (WORKFLOW_HEAD, UNKNOWN_HEAD, REQUEST):
        with pytest.raises(WriterError, match=f"token_{code}"):
            writer(github, Tokens(refuse=code)).merge(request, "squash")
    assert github.seen == []


@pytest.mark.parametrize(
    ("message", "named"),
    [
        (WORKFLOW_WORDS, True),
        ("Repository rule violations found; refusing to allow a GitHub App to create or update workflow"
         " .github/workflows/a.yaml without workflows permission", False),
        (WORKFLOW_WORDS.upper(), False),
        (WORKFLOW_WORDS.replace("`", ""), False),
        (WORKFLOW_WORDS.replace(".github/workflows/ci.yml", "ci.yml"), False),
        (WORKFLOW_WORDS.replace("ci.yml", "a` without `workflows` permission; and `b"), False),
        (f"{WORKFLOW_WORDS}\n", False),
        ("Resource not accessible by integration", False),
        ("Head branch was modified", False),
        (None, False),
    ],
)  # fmt: skip
def test_the_words_of_the_workflows_refusal(message: str | None, named: bool) -> None:
    assert workflows_refusal(message) is named


GRAPHQL_WORDS = f"Pull request {WORKFLOW_WORDS}"
"""GitHub's refusal of the enqueue mutation for the missing permission `workflows` in its GraphQL form."""


@pytest.mark.parametrize(
    ("message", "graphql", "rest"),
    [
        (WORKFLOW_WORDS, True, True),
        (GRAPHQL_WORDS, True, False),
        (f"pull request {WORKFLOW_WORDS}", False, False),
        (f"Pull request Pull request {WORKFLOW_WORDS}", False, False),
        (f"Pull request{WORKFLOW_WORDS}", False, False),
        (f"Pull  request {WORKFLOW_WORDS}", False, False),
        (f"Error: Pull request {WORKFLOW_WORDS}", False, False),
        (f" {GRAPHQL_WORDS}", False, False),
        (f"{GRAPHQL_WORDS}; and more", False, False),
        (f"{GRAPHQL_WORDS}\n", False, False),
        ("Pull request ", False, False),
        ("Pull request is in clean status", False, False),
    ],
)
def test_the_graphql_form_of_the_workflows_refusal_counts_only_for_the_enqueue(
    message: str, graphql: bool, rest: bool
) -> None:
    """Review 1 of #4187 at 3a67f86b: GitHub's GraphQL API may put `Pull request ` before its words. An error of the
    enqueue counts with that prefix exactly once, as GitHub writes it, still as the whole message; the merge call's REST
    answer never takes the prefix. Red at 3a67f86b for the GraphQL form: the enqueue's refusal was read once and never
    written with `merge.workflows`."""
    assert workflows_refusal(message, graphql=True) is graphql
    assert workflows_refusal(message) is rest
    item = {**REFUSAL_ITEM, "message": message}
    assert enqueue_refused_for_workflows({"data": {"enqueuePullRequest": None}, "errors": [item]}) is graphql


def test_an_enqueue_refused_in_the_graphql_form_leads_to_the_one_enqueue_more() -> None:
    """Through the writer: GitHub's refusal of the enqueue with `merge` in its GraphQL form leads to exactly one enqueue
    more with `merge.workflows`, with no read after it; its second refusal in that form ends by name. The same words on
    the dequeue's field stay no refusal of the enqueue."""
    prefixed = {"data": {"enqueuePullRequest": None}, "errors": [{**REFUSAL_ITEM, "message": GRAPHQL_WORDS}]}
    done = {"data": {"enqueuePullRequest": {"mergeQueueEntry": {"id": "MQE_1"}}}}
    github, tokens = GitHub(), Tokens()
    github.on("PUT", MERGE, httpx.Response(405, json=QUEUE))
    github.on("POST", "/graphql", *(httpx.Response(200, json=found) for found in (pull(), prefixed, done)))
    assert writer(github, tokens).merge(REQUEST, "merge").outcome == "enqueued"
    assert tokens_of(enqueues(github), tokens) == [dict(WRITE), dict(WORKFLOWS)]
    assert reads(github) == 1
    github, tokens = GitHub(), Tokens()
    github.on("PUT", MERGE, httpx.Response(405, json=QUEUE))
    github.on("POST", "/graphql", *(httpx.Response(200, json=found) for found in (pull(), prefixed, prefixed)))
    found = writer(github, tokens).merge(REQUEST, "merge")
    assert (found.outcome, found.code) == ("refused", WORKFLOWS_REFUSED)
    assert reads(github) == 1
    dequeue = {"errors": [{"type": "FORBIDDEN", "path": ["dequeuePullRequest"], "message": GRAPHQL_WORDS}]}
    assert enqueue_refused_for_workflows(dequeue) is False


def test_a_403_to_the_exchange_of_the_workflows_token_ends_nothing() -> None:
    """ADR-1759 section 3 as amended after Review 1 of #4187 at 3a67f86b: only GitHub's `422` to the exchange
    (`not_granted`) and the provider's `permission_missing` end the request by name. A `403` (`forbidden`, a suspended
    installation) writes nothing and ends nothing: before any write it raises, so the executor puts the request back
    unwritten (`executor._run`); for the one write more after GitHub's refusal it is `unclear`, one attempt, read before
    the next write - never `policy.WORKFLOWS_REFUSED`."""
    for request in (WORKFLOW_HEAD, UNKNOWN_HEAD):
        github = GitHub()
        with pytest.raises(WriterError, match="token_forbidden"):
            writer(github, WithoutWorkflows("forbidden")).merge(request, "squash")
        assert github.seen == []
    github = GitHub()
    github.on("PUT", MERGE, httpx.Response(403, json={"message": WORKFLOW_WORDS}))
    found = writer(github, WithoutWorkflows("forbidden")).merge(REQUEST, "merge")
    assert (found.outcome, found.code) == ("unclear", "token_forbidden")
    assert len(github.seen) == 1


@pytest.mark.parametrize("status", [405, 409])
def test_a_moved_base_is_unclear_not_refused(status: int) -> None:
    github = GitHub()
    github.on("PUT", MERGE, httpx.Response(status, json={"message": "Base branch was modified. Review and try again."}))
    found = writer(github).merge(REQUEST, "squash")
    assert (found.outcome, found.code) == ("unclear", "base_moved")
