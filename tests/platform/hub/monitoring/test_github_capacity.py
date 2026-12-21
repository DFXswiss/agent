"""U-HUB ADR-1914: the GitHub capacity per credential, and a defect for every wait for a GitHub quota.

The owner's rule of 2026-12-21: no task may ever be slowed by a GitHub quota, and every wait for one is a bug. The
hub adds the executors' budget reports up per hour and answers each credential's consumption against the limit GitHub
names (`GET /v1/platform/github-capacity`); every hold a report names is counted, a hold of a lane a person waits for
writes the audit row `github.quota_wait`, and the textfile carries the counter the critical alert fires on. Red on the
old state: there was no hour table, no capacity route, no audit action and no counter - only the current view.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

from agent_hub.github_budgets import capacity
from agent_hub.storage import textfile
from agent_hub.storage.sizes import Sizes
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_github_budgets import item, report

CAPACITY = "/v1/platform/github-capacity"
NO_CONTRACT = {"contract": False}


def _hour(watch: Watch, hours: int) -> None:
    """Move the hub's clock `hours` whole hours on, to the start of that hour plus five minutes."""
    now = watch.now()
    target = (now + timedelta(hours=hours)).replace(minute=5, second=0, microsecond=0)
    watch.hub.clock.advance((target - now).total_seconds())


def test_each_report_adds_to_its_hour_and_the_view_names_peak_p95_and_margin(watch: Watch) -> None:
    _hour(watch, 0)
    # hour 1: two reports, the lower remaining and the summed counts win
    report(watch, watch.shared, item(watch, 6000, counted={"write": 10, "read": 100, "background": 40}))
    report(watch, watch.shared, item(watch, 5400, counted={"write": 5, "read": 50, "background": 20}))
    _hour(watch, 1)
    # hour 2: the peak, with a held read (a defect) and held background demand
    report(
        watch,
        watch.shared,
        item(watch, 1350, counted={"read": 900}, held={"read": 3, "background": 7}, longest={"read": 40}),
    )
    _hour(watch, 1)
    report(watch, watch.shared, item(watch, 4050, counted={"write": 2}))  # hour 3
    hours = watch.desk.rows(
        "SELECT counted_write, counted_read, counted_background, held_read, held_background, remaining_min"
        " FROM hub.github_budget_hour ORDER BY hour"
    )
    assert hours == [(15, 150, 60, 0, 0, 5400), (0, 900, 0, 3, 7, 1350), (2, 0, 0, 0, 0, 4050)]
    answer = admin(watch).browser.get(CAPACITY, params={"hours": "24"})
    assert answer.status_code == 200, answer.text
    found = answer.json()
    assert (found["hours"], found["target_share"]) == (24, capacity.TARGET_SHARE)
    [budget] = found["budgets"]
    assert (budget["identity"], budget["resource"], budget["limit"]) == ("installation:31", "core", 6750)
    shown = [(h["used"], h["share"], h["margin"], h["counted"]["read"], h["held"]) for h in budget["hours"]]
    assert shown == [
        (1350, 0.2, 5400, 150, {"write": 0, "read": 0, "background": 0}),
        (5400, 0.8, 1350, 900, {"write": 0, "read": 3, "background": 7}),
        (2700, 0.4, 4050, 0, {"write": 0, "read": 0, "background": 0}),
    ]
    summary = budget["summary"]
    assert summary["peak_hour"] == budget["hours"][1]["hour"]
    assert (summary["peak_used"], summary["peak_share"], summary["p95_used"]) == (5400, 0.8, 5400)
    assert (summary["margin_at_peak"], summary["margin_at_peak_share"]) == (1350, 0.2)
    assert (summary["hours"], summary["person_held_hours"], summary["over_target"]) == (3, 1, True)
    assert summary["held"] == {"write": 0, "read": 3, "background": 7}
    # one hour back covers only the current hour
    recent = admin(watch).browser.get(CAPACITY, params={"hours": "1"}).json()["budgets"][0]
    assert [h["used"] for h in recent["hours"]] == [2700]
    assert recent["summary"]["over_target"] is False


