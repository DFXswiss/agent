"""`subscriptions history` against the hub double (SUB-HISTORY, ADR-091 section 3c): per step the mean of the one
figure of the listed subscriptions as the chart of "My subscriptions" computes it - the 5 hours and the week (with
`--fable` the 5 hours and the fuller of the week and the week of Fable), 0 % while not usable, nothing for one only to
look at, an unreadable one or a step without a measurement (a gap) -, with the token files of the granted organizations
for the holder of the role `operator`."""

from __future__ import annotations

import time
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
ORG = "01930001-0000-7000-8000-0000000000aa"
OTHER = "01930001-0000-7000-8000-0000000000bb"
REAL_NOW = subhistory.now_ms


def test_the_clock_is_the_system_clock_in_milliseconds() -> None:
    assert abs(REAL_NOW() - time.time() * 1000) < 5000


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch: pytest.MonkeyPatch, hub: HubFake) -> None:
    monkeypatch.setattr(subhistory, "now_ms", lambda: int(NOW.timestamp() * 1000))
    state_of(hub).announce = True


def text(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def at(minutes: float) -> datetime:
    """Today's 12:00 plus `minutes`."""
    return datetime(2026, 12, 2, 12, 0, tzinfo=UTC) + timedelta(minutes=minutes)


def win(name: str, used: object, resets: datetime | None = None) -> Json:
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


def file(label: str, *entries: tuple[float, Json]) -> Json:
    """A token file of the answer with its samples `(minutes, entry)`."""
    return {"label": label, "samples": [{"at": text(at(minutes)), "entry": found} for minutes, found in entries]}


def answer(subscriptions: list[Json], operator: list[Json] | None = None) -> Json:
    return {"subscriptions": subscriptions, "operator": operator or []}


def points(found: Json, category: str = "workspace") -> dict[str, Any]:
    """The points of the line of `category` by the time of day of their step (only the last hour)."""
    [line] = [line for line in found["lines"] if line["category"] == category]
    assert (line["provider"], line["name"]) == ("claude", "Claude")
    return {item["at"][11:16]: item["free_percent"] for item in line["points"][-12:]}


def seed(hub: HubFake, account: User) -> tuple[str, str, str]:
    """The primary record (its own name "Main"), a further one the pool uses (named "Team") and one only to look at."""
    primary = sealed(hub, account, body(name="Main"))
    hub.credentials[(account.id, KIND)] = {"record": primary, "version": 1}
    team = add(hub, account.id, sealed(hub, account, body(name="Team", use={"pool": True, "orgs": []})))
    look = add(hub, account.id, sealed(hub, account, body(name="Look", use={"pool": False, "orgs": []})))
    return str(primary["header"]["id"]), team, look


def test_the_course_is_the_mean_of_the_figures_per_step(tool: Tool, hub: HubFake, account: User) -> None:
    primary, team, look = seed(hub, account)
    later = at(300)
    # 5 hours 40 % and week 10 % used: 54 % left; for Fable 5 hours and the fuller week (of Fable, 50 %): 30 %
    own = sample(at(1), win("five_hour", 40, later), win("seven_day", 10, later), win("weekly:Fable", 50, later))
    # not usable: 0 %; the one only to look at: in the total of "View only" alone
    used_up = sample(at(2), win("five_hour", 100, later), usable=False, fable=False)
    looked = sample(at(3), win("five_hour", 0, later))
    state_of(hub).history = answer(
        [
            {"id": primary, "samples": [own]},
            {"id": team, "samples": [used_up]},
            {"id": look, "samples": [looked]},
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
    # "DFX Workspace" first, then "View only", as the page's categories
    assert [line["category"] for line in found["lines"]] == ["workspace", "view"]
    assert len(found["lines"][0]["points"]) == 288
    shown = points(found)
    # a gap before the first measurement; the measurements count in their step and for half an hour after
    assert (shown["11:55"], shown["12:00"], shown["12:05"]) == (None, pytest.approx(27.0), pytest.approx(27.0))
    viewed = points(found, "view")
    assert (viewed["11:55"], viewed["12:00"]) == (None, pytest.approx(100.0))
    fable = tool.run("subscriptions", "history", "--fable")[1]
    assert fable["fable"] is True
    assert points(fable)["12:00"] == pytest.approx(15.0)
    assert tool.run("subscriptions", "history", "--range", "1y")[1]["error"] == "invalid_argument"
    week = tool.run("subscriptions", "history", "--range", "7d")[1]
    assert (week["step"], len(week["lines"][0]["points"])) == (1800, 336)


def test_with_fable_the_fuller_week_counts_never_freer_than_without(tool: Tool, hub: HubFake, account: User) -> None:
    """2026-12-02: Fable use counts in the 5 hours, the week and the week of Fable; of the two weeks the fuller one is
    the factor, so the figure with `--fable` is never above the one without it."""
    primary, _team, _look = seed(hub, account)
    later = at(300)
    # the general week fuller than the week of Fable: 5 hours 90 % times week 10 % = 9 % both ways (72 % before the fix)
    fuller = sample(at(1), win("five_hour", 10, later), win("seven_day", 90, later), win("weekly:Fable", 20, later))
    state_of(hub).history = answer([{"id": primary, "samples": [fuller]}])
    assert points(tool.run("subscriptions", "history")[1])["12:00"] == pytest.approx(9.0)
    assert points(tool.run("subscriptions", "history", "--fable")[1])["12:00"] == pytest.approx(9.0)
    # a tie of the two weeks: one of them is the factor, 5 hours 100 % times 60 %
    now = int(NOW.timestamp() * 1000)
    tie = subhistory.record_sample(
        sample(at(1), win("five_hour", 0, later), win("seven_day", 40, later), win("weekly:Fable", 40, later))
    )
    assert subhistory.figure(tie, True, now) == pytest.approx(60.0)
    assert subhistory.figure(tie, False, now) == pytest.approx(60.0)


def test_old_and_unreadable_measurements_and_passed_resets(tool: Tool, hub: HubFake, account: User) -> None:
    primary, team, _look = seed(hub, account)
    # the 5 hours reset at 12:03: free again at the end of the step (12:05)
    old = sample(at(-40), win("five_hour", 90))
    fresh = sample(at(1), win("five_hour", 90, at(3)), win("seven_day", 50))
    # unreadable, then only a week of a model (no counted window): in no total
    unreadable = sample(at(-39), win("five_hour", 1), unreadable=True)
    model_week = sample(at(-1), win("weekly:opus", 5))
    state_of(hub).history = answer(
        [{"id": primary, "samples": [old, fresh]}, {"id": team, "samples": [unreadable, model_week]}]
    )
    shown = points(tool.run("subscriptions", "history")[1])
    # nothing measured before 11:20: a gap; the reading of 11:20 counts while something is measured
    assert shown["11:10"] is None
    assert shown["11:45"] == pytest.approx(10.0)
    # 11:50-11:55: the newest measurements (11:20, 11:21) are older than half an hour: a gap, not the old figure
    assert shown["11:50"] is None
    # 11:55-12:00: the week of a model at 11:59 is a measurement, so the reading of 11:20 counts again, as on the page
    assert shown["11:55"] == pytest.approx(10.0)
    assert shown["12:00"] == pytest.approx(50.0)


def test_token_files_count_for_the_operator_of_a_granted_organization(tool: Tool, hub: HubFake, account: User) -> None:
    _primary, team, _look = seed(hub, account)
    # a record that does not open (another epoch): no name, so no token file is matched to it
    add(hub, account.id, sealed(hub, account, body(name="none"), epoch=7))
    seat = entry("seat-a", used=20)
    # named like the own subscription "Team": that subscription while it has no measurement of its own
    named_old, named = entry("TEAM", used=60), entry("TEAM", used=50)
    files = [
        file("seat-a", (1, seat)),
        # the newer one first: the older one of the same step does not replace it
        file("TEAM", (2, named), (1, named_old)),
        file("never", (1, entry("never", fetched_at=None))),
        file("blocked", (1, entry("blocked", state="blocked"))),
        # named like the primary record's own name: that subscription
        file("main", (1, entry("main", used=10))),
        # a file "none" is a subscription of its own, never the record without a name
        file("none", (1, entry("none", used=30))),
    ]
    elsewhere = [file("seat-z", (1, entry("seat-z", used=0)))]
    operator = [{"org_id": ORG, "subscriptions": files}, {"org_id": OTHER, "subscriptions": elsewhere}]
    state_of(hub).history = answer([{"id": team, "samples": []}], operator)
    # without the role the token files count nowhere: nothing measured
    assert points(tool.run("subscriptions", "history")[1])["12:00"] is None
    grant_inviter(hub, account.id, "operator")
    platform_entry(hub, type="org_operator_subscriptions", org=ORG, granted=True)
    shown = points(tool.run("subscriptions", "history")[1])
    # the primary record by "main" 90 %, "Team" by its file 50 %, seat-a 80 %, the blocked file 0 %, "none" 70 %; the
    # file never read and the other org's do not count
    assert shown["12:00"] == pytest.approx((90 + 50 + 80 + 0 + 70) / 5)
    # for Fable: a file whose Fable figures the hub did not give counts in no total; a released one is used up
    seat["fable"] = None
    named["fable"] = {"used_percent": 50, "resets_at": None, "release": text(at(60))}
    assert points(tool.run("subscriptions", "history", "--fable")[1])["12:00"] == pytest.approx((90 + 0 + 0 + 70) / 4)


def exhausted(moment: datetime, *windows: Json, release: datetime | None, fable: datetime | None = None) -> Json:
    """A sample of a subscription the hub counts as exhausted until `release` (for Fable until `fable`)."""
    found = sample(moment, *windows, usable=False, fable=False)
    found["state"]["release"] = None if release is None else text(release)
    found["fable_state"]["release"] = None if fable is None else text(fable)
    return found


def foreseen(found: Json, category: str = "workspace") -> tuple[dict[str, Any], dict[int, str | None]]:
    """The preview of the line of `category`: its points by time and its milestones by mark."""
    [line] = [line for line in found["preview"]["lines"] if line["category"] == category]
    assert (line["provider"], line["name"]) == ("claude", "Claude")
    return (
        {item["at"]: item["free_percent"] for item in line["points"]},
        {item["mark"]: item["at"] for item in line["milestones"]},
    )


def test_the_preview_recovers_step_by_step_and_names_the_milestones(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-091 section 3d: from the newest measurement of each subscription, the total at every reset and release of
    the next 7 days, with the times it reaches 50, 75 and 100 % free."""
    primary, team, look = seed(hub, account)
    day = 1440
    # 5 hours 40 % used until 15:00, week 10 % until in 3 days: 54 % now, 90 % from 15:00, 100 % in 3 days
    own = sample(at(1), win("five_hour", 40, at(180)), win("seven_day", 10, at(3 * day)))
    # exhausted until 13:00 (its 5 hours), week 20 % used until in 2 days: 0 %, then 80 %, then 100 %
    used_up = exhausted(at(2), win("five_hour", 100, at(60)), win("seven_day", 20, at(2 * day)), release=at(60))
    # only to look at, full: its 5 hours reset at 12:30 changes nothing
    looked = sample(at(3), win("five_hour", 0, at(30)))
    state_of(hub).history = answer(
        [
            # an older measurement of the primary one does not count: the newest does
            {"id": primary, "samples": [sample(at(-30), win("five_hour", 99)), own]},
            {"id": team, "samples": [used_up]},
            {"id": look, "samples": [looked]},
        ]
    )
    assert "preview" not in tool.run("subscriptions", "history")[1]
    code, found = tool.run("subscriptions", "history", "--preview")
    assert code == 0, found
    end = NOW + timedelta(days=7)
    assert (found["preview"]["from"], found["preview"]["until"]) == (text(NOW), text(end))
    shown, marks = foreseen(found)
    assert shown == {
        text(NOW): pytest.approx(27.0),
        text(at(60)): pytest.approx(67.0),
        text(at(180)): pytest.approx(85.0),
        text(at(2 * day)): pytest.approx(95.0),
        text(at(3 * day)): pytest.approx(100.0),
        text(end): pytest.approx(100.0),
    }
    # the value now is the newest figure of the course
    assert points(found)["12:05"] == pytest.approx(27.0)
    assert marks == {50: text(at(60)), 75: text(at(180)), 100: text(at(3 * day))}
    viewed, view_marks = foreseen(found, "view")
    assert viewed == {text(NOW): pytest.approx(100.0), text(end): pytest.approx(100.0)}
    # every mark already now: the time of now
    assert view_marks == {50: text(NOW), 75: text(NOW), 100: text(NOW)}


def test_the_preview_keeps_what_has_no_known_release_and_follows_fable(
    tool: Tool, hub: HubFake, account: User
) -> None:
    primary, team, look = seed(hub, account)
    day = 1440
    # exhausted without a known release, and one released only after the 7 days: 0 % for the whole preview; for Fable
    # the first one is released at 14:00 (its week of Fable)
    stuck = exhausted(
        at(1),
        win("five_hour", 0, None),
        win("seven_day", 50, None),
        win("weekly:Fable", 100, at(120)),
        release=None,
        fable=at(120),
    )
    late = exhausted(at(2), win("five_hour", 100, at(8 * day)), release=at(8 * day), fable=at(8 * day))
    # only to look at: a week that resets exactly at the end of the preview
    ending = sample(at(3), win("five_hour", 0, None), win("seven_day", 80, NOW + timedelta(days=7)))
    state_of(hub).history = answer(
        [{"id": primary, "samples": [stuck]}, {"id": team, "samples": [late]}, {"id": look, "samples": [ending]}]
    )
    found = tool.run("subscriptions", "history", "--preview")[1]
    end = NOW + timedelta(days=7)
    shown, marks = foreseen(found)
    assert shown == {text(NOW): 0.0, text(end): 0.0}
    assert marks == {50: None, 75: None, 100: None}
    viewed, view_marks = foreseen(found, "view")
    assert viewed == {text(NOW): pytest.approx(20.0), text(end): pytest.approx(100.0)}
    assert view_marks == {50: text(end), 75: text(end), 100: text(end)}
    # for Fable: released at 14:00 with 5 hours 100 % × the fuller week (50 %): (50 + 0) / 2
    fable, fable_marks = foreseen(tool.run("subscriptions", "history", "--preview", "--fable")[1])
    assert fable == {text(NOW): 0.0, text(at(120)): pytest.approx(25.0), text(end): pytest.approx(25.0)}
    assert fable_marks == {50: None, 75: None, 100: None}


def test_a_category_without_a_figure_has_points_but_no_milestones(tool: Tool, hub: HubFake, account: User) -> None:
    primary, _team, _look = seed(hub, account)
    # unreadable: counted in no total, now or later
    state_of(hub).history = answer(
        [{"id": primary, "samples": [sample(at(1), win("five_hour", 5, at(60)), unreadable=True)]}]
    )
    shown, marks = foreseen(tool.run("subscriptions", "history", "--preview")[1])
    assert shown == {text(NOW): None, text(NOW + timedelta(days=7)): None}
    assert marks == {}


def test_the_releases_of_a_token_file() -> None:
    """A token file's release (`operatorRow`) and its release for Fable (`fileFable`: the later of the file's own and
    that of its used-up window)."""
    fable = {"used_percent": 50, "resets_at": None, "release": text(at(120))}
    both = subhistory.file_sample(
        {"at": text(at(1)), "entry": entry("a", state="exhausted", until=text(at(60)), fable=fable)}
    )
    assert both is not None
    assert (both["usage"], both["release"]) == ("exhausted", int(at(60).timestamp() * 1000))
    assert (both["fable_usage"], both["fable_release"]) == ("exhausted", int(at(120).timestamp() * 1000))
    window = subhistory.file_sample({"at": text(at(1)), "entry": entry("b", fable=fable)})
    assert window is not None
    assert (window["usage"], window["release"]) == ("usable", None)
    assert (window["fable_usage"], window["fable_release"]) == ("exhausted", int(at(120).timestamp() * 1000))
    unknown = subhistory.file_sample(
        {"at": text(at(1)), "entry": entry("c", state="exhausted", fable={**fable, "release": None})}
    )
    assert unknown is not None
    assert (unknown["release"], unknown["fable_usage"], unknown["fable_release"]) == (None, "exhausted", None)
    blocked = subhistory.file_sample({"at": text(at(1)), "entry": entry("d", state="blocked", fable=fable)})
    assert blocked is not None
    assert (blocked["usage"], blocked["fable_usage"], blocked["fable_release"]) == ("other", "other", None)


def test_nothing_measured_and_malformed_answers(tool: Tool, hub: HubFake, account: User) -> None:
    seed(hub, account)
    assert tool.run("subscriptions", "history")[1]["lines"] == []
    good = sample(at(1), win("five_hour", 1))
    reading: Json = good["reading"]
    broken_samples: list[Json] = [
        {"at": text(at(1))},
        {**good, "at": "noon"},
        {**good, "state": None},
        {**good, "reading": {**reading, "windows": None}},
        {**good, "reading": {**reading, "windows": ["noise"]}},
        {**good, "reading": {**reading, "windows": [win("five_hour", True)]}},
    ]
    cases: list[Json] = [
        {"operator": []},
        *(answer([{"id": "x", "samples": [found]}]) for found in broken_samples),
        {"subscriptions": [], "operator": None},
        {"subscriptions": [], "operator": ["noise"]},
    ]
    for broken in cases:
        state_of(hub).history = broken
        assert tool.run("subscriptions", "history")[1]["reason"] == "response_invalid", broken
    grant_inviter(hub, account.id, "operator")
    platform_entry(hub, type="org_operator_subscriptions", org=ORG, granted=True)
    unread: Json = {"label": "a", "samples": [{"at": text(at(1)), "entry": {"label": "a"}}]}
    for items in (None, ["noise"], [unread]):
        state_of(hub).history = answer([], [{"org_id": ORG, "subscriptions": items}])
        assert tool.run("subscriptions", "history")[1]["reason"] == "response_invalid", items
