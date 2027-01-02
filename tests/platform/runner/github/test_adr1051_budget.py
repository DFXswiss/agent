"""U-RUN-github ADR-1051: GitHub's quota never makes a step a person waits for wait.

On 2026-12-12 the `core` budget of the DFX App installation (6 750 per hour) reached GitHub's own 0 at 14:42 UTC, 35
minutes into its hour. Three central executors each scheduled against their own figures; a Review 1 comment (a write)
waited 171.7 s, because the client held writes at a closed rate gate and the comment's guard reads were in the read
lane. Each test here is red on the old state: a write waited at the gate, a write type's reads were reads, the floors
were 30 % and 5 % of one daemon's figures, the fair share counted one daemon's sessions, and nothing told the hub or
the operator.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Callable, Coroutine
from typing import Any

import pytest

from agent_runner.github import quota
from agent_runner.github.client import RATE_WAIT_MAX_S, GitHubError, RateGate

from .conftest import REPO, GitHub
from .test_client import make

LIMIT = 6750


def run(body: Callable[[], Coroutine[Any, Any, None]]) -> None:
    asyncio.run(body())


def shared(
    remaining: int,
    *,
    reset: float = 3600.0,
    until: float = 500.0,
    floors: dict[str, int] | None = None,
    following: dict[str, int] | None = None,
    sessions: int = 0,
) -> quota.Shared:
    return quota.Shared(
        limit=LIMIT,
        remaining=remaining,
        reset=reset,
        sessions=sessions,
        floors=floors if floors is not None else {"read": 1000, "background": 3000},
        low=False,
        until=until,
        following=following if following is not None else {"read": 2000, "background": 4000},
    )


def local(remaining: int, *, reset: float = 3600.0) -> quota.Budget:
    return quota.Budget(limit=LIMIT, remaining=remaining, reset=reset)


def floors_of(budget: quota.Budget, now: float) -> dict[str, float]:
    """The floors the scheduler goes by (`Budget.basis`, the one place that decides them)."""
    found = budget.basis(now)
    assert found is not None
    return found.floors


# -- lanes -----------------------------------------------------------------------------------------------------------


def test_every_request_of_a_type_that_writes_is_in_the_write_lane() -> None:
    """The comment's guard reads and a push's pre-check reads held the write a person waited for."""
    for kind in sorted(quota.WRITE_KINDS):
        assert quota.lane_of("GET", kind) == "write", kind
    assert quota.lane_of("GET", "github.get_pull_request") == "read"
    assert quota.lane_of("GET", "github.checkout") == "read"
    assert quota.lane_of("GET", "keeper") == "background"
    assert {
        "github.ci_dispatch",
        "github.ci_ready",
        "github.comment",
        "github.commit",
        "github.create_branch",
        "github.create_issue",
        "github.create_pull_request",
        "github.merge",
        "github.merge_base",
        "github.push",
        "github.rebase",
        "github.rerun",
        "github.update_issue",
        "github.update_pull_request",
        "github.workflow_dispatch",
    } == quota.WRITE_KINDS


# -- the view the scheduler goes by ----------------------------------------------------------------------------------


def test_without_the_hub_the_daemon_goes_by_its_own_word() -> None:
    now = 100.0
    assert quota.Budget().current(now) is None
    assert local(4000).current(now) == (LIMIT, 4000, 3600.0)
    assert local(4000, reset=now).current(now) is None  # the window has ended: full again
    nameless = quota.Budget(limit=LIMIT, remaining=10)
    assert nameless.current(now) == (LIMIT, 10, None)
    assert quota.Budget(limit=0, remaining=0, reset=3600.0).current(now) is None
    assert quota.Budget(limit=1, remaining=0, reset=3600.0).current(now) == (1, 0, 3600.0)  # the smallest budget


def test_the_lower_remaining_and_the_earlier_reset_win() -> None:
    now = 100.0
    budget = local(4000)
    budget.shared = shared(2500, reset=3500.0)
    assert budget.current(now) == (LIMIT, 2500, 3500.0)
    budget.shared = shared(5000)
    assert budget.current(now) == (LIMIT, 4000, 3600.0)  # this daemon's own word is lower
    nameless = quota.Budget(limit=LIMIT, remaining=6000)
    nameless.shared = shared(3000, reset=3000.0)
    assert nameless.current(now) == (LIMIT, 3000, 3000.0)  # GitHub named no reset to this daemon


def test_the_hub_view_alone_names_a_budget_this_daemon_never_asked() -> None:
    budget = quota.Budget()
    budget.shared = shared(1200)
    assert budget.current(100.0) == (LIMIT, 1200, 3600.0)
    assert budget.share(100.0) == pytest.approx(1200 / LIMIT)


def test_what_this_daemon_spent_since_the_view_is_taken_from_it() -> None:
    budget = quota.Budget()
    budget.shared = shared(1200)
    budget.spend("github.get_checks", "s", "read")
    budget.spend("keeper", "s", "background")
    assert budget.current(100.0) == (LIMIT, 1198, 3600.0)
    assert budget.shared.spent == 2
    gone = quota.Budget()
    gone.shared = shared(1)
    gone.spend("github.get_checks", None)
    gone.spend("github.get_checks", None)
    assert gone.current(100.0) == (LIMIT, 0, 3600.0)  # never below 0


def test_a_view_that_ran_out_or_whose_window_ended_is_not_used() -> None:
    budget = local(4000)
    budget.shared = shared(100, until=99.0)
    assert budget.current(100.0) == (LIMIT, 4000, 3600.0)
    assert budget.view(100.0) is None
    budget.shared = shared(100, reset=100.0)
    assert budget.view(100.0) is None
    budget.shared = shared(100, until=100.0)
    assert budget.view(100.0) is None
    budget.shared = shared(100, until=100.5, reset=100.5)
    assert budget.view(100.0) is not None
    budget.shared = quota.Shared(LIMIT, 100, 3600.0, 0, {}, False, 500.0)
    budget.shared.limit = 0
    assert budget.current(100.0) == (LIMIT, 4000, 3600.0)  # a view without a limit names nothing
    smallest = quota.Budget()
    smallest.shared = quota.Shared(1, 0, 3600.0, 0, {}, False, 500.0)
    assert smallest.current(100.0) == (1, 0, 3600.0)


# -- floors ----------------------------------------------------------------------------------------------------------


def test_the_floors_are_the_hub_s_while_its_view_holds() -> None:
    budget = local(4000)
    assert floors_of(budget, 100.0) == {"read": LIMIT * 0.15, "background": LIMIT * 0.4}
    budget.shared = shared(4000, floors={"read": 1234, "background": 4321})
    assert floors_of(budget, 100.0) == {"read": 1234.0, "background": 4321.0}
    budget.shared = shared(4000, floors={})
    assert floors_of(budget, 100.0) == {"read": 0.0, "background": 0.0}


def test_after_the_reset_the_floors_of_the_following_window_hold_until_the_next_view() -> None:
    """The operations held to the reset go on all at once; they must not use the new window's write reserve. The word
    is the new window's (reset 7 200), heard after the view of the window that ended."""
    budget = local(4000, reset=7200.0)
    budget.shared = shared(100, reset=3600.0, until=3650.0, following={"read": 2500, "background": 5000})
    assert floors_of(budget, 3600.0) == {"read": 2500.0, "background": 5000.0}
    assert floors_of(budget, 3649.0) == {"read": 2500.0, "background": 5000.0}
    assert floors_of(budget, 3650.0) == {"read": LIMIT * 0.15, "background": LIMIT * 0.4}
    budget.shared = shared(100, reset=3600.0, until=3650.0, following={})
    assert floors_of(budget, 3610.0) == {"read": LIMIT * 0.15, "background": LIMIT * 0.4}


