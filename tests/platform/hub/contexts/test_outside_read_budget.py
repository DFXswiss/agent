"""The read budget and the writer's comparisons outside the core repositories (#2549;
docs/platform/pull-request-records.md, "The hub acts outside the core repositories"; `agent_hub.records.outside_read`,
`agent_hub.records.outside_write`), on a real PostgreSQL:

- a row nobody works on is read every `QUIET_SECONDS`, a busy one every `READ_SECONDS` - also while the start of the
  light checks its clean Review 1 record marked waits for the job's outcome -, and a change after its last read (a
  Ready marked on it) makes it due again after `READ_SECONDS` however long its quiet time is;
- the reads of any hour stop at `HOUR_MAX`, and the hour after has room again;
- a Ready whose fresh read names the pull request out of draft already is `stale` at once, with no write;
- a Ready GitHub answered without its head is `unconfirmed`, the first read after it turns it into `compare`, and the
  writer decides it once from that read: `done` for the decided head out of draft, `unwritten` for a draft, back to
  draft (`reverted`) for a newer head the hub's own App took out of draft, and `stale` for one a person took out;
- the review findings of #2549: a refused Ready a newer read may change makes a quiet row due for the next pass, and
  one no read changes leaves it; a quiet row with pending checks is read every `PENDING_SECONDS`; a closed row is read
  again every `QUIET_SECONDS`, never sooner, and never once it settled for `RECHECK_SECONDS`, until it changes; an
  error the writer does not name is compared with the next read; the writer waits while the process's scope is not
  built; and a claim a stopped hub left is settled after `outside_write.STUCK`;
- a delivery that closes or reopens a pull request begins the reader's next pass, which reads its row and the rows that
  wait for it at once, also one that comes during their read, and no delivery that changes neither (`outside_ended`)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub import features, github_access
from agent_hub.jobs import wakes
from agent_hub.prflow import live
from agent_hub.pulls.github_app import GitHubAppError
from agent_hub.records import outside_checks, outside_ended, outside_read, outside_ready, outside_write
from tests.platform.hub.contexts.test_outside_follow import delivered, reached
from tests.platform.hub.contexts.test_ready_outside_hub import (
    ANSWER,
    CLEAN,
    NUMBER,
    OWN,
    TYPE,
    Installation,
    Lifecycle,
    NoWayBack,
    Reader,
    accepted,
    carried,
    context,
    fresh_budget,
    installation,
    installed,
    kept,
    marks,
    ops,
    read,
    refusal,
    refusals_audited,
    target,
    writer,
)
from tests.platform.hub.contexts.test_records_outside import HEAD, NEWER, REPO
from tests.platform.hub.operations.support import Ops

ON = features.Switches("local", frozenset(features.FEATURES))
__all__ = ["fresh_budget", "installation", "ops", "reached", "writer"]
"""The fixtures of `test_ready_outside_hub` and `test_outside_follow`, which this module takes as its own."""


def _pass(ops: Ops, reader: Reader, budget: outside_read.Budget | None = None) -> int:
    """One pass of the read with the installation reaching `REPO` and a budget of its own."""
    scope = Installation(ops.desk.org)
    return asyncio.run(outside_read.read_due(context(ops, ON), reader, scope, budget or outside_read.Budget()))


def _started(ops: Ops) -> None:
    """The job `records.outside_light` recorded the outcome of the start of the light checks the clean Review 1 record
    marked, as `outside_light.OUTCOME` writes it: the start waits no more, so it keeps the row busy no longer (module
    docstring of `outside_read`, "The read budget")."""
    ops.desk.execute(
        "UPDATE hub.pull_record_pull SET light_outcome = 'done', updated_at = %s WHERE light_head IS NOT NULL",
        ops.hub.clock(),
    )


def _quiet(ops: Ops, *, review2: bool = True) -> tuple[Reader, str]:
    """A row nobody changed for longer than `RECENT_SECONDS` since its first read, read again: its next read is
    `QUIET_SECONDS` away; with the reader and the session of its task. The first read changes the row (its state and
    facts), which keeps it busy for `RECENT_SECONDS`; the start of the light checks its clean Review 1 record marked is
    settled (`_started`), since a waiting start keeps the row busy."""
    _task, session = kept(ops, review2=review2)
    _started(ops)
    reader = Reader(ANSWER)
    assert _pass(ops, reader) == 1
    ops.hub.clock.advance(outside_read.RECENT_SECONDS + 1)
    assert _pass(ops, reader) == 1
    return reader, session


def test_a_row_nobody_works_on_is_read_only_after_the_quiet_time(ops: Ops) -> None:
    reader, _session = _quiet(ops)
    ops.hub.clock.advance(2 * outside_read.READ_SECONDS)
    assert _pass(ops, reader) == 0
    ops.hub.clock.advance(outside_read.QUIET_SECONDS)
    assert _pass(ops, reader) == 1
    assert len(reader.asked) == 3


def test_a_busy_row_is_read_every_minute(ops: Ops) -> None:
    kept(ops)  # its head and records changed just now
    reader = Reader(ANSWER)
    assert _pass(ops, reader) == 1
    assert _pass(ops, reader) == 0
    ops.hub.clock.advance(outside_read.READ_SECONDS + 1)
    assert _pass(ops, reader) == 1


def test_a_change_after_the_read_makes_a_quiet_row_due_after_a_minute(ops: Ops) -> None:
    reader, _session = _quiet(ops)
    ops.desk.execute("UPDATE hub.pull_record_pull SET updated_at = %s", ops.hub.clock() + timedelta(seconds=1))
    ops.hub.clock.advance(outside_read.READ_SECONDS / 2)
    assert _pass(ops, reader) == 0  # never twice within `READ_SECONDS`
    ops.hub.clock.advance(outside_read.READ_SECONDS)
    assert _pass(ops, reader) == 1
    [(due,)] = ops.desk.rows("SELECT read_due_at - read_at FROM hub.pull_record_pull")
    assert due == timedelta(seconds=outside_read.READ_SECONDS)  # changed within `RECENT_SECONDS`: busy


def test_the_reads_of_an_hour_stop_at_the_bound(ops: Ops) -> None:
    kept(ops)
    budget, now = outside_read.Budget(), ops.hub.clock()
    for _read in range(outside_read.HOUR_MAX):
        budget.spend(now)
    reader = Reader(ANSWER)
    assert _pass(ops, reader, budget) == 0
    assert reader.asked == []
    ops.hub.clock.advance(3600)
    assert budget.room(ops.hub.clock()) == outside_read.HOUR_MAX
    assert _pass(ops, reader, budget) == 1
    assert budget.room(ops.hub.clock()) == outside_read.HOUR_MAX - 1


def test_a_ready_of_a_pull_request_out_of_draft_already_is_stale_at_once(ops: Ops) -> None:
    accepted(ops)
    read(ops, {**CLEAN, "draft": False})
    lifecycle = Lifecycle()
    assert carried(ops, lifecycle) == {"stale": 1}
    assert lifecycle.written == []
    assert marks(ops) == [(HEAD, OWN, "stale", True)]


class Headless(Lifecycle):
    """The organization's writer whose Ready answer names no head."""

    def write(self, write: live.Write) -> str | None:
        super().write(write)
        return None


