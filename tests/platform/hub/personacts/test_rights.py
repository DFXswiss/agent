"""U-HUB-personacts (ADR-3726 point 5): the right GitHub gives a named account is read in the background, the longest
unread repository first, never inside a request; an unknown form, a failed read and a low budget keep nothing wrong."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub import github_access
from agent_hub.personacts import jobs, rights
from agent_hub.pulls.github_app import GitHubAppError
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import repo_id
from tests.platform.hub.personacts.support import ACCOUNT, KEPT, named, right


def run(awaited: Coroutine[Any, Any, Any]) -> Any:
    return asyncio.run(awaited)


class GitHub:
    """The App's read of the collaborators of each repository."""

    def __init__(self, answers: dict[str, Any]) -> None:
        self.answers, self.asked = answers, list[str]()

    async def items(self, path: str, *, max_pages: int) -> Any:
        assert max_pages == rights.PAGES
        repo = path.removeprefix("/repos/").removesuffix("/collaborators")
        self.asked.append(repo)
        answer = self.answers[repo]
        if isinstance(answer, Exception):
            raise answer
        return answer


class Guard:
    def __init__(self, *states: str) -> None:
        self.states = list(states)

    def state(self, _now: float) -> str:
        return self.states.pop(0) if self.states else "ok"


def person(account: int, **permissions: bool) -> dict[str, Any]:
    return {"id": account, "login": "invented", "permissions": {"pull": True, **permissions}}


def read(
    checkpoints: Checkpoints,
    github: GitHub,
    guard: Any = None,
    permitted: Any = lambda _repo: True,
    tried: dict[Any, Any] | None = None,
) -> int:
    hub = checkpoints.outbox.hub
    org = UUID(str(checkpoints.outbox.desk.org))
    return rights.run_pass(
        hub.pool, hub.clock, guard or Guard(), github, org, permitted=permitted, run=run, tried=tried
    )