def test_a_write_waits_below_the_hub_s_floor_of_the_writes_but_not_halfway_through_its_step() -> None:
    """ADR-1051 addendum of 2027-01-02: what is left below the floor is the hub's, for the requests a merge or a Ready
    waits for. Red on the old state: a session's write went on down to GitHub's 0."""
    now, named = 100.0, {"read": 1000, "background": 3000, "write": 300}
    budget = quota.Budget()
    budget.shared = shared(300, floors=named)
    assert budget.hold("write", "s", now) is None  # at the floor
    budget.shared = shared(299, floors=named)
    assert budget.hold("write", "s", now) == 400.0  # until the hub's view runs out (`Budget.recheck`)
    assert any("kind=write remaining=299 floor=300" in facts for facts in budget.held_facts())
    budget.blocked_until = now + 30.0
    assert budget.hold("write", "s", now) == 400.0  # also at a closed gate, which a write would pass
    token = quota.NOTE.set(quota.Note())
    try:
        quota.wrote()
        assert budget.hold("write", "s", now) == 400.0  # the step's first write was not admitted yet
        quota.sent()
        assert budget.hold("write", "s", now) is None  # a step that sent a write finishes
    finally:
        quota.NOTE.reset(token)
    quota.sent()  # without a note nothing happens


def test_a_write_below_the_floor_is_refused_before_it_is_sent(github: GitHub) -> None:
    async def body() -> None:
        gate, now = RateGate(), github.clock()
        floors = {"read": 1000, "background": 3000, "write": 300}
        gate.budget("core").shared = shared(299, reset=now + 600, until=now + 60, floors=floors)
        client, sleeps = make(github, gate=gate)
        note = quota.Note()
        token = quota.NOTE.set(note)
        try:
            async with client:
                with pytest.raises(GitHubError) as refused:
                    await client.request("POST", f"/repos/{REPO}/issues/1/comments", body={"body": "Fine."})
                assert (refused.value.kind, note.wrote, note.sent) == ("rate_limited", True, False)
                assert github.journal() == []
                gate.budget("core").shared = shared(300, reset=now + 600, until=now + 60, floors=floors)
                answer = await client.request("POST", f"/repos/{REPO}/issues/1/comments", body={"body": "Fine."})
                assert (answer.status, note.sent) == (201, True)
                gate.budget("core").shared = shared(1, reset=now + 600, until=now + 60, floors=floors)
                read = await client.request("GET", f"/repos/{REPO}")  # the step's further read finishes it
        finally:
            quota.NOTE.reset(token)
        assert read.status == 200
        assert sleeps.calls == []
        assert gate.budget("core").held == {"write": 1}

    run(body)


