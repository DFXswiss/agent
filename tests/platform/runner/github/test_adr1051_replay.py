"""U-RUN-github ADR-1051: the replay of 14:07:16-15:07:16 UTC of 2026-12-12 (`replay`, its module docstring).

Three central executors and the CI controller, the hour's GitHub operations by type, the App installation's budget of
6 750 - with the runner's scheduler and the hub's view as they are. The cost per operation is a parameter: 5, 6 and 7
counted requests before #1052, 2, 2.5 and 3 after it, each at once, twice and three times the
hour's load. The figures go into ADR-1051 ("Replay"); `-s` prints them.
"""

from __future__ import annotations

import pytest

from agent_hub.github_budgets import view

from . import replay

pytestmark = pytest.mark.timeout(120)


def show(label: str, found: replay.Result) -> None:
    print(
        f"{label}: max wait write {found.waits['write']:.0f} s, read {found.waits['read']:.0f} s, CI status "
        f"{found.waits['ci']:.0f} s; operations waited write {found.waited['write']}/{found.operations['write']}, "
        f"read {found.waited['read']}/{found.operations['read']}; background sent {found.background_sent}, skipped "
        f"{found.background_skipped}; refused by GitHub {found.refused}; lowest remaining {found.lowest}"
    )


def test_the_calibrated_hour_gives_the_total_github_reported() -> None:
    """The calibration (only the total is measured): 1 343 operations, about 5.2 counted requests per operation and 8.6
    with the background work and the CI controller, so the 6 750 were used up 35 minutes into the hour (14:42 of
    14:07-15:07)."""
    hourly = replay.per_hour(replay.CALIBRATED)
    total = sum(hourly.values())
    assert replay.OPERATIONS == 1343
    assert 5.0 <= replay.CALIBRATED.mean <= 7.0  # inside the range of `BEFORE`
    assert 8.4 < total / replay.OPERATIONS < 8.8
    assert 33 < replay.LIMIT / total * 60 < 37
    assert hourly["write"] == pytest.approx(3103 + 122 * replay.CALIBRATED.ci_writes)
    assert 2.0 <= replay.CUT.mean <= 2.5  # 59 % fewer counted requests, inside the range of `AFTER`
    statuses = 122 * replay.CALIBRATED.ci_writes  # the CI controller's status writes are not #1052's
    cut = sum(replay.per_hour(replay.CUT).values()) - statuses
    assert cut == pytest.approx((total - statuses) * (1 - replay.CUT_SHARE))


def test_the_cost_scales_with_its_mean() -> None:
    doubled = replay.CALIBRATED.scaled(2)
    assert doubled.per_operation["github.comment"] == 16
    assert doubled.background == 2 * replay.CALIBRATED.background
    assert doubled.ci_writes == replay.CALIBRATED.ci_writes  # the controller's status writes per head stay
    assert replay.at_mean(2.5).mean == pytest.approx(2.5)
    assert replay.at_mean(6.0).background == pytest.approx(replay.CALIBRATED.background * 6.0 / replay.CALIBRATED.mean)


@pytest.mark.parametrize("mean", replay.AFTER)
def test_after_the_cuts_nobody_waits_at_today_s_load(mean: float) -> None:
    found = replay.replay(replay.at_mean(mean))
    show(f"after {mean} x1 6750", found)
    assert found.waits == {"write": 0.0, "read": 0.0, "ci": 0.0}
    assert found.refused == 0
    assert found.background_sent > 0  # background work gets what the steps a person waits for leave over


@pytest.mark.parametrize("mean", replay.BEFORE + replay.AFTER)
@pytest.mark.parametrize("load", replay.LOADS)
def test_writes_wait_only_when_the_writes_alone_exceed_the_budget(mean: float, load: int) -> None:
    """At every cost and load: no write - of an operation or the CI controller's status - waits and GitHub never
    reaches 0 while the writes alone fit into the budget; above it no scheduler helps, only capacity."""
    cost = replay.at_mean(mean)
    found = replay.replay(cost, load=load)
    show(f"{mean} x{load} 6750", found)
    if replay.per_hour(cost, load)["write"] < replay.LIMIT:
        assert found.waits["write"] == 0.0
        assert found.waits["ci"] == 0.0
        assert found.refused == 0
        assert found.lowest > 0
    else:
        assert found.waits["write"] > 0


@pytest.mark.parametrize("mean", replay.BEFORE)
def test_before_the_cuts_the_hour_s_reads_need_more_than_the_budget(mean: float) -> None:
    found = replay.replay(replay.at_mean(mean))
    assert found.waits["write"] == 0.0
    assert found.waits["read"] > 0
    assert found.refused == 0


def test_the_calibrated_hour_holds_reads_never_writes() -> None:
    found = replay.replay(replay.CALIBRATED)
    show("calibrated x1 6750", found)
    assert found.waits["write"] == 0.0
    assert found.waits["ci"] == 0.0
    assert found.refused == 0
    assert found.waits["read"] > 0


@pytest.mark.parametrize("load", replay.LOADS)
def test_the_second_pull_request_s_measured_cut(load: int) -> None:
    """59 % fewer counted requests: nobody waits at today's load; twice and three times today's load hold reads only.
    Twice today's load held no read while the CI controller's polls were background work; since they are reads (ADR-1051
    addendum of 2026-12-15) they take their part of the window there, and the sessions' reads wait - the controller's
    own fair share (`ci.github.CI_SESSION`) bounds that wait to a fraction of the hour."""
    found = replay.replay(replay.CUT, load=load)
    show(f"cut x{load} 6750", found)
    assert found.waits["write"] == 0.0
    assert found.refused == 0
    assert (found.waits["read"] == 0.0) is (load < 2)
    if load == 2:
        assert found.waits["read"] < view.HOUR_S / 3


def test_without_the_hub_the_daemons_still_keep_writes_from_github_s_0() -> None:
    found = replay.replay(replay.CUT, hub=False)
    show("cut x1 6750 hub out of reach", found)
    assert found.waits["write"] == 0.0
    assert found.refused == 0


@pytest.mark.parametrize(("mean", "load", "limit"), [(3.0, 2, 13500), (3.0, 2, 15000), (3.0, 3, 20250)])
def test_more_capacity_carries_more_load_and_then_nobody_waits(mean: float, load: int, limit: int) -> None:
    """A second installation of an App (13 500 together) or GitHub Enterprise Cloud (15 000) carries twice the hour at
    the highest cost after the cuts, three installations three times (ADR-1051, "Options")."""
    found = replay.replay(replay.at_mean(mean), load=load, limit=limit)
    show(f"after {mean} x{load} {limit}", found)
    assert found.waits == {"write": 0.0, "read": 0.0, "ci": 0.0}
    assert found.refused == 0
