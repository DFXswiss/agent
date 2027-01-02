"""The read budget and the writer's comparisons outside the core repositories (#2549;
docs/platform/pull-request-records.md, "The hub acts outside the core repositories"; `agent_hub.records.outside_read`,
`agent_hub.records.outside_write`), on a real PostgreSQL:

- a row nobody works on is read every `QUIET_SECONDS`, a busy one every `READ_SECONDS` - also while the start of the
  light checks its clean Review 1 record marked waits for the job's outcome -, and a change after its last read (a
  Ready marked on it) makes it due again after `READ_SECONDS` however long its quiet time is;
- the reads of any hour stop at `HOUR_MAX`, and the hour after has room again;
- the job `records.outside_read` reads apart from the reader's pass under its guard, and a pass that reads nothing says
  why (#5878); each pass asks for the next one when the next row falls due, and whatever makes a row due wakes the job
  (KONZEPT E-105);
- a Ready whose fresh read names the pull request out of draft already is `stale` at once, with no write;
- a Ready GitHub answered without its head is `unconfirmed`, the first read after it turns it into `compare`, and the
  writer decides it once from that read: `done` for the decided head out of draft, `unwritten` for a draft, back to
  draft (`reverted`) for a newer head the hub's own App took out of draft, and `stale` for one a person took out;
- the review findings of #2549: a refused Ready a newer read may change makes a quiet row due for the next pass, and
  one no read changes leaves it; a quiet row with pending checks is read every `PENDING_SECONDS`; a closed row is read
  again every `QUIET_SECONDS`, never sooner, and never once it settled for `RECHECK_SECONDS`, until it changes; an
  error the writer does not name is compared with the next read; the writer waits while the process's scope is not
  built; and a claim a stopped hub left is settled after `outside_write.STUCK`."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterator
from copy import deepcopy
from datetime import timedelta
from functools import partial
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub import features, github_access
from agent_hub.jobs import wakes
from agent_hub.prflow import live
from agent_hub.pulls import reader as pull_reader
from agent_hub.pulls.github_app import GitHubAppError, RateGuard
from agent_hub.records import (
    outside,
    outside_checks,
    outside_merge,
    outside_read,
    outside_reading,
    outside_ready,
    outside_write,
)
from tests.platform.hub.contexts.test_ready_outside_hub import (
    ANSWER,
    CLEAN,
    HUB_OFF,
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
from tests.platform.hub.contexts.test_records_outside import HEAD, NEWER, REPO, noted
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_review_records import verdict

ON = features.Switches("local", frozenset(features.FEATURES))
__all__ = ["fresh_budget", "installation", "ops", "writer"]
"""The fixtures of `test_ready_outside_hub`, which this module takes as its own."""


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


class Lane:
    """The job `records.outside_read` of this process beside a reader of the installation, whose guard it shares."""

    def __init__(self, ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
        self.ops, self.guard = ops, RateGuard()
        self.client: Any = Reader(ANSWER)
        self.scope = Installation(ops.desk.org)
        self.beside: Any = SimpleNamespace(app=SimpleNamespace(guard=self.guard), scope=self.scope)
        self.budget = outside_read.Budget()
        self.next: list[float] = []  # when each pass asked for the next one

        def asked_for(name: str, seconds: float) -> None:
            assert name == outside.READ_JOB
            self.next.append(seconds)

        monkeypatch.setattr(outside_reading, "next_pass", asked_for)
        monkeypatch.setattr(outside_reading, "LANE", outside_reading.Lane())
        monkeypatch.setattr(outside_read, "BUDGET", self.budget)
        monkeypatch.setattr(pull_reader, "current", lambda: self.beside)
        monkeypatch.setattr(github_access, "client_for", lambda _config, *, outside: self.client if outside else None)

    def run(self, switches: features.Switches = ON) -> int:
        return outside_reading.run(context(self.ops, switches))

    def hold(self, seconds: float) -> None:
        self.guard.hold(self.ops.hub.clock().timestamp() + seconds)


@pytest.fixture
def lane(ops: Ops, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> Iterator[Lane]:
    caplog.set_level(logging.INFO, logger="agent_hub.records")
    yield Lane(ops, monkeypatch)
    if outside_reading.LANE.loop is not None:
        outside_reading.LANE.loop.close()


def said(caplog: pytest.LogCaptureFixture) -> list[str]:
    """What the log says of the skipped passes."""
    return [message for message in caplog.messages if message.startswith("records.outside_read ")]


def test_the_job_reads_what_is_due_beside_the_reader(ops: Ops, lane: Lane, caplog: pytest.LogCaptureFixture) -> None:
    """Red on the old state: the read was a step of the reader's pass, after every build and queued read."""
    kept(ops)
    assert (lane.run(), lane.run()) == (1, 0)
    assert len(lane.client.asked) == 1
    assert lane.client.guard is lane.guard  # one budget with the reader
    assert said(caplog) == []  # nothing due is no skipped pass