def test_without_a_floor_of_the_writes_they_never_wait_reads_and_background_wait_below_their_floors() -> None:
    now = 100.0
    budget = local(5000)
    budget.shared = shared(5000, floors={"read": 1000, "background": 3000})
    assert budget.hold("write", "s", now) is None
    budget.shared = shared(1, floors={"read": 1000, "background": 3000})
    assert budget.hold("write", "s", now) is None
    budget.shared = shared(3000, floors={"read": 1000, "background": 3000})
    assert budget.hold("background", None, now) is None
    budget.shared = shared(2999, floors={"read": 1000, "background": 3000})
    assert budget.hold("background", None, now) == 400.0  # until the hub's view runs out (`Budget.recheck`)
    assert budget.hold("read", "s", now) is None
    budget.shared = shared(1000, floors={"read": 1000, "background": 3000})
    assert budget.hold("read", "s", now) is None
    budget.shared = shared(999, floors={"read": 1000, "background": 3000})
    assert budget.hold("read", "s", now) == 400.0
    assert budget.low(now)


# -- a finished pull request's Ready and merge with a third of the budget left (incident of 2026-12-22) ---------------


def test_a_finished_pull_request_s_ready_and_dispatch_go_while_reads_are_held() -> None:
    """On 2026-12-22 agent#2034 was finished at 13:24:25 UTC and still a draft at 13:28:31: the DFX App installation had
    2 704 of 7 850 left with half its window to the reset, and the hub's read floor (785 + 3 000 for the writes'
    whole projected demand) held every read - also the device's reads before the hub's Ready order, which ran as
    `other` in the read lane, so the order of the head was lost. The floor stays (the replay of ADR-1051 section 4
    shows writes meeting GitHub's 0 under any floor that lets the reads use the writes' reserve); the hub's Ready and
    dispatch orders are writes now, which never wait. Red on the old state: their requests were reads and were held."""
    from agent_hub.github_budgets import view  # noqa: PLC0415 - the hub's floors the daemon is answered with

    limit, now, reset = 7850, 1800.0, 3600.0
    floors = view.floors(limit, reset, {"write": 6000.0, "read": 2500.0}, now)
    budget = quota.Budget(limit=limit, remaining=2704, reset=reset)
    budget.shared = quota.Shared(
        limit=limit, remaining=2704, reset=reset, sessions=40, floors=floors, low=False, until=now + 60.0
    )
    assert budget.hold(quota.lane_of("GET", "other"), "s0", now) is not None  # the incident: a read is held
    for kind in ("github.ci_ready", "github.ci_dispatch", "github.merge", "github.update_pull_request"):
        assert quota.lane_of("GET", kind) == "write", kind
        assert budget.hold(quota.lane_of("GET", kind), "s0", now) is None, kind


# -- a hold below a floor of the hub ends with the view that named the floor (incident of 2026-12-21) -----------------


def test_a_read_below_the_hub_s_floor_is_asked_again_with_the_next_view_not_at_the_reset() -> None:
    """On 2026-12-21 a Review 1 subagent's checkout waited from 12:42 to 12:56:49 UTC, the reset of the DFX App
    installation, on one view of the hub's floors, which are decided anew every ten seconds and fall with the time left
    in the window. Red on the old state: the hold was the reset, 840 s away."""
    now = 2760.0  # 12:42 in a window that ends at 12:56 (3600)
    budget = local(1000, reset=3600.0)
    budget.shared = shared(1000, reset=3600.0, until=now + 60.0, floors={"read": 1100, "background": 3000})
    wait = budget.hold("read", "s", now)
    assert wait == 60.0  # not 840: the next view decides
    later = now + wait
    budget.shared = shared(990, reset=3600.0, until=later + 60.0, floors={"read": 950, "background": 3000})
    assert budget.hold("read", "s", later) is None  # the floor fell below the remaining: the read goes


