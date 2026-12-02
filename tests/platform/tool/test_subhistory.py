"""`subscriptions history` against the hub double (SUB-HISTORY, ADR-091 section 3c): per step the mean of the one
figure of the listed subscriptions as the chart of "My subscriptions" computes it - the 5 hours and the week (with
`--fable` the 5 hours and the week of Fable), 0 % while not usable, nothing for one only to look at, an unreadable one or
a step without a measurement (a gap) -, with the token files of the granted organizations for the holder of the role
`operator`."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_platform import subhistory

from .conftest import Tool
from .fakes.account_views import grant_inviter, platform_entry
from .fakes.subscriptions import KIND, add, state_of
from .hubfake import HubFake, Json, User
from .test_subscriptions import body, sealed

NOW = datetime(2026, 12, 2, 12, 7, tzinfo=UTC)
SINCE = datetime(2026, 12, 1, 12, 10, tzinfo=UTC)


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch: pytest.MonkeyPatch, hub: HubFake) -> None:
    monkeypatch.setattr(subhistory, "now_ms", lambda: int(NOW.timestamp() * 1000))
    state_of(hub).announce = True


def text(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def at(minutes: float) -> datetime:
    """Today's 12:00 plus `minutes`."""
    return datetime(2026, 12, 2, 12, 0, tzinfo=UTC) + timedelta(minutes=minutes)


def win(name: str, used: float, resets: datetime | None = None) -> Json:
    return {"window": name, "used_percent": used, "resets_at": None if resets is None else text(resets)}


def sample(moment: datetime, *windows: Json, usable: bool = True, fable: bool = True, unreadable: bool = False) -> Json:
    return {
        "at": text(moment),
        "reading": {"fetched_at": text(moment), "unreadable": unreadable, "windows": list(windows)},
        "state": {"usable": usable},
        "fable_state": {"usable": fable},
    }


def entry(label: str, state: str = "usable", used: float | None = 20, **fields: Any) -> Json:
    return {
        "label": label,
        "state": state,
        "readable": True,
        "used_percent": used,
        "resets_at": None,
        "fetched_at": text(at(0)),
        "fable": {"used_percent": used, "resets_at": None, "release": None},
        **fields,
    }


def answer(subscriptions: list[Json], operator: list[Json] | None = None) -> Json:
    return {"subscriptions": subscriptions, "operator": operator or []}


def points(found: Json) -> dict[str, Any]:
    """The points of the one provider by the time of day of their step (only the last hour)."""
    [provider] = found["providers"]
    assert (provider["provider"], provider["name"]) == ("claude", "Claude")
    return {item["at"][11:16]: item["free_percent"] for item in provider["points"][-12:]}


def seed(hub: HubFake, account: User) -> tuple[str, str, str]:
    """The primary record, a further one the pool uses (named "Team") and one only to look at."""
    primary = sealed(hub, account, body())
    hub.credentials[(account.id, KIND)] = {"record": primary, "version": 1}
    team = add(hub, account.id, sealed(hub, account, body(name="Team", use={"pool": True, "orgs": []})))
    look = add(hub, account.id, sealed(hub, account, body(name="Look", use={"pool": False, "orgs": []})))
    return str(primary["header"]["id"]), team, look


def test_the_course_is_the_mean_of_the_figures_per_step(tool: Tool, hub: HubFake, account: User) -> None:
    primary, team, look = seed(hub, account)
    later = at(300)
    state_of(hub).history = answer(
        [
            # 5 hours 40 % × week 10 % used: 54 % left; for Fable 5 hours × week of Fable 50 %: 30 %
            {"id": primary, "samples": [sample(at(1), win("five_hour", 40, later), win("seven_day", 10, later),
                                               win("weekly:Fable", 50, later))]},  # fmt: skip
            # not usable: 0 %
            {"id": team, "samples": [sample(at(2), win("five_hour", 100, later), usable=False, fable=False)]},
            # only to look at: in no total
            {"id": look, "samples": [sample(at(3), win("five_hour", 0, later))]},
        ]
    )
    code, found = tool.run("subscriptions", "history")
    assert code == 0, found
    assert state_of(hub).history_queries[-1] == {"since": text(SINCE), "until": text(at(10)), "step": "300"}
    assert (found["range"], found["since"], found["until"], found["step"], found["fable"]) == (
        "24h",
        text(SINCE),
        text(at(10)),
        300,
        False,
    )
    assert len(found["providers"][0]["points"]) == 288
    shown = points(found)
    # a gap before the first measurement; the measurements count in their step and for half an hour after
    assert (shown["11:55"], shown["12:00"], shown["12:05"]) == (None, pytest.approx(27.0), pytest.approx(27.0))
    fable = tool.run("subscriptions", "history", "--fable")[1]
    assert fable["fable"] is True
    assert points(fable)["12:00"] == pytest.approx(15.0)
    assert tool.run("subscriptions", "history", "--range", "1y")[1]["error"] == "invalid_argument"
    week = tool.run("subscriptions", "history", "--range", "7d")[1]
    assert (week["step"], len(week["providers"][0]["points"])) == (1800, 336)


