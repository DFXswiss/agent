"""U-HUB ADR-1914: the GitHub quota over time (`GET /v1/platform/github-quota`), the figures of the chart "GitHub
quota" of the organization's page (the owner's order of 2026-12-27).

One line per GitHub identity with its name: the lowest share of the hourly `core` quota left in each step, 0 when it
was used up, null without a word of GitHub; the current figure and the held requests. Red on the old state: there was
no route over more than 168 hours, none by the minute and none that named an identity.
"""

from __future__ import annotations

import shutil
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from agent_hub import github_calls
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.db import migrate
from agent_hub.dfx_app import identity as dfx_app
from agent_hub.github_budgets import hub_meter, jobs, quota, store
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring import test_github_budgets
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_github_budgets import item
from tests.platform.hub.monitoring.test_github_capacity import report
from tests.platform.hub.monitoring.test_github_webhooks import bind

QUOTA = "/v1/platform/github-quota"
IDENTITIES = "/v1/platform/github-quota/identities"
DIGEST = b"\x00" * 32
STEPS = {"1h": (60, 60), "5h": (300, 60), "24h": (300, 288), "7d": (3600, 168), "30d": (7200, 360), "90d": (21600, 360)}


def _at(watch: Watch, minute: int, hours: int = 0) -> datetime:
    """Move the hub's clock to `minute` of the hour `hours` ahead."""
    now = watch.now()
    target = (now + timedelta(hours=hours)).replace(minute=minute, second=5, microsecond=0)
    if target <= now:
        target += timedelta(hours=1)
    watch.hub.clock.advance((target - now).total_seconds())
    return watch.now()


def _read(watch: Watch, range_id: str | None = None, **page: str) -> dict[str, Any]:
    """A read right after a pass of the job that keeps the scarcest identity, as the hub does every ten seconds."""
    jobs.keep_quota(watch.hub)
    params = page if range_id is None else {"range": range_id, **page}
    answer = admin(watch).browser.get(QUOTA, params=params)
    assert answer.status_code == 200, answer.text
    return dict(answer.json())


def _identities(watch: Watch, **params: str) -> dict[str, Any]:
    """A read of the full list as the hub holds it, without a pass of the job."""
    answer = admin(watch).browser.get(IDENTITIES, params=params)
    assert answer.status_code == 200, answer.text
    return dict(answer.json())


def _quota(watch: Watch, **params: str) -> dict[str, Any]:
    """A read of the chart as the hub holds it, without a pass of the job."""
    answer = admin(watch).browser.get(QUOTA, params=params)
    assert answer.status_code == 200, answer.text
    return dict(answer.json())


def _kept(
    state: str, as_of: datetime | None, until: datetime | None, read_at: datetime, then: str = "behind"
) -> dict[str, Any]:
    """`kept` of an answer; `then` follows at `until`, and nothing follows a state without an end."""
    times = {"as_of": as_of, "valid_until": until, "read_at": read_at}
    shown = {name: None if at is None else format_time(at) for name, at in times.items()}
    return {"state": state, "then": None if until is None else then, **shown}


def _order(rows: list[dict[str, Any]]) -> list[str]:
    return [str(row["identity"]) for row in rows]


def _line(found: dict[str, Any], identity: str = "installation:31") -> dict[str, Any]:
    return next(line for line in found["lines"] if line["identity"] == identity)


def _hour(
    watch: Watch,
    identity: str,
    at: datetime,
    remaining: int,
    *,
    held: int = 0,
    live: bool = True,
    resource: str = "core",
) -> None:
    watch.desk.execute(
        "INSERT INTO hub.github_budget_hour"
        " (identity, resource, hour, rate_limit, remaining_min, held_read, limit_live)"
        " VALUES (%s, %s, %s, 5000, %s, %s, %s)",
        identity,
        resource,
        at.replace(minute=0, second=0, microsecond=0),
        remaining,
        held,
        live,
    )


@pytest.mark.parametrize("path", [QUOTA, IDENTITIES])
def test_only_platform_admins_read_it_and_the_range_is_one_of_six(watch: Watch, path: str) -> None:
    assert watch.world.user().browser.get(path).status_code == 403
    assert watch.admin.browser.get(path).status_code == 403  # an org admin is no platform admin
    assert watch.hub.anon.get(path).status_code == 401
    refused = admin(watch).browser.get(path, params={"range": "2h"}, extensions={"contract": False})
    assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")


@pytest.mark.parametrize("range_id", list(STEPS))
def test_an_empty_period_has_its_steps_and_no_line(watch: Watch, range_id: str) -> None:
    now = _at(watch, 20)
    found = _read(watch, range_id)
    step, count = STEPS[range_id]
    assert (found["range"], found["step"], len(found["times"])) == (range_id, step, count)
    assert found["times"][1] - found["times"][0] == step
    assert found["times"][-1] <= now.timestamp() < found["times"][-1] + step  # the last step holds the hub's clock
    assert (found["lines"], found["held"], found["scarcest"], found["next_after"]) == ([], 0, None, None)
    assert found["free"] is None  # no word from GitHub: no figure, never 0
    # a pass confirms it: no identity has a live window
    assert (found["kept"], found["overview"]) == (
        _kept("none", watch.now(), watch.now() + quota.KEPT_FOR, watch.now()),
        {"identities": [], "more": False},
    )
    assert count <= quota.MAX_STEPS


def test_the_day_is_the_default(watch: Watch) -> None:
    assert _read(watch)["range"] == "24h"


@pytest.mark.parametrize("range_id", list(STEPS))
def test_an_identity_at_zero_reads_as_zero_in_every_period(watch: Watch, range_id: str) -> None:
    """The reason of the order: the quota of the platform's installation was used up in every hour."""
    _at(watch, 20)
    assert report(watch, watch.shared, item(watch, 0, held={"read": 7, "background": 2})).status_code == 200
    found = _read(watch, range_id)
    line = _line(found)
    assert line["values"][-1] == 0
    assert set(line["values"][:-1]) == {None}  # nothing told the quota before
    assert (line["now"]["percent"], line["now"]["remaining"], line["now"]["limit"]) == (0, 0, 6750)
    assert (line["held"], found["held"], found["scarcest"]) == (9, 9, "installation:31")


def test_a_step_shows_its_lowest_share_and_the_scarcest_identity_is_named(watch: Watch) -> None:
    _at(watch, 11)
    report(watch, watch.shared, item(watch, 3375), item(watch, 6000, identity="account:7"))
    _at(watch, 13)
    report(watch, watch.shared, item(watch, 675, reset_in=1680), item(watch, 6000, identity="account:7"))
    found = _read(watch, "1h")
    assert [value for value in _line(found)["values"] if value is not None] == [50, 10]
    assert _line(_read(watch, "24h"))["values"][-1] == 10  # one step of five minutes: the lower one
    assert (_line(found)["now"]["percent"], found["scarcest"]) == (10, "installation:31")
    assert _line(found, "account:7")["now"]["percent"] == 88.9


def test_the_word_of_an_ended_window_is_no_consumption(watch: Watch) -> None:
    """An idle executor repeats its last word: neither the next hour of that identity nor a minute beside a live word of
    another executor shows it."""
    _at(watch, 50)
    old = item(watch, 0, reset_in=300)
    report(watch, watch.shared, old, item(watch, 6000, identity="account:7", reset_in=300))
    _at(watch, 10, hours=1)
    report(watch, watch.shared, old)
    line = _line(_read(watch, "1h"))
    assert line["values"][-1] is None
    assert line["now"] is None
    other, _ = watch.fleet.platform_device()
    watch.desk.online(other)
    report(watch, other, item(watch, 5400))
    report(watch, watch.shared, old)
    line = _line(_read(watch, "1h"))
    assert (line["values"][-1], line["now"]["percent"]) == (80, 80)


def test_an_identity_of_the_hub_takes_the_value_of_its_hour(watch: Watch) -> None:
    """`store.record_hub` writes no minutes: each step of the hour has the hour's value."""
    now = _at(watch, 20)
    _hour(watch, "app:6080269", now, 2500, held=3)
    line = _line(_read(watch, "1h"), "app:6080269")
    assert (line["values"][-21:], line["values"][-22]) == ([50] * 21, None)
    assert (line["held"], line["now"]) == (3, None)
    assert _line(_read(watch, "7d"), "app:6080269")["values"][-1] == 50


def test_an_hour_only_the_hub_asked_in_takes_the_value_of_the_hour_beside_hours_with_minutes(watch: Watch) -> None:
    """One identity with both: the App's bucket an executor reports in one hour and the hub alone in another."""
    now = _at(watch, 20)
    _hour(watch, "installation:31", now, 2500, held=3)
    _at(watch, 20, hours=1)
    report(watch, watch.shared, item(watch, 675, held={"read": 2}))
    line = _line(_read(watch, "5h"))
    # the hour before by the hour, all twelve steps; this hour by its minutes, the one step with a word
    assert line["values"][-17:] == [50] * 12 + [None] * 4 + [10]
    assert (set(line["values"][:-17]), line["held"]) == ({None}, 5)


def test_an_hour_whose_minutes_lie_before_the_window_is_not_filled_from_the_hour(watch: Watch) -> None:
    _at(watch, 5)
    report(watch, watch.shared, item(watch, 0, reset_in=600), item(watch, 6000, identity="account:7"))
    _at(watch, 30, hours=1)
    report(watch, watch.shared, item(watch, 6000, identity="account:7"))
    found = _read(watch, "1h")  # begins in the hour whose only minute is before it
    assert [line["identity"] for line in found["lines"]] == ["account:7"]
    assert [value for value in found["lines"][0]["values"] if value is not None] == [88.9]


