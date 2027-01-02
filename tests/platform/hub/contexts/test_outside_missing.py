"""The open pull requests outside the core repositories a task created and the hub keeps no row of
(`agent_hub.records.outside_missing`), on a real PostgreSQL:

- a created pull request whose device named it without a head gets its row from GitHub's answer, with the workgroup, the
  task, the time and the operation of its creation, and a registration after it still wins;
- its registration makes the next pass look for it, without the interval;
- one GitHub names under another ID, in a repository with another name or without an ID gets none: a repository that
  took the name, a transferred one and a pull request of another actor never carry the task of the creation;
- a closed one, one in a repository the organization lists, one the installation does not reach, one created too long
  ago, one from before the name was taken, one registered without GitHub's ID and one with a row get none, and a closed
  one is read once;
- a pass reads at most one, within the hour's budget, and without a registration looks only every `LOOK_SECONDS`;
- a refusal leaves it for the next look, a rate limit for the next pass."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from agent_hub import features
from agent_hub.pulls.github_app import GitHubAppError
from agent_hub.records import outside_created, outside_missing, outside_read
from tests.platform.hub.contexts.test_core_pull_task import CoreOrg, core_org
from tests.platform.hub.contexts.test_pr_involvement import done, involve
from tests.platform.hub.contexts.test_ready_outside_hub import (
    ANSWER,
    HUB_OFF,
    NUMBER,
    Installation,
    context,
    fresh_budget,
    installation,
    ops,
    writer,
)
from tests.platform.hub.contexts.test_records_outside import HEAD, NEWER, REPO, noted, overview
from tests.platform.hub.operations.support import Ops, tag

__all__ = ["core_org", "fresh_budget", "installation", "ops", "writer"]
"""The fixtures of the modules they come from."""

ON = features.Switches("local", frozenset(features.FEATURES))
PULL_IDS = 2_900_000_000
"""GitHub's ID of the pull request `REPO#n` is this and `n`."""


@pytest.fixture(autouse=True)
def core(ops: Ops, core_org: CoreOrg) -> None:
    core_org(ops.scene.org)


@pytest.fixture(autouse=True)
def due(monkeypatch: pytest.MonkeyPatch) -> None:
    """No registration of another test makes a pass look (`outside_created.DUE`)."""
    monkeypatch.setattr(outside_created, "DUE", outside_created.Due())


def created(ops: Ops, number: int = NUMBER, *, name: str = "missing", pull_id: int | None = None) -> tuple[str, str]:
    """A session that created `REPO#number` from a branch without a push: its device names the pull request without a
    head, so the hub keeps no row; the session and the operation."""
    _task, session = ops.session()
    operation = done(ops, session, "github.create_pull_request")
    pull = {"repo": REPO, "number": number, "id": PULL_IDS + number if pull_id is None else pull_id}
    assert involve(ops, session, operation, "created", tag=tag(f"{name}-{number}"), pull=pull)[0] == 200
    assert rows(ops) == []
    return session, operation


def rows(ops: Ops) -> list[tuple[Any, ...]]:
    found: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT number, head_sha, task_id::text, wg_id::text FROM hub.pull_record_pull ORDER BY number"
    )
    return found


def fill(
    ops: Ops,
    client: Any,
    state: outside_missing.Missing,
    *,
    scope: Any = None,
    budget: outside_read.Budget | None = None,
    switches: features.Switches = ON,
) -> int:
    found = Installation(ops.desk.org) if scope is None else scope
    return asyncio.run(
        outside_missing.fill(context(ops, switches), client, found, state, budget or outside_read.Budget())
    )


class Reader:
    """The reader's client: answers the query of this module for each pull request of `REPO`, changed by `pull`."""

    def __init__(self, name: str, pull: dict[str, Any]) -> None:
        self.name, self.pull = name, pull
        self.asked: list[dict[str, Any]] = []

    async def graphql(self, query: str, variables: dict[str, Any]) -> SimpleNamespace:
        assert query == outside_missing.QUERY
        self.asked.append(variables)
        data = deepcopy(ANSWER)
        data["repository"]["nameWithOwner"] = self.name
        named = {"fullDatabaseId": str(PULL_IDS + variables["number"]), **self.pull}
        data["repository"]["pullRequest"].update(named)
        return SimpleNamespace(data=data)


