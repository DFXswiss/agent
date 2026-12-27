"""U-HUB ADR-1914: the GitHub quota over time (`GET /v1/platform/github-quota`), the figures of the chart "GitHub
quota" of the organization's page (the owner's order of 2026-12-27).

One line per GitHub identity with its name: the lowest share of the hourly `core` quota left in each step, 0 when it
was used up, null without a word of GitHub; the current figure and the held requests. Red on the old state: there was
no route over more than 168 hours, none by the minute and none that named an identity.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.github_budgets import quota
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_github_budgets import item
from tests.platform.hub.monitoring.test_github_capacity import report
from tests.platform.hub.monitoring.test_github_webhooks import bind

QUOTA = "/v1/platform/github-quota"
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


def _read(watch: Watch, range_id: str | None = None) -> dict[str, Any]:
    params = {} if range_id is None else {"range": range_id}
    answer = admin(watch).browser.get(QUOTA, params=params)
    assert answer.status_code == 200, answer.text
    return dict(answer.json())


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


def test_only_platform_admins_read_it_and_the_range_is_one_of_six(watch: Watch) -> None:
    assert watch.world.user().browser.get(QUOTA).status_code == 403
    assert watch.admin.browser.get(QUOTA).status_code == 403  # an org admin is no platform admin
    assert watch.hub.anon.get(QUOTA).status_code == 401
    refused = admin(watch).browser.get(QUOTA, params={"range": "2h"}, extensions={"contract": False})
    assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")


@pytest.mark.parametrize("range_id", list(STEPS))
def test_an_empty_period_has_its_steps_and_no_line(watch: Watch, range_id: str) -> None:
    now = _at(watch, 20)
    found = _read(watch, range_id)
    step, count = STEPS[range_id]
    assert (found["range"], found["step"], len(found["times"])) == (range_id, step, count)
    assert found["times"][1] - found["times"][0] == step
    assert found["times"][-1] <= now.timestamp() < found["times"][-1] + step  # the last step holds the hub's clock
    assert (found["lines"], found["held"], found["scarcest"]) == ([], 0, None)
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


def test_a_token_alone_asks_for_no_name(watch: Watch) -> None:
    with watch.hub.pool.connection() as connection:
        assert quota.names(connection, ["key:" + "0" * 32]) == {"key:" + "0" * 32: quota.Name("key")}
        assert quota.names(connection, ["app:6080269"]) == {"app:6080269": quota.Name("app", "dfx-agent")}


def test_the_read_is_audited_as_a_read(watch: Watch) -> None:
    reader = admin(watch)
    assert reader.browser.get(QUOTA).status_code == 200
    rows = watch.desk.rows(
        "SELECT result FROM hub.audit WHERE action = 'read.platform.github_quota' AND actor_id = %s",
        UUID(str(reader.id)),
    )
    assert rows == [("ok",)]
