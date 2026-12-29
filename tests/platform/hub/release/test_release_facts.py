"""U-HUB-release (ADR-1821 section 9): the job `release.facts` reads, for the open release pull request only, GitHub's
computed merge and the head of `main` with the read scope of the shared provider (`merge.read`) and keeps them; a
failed read keeps its code and lets the facts age out, which refuses - nothing waits for GitHub inside a request."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

import httpx
import pytest

from agent_hub.github_budgets import hub_meter
from agent_hub.merging.github_writer import READ
from agent_hub.merging.policy import TokenUnavailable
from agent_hub.release import facts
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.release.support import BASE, HEAD, NUMBER, TREE, release_pull


class Tokens:
    """A fake shared provider (`merging.policy.TokenSource`) of one organization."""

    def __init__(self, org: str, *, refuse: str | None = None) -> None:
        self.org, self.refuse = org, refuse
        self.asked: list[tuple[str, dict[str, str], str]] = []

    def ready(self) -> bool:
        return True

    def organizations(self) -> frozenset[str]:
        return frozenset({self.org})

    def token(self, repo: str, permissions: Mapping[str, str], *, org: str) -> str:
        self.asked.append((repo, dict(permissions), org))
        if self.refuse:
            raise TokenUnavailable(self.refuse)
        return "t0ken"

    def drop(self, repo: str, permissions: Mapping[str, str], token: str, *, org: str) -> None:
        return None


def opinion(
    account: int | None, *, state: str = "APPROVED", head: str = HEAD, push: bool = True, bot: str | None = None
) -> dict[str, Any]:
    """One node of `latestOpinionatedReviews`; `account` None: a deleted account. `bot`: the login of a GitHub App, as
    GraphQL names it, without `[bot]`."""
    kind = {"__typename": "User", "login": f"user-{account}"} if bot is None else {"__typename": "Bot", "login": bot}
    author = None if account is None else {**kind, "databaseId": account}
    return {"state": state, "authorCanPushToRepository": push, "commit": {"oid": head}, "author": author}


def answer(
    *, merge: Any = "default", state: str = "OPEN", head_branch: str = "staging", reviews: Any = (), more: Any = False
) -> dict[str, Any]:
    found = (
        {"oid": "c" * 40, "tree": {"oid": TREE}, "parents": {"nodes": [{"oid": BASE}, {"oid": HEAD}]}}
        if merge == "default"
        else merge
    )
    return {
        "data": {
            "repository": {
                "pullRequest": {
                    "state": state,
                    "isCrossRepository": False,
                    "baseRefName": "main",
                    "headRefName": head_branch,
                    "headRefOid": HEAD,
                    "potentialMergeCommit": found,
                    "latestOpinionatedReviews": {"pageInfo": {"hasNextPage": more}, "nodes": list(reviews)},
                },
                "ref": {"target": {"oid": BASE}},
            }
        }
    }


def reader(tokens: Tokens, body: Any, status: int = 200, seen: list[Any] | None = None) -> facts.Reader:
    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(json.loads(request.content))
        return httpx.Response(status, json=body)

    return facts.Reader(tokens, transport=httpx.MockTransport(handle))


class MeteredTokens(Tokens):
    """The fake provider with the installation the hub's meter names (`HubTokens.meter_identity`)."""

    meter_identity = "installation:6080269"


