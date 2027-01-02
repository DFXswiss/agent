"""U-HUB ADR-1051 addendum of 2026-12-24: the answer to a daemon is the view of the window its own scheduler goes by.

Recorded on 2026-12-24 (the DFX App installation, `core`, limit 7 850): from 01:03 to 01:20 UTC reads were held with
3 691 down to 2 408 left; at 01:25 three devices stood in the window to 01:58:07 (one with 7 587 left at 01:01:39),
one in the window to 01:20:04 and eight in the window to 02:20:05. The figures here are the recorded limit,
remainders and resets; the write rate (`WRITES`, about 3 000 an hour, measured on 2026-12-22) is an assumption, not
recorded for that night. The order of `seen` is set per case, as the two cases the data shows: the newest word in
another window than the daemon's own (`B` seen last) and the newest word in its own window (`older`). Which word was
the newest at each hold is not recorded. Red on the old state: the answer carried the floors of the newest word's
window, whatever window the daemon goes by. The daemon's scheduler (`agent_runner.github.quota.Budget`) is the one the
runner runs, so the hub's rule and the daemon's cannot drift apart unseen.

The two windows overlap and count the same calls (observed, not documented by GitHub); the one that binds is the one
with the most used. GitHub's answers name either window in turn, so the daemon's word is noted by the client itself
(`heard`): a word of another live window replaces the daemon's only when it shows more used. Red on the state before
that rule: every answer replaced the word, so the daemon's report named whichever window answered last.
"""

from __future__ import annotations

import math

import httpx
import pytest

from agent_hub.github_budgets import view
from agent_runner.github import budgets, quota
from agent_runner.github.client import GitHubClient, RateGate

DFX = 7850
IDENTITY, RESOURCE = "installation:189561978", "core"
NOW = 3_000_000.0
"""As 01:03:00 UTC."""
A_RESET = NOW + 1024
"""As 01:20:04, the recorded end of that window."""
B_RESET = NOW + 3307
"""As 01:58:07."""
WRITES = [view.Count(NOW - 3540, {"write": 2950})]
"""An assumed write rate of 3 000 an hour (2 950 in the 59 minutes the counts cover), measured on 2026-12-22."""


def word(device: str, remaining: int, reset: float, seen: float, *, limit: int = DFX) -> view.Word:
    return view.Word(device, NOW, limit, remaining, reset, seen)


A = word("a", 3691, A_RESET, NOW - 10)
"""A word of the window to 01:20:04 with the 3 691 left when the holds began; `seen` set for these cases."""
B = word("b", 7587, B_RESET, NOW - 1)
"""A word of the window to 01:58:07 with 7 587 left, seen last in these cases (the newest word in the other window)."""


def merged(words: list[view.Word], own: view.Word | None) -> view.View:
    found = view.merge(IDENTITY, RESOURCE, words, WRITES, sessions=0, now=NOW, own=own)
    assert found is not None
    return found


def keep(budget: quota.Budget, found: view.View, at: float = NOW) -> quota.Budget:
    """The daemon keeps the hub's answer `found` at `at` as the runner keeps it (`agent_runner.github.budgets.take`)."""
    taken = budgets.Taken(IDENTITY, RESOURCE, IDENTITY, budget, {}, {}, {})
    assert len(budgets.take([taken], {"valid_for": view.VALID_FOR_S, "budgets": [found.answer()]}, at)) == 1
    return budget


def daemon(own: view.Word, found: view.View) -> quota.Budget:
    """A daemon whose own word is `own` and which keeps the answer `found`."""
    return keep(quota.Budget(limit=own.limit, remaining=own.remaining, reset=own.reset, seen=own.seen), found)


async def _never(_seconds: float) -> None:
    raise AssertionError("noting an answer never waits")


