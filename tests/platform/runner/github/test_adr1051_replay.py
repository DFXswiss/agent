"""U-RUN-github ADR-1051: the replay of 14:07:16-15:07:16 UTC of 2026-12-12 (`replay`, its module docstring).

Three central executors, the hour's GitHub operations by type, the App installation's budget of 6 750 - with the
runner's scheduler and the hub's view as they are. The figures go into ADR-1051 ("Replay"); `-s` prints them.
"""

from __future__ import annotations

import pytest

from . import replay

pytestmark = pytest.mark.timeout(120)


def show(label: str, found: replay.Result) -> None:
    print(
        f"{label}: max wait write {found.waits['write']:.0f} s, read {found.waits['read']:.0f} s; operations waited "
        f"write {found.waited['write']}/{found.operations['write']}, read {found.waited['read']}/"
        f"{found.operations['read']}; background sent {found.background_sent}, skipped {found.background_skipped}; "
        f"refused by GitHub {found.refused}; lowest remaining {found.lowest}"
    )


def test_the_measured_hour_is_the_hour_github_reported() -> None:
    """The calibration: 1 343 operations and about 8.6 counted requests per operation with the background work, so
    the 6 750 were used up 35 minutes into the hour (14:42 of 14:07-15:07)."""
    hourly = replay.per_hour(replay.MEASURED)
    operations = sum(replay.COUNTS.values())
    total = sum(hourly.values())
    assert operations == 1343
    assert 8.4 < total / operations < 8.8
    assert 33 < replay.LIMIT / total * 60 < 37
    cut = replay.per_hour(replay.CUT)
    assert 2850 <= total - sum(cut.values()) <= 4750  # the second pull request's cuts, ADR-1051 "Options"


def test_with_the_cuts_no_write_and_no_read_waits_in_the_hour() -> None:
    found = replay.replay(replay.CUT)
    show("cut x1 6750", found)
    assert found.waits == {"write": 0.0, "read": 0.0}
    assert found.refused == 0
    assert found.lowest > 0
    assert found.background_sent > 0  # background work gets what the steps a person waits for leave over


def test_without_the_cuts_writes_never_wait_and_github_never_reaches_0() -> None:
    """The hour as it was: its reads alone need more than the budget has, so reads wait - writes do not."""
    found = replay.replay(replay.MEASURED)
    show("measured x1 6750", found)
    assert found.waits["write"] == 0.0
    assert found.refused == 0
    assert found.lowest > 0
    assert found.waits["read"] > 0


def test_without_the_hub_the_daemons_still_keep_writes_from_github_s_0() -> None:
    found = replay.replay(replay.CUT, hub=False)
    show("cut x1 6750 hub out of reach", found)
    assert found.waits["write"] == 0.0
    assert found.refused == 0


@pytest.mark.parametrize(("load", "limit"), [(2, 13500), (2, 15000), (3, 15000), (3, 20250)])
def test_twice_and_three_times_the_load_need_more_capacity_and_then_nobody_waits(load: int, limit: int) -> None:
    """A second installation of an App (13 500 together) carries twice the hour, GitHub Enterprise Cloud (15 000)
    three times (ADR-1051, "Options")."""
    found = replay.replay(replay.CUT, load=load, limit=limit)
    show(f"cut x{load} {limit}", found)
    assert found.waits == {"write": 0.0, "read": 0.0}
    assert found.refused == 0


def test_twice_the_load_on_one_budget_holds_reads_never_writes() -> None:
    found = replay.replay(replay.CUT, load=2)
    show("cut x2 6750", found)
    assert found.waits["write"] == 0.0
    assert found.refused == 0
    assert found.waits["read"] > 0


def test_three_times_the_load_on_one_budget_is_more_than_its_writes_alone_fit() -> None:
    """3 x 2 504 write requests an hour do not fit into 6 750: no scheduler helps, only capacity."""
    assert 3 * replay.per_hour(replay.CUT)["write"] > replay.LIMIT
    found = replay.replay(replay.CUT, load=3)
    show("cut x3 6750", found)
    assert found.waits["write"] > 0


def test_the_cost_scales() -> None:
    doubled = replay.CUT.scaled(2)
    assert doubled.per_operation["github.comment"] == 12
    assert doubled.background == 2 * replay.CUT.background