def test_every_read_of_the_release_facts_is_in_the_hub_meter(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1914 section 2a (review finding 2 of 344b5f8): every GraphQL read of the release reader is a counted read
    of its installation, and GitHub's rate limit - a GraphQL `RATE_LIMITED` or a `403` naming it - is a held read, a
    recorded defect, not only the `facts_missing` it later shows as; red before, when it was measured nowhere."""
    meter = hub_meter.Meter()
    monkeypatch.setattr(hub_meter, "METER", meter)
    rate = {"x-ratelimit-limit": "5000", "x-ratelimit-remaining": "3000", "x-ratelimit-resource": "graphql"}
    answers = [
        httpx.Response(200, headers={**rate, "x-ratelimit-reset": "4000000000"}, json=answer()),
        httpx.Response(200, headers=rate, json={"errors": [{"type": "RATE_LIMITED", "message": "limit"}]}),
        httpx.Response(403, headers={**rate, "x-ratelimit-remaining": "0", "retry-after": "120"}, json={}),
    ]
    found = facts.Reader(MeteredTokens("o"), transport=httpx.MockTransport(lambda _request: answers.pop(0)))
    assert found.read_one("o", NUMBER).head_sha == HEAD
    with pytest.raises(facts.FactError, match="graphql_error"):
        found.read_one("o", NUMBER)
    with pytest.raises(facts.FactError, match="http_403"):
        found.read_one("o", NUMBER)
    found.close()
    [taken] = meter.drain()
    assert (taken.identity, taken.resource, taken.limit, taken.remaining) == (
        "installation:6080269",
        "graphql",
        5000,
        3000,
    )
    # the `403` of GitHub's rate limit is no counted request (ADR-2032 S0, the one count the meter takes), but a hold
    assert (dict(taken.counted), dict(taken.held), dict(taken.longest)) == ({"read": 2}, {"read": 2}, {"read": 120})
    # a token source without an installation (a test's fake) is measured nowhere
    reader(Tokens("o"), answer()).read_one("o", NUMBER)
    assert meter.drain() == []


class RenewingTokens(MeteredTokens):
    """A metered provider that renews its token after each drop and records the drops."""

    def __init__(self, org: str) -> None:
        super().__init__(org)
        self.dropped: list[str] = []

    def token(self, repo: str, permissions: Mapping[str, str], *, org: str) -> str:
        super().token(repo, permissions, org=org)
        return f"t0ken{len(self.dropped)}"

    def drop(self, repo: str, permissions: Mapping[str, str], token: str, *, org: str) -> None:
        self.dropped.append(token)


def test_a_401_drops_the_token_and_asks_again_and_both_answers_are_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    """`Reader.read_one`: GitHub's `401` drops the token, the read asks once more with a new one, and both answers are
    counted reads of the installation in the hub's meter."""
    meter = hub_meter.Meter()
    monkeypatch.setattr(hub_meter, "METER", meter)
    sent: list[str] = []
    answers = [httpx.Response(401, json={"message": "Bad credentials"}), httpx.Response(200, json=answer())]

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request.headers["Authorization"])
        return answers.pop(0)

    tokens = RenewingTokens("o")
    found = facts.Reader(tokens, transport=httpx.MockTransport(handle))
    assert found.read_one("o", NUMBER).head_sha == HEAD
    found.close()
    assert tokens.dropped == ["t0ken0"]
    assert sent == ["token t0ken0", "token t0ken1"]
    [taken] = meter.drain()
    assert (taken.identity, dict(taken.counted)) == ("installation:6080269", {"read": 2})