def test_a_change_of_the_limit_github_names_is_kept_and_shown(watch: Watch) -> None:
    """The owner's addition of 2026-12-21: the real limit GitHub names per identity is recorded over time, so a change
    of an installation's limit is visible; a report with the same limit adds nothing."""
    _hour(watch, 0)
    report(watch, watch.shared, item(watch, 6000))
    report(watch, watch.shared, item(watch, 5900))  # the same limit: no new row
    watch.hub.clock.advance(60)
    report(watch, watch.shared, {**item(watch, 9000), "limit": 12500})
    report(watch, watch.shared, {**item(watch, 9000, identity="account:7"), "limit": 5000})
    rows = watch.desk.rows("SELECT identity, rate_limit FROM hub.github_limit_change ORDER BY identity, at")
    assert rows == [("account:7", 5000), ("installation:31", 6750), ("installation:31", 12500)]
    found = admin(watch).browser.get(CAPACITY, params={"hours": "2"}).json()["budgets"]
    shown = {entry["identity"]: [change["limit"] for change in entry["limits"]] for entry in found}
    assert shown == {"account:7": [5000], "installation:31": [6750, 12500]}
    installation = next(entry for entry in found if entry["identity"] == "installation:31")
    assert installation["limit"] == 12500
    assert installation["hours"][-1]["limit"] == 12500


def test_only_platform_admins_read_it_and_the_hours_are_bounded(watch: Watch) -> None:
    assert watch.world.user().browser.get(CAPACITY).status_code == 403
    reader = admin(watch).browser
    assert reader.get(CAPACITY).json() == {"hours": 168, "target_share": capacity.TARGET_SHARE, "budgets": []}
    for bad in ("0", "169", "024", "-1", "x"):
        refused = reader.get(CAPACITY, params={"hours": bad}, extensions=NO_CONTRACT)
        assert refused.status_code == 400, (bad, refused.text)
    assert reader.get(CAPACITY, params={"hours": "168"}).status_code == 200


def test_the_summary_takes_the_nearest_rank_percentile() -> None:
    assert capacity.percentile([], 0.95) == 0
    assert capacity.percentile(list(range(1, 101)), 0.95) == 95
    assert capacity.percentile([7], 0.95) == 7
    assert capacity.share(1, 0) == 0.0


def _waits(watch: Watch) -> list[Any]:
    return watch.desk.rows("SELECT identity, resource, lane, waits, longest_s FROM hub.github_quota_wait ORDER BY lane")


def test_every_hold_of_a_report_is_a_recorded_defect(watch: Watch, tmp_path: Path) -> None:
    held = {"write": 1, "read": 2, "background": 5}
    longest = {"write": 30, "read": 12, "background": 900}
    assert report(watch, watch.shared, item(watch, 900, held=held, longest=longest)).status_code == 200
    assert report(watch, watch.shared, item(watch, 900, held={"read": 1}, longest={"read": 50})).status_code == 200
    assert report(watch, watch.shared, item(watch, 900, identity="account:7")).status_code == 200  # no hold
    assert _waits(watch) == [
        ("installation:31", "core", "background", 5, 900),
        ("installation:31", "core", "read", 3, 50),
        ("installation:31", "core", "write", 1, 30),
    ]
    rows = watch.desk.rows(
        "SELECT actor_kind, device_id::text, target_kind, target_id, detail FROM hub.audit"
        " WHERE action = 'github.quota_wait' ORDER BY seq"
    )
    device = str(watch.shared.id)
    assert [row[:4] for row in rows] == [("device", device, "github_budget", "installation:31.core")] * 3
    assert [row[4] for row in rows] == [
        {
            "source": "budget",
            "lane": "write",
            "identity": "installation:31",
            "resource": "core",
            "held": 1,
            "seconds": 30,
        },
        {
            "source": "budget",
            "lane": "read",
            "identity": "installation:31",
            "resource": "core",
            "held": 2,
            "seconds": 12,
        },
        {
            "source": "budget",
            "lane": "read",
            "identity": "installation:31",
            "resource": "core",
            "held": 1,
            "seconds": 50,
        },
    ]
    with watch.hub.pool.connection() as connection:
        written = textfile.write(connection, tmp_path, watch.now().timestamp()).read_text(encoding="utf-8")
    metric = "agent_hub_github_quota_waits_total"
    assert f'{metric}{{identity="installation:31",resource="core",lane="read"}} 3' in written
    assert f'{metric}{{identity="installation:31",resource="core",lane="background"}} 5' in written
    # a budget without a wait and the operations have a zero line, so the first wait is an increase
    assert f'{metric}{{identity="account:7",resource="core",lane="write"}} 0' in written
    assert f'{metric}{{identity="any",resource="any",lane="operation"}} 0' in written
    assert metric not in textfile.render(Sizes(1, ()), 1, 0.0)
