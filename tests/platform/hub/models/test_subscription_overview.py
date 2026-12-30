"""U-HUB-subscriptions (overview, SUB-OVERVIEW, ADR-4570): the figures a small view shows are kept in
`hub.subscription_overview` by the job `subscriptions.overview` before anybody asks, and `GET
/v1/me/subscriptions/summary` answers the stored row as it is - the next releases over every provider together, how many
subscriptions stand in each tenth, the paused urgencies with the time `low` runs again, and the tokens of the hub's day
with the average before it. The rules of the figures come first, then the job and the route with a real PostgreSQL;
every answer of the route is checked against its contract by the test client."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.config import HubConfig, load_config
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.features import Switches
from agent_hub.subscriptions import hours, jobs, overview, summary
from agent_hub.subscriptions.summary import Row, Window
from agent_hub.urgency import jobs as urgency_jobs
from agent_hub.urgency import rule
from tests.platform.hub.conftest import HubDatabase, hub_environ, switched_off
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _further
from tests.platform.hub.models.test_subscription_preview_recovery import NOW, D, H, record
from tests.platform.hub.models.test_subscription_summary import _scene, _summary
from tests.platform.hub.urgency.support import recorded, started, subject
from tests.platform.hub.usage.support import window
from tests.platform.hub.usage.test_subscription_hours import _record as stored_record
from tests.platform.hub.usage.test_subscription_hours import _use

Json = dict[str, Any]


@pytest.fixture
def hub_config(scene_db: HubDatabase, start_credit: str, switches: Switches | None) -> HubConfig:
    """The billing suites' hub configuration with the feature switches of the test (`switched_off`)."""
    config = load_config(
        hub_environ(
            scene_db,
            AGENT_HUB_BILLING_START_CREDIT_USD=start_credit,
            AGENT_HUB_PLATFORM_BUDGET_USD_PER_ORG_DAY="",
        )
    )
    return config if switches is None else dataclasses.replace(config, features=switches)


# --- the figures ahead ---


def _used(key: str, used: float, resets: int, *, provider: str = "claude", **options: Any) -> Row:
    """A subscription whose 5 hours are `used` percent full and reset `resets` ms from now."""
    row = record(key, (Window("five_hour", used, NOW + resets),), **options)
    return dataclasses.replace(row, provider=provider)


def _release(resets: int, gain: float, free: float) -> Json:
    return {"at": summary.when(NOW + resets), "gain_percent": gain, "free_percent": free}


def test_the_releases_are_those_of_one_mean_over_every_provider() -> None:
    rows = [_used("a", 100, H), _used("b", 50, 2 * H, provider="openai")]
    # 0 % and 50 %: one mean of 25 %, never a list per provider
    assert summary.releases(rows, NOW) == [_release(H, 50.0, 75.0), _release(2 * H, 25.0, 100.0)]


def test_a_rise_that_rounds_to_zero_counts_with_the_next_one() -> None:
    rows = [_used("a", 0.08, H), _used("b", 0.08, 2 * H)]
    # 99.92 % rises by 0.04 to 99.96 % and again by 0.04 to 100 %: one release of 0.1, none of 0.0
    assert summary.releases(rows, NOW) == [_release(2 * H, 0.1, 100.0)]


def test_a_subscription_that_needs_an_action_stays_in_the_mean() -> None:
    rows = [_used("a", 100, H, state="exhausted", blocked=True), _used("b", 50, H)]
    # the refused one stays at 0 %: the share after the release is the 50 % the reader sees then
    assert summary.releases(rows, NOW) == [_release(H, 25.0, 50.0)]


def test_at_most_the_next_five_releases_within_the_week_are_named() -> None:
    rows = [_used(str(hour), 100, hour * H) for hour in range(1, 8)]
    found = summary.releases(rows, NOW)
    assert found is not None
    assert [entry["at"] for entry in found] == [summary.when(NOW + hour * H) for hour in range(1, 6)]
    assert summary.releases([_used("a", 50, 8 * D)], NOW) == []