def _answer(*, head: str, draft: bool, by: str | None = None) -> dict[str, Any]:
    """GitHub's answer of `outside_read.QUERY` at `head`; `by` the type of the actor of its newest Ready."""
    found = deepcopy(ANSWER)
    pull = found["repository"]["pullRequest"]
    pull.update({"headRefOid": head, "isDraft": draft})
    pull["commits"]["nodes"][0]["commit"]["oid"] = head
    if by is not None:
        login = "dfx-agent[bot]" if by == "Bot" else "someone"
        actor: dict[str, Any] = {"__typename": by, "login": login, **({"databaseId": 99} if by == "User" else {})}
        event: dict[str, Any] = {
            "__typename": "ReadyForReviewEvent",
            "createdAt": "2026-12-24T12:00:00Z",
            "actor": actor,
        }
        pull["timelineItems"] = {"totalCount": 1, "nodes": [event]}
    return found


def _unconfirmed(ops: Ops) -> None:
    """A Ready the writer carried out without GitHub naming its head (`UNCONFIRMED`)."""
    accepted(ops)
    ops.hub.clock.advance(outside_read.READ_SECONDS + 1)
    assert carried(ops, Headless()) == {outside_write.UNCONFIRMED: 1}


@pytest.mark.parametrize(
    ("answer", "outcome", "written"),
    [
        (_answer(head=HEAD, draft=False), "done", []),
        (_answer(head=HEAD, draft=True), outside_write.UNWRITTEN, []),
        (_answer(head=NEWER, draft=False, by="Bot"), "reverted", [("draft_hold", NEWER)]),
        (_answer(head=NEWER, draft=False, by="User"), "stale", []),
    ],
    ids=["done", "unwritten", "reverted", "a-persons-ready"],
)
def test_a_ready_without_its_head_is_compared_once_with_the_next_read(
    ops: Ops, answer: dict[str, Any], outcome: str, written: list[tuple[str, str]]
) -> None:
    _unconfirmed(ops)
    assert marks(ops) == [(HEAD, OWN, outside_write.UNCONFIRMED, True)]
    lifecycle = Lifecycle()
    assert carried(ops, lifecycle) == {}  # nothing to compare before a read
    assert _pass(ops, Reader(answer)) == 1
    assert marks(ops) == [(HEAD, OWN, outside_write.COMPARE, True)]
    assert carried(ops, lifecycle) == {outcome: 1}
    assert [(write.kind, write.head_sha) for write in lifecycle.written] == written
    assert marks(ops) == [(HEAD, OWN, outcome, True)]
    assert carried(ops, lifecycle) == {}  # once