def kept(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    return checkpoints.outbox.desk.rows(
        "SELECT r.full_name, g.account_id, g.role FROM hub.github_right g JOIN hub.core_repo r ON r.id = g.repo_id"
        " ORDER BY r.full_name, g.account_id"
    )


@pytest.fixture
def two(checkpoints: Checkpoints) -> Checkpoints:
    """Two repositories, and two members who named their accounts."""
    repo_id(checkpoints)
    repo_id(checkpoints, name=KEPT)
    named(checkpoints, checkpoints.scene.writer.id)
    named(checkpoints, checkpoints.scene.reader.id, 102)
    return checkpoints


def test_the_role_of_each_named_account_is_kept(two: Checkpoints) -> None:
    github = GitHub(
        {
            "dfxswiss/agent": [person(ACCOUNT, push=True, triage=True), person(999, admin=True)],
            KEPT: [person(ACCOUNT, push=True, maintain=True, admin=True), person(102)],
        }
    )
    assert read(two, github) == 2
    assert kept(two) == [
        ("dfxswiss/agent", ACCOUNT, "write"),
        ("dfxswiss/agent", 102, "none"),
        (KEPT, ACCOUNT, "admin"),
        (KEPT, 102, "read"),
    ]


def test_a_right_taken_away_at_github_goes(two: Checkpoints) -> None:
    everyone = {"dfxswiss/agent": [person(ACCOUNT, admin=True)], KEPT: [person(ACCOUNT, admin=True)]}
    read(two, GitHub(everyone))
    read(two, GitHub({**everyone, KEPT: []}))
    assert (KEPT, ACCOUNT, "none") in kept(two)


@pytest.mark.parametrize("answer", [GitHubAppError("forbidden"), [{"id": "x"}], ["x"], [{"id": 5}]])
def test_a_failed_read_keeps_nothing_and_the_next_repository_is_read(two: Checkpoints, answer: Any) -> None:
    assert read(two, GitHub({"dfxswiss/agent": answer, KEPT: [person(ACCOUNT)]})) == 1
    assert {row[0] for row in kept(two)} == {KEPT}


def test_a_low_budget_ends_the_pass_and_a_repository_not_permitted_is_left_out(two: Checkpoints) -> None:
    github = GitHub({"dfxswiss/agent": [], KEPT: []})
    assert read(two, github, Guard("ok", "slow")) == 1
    assert read(two, github, permitted=lambda repo: repo == KEPT) == 1
    assert github.asked == ["dfxswiss/agent", KEPT]


def test_the_repository_read_longest_ago_comes_first(two: Checkpoints) -> None:
    github = GitHub({"dfxswiss/agent": [], KEPT: []})
    read(two, github, Guard("ok", "slow"))
    two.outbox.hub.clock.advance(5)
    read(two, github, Guard("ok", "slow"))
    assert github.asked == ["dfxswiss/agent", KEPT]


def test_a_repository_that_always_fails_or_a_former_account_keeps_no_other_from_its_turn(
    two: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rights, "REPOS_PER_PASS", 1)
    tried: dict[Any, Any] = {}
    github = GitHub({"dfxswiss/agent": GitHubAppError("forbidden"), KEPT: []})
    for _ in range(3):
        read(two, github, tried=tried)
        two.outbox.hub.clock.advance(5)
    assert github.asked == ["dfxswiss/agent", KEPT, "dfxswiss/agent"]
    # an account nobody names any more keeps its old row, which decides nothing
    right(two, "admin", 999, name=KEPT, at=two.outbox.hub.clock() - timedelta(days=9))
    github.asked.clear()
    read(two, github, tried=tried)
    assert github.asked == [KEPT]


def test_without_a_named_account_nothing_is_read(checkpoints: Checkpoints) -> None:
    repo_id(checkpoints)
    github = GitHub({})
    assert read(checkpoints, github) == 0
    assert github.asked == []


def test_a_custom_role_is_what_it_permits() -> None:
    assert rights.role_of({"id": 1, "role_name": "releaser", "permissions": {"pull": True, "push": True}}) == (
        1,
        "write",
    )
    assert rights.role_of({"id": 1, "permissions": {}}) == (1, "none")


# --- the job ---------------------------------------------------------------------------------------------------------


class Scope:
    def __init__(self, org: str) -> None:
        self.org_id, self.refreshed = org, 0

    def refresh_installed(self) -> None:
        self.refreshed += 1

    def refresh(self, _connection: Any) -> None:
        self.refreshed += 1

    def permits(self, org: str, _repo: str) -> bool:
        return org == self.org_id


def test_the_job_reads_with_the_reader_app(two: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    github = GitHub({"dfxswiss/agent": [person(ACCOUNT)], KEPT: [person(ACCOUNT)]})
    scope = Scope(str(two.outbox.desk.org))
    process = jobs._Process()
    monkeypatch.setattr(jobs, "PROCESS", process)
    monkeypatch.setattr(jobs, "reader_app_of", lambda _config: SimpleNamespace(guard=Guard()))
    monkeypatch.setattr(jobs, "AppRead", lambda _app, _clock: github)
    monkeypatch.setattr(github_access, "scope_of", lambda _context: scope)
    hub = two.outbox.hub
    context = SimpleNamespace(pool=hub.pool, clock=hub.clock, config=SimpleNamespace(dfx_app=None))
    assert jobs.collect(context) == 0  # no App key yet
    context.config.dfx_app = object()
    try:
        assert jobs.collect(context) == 2
        assert scope.refreshed == 2
        with hub.pool.connection() as other:  # another hub process holds the pass
            other.execute("SELECT pg_advisory_lock(%s)", (jobs.LOCK_KEY,))
            assert jobs.collect(context) == 0
            other.execute("SELECT pg_advisory_unlock(%s)", (jobs.LOCK_KEY,))
        monkeypatch.setattr(scope, "permits", lambda _org, _repo: False)
        assert jobs.collect(context) == 0  # the App may read none of the repositories
    finally:
        process.loop.close()


def test_the_jobs_are_registered() -> None:
    assert [job.name for job in jobs.JOBS] == [
        "personacts.rights",
        "personacts.pulls",
        "personacts.settle",
        "personacts.offers",
    ]


@pytest.mark.parametrize("item", [None, {}, {"id": "7", "permissions": {}}, {"id": 7, "permissions": []}])
def test_a_collaborator_out_of_form_is_no_right(item: Any) -> None:
    with pytest.raises(ValueError, match="out of form"):
        rights.role_of(item)