def test_without_a_view_of_the_hub_a_floor_is_checked_again_within_a_view_s_life() -> None:
    """Review 2 of #1906, defect 1: the daemon's own floors held a read to the reset, although the next report may
    bring a view with lower floors within seconds (600 of 5 000 left held 2 600 s; a view 10 s later admitted it). Red
    on the state before (840 s)."""
    now = 2760.0
    assert local(1000, reset=3600.0).hold("read", "s", now) == quota.OWN_FLOOR_RECHECK_S
    stale = local(1000, reset=3600.0)
    stale.shared = shared(1000, reset=3600.0, until=now, floors={"read": 1100, "background": 3000})
    assert stale.hold("read", "s", now) == quota.OWN_FLOOR_RECHECK_S  # a view that ran out names no floor
    later = now + 10.0  # the next report brings a view whose floor lies below the remaining: the read goes
    stale.shared = shared(1000, reset=3600.0, until=later + 60.0, floors={"read": 300, "background": 3000})
    assert stale.hold("read", "s", later) is None
    near = local(1000, reset=now + 5.0)
    assert near.hold("read", "s", now) == 5.0  # never past the reset


def test_a_view_about_to_run_out_ends_the_hold_with_it_and_never_waits_past_the_reset() -> None:
    """The pipeline adds its own margin before it checks again, so a short hold makes no busy loop."""
    now = 3590.0
    budget = local(100, reset=3600.0)
    budget.shared = shared(100, reset=3600.0, until=now + 1.0, floors={"read": 500, "background": 3000})
    assert budget.hold("read", "s", now) == 1.0
    budget.shared = shared(100, reset=3600.0, until=now + 60.0, floors={"read": 500, "background": 3000})
    assert budget.hold("read", "s", now) == 10.0  # the reset is nearer than the view's end
    assert budget.recheck(3.0, now) == 3.0  # never longer than the wait it caps


def test_after_the_hub_s_window_ended_without_following_floors_the_own_floor_is_checked_again() -> None:
    """The floors are then the daemon's own (`Budget.basis`): their hold lasts at most `OWN_FLOOR_RECHECK_S`."""
    now = 3610.0
    budget = local(1000, reset=7200.0)
    budget.shared = shared(1000, reset=3600.0, until=now + 40.0, following={})
    assert floors_of(budget, now) == {"read": LIMIT * 0.15, "background": LIMIT * 0.4}
    assert budget.hold("read", "s", now) == quota.OWN_FLOOR_RECHECK_S
    budget.shared = shared(1000, reset=3600.0, until=now + 40.0, following={"read": 2000, "background": 4000})
    assert budget.hold("read", "s", now) == 40.0  # the hub's floors of the following window: the next view decides


def test_without_the_hub_reads_keep_the_write_reserve_of_15_percent_background_40() -> None:
    now = 100.0
    assert local(1013).hold("read", "s", now) is None
    assert local(1012).hold("read", "s", now) == quota.OWN_FLOOR_RECHECK_S  # 15 % of 6 750 is 1 012.5
    assert local(2700).hold("background", None, now) is None
    assert local(2699).hold("background", None, now) == quota.OWN_FLOOR_RECHECK_S
    assert not local(2700).low(now)
    assert local(2699).low(now)
    blocked = local(5000)
    blocked.blocked_until = now + 1
    assert blocked.low(now)
    assert blocked.hold("read", "s", now) is None  # a used-up budget is the rate gate's
    assert not quota.Budget().low(now)


def test_the_window_left_is_the_view_s_and_a_gate_open_since_now_is_not_low() -> None:
    now = 100.0
    assert quota.Budget().left(now) == 1.0  # nothing named: the whole window
    nameless = quota.Budget(limit=LIMIT, remaining=6000)  # GitHub named no reset to this daemon
    nameless.shared = shared(6000, reset=1900.0)
    assert nameless.left(now) == pytest.approx((1900.0 - now) / quota.WINDOW_S)
    reopened = local(5000)
    reopened.blocked_until = now
    assert not reopened.low(now)


def test_the_fair_share_counts_the_sessions_of_every_daemon() -> None:
    now = 2000.0  # 44 % of the window left
    budget = local(2000)  # 30 % of the budget left: behind the window, below half
    budget.spent[3600.0] = {"busy": 1500, "quiet": 10}
    budget.shared = shared(2000, sessions=2, until=3000.0, floors={"read": 500, "background": 3000})
    assert budget.fair(now) == LIMIT * 0.85 / 2
    assert budget.hold("read", "busy", now) is None  # 1 500 is less than its even part of two sessions
    budget.shared = shared(2000, sessions=4, until=3000.0, floors={"read": 500, "background": 3000})
    assert budget.fair(now) == LIMIT * 0.85 / 4
    wait = budget.hold("read", "busy", now)
    assert wait == pytest.approx((1600 / 3600 - 2000 / LIMIT) * 3600)
    assert budget.hold("read", "quiet", now) is None
    # a view that runs out in a minute ends only a floor's hold (`Budget.recheck`), never the fair share's pace wait
    budget.shared = shared(2000, sessions=4, until=now + 60.0, floors={"read": 500, "background": 3000})
    assert budget.hold("read", "busy", now) == pytest.approx((1600 / 3600 - 2000 / LIMIT) * 3600)
    assert budget.fair() == LIMIT * 0.85 / 2  # without a time, only this daemon's sessions
    alone = quota.Budget()
    alone.shared = shared(2000, sessions=3, until=3000.0)
    assert alone.fair(now) == LIMIT * 0.85 / 3  # the hub's limit while GitHub named none to this daemon