@pytest.mark.parametrize("together", [False, True])
def test_a_quota_used_up_stays_zero_when_the_limit_rises_in_the_hour(watch: Watch, together: bool) -> None:
    """0 of 5000 left, then 900 of 6000: the later word used more and has requests left, the hour was at zero."""
    _at(watch, 20)
    words = [{**item(watch, 0), "limit": 5000}, {**item(watch, 900), "limit": 6000}]
    for sent in [words] if together else [[word] for word in words]:
        report(watch, watch.shared, *sent)
    kept = watch.desk.rows("SELECT rate_limit, remaining_min, share_min FROM hub.github_budget_hour")
    assert kept == [(6000, 900, 0.0)]  # the capacity view keeps its one word
    for range_id in ("7d", "30d", "90d"):
        assert _line(_read(watch, range_id))["values"][-1] == 0


def test_an_hour_from_before_the_share_counts_with_its_kept_word(watch: Watch) -> None:
    now = _at(watch, 20)
    _hour(watch, "installation:31", now, 0)  # as the hub before the migration wrote it: no `share_min`
    report(watch, watch.shared, {**item(watch, 900), "limit": 6000})
    assert watch.desk.rows("SELECT rate_limit, remaining_min, share_min FROM hub.github_budget_hour") == [
        (6000, 900, 0.0)
    ]


def test_every_identity_is_on_a_page(watch: Watch) -> None:
    """However many others are at zero, a line and its holds are on the next page (Review 2 of 833161d6), and the pages
    follow each other in the one order by name."""
    now = _at(watch, 30)
    others = [f"account:{number}" for number in range(10, 10 + quota.PAGE)]
    for identity in others:
        _hour(watch, identity, now, 0)
    _hour(watch, "account:9", now, 5000, live=False)  # neither a word nor a hold: no place on a page
    report(watch, watch.shared, item(watch, 675, held={"read": 5}))
    for range_id in STEPS:
        first = _read(watch, range_id)
        assert _order(first["lines"]) == ["installation:31", *others[:-1]]
        assert (first["held"], first["next_after"].partition(".")[2]) == (5, str(quota.PAGE))
        second = _read(watch, range_id, after=first["next_after"], to=first["to"])
        assert (_order(second["lines"]), second["next_after"]) == (others[-1:], None), range_id
        # the figures of all, also from another page
        for name, value in (("held", 5), ("scarcest", "installation:31"), ("overview", first["overview"])):
            assert (first[name], second[name]) == (value, value), name
        assert _line(first)["values"][-1] == 10