def heard(budget: quota.Budget, remaining: int, reset: float, at: float) -> view.Word:
    """GitHub's next answer to the daemon of device `a`, noted on its budget by the client itself
    (`agent_runner.github.client.GitHubClient._note_limit`); the word GitHub gave (which the budget keeps only by the
    client's rule of two windows)."""
    client = GitHubClient(
        api_url="https://api.example",
        web_url="https://example",
        token=None,
        wall=lambda: at,
        sleep=_never,
        gate=RateGate(budgets={RESOURCE: budget}),
    )
    headers = {
        "x-ratelimit-limit": str(DFX),
        "x-ratelimit-remaining": str(remaining),
        "x-ratelimit-reset": str(int(reset)),
    }
    client._note_limit(httpx.Headers(headers), RESOURCE)
    return word("a", remaining, reset, at)


def counted(budget: quota.Budget, remaining: int, reset: float, at: float, session: str = "s") -> view.Word:
    """A counted read of `session` whose answer names `remaining` of the window to `reset`: the client notes the answer
    first and then counts the request in the window it names (`agent_runner.github.client.GitHubClient._request`)."""
    found = heard(budget, remaining, reset, at)
    budget.spend("github.get_checks", session, "read")
    return found


def reserve(reset: float) -> int:
    """The hub's read floor, the write reserve, of the window that ends at `reset` at `NOW`."""
    return view.floors(DFX, reset, view.rates(WRITES, NOW), NOW)["read"]


CASES: list[tuple[tuple[int, int, float], tuple[int, int]]] = [
    ((DFX, 3691, A_RESET), (DFX, 7587)),  # the recorded figures: its own word shows more used
    ((DFX, 7587, B_RESET), (DFX, 3691)),  # the view shows more used
    ((5000, 200, A_RESET), (DFX, 3050)),  # equally used, the view's limit higher: the view
    ((DFX, 3050, A_RESET), (5000, 200)),  # equally used, its own limit higher: its own
    ((DFX, 4000, A_RESET), (DFX, 4000)),  # the same figures
    ((DFX, 10, NOW), (DFX, 7587)),  # its own window ended now
    ((DFX, 10, NOW - 1), (DFX, 7587)),  # its own window ended before
    ((0, 0, A_RESET), (DFX, 7587)),  # no limit of its own
]
"""`(limit, remaining, reset)` of the daemon's own word and `(limit, remaining)` of the hub's view."""


@pytest.mark.parametrize(("own", "shown"), CASES)
def test_the_hub_decides_as_the_daemon_s_scheduler_which_word_it_goes_by(
    own: tuple[int, int, float], shown: tuple[int, int]
) -> None:
    limit, remaining, reset = own
    shown_limit, shown_remaining = shown
    shared = quota.Shared(
        limit=shown_limit,
        remaining=shown_remaining,
        reset=B_RESET,
        sessions=0,
        floors={"read": 0, "background": 0},
        low=False,
        until=NOW + view.VALID_FOR_S,
    )
    picked = quota.Budget(limit=limit, remaining=remaining, reset=reset, shared=shared).current(NOW)
    assert picked is not None
    mine = view.goes_by_own(view.Word("a", NOW, limit, remaining, reset), shown_limit, shown_remaining, NOW)
    expected = (limit, remaining) if mine else (shown_limit, shown_remaining)
    assert picked[:2] == expected


def test_the_daemon_of_the_older_window_gets_the_view_and_the_floors_of_its_own_window() -> None:
    newest = merged([A, B], None)
    assert (newest.reset, newest.remaining) == (B_RESET, 7587)  # every other reader: the newest word's window
    assert newest.floors["read"] > A.remaining  # the old answer: 3 691 below the other window's write reserve
    found = merged([A, B], A)
    assert (found.reset, found.remaining, found.limit) == (A_RESET, 3691, DFX)
    assert found.rates["write"] == 3000.0
    assert found.floors == view.floors(DFX, A_RESET, found.rates, NOW, background_spent=0, reserved=True)
    assert found.following == view.floors(
        DFX, A_RESET + view.HOUR_S, found.rates, A_RESET, background_spent=0, reserved=True
    )
    assert 1465 <= found.floors["read"] <= 1475  # about 1 470: the margin and the assumed writes until 01:20:04
    assert found.remaining > found.floors["read"]
    assert merged([A, B], B).reset == B_RESET  # the daemon of the newest window: as before


