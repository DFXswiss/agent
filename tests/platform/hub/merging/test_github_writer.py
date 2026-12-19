"""U-HUB-merging (ADR-1660 section 7): the hub's own merge writer merges exactly the pinned head with the hub's merge
App, enqueues into a base's merge queue, never takes a refusal or a lost answer for a merge, keeps its token in
memory only and reads the merge and the trusted configuration for the executor and the assessor."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.config import MERGE_APP_ID, MERGE_APP_INSTALLATION_ID, MERGE_APP_KEY, ConfigError, load_config
from agent_hub.merging.github_writer import AppWriter, WriterError
from agent_hub.merging.policy import Pinned
from agent_hub.pulls.github_app import AppCredentials, credentials
from tests.platform.hub.conftest import hub_environ

HEAD = "b" * 40
MERGED = "c" * 40
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
APP = AppCredentials(app_id=11, installation_id=22, key=KEY)
REQUEST = Pinned(
    id="r", org="o", repo="dfxswiss/agent", number=7, base="develop", head_sha=HEAD, policy_version="v", attempts=0
)


class GitHub:
    """A fake of the GitHub API: answers by method and path, records every request."""

    def __init__(self) -> None:
        self.answers: dict[tuple[str, str], list[httpx.Response | Exception]] = {}
        self.seen: list[httpx.Request] = []
        self.tokens = 0

    def on(self, method: str, path: str, *answers: httpx.Response | Exception) -> None:
        self.answers[(method, path)] = list(answers)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        if request.url.path == "/app/installations/22/access_tokens":
            self.tokens += 1
            return httpx.Response(201, json={"token": f"ghs_{self.tokens}", "expires_at": "2099-01-01T00:00:00Z"})
        queued = self.answers.get((request.method, request.url.path))
        if not queued:
            return httpx.Response(599)
        answer = queued.pop(0) if len(queued) > 1 else queued[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


def writer(github: GitHub, clock: Callable[[], float] = lambda: 1_000.0) -> AppWriter:
    return AppWriter(APP, transport=httpx.MockTransport(github), clock=clock)


MERGE = "/repos/dfxswiss/agent/pulls/7/merge"


def test_a_merge_sends_exactly_the_pinned_head_with_the_installation_token() -> None:
    github = GitHub()
    github.on("PUT", MERGE, httpx.Response(200, json={"merged": True, "sha": MERGED}))
    found = writer(github).merge(REQUEST, "squash")
    assert (found.outcome, found.merge_sha) == ("merged", MERGED)
    [token, put] = github.seen
    assert token.headers["Authorization"].startswith("Bearer ")
    assert put.headers["Authorization"] == "token ghs_1"
    assert json.loads(put.content) == {"sha": HEAD, "merge_method": "squash"}
    assert repr(writer(github)) == "AppWriter(app_id=11)"  # never the key or a token
    assert writer(github).available() is True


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


def test_a_401_takes_a_new_token_once_and_a_failed_exchange_raises() -> None:
    github = GitHub()
    github.on("PUT", MERGE, httpx.Response(401), httpx.Response(200, json={"sha": MERGED}))
    found = writer(github).merge(REQUEST, "squash")
    assert (found.outcome, github.tokens) == ("merged", 2)

    def refuse(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401)

    with pytest.raises(WriterError, match="http_401"):
        AppWriter(APP, transport=httpx.MockTransport(refuse)).merge(REQUEST, "squash")


def test_the_token_is_kept_until_it_is_due_and_then_renewed() -> None:
    github = GitHub()
    github.on("GET", "/repos/dfxswiss/agent/pulls/7", httpx.Response(200, json={"merged": False}))
    now = [1_000.0]
    client = writer(github, clock=lambda: now[0])
    client.merged_at(REQUEST)
    client.merged_at(REQUEST)
    assert github.tokens == 1
    now[0] += 51 * 60
    client.merged_at(REQUEST)
    assert github.tokens == 2


def test_a_token_answer_out_of_form_raises() -> None:
    def odd(request: httpx.Request) -> httpx.Response:
        return httpx.Response(201, json={"token": ""})

    with pytest.raises(WriterError, match="invalid_answer"):
        AppWriter(APP, transport=httpx.MockTransport(odd)).merged_at(REQUEST)

    def not_json(request: httpx.Request) -> httpx.Response:
        return httpx.Response(201, content=b"<html>")

    with pytest.raises(WriterError, match="invalid_answer"):
        AppWriter(APP, transport=httpx.MockTransport(not_json)).merged_at(REQUEST)

    def odd_expiry(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("access_tokens"):
            return httpx.Response(201, json={"token": "ghs_x", "expires_at": "soon"})
        return httpx.Response(200, json={"merged": False})

    assert AppWriter(APP, transport=httpx.MockTransport(odd_expiry)).merged_at(REQUEST) is None


@pytest.mark.parametrize(
    ("expiry", "renewed_after"),
    # the clock starts at 1000 s; 00:36:40 is 2200 s, so the token is renewed five minutes before, 900 s later
    [(None, 50 * 60), ("1970-01-01T00:36:40Z", 15 * 60)],
)
def test_the_token_renews_before_github_ends_it(expiry: str | None, renewed_after: int) -> None:
    exchanges = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("access_tokens"):
            exchanges.append(1)
            return httpx.Response(201, json={"token": "ghs_x", **({} if expiry is None else {"expires_at": expiry})})
        return httpx.Response(200, json={"merged": False})

    now = [1_000.0]
    client = AppWriter(APP, transport=httpx.MockTransport(answer), clock=lambda: now[0])
    client.merged_at(REQUEST)
    now[0] += renewed_after - 1
    client.merged_at(REQUEST)
    assert len(exchanges) == 1
    now[0] += 1
    client.merged_at(REQUEST)
    assert len(exchanges) == 2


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


def test_a_token_exchange_that_does_not_answer_raises_before_the_write() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    with pytest.raises(WriterError, match="unreachable"):
        AppWriter(APP, transport=httpx.MockTransport(down)).merge(REQUEST, "squash")

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    with pytest.raises(WriterError, match="timeout"):
        AppWriter(APP, transport=httpx.MockTransport(slow)).merge(REQUEST, "squash")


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


def test_a_401_retry_keeps_the_callers_headers() -> None:
    github = GitHub()
    github.on("GET", PULL, httpx.Response(401), httpx.Response(200, json={}))
    writer(github)._call("GET", PULL, headers={"Accept": "application/vnd.github.raw"})
    reads = [request for request in github.seen if request.url.path == PULL]
    assert [request.headers["Accept"] for request in reads] == ["application/vnd.github.raw"] * 2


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


def _pem() -> str:
    raw = KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    return base64.b64encode(raw).decode()


def test_the_merge_app_is_configured_by_its_own_three_variables() -> None:
    environ = hub_environ()
    assert load_config(environ).merge_app is None
    found = load_config(
        {**environ, MERGE_APP_ID: "11", MERGE_APP_INSTALLATION_ID: "22", MERGE_APP_KEY: _pem()}
    ).merge_app
    assert found is not None
    assert (found.app_id, found.installation_id) == (11, 22)
    with pytest.raises(ConfigError, match=MERGE_APP_KEY):
        load_config({**environ, MERGE_APP_ID: "11", MERGE_APP_INSTALLATION_ID: "22"})
    with pytest.raises(ConfigError, match=MERGE_APP_KEY):
        credentials(
            {MERGE_APP_ID: "11", MERGE_APP_INSTALLATION_ID: "22", MERGE_APP_KEY: "bm9wZQ=="},
            (MERGE_APP_ID, MERGE_APP_INSTALLATION_ID, MERGE_APP_KEY),
        )


@pytest.mark.parametrize("status", [405, 409])
def test_a_moved_base_is_unclear_not_refused(status: int) -> None:
    github = GitHub()
    github.on("PUT", MERGE, httpx.Response(status, json={"message": "Base branch was modified. Review and try again."}))
    found = writer(github).merge(REQUEST, "squash")
    assert (found.outcome, found.code) == ("unclear", "base_moved")
