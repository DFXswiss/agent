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
from agent_hub.merging.github_writer import READ, WRITE, AppWriter, WriterError
from agent_hub.merging.policy import Pinned, TokenUnavailable
from tests.platform.hub.conftest import hub_environ

HEAD = "b" * 40
MERGED = "c" * 40
REQUEST = Pinned(
    id="r", org="o", repo="dfxswiss/agent", number=7, base="develop", head_sha=HEAD, policy_version="v", attempts=0
)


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
    github.on("PUT", MERGE, httpx.Response(401), httpx.Response(200, json={"sha": MERGED}))
    found = writer(github, tokens).merge(REQUEST, "squash")
    assert found.outcome == "merged"
    assert tokens.dropped == [("dfxswiss/agent", dict(WRITE), "t2")]
    assert [request.headers["Authorization"] for request in github.seen] == ["token t2", "token t3"]
    refusing = GitHub()
    refusing.on("PUT", MERGE, httpx.Response(401))
    assert writer(refusing).merge(REQUEST, "squash").code == "http_401"  # a second 401 is GitHub's refusal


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
        ([pull()], False, True),  # not in the queue: nothing to take out
        ([pull("MQE_1"), {"data": {"dequeuePullRequest": {"mergeQueueEntry": {"id": "MQE_1"}}}}], True, True),
        ([pull("MQE_1"), ERROR, pull()], True, True),  # the mutation erred, but it is out
        ([pull("MQE_1"), ERROR, pull("MQE_1")], True, False),  # still there: not known to be out
        ([pull(ident=None)], False, True),
    ],
)
def test_queued_and_dequeue(answers: list[dict[str, Any]], queued: bool, leaves: bool) -> None:
    github = GitHub()
    github.on("POST", "/graphql", httpx.Response(200, json=answers[0]))
    assert writer(github).queued(REQUEST) is queued
    github.on("POST", "/graphql", *(httpx.Response(200, json=answer) for answer in answers))
    assert writer(github).dequeue(REQUEST) is leaves


def test_a_dequeue_github_does_not_answer_is_not_known_to_be_out() -> None:
    github = GitHub()
    github.on("POST", "/graphql", httpx.Response(502))
    assert writer(github).dequeue(REQUEST) is False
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
    ],
)
def test_an_answer_that_tells_nothing_is_never_out_of_the_queue(answer: dict[str, Any], code: str) -> None:
    """HTTP 200 with errors and no pull request is no unknown pull request: the request stays enqueued."""
    github = GitHub()
    github.on("POST", "/graphql", httpx.Response(200, json=answer))
    assert writer(github).dequeue(REQUEST) is False
    with pytest.raises(WriterError, match=code):
        writer(github).queued(REQUEST)
    # the dequeue mutation erred and the read after it tells nothing: not known to be out
    github.on("POST", "/graphql", *(httpx.Response(200, json=found) for found in (pull("MQE_1"), ERROR, answer)))
    assert writer(github).dequeue(REQUEST) is False


@pytest.mark.parametrize("answer", [UNKNOWN, GONE])
def test_a_pull_request_github_does_not_know_is_out_of_the_queue(answer: dict[str, Any]) -> None:
    github = GitHub()
    github.on("POST", "/graphql", httpx.Response(200, json=answer))
    assert writer(github).queued(REQUEST) is False
    github.on("POST", "/graphql", httpx.Response(200, json=answer))
    assert writer(github).dequeue(REQUEST) is True


PULL = "/repos/dfxswiss/agent/pulls/7"


@pytest.mark.parametrize(
    ("body", "found"),
    [
        ({"merged": True, "head": {"sha": HEAD}, "merge_commit_sha": MERGED}, MERGED),
        ({"merged": True, "head": {"sha": "d" * 40}, "merge_commit_sha": MERGED}, None),
        ({"merged": False, "head": {"sha": HEAD}, "merge_commit_sha": None}, None),
        ({"merged": True, "head": "x", "merge_commit_sha": MERGED}, None),
        ({"merged": True, "head": {"sha": HEAD}, "merge_commit_sha": "not-a-sha"}, None),
    ],
)
def test_merged_at_names_only_a_merge_of_the_pinned_head(body: dict[str, Any], found: str | None) -> None:
    github = GitHub()
    github.on("GET", PULL, httpx.Response(200, json=body))
    assert writer(github).merged_at(REQUEST) == found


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
    github.on("PUT", MERGE, httpx.Response(200, json={"sha": MERGED}))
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
    github.on("PUT", MERGE, httpx.Response(200, headers={"x-ratelimit-remaining": "9"}, json={"sha": MERGED}))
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


@pytest.mark.parametrize("status", [405, 409])
def test_a_moved_base_is_unclear_not_refused(status: int) -> None:
    github = GitHub()
    github.on("PUT", MERGE, httpx.Response(status, json={"message": "Base branch was modified. Review and try again."}))
    found = writer(github).merge(REQUEST, "squash")
    assert (found.outcome, found.code) == ("unclear", "base_moved")