def test_with_the_answer_of_its_own_window_the_daemon_holds_no_read_above_that_window_s_write_reserve() -> None:
    assert daemon(A, merged([A, B], None)).hold("read", None, NOW) is not None  # the old answer held it
    answered = daemon(A, merged([A, B], A))
    assert answered.current(NOW) == (DFX, 3691, A_RESET)
    assert answered.hold("read", None, NOW) is None
    assert answered.hold("write", None, NOW) is None
    low = word("a", 1400, A_RESET, NOW - 10)  # below that window's write reserve of about 1 470
    below = daemon(low, merged([low, B], low))
    held = below.hold("read", None, NOW)
    assert held is not None
    assert 0 < held <= view.VALID_FOR_S  # checked again with the next view
    assert below.hold("write", None, NOW) is None  # a write never waits


def test_when_the_newest_word_is_in_the_earlier_window_every_daemon_goes_by_that_window() -> None:
    older = word("b", 7587, B_RESET, NOW - 81)  # the recorded 01:01:39, before the word of the window to 01:20
    newest = merged([A, older], None)
    assert newest.reset == A_RESET
    found = merged([A, older], older)  # its own word shows less used than the view: its daemon goes by the view
    assert (found.reset, found.remaining) == (A_RESET, 3691)
    assert found.floors == newest.floors
    budget = daemon(older, found)
    assert budget.current(NOW) == (DFX, 3691, A_RESET)  # the remaining and the floors of one window
    assert budget.hold("read", None, NOW) is None


def test_the_answer_of_a_window_carries_the_most_any_daemon_used_in_it() -> None:
    other = word("c", 3500, A_RESET, NOW - 20)  # another daemon of the window to 01:20 saw more used
    found = merged([A, B, other], A)
    assert (found.reset, found.remaining) == (A_RESET, 3500)
    assert daemon(A, found).current(NOW) == (DFX, 3500, A_RESET)
    alone = merged([B], A)  # the hub keeps no word of that window (the device's row holds another reporter's)
    assert (alone.reset, alone.remaining) == (A_RESET, 3691)


def test_an_ended_own_word_gives_the_newest_window_and_an_old_reading_of_an_open_window_still_counts() -> None:
    ended = word("a", 10, NOW, NOW - 10)
    assert view.window_for([B, ended], NOW, ended) == B_RESET
    assert merged([B], word("a", 0, A_RESET, NOW - 10, limit=0)).reset == B_RESET
    old = word("a", 3691, A_RESET, NOW - 3000)  # read 50 minutes ago, its window still open: its daemon goes by it
    assert view.window_for([B, old], NOW, old) == A_RESET
    assert view.window_for([], NOW, A) is None
    assert view.window_for([A, B], NOW) == view.window_of([A, B]) == B_RESET  # without a daemon's word: as before


def test_a_new_word_after_the_answer_meets_the_highest_floors_of_the_view_only_while_that_view_holds() -> None:
    moved = daemon(B, merged([A, B], A))  # answered for the window to 01:20, then GitHub names its later window
    assert moved.current(NOW + 5) == (DFX, 3691, A_RESET)  # it goes by the answer: one window
    assert moved.hold("read", None, NOW + 5) is None
    answered = merged([A, B], B)
    switched = daemon(A, answered)  # answered for the window to 01:58:07, then GitHub names the earlier one
    found = switched.basis(NOW + 5)
    assert found is not None
    assert (found.remaining, found.reset) == (3691, A_RESET)  # its own word, of its own window
    assert found.floors["read"] == answered.following["read"]  # no floor of that window yet: the highest
    held = switched.hold("read", None, NOW + 5)
    assert held is not None
    assert held <= view.VALID_FOR_S - 5  # at most until that view runs out
    assert switched.hold("read", None, NOW + view.VALID_FOR_S + 1) is None  # then by its own word and floors


