"""U-RUN-github ADR-1051 addendum of 2026-12-24: the daemon logs which floor held a request of a budget.

On 2026-12-24 the reads of the DFX App installation's `core` budget were held from 01:03 to 01:20 UTC with 3 691 down
to 2 408 left, and nothing recorded which floor held each request. Each floor that holds a request now gives the line
`runner.github_budgets floor_held` with the remaining, the floor, the limit and the ends of the daemon's own window and
of the hub's view, at most once per budget, floor and minute. Red on the state before: no such line.
"""

from __future__ import annotations

import io
from types import SimpleNamespace

from agent_runner.github import budgets, quota
from agent_runner.github.client import RateGate

NOW = 3_000_000.0
"""The start of a minute."""
OWN_RESET, VIEW_RESET = NOW + 1024, NOW + 3307
"""As 01:20:04 and 01:58:07, the recorded ends of the two windows."""
KEY = "installation:189561978"
PREFIX = "runner.github_budgets floor_held identity=installation:189561978 resource=core"


def held_budget() -> quota.Budget:
    """The daemon's own word of the window to 01:20 (3 691 of 7 850 left) and a view of the window to 01:58:07 whose
    floors are above it: the own word shows more used, so it meets the view's floors of a window from its start
    (`following`, `quota.Budget.basis`)."""
    shared = quota.Shared(
        limit=7850,
        remaining=7587,
        reset=VIEW_RESET,
        sessions=1,
        floors={"read": 3870, "background": 4000},
        low=False,
        until=NOW + 120,
        following={"read": 3870, "background": 4000},
    )
    return quota.Budget(limit=7850, remaining=3691, reset=OWN_RESET, seen=NOW - 10, shared=shared)


def logged(budget: quota.Budget) -> list[str]:
    log = io.StringIO()
    budgets.held_lines(SimpleNamespace(log=log), {KEY: RateGate(budgets={"core": budget})})
    return log.getvalue().splitlines()


def test_a_held_read_gives_one_line_with_its_floor_and_both_windows() -> None:
    budget = held_budget()
    assert budget.hold("read", None, NOW) is not None
    facts = f"kind=read remaining=3691 floor=3870 limit=7850 own_reset={int(OWN_RESET)} view_reset={int(VIEW_RESET)}"
    assert logged(budget) == [f"{PREFIX} {facts}"]
    assert logged(budget) == []  # each hold is logged once


def test_a_second_hold_of_the_same_floor_in_the_same_minute_writes_no_line() -> None:
    budget = held_budget()
    assert budget.hold("read", None, NOW) is not None
    assert budget.hold("read", None, NOW + 20) is not None
    assert len(logged(budget)) == 1
    assert budget.hold("read", None, NOW + 40) is not None
    assert logged(budget) == []  # still the same minute
    assert budget.hold("read", None, NOW + 60) is not None
    [line] = logged(budget)
    assert line.startswith(f"{PREFIX} kind=read remaining=3691 ")


def test_each_floor_has_its_own_line_and_a_write_or_an_admitted_read_none() -> None:
    budget = held_budget()
    assert budget.hold("background", None, NOW) is not None
    assert budget.hold("read", None, NOW) is not None
    assert budget.hold("write", None, NOW) is None
    kinds = [line.removeprefix(PREFIX).split()[0] for line in logged(budget)]
    assert kinds == ["kind=background", "kind=read"]
    admitted = quota.Budget(limit=7850, remaining=7000, reset=OWN_RESET, seen=NOW - 10)
    assert admitted.hold("read", None, NOW) is None
    assert logged(admitted) == []


def test_without_a_view_the_daemon_s_own_floor_is_named_and_no_view_end() -> None:
    budget = quota.Budget(limit=7850, remaining=1000, reset=OWN_RESET, seen=NOW - 10)  # below 15 % of the limit
    assert budget.hold("read", None, NOW) is not None
    facts = f"kind=read remaining=1000 floor=1178 limit=7850 own_reset={int(OWN_RESET)} view_reset=none"
    assert logged(budget) == [f"{PREFIX} {facts}"]


def test_the_logged_floor_is_one_the_logged_remaining_is_below() -> None:
    """Review 2 of #2416: 15 % of 7 850 is 1 177.5, so 1 177 is held; the floor was cut to 1 177 in the line, which
    does not hold the remaining. Red on the state before: `floor=1177`."""
    held = quota.Budget(limit=7850, remaining=1177, reset=OWN_RESET, seen=NOW - 10)
    assert held.hold("read", None, NOW) is not None
    facts = f"kind=read remaining=1177 floor=1178 limit=7850 own_reset={int(OWN_RESET)} view_reset=none"
    assert logged(held) == [f"{PREFIX} {facts}"]
    admitted = quota.Budget(limit=7850, remaining=1178, reset=OWN_RESET, seen=NOW - 10)
    assert admitted.hold("read", None, NOW) is None
    assert logged(admitted) == []