def _due(ops: Ops) -> tuple[Any, ...]:
    """The row's next read after its last one, and whether it is never (`infinity`)."""
    [row] = ops.desk.rows(
        "SELECT CASE WHEN read_due_at = 'infinity' THEN NULL ELSE read_due_at - read_at END,"
        " read_due_at = 'infinity' FROM hub.pull_record_pull"
    )
    return tuple(row)


def _pending(*, state: str = "OPEN") -> dict[str, Any]:
    """GitHub's answer of `outside_read.QUERY` at `HEAD` in `state` with the checks of the head pending."""
    found = _answer(head=HEAD, draft=True)
    found["repository"]["pullRequest"]["state"] = state
    found["repository"]["pullRequest"]["commits"]["nodes"][0]["commit"]["statusCheckRollup"] = {"state": "PENDING"}
    return found


def test_a_refused_ready_on_a_quiet_row_makes_it_due_for_the_next_pass(ops: Ops) -> None:
    reader, session = _quiet(ops)
    assert _due(ops) == (timedelta(seconds=outside_read.QUIET_SECONDS), False)
    ops.hub.clock.advance(outside_ready.FRESH.total_seconds())  # the read is no longer fresh
    request = ops.request(session, TYPE, ready_target=target())
    assert ops.register(request).json() == refusal("facts_unavailable")
    assert _pass(ops, reader) == 1  # read on the next pass, not half an hour later
    assert ops.register(ops.request(session, TYPE, ready_target=target())).json()["state"] == "accepted"


def test_a_refusal_no_read_changes_leaves_the_rows_next_read(ops: Ops) -> None:
    reader, session = _quiet(ops, review2=False)
    assert ops.register(ops.request(session, TYPE, ready_target=target())).json() == refusal("review2_missing")
    assert _due(ops) == (timedelta(seconds=outside_read.QUIET_SECONDS), False)
    assert _pass(ops, reader) == 0


def test_a_quiet_row_with_pending_checks_is_read_every_five_minutes(ops: Ops) -> None:
    kept(ops)
    _started(ops)
    ops.hub.clock.advance(outside_read.RECENT_SECONDS + 1)
    assert _pass(ops, Reader(_pending())) == 1
    ops.hub.clock.advance(outside_read.RECENT_SECONDS + 1)  # the change of the facts is old now
    assert _pass(ops, Reader(_pending())) == 1
    assert _due(ops) == (timedelta(seconds=outside_read.PENDING_SECONDS), False)


def test_a_start_of_the_light_checks_that_waits_keeps_the_row_busy(ops: Ops) -> None:
    kept(ops)  # its clean Review 1 record marks the start, and no job has recorded its outcome
    reader = Reader(ANSWER)
    assert _pass(ops, reader) == 1
    ops.hub.clock.advance(outside_read.RECENT_SECONDS + 1)
    assert _pass(ops, reader) == 1
    assert _due(ops) == (timedelta(seconds=outside_read.READ_SECONDS), False)
    _started(ops)
    ops.hub.clock.advance(outside_read.READ_SECONDS)
    assert _pass(ops, reader) == 1  # the outcome changed the row after its last read
    ops.hub.clock.advance(outside_read.RECENT_SECONDS + 1)
    assert _pass(ops, reader) == 1
    assert _due(ops) == (timedelta(seconds=outside_read.QUIET_SECONDS), False)  # settled and old: quiet