@pytest.mark.parametrize("reason", ["client", "no client", "hold", "scope", "budget"])
def test_a_pass_that_reads_nothing_says_why(
    ops: Ops, lane: Lane, caplog: pytest.LogCaptureFixture, reason: str
) -> None:
    kept(ops)
    client = lane.client
    if reason == "client":
        lane.beside = None
    elif reason == "no client":
        lane.client = None
    elif reason == "hold":
        lane.hold(30)
    elif reason == "scope":
        lane.scope.known = False
    else:
        lane.budget.limit = 0
    assert lane.run() == 0
    assert client.asked == []
    assert said(caplog) == [f"records.outside_read skipped: {reason.removeprefix('no ')}, 1 passes"]
    assert lane.next == [outside_reading.SPACING_SECONDS]  # looked at again soon, not after the interval


def test_a_reason_that_lasts_is_counted_and_not_logged_with_every_pass(
    ops: Ops, lane: Lane, caplog: pytest.LogCaptureFixture
) -> None:
    kept(ops)
    lane.hold(70)
    for _round in range(13):
        assert lane.run() == 0
        ops.hub.clock.advance(outside_reading.SAY_SECONDS / 12)
    ops.hub.clock.advance(10)
    lane.scope.known = False
    assert lane.run() == 0
    lane.scope.known = True
    assert lane.run() == 1
    assert said(caplog) == [
        "records.outside_read skipped: hold, 1 passes",
        "records.outside_read skipped: hold, 13 passes",
        "records.outside_read no longer skipped: hold, 13 passes",
        "records.outside_read skipped: scope, 1 passes",
        "records.outside_read no longer skipped: scope, 1 passes",
    ]


def test_a_hold_that_begins_with_the_read_leaves_the_row_due(
    ops: Ops, lane: Lane, caplog: pytest.LogCaptureFixture
) -> None:
    class Held:
        async def graphql(self, _query: str, _variables: dict[str, Any]) -> Any:
            raise GitHubAppError("throttled")

    kept(ops)
    answering, lane.client = lane.client, Held()
    assert lane.run() == 0
    assert said(caplog) == ["records.outside_read skipped: hold, 1 passes"]
    assert lane.next == [outside_reading.SPACING_SECONDS]
    outside_reading.LANE.app = answering
    assert lane.run() == 1


def test_the_job_does_nothing_while_the_hub_does_not_act_outside(
    ops: Ops, lane: Lane, caplog: pytest.LogCaptureFixture
) -> None:
    kept(ops)
    assert lane.run(HUB_OFF) == 0
    assert (lane.client.asked, said(caplog), lane.next) == ([], [], [])


