"""The open pull requests outside the core repositories a task created and the hub keeps no row of
(`agent_hub.records.outside_missing`), on a real PostgreSQL:

- a created pull request whose device named it without a head gets its row from GitHub's answer, with the workgroup, the
  task, the time and the operation of its creation, and a registration after it still wins;
- a closed one, one in a repository the organization lists, one the installation does not reach, one created too long
  ago and one with a row get none, and a closed one is read once;
- a pass reads at most one, within the hour's budget, and looks for them only every `LOOK_SECONDS`;
- a refusal leaves it for the next look, a rate limit for the next pass."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from typing import Any

import pytest

from agent_hub import features
from agent_hub.pulls.github_app import GitHubAppError
from agent_hub.records import outside_missing, outside_read
from tests.platform.hub.contexts.test_core_pull_task import CoreOrg, core_org
from tests.platform.hub.contexts.test_pr_involvement import done, involve
from tests.platform.hub.contexts.test_ready_outside_hub import (
    ANSWER,
    HUB_OFF,
    NUMBER,
    Installation,
    Reader,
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


@pytest.fixture(autouse=True)
def core(ops: Ops, core_org: CoreOrg) -> None:
    core_org(ops.scene.org)


def created(ops: Ops, number: int = NUMBER) -> tuple[str, str]:
    """A session that created `REPO#number` from a branch without a push: its device names the pull request without a
    head, so the hub keeps no row; the session and the operation."""
    _task, session = ops.session()
    operation = done(ops, session, "github.create_pull_request")
    pull = {"repo": REPO, "number": number}
    assert involve(ops, session, operation, "created", tag=tag(f"missing-{number}"), pull=pull)[0] == 200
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


def answer(**pull: Any) -> Reader:
    found = deepcopy(ANSWER)
    found["repository"]["pullRequest"].update(pull)
    return Reader(found)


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
    _task, session = ops.session()
    second = done(ops, session, "github.create_pull_request")
    pull = {"repo": REPO, "number": NUMBER + 1}
    assert involve(ops, session, second, "created", tag=tag("missing-second"), pull=pull)[0] == 200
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
    created(ops)
    monkeypatch.setattr(outside_missing, "DONE_MAX", 1)
    state = outside_missing.Missing()
    state.done.add(("example-org/other", 1))
    assert fill(ops, answer(state="CLOSED"), state) == 0
    assert state.done == {(REPO.lower(), NUMBER)}