def test_without_a_figure_there_is_no_list_and_with_nothing_to_come_an_empty_one() -> None:
    assert summary.releases([], NOW) is None
    assert summary.releases([_used("a", 50, H, measured=False)], NOW) is None
    assert summary.releases([_used("a", 0, H)], NOW) == []


@pytest.mark.parametrize(("value", "shown"), [(0.04, 0.0), (0.05, 0.1), (0.25, 0.3), (92.45, 92.5), (100.0, 100.0)])
def test_a_share_is_kept_with_one_decimal_rounded_half_up(value: float, shown: float) -> None:
    assert summary.shown_percent(value) == shown


def test_each_subscription_counts_in_its_tenth() -> None:
    """The first figure of a tenth belongs to it, 100 % to the last one, a subscription without a figure to none."""
    rows = [_used(str(free), 100 - free, H) for free in (0, 9.75, 10, 95, 100)]
    unmeasured = _used("none", 50, H, measured=False)
    assert summary.tenths([*rows, unmeasured], NOW) == [2, 1, 0, 0, 0, 0, 0, 0, 0, 2]


def test_when_a_share_reaches_a_mark() -> None:
    rows = [_used("a", 100, H), _used("b", 100, 2 * H)]
    assert summary.reached(rows, NOW, 50.0) == parse_time(str(summary.when(NOW + H)))
    assert summary.reached(rows, NOW, 50.1) == parse_time(str(summary.when(NOW + 2 * H)))
    assert summary.reached([_used("a", 100, 8 * D)], NOW, 10.0) is None
    assert summary.reached([], NOW, 10.0) is None


# --- the tokens of a day ---