def test_the_next_pass_begins_when_the_next_row_falls_due(
    ops: Ops, lane: Lane, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of fa04263 (KONZEPT E-105): a due row waited for the job's timer."""
    kept(ops)
    with monkeypatch.context() as full:
        full.setattr(outside_read, "PER_PASS", 0)
        assert lane.run() == 0
    assert lane.next.pop() == 0.0  # never read, and that pass had no room for it
    assert lane.run() == 1
    assert lane.next.pop() == outside_reading.INTERVAL_SECONDS  # due in a minute: the safety net comes first
    ops.hub.clock.advance(outside_read.READ_SECONDS - 15)
    assert lane.run() == 0
    assert lane.next.pop() == 15.0


def test_the_next_pass_follows_a_change_of_a_quiet_row_and_never_a_row_read_no_more(ops: Ops, lane: Lane) -> None:
    _quiet(ops)
    assert lane.run() == 0
    assert lane.next.pop() == outside_reading.INTERVAL_SECONDS
    ops.desk.execute("UPDATE hub.pull_record_pull SET updated_at = %s", ops.hub.clock() + timedelta(seconds=1))
    ops.hub.clock.advance(outside_read.READ_SECONDS - 10)
    assert lane.run() == 0
    assert lane.next.pop() == 10.0
    ops.desk.execute("UPDATE hub.pull_record_pull SET updated_at = read_at, read_due_at = 'infinity'")
    assert lane.run() == 0
    assert lane.next.pop() == outside_reading.INTERVAL_SECONDS


def test_the_job_is_woken_and_a_burst_is_one_pass() -> None:
    [job] = outside_reading.JOBS
    assert (job.name, job.wakeable, job.spacing_seconds) == (outside.READ_JOB, True, outside_reading.SPACING_SECONDS)


def woken(act: Callable[[], object]) -> int:
    """How often `act` woke the job `records.outside_read`."""
    before = wakes(outside.READ_JOB)
    act()
    return wakes(outside.READ_JOB) - before


def test_a_new_head_and_a_review_record_wake_the_read(ops: Ops) -> None:
    _task, session = ops.session()
    assert woken(partial(noted, ops, session, "github.create_pull_request", "created")) == 1
    recorded = verdict(ops, session, repo=REPO, number=NUMBER, run=1, findings=[])
    assert woken(partial(ops.register, recorded)) == 1


def test_an_accepted_ready_and_a_refused_one_the_read_decides_wake_the_read(ops: Ops) -> None:
    _reader, session = _quiet(ops)
    ops.hub.clock.advance(outside_ready.FRESH.total_seconds())
    assert woken(partial(ops.register, ops.request(session, TYPE, ready_target=target()))) == 1
    # the row is due already, so the second refusal moves nothing
    assert woken(partial(ops.register, ops.request(session, TYPE, ready_target=target()))) == 0
    read(ops)
    assert woken(partial(ops.register, ops.request(session, TYPE, ready_target=target()))) == 1


def test_a_refusal_no_read_changes_wakes_nothing(ops: Ops) -> None:
    _reader, session = _quiet(ops, review2=False)
    assert woken(partial(ops.register, ops.request(session, TYPE, ready_target=target()))) == 0


def test_each_outcome_of_the_writer_wakes_the_read(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    accepted(ops)
    with monkeypatch.context() as unbuilt:
        unbuilt.setattr(github_access, "process_scope", lambda: None)
        assert woken(partial(carried, ops, Lifecycle())) == 0  # deferred: the row did not change
    ops.hub.clock.advance(outside_read.READ_SECONDS + 1)
    assert woken(partial(carried, ops, Headless())) == 1  # the comparison waits for the read
    assert _pass(ops, Reader(_answer(head=HEAD, draft=False))) == 1
    assert woken(partial(carried, ops, Lifecycle())) == 1  # the comparison's outcome
    assert woken(partial(carried, ops, Lifecycle())) == 0
    ops.desk.execute("UPDATE hub.pull_record_pull SET ready_outcome = 'claimed'")
    stuck = outside_write.STUCK.total_seconds() + 1
    assert woken(partial(carried, ops, Lifecycle(), seconds=stuck)) == 1  # a claim a stopped hub left


def test_a_check_github_named_wakes_the_read(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    kept(ops)
    read(ops, {**CLEAN, "checks": "none"})
    [(row,)] = ops.desk.rows("SELECT id FROM hub.pull_record_pull")
    monkeypatch.setattr(outside_checks, "TOLD", outside_checks.Told())
    outside_checks.TOLD.add([(row, HEAD)])
    assert woken(partial(outside_merge.appeared, context(ops, ON))) == 1
    outside_checks.TOLD.add([(row, HEAD)])
    assert woken(partial(outside_merge.appeared, context(ops, ON))) == 0  # known already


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
