"""The stored decision in the answer of one pull request (docs/platform/pull-request-records.md, "The Agent API";
ADR-1869 part 1; switches `pull_decision_read` and `e93_agent_db_authority`): with either off,
`GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` answers and reads exactly as before; with both on, its one statement
also reads the row of `hub.core_pull_decision` by its key and the answer carries it as `decision` - null without a row,
else every stored field with `on_head` and `covers`. Every answer of the reader is checked against
`contracts/api/pull.response.json` by the test client."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub import features
from agent_hub.errors import HubError
from agent_hub.features import Switches
from agent_hub.pulls import read, review_source
from tests.platform.hub.conftest import FIXED_NOW
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.support import SHA_A, SHA_B, Seed

Json = dict[str, Any]
DECISION_OFF = Switches("dev", frozenset(features.FEATURES) - {features.PULL_DECISION_READ})
"""A hub with every feature on but `pull_decision_read`."""
E93_OFF = Switches("dev", frozenset(features.FEATURES) - {features.E93_AGENT_DB_AUTHORITY})
"""A hub with `pull_decision_read` on but `e93_agent_db_authority` off: nothing keeps the rows fresh."""
JOIN = " LEFT JOIN hub.core_pull_decision d ON d.repo_id = p.repo_id AND d.number = p.number"


@pytest.fixture
def seed(desk: Desk) -> Seed:
    return Seed(desk.hub.pool, desk.scene.org, desk.hub.clock())


def get(desk: Desk, path: str, status: int = 200) -> Json:
    response = desk.scene.reader.browser.get(f"/v1/orgs/{desk.scene.org}/pulls{path}")
    assert response.status_code == status, response.text
    return dict(response.json())


def world(seed: Seed) -> str:
    """One listed repository with three open pull requests at head `SHA_A`, and one of another head."""
    repo = seed.repo("dfxswiss/agent", read_at=seed.now, reader="ok", reconcile_seconds=60)
    for number in (1, 2, 3):
        seed.pull(repo, number)
    seed.pull(repo, 4, head_sha=SHA_B, state="closed", closed_at=seed.now)
    return repo


def decide(seed: Seed, repo: str, number: int, **values: Any) -> None:
    seed.insert(
        "core_pull_decision",
        {
            "repo_id": repo,
            "number": number,
            "org_id": seed.org,
            "head_sha": SHA_A,
            "assessed_sha": SHA_A,
            "verdict": "merge",
            "blockers": [],
            "rule_version": "mergepolicy/7",
            "assessed_at": seed.now,
            "facts_built_at": seed.now - timedelta(seconds=2),
            "source_changed_at": seed.now - timedelta(seconds=5),
            **values,
        },
    )


class Recorder:
    """A connection that records each statement and finds no row."""

    def __init__(self) -> None:
        self.statements: list[str] = []

    def execute(self, query: str, params: object) -> Recorder:
        self.statements.append(query)
        return self

    def fetchone(self) -> None:
        return None


def test_the_statement_off_is_the_one_before_and_on_adds_only_the_join_by_key() -> None:
    """Off, the route runs `PULL`, which reads of the decision only what holds the merge (`review_source.held_by`); on,
    it runs one statement as well, `PULL` with the decision's columns and its join by the primary key
    `(repo_id, number)` and nothing else."""
    assert read.PULL.count("core_pull_decision") == 1
    assert review_source.held_by() in read.PULL
    assert read.PULL == read.PULL_SELECT + read.PULL_FROM + read.PULL_WHERE
    with_decision = (read.PULL_SELECT, ", ", read.DECISION_COLUMNS, read.PULL_FROM, JOIN, read.PULL_WHERE)
    composed = "".join(with_decision)
    assert composed == read.PULL_DECISION
    for decision, statement in ((False, read.PULL), (True, read.PULL_DECISION)):
        connection = Recorder()
        with pytest.raises(HubError):
            read.pull(connection, UUID(int=1), UUID(int=2), "dfxswiss/agent", 1, now=FIXED_NOW, decision=decision)
        assert connection.statements == [statement]


@pytest.mark.parametrize("switches", [DECISION_OFF, E93_OFF], ids=["decision-off", "e93-off"])
def test_with_either_switch_off_the_answer_has_no_decision_and_the_statement_is_pull(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = world(seed)
    decide(seed, repo, 1)
    asked: list[bool] = []
    real = read.pull

    def spy(*args: Any, decision: bool = False, **rest: Any) -> dict[str, Any]:
        asked.append(decision)
        return real(*args, decision=decision, **rest)

    monkeypatch.setattr(read, "pull", spy)
    body = get(desk, "/dfxswiss/agent/1")
    assert "decision" not in body
    assert body["head_sha"] == SHA_A
    assert asked == [False]  # `read.pull` runs `read.PULL` then (the first test)


def test_a_stranger_or_a_member_of_another_organization_gets_no_decision(desk: Desk, seed: Seed) -> None:
    """With both switches on, the decision has the route's rights: a stranger to the organization and a member of
    another organization asking there are refused (`404 not_found`, as every read of the route), with no decision."""
    repo = world(seed)
    decide(seed, repo, 1)
    stranger = desk.scene.stranger
    refused = stranger.browser.get(f"/v1/orgs/{desk.scene.org}/pulls/dfxswiss/agent/1")
    assert refused.status_code == 404, refused.text
    assert "decision" not in refused.json()
    other = desk.world.public_org(stranger)
    elsewhere = stranger.browser.get(f"/v1/orgs/{other.id}/pulls/dfxswiss/agent/1")
    assert elsewhere.status_code == 404, elsewhere.text
    assert "decision" not in elsewhere.json()


def test_without_a_stored_decision_it_is_null(desk: Desk, seed: Seed) -> None:
    repo = world(seed)
    decide(seed, repo, 2)
    assert get(desk, "/dfxswiss/agent/1")["decision"] is None


def test_a_stored_decision_of_the_head_is_answered_whole(desk: Desk, seed: Seed) -> None:
    repo = world(seed)
    decide(seed, repo, 1)
    assert get(desk, "/dfxswiss/agent/1")["decision"] == {
        "head_sha": SHA_A,
        "assessed_sha": SHA_A,
        "verdict": "merge",
        "blockers": [],
        "rule_version": "mergepolicy/7",
        "assessed_at": "2026-11-21T12:00:00.123Z",
        "facts_built_at": "2026-11-21T11:59:58.123Z",
        "source_changed_at": "2026-11-21T11:59:55.123Z",
        "on_head": True,
        "covers": "pull_request_rules",
    }


def test_the_blockers_keep_their_stored_order(desk: Desk, seed: Seed) -> None:
    repo = world(seed)
    blockers = ["review2_missing", "ci_red", "draft", "conflict"]
    decide(seed, repo, 2, verdict="blocked", blockers=blockers, assessed_sha=None, facts_built_at=None)
    decision = get(desk, "/dfxswiss/agent/2")["decision"]
    assert decision["blockers"] == blockers
    assert (decision["verdict"], decision["assessed_sha"], decision["facts_built_at"]) == ("blocked", None, None)
    assert decision["on_head"] is True


@pytest.mark.parametrize(("asked", "shown"), [("1", 1), ("10", 10), ("12", 12), ("64", 12)])
def test_a_request_gets_the_first_blockers_and_their_number(desk: Desk, seed: Seed, asked: str, shown: int) -> None:
    """A page shows ten blockers and loads no more; without the parameter the answer is the one of before."""
    repo = world(seed)
    blockers = [f"code_{number}" for number in range(12)]
    decide(seed, repo, 2, verdict="blocked", blockers=blockers)
    whole = get(desk, "/dfxswiss/agent/2")["decision"]
    assert (whole["blockers"], "blockers_total" in whole) == (blockers, False)
    part = get(desk, f"/dfxswiss/agent/2?blockers={asked}")["decision"]
    assert part == {**whole, "blockers": blockers[:shown], "blockers_total": 12}


def test_a_pull_request_without_a_decision_ignores_the_number_of_blockers(desk: Desk, seed: Seed) -> None:
    world(seed)
    assert get(desk, "/dfxswiss/agent/1?blockers=10")["decision"] is None


@pytest.mark.parametrize("asked", ["0", "65", "x", "", "100"])
def test_a_malformed_number_of_blockers_is_refused(desk: Desk, seed: Seed, asked: str) -> None:
    world(seed)
    answer = desk.scene.reader.browser.get(
        f"/v1/orgs/{desk.scene.org}/pulls/dfxswiss/agent/1",
        params={"blockers": asked},
        extensions=NOT_CONTRACT,
    )
    assert (answer.status_code, answer.json()["detail"]) == (400, {"pointers": ["/blockers"]})


def test_a_decision_of_another_head_is_never_on_the_head(desk: Desk, seed: Seed) -> None:
    """The reader moved the pull request to a new head before the job assessed it again: the stored decision names the
    old head and the answer says it is not on the head."""
    repo = world(seed)
    decide(seed, repo, 3, head_sha=SHA_B, assessed_sha=SHA_B, verdict="wait", blockers=["ci_pending"])
    body = get(desk, "/dfxswiss/agent/3")
    assert body["head_sha"] == SHA_A
    assert (body["decision"]["head_sha"], body["decision"]["verdict"], body["decision"]["on_head"]) == (
        SHA_B,
        "wait",
        False,
    )


def test_an_ended_decision_is_answered_with_its_word(desk: Desk, seed: Seed) -> None:
    repo = world(seed)
    decide(seed, repo, 4, head_sha=SHA_B, assessed_sha=None, verdict="ended")
    body = get(desk, "/dfxswiss/agent/4")
    assert body["state"] == "closed"
    assert (body["decision"]["verdict"], body["decision"]["on_head"]) == ("ended", True)


def test_a_decision_of_another_repository_or_number_is_not_this_one(desk: Desk, seed: Seed) -> None:
    repo = world(seed)
    other = seed.repo("dfxswiss/other")
    seed.pull(other, 1)
    decide(seed, other, 1, verdict="person", assessed_sha=SHA_A)
    decide(seed, repo, 2)
    assert get(desk, "/dfxswiss/agent/1")["decision"] is None
    assert get(desk, "/dfxswiss/other/1")["decision"]["verdict"] == "person"