def test_a_session_s_writes_never_use_up_the_fair_share_that_holds_its_reads() -> None:
    """Incident of 2026-12-22: a session that commits, pushes and comments a lot had its reads held by the fair
    share, although `fair` splits only the limit without the write reserve between the sessions' reads."""
    now = 2000.0  # 44 % of the window left
    budget = local(2000)  # 30 % of the budget left: behind the window, below half, so the fair share applies
    even = int(LIMIT * 0.85 / 4)  # the even part of four sessions
    for _ in range(even + 100):  # more writes than its whole even part of the reads
        budget.spend("github.commit", "writer", "write")
    # the hub's next view: its remaining already holds those writes
    budget.shared = shared(2000, sessions=4, until=3000.0, floors={"read": 500, "background": 3000})
    assert budget.fair(now) == LIMIT * 0.85 / 4
    for _ in range(10):
        budget.spend("github.get_checks", "writer", "read")
    assert budget.hold("read", "writer", now) is None  # before: held behind its own writes
    assert budget.hold("write", "writer", now) is None
    assert budget.spent == {3600.0: {"writer": 10}}


def test_a_limit_raised_within_a_window_is_paired_with_its_own_remaining_by_the_daemon_too() -> None:
    """Review 1 of #2099: the daemon took its own limit next to the lower remaining of its word and the hub's view, so
    its last word before a raise (5 000 with 200 left) lent its remaining to the view's 7 850 with 3 040 left, and a
    read waited 60 s again and again - a held read gets no answer that would renew the word. Red on the state before."""
    now = 100.0
    budget = quota.Budget(limit=5000, remaining=200, reset=3600.0)  # 4 800 used of the old limit
    budget.shared = dataclasses.replace(shared(3040), limit=7850)  # 4 810 used of the new one
    assert budget.current(now) == (7850, 3040, 3600.0)
    assert budget.hold("read", "s", now) is None
    assert budget.fair(now) == pytest.approx(7850 * 0.85)  # the limit `current` goes by
    # the other way: the daemon's own newer word wins over a view still at the old limit
    fresh = quota.Budget(limit=7850, remaining=3040, reset=3600.0)
    fresh.shared = dataclasses.replace(shared(200), limit=5000)
    assert fresh.current(now) == (7850, 3040, 3600.0)
    assert fresh.hold("read", "s", now) is None
    # equally used (a 304 counts nothing): the higher limit is the word after the raise, both ways
    tie = quota.Budget(limit=5000, remaining=200, reset=3600.0)
    tie.shared = dataclasses.replace(shared(3050), limit=7850)
    assert tie.current(now) == (7850, 3050, 3600.0)
    tied = quota.Budget(limit=7850, remaining=3050, reset=3600.0)
    tied.shared = dataclasses.replace(shared(200), limit=5000)
    assert tied.current(now) == (7850, 3050, 3600.0)
    # while the limits agree, the lower remaining wins as before
    agree = local(4000)
    agree.shared = shared(3000)
    assert agree.current(now) == (LIMIT, 3000, 3600.0)


def test_a_word_of_the_view_s_window_with_a_higher_limit_meets_the_view_s_floors_scaled_to_it() -> None:
    """Review 2 of #2416 at ee6cea21, finding 1: a counted write answered a raised limit in the view's own window, the
    word won as the higher limit at equal use, and the view's read floor of the old limit admitted a read below the
    write reserve of the new one. Red on that state: the read at 2 282 went against the floor of 2 280."""
    now = 1800.0
    budget = quota.Budget(limit=7800, remaining=2233, reset=3600.0, seen=now)
    viewed = shared(2233, until=now + 60, floors={"read": 2280, "background": 5000})
    budget.shared = dataclasses.replace(viewed, limit=7800)
    budget.limit, budget.remaining = 7850, 2282  # GitHub's answer to the write, noted before it is counted
    budget.spend("github.comment", "s", "write")  # taken from the view of the same window: 5 568 used on both
    assert budget.current(now) == (7850, 2282, 3600.0)
    assert floors_of(budget, now)["read"] == 2295  # 2 280 x 7 850 / 7 800, rounded up
    assert budget.hold("read", None, now) == pytest.approx(60.0)  # until the view runs out
    assert budget.hold("write", None, now) is None