def test_a_later_word_of_another_window_never_admits_a_read_below_that_window_s_write_reserve() -> None:
    """Review 2 of #2416, finding 1: answered for the window to 01:20:04 (read floor about 1 470), the daemon hears
    3 600 left in the window to 01:58:07, whose write reserve is about 3 870, before its next report. Red on the state
    before: the read went on the floor of the answered window."""
    budget = daemon(A, merged([A, B], A))
    later = heard(budget, 3600, B_RESET, NOW + 1)
    found = budget.basis(NOW + 2)
    assert found is not None
    assert (found.remaining, found.reset) == (3600, B_RESET)  # the remaining and the reset of one window
    assert found.floors["read"] >= reserve(B_RESET) > 3600  # no floor of its window yet: at least its write reserve
    held = budget.hold("read", None, NOW + 2)
    assert held is not None
    assert held <= view.VALID_FOR_S - 2  # at most until the answered view runs out
    assert budget.hold("write", None, NOW + 2) is None  # a write never waits
    keep(budget, merged([later, B], later), NOW + 10)  # the next answer: the view of the window to 01:58:07
    after = budget.basis(NOW + 11)
    assert after is not None
    assert (after.remaining, after.reset, after.floors["read"]) == (3600, B_RESET, reserve(B_RESET))
    assert budget.hold("read", None, NOW + 11) is not None  # below that window's write reserve: still held


def test_a_later_word_of_a_higher_limit_meets_the_following_floors_scaled_to_its_limit() -> None:
    """Review 1 of #2416: answered for a window of limit 5 000, whose following read floor is 3 750, the daemon hears
    3 800 left of 7 850 in the window to 01:58:07, whose write reserve is about 3 870. Red without the scaling: the
    read went at 3 800, above 3 750 and below that window's write reserve. Review 2 of #2416 at 77dcb471, finding 1:
    the same holds after the answered window's reset while its view has not run out, also for a word first heard
    after that reset; red on that state, where the floors after the reset were the unscaled 3 750."""
    low = word("a", 1500, A_RESET, NOW - 10, limit=5000)
    answered = merged([low, B], low)
    assert (answered.limit, answered.following["read"]) == (5000, 3750)
    scaled = math.ceil(answered.following["read"] * DFX / 5000)
    assert scaled >= reserve(B_RESET) > 3800  # at least the write reserve of the word's window
    for first in (NOW + 1, A_RESET - 4, A_RESET + 1):  # heard long before, just before and just after the reset
        budget = keep(quota.Budget(limit=5000, remaining=1500, reset=A_RESET, seen=NOW - 10), answered, first - 1)
        heard(budget, 3800, B_RESET, first)
        for at in (first + 1, first + 40):
            found = budget.basis(at)
            assert found is not None
            assert (found.limit, found.remaining, found.reset, found.floors["read"]) == (DFX, 3800, B_RESET, scaled)
            assert budget.hold("read", None, at) is not None, at
            assert budget.hold("write", None, at) is None, at  # a write never waits