def test_old_and_unreadable_measurements_and_passed_resets(tool: Tool, hub: HubFake, account: User) -> None:
    primary, team, _look = seed(hub, account)
    soon = at(3)
    state_of(hub).history = answer(
        [
            # the 5 hours reset at 12:03: free again at the end of the step (12:05)
            {"id": primary, "samples": [sample(at(-40), win("five_hour", 90)),
                                        sample(at(1), win("five_hour", 90, soon), win("seven_day", 50))]},  # fmt: skip
            # unreadable, then only a week of a model (no counted window): in no total
            {"id": team, "samples": [sample(at(-31), win("five_hour", 1), unreadable=True),
                                     sample(at(-1), win("weekly:opus", 5))]},  # fmt: skip
        ]
    )
    shown = points(tool.run("subscriptions", "history")[1])
    # the reading of 11:20 counts until 11:50 (half an hour), not in the step that ends at 11:55
    assert shown["11:40"] == pytest.approx(10.0)
    assert shown["11:50"] is None
    assert shown["12:00"] == pytest.approx(50.0)


def test_token_files_count_for_the_operator_of_a_granted_organization(
    tool: Tool, hub: HubFake, account: User
) -> None:
    _primary, team, _look = seed(hub, account)
    org, other = "01930001-0000-7000-8000-0000000000aa", "01930001-0000-7000-8000-0000000000bb"
    files = [
        {"label": "seat-a", "samples": [{"at": text(at(1)), "entry": entry("seat-a", used=20)}]},
        # named like the own subscription "Team": that subscription while it has no measurement of its own
        {"label": "TEAM", "samples": [{"at": text(at(1)), "entry": entry("TEAM", used=60)},
                                      {"at": text(at(2)), "entry": entry("TEAM", used=50)}]},  # fmt: skip
        {"label": "never", "samples": [{"at": text(at(1)), "entry": entry("never", fetched_at=None)}]},
        {"label": "blocked", "samples": [{"at": text(at(1)), "entry": entry("blocked", state="blocked")}]},
    ]
    elsewhere = [{"label": "seat-z", "samples": [{"at": text(at(1)), "entry": entry("seat-z", used=0)}]}]
    state_of(hub).history = answer([{"id": team, "samples": []}], [{"org_id": org, "subscriptions": files},
                                                                  {"org_id": other, "subscriptions": elsewhere}])  # fmt: skip
    # without the role the token files count nowhere: nothing measured
    assert points(tool.run("subscriptions", "history")[1])["12:00"] is None
    grant_inviter(hub, account.id, "operator")
    platform_entry(hub, type="org_operator_subscriptions", org=org, granted=True)
    shown = points(tool.run("subscriptions", "history")[1])
    # seat-a 80 %, "Team" by its file 50 %, the blocked file 0 %; the file never read and the other org's do not count
    assert shown["12:00"] == pytest.approx((80 + 50 + 0) / 3)
    # for Fable: the fullest of the factors; a file whose Fable figures the hub did not give counts in no total
    files[0]["samples"][0]["entry"]["fable"] = None
    files[1]["samples"][1]["entry"]["fable"]["release"] = text(at(60))
    assert points(tool.run("subscriptions", "history", "--fable")[1])["12:00"] == pytest.approx(0.0)


def test_nothing_measured_and_malformed_answers(tool: Tool, hub: HubFake, account: User) -> None:
    seed(hub, account)
    found = tool.run("subscriptions", "history")[1]
    assert found["providers"] == []
    good = sample(at(1), win("five_hour", 1))
    for broken in (
        {"operator": []},
        answer([{"id": "x", "samples": [{"at": text(at(1))}]}]),
        answer([{"id": "x", "samples": [{**good, "at": "noon"}]}]),
        answer([{"id": "x", "samples": [{**good, "state": None}]}]),
        answer([{"id": "x", "samples": [{**good, "reading": {**good["reading"], "windows": None}}]}]),
        answer([{"id": "x", "samples": [{**good, "reading": {**good["reading"], "windows": ["noise"]}}]}]),
        answer([{"id": "x", "samples": [{**good, "reading": {**good["reading"], "windows": [win("five_hour", True)]}}]}]),
        {"subscriptions": [], "operator": None},
        {"subscriptions": [], "operator": ["noise"]},
    ):
        state_of(hub).history = broken
        assert tool.run("subscriptions", "history")[1]["reason"] == "response_invalid", broken
    grant_inviter(hub, account.id, "operator")
    org = "01930001-0000-7000-8000-0000000000aa"
    platform_entry(hub, type="org_operator_subscriptions", org=org, granted=True)
    for items in (None, ["noise"], [{"label": "a", "samples": [{"at": text(at(1)), "entry": {"label": "a"}}]}]):
        state_of(hub).history = answer([], [{"org_id": org, "subscriptions": items}])
        assert tool.run("subscriptions", "history")[1]["reason"] == "response_invalid", items