def test_holds_and_counts_are_kept_for_the_next_report() -> None:
    budget = local(4000)
    budget.spend("github.get_checks", "s", "read")
    budget.spend("github.comment", "s", "write")
    budget.spend("keeper", "s", "background")
    budget.spend("other", None)
    budget.waited("read", 30.0)
    budget.waited("read", 10.0)
    budget.waited("write", 5.0)
    assert budget.drained() == (
        {"read": 2, "write": 1, "background": 1},
        {"read": 2, "write": 1},
        {"read": 30.0, "write": 5.0},
    )
    assert budget.drained() == ({}, {}, {})
    assert budget.spent == {3600.0: {"s": 1}}  # the read alone: a write is no part of the fair share
    budget.waited("read", 0.4)  # a hold shorter than a second is kept as it was
    assert budget.drained()[2] == {"read": 0.4}


def test_a_gate_open_since_now_leaves_the_floors_and_an_even_part_spent_exactly_goes_on() -> None:
    now = 100.0
    reopened = local(100)  # below the read floor
    reopened.blocked_until = now
    assert reopened.hold("read", "s", now) == quota.OWN_FLOOR_RECHECK_S  # the own floor, checked again
    even = quota.Budget(limit=1000, remaining=300, reset=3600.0)  # behind its window, below half
    even.spent[3600.0] = {"a": 425, "b": 1}  # 850 for two sessions: 425 each
    assert even.fair(now) == 425.0
    assert even.hold("read", "a", now) is None
    even.spent[3600.0]["a"] = 426
    assert even.hold("read", "a", now) is not None
    crowded = quota.Budget(limit=1000, remaining=300, reset=3600.0)
    crowded.shared = quota.Shared(1000, 300, 3600.0, 1000, {"read": 150, "background": 400}, False, 500.0)
    assert crowded.fair(now) < 1  # a thousand sessions: less than a request each
    assert crowded.hold("read", "new", now) is None  # a session that spent nothing is never over its part


def test_the_fair_share_holds_only_below_the_hub_s_floor_of_it() -> None:
    """ADR-1051 addendum of 2026-12-23: in the hour from 11:00 UTC the DFX App installation (`core`, 7 850) had at most
    4 495 used, yet the fair share held 365 reads, up to 565 s - the budget was `behind` its window, judged on every
    lane, while the reads' own demand until the reset was covered. Red on the old state: a session over its even part
    was held although the remaining was above the hub's floor of the fair share."""
    now = 2000.0  # 44 % of the window left
    budget = local(2000)  # 30 % of the budget left: behind the window, below half
    budget.spent[3600.0] = {"busy": 1500, "quiet": 10}
    paced = (1600 / 3600 - 2000 / LIMIT) * 3600
    lanes = {"read": 500, "background": 3000}
    # above the hub's floor of the fair share: nobody waits for another session
    budget.shared = shared(2000, sessions=4, until=3000.0, floors={**lanes, "fair": 2000})
    assert budget.fair(now) == LIMIT * 0.85 / 4
    assert budget.hold("read", "busy", now) is None
    # below it: the fair share as before, its wait bounded by the pace and by the view that named the floor
    budget.shared = shared(2000, sessions=4, until=3000.0, floors={**lanes, "fair": 2001})
    assert budget.hold("read", "busy", now) == pytest.approx(paced)
    assert budget.hold("read", "quiet", now) is None  # a session within its even part never waits
    budget.shared = shared(2000, sessions=4, until=now + 60.0, floors={**lanes, "fair": 2001})
    assert budget.hold("read", "busy", now) == 60.0  # the floor falls with the time left: the next view decides
    # an older hub names no floor of the fair share: exactly the hold of before (`test_the_fair_share_counts_...`)
    budget.shared = shared(2000, sessions=4, until=now + 60.0, floors=lanes)
    assert budget.hold("read", "busy", now) == pytest.approx(paced)
    # without a view at all: the daemon's own floors and the fair share of before
    alone = local(2000)
    alone.spent[3600.0] = {"busy": 3000, "quiet": 10}
    assert floors_of(alone, now) == {"read": LIMIT * 0.15, "background": LIMIT * 0.4}
    assert alone.hold("read", "busy", now) == pytest.approx(paced)
    # not behind, or at least half left: no hold whatever the floor says
    ahead = local(2000)
    ahead.spent[3600.0] = {"busy": 1500}
    ahead.shared = shared(2000, sessions=4, until=3500.0, floors={**lanes, "fair": 6000})
    assert ahead.hold("read", "busy", 3000.0) is None  # 17 % of the window left, 30 % of the budget: on pace