def test_a_step_that_begins_between_two_pages_moves_no_page(watch: Watch) -> None:
    """The second page has the window of the first, its zero and its holds (Review 2 of 94e62fb3)."""
    now = _at(watch, 20)
    for number in range(10, 10 + quota.PAGE):
        _hour(watch, f"app:{number}", now, 5000)
    report(watch, watch.shared, item(watch, 0, identity="account:7", held={"read": 5}))
    _at(watch, 19, hours=1)
    first = _read(watch, "1h")
    assert (first["times"][0], first["held"]) == (int(now.timestamp()) // 60 * 60, 5)  # the zero is in its first minute
    _at(watch, 20)
    report(watch, watch.shared, item(watch, 3000, identity="account:7", held={"read": 2}))
    second = _read(watch, "1h", after=first["next_after"], to=first["to"])
    assert (second["times"], second["held"]) == (first["times"], 5)
    line = _line(second, "account:7")
    assert (line["values"][0], line["values"][-1], line["held"]) == (0, None, 5)
    # without `to` a page has the last window its order was found for: the pass before the second page found it again
    assert _read(watch, "1h", after=first["next_after"])["times"][0] == first["times"][0] + 60


@pytest.mark.parametrize("later", [3, 7200])
def test_an_answer_has_the_window_its_identities_were_found_for(watch: Watch, later: int) -> None:
    """Sixteen accounts whose sole minute is the first one of the window, and the next window begins before the next
    pass or the job stands still (finding 1 of Review 2 of c1d19304): each still has its value in the window of the
    answer, so no line and no row is one the period does not show. The next pass takes them away."""
    key = "key:" + "a" * 32
    _at(watch, 0)
    accounts = [f"account:{number}" for number in range(10, 10 + quota.PAGE)]
    report(watch, watch.shared, *(item(watch, 0, identity=identity, reset_in=600) for identity in accounts))
    _at(watch, 59)
    watch.hub.clock.advance(53)  # two seconds before the hour ends
    report(watch, watch.shared, item(watch, 675, identity=key))
    jobs.keep_quota(watch.hub)
    before = _quota(watch, range="1h")
    end = before["times"][-1] + 60
    watch.hub.clock.advance(later)
    assert watch.now().timestamp() >= end  # the step of the hub's clock is no longer the last one of the window
    found = _quota(watch, range="1h")
    following = _quota(watch, range="1h", after=found["next_after"], to=found["to"])
    for page in (found, following):
        assert [page[name] for name in ("from", "to", "times", "held")] == [
            before[name] for name in ("from", "to", "times", "held")
        ]
        assert all(set(line["values"]) != {None} or line["held"] for line in page["lines"])
        assert _order(page["overview"]["identities"]) == [key, *accounts][: quota.OVERVIEW]
    assert (_order(found["lines"]), _order(following["lines"])) == (accounts, [key])
    assert [line["values"][0] for line in found["lines"]] == [0] * quota.PAGE
    for sort, listed in (("scarcest", [key, *accounts]), ("name", [*accounts, key])):
        assert _order(_identities(watch, range="1h", sort=sort)["identities"]) == listed
    jobs.keep_quota(watch.hub)
    left = [key] if later < 60 else []
    found = _quota(watch, range="1h")
    assert (_order(found["lines"]), _order(found["overview"]["identities"])) == (left, left)
    assert _order(_identities(watch, range="1h")["identities"]) == left
    assert found["times"][-1] <= watch.now().timestamp() < found["times"][-1] + 60


def test_a_word_after_the_pass_takes_no_line_its_value(watch: Watch) -> None:
    """The hour is told by the hub's own word until a live minute of an executor tells it; one after the window of the
    answer does not."""
    _at(watch, 20)
    watch.hub.clock.advance(53)
    _hub(watch, 3375)
    jobs.keep_quota(watch.hub)
    before = _line(_quota(watch, range="1h"))["values"]
    assert before[-21:] == [50] * 21
    watch.hub.clock.advance(4)
    report(watch, watch.shared, item(watch, 675))
    assert _line(_quota(watch, range="1h"))["values"] == before
    assert [value for value in _line(_read(watch, "1h"))["values"] if value is not None] == [10]


def test_a_page_follows_in_each_window_its_order_was_found_for_and_in_no_other(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(quota, "PAGE", 1)
    now = _at(watch, 20)
    for number in (7, 8):
        _hour(watch, f"account:{number}", now, 2500)
    first = _read(watch, "1h")
    watch.hub.clock.advance(120)
    newest = _read(watch, "1h")
    assert newest["next_after"] == first["next_after"]  # a pass that found the same order wrote none
    assert newest["times"][0] == first["times"][0] + 120
    watch.hub.clock.advance(120)  # and no pass since
    for page in (first, newest):
        found = _quota(watch, range="1h", after=first["next_after"], to=page["to"])
        assert (found["times"], _order(found["lines"])) == (page["times"], ["account:8"])
    assert _quota(watch, range="1h", after=first["next_after"])["times"] == newest["times"]
    ends = {"before the first pass": (first, -60), "after the last one": (newest, 60)}
    for name, (page, seconds) in ends.items():
        query = {"range": "1h", "after": first["next_after"]}
        query["to"] = format_time(parse_time(page["to"]) + timedelta(seconds=seconds))
        refused = admin(watch).browser.get(QUOTA, params=query)
        assert (refused.status_code, refused.json()["detail"]) == (400, {"pointers": ["/to"]}), name


def test_a_page_that_follows_none_is_refused(watch: Watch) -> None:
    to = _read(watch, "1h")["to"]
    for query in (
        {"after": "Bob"},
        {"after": "account:7"},  # an identity names no place in an order
        {"after": "7"},
        {"to": "now"},
        {"to": to.replace(":00.000Z", ":00.001Z")},
        {"to": format_time(parse_time(to) - timedelta(seconds=30))},
        {"to": format_time(parse_time(to) + timedelta(seconds=60))},
        {"to": format_time(parse_time(to) - timedelta(minutes=61))},
        {"to": "0001-01-01T00:00:00.000Z"},
    ):
        refused = admin(watch).browser.get(QUOTA, params={"range": "1h", **query}, extensions={"contract": False})
        assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid"), query
    for query in ({"after": "account:7"}, {"sort": "used"}):
        refused = admin(watch).browser.get(IDENTITIES, params=query, extensions={"contract": False})
        assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid"), query


def test_the_held_requests_of_all_are_the_sum_of_the_lines(watch: Watch) -> None:
    """Over hours the window cuts, whole ones and the newest, the hub's own holds beside the executors'."""
    for minute, hours in ((10, 0), (50, 0), (10, 1), (30, 2), (20, 1)):
        _at(watch, minute, hours=hours)
        report(watch, watch.shared, item(watch, 3000, held={"read": 1}), item(watch, 9, identity="key:" + "a" * 32))
        _hub(watch, 2900, held=10)
    for range_id in STEPS:
        found = _read(watch, range_id)
        assert found["held"] == sum(line["held"] for line in found["lines"]) > 0, range_id


def test_only_the_identities_the_period_shows_are_in_its_rows(watch: Watch) -> None:
    """Sixteen accounts whose only minute lies before the window, in the hour it begins in: neither the chart, the ten
    rows nor the full list has them, and none of the three loses a place to them (finding 3 of Review 2 of
    f3f3fc09)."""
    key = "key:" + "a" * 32
    _at(watch, 5)
    gone = [item(watch, 0, identity=f"account:{number}", reset_in=600) for number in range(10, 10 + quota.PAGE)]
    report(watch, watch.shared, *gone)
    _at(watch, 30, hours=1)
    report(watch, watch.shared, item(watch, 0, identity=key))
    found = _read(watch, "1h")
    assert (_order(found["lines"]), found["next_after"], found["lines"][0]["values"][-1]) == ([key], None, 0)
    assert (_order(found["overview"]["identities"]), found["overview"]["more"]) == ([key], False)
    for sort in ("scarcest", "name"):
        assert _order(_identities(watch, range="1h", sort=sort)["identities"]) == [key]
        # a period that reaches back to them has all
        assert len(_identities(watch, range="5h", sort=sort)["identities"]) == quota.PAGE + 1


@pytest.mark.parametrize("range_id", list(STEPS))
def test_the_rows_are_the_lines_of_the_chart_in_every_period(watch: Watch, range_id: str) -> None:
    """Each kind of hour a period may or may not show: the newest hour tells nothing by the minute and the one before it
    does, only holds, only the hub's word, an hour as a whole, and one long ago."""
    now = _at(watch, 50)
    old = item(watch, 0, reset_in=900)
    report(watch, watch.shared, old, item(watch, 3000, identity="account:7"))
    _at(watch, 10, hours=1)
    # its window touched this hour and ended before this word: the hour counts it, no minute does
    report(watch, watch.shared, {**old, "counted": {**old["counted"], "read": 1}})
    report(watch, watch.shared, item(watch, 9, identity="account:8", reset_in=-900, held={"read": 2}))
    for hours in range(1, 30, 7):
        _hour(watch, f"app:{hours}", now - timedelta(hours=hours), 2500)
    _hour(watch, "app:99", now - timedelta(hours=2), 5000, live=False)  # neither a word nor a hold
    for minute, hours in ((49, 0), (51, 0), (10, 3), (30, 20), (20, 3)):
        _at(watch, minute, hours=hours)
        found = _read(watch, range_id)
        assert found["next_after"] is None
        shown = [line["identity"] for line in found["lines"]]
        assert all(set(line["values"]) != {None} or line["held"] for line in found["lines"]), (minute, shown)
        assert _order(_identities(watch, range=range_id, sort="name")["identities"]) == shown
        # and none is left out: what every hour and minute kept would show, read for all identities at once
        start, end, step = quota.window(range_id, watch.now())
        names = [str(row[0]) for row in watch.desk.rows("SELECT DISTINCT identity FROM hub.github_budget_hour")]
        with watch.hub.pool.connection() as connection:
            if step < quota.HOUR_S:
                steps = quota._by_minutes(connection, names, start, end, step)
            else:
                steps = quota._steps(connection, quota.HOURS, names, start=start, end=end, step=step)
        assert sorted(name for name, one in steps.items() if one.shares or one.held_sum) == sorted(shown)


def _pages(watch: Watch, path: str, range_id: str, change: Callable[[], object], sort: str = "name") -> list[str]:
    """Every identity of a whole read in the order it came, `change` and a pass of the job after each page."""
    params = {"range": range_id} if path == QUOTA else {"range": range_id, "sort": sort}
    listed: list[str] = []
    while True:
        answer = admin(watch).browser.get(path, params=params)
        assert answer.status_code == 200, answer.text
        found = answer.json()
        listed += _order(found["lines"] if path == QUOTA else found["identities"])
        if found["next_after"] is None:
            return listed
        params["after"] = found["next_after"]
        if path == QUOTA:
            params["to"] = found["to"]
        change()
        jobs.keep_quota(watch.hub)


@pytest.mark.parametrize(("path", "sort"), [(QUOTA, "name"), (IDENTITIES, "name"), (IDENTITIES, "scarcest")])
@pytest.mark.parametrize("change", ["order", "name", "member"])
def test_no_page_loses_or_doubles_an_identity_whatever_changes_between_them(
    watch: Watch, monkeypatch: pytest.MonkeyPatch, path: str, sort: str, change: str
) -> None:
    """The pages of one read are of the order its first page was of, over more than one pass of the job (finding 2 of
    Review 2 of f3f3fc09): the shares turn round, a login changes and an identity joins between them."""
    monkeypatch.setattr(quota, "PAGE", 3)
    monkeypatch.setattr(quota, "ROWS", 3)
    _at(watch, 20)
    numbers = list(range(10, 20))
    report(watch, watch.shared, *(item(watch, 100 * n, identity=f"account:{n}") for n in numbers))
    jobs.keep_quota(watch.hub)
    before = [f"account:{n}" for n in numbers]
    passes = 0

    def changed() -> None:
        nonlocal passes
        passes += 1
        watch.hub.clock.advance(10)
        if change == "order":  # the least left becomes the most used and the last the first
            turned = [item(watch, 1000 - 50 * n - passes, identity=f"account:{n}") for n in numbers]
            report(watch, watch.shared, *turned)
        elif change == "name":  # from the end of the unnamed ones to the start of the named, and the other way round
            _pull(watch, passes, 20 - passes, f"a{passes}")
            _pull(watch, 100 + passes, 9 + passes, f"z{passes}")
        else:
            report(watch, watch.shared, item(watch, 1, identity=f"account:{passes}"))

    assert _pages(watch, path, "24h", changed, sort) == before
    assert passes == 3
    after = _pages(watch, path, "24h", lambda: None, sort)
    # the next read has what changed: the names do not move the scarcest, nor the shares the order by name
    unmoved = (sort, change) in (("name", "order"), ("scarcest", "name"))
    assert (sorted(set(after) & set(before)), after == before) == (before, unmoved)


@pytest.mark.parametrize("path", [QUOTA, IDENTITIES])
def test_an_order_is_kept_for_the_reads_that_began_with_it_and_then_removed(
    watch: Watch, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    monkeypatch.setattr(quota, "PAGE", 1)
    monkeypatch.setattr(quota, "ROWS", 1)
    monkeypatch.setattr(quota, "SLICES_REMOVED", 5)  # twelve slices of one order: in several statements
    generations = "SELECT count(*) FROM hub.github_quota_order"
    slices = "SELECT count(DISTINCT generation) FROM hub.github_quota_page"
    _at(watch, 5)

    def words(first: int, second: int) -> None:
        report(watch, watch.shared, item(watch, first, identity="account:7"), item(watch, second, identity="account:8"))
        jobs.keep_quota(watch.hub)

    words(1, 2)
    begun = admin(watch).browser.get(path).json()
    # a pass that finds the same order writes none, however often and whatever the shares are
    for left in range(3, 6):
        watch.hub.clock.advance(10)
        words(1, left)
    assert (watch.desk.rows(generations), watch.desk.rows(slices)) == ([(1,)], [(1,)])
    watch.hub.clock.advance(10)
    words(1, 0)
    assert (watch.desk.rows(generations), watch.desk.rows(slices)) == ([(2,)], [(2,)])
    query = {"after": begun["next_after"], **({"to": begun["to"]} if path == QUOTA else {})}
    watch.hub.clock.advance(quota.GENERATION_KEPT.total_seconds())
    words(1, 0)  # again: an executor's word older than two minutes is none, and without one the order changes
    assert admin(watch).browser.get(path, params=query).status_code == 200
    watch.hub.clock.advance(1)
    jobs.keep_quota(watch.hub)
    refused = admin(watch).browser.get(path, params=query)
    assert (refused.status_code, refused.json()["error"]) == (409, "conflict")
    assert (watch.desk.rows(generations), watch.desk.rows(slices)) == ([(1,)], [(1,)])
    assert admin(watch).browser.get(path).status_code == 200


@pytest.mark.parametrize("path", [QUOTA, IDENTITIES])
@pytest.mark.parametrize("step", ["_kept", "_generation"])
def test_a_pass_that_ends_within_a_request_changes_nothing_of_its_answer(
    watch: Watch, monkeypatch: pytest.MonkeyPatch, path: str, step: str
) -> None:
    """The headline, its state, the order and the rows are of one pass (finding 4 of Review 2 of f3f3fc09): here the
    first live window and a further identity come while a request reads, after its state or after its order."""
    now = _at(watch, 20)
    _hour(watch, "account:9", now, 0)
    jobs.keep_quota(watch.hub)
    before = admin(watch).browser.get(path).json()
    assert before["kept"]["state"] == "none"
    original = getattr(quota, step)
    passes: list[int] = []

    def slow(*args: Any) -> Any:
        found = original(*args)
        if not passes:
            passes.append(1)
            _hub(watch, 0)
            jobs.keep_quota(watch.hub)
        return found

    monkeypatch.setattr(quota, step, slow)
    assert admin(watch).browser.get(path).json() == before
    after = admin(watch).browser.get(path).json()
    assert (after["kept"]["state"], passes) == ("current", [1])
    assert after != before


def test_the_scarcest_identity_is_the_one_with_less_left_before_rounding(watch: Watch) -> None:
    _at(watch, 20)
    report(watch, watch.shared, item(watch, 2, identity="account:7"), item(watch, 1, identity="account:8"))
    found = _read(watch, "1h")
    assert [_line(found, name)["now"]["percent"] for name in ("account:7", "account:8")] == [0.1, 0.1]
    assert found["scarcest"] == "account:8"


def test_a_word_repeated_after_its_reset_is_no_zero_of_the_new_window(watch: Watch) -> None:
    """The reset lies within the hour, so the hour rightly keeps the 0 before it; only the minutes tell them apart."""
    _at(watch, 20)
    used_up = item(watch, 0, reset_in=600)
    report(watch, watch.shared, used_up)
    _at(watch, 35)
    report(watch, watch.shared, used_up)  # an idle executor's last word, five minutes after its reset
    for range_id, at in (("1h", -16), ("5h", -4), ("24h", -4)):
        line = _line(_read(watch, range_id))
        assert [index for index, value in enumerate(line["values"]) if value is not None] == [len(line["values"]) + at]
        assert (line["values"][at], line["now"]) == (0, None)


def test_a_minute_from_before_its_share_reads_as_before(watch: Watch) -> None:
    now = _at(watch, 20)
    _hour(watch, "installation:31", now, 4000)
    watch.desk.execute(
        "INSERT INTO hub.github_budget_count (identity, resource, minute, rate_limit, remaining_min)"
        " VALUES ('installation:31', 'core', %s, 5000, 0)",
        now.replace(second=0),
    )
    assert _line(_read(watch, "1h"))["values"][-1] == 80  # never more used than the word of its hour


@pytest.mark.parametrize(("then", "limit"), [(4900, 5000), (100, 5000), (900, 6000)])
def test_a_minute_from_before_its_share_keeps_its_zero_when_a_new_word_reaches_it(
    watch: Watch, then: int, limit: int
) -> None:
    """The hub before the migration wrote 0 of 5,000; a report after the reset in the same minute never lifts it, and an
    idle executor's word of an ended window after that changes nothing."""
    _at(watch, 20)
    old = {**item(watch, 0, reset_in=20), "limit": 5000}
    report(watch, watch.shared, old)
    watch.desk.execute("UPDATE hub.github_budget_hour SET share_min = NULL")
    watch.desk.execute("UPDATE hub.github_budget_count SET share_min = NULL, limit_live = NULL")
    for range_id in STEPS:
        assert _line(_read(watch, range_id))["values"][-1] == 0
    watch.hub.clock.advance(30)
    report(watch, watch.shared, {**item(watch, then), "limit": limit})  # 900 of 6,000 left: more used than the zero
    report(watch, watch.shared, old)
    assert watch.desk.rows("SELECT count(*), bool_or(limit_live) FROM hub.github_budget_count") == [(1, None)]
    for range_id in STEPS:
        assert _line(_read(watch, range_id))["values"][-1] == 0, range_id


def test_a_later_word_lowers_a_minute_from_before_its_share(watch: Watch) -> None:
    now = _at(watch, 20)
    _hour(watch, "installation:31", now, 4000)
    watch.desk.execute(
        "INSERT INTO hub.github_budget_count (identity, resource, minute, rate_limit, remaining_min)"
        " VALUES ('installation:31', 'core', %s, 5000, 4000)",
        now.replace(second=0),
    )
    report(watch, watch.shared, {**item(watch, 500), "limit": 5000})
    assert _line(_read(watch, "1h"))["values"][-1] == 10


@pytest.mark.parametrize("together", [True, False])
def test_a_quota_used_up_reads_as_zero_when_the_limit_falls_in_the_hour(watch: Watch, together: bool) -> None:
    """900 of 6000 left, then 0 of 5000 before the same reset: the kept report names the word with the most used and
    beside it the lowest share (to-do of Review 2 of 94e62fb3)."""
    _at(watch, 20)
    words = [{**item(watch, 900), "limit": 6000}, {**item(watch, 0), "limit": 5000}]
    for sent in [words] if together else [[word] for word in words]:
        report(watch, watch.shared, *sent)
    kept = watch.desk.rows("SELECT rate_limit, remaining_min, share_min FROM hub.github_budget_hour")
    assert kept == [(6000, 900, 0.0)]
    for range_id in STEPS:
        assert _line(_read(watch, range_id))["values"][-1] == 0, range_id


def test_an_idle_reporter_that_repeats_a_lower_share_keeps_no_more_reports(watch: Watch) -> None:
    """The kept reports grow with use, not with time (ADR-1914 section 2b)."""
    _at(watch, 20)
    low = {**item(watch, 100), "limit": 5000}
    report(watch, watch.shared, low, {**item(watch, 900), "limit": 6000})
    kept = "SELECT count(*) FROM hub.github_budget_report"
    for _ in range(2):
        watch.hub.clock.advance(10)
        test_github_budgets.report(watch, watch.shared, low)
        assert watch.desk.rows(kept) == [(0,)]
    # a lower one is kept, with its share after the nine figures the hub code before it reads
    test_github_budgets.report(watch, watch.shared, {**low, "remaining": 50})
    figures = "SELECT budgets -> 0 -> 6 -> 9, budgets -> 0 -> 2 FROM hub.github_budget_report"
    assert watch.desk.rows(figures) == [(0.01, 6000)]


@pytest.mark.parametrize("low_first", [True, False])
def test_the_next_hour_keeps_the_zero_whichever_idle_reporter_tells_first(watch: Watch, low_first: bool) -> None:
    """Two idle reporters of one device repeat words of one window that spans two hours, 0 of 5,000 and 900 of 6,000:
    the first report of the new hour hides no lower share of the second (to-do of Review 2 of 15c18cbb)."""
    _at(watch, 40)
    words = [{**item(watch, 0, reset_in=2400), "limit": 5000}, {**item(watch, 900, reset_in=2400), "limit": 6000}]
    report(watch, watch.shared, *words)
    _at(watch, 5, hours=1)
    kept = "SELECT rate_limit, remaining_min, share_min FROM hub.github_budget_hour ORDER BY hour"
    for word in words if low_first else reversed(words):
        report(watch, watch.shared, word)
    assert watch.desk.rows(kept) == [(6000, 900, 0.0), (6000, 900, 0.0)]
    for word in words:  # the hour has both: neither is kept again
        test_github_budgets.report(watch, watch.shared, word)
    assert watch.desk.rows("SELECT count(*) FROM hub.github_budget_report") == [(0,)]
    for range_id in STEPS:
        assert _line(_read(watch, range_id))["values"][-1] == 0, range_id


def test_the_lower_share_of_an_ended_window_is_not_carried(watch: Watch) -> None:
    _at(watch, 20)
    old = {**item(watch, 0, reset_in=20), "limit": 5000}
    report(watch, watch.shared, item(watch, 3375))
    watch.hub.clock.advance(30)
    report(watch, watch.shared, {**old, "counted": {**old["counted"], "read": 1}})
    assert watch.desk.rows("SELECT share_min FROM hub.github_budget_hour") == [(0.5,)]


def test_no_request_computes_a_figure_or_an_order_of_the_identities(watch: Watch) -> None:
    """The held requests, the scarcest identity, each identity's current figure and the order are kept (Review 2 of
    d05e1ddc and of #3813): the request answers what the job and the totals hold, and reads the hours of its page
    alone."""
    _at(watch, 20)
    report(watch, watch.shared, item(watch, 675, held={"read": 5}))
    assert _read(watch, "24h")["scarcest"] == "installation:31"
    watch.desk.execute("UPDATE hub.github_held_total SET held = held + 100")
    watch.desk.execute("UPDATE hub.github_quota_scarcest SET identity = 'account:7'")
    for range_id, held in (("24h", 105), ("7d", 105)):
        found = admin(watch).browser.get(QUOTA, params={"range": range_id}).json()
        assert (found["held"], found["scarcest"], _line(found)["held"]) == (held, "account:7", 5)
    _hour(watch, "account:8", watch.now(), 0)
    assert _order(_read(watch, "24h")["overview"]["identities"]) == ["installation:31", "account:8"]
    watch.desk.execute("UPDATE hub.github_budget_word SET remaining = 5")
    watch.desk.execute("UPDATE hub.github_quota_row SET account = 'kept'")
    watch.desk.execute(
        "UPDATE hub.github_quota_row SET rate_limit = 9, remaining = 1, reset_at = %s, free_percent = k.percent"
        " FROM (VALUES ('account:8', 45.6), ('installation:31', 12.3)) AS k(identity, percent)"
        " WHERE github_quota_row.identity = k.identity",
        watch.now() + timedelta(minutes=5),
    )
    # the hub writes these two anew and never changes a row of them
    watch.desk.execute("DELETE FROM hub.github_quota_page WHERE sort = 'scarcest'")
    watch.desk.execute(
        "INSERT INTO hub.github_quota_page (resource, generation, range_id, sort, page, identities)"
        " SELECT resource, generation, range_id, 'scarcest', page, '{account:8,installation:31}'"
        " FROM hub.github_quota_page WHERE sort = 'name'"
    )
    until = watch.now() + timedelta(seconds=7)
    watch.desk.execute("DELETE FROM hub.github_quota_phase WHERE state = 'current'")
    watch.desk.execute(
        "INSERT INTO hub.github_quota_phase (resource, state, ends_at) VALUES ('core', 'current', %s)", until
    )
    found = admin(watch).browser.get(QUOTA).json()
    rows = [(row["identity"], row["account"], row["now"]["percent"]) for row in found["overview"]["identities"]]
    assert rows == [("account:8", "kept", 45.6), ("installation:31", "kept", 12.3)]
    assert (_line(found)["now"]["percent"], _line(found)["account"]) == (12.3, "kept")
    assert _identities(watch)["identities"] == found["overview"]["identities"]
    # the state is one the job kept with its end, and the request selects it by the clock
    assert found["kept"] == _kept("current", watch.now(), until, watch.now())
    watch.hub.clock.advance(7)
    assert _quota(watch)["kept"]["state"] == "behind"  # the next one kept here


def test_the_scarcest_identity_lasts_until_its_reset(watch: Watch) -> None:
    kept = "SELECT identity, reset_at IS NULL FROM hub.github_quota_scarcest"
    _at(watch, 5)
    report(watch, watch.shared, item(watch, 0, reset_in=60), item(watch, 6000, identity="account:7", reset_in=300))
    assert _read(watch, "1h")["scarcest"] == "installation:31"
    watch.hub.clock.advance(70)
    assert admin(watch).browser.get(QUOTA).json()["scarcest"] is None  # before the next pass of the job
    report(watch, watch.shared, item(watch, 6000, identity="account:7", reset_in=230))
    assert _read(watch, "1h")["scarcest"] == "account:7"
    watch.hub.clock.advance(300)
    assert _read(watch, "1h")["scarcest"] is None
    assert watch.desk.rows(kept) == [(None, True)]


def test_the_rows_come_scarcest_first_and_those_without_a_live_window_last(watch: Watch) -> None:
    """The order of the overview and of the full list is the database's: the share before its rounding, of equal ones
    the first identity, which is also the hub's `scarcest`; by name on request."""
    now = _at(watch, 20)
    _hour(watch, "account:1", now, 0)  # an hour at zero, but no live window: no share now
    _hour(watch, "account:2", now, 2500)
    report(
        watch,
        watch.shared,
        item(watch, 6000, identity="account:30"),
        item(watch, 2, identity="account:7"),
        item(watch, 1, identity="account:8"),
        item(watch, 6000, identity="account:3"),
        item(watch, 6750),
    )
    expected = ["account:8", "account:7", "account:3", "account:30", "installation:31", "account:1", "account:2"]
    found = _read(watch, "1h")
    assert (_order(found["overview"]["identities"]), found["overview"]["more"]) == (expected, False)
    assert (found["scarcest"], found["kept"]["state"]) == ("account:8", "current")
    every = _identities(watch, range="1h")
    assert (every["sort"], every["identities"]) == ("scarcest", found["overview"]["identities"])
    assert (every["kept"], every["next_after"]) == (found["kept"], None)
    assert [row["now"] is None for row in every["identities"]] == [False] * 5 + [True] * 2
    # by name, as the chart's lines
    named = _identities(watch, range="1h", sort="name")
    assert _order(named["identities"]) == _order(found["lines"])
    assert named["identities"] == [{key: line[key] for key in named["identities"][0]} for line in found["lines"]]


def test_the_overview_has_ten_rows_and_the_full_list_every_one(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """Over the pages of the full list no identity is missing or twice, in either order, and a page tells of which pass
    its order is."""
    _at(watch, 20)
    numbers = range(10, 10 + quota.OVERVIEW + 5)
    report(watch, watch.shared, *(item(watch, 6750 - n % 4, identity=f"account:{n}") for n in numbers))
    monkeypatch.setattr(quota, "ROWS", 4)
    scarce = sorted((f"account:{n}" for n in numbers), key=lambda name: (-(int(name[8:]) % 4), name))
    found = _read(watch, "24h")
    assert (_order(found["overview"]["identities"]), found["overview"]["more"]) == (scarce[: quota.OVERVIEW], True)
    for sort, expected in (("scarcest", scarce), ("name", sorted(scarce))):
        pages = [_identities(watch, sort=sort)]
        while pages[-1]["next_after"] is not None:
            pages.append(_identities(watch, sort=sort, after=pages[-1]["next_after"]))
        assert [len(page["identities"]) for page in pages] == [4, 4, 4, 3]
        assert [name for page in pages for name in _order(page["identities"])] == expected
        assert all(page["kept"] == found["kept"] for page in pages)


def test_the_rows_are_those_of_the_period(watch: Watch) -> None:
    now = _at(watch, 20)
    _hour(watch, "account:7", now - timedelta(days=3), 0)
    _hour(watch, "account:8", now - timedelta(days=95), 0)
    _hour(watch, "account:9", now, 5000)
    assert _order(_read(watch, "24h")["overview"]["identities"]) == ["account:9"]
    assert _order(_identities(watch)["identities"]) == ["account:9"]  # the last day is the default
    for range_id in ("7d", "30d", "90d"):
        assert _order(_identities(watch, range=range_id)["identities"]) == ["account:7", "account:9"], range_id


def test_a_pass_writes_only_the_rows_that_changed(watch: Watch) -> None:
    _at(watch, 20)
    report(watch, watch.shared, item(watch, 6000, identity="account:7"), item(watch, 6000, identity="account:8"))
    jobs.keep_quota(watch.hub)
    versions = "SELECT identity, xmin::text FROM hub.github_quota_row ORDER BY identity"
    before = watch.desk.rows(versions)
    watch.hub.clock.advance(10)
    jobs.keep_quota(watch.hub)
    assert watch.desk.rows(versions) == before
    report(watch, watch.shared, item(watch, 3375, identity="account:8"))
    jobs.keep_quota(watch.hub)
    after = watch.desk.rows(versions)
    assert (after[0], after[1] == before[1]) == (before[0], False)


def test_a_pass_goes_through_every_identity_in_chunks(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    _at(watch, 20)
    monkeypatch.setattr(quota, "CHUNK", 2)
    report(watch, watch.shared, *(item(watch, 675 * (n + 4), identity=f"account:{n}") for n in range(1, 6)))
    found = _read(watch, "1h")
    # 50, 60, 70, 80 and 90 %: a factor of every chunk
    assert (found["free"]["live"], found["free"]["percent"], found["scarcest"]) == (5, 15.1, "account:1")
    assert _order(found["overview"]["identities"]) == [f"account:{n}" for n in range(1, 6)]


@pytest.mark.parametrize(
    ("words", "shares", "percent"),
    [
        pytest.param(
            [(1000, left) for left in (402, 926, 982, 996, 999, 1000, 1000, 1000, 1000)],
            [40.2, 92.6, 98.2, 99.6, 99.9, 100, 100, 100, 100],
            36.4,
            id="the product of nine shares",
        ),
        pytest.param([(1000, 100), (15_000, 13_500)], [10, 90], 9, id="the small limit is the scarce one"),
        pytest.param([(15_000, 1500), (1000, 900)], [10, 90], 9, id="the large limit is the scarce one"),
        pytest.param([(15_000, 15_000), (5000, 0)], [100, 0], 0, id="one used up"),
        pytest.param([(1000, 402)], [40.2], 40.2, id="one alone has its own share"),
        # 60.4 % three times would be 22.0 %
        pytest.param([(10_000, 6044)] * 3, [60.4] * 3, 22.1, id="only the product is rounded"),
        pytest.param([(1000, 1)] * 3, [0.1] * 3, 0.1, id="nearly nothing is not none"),
    ],
)
def test_the_free_share_is_the_product_of_the_shares_of_the_rows(
    watch: Watch, words: list[tuple[int, int]], shares: list[float], percent: float
) -> None:
    """Each word is a limit and what is left of it: no limit weights its share, and the sums stand beside the figure."""
    _at(watch, 20)
    sent = [{**item(watch, left, identity=f"account:{n}"), "limit": limit} for n, (limit, left) in enumerate(words, 1)]
    report(watch, watch.shared, *sent)
    found = _read(watch, "1h")
    rows = {row["identity"]: row["now"]["percent"] for row in found["overview"]["identities"]}
    assert [rows[f"account:{n}"] for n in range(1, len(words) + 1)] == shares
    assert (found["free"]["percent"], found["free"]["live"]) == (percent, len(words))
    sums = (sum(limit for limit, _left in words), sum(left for _limit, left in words))
    assert (found["free"]["limit"], found["free"]["remaining"]) == sums


def test_the_product_of_very_many_shares_is_none_only_when_one_is() -> None:
    """Half of the quota left at more identities than a float can hold the product of."""
    assert 0.5**2000 == 0
    assert quota.percent(quota.product([0.5] * 2000)) == 0.1
    assert quota.percent(quota.product([0.5] * 2000 + [0.0])) == 0


def test_the_free_share_names_the_sums_the_usable_ones_and_the_reset_of_the_scarcest(watch: Watch) -> None:
    """0 of 6,750, 6,000 of 6,750 and 450 of 5,000: one is used up, so nothing is free. That one and the one below the
    hub's floor for reads (10 % half an hour before the reset) are not usable."""
    now = _at(watch, 20)
    report(
        watch,
        watch.shared,
        item(watch, 0, reset_in=1200),
        item(watch, 6000, identity="account:7"),
        {**item(watch, 450, identity="account:8"), "limit": 5000},
    )
    assert _read(watch, "1h")["free"] == {
        "limit": 18_500,
        "remaining": 6450,
        "percent": 0,
        "usable": 1,
        "live": 3,
        "reset_at": format_time(now.replace(microsecond=0) + timedelta(seconds=1200)),
    }


def test_the_free_share_counts_the_hub_s_own_word_and_no_ended_window(watch: Watch) -> None:
    """The same current figures as the rows: the word with the most used, also the hub's; a repeated word of an ended
    window is no factor, though nothing was left in it."""
    _at(watch, 20)
    report(watch, watch.shared, item(watch, 6750), item(watch, 0, identity="account:7", reset_in=60))
    _hub(watch, 3375)
    watch.hub.clock.advance(90)
    report(watch, watch.shared, {**item(watch, 0, identity="account:7"), "reset": int(watch.now().timestamp()) - 30})
    found = _read(watch, "1h")
    assert (found["free"]["percent"], found["free"]["usable"], found["free"]["live"]) == (50, 1, 1)
    assert _line(found)["now"]["percent"] == 50


def test_an_identity_the_hub_alone_uses_is_usable_while_something_is_left(watch: Watch) -> None:
    """The executors' floors are none of the hub's own clients'."""
    _at(watch, 20)
    _hub(watch, 1)
    free = _read(watch, "1h")["free"]
    assert (free["percent"], free["usable"], free["live"]) == (0.1, 1, 1)  # one request left is not none
    _hub(watch, 0)
    free = _read(watch, "1h")["free"]
    assert (free["percent"], free["usable"], free["live"]) == (0, 0, 1)


def test_the_free_share_is_kept_for_every_page_and_never_computed_by_a_request(watch: Watch) -> None:
    now = _at(watch, 30)
    for number in range(10, 10 + quota.PAGE):
        _hour(watch, f"account:{number}", now, 0)
    report(watch, watch.shared, item(watch, 675))
    first = _read(watch, "24h")
    assert (first["free"]["percent"], first["free"]["live"]) == (10, 1)
    watch.desk.execute("UPDATE hub.github_quota_scarcest SET free_percent = 77.7")
    for page in ({}, {"after": first["next_after"], "to": first["to"]}):
        found = admin(watch).browser.get(QUOTA, params=page).json()
        assert found["free"] == {**first["free"], "percent": 77.7}


def test_a_kept_figure_whose_window_ended_is_not_the_current_one(watch: Watch) -> None:
    """One window of many that ends takes the headline away until the next pass, and the answer says that this is no
    word on whether an identity has a live window: one here still has. The row of the ended window has no figure at
    once."""
    now = _at(watch, 20)
    report(watch, watch.shared, item(watch, 0, reset_in=30), item(watch, 6750, identity="account:7"))
    before = _read(watch, "1h")
    assert before["free"]["percent"] == 0
    # the first window that ends, and what the figures are from then on
    assert before["kept"] == _kept("current", now, now + timedelta(seconds=30), now, "renewing")
    watch.hub.clock.advance(29)
    assert admin(watch).browser.get(QUOTA).json()["kept"]["state"] == "current"
    watch.hub.clock.advance(1)  # the reset itself, half a minute after the pass
    found = admin(watch).browser.get(QUOTA).json()
    assert (found["scarcest"], found["free"]) == (None, None)
    assert found["kept"] == _kept("renewing", now, now + quota.KEPT_FOR, watch.now())
    rows = [(row["identity"], row["now"] is None) for row in found["overview"]["identities"]]
    assert rows == [("installation:31", True), ("account:7", False)]
    assert (_line(found)["now"], _identities(watch)["kept"]) == (None, found["kept"])
    after = _read(watch, "1h")
    assert (after["free"]["percent"], after["kept"]["state"]) == (100, "current")
    assert _order(after["overview"]["identities"]) == ["account:7", "installation:31"]


def test_a_job_that_stands_still_is_told_from_no_live_window(watch: Watch) -> None:
    now = _at(watch, 20)
    never = admin(watch).browser.get(QUOTA).json()
    assert (never["free"], never["kept"]) == (None, _kept("behind", None, None, now))  # no pass at all yet
    assert (never["lines"], never["overview"]) == ([], {"identities": [], "more": False})
    report(watch, watch.shared, item(watch, 6750))
    assert _read(watch, "1h")["kept"] == _kept("current", now, now + quota.KEPT_FOR, now)
    watch.hub.clock.advance(quota.KEPT_FOR.total_seconds() - 1)
    assert admin(watch).browser.get(QUOTA).json()["kept"]["state"] == "current"
    watch.hub.clock.advance(1)
    found = admin(watch).browser.get(QUOTA).json()
    assert (found["scarcest"], found["free"]) == (None, None)
    assert found["kept"] == _kept("behind", now, None, watch.now())
    assert _line(found)["now"]["percent"] == 100  # its window still runs: the row keeps the word the hub has
    assert _identities(watch)["kept"] == found["kept"]
    # hours later every window has ended and still no pass has said so
    watch.hub.clock.advance(7200)
    found = admin(watch).browser.get(QUOTA).json()
    assert (found["free"], found["kept"]["state"], _line(found)["now"]) == (None, "behind", None)
    # the next pass confirms that none has a live window
    assert (_read(watch, "24h")["free"], _read(watch, "24h")["kept"]["state"]) == (None, "none")
    # and writes the figure again, also where the scarcest identity stayed the same
    report(watch, watch.shared, item(watch, 6750))
    assert _read(watch, "1h")["free"]["percent"] == 100


def test_a_row_of_the_hub_before_this_one_names_no_current_figure(watch: Watch) -> None:
    """Until the first pass of this hub nothing says how long the figure of the one before holds."""
    now = _at(watch, 20)
    watch.desk.execute(
        "INSERT INTO hub.github_quota_scarcest (resource, identity, reset_at, written_at, rate_limit, remaining,"
        " free_percent, usable, live) VALUES ('core', 'account:7', %s, %s, 10, 5, 50, 1, 1)",
        now + timedelta(minutes=5),
        now,
    )
    found = _quota(watch)
    assert (found["scarcest"], found["free"], found["kept"]) == (None, None, _kept("behind", now, None, now))
    assert _read(watch)["kept"]["state"] == "none"


def test_a_row_the_hub_before_this_one_emptied_names_no_current_figure(watch: Watch) -> None:
    """While both run, the one before writes its row without the states: the answer has no figure and is none that
    fails."""
    now = _at(watch, 20)
    report(watch, watch.shared, item(watch, 6750))
    assert _read(watch)["kept"]["state"] == "current"
    watch.desk.execute("UPDATE hub.github_quota_scarcest SET identity = NULL, reset_at = NULL")
    found = _quota(watch)
    assert (found["scarcest"], found["free"], found["kept"]) == (None, None, _kept("behind", now, None, now))
    assert _identities(watch)["kept"] == found["kept"]


STEM = "20261227150750_github_quota_shares"
FREE_STEM = "20261228161000_github_quota_free"
ROWS_STEM = "20261228173500_github_quota_rows"
"""Both alter a table of `STEM`, so a hub before that migration has none of the three."""


def test_the_migration_fills_the_kept_figures_from_the_rows_before_it(hub_db: HubDatabase, tmp_path: Path) -> None:
    """The totals of the stored hours and of the last day's minutes, less a report whose fold is still to come, and each
    identity's newest hour with a word or a hold; the trigger goes on from there."""
    source = Path(migrate.__file__).with_name("migrations")
    before = tmp_path / "before"
    before.mkdir()
    for path in source.glob("*.sql"):
        if path.stem not in (STEM, FREE_STEM, ROWS_STEM):
            shutil.copy(path, before / path.name)
    count = len(migrate.load_migrations())
    assert migrate.run_migrate(hub_db.migrate_env(), directory=before) == (f"applied {count - 3}", 0)
    hours = (
        "INSERT INTO hub.github_budget_hour (identity, resource, hour, rate_limit, remaining_min, held_read,"
        " held_write, limit_live) SELECT i, 'core', date_trunc('hour', now(), 'UTC') - make_interval(hours => h),"
        " 5000, 0, r, w, v"
        " FROM (VALUES ('account:7', 2, 3, 1, true), ('account:7', 1, 0, 0, false), ('account:8', 2, 2, 0, false),"
        " ('account:9', 40, 0, 0, false)) AS x(i, h, r, w, v)"
    )
    minutes = (
        "INSERT INTO hub.github_budget_count (identity, resource, minute, rate_limit, remaining_min, held_read)"
        " SELECT i, 'core', date_trunc('hour', now(), 'UTC') - make_interval(hours => h), 5000, 0, r"
        " FROM (VALUES ('account:7', 2, 3), ('account:8', 2, 6), ('account:7', 30, 1)) AS x(i, h, r)"
    )
    waiting = (
        "INSERT INTO hub.github_budget_report (device_id, received_at, budgets) SELECT gen_random_uuid(),"
        " date_trunc('hour', now(), 'UTC') - interval '2 hours' + interval '9 seconds',"
        """ '[["account:8", "core", 5000, 0, 1, 1, [0, 0, 0, 0, 4, 0, 0, 0, 0], [], []]]'::jsonb"""
    )
    with hub_db.admin() as connection:
        connection.execute("SET session_replication_role = replica")  # the device of the report is no row here
        for statement in (hours, minutes, waiting):
            connection.execute(statement)
    assert migrate.run_migrate(hub_db.migrate_env()) == (f"applied {count}", 0)
    ago = "extract(epoch FROM date_trunc('hour', now(), 'UTC') - {0})::int / 3600"
    totals = f"SELECT seconds, {ago.format('start')}, held FROM hub.github_held_total ORDER BY 1, 2"
    newest = f"SELECT identity, {ago.format('last_hour')} FROM hub.github_quota_identity ORDER BY 1"
    with hub_db.admin() as connection:
        assert connection.execute(totals).fetchall() == [(60, 2, 5), (3600, 2, 6)]
        assert connection.execute(newest).fetchall() == [("account:7", 2), ("account:8", 2)]
        # the first pass of the job writes the rows and their order
        for table in ("row", "order", "page", "phase"):
            assert connection.execute(f"SELECT count(*) FROM hub.github_quota_{table}").fetchall() == [(0,)]
        connection.execute("UPDATE hub.github_budget_hour SET held_read = held_read + 4 WHERE identity = 'account:8'")
        connection.execute("UPDATE hub.github_budget_hour SET limit_live = true WHERE identity = 'account:7'")
        assert connection.execute(totals).fetchall() == [(60, 2, 5), (3600, 2, 10)]
        assert connection.execute(newest).fetchall() == [("account:7", 1), ("account:8", 2)]


def test_two_passes_that_add_to_the_same_totals_wait_for_each_other(migrated_db: HubDatabase) -> None:
    """The fold and the hub's meter run side by side. Each pass updates the one hour and inserts the other, so its two
    triggers write the totals of both hours in opposite orders; a pause between the triggers made that a deadlock."""
    upsert = (
        "INSERT INTO hub.github_budget_hour AS h (identity, resource, hour, rate_limit, remaining_min, held_read,"
        " limit_live) SELECT %s, 'core', t, 5000, 0, 1, true FROM unnest(%s::timestamptz[]) AS t"
        " ON CONFLICT (identity, resource, hour) DO UPDATE SET held_read = h.held_read + EXCLUDED.held_read"
    )
    hours = ["2026-12-27T10:00:00Z", "2026-12-27T11:00:00Z"]
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        owner.execute(
            "CREATE FUNCTION hub.pause() RETURNS trigger LANGUAGE plpgsql AS"
            " $$ BEGIN PERFORM pg_catalog.pg_sleep(0.5); RETURN NULL; END $$"
        )
        for identity, hour in zip(("account:1", "account:2"), hours, strict=True):
            owner.execute(upsert, (identity, [hour]))
        for name, change in (("github_budget_hour_kept_pause", "INSERT"), ("github_budget_hour_kept_rest", "UPDATE")):
            owner.execute(
                f"CREATE TRIGGER {name} AFTER {change} ON hub.github_budget_hour"
                " FOR EACH STATEMENT EXECUTE FUNCTION hub.pause()"
            )
    together = threading.Barrier(2)

    def one(identity: str) -> None:
        with migrated_db.connect(migrated_db.writer_role) as connection:
            together.wait(timeout=30)
            connection.execute(upsert, (identity, hours))

    with ThreadPoolExecutor(2) as threads:
        for ended in [threads.submit(one, identity) for identity in ("account:1", "account:2")]:
            ended.result(timeout=60)
    with migrated_db.admin() as connection:
        totals = connection.execute("SELECT held FROM hub.github_held_total ORDER BY seconds, start").fetchall()
    assert totals == [(3,), (3,)]


def _hub(watch: Watch, remaining: int, *, reset_in: int = 1800, held: int = 0, limit: int = 6750) -> None:
    """One pass of the hub's own meter over the installation the executors use as well."""
    reset = int(watch.now().timestamp()) + reset_in
    taken = hub_meter.Taken(
        "installation:31", "core", limit, remaining, reset, {"read": 1}, {"read": held}, {"read": 1}, True
    )
    with watch.hub.pool.connection() as connection, connection.transaction():
        store.record_hub(connection, [taken], watch.now())


def test_the_holds_of_the_hub_count_beside_those_of_the_executors(watch: Watch) -> None:
    _at(watch, 20)
    report(watch, watch.shared, item(watch, 3000, held={"read": 4}))
    _hub(watch, 2900, held=3)
    for range_id in STEPS:
        assert _line(_read(watch, range_id))["held"] == 7, range_id


def test_the_current_figure_is_the_word_with_the_most_used_also_the_hub_s_own(watch: Watch) -> None:
    _at(watch, 20)
    report(watch, watch.shared, item(watch, 3375))
    assert _line(_read(watch, "1h"))["now"]["remaining"] == 3375
    _hub(watch, 675)
    assert (_line(_read(watch, "1h"))["now"]["remaining"], _line(_read(watch, "1h"))["now"]["percent"]) == (675, 10)
    report(watch, watch.shared, item(watch, 0))
    assert _line(_read(watch, "1h"))["now"]["remaining"] == 0
    # the view that steers the executors never knows the hub's word (ADR-1051 section 3)
    assert watch.desk.rows("SELECT remaining FROM hub.github_budget_word") == [(0,)]


@pytest.mark.parametrize("left", [0, 3000])
def test_an_idle_executor_never_hides_the_word_of_the_hub(watch: Watch, left: int) -> None:
    """It goes on repeating the word of a window that ended hours ago; its minutes tell nothing but their holds."""
    _at(watch, 20)
    old = item(watch, left, reset_in=600)
    report(watch, watch.shared, old)
    _at(watch, 20, hours=2)
    report(watch, watch.shared, {**old, "held": {**old["held"], "read": 4}})
    _hub(watch, 0, held=3)
    for range_id, steps in (("1h", 21), ("5h", 5), ("24h", 5), ("7d", 1)):
        found = _read(watch, range_id)
        line = _line(found)
        assert line["values"][-steps:] == [0] * steps, range_id
        assert line["values"][-steps - 1] is None, range_id
        assert (line["held"], line["now"]["percent"], found["scarcest"]) == (7, 0, "installation:31"), range_id


def test_a_zero_only_an_ended_window_names_is_not_spread_over_the_hour(watch: Watch) -> None:
    """The window ends five minutes into the hour and the executor reports next after that: the hub saw nothing."""
    _at(watch, 50)
    old = item(watch, 0, reset_in=900)
    _at(watch, 10, hours=1)
    report(watch, watch.shared, {**old, "held": {**old["held"], "read": 2}})
    line = _line(_read(watch, "1h"))
    assert (set(line["values"]), line["held"]) == ({None}, 2)
    _hub(watch, 3375)  # the hub's word of the new window tells the hour, not the zero of the old one
    assert _line(_read(watch, "1h"))["values"][-11:] == [50] * 11
    assert _line(_read(watch, "7d"))["values"][-1] == 0  # the hour as a whole had it


def test_a_zero_the_hub_saw_right_before_the_reset_is_kept(watch: Watch) -> None:
    """The pass of the hub's meter comes seconds after the window of an answer it read since the last pass ended."""
    _at(watch, 50)
    old = item(watch, 0, reset_in=600)
    _at(watch, 10, hours=1)
    report(watch, watch.shared, {**old, "held": {**old["held"], "read": 2}})
    _hub(watch, 0, reset_in=-10)
    assert _line(_read(watch, "1h"))["values"][-11:] == [0] * 11


def _meter(watch: Watch) -> hub_meter.Meter:
    return hub_meter.Meter(github_calls.Calls(), wall=lambda: watch.now().timestamp())


HUB_HOURS = "SELECT rate_limit, remaining_min, share_min, hub_share_min FROM hub.github_budget_hour ORDER BY hour"


def test_a_zero_between_two_passes_of_the_meter_is_kept(watch: Watch) -> None:
    """The hub reads 0 of 5,000 and then 900 of 6,000 before its meter writes: the word is the one with the most used,
    the hour was at zero, also when the first write fails (to-do of Review 2 of 4207ff43)."""
    _at(watch, 20)
    meter, reset = _meter(watch), int(watch.now().timestamp()) + 1800
    meter.reading("installation:31", "core", limit=5000, remaining=0, reset=reset)
    meter.reading("installation:31", "core", limit=6000, remaining=900, reset=reset)
    meter.restore(meter.drain())
    assert jobs.flush_hub_meter(watch.hub, meter) == 1
    assert watch.desk.rows(HUB_HOURS) == [(6000, 900, 0.0, 0.0)]
    assert watch.desk.rows("SELECT rate_limit, remaining FROM hub.github_hub_word") == [(6000, 900)]
    assert watch.desk.rows("SELECT rate_limit FROM hub.github_limit_change") == [(6000,)]
    for range_id in STEPS:
        found = _line(_read(watch, range_id))
        assert (found["values"][-1], found["now"]["percent"]) == (0, 15), range_id
    _at(watch, 5, hours=1)
    meter.reading("installation:31", "core", limit=6000, remaining=3000, reset=reset + 3600)
    jobs.flush_hub_meter(watch.hub, meter)
    assert watch.desk.rows(HUB_HOURS)[1:] == [(6000, 3000, 0.5, 0.5)]  # written once, not carried on


def test_a_zero_right_before_the_hour_ends_is_of_that_hour(watch: Watch) -> None:
    """The window ends with the hour and the meter writes seconds after both."""
    now = _at(watch, 59)
    meter, reset = _meter(watch), int(now.timestamp()) + 55
    meter.reading("installation:31", "core", limit=5000, remaining=0, reset=reset)
    watch.hub.clock.advance(60)
    meter.reading("installation:31", "core", limit=5000, remaining=5000, reset=reset + 3600)
    jobs.flush_hub_meter(watch.hub, meter)
    assert watch.desk.rows(HUB_HOURS) == [(5000, 0, 0.0, 0.0), (5000, 5000, 1.0, 1.0)]


@pytest.mark.parametrize("later", [0, 30])
def test_a_zero_of_a_failed_write_outlives_the_word_that_replaces_it(watch: Watch, later: int) -> None:
    """The zero is the kept word itself when the first write fails, and another word replaces it before the next pass,
    in the same hour and in the next one (to-do of Review 1 of 4c847f29)."""
    now = _at(watch, 40)
    meter, reset = _meter(watch), int(now.timestamp()) + 600
    meter.reading("installation:31", "core", limit=5000, remaining=0, reset=reset)
    meter.restore(meter.drain())
    watch.hub.clock.advance(700 + later * 60)  # the window ended
    meter.reading("installation:31", "core", limit=5000, remaining=4000, reset=reset + 3600)
    meter.restore(meter.drain())
    jobs.flush_hub_meter(watch.hub, meter)
    hours = [(5000, 0, 0.0, 0.0), (5000, 4000, 0.8, 0.8)]
    assert watch.desk.rows(HUB_HOURS) == (hours if later else hours[:1])
    assert watch.desk.rows("SELECT remaining FROM hub.github_hub_word") == [(4000,)]


def test_a_failed_write_keeps_the_zero_a_raised_limit_replaces(watch: Watch) -> None:
    """The same with one live window: 900 of 6,000 shows more used than 0 of 5,000."""
    _at(watch, 20)
    meter, reset = _meter(watch), int(watch.now().timestamp()) + 1800
    meter.reading("installation:31", "core", limit=5000, remaining=0, reset=reset)
    meter.restore(meter.drain())
    meter.reading("installation:31", "core", limit=6000, remaining=900, reset=reset)
    jobs.flush_hub_meter(watch.hub, meter)
    assert watch.desk.rows(HUB_HOURS) == [(6000, 900, 0.0, 0.0)]


def test_each_hour_of_one_pass_keeps_its_own_lowest_share(watch: Watch) -> None:
    """The pass spans the change of the hour and each hour has a lower answer than the word."""
    now = _at(watch, 59)
    meter, reset = _meter(watch), int(now.timestamp()) + 1800
    meter.reading("installation:31", "core", limit=5000, remaining=0, reset=reset)
    watch.hub.clock.advance(60)
    meter.reading("installation:31", "core", limit=5000, remaining=50, reset=reset)
    meter.reading("installation:31", "core", limit=6000, remaining=900, reset=reset)
    jobs.flush_hub_meter(watch.hub, meter)
    assert watch.desk.rows(HUB_HOURS) == [(5000, 0, 0.0, 0.0), (6000, 900, 0.01, 0.01)]


def test_the_hub_s_word_moves_as_github_s_word_does(watch: Watch) -> None:
    kept = "SELECT rate_limit, remaining FROM hub.github_hub_word"
    _at(watch, 5)
    _hub(watch, 1000)
    _hub(watch, 2000)  # an older answer of the live window: less used
    assert watch.desk.rows(kept) == [(6750, 1000)]
    _hub(watch, 1250, limit=7000)  # as much used, the limit raised
    assert watch.desk.rows(kept) == [(7000, 1250)]
    _at(watch, 40)  # after the reset
    _hub(watch, 0, reset_in=-60)  # the word of the window that ended
    assert watch.desk.rows(kept) == [(7000, 1250)]
    assert _line(_read(watch, "1h"))["now"] is None
    _hub(watch, 6000)
    assert watch.desk.rows(kept) == [(6750, 6000)]


def test_the_long_periods_take_the_lowest_hour_of_a_step(watch: Watch) -> None:
    now = _at(watch, 20)
    begun = datetime.fromtimestamp(_read(watch, "90d")["times"][-2], now.tzinfo)  # a whole step of six hours
    for hour, remaining in enumerate((5000, 1, 0, 2500)):
        _hour(watch, "account:7", begun + timedelta(hours=hour), remaining, held=hour)
    _hour(watch, "account:7", begun + timedelta(hours=4), 5000, live=False)
    _hour(watch, "account:8", begun, 0, resource="graphql")  # another resource is no line
    _hour(watch, "account:9", begun - timedelta(days=91), 0)  # and neither is an hour before the window
    found = _read(watch, "90d")
    assert [line["identity"] for line in found["lines"]] == ["account:7"]
    assert (found["lines"][0]["values"][-2], found["held"]) == (0, 6)
    values = [value for value in _line(_read(watch, "7d"), "account:7")["values"] if value is not None]
    assert values == [100, 0.1, 0, 50]  # one request left is not none; an hour without a live word has no value


def test_an_hour_with_holds_alone_keeps_its_line(watch: Watch) -> None:
    now = _at(watch, 20)
    _hour(watch, "account:7", now, 5000, held=4, live=False)
    _hour(watch, "account:8", now, 5000, live=False)  # neither a word nor a hold: no line
    found = _read(watch, "7d")
    assert [(line["identity"], line["held"]) for line in found["lines"]] == [("account:7", 4)]
    assert set(found["lines"][0]["values"]) == {None}


def _repo(watch: Watch, owner_id: int, login: str) -> None:
    watch.desk.execute(
        "INSERT INTO hub.gh_repo (id, owner, owner_id, owner_login, full_name, private, fork, archived, default_ref,"
        " fact_digest, seq, as_of, written_at, source) VALUES (%s, %s, %s, %s, %s, false, false, false, 'main', %s, 1,"
        " now(), now(), 'delivery')",
        owner_id * 10,
        login,
        owner_id,
        login,
        f"{login}/repo",
        DIGEST,
    )


def _pull(watch: Watch, number: int, author_id: int, login: str) -> None:
    watch.desk.execute(
        "INSERT INTO hub.gh_pull (id, owner, repository_id, number, state, merged, draft, author_id, author_login,"
        " head_ref, head_sha, base_ref, base_sha, label_ids, labels, created_at, auto_merge, declared_switches,"
        " text_seq, text_digest, fact_digest, seq, as_of, written_at, source) VALUES (%s, 'example-org', 5, %s, 'open',"
        " false, false, %s, %s, 'work', %s, 'develop', %s, '{}', '{}', now(), false, '{}', 1, %s, %s, 1, now(), now(),"
        " 'delivery')",
        number,
        number,
        author_id,
        login,
        "a" * 40,
        "b" * 40,
        DIGEST,
        DIGEST,
    )


def test_every_identity_is_named_by_what_the_hub_knows(watch: Watch) -> None:
    now = _at(watch, 20)
    bind(watch, 100)  # the App `dfx-agent` with its installation 100 on the account 101
    watch.desk.execute(
        "UPDATE hub.github_app SET head_read_installation_id = 200, head_read_account_id = 201,"
        """ further_installations = '[{"installation_id": 300, "account_id": 301}]'"""
    )
    _repo(watch, 101, "example-org")
    _repo(watch, 201, "second-org")
    _pull(watch, 1, 7, "old-name")
    _pull(watch, 2, 7, "Example-User")  # the newest pull request names the account
    key = "key:" + "ab" * 16
    known = ["installation:100", "installation:200", "installation:300", "app:6080269", "account:7", "account:201"]
    unknown = ["installation:999", "app:5", "account:8", "account:99999999999999999999", key]
    for identity in (*unknown, *known):
        _hour(watch, identity, now, 2500)
    lines = _read(watch, "7d")["lines"]
    assert [(line["identity"], line["kind"], line["app"], line["account"]) for line in lines] == [
        ("installation:100", "installation", "dfx-agent", "example-org"),
        ("installation:200", "installation", "dfx-agent", "second-org"),
        ("installation:300", "installation", "dfx-agent", None),
        ("installation:999", "installation", None, None),
        ("app:6080269", "app", "dfx-agent", None),
        ("app:5", "app", None, None),
        ("account:7", "account", None, "Example-User"),
        ("account:201", "account", None, "second-org"),
        ("account:8", "account", None, None),
        ("account:99999999999999999999", "account", None, None),
        (key, "key", None, None),
    ]
    assert _order(_identities(watch, range="7d", sort="name")["identities"]) == _order(lines)


def test_a_token_alone_asks_for_no_name(watch: Watch) -> None:
    with watch.hub.pool.connection() as connection:
        assert quota.names(connection, ["key:" + "0" * 32]) == {"key:" + "0" * 32: quota.Name("key")}
        assert quota.names(connection, ["app:6080269"]) == {"app:6080269": quota.Name("app", "dfx-agent")}


def test_no_request_reads_the_file_of_the_own_app(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """The file is part of the image and the same for every request, so it is read once when the hub starts (E-87)."""

    def refused(*_args: Any) -> None:
        raise AssertionError("a request read dfx_app.json")

    _hour(watch, "app:6080269", _at(watch, 20), 2500)
    monkeypatch.setattr(dfx_app, "load", refused)
    assert _line(_read(watch, "7d"), "app:6080269")["app"] == "dfx-agent"


def test_the_read_is_audited_as_a_read(watch: Watch) -> None:
    reader = admin(watch)
    assert reader.browser.get(QUOTA).status_code == 200
    assert reader.browser.get(IDENTITIES).status_code == 200
    rows = watch.desk.rows(
        "SELECT action, result FROM hub.audit WHERE action LIKE 'read.platform.github_quota%%' AND actor_id = %s"
        " ORDER BY seq",
        UUID(str(reader.id)),
    )
    assert rows == [("read.platform.github_quota", "ok"), ("read.platform.github_quota_identities", "ok")]
