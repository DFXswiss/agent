"""U-HUB-release (ADR-1821 section 9): the job `release.facts` reads, for the open release pull request only, GitHub's
computed merge and the head of `main` with the read scope of the shared provider (`merge.read`) and keeps them; a
failed read keeps its code and lets the facts age out, which refuses - nothing waits for GitHub inside a request."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

import httpx
import pytest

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


def answer(*, merge: Any = "default", state: str = "OPEN", head_branch: str = "staging") -> dict[str, Any]:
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
    ):
        with pytest.raises(facts.FactError) as refused:
            facts.parse_answer(body)
        assert refused.value.code == code