def test_the_floor_of_the_fair_share_leaves_writes_and_background_as_they_were() -> None:
    """A write never waits; background work waits below its own floor, whatever the hub's `fair` says; the read
    floor (the write reserve) holds every read below it, also above `fair`'s condition."""
    now = 2000.0
    for fair in (None, 0, 2001, 6000):
        floors = {"read": 500, "background": 3000} | ({} if fair is None else {"fair": fair})
        budget = local(2000)
        budget.spent[3600.0] = {"busy": 1500}
        budget.shared = shared(2000, sessions=4, until=3000.0, floors=floors)
        assert budget.hold("write", "busy", now) is None
        assert budget.hold("background", None, now) == 1000.0  # below its floor: until the view runs out
        starved = local(400)
        starved.shared = shared(400, sessions=4, until=3000.0, floors=floors)
        assert starved.hold("read", "quiet", now) == 1000.0  # below the read floor: held, the write reserve stays
        assert starved.hold("write", "quiet", now) is None
    following = local(4000, reset=7200.0)  # after the reset: the following window's `fair`
    following.shared = shared(
        100, reset=3600.0, until=3650.0, following={"read": 2000, "fair": 3000, "background": 4000}
    )
    assert floors_of(following, 3610.0) == {"read": 2000.0, "fair": 3000.0, "background": 4000.0}


def test_a_single_session_s_even_part_is_the_limit_without_the_write_reserve() -> None:
    alone = local(4000)
    alone.spend("github.get_checks", "s", "read")
    assert alone.fair() == LIMIT * 0.85
    assert quota.Budget().fair() == 0.0  # nothing named: no part


# -- the client ------------------------------------------------------------------------------------------------------


def test_a_write_is_sent_once_while_the_gate_is_closed(github: GitHub) -> None:
    """171.7 s of a Review 1 comment on 2026-12-12: the gate was this daemon's word, not GitHub's."""

    async def body() -> None:
        gate = RateGate()
        gate.blocked_until = github.clock() + 165
        client, sleeps = make(github, gate=gate)
        token = quota.CALLER.set(("github.comment", "s"))
        try:
            async with client:
                answer = await client.request("POST", f"/repos/{REPO}/issues/1/comments", body={"body": "Fine."})
                read = await client.request("GET", f"/repos/{REPO}")  # the comment type's read: the write lane
        finally:
            quota.CALLER.reset(token)
        assert (answer.status, read.status) == (201, 200)
        assert sleeps.calls == []
        assert gate.budget("core").counted == {"write": 2}

    run(body)


def test_a_streamed_download_counts_in_the_window_its_own_answer_names(github: GitHub) -> None:
    """Review 2 of #2416 at 77dcb471, finding 2: the streaming paths counted a request before they noted its answer, so
    it went to the window of the answer before. Red on that state: the read counted in the earlier window."""

    async def body() -> None:
        gate = RateGate()
        earlier = github.clock() + 600.0  # the window of the last word before the download
        # nothing used in it: the double's answer shows more used, so its window binds and is the one kept (#2538)
        gate.budgets["core"] = quota.Budget(limit=LIMIT, remaining=LIMIT, reset=earlier)
        client, _ = make(github, gate=gate)
        token = quota.CALLER.set(("github.get_checks", "s"))
        try:
            async with client:
                with pytest.raises(GitHubError):  # this double's redirect is no allowed host: counted all the same
                    await client.download(f"/repos/{REPO}/tarball/main", lambda _chunk: None, max_bytes=1 << 20)
        finally:
            quota.CALLER.reset(token)
        budget = gate.budget("core")
        assert budget.reset != earlier  # the double names its own window
        assert budget.spent == {budget.reset: {"s": 1}}

    run(body)


def test_a_read_at_a_closed_gate_is_held_and_counted(github: GitHub) -> None:
    async def body() -> None:
        gate = RateGate()
        gate.blocked_until = github.clock() + 165
        client, _ = make(github, gate=gate)
        token = quota.CALLER.set(("github.get_pull_request", "s"))
        try:
            async with client:
                with pytest.raises(GitHubError) as held:
                    await client.request("GET", f"/repos/{REPO}")
        finally:
            quota.CALLER.reset(token)
        assert held.value.kind == "rate_limited"
        assert gate.budget("core").held == {"read": 1}
        assert gate.budget("core").longest["read"] == pytest.approx(165, abs=1)
        assert github.journal() == []

    run(body)


def test_a_read_waits_out_a_gate_closed_for_at_most_the_longest_wait(github: GitHub) -> None:
    async def body() -> None:
        gate = RateGate()
        gate.blocked_until = github.clock() + RATE_WAIT_MAX_S
        client, sleeps = make(github, gate=gate)
        token = quota.CALLER.set(("github.get_pull_request", "s"))
        try:
            async with client:
                answer = await client.request("GET", f"/repos/{REPO}")
        finally:
            quota.CALLER.reset(token)
        assert answer.status == 200
        assert sleeps.calls == [pytest.approx(RATE_WAIT_MAX_S)]
        assert gate.budget("core").held == {}

    run(body)