@pytest.mark.parametrize(
    ("failure", "code"),
    [(httpx.ReadTimeout("slow"), "timeout"), (httpx.ConnectError("down"), "unreachable")],
)
def test_a_timeout_or_a_transport_error_is_a_fact_error_and_no_answer(
    failure: Exception, code: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`Reader.read_one`: a timeout is `timeout`, any other transport error `unreachable`; neither is an answer the
    meter counts."""
    meter = hub_meter.Meter()
    monkeypatch.setattr(hub_meter, "METER", meter)

    def handle(request: httpx.Request) -> httpx.Response:
        raise failure

    found = facts.Reader(MeteredTokens("o"), transport=httpx.MockTransport(handle))
    with pytest.raises(facts.FactError, match=code):
        found.read_one("o", NUMBER)
    found.close()
    assert meter.drain() == []


def test_a_200_whose_body_is_no_json_is_a_counted_read_and_a_graphql_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """`Reader.read_one`: a `200` whose body is not JSON is counted in the meter and refused as `graphql_error`."""
    meter = hub_meter.Meter()
    monkeypatch.setattr(hub_meter, "METER", meter)
    page = httpx.MockTransport(lambda _request: httpx.Response(200, text="<html"))
    found = facts.Reader(MeteredTokens("o"), transport=page)
    with pytest.raises(facts.FactError, match="graphql_error"):
        found.read_one("o", NUMBER)
    found.close()
    [taken] = meter.drain()
    assert (dict(taken.counted), dict(taken.held)) == ({"read": 1}, {})


def _kept(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    return checkpoints.outbox.desk.rows(
        "SELECT head_sha, main_sha, parent_base, parent_head, tree, read_error FROM hub.release_fact"
    )


def test_the_job_keeps_github_s_merge_and_main_for_the_open_release_pull_request(checkpoints: Checkpoints) -> None:
    release_pull(checkpoints)
    hub, org = checkpoints.outbox.hub, str(checkpoints.outbox.desk.org)
    tokens, seen = Tokens(org), list[Any]()
    assert facts.read_facts(hub.pool, hub.clock, tokens, reader=reader(tokens, answer(), seen=seen)) == 1
    assert _kept(checkpoints) == [(HEAD, BASE, BASE, HEAD, TREE, None)]
    assert tokens.asked == [("dfxswiss/agent", dict(READ), org)]  # the writer's read scope, this organization only
    assert seen[0]["variables"] == {"owner": "dfxswiss", "name": "agent", "number": NUMBER, "main": "refs/heads/main"}


def test_no_merge_a_failed_read_and_another_pull_request_keep_no_facts(checkpoints: Checkpoints) -> None:
    release_pull(checkpoints)
    hub, org = checkpoints.outbox.hub, str(checkpoints.outbox.desk.org)
    tokens = Tokens(org)
    facts.read_facts(hub.pool, hub.clock, tokens, reader=reader(tokens, answer(merge=None)))
    assert _kept(checkpoints) == [(HEAD, BASE, None, None, None, None)]  # a conflict: no tree, which refuses
    hub.clock.advance(1)
    assert facts.read_facts(hub.pool, hub.clock, tokens, reader=reader(tokens, {"message": "x"}, status=502)) == 0
    assert _kept(checkpoints)[0][5] == "http_502"
    assert facts.read_facts(hub.pool, hub.clock, tokens, reader=reader(tokens, answer(state="MERGED"))) == 0
    assert _kept(checkpoints)[0][5] == "not_release"
    refused = Tokens(org, refuse="scope_refused")
    assert facts.read_facts(hub.pool, hub.clock, refused, reader=reader(refused, answer())) == 0
    assert _kept(checkpoints)[0][5] == "token_scope_refused"


def test_only_the_open_release_pull_request_of_a_ready_organization_is_read(checkpoints: Checkpoints) -> None:
    hub, org = checkpoints.outbox.hub, str(checkpoints.outbox.desk.org)
    release_pull(checkpoints, branch="develop")  # not from staging
    tokens = Tokens(org)
    assert facts.read_facts(hub.pool, hub.clock, tokens, reader=reader(tokens, answer())) == 0
    release_pull(checkpoints)
    other = Tokens("0193002d-0000-7000-8000-0000000000ee")
    assert facts.read_facts(hub.pool, hub.clock, other, reader=reader(other, answer())) == 0
    assert tokens.asked == []
    assert other.asked == []


def test_parse_refuses_errors_and_malformed_answers() -> None:
    for body, code in (
        ({"errors": [{"type": "FORBIDDEN"}]}, "graphql_error"),
        ({"data": {"repository": None}}, "invalid_answer"),
        (answer(head_branch="develop"), "not_release"),
        (answer(merge={"oid": "c" * 40, "tree": {"oid": "short"}, "parents": {"nodes": []}}), "invalid_answer"),
        (answer(reviews=[opinion(101)], more=True), "invalid_answer"),  # never read as complete
        (answer(more=None), "invalid_answer"),
    ):
        with pytest.raises(facts.FactError) as refused:
            facts.parse_answer(body)
        assert refused.value.code == code


def test_the_job_keeps_who_approves_exactly_the_head(checkpoints: Checkpoints) -> None:
    """ADR-1821 section 7: the hub answers the central executor from these lists; the newest opinion of an account
    counts, of the head alone, apart by whether it may push. Red on the old state: the hub kept no reviews with their
    account."""
    release_pull(checkpoints)
    hub, org = checkpoints.outbox.hub, str(checkpoints.outbox.desk.org)
    reviews = [
        opinion(103),
        opinion(101),
        opinion(102, push=False),
        opinion(104, head="4" * 40),
        opinion(105, state="CHANGES_REQUESTED"),
        opinion(106, state="DISMISSED"),
        opinion(None),
    ]
    tokens, seen = Tokens(org), list[Any]()
    facts.read_facts(hub.pool, hub.clock, tokens, reader=reader(tokens, answer(reviews=reviews), seen=seen))
    kept = "SELECT approved_by, approved_no_access FROM hub.release_fact"
    assert checkpoints.outbox.desk.rows(kept) == [([101, 103], [102])]
    assert "latestOpinionatedReviews(first: 100)" in seen[0]["query"]
    facts.read_facts(hub.pool, hub.clock, tokens, reader=reader(tokens, answer(merge=None, reviews=[opinion(102)])))
    assert checkpoints.outbox.desk.rows(kept) == [([102], [])]


def test_of_the_bots_only_the_platforms_app_approves_a_release() -> None:
    """GitHub names no push access for a bot. Red on the old state: the App's review was nobody's, so the central
    executor never saw it."""
    ours = opinion(201, push=False, bot="dfx-agent")
    others = [opinion(202, bot="other-agent"), opinion(203, bot="dfx-agent", head="4" * 40)]
    impostor = {**opinion(204, push=False), "author": {"__typename": "User", "login": "dfx-agent", "databaseId": 204}}
    found = facts.parse_answer(answer(reviews=[ours, *others, impostor]))
    assert (found.approved_by, found.approved_no_access) == ((201,), (204,))


def test_the_facts_are_as_old_as_the_begin_of_their_read(checkpoints: Checkpoints) -> None:
    """A review given while the read runs may be missing in its answer, so the time of its end would claim too much."""
    release_pull(checkpoints)
    hub, org = checkpoints.outbox.hub, str(checkpoints.outbox.desk.org)
    tokens, began = Tokens(org), hub.clock()

    def slow(_request: httpx.Request) -> httpx.Response:
        hub.clock.advance(9)
        return httpx.Response(200, json=answer())

    facts.read_facts(hub.pool, hub.clock, tokens, reader=facts.Reader(tokens, transport=httpx.MockTransport(slow)))
    assert checkpoints.outbox.desk.rows("SELECT read_at FROM hub.release_fact") == [(began,)]