def test_reads_counted_in_another_window_are_not_taken_from_the_answered_view() -> None:
    """Review 2 of #2416 at 77dcb471, finding 2: answered for the window to 01:20:04 with 3 601 left, the daemon
    counts two reads whose answers name 3 600 and 3 599 left in the window to 01:58:07, each more used than its word.
    Red on the state before: both were taken from the answered view, which then won with its read floor of about
    1 470. (A word of the other window that shows no more used than the daemon's is not kept at all, and its read
    counts in the window the daemon goes by: `test_an_answer_of_the_less_used_window_keeps_the_binding_word`.)"""
    own = word("a", 3601, A_RESET, NOW - 10)
    budget = daemon(own, merged([own, B], own))
    counted(budget, 3600, B_RESET, NOW + 1)  # more used than the daemon's word: the word of that window
    counted(budget, 3599, B_RESET, NOW + 2)
    assert budget.shared is not None
    assert budget.shared.spent == 0
    found = budget.basis(NOW + 3)
    assert found is not None
    assert (found.remaining, found.reset) == (3599, B_RESET)
    assert found.floors["read"] >= reserve(B_RESET) > 3599
    assert budget.hold("read", "s", NOW + 3) is not None
    assert budget.hold("write", "s", NOW + 3) is None  # a write never waits
    counted(budget, 3590, A_RESET, NOW + 4)  # back in the answered window: taken from its view
    assert budget.shared.spent == 1
    assert budget.spent == {A_RESET: {"s": 1}, B_RESET: {"s": 2}}  # each read in the window its answer named


def test_a_session_s_reads_of_another_window_never_hold_it_in_the_window_it_goes_by() -> None:
    """Review 2 of #2416 at 77dcb471, finding 3: a session read 200 times in the window to 01:20:04, and the daemon
    goes by the view of the window to 01:58:07 (3 500 left, 40 sessions, an even part of about 167). Red on the state
    before: those 200 reads held it there with every renewed view, although it read nothing in that window."""
    budget = quota.Budget(limit=DFX, remaining=3900, reset=A_RESET, seen=NOW - 30)
    for _ in range(200):
        counted(budget, 3700, A_RESET, NOW - 20)
    floors = {"read": 3000, "fair": 4000, "background": 3000}
    for at in (NOW, NOW + 10, NOW + 20):  # the hub's view, renewed with each report
        budget.shared = quota.Shared(DFX, 3500, B_RESET, 40, floors, low=False, until=at + view.VALID_FOR_S)
        found = budget.basis(at)
        assert found is not None
        assert (found.remaining, found.reset) == (3500, B_RESET)
        assert budget.hold("read", "s", at) is None, at
    for _ in range(167):  # over its even part of that window by its own reads there
        counted(budget, 3500, B_RESET, NOW + 30)
    assert budget.hold("read", "s", NOW + 31) is not None
    assert budget.spent == {A_RESET: {"s": 200}, B_RESET: {"s": 167}}
    counted(budget, 3400, B_RESET, A_RESET + 1)
    assert budget.spent == {B_RESET: {"s": 168}}  # the ended window is dropped


def test_switching_back_and_forth_keeps_the_remaining_and_the_floors_of_one_window() -> None:
    """Words of both windows alternate on one daemon, each answered by the hub in turn: at every step the floors
    belong to the window of the remaining, or are the view's highest (`following`), and a read goes only at or above
    the write reserve of the window of its remaining; a write always goes. Red on the state before at the second step:
    3 600 in the window to 01:58:07 went on the floor of the window to 01:20:04."""
    budget = daemon(A, merged([A, B], A))
    row = A  # the device's row at the hub: the word of the later reset (`store.WORD_UPSERT`)
    steps = [(3600, B_RESET, True), (3500, A_RESET, True), (3400, B_RESET, True), (3300, A_RESET, True)]
    for index, (remaining, reset, held) in enumerate(steps, start=1):
        at = NOW + 10 * index
        mine = heard(budget, remaining, reset, at)
        found = budget.basis(at + 1)
        assert found is not None
        assert (found.remaining, found.reset) == (remaining, reset), index
        shared = budget.shared
        assert shared is not None
        assert found.floors["read"] == (shared.floors if shared.reset == reset else shared.following)["read"], index
        assert found.floors["read"] >= reserve(reset), index  # never below that window's write reserve
        assert (budget.hold("read", None, at + 1) is not None) == held, index
        assert budget.hold("write", None, at + 1) is None, index
        row = mine if mine.reset >= row.reset else row
        answered = merged([row, B], mine)
        assert answered.reset == reset, index  # the next answer is the view of the window of its word
        keep(budget, answered, at + 5)
        again = budget.basis(at + 6)
        assert again is not None
        assert (again.remaining, again.reset, again.floors["read"]) == (remaining, reset, reserve(reset)), index
        assert (budget.hold("read", None, at + 6) is None) == (remaining >= reserve(reset)), index