def answer(name: str = REPO, **pull: Any) -> Reader:
    return Reader(name, pull)


def test_a_created_pull_request_without_a_row_gets_it_from_githubs_answer(ops: Ops) -> None:
    """Red before: nothing ever made the row, so the hub neither read the pull request nor took its reviews."""
    session, _operation = created(ops)
    task, wg = ops.scene.sessions[session]
    state, reader = outside_missing.Missing(), answer()
    assert fill(ops, reader, state) == 1
    assert rows(ops) == [(NUMBER, HEAD, task, wg)]
    assert [asked["number"] for asked in reader.asked] == [NUMBER]
    assert fill(ops, reader, state) == 0
    assert fill(ops, reader, outside_missing.Missing()) == 0  # it has its row now
    assert len(reader.asked) == 1
    ops.hub.clock.advance(5)
    assert noted(ops, session, "github.push", "pushed", head=NEWER) == (200, {"replayed": False})
    assert rows(ops) == [(NUMBER, NEWER, task, wg)]


def test_the_registration_makes_the_next_pass_look_at_once(ops: Ops) -> None:
    """Review 2 of #5865 (KONZEPT E-105). Red before: a pass had looked, so the next look came ten minutes later."""
    state, reader = outside_missing.Missing(), answer()
    assert fill(ops, reader, state) == 0
    session, operation = created(ops)
    assert fill(ops, reader, state) == 1
    pull = {"repo": REPO, "number": NUMBER, "id": PULL_IDS + NUMBER}
    replayed = involve(ops, session, operation, "created", tag=tag(f"missing-{NUMBER}"), pull=pull)
    assert replayed == (200, {"replayed": True})
    assert not outside_created.DUE.take()


def test_a_registration_with_its_head_makes_no_pass_look(ops: Ops) -> None:
    _task, session = ops.session()
    assert noted(ops, session, "github.create_pull_request", "created") == (200, {"replayed": False})
    assert not outside_created.DUE.take()
    assert ops.desk.rows("SELECT pull_id FROM hub.pull_record_created") == []


@pytest.mark.parametrize(
    "reader",
    [
        answer(fullDatabaseId=str(PULL_IDS - 1)),
        answer(fullDatabaseId=None),
        answer(fullDatabaseId=PULL_IDS + NUMBER),
        answer("other-org/outside"),
        answer(""),
    ],
    ids=["a reused name and number or another actor", "no ID", "an ID out of form", "transferred", "no name"],
)
def test_a_pull_request_not_proven_to_be_the_created_one_gets_no_row(ops: Ops, reader: Reader) -> None:
    """Review 2 of #5865. Red before: the repository's name and the number were the only proof, so the pull request
    another actor opened in a repository that took the name carried the task of the creation, and with it its admin."""
    created(ops)
    state = outside_missing.Missing()
    reader.asked.clear()
    assert fill(ops, reader, state) == 0
    ops.hub.clock.advance(outside_missing.LOOK_SECONDS)
    assert fill(ops, reader, state) == 0
    assert (len(reader.asked), rows(ops)) == (1, [])


def test_each_creation_of_a_number_is_asked_for_by_its_own_id(ops: Ops) -> None:
    """The newest creation under a name and number is not the pull request GitHub names, an earlier one is."""
    session, _operation = created(ops)
    task, wg = ops.scene.sessions[session]
    ops.hub.clock.advance(1)
    created(ops, name="again", pull_id=PULL_IDS - 1)
    state = outside_missing.Missing()
    assert [fill(ops, answer(), state) for _pass in range(2)] == [0, 1]
    assert rows(ops) == [(NUMBER, HEAD, task, wg)]


@pytest.mark.parametrize(("taken", "made"), [(0, 0), (-1, 1)], ids=["since the creation", "before it"])
def test_a_creation_from_before_the_name_was_taken_is_not_even_read(ops: Ops, taken: float, made: int) -> None:
    created(ops)
    ops.desk.execute(
        "INSERT INTO hub.covered_repo (id, org_id, full_name, github_id, state, due_at, first_seen_at, name_taken_at)"
        " SELECT %s, %s, %s, 77, 'covered', at, at, at + make_interval(secs => %s) FROM hub.pr_involvement",
        uuid4(),
        ops.desk.org,
        REPO.lower(),
        taken,
    )
    reader = answer()
    assert fill(ops, reader, outside_missing.Missing()) == made
    assert (len(reader.asked), len(rows(ops))) == (made, made)