def test_a_closed_row_is_read_again_after_the_quiet_time_and_never_once_it_settled(ops: Ops) -> None:
    kept(ops)
    closed = Reader(_answer(head=HEAD, draft=True))
    closed.data["repository"]["pullRequest"]["state"] = "CLOSED"
    assert _pass(ops, closed) == 1
    assert _due(ops) == (timedelta(seconds=outside_read.QUIET_SECONDS), False)  # never busy, though it changed
    ops.hub.clock.advance(outside_read.QUIET_SECONDS)
    assert _pass(ops, closed) == 1  # a pull request that reopens is seen within the quiet time
    ops.hub.clock.advance(outside_read.RECHECK_SECONDS)
    assert _pass(ops, closed) == 1
    assert _due(ops) == (None, True)  # unchanged for a week: read only once it changes again
    ops.hub.clock.advance(outside_read.RECHECK_SECONDS)
    assert _pass(ops, closed) == 0
    ops.desk.execute("UPDATE hub.pull_record_pull SET head_at = %s", ops.hub.clock())  # a new head
    ops.hub.clock.advance(2 * outside_read.READ_SECONDS)
    assert _pass(ops, Reader(ANSWER)) == 1
    assert ops.desk.rows("SELECT state FROM hub.pull_record_pull") == [("open",)]


def test_an_error_the_writer_does_not_name_is_compared_with_the_next_read(ops: Ops) -> None:
    accepted(ops)
    assert carried(ops, Lifecycle(error=RuntimeError("after the write"))) == {outside_write.UNCONFIRMED: 1}
    assert _pass(ops, Reader(_answer(head=NEWER, draft=False, by="Bot"))) == 1
    lifecycle = Lifecycle()
    assert carried(ops, lifecycle) == {"reverted": 1}
    assert [(write.kind, write.head_sha) for write in lifecycle.written] == [("draft_hold", NEWER)]


def test_a_refused_way_back_to_draft_after_the_comparison_is_audited_once(ops: Ops) -> None:
    """Before, the comparison kept the refusal on the row alone."""
    _unconfirmed(ops)
    assert _pass(ops, Reader(_answer(head=NEWER, draft=False, by="Bot"))) == 1
    assert carried(ops, NoWayBack()) == {"refused:revert_github_403": 1}
    assert [reason for reason, _merges in refusals_audited(ops)] == ["revert_refused:github_403"]
    assert carried(ops, NoWayBack()) == {}
    assert len(refusals_audited(ops)) == 1


def _undecided(ops: Ops, scope: str) -> github_access.Scope | None:
    """A scope nothing is decided on: `none` is not built, `unknown` got no answer of GitHub yet, `partial` one that
    may lack the repositories of the row's account (ADR-2842)."""
    if scope == "none":
        return None
    found = github_access.Scope(str(ops.desk.org), reach=lambda: (frozenset({"another-org/site"}), True))
    if scope == "partial":
        found.refresh_installed()
    assert found.known is (scope == "partial")
    return found


@pytest.mark.parametrize("scope", ["none", "unknown", "partial"])
def test_the_writer_waits_while_the_scope_is_not_built(ops: Ops, monkeypatch: pytest.MonkeyPatch, scope: str) -> None:
    _unconfirmed(ops)
    assert _pass(ops, Reader(_answer(head=NEWER, draft=False, by="Bot"))) == 1
    assert marks(ops) == [(HEAD, OWN, outside_write.COMPARE, True)]
    unbuilt = _undecided(ops, scope)
    monkeypatch.setattr(github_access, "process_scope", lambda: unbuilt)
    lifecycle = Lifecycle()
    assert carried(ops, lifecycle) == {"deferred": 1}  # the comparison waits: its way back to draft is never dropped
    assert lifecycle.written == []
    assert marks(ops) == [(HEAD, OWN, outside_write.COMPARE, True)]
    monkeypatch.setattr(github_access, "process_scope", lambda: installed(ops.desk.org, REPO))
    assert carried(ops, lifecycle) == {"reverted": 1}