@pytest.mark.parametrize(
    ("now", "day", "since", "before"),
    [
        # a day of 25 hours, one hour of which has passed twice; and one with that day among the seven before it
        ("2026-10-25T12:00:00.000Z", "2026-10-25", "2026-10-17T22:00:00.000Z", 168),
        ("2026-11-01T12:00:00.000Z", "2026-11-01", "2026-10-24T22:00:00.000Z", 169),
        # shortly after midnight in Zurich, still the day before in UTC
        ("2026-07-14T22:30:00.000Z", "2026-07-15", "2026-07-07T22:00:00.000Z", 168),
    ],
)
def test_a_day_is_one_of_the_hubs_zone(
    monkeypatch: pytest.MonkeyPatch, now: str, day: str, since: str, before: int
) -> None:
    asked: list[hours.Query] = []

    def answer(_connection: Any, _user: UUID, query: hours.Query, _platform: Any) -> Json:
        asked.append(query)
        count = -(-(query.until - query.since) // hours.HOUR)
        return {"lines": [{"category": "workspace", "provider": "claude", "tokens": [7] * count}], "prepared": True}

    monkeypatch.setattr(hours, "answer", answer)
    moment = parse_time(now)
    connection: Any = None
    found = overview.tokens(connection, UUID(int=1), moment, None)
    assert (found.day.isoformat(), format_time(asked[0].since), asked[0].until) == (day, since, moment)
    passed = -(-(moment - asked[0].since) // hours.HOUR) - before
    # seven tokens an hour: the average of the seven days is the number of their hours
    assert found.entries[0] == {"provider": None, "today": 7 * passed, "average": before}


def test_the_tokens_of_the_day_and_the_average_before_it(keys: Keys) -> None:
    """From the stored sums per hour: the day of 2026-11-21 in Zurich begins at 23:00 UTC of the day before, the seven
    days before it at 23:00 UTC of 2026-11-13; what is older or another category counts in neither."""
    meter = keys.bill.meter
    writer, reader = meter.scene.writer, meter.scene.reader
    mine = stored_record(meter, writer)
    second = stored_record(meter, writer, "openai_subscription")
    theirs = stored_record(meter, reader)

    def at(day: int, hour: int, minute: int) -> datetime:
        return datetime(2026, 11, day, hour, minute, tzinfo=UTC)

    for credential, owner, slot, used in (
        (mine, writer, at(13, 22, 55), 5000),  # before the seven days
        (mine, writer, at(13, 23, 5), 700),
        (mine, writer, at(20, 22, 55), 1400),
        (mine, writer, at(20, 23, 5), 30),  # the day, still the day before in UTC
        (mine, writer, at(21, 11, 25), 70),
        (second, writer, at(21, 9, 5), 11),
        (theirs, reader, at(21, 9, 10), 90),  # the own use of another owner's: no workspace of the writer
    ):
        _use(meter, credential, owner=owner, person=writer, slot=slot, tokens=used)
    meter.sum_hours()
    _pass(keys)
    found = _overview(keys)["tokens"]
    assert found == {
        "zone": "Europe/Zurich",
        "day": "2026-11-21",
        "prepared": found["prepared"],
        "providers": [
            {"provider": None, "today": 111, "average": 300},
            {"provider": "claude", "today": 100, "average": 300},
            {"provider": "openai", "today": 11, "average": 0},
        ],
    }


# --- the job and the route ---


def _pass(keys: Keys, job: overview.Pass | None = None) -> int:
    return (job or overview.Pass())(keys.hub, sleep=lambda _seconds: None)


def _answer(keys: Keys, **query: str) -> Json:
    response = _summary(keys.bill.meter.scene.writer, **query)
    assert response.status_code == 200, response.text
    found: Json = response.json()
    return found


def _overview(keys: Keys) -> Json:
    found: Json = _answer(keys)["overview"]
    return found


def test_the_job_is_registered() -> None:
    [job] = [job for job in jobs.JOBS if job.name == "subscriptions.overview"]
    assert isinstance(job.run, overview.Pass)
    assert (job.interval_seconds, overview.EVERY, overview.STALE) == (10.0, timedelta(seconds=60), timedelta(minutes=5))


def test_the_answer_holds_the_kept_figures_and_computes_none(keys: Keys) -> None:
    """The fixed readings of the summary: 42, 40, 0 and 0 % in "DFX Workspace" (a mean of 20.5 %), beside one only to
    look at and one that does not verify. Nothing before the job's first pass; afterwards the row as it is stored, also
    when it says something else than the readings."""
    start = keys.hub.clock()
    _scene(keys)
    assert "overview" not in _answer(keys)
    assert _pass(keys) > 0
    computed = keys.hub.clock()
    releases = [
        {"at": format_time(start + timedelta(hours=after)), "gain_percent": gain, "free_percent": free}
        for after, gain, free in ((1, 20.0, 40.5), (2, 52.0, 92.5), (72, 7.5, 100.0))
    ]
    found = _overview(keys)
    assert found["at"] == format_time(computed)
    assert found["releases"] == releases
    assert found["tenths"] == [2, 0, 0, 0, 2, 0, 0, 0, 0, 0]
    assert found["urgency"] == {"paused": [], "lowest_free_percent": None, "low_runs_again_at": None}
    keys.execute(
        "UPDATE hub.subscription_overview SET releases = %s, tenths = %s WHERE user_id = %s",
        Jsonb(releases[:1]),
        [9, 0, 0, 0, 0, 0, 0, 0, 0, 0],
        keys.bill.meter.scene.writer.id,
    )
    stored = _overview(keys)
    assert (stored["releases"], stored["tenths"][0]) == (releases[:1], 9)


def test_an_old_row_one_of_other_organizations_and_a_page_have_no_such_field(keys: Keys) -> None:
    writer = keys.bill.meter.scene.writer
    _pass(keys)
    assert "overview" in _answer(keys)
    assert "overview" not in _answer(keys, part="owner_requests")
    [(orgs,)] = keys.rows("SELECT org_ids FROM hub.subscription_overview WHERE user_id = %s", writer.id)
    keys.execute("UPDATE hub.subscription_overview SET org_ids = '{}' WHERE user_id = %s", writer.id)
    assert "overview" not in _answer(keys)
    keys.execute("UPDATE hub.subscription_overview SET org_ids = %s WHERE user_id = %s", orgs, writer.id)
    keys.hub.clock.advance(overview.STALE.total_seconds() - 1)
    assert "overview" in _answer(keys)
    keys.hub.clock.advance(1)
    assert "overview" not in _answer(keys)


def test_every_member_is_computed_once_a_minute_and_a_failure_holds_up_nobody(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    active = "SELECT DISTINCT principal_id FROM hub.org_member WHERE kind = 'user' AND removed_seq IS NULL"
    members = sorted(row[0] for row in keys.rows(active))
    assert len(members) > 1
    monkeypatch.setattr(overview, "PEOPLE", 1)
    job, real = overview.Pass(), overview.compute

    def compute(connection: Any, user: UUID, shared: overview.Shared) -> overview.Overview:
        if user == members[0]:
            raise ValueError("no figures")
        return real(connection, user, shared)

    monkeypatch.setattr(overview, "compute", compute)
    # one person per pass: the first one fails and the next pass goes on with the second one
    assert [_pass(keys, job) for _member in members] == [0] + [1] * (len(members) - 1)
    stored = "SELECT user_id FROM hub.subscription_overview ORDER BY user_id"
    assert [row[0] for row in keys.rows(stored)] == members[1:]
    monkeypatch.setattr(overview, "compute", real)
    monkeypatch.setattr(overview, "PEOPLE", 20)
    fresh = overview.Pass()
    assert _pass(keys, fresh) == 1  # only the person without a row
    assert _pass(keys, fresh) == 0  # every row is younger than a minute
    keys.hub.clock.advance(overview.EVERY.total_seconds())
    assert _pass(keys, fresh) == len(members)


# --- the paused urgencies ---


def _spent(keys: Keys, used: float, resets: str) -> None:
    """A subscription of the organization whose 5 hours are `used` percent full, read a minute ago."""
    fetched = keys.hub.clock() - timedelta(minutes=1)
    _further(keys, keys.bill.scene.writer.id, windows=[window("five_hour", used, resets)], fetched=fetched)


def test_the_paused_urgencies_and_when_low_runs_again(keys: Keys) -> None:
    """The kept figure of the organization decides (5 %: below 10 and 6, not below 3); `low` runs again at the reset
    of the subscription it counts. A figure of five minutes ago decides nothing any more."""
    later = format_time(keys.hub.clock() + timedelta(hours=2))
    _spent(keys, 95.0, later)
    started(keys)
    urgency_jobs.sweep(keys.hub)
    _pass(keys)
    found = _overview(keys)["urgency"]
    assert found["paused"] == ["low", "normal"]
    assert found["lowest_free_percent"] == pytest.approx(5.0)
    assert found["low_runs_again_at"] == later
    keys.hub.clock.advance(rule.STALE.total_seconds())
    _pass(keys)
    assert _overview(keys)["urgency"] == {"paused": [], "lowest_free_percent": None, "low_runs_again_at": None}


def test_an_urgency_whose_task_is_still_held_is_paused_above_its_threshold(keys: Keys) -> None:
    """A hold stays for its shortest time although the figure rose: the task waits, so its urgency is paused."""
    _spent(keys, 20.0, format_time(keys.hub.clock() + timedelta(hours=2)))
    task, session = started(keys)
    assert recorded(keys, subject(keys, session, task), 5.0).hold
    urgency_jobs.sweep(keys.hub)
    _pass(keys)
    found = _overview(keys)["urgency"]
    assert (found["paused"], found["low_runs_again_at"]) == (["normal"], None)
    assert found["lowest_free_percent"] == pytest.approx(80.0)


@switched_off
def test_switched_off_nothing_is_paused(keys: Keys) -> None:
    task, session = started(keys)
    assert recorded(keys, subject(keys, session, task), 5.0).hold
    _pass(keys)
    assert _overview(keys)["urgency"] == {"paused": [], "lowest_free_percent": None, "low_runs_again_at": None}
