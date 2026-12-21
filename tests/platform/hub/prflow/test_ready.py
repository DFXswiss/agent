"""U-HUB-prflow ready (WP-29b of ADR-1932, ADR-1939; `agent_hub.prflow.ready`): the hub writes Ready itself.

The job's pass against a real PostgreSQL with a fake writer and fixed facts of the head: each `ready` intent of the
mode `hub` is written at most once (claimed before the call), revalidated against the reader's newest row and the hub's
facts right before, left for the next pass without facts or without a writer for the organization, and never written
for an intent of another mode."""

from __future__ import annotations

import dataclasses
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.merging import policy
from agent_hub.prflow import ready
from agent_hub.prflow.plan import Assessment
from tests.platform.hub.conftest import FixedClock
from tests.platform.hub.prflow.test_live import HEAD, NEXT, REPO, _claims, _intent, _runs, _seed

Pool = ConnectionPool[psycopg.Connection[Any]]
CLEAN = Assessment(
    head_sha=HEAD, review1="clean", review2="clean", light="pending", ready_allowed=False, merge_allowed=False
)


class Fixed:
    found: Assessment | None = CLEAN

    def assess(self, connection: Any, pull: Any) -> Assessment | None:
        return None if self.found is None else dataclasses.replace(self.found, head_sha=pull.view.head_sha)


class Writer:
    def __init__(self, outcome: str = "ready", code: str | None = None) -> None:
        self.written: list[policy.Pinned] = []
        self.outcome = outcome
        self.code = code

    def available(self) -> bool:
        return True

    def ready(self, request: policy.Pinned) -> policy.Written:
        self.written.append(request)
        return policy.Written(self.outcome, code=self.code)


@pytest.fixture(autouse=True)
def facts(monkeypatch: pytest.MonkeyPatch) -> Any:
    Fixed.found = CLEAN
    monkeypatch.setattr(ready, "FactsAssessor", Fixed)
    policy.set_hand_over(True)
    yield Fixed
    policy.set_hand_over(False)


def test_a_hub_ready_is_written_once_for_exactly_its_head(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    live = _intent(owner, repo, "ready", clock(), mode="live")  # prflow.live's, never this job's
    writer = Writer()
    assert ready.run_pass(hub_pool, clock(), writer) == {"done": 1}
    [written] = writer.written
    assert (written.repo, written.number, written.head_sha) == (REPO, 7, HEAD)
    assert _runs(owner) == {key: "done"}
    assert _claims(owner) == {key}
    assert live not in _runs(owner)
    assert ready.run_pass(hub_pool, clock(), writer) == {}
    assert len(writer.written) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"found": dataclasses.replace(CLEAN, review2="defects")},
        {"found": dataclasses.replace(CLEAN, holds=("draft_hold:held",))},
        {"head": NEXT},
        {"draft": False},
    ],
)
def test_a_ready_the_facts_or_the_pull_request_no_longer_allow_is_stale(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, change: dict[str, Any]
) -> None:
    repo = _seed(owner, head=change.get("head", HEAD))
    if change.get("draft") is False:
        owner.execute("UPDATE hub.core_pull SET draft = false WHERE repo_id = %s", (repo,))
    Fixed.found = change.get("found", CLEAN)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    writer = Writer()
    assert ready.run_pass(hub_pool, clock(), writer) == {"stale": 1}
    assert writer.written == []
    assert _runs(owner) == {key: "stale"}


def test_without_facts_or_a_writer_for_the_organization_it_waits(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    Fixed.found = None
    writer = Writer()
    assert ready.run_pass(hub_pool, clock(), writer) == {"deferred": 1}
    policy.set_hand_over(False)
    Fixed.found = CLEAN
    assert ready.run_pass(hub_pool, clock(), writer) == {"deferred": 1}
    assert (writer.written, _runs(owner), _claims(owner)) == ([], {}, set())
    policy.set_hand_over(True)
    assert ready.run_pass(hub_pool, clock(), writer) == {"done": 1}
    assert _runs(owner) == {key: "done"}


def test_a_refusal_of_github_is_recorded_once(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(owner)
    key = _intent(owner, repo, "ready", clock(), mode="hub")
    writer = Writer("refused", "graphql_error")
    assert ready.run_pass(hub_pool, clock(), writer) == {"refused:graphql_error": 1}
    assert _runs(owner) == {key: "refused:graphql_error"}
    assert ready.run_pass(hub_pool, clock(), writer) == {}
    assert ready.run_pass(hub_pool, clock(), policy.Unconfigured()) == {}