@pytest.mark.parametrize("scope", ["unknown", "partial"])
def test_a_waiting_ready_waits_while_the_scope_is_not_built(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, scope: str
) -> None:
    accepted(ops)
    unbuilt = _undecided(ops, scope)
    monkeypatch.setattr(github_access, "process_scope", lambda: unbuilt)
    lifecycle = Lifecycle()
    assert carried(ops, lifecycle) == {"deferred": 1}
    assert marks(ops) == [(HEAD, OWN, None, True)]
    monkeypatch.setattr(github_access, "process_scope", lambda: installed(ops.desk.org, REPO))
    assert carried(ops, lifecycle) == {"done": 1}


@pytest.mark.parametrize(
    ("left", "settled"),
    [("claimed", outside_write.UNCONFIRMED), (outside_write.REVERTING, "revert_failed")],
)
def test_a_claim_a_stopped_hub_left_is_settled_after_a_while(ops: Ops, left: str, settled: str) -> None:
    accepted(ops)
    ops.desk.execute("UPDATE hub.pull_record_pull SET ready_outcome = %s", left)
    lifecycle = Lifecycle()
    assert carried(ops, lifecycle) == {}  # a claim of just now may still be writing
    stuck = outside_write.STUCK.total_seconds() + 1
    assert carried(ops, lifecycle, seconds=stuck) == {outside_write.UNSETTLED: 1}
    assert lifecycle.written == []
    assert marks(ops) == [(HEAD, OWN, settled, True)]
    assert carried(ops, lifecycle, seconds=stuck) == {}


def test_a_read_that_fails_in_any_way_ends_no_pass_and_keeps_no_row_first(ops: Ops) -> None:
    """Review 1 of #5492 at 07530c6b: an error of another kind ended every pass at the same row."""
    kept(ops)

    class Broken(Reader):
        async def graphql(self, query: str, variables: dict[str, Any]) -> SimpleNamespace:
            raise KeyError("foo")

    assert _pass(ops, Broken(ANSWER)) == 1
    assert ops.desk.rows("SELECT facts, read_at IS NOT NULL FROM hub.pull_record_pull") == [(None, True)]
    assert _pass(ops, Broken(ANSWER)) == 0  # read, so it is not first in line again
    ops.hub.clock.advance(outside_read.READ_SECONDS + 1)
    assert _pass(ops, Reader(ANSWER)) == 1
    assert ops.desk.rows("SELECT facts IS NOT NULL FROM hub.pull_record_pull") == [(True,)]


@pytest.mark.parametrize(
    ("guard", "expected"),
    [("[" * 100_000, (None, None)), ('{"lifecycle": {"light_workflows": ["a\\u0000"]}}', ("true", "false"))],
    ids=["deep", "nul"],
)
def test_a_guard_file_out_of_form_reads_as_such(ops: Ops, guard: str, expected: tuple[str | None, str | None]) -> None:
    kept(ops)
    answer = deepcopy(ANSWER)
    answer["repository"]["guard"] = {"text": guard, "isTruncated": False}
    assert _pass(ops, Reader(answer)) == 1
    found = ops.desk.rows("SELECT facts ->> 'light_unread', facts ->> 'auto_ready' FROM hub.pull_record_pull")
    assert found == [expected]


OTHER = "example-org/other"


class Waiting(Reader):
    """The reader's client for a pull request whose text names number 3, in `state` at GitHub and without a row of
    the hub; `during` runs once while GitHub is asked for it."""

    def __init__(self, line: str, state: str = "OPEN") -> None:
        answer = deepcopy(ANSWER)
        answer["repository"]["pullRequest"]["body"] = f"EN: x\n\n## Depends on\n\n- Merge order: {line}\n"
        super().__init__(answer)
        self.state = state
        self.during: Callable[[], None] = lambda: None

    async def graphql(self, query: str, variables: dict[str, Any]) -> SimpleNamespace:
        if query == outside_read.QUERY:
            return await super().graphql(query, variables)
        found = SimpleNamespace(data={"repository": {"p3": {"state": self.state}}}, issues=())
        self.during()
        return found


def _pull_event(action: str, number: int, repo: str = REPO) -> dict[str, Any]:
    return {"action": action, "pull_request": {"number": number}, "repository": {"full_name": repo.lower(), "id": 78}}


def _reaches(ops: Ops, *repos: str) -> None:
    ops.desk.execute("UPDATE hub.installation_reach SET repos = %s", [repo.lower() for repo in repos])