@pytest.mark.parametrize(("closed", "slept"), [(0.0, []), (0.5, [0.5])])
def test_a_gate_that_opens_this_moment_holds_nothing_one_closed_for_a_moment_is_waited_out(
    github: GitHub, closed: float, slept: list[float]
) -> None:
    async def body() -> None:
        gate = RateGate()
        gate.blocked_until = github.clock() + closed
        client, sleeps = make(github, gate=gate)
        token = quota.CALLER.set(("github.get_pull_request", "s"))
        try:
            async with client:
                answer = await client.request("GET", f"/repos/{REPO}")
        finally:
            quota.CALLER.reset(token)
        assert answer.status == 200
        assert sleeps.calls == [pytest.approx(seconds) for seconds in slept]

    run(body)


def test_a_scheduler_hold_and_github_s_own_refusal_are_counted_per_lane(github: GitHub) -> None:
    async def body() -> None:
        gate = RateGate()
        gate.budgets["core"] = quota.Budget(limit=LIMIT, remaining=10, reset=github.clock() + 600)
        client, _ = make(github, gate=gate)
        token = quota.CALLER.set(("keeper", None))
        try:
            async with client:
                with pytest.raises(GitHubError):
                    await client.request("GET", f"/repos/{REPO}")
                with pytest.raises(GitHubError):
                    await client.download(f"/repos/{REPO}/tarball/main", lambda _chunk: None, max_bytes=1)
        finally:
            quota.CALLER.reset(token)
        assert gate.budget("core").held == {"background": 2}

    run(body)


def test_github_s_own_zero_holds_the_lane_that_met_it(github: GitHub) -> None:
    github.faults(
        {
            "route": "POST /repos/{owner}/{repo}/issues/{number}/comments",
            "kind": "primary_rate_limit",
            "reset_in": 600,
            "times": 1,
        }
    )
    github.faults(
        {"route": "GET /repos/{owner}/{repo}/tarball/{ref}", "kind": "primary_rate_limit", "reset_in": 600, "times": 1}
    )

    async def body() -> None:
        gate = RateGate()
        client, _ = make(github, gate=gate)
        token = quota.CALLER.set(("github.comment", "s"))
        try:
            async with client:
                with pytest.raises(GitHubError) as refused:
                    await client.request("POST", f"/repos/{REPO}/issues/1/comments", body={"body": "Fine."})
        finally:
            quota.CALLER.reset(token)
        assert refused.value.kind == "rate_limited"
        assert gate.budget("core").held == {"write": 1}
        reader = RateGate()
        again, _ = make(github, gate=reader)
        token = quota.CALLER.set(("github.checkout", "s"))
        try:
            async with again:
                with pytest.raises(GitHubError):
                    await again.download(f"/repos/{REPO}/tarball/main", lambda _chunk: None, max_bytes=1 << 20)
        finally:
            quota.CALLER.reset(token)
        assert reader.budget("core").held == {"read": 1}

    run(body)


def test_a_write_github_refused_within_a_minute_of_its_reset_is_sent_again_only_after_the_reset(github: GitHub) -> None:
    """Review 2: GitHub refuses a write with its 0 and a reset 30 s away. The gate does not hold the write lane
    (`_gate_wait`), so the client itself waits for the reset before its one repeat: the write is sent once before the
    reset, never twice at once."""
    github.faults(
        {
            "route": "POST /repos/{owner}/{repo}/issues/{number}/comments",
            "kind": "primary_rate_limit",
            "reset_in": 30,
            "times": 1,
        }
    )
    sent: list[float] = []

    async def body() -> None:
        client, sleeps = make(github, gate=RateGate())
        original = client._send

        async def send(request: Any, limit: int) -> Any:
            sent.append(github.clock())
            return await original(request, limit)

        client._send = send  # type: ignore[method-assign]
        start = github.clock()
        token = quota.CALLER.set(("github.comment", "s"))
        try:
            async with client:
                answer = await client.request("POST", f"/repos/{REPO}/issues/1/comments", body={"body": "Fine."})
        finally:
            quota.CALLER.reset(token)
        assert answer.status == 201
        assert sleeps.calls == [pytest.approx(30, abs=1)]
        assert len(sent) == 2
        assert sent[0] == start
        assert sent[1] >= start + 29  # the repeat waited for the reset
        assert client.gate.budget("core").held == {}  # it went through: nobody was held

    run(body)


def test_github_s_word_names_the_time_it_was_seen(github: GitHub) -> None:
    async def body() -> None:
        gate = RateGate()
        client, _ = make(github, gate=gate)
        async with client:
            await client.request("GET", f"/repos/{REPO}")
        assert gate.budget("core").seen == github.clock()

    run(body)