def test_the_daemon_s_word_counts_in_its_window_while_the_device_s_row_holds_its_other_reporter_s() -> None:
    """Review 2 of #2416, finding 2: the device's row keeps the later window of its other reporter, another device
    makes the earlier window the newest, and the reporting daemon's word of that window shows the most used. Red on the
    state before: the answer carried the other device's 3 691, not the daemon's 1 400."""
    row = word("a", 7000, B_RESET, NOW - 30)  # the device's other reporter, in the later window
    other = word("c", 3691, A_RESET, NOW - 1)  # another device, the newest word, in the earlier window
    own = word("a", 1400, A_RESET, NOW - 20)  # the reporting daemon's word of the earlier window
    found = merged([row, other], own)
    assert (found.reset, found.remaining) == (A_RESET, 1400)
    assert daemon(own, found).hold("read", None, NOW) is not None  # below that window's write reserve
    assert merged([row, other], None).remaining == 3691  # every other reader: as before


def reported(budget: quota.Budget) -> view.Word:
    """The word the daemon's next report names for device `a` (`agent_runner.github.budgets.collect`)."""
    assert budget.remaining is not None
    assert budget.reset is not None
    assert budget.seen is not None
    return word("a", budget.remaining, budget.reset, budget.seen)


def test_an_answer_of_the_less_used_window_keeps_the_binding_word() -> None:
    """Two windows answer in turn (production, 2026-12-24, 09 to 10 UTC: 53 reads held on 6 of 12 devices with the
    daemon's word in the window to 09:58 and the hub's view of the window to 10:20). The daemon keeps the word of the
    binding window, so its report names that window and the hub answers that window's own floors; a read answered by
    the other window counts in it as well (both count the same calls). A word of its own window replaces it as before,
    and so does one of the other window that shows more used, or any once its window ended. Red on the state before:
    the answer of the less used window replaced the word, and the next report named that window."""
    budget = daemon(A, merged([A, B], A))  # answered for the window to 01:20:04, the one with the most used
    heard(budget, 7500, B_RESET, NOW + 1)  # an answer of the later window, less used
    assert (budget.remaining, budget.reset, budget.seen) == (3691, A_RESET, A.seen)
    answered = merged([A, B], reported(budget))
    assert answered.reset == A_RESET  # the next answer: the view and the floors of the binding window
    keep(budget, answered, NOW + 5)
    found = budget.basis(NOW + 6)
    assert found is not None
    assert (found.remaining, found.reset, found.floors["read"]) == (3691, A_RESET, reserve(A_RESET))
    assert budget.hold("read", None, NOW + 6) is None
    assert budget.hold("write", None, NOW + 6) is None  # a write never waits
    counted(budget, 7499, B_RESET, NOW + 7)  # a read the later window answered counts in the binding one
    assert budget.spent == {A_RESET: {"s": 1}}
    assert budget.shared is not None
    assert budget.shared.spent == 1
    heard(budget, 3600, A_RESET, NOW + 8)  # its own window: as before
    assert (budget.remaining, budget.reset) == (3600, A_RESET)
    heard(budget, 3500, B_RESET, NOW + 9)  # the other window shows more used: it binds now
    assert (budget.remaining, budget.reset) == (3500, B_RESET)
    heard(budget, 7800, B_RESET + view.HOUR_S, NOW + 10)  # a third window, less used, while that one is live
    assert (budget.remaining, budget.reset) == (3500, B_RESET)
    heard(budget, 7800, B_RESET + view.HOUR_S, B_RESET + 1)  # after its end: any word, as before
    assert (budget.remaining, budget.reset) == (7800, B_RESET + view.HOUR_S)