def _waits(ops: Ops) -> bool:
    [(waits,)] = ops.desk.rows("SELECT COALESCE(facts ->> 'after_unmerged' = 'true', false) FROM hub.pull_record_pull")
    return bool(waits)


@pytest.fixture
def told_anew(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outside_ended, "TOLD", outside_checks.Told())


@pytest.mark.usefixtures("reached", "told_anew")
@pytest.mark.parametrize(("line", "repo"), [("after #3", REPO), (f"after {OTHER}#3", OTHER)])
def test_the_end_of_an_earlier_pull_request_without_a_row_ends_the_hold_at_once(ops: Ops, line: str, repo: str) -> None:
    """Review 1 of #5492 (KONZEPT E-105): only the next read of the schedule ended it, up to five minutes later."""
    kept(ops)
    _reaches(ops, REPO, OTHER)
    reader = Waiting(line)
    assert (_pass(ops, reader), _waits(ops)) == (1, True)
    assert _pass(ops, reader) == 0  # nothing is due
    for other in (_pull_event("edited", 3, repo), _pull_event("closed", 4, repo)):
        assert delivered(ops, "pull_request", other).ended == ()
    woken, reader.state = wakes(outside_ended.READ_JOB), "MERGED"
    assert len(delivered(ops, "pull_request", _pull_event("closed", 3, repo)).ended) == 1
    assert wakes(outside_ended.READ_JOB) > woken
    assert (_pass(ops, reader), _waits(ops)) == (1, False)
    assert _pass(ops, reader) == 0  # once
    assert delivered(ops, "pull_request", _pull_event("closed", 3, repo)).ended == ()


@pytest.mark.usefixtures("reached", "told_anew")
def test_an_end_during_the_read_is_answered_by_the_pass_after_it(ops: Ops) -> None:
    """The read asked GitHub before the end and writes the hold after it, so its answer alone would lose the event."""
    kept(ops)
    reader = Waiting("after #3")
    assert (_pass(ops, reader), _waits(ops)) == (1, True)

    def ends() -> None:
        reader.during, reader.state = lambda: None, "CLOSED"
        assert len(delivered(ops, "pull_request", _pull_event("closed", 3)).ended) == 1

    reader.during = ends
    ops.hub.clock.advance(outside_read.PENDING_SECONDS + 1)
    assert (_pass(ops, reader), _waits(ops)) == (1, True)
    assert (_pass(ops, reader), _waits(ops)) == (1, False)


@pytest.mark.usefixtures("reached", "told_anew")
@pytest.mark.parametrize("action", ["closed", "reopened"])
def test_the_row_of_a_closed_or_reopened_pull_request_is_read_at_once(ops: Ops, action: str) -> None:
    kept(ops)
    assert _pass(ops, Reader(ANSWER)) == 1
    answer = deepcopy(ANSWER)
    answer["repository"]["pullRequest"]["state"] = "CLOSED" if action == "closed" else "OPEN"
    assert len(delivered(ops, "pull_request", _pull_event(action, NUMBER)).ended) == 1
    assert _pass(ops, Reader(answer)) == 1
    expected = "closed" if action == "closed" else "open"
    assert ops.desk.rows("SELECT state FROM hub.pull_record_pull") == [(expected,)]


@pytest.mark.usefixtures("reached", "told_anew")
def test_a_told_row_waits_for_the_budget_and_for_a_rate_limit(ops: Ops) -> None:
    kept(ops)
    assert _pass(ops, Reader(ANSWER)) == 1
    delivered(ops, "pull_request", _pull_event("closed", NUMBER))
    assert _pass(ops, Reader(ANSWER), outside_read.Budget(0)) == 0

    class Limited(Reader):
        async def graphql(self, query: str, variables: dict[str, Any]) -> SimpleNamespace:
            raise GitHubAppError("throttled")

    with pytest.raises(GitHubAppError):
        _pass(ops, Limited(ANSWER))
    assert _pass(ops, Reader(ANSWER)) == 1
    assert _pass(ops, Reader(ANSWER)) == 0


@pytest.mark.usefixtures("reached", "told_anew")
def test_a_repository_no_organization_reaches_tells_nothing(ops: Ops) -> None:
    kept(ops)
    _reaches(ops)
    assert delivered(ops, "pull_request", _pull_event("closed", NUMBER)).ended == ()