def test_a_registration_without_githubs_id_gives_none(ops: Ops) -> None:
    """An older device names no ID: nothing proves which pull request it created."""
    _task, session = ops.session()
    operation = done(ops, session, "github.create_pull_request")
    pull = {"repo": REPO, "number": NUMBER}
    assert involve(ops, session, operation, "created", tag=tag("missing-id"), pull=pull)[0] == 200
    reader = answer()
    assert fill(ops, reader, outside_missing.Missing()) == 0
    assert (reader.asked, rows(ops)) == ([], [])


@pytest.mark.parametrize("state", ["CLOSED", "MERGED"])
def test_a_closed_pull_request_gets_none_and_is_read_once(ops: Ops, state: str) -> None:
    created(ops)
    known, reader = outside_missing.Missing(), answer(state=state)
    assert fill(ops, reader, known) == 0
    ops.hub.clock.advance(outside_missing.LOOK_SECONDS)
    assert fill(ops, reader, known) == 0
    assert (len(reader.asked), rows(ops)) == (1, [])


def test_an_answer_that_names_no_head_gives_none(ops: Ops) -> None:
    created(ops)
    assert fill(ops, answer(headRefOid=None), outside_missing.Missing()) == 0
    assert rows(ops) == []


@pytest.mark.parametrize("without", ["listed", "not reached", "too old", "switch off", "no client", "no answer yet"])
def test_what_the_hub_does_not_act_for_is_not_even_read(ops: Ops, without: str) -> None:
    created(ops)
    if without == "listed":
        overview(ops)
    if without == "too old":
        ops.hub.clock.advance(outside_missing.SINCE.total_seconds() + 1)
    scope = Installation(ops.desk.org, reached=without != "not reached")
    scope.known = without != "no answer yet"
    reader = answer()
    client = None if without == "no client" else reader
    switches = HUB_OFF if without == "switch off" else ON
    assert fill(ops, client, outside_missing.Missing(), scope=scope, switches=switches) == 0
    assert (reader.asked, rows(ops)) == ([], [])


def test_a_pass_reads_one_within_the_hours_budget(ops: Ops) -> None:
    created(ops)
    created(ops, NUMBER + 1)
    state, reader, budget = outside_missing.Missing(), answer(), outside_read.Budget(1)
    assert fill(ops, reader, state, budget=budget) == 1
    assert fill(ops, reader, state, budget=budget) == 0  # the hour's budget is spent
    assert len(reader.asked) == 1
    ops.hub.clock.advance(3600)
    assert fill(ops, reader, state, budget=budget) == 1
    assert len(rows(ops)) == 2


class Refusing:
    """The reader's client whose every read GitHub refuses with `code`."""

    def __init__(self, code: str) -> None:
        self.code = code
        self.asked = 0

    async def graphql(self, _query: str, _variables: dict[str, Any]) -> None:
        self.asked += 1
        raise GitHubAppError(self.code)


def test_a_refusal_leaves_it_for_the_next_look(ops: Ops) -> None:
    created(ops)
    state, refusing = outside_missing.Missing(), Refusing("not_found")
    assert fill(ops, refusing, state) == 0
    assert fill(ops, refusing, state) == 0
    assert refusing.asked == 1
    ops.hub.clock.advance(outside_missing.LOOK_SECONDS)
    assert fill(ops, answer(), state) == 1


def test_a_rate_limit_ends_the_pass_and_leaves_it_the_next_one(ops: Ops) -> None:
    created(ops)
    state = outside_missing.Missing()
    with pytest.raises(GitHubAppError):
        fill(ops, Refusing("throttled"), state)
    assert fill(ops, answer(), state) == 1


def test_the_memory_of_read_pull_requests_is_bounded(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    _session, operation = created(ops)
    monkeypatch.setattr(outside_missing, "DONE_MAX", 1)
    state = outside_missing.Missing()
    state.done.add(uuid4())
    assert fill(ops, answer(state="CLOSED"), state) == 0
    assert state.done == {UUID(operation)}
