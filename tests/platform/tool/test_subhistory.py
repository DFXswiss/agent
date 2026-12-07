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

from agent_platform import inbox, subhistory

from .conftest import Tool
from .fakes.account_views import grant_inviter, platform_entry
from .fakes.subscriptions import KIND, add, state_of
from .hubfake import HubFake, Json, User
from .test_subscriptions import body, sealed

NOW = datetime(2026, 12, 2, 12, 7, tzinfo=UTC)
SINCE = datetime(2026, 12, 1, 12, 10, tzinfo=UTC)
ORG = "01930001-0000-7000-8000-0000000000aa"
OTHER = "01930001-0000-7000-8000-0000000000bb"
REAL_NOW = inbox.now_ms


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
    span = {"since": text(SINCE), "until": text(at(10)), "step": "300"}
    assert state_of(hub).history_queries[-1] == {**span, "cursor": "start"}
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
    # the short ranges of the web in the hub's 5-minute steps: 1 hour in 12 steps, 5 hours in 60
    for range_id, steps in (("1h", 12), ("5h", 60)):
        short = tool.run("subscriptions", "history", "--range", range_id)[1]
        assert (short["range"], short["step"], len(short["lines"][0]["points"])) == (range_id, 300, steps)
        assert state_of(hub).history_queries[-1]["step"] == "300"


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


def test_a_release_that_passed_and_the_step_that_holds_now(tool: Tool, hub: HubFake, account: User) -> None:
    """As the web: a record used up until a release that has passed counts as usable again (the hub's list computes the
    state when it is read), and the step that holds now is computed, and its age measured, at now."""
    primary, team, _look = seed(hub, account)
    # used up until 12:06 (5 hours at 100 %, reset 12:06): 0 % in the step to 12:05, free again at now (12:07)
    used_up = sample(at(1), win("five_hour", 100, at(6)), usable=False, fable=False)
    used_up["state"] = used_up["fable_state"] = {"usable": False, "release": text(at(6))}
    # used up without a known release: stays at 0 %
    unknown = sample(at(1), win("five_hour", 100), usable=False, fable=False)
    state_of(hub).history = answer([{"id": primary, "samples": [used_up]}, {"id": team, "samples": [unknown]}])
    shown = points(tool.run("subscriptions", "history")[1])
    assert (shown["12:00"], shown["12:05"]) == (pytest.approx(0.0), pytest.approx(50.0))
    assert points(tool.run("subscriptions", "history", "--fable")[1])["12:05"] == pytest.approx(50.0)
    # 7 days in steps of 30 minutes: the newest measurement at 11:40 is 27 minutes old at now (12:07), 50 at the end
    # of its step (12:30) - the step that holds now still has the page's figure, no gap
    state_of(hub).history = answer([{"id": primary, "samples": [sample(at(-20), win("five_hour", 25, at(300)))]}])
    week = points(tool.run("subscriptions", "history", "--range", "7d")[1])
    assert (week["11:30"], week["12:00"]) == (pytest.approx(75.0), pytest.approx(75.0))


def test_a_subscription_that_does_not_verify_counts_in_no_total(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-082 section 9.14, ADR-091 section 1: whatever the hub measured of a record that does not verify - as in the
    incident of 2026-12-02, 90 % free and usable in the hub's mirror - it counts in no total, as on the page's chart."""
    primary, _team, _look = seed(hub, account)
    stale = add(hub, account.id, sealed(hub, account, body(name="Old", use={"pool": True, "orgs": []}), epoch=7))
    later = at(300)
    state_of(hub).history = answer(
        [
            {"id": primary, "samples": [sample(at(1), win("five_hour", 80, later))]},
            {"id": stale, "samples": [sample(at(1), win("five_hour", 10, later))]},
        ]
    )
    assert points(tool.run("subscriptions", "history")[1])["12:00"] == pytest.approx(20.0)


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


def test_a_token_file_counts_with_its_entry_after_a_later_reset(tool: Tool, hub: HubFake, account: User) -> None:
    """As the web (`entryAt`): the hub gives a file's entry from each later reset of its windows on, the entry
    `GET /v1/orgs/{org}/quotas` computes then; a step counts the newest of them from before its time."""
    seed(hub, account)
    grant_inviter(hub, account.id, "operator")
    platform_entry(hub, type="org_operator_subscriptions", org=ORG, granted=True)
    # measured at 12:01 with 80 % used; from 12:03 on (its 5 hours reset) the week binds with 40 %
    sample = {
        "at": text(at(1)),
        "entry": entry("seat-a", used=80),
        "later": [{"from": text(at(3)), "entry": entry("seat-a", used=40)}],
    }
    state_of(hub).history = answer([], [{"org_id": ORG, "subscriptions": [{"label": "seat-a", "samples": [sample]}]}])
    shown = points(tool.run("subscriptions", "history")[1])
    # the step to 12:05 counts at its end (after the reset), the step that holds now at now
    assert (shown["11:55"], shown["12:00"], shown["12:05"]) == (None, pytest.approx(60.0), pytest.approx(60.0))
    week = points(tool.run("subscriptions", "history", "--range", "7d")[1])
    # 7 days: the step 11:30-12:00 has no measurement, the step that holds now counts at now (12:07, after the reset)
    assert week["12:00"] == pytest.approx(60.0)
    # before the reset the measurement's own entry counts
    found = subhistory.file_sample(sample)
    assert found is not None
    assert subhistory.figure(subhistory.at_time(found, int(at(2).timestamp() * 1000)), False, 0) == pytest.approx(20.0)
    assert subhistory.at_time(None, 0) is None
    for broken in (
        "noise",
        ["noise"],
        [{"from": "noon", "entry": entry("seat-a")}],
        [{"from": text(at(3)), "entry": {}}],
    ):
        state_of(hub).history = answer(
            [], [{"org_id": ORG, "subscriptions": [{"label": "seat-a", "samples": [{**sample, "later": broken}]}]}]
        )
        assert tool.run("subscriptions", "history")[1]["reason"] == "response_invalid", broken


def test_the_subscriptions_of_other_owners_count_in_the_workspace(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-703: a subscription of another owner the user's sessions may use counts in "DFX Workspace" with its samples
    of `shared`, as on the page."""
    primary, _team, _look = seed(hub, account)
    shared = "01930001-0000-7000-8000-0000000000cc"
    later = at(300)
    state_of(hub).shared = [
        {
            "id": shared,
            "via": {"pool": True, "orgs": []},
            "reading": None,
            "state": None,
            "fable_state": None,
            "mine": {},
            "tasks": [],
        }
    ]
    own = sample(at(1), win("five_hour", 0, later), win("seven_day", 0, later))
    theirs = sample(at(1), win("five_hour", 50, later), win("seven_day", 0, later))
    state_of(hub).history = {
        **answer([{"id": primary, "samples": [own]}]),
        "shared": [{"id": shared, "samples": [theirs]}],
    }
    found = tool.run("subscriptions", "history")[1]
    assert (points(found)["12:00"], found["shared_truncated"]) == (pytest.approx(75.0), False)
    # the hub's bound left shared subscriptions out: the course says so, as `list` does (ADR-086 section 2)
    state_of(hub).raw_list = {"subscriptions": [], "shared": state_of(hub).shared, "shared_truncated": True}
    assert tool.run("subscriptions", "history")[1]["shared_truncated"] is True
    state_of(hub).raw_list = None
    # only shared samples: the list is read for them as well
    state_of(hub).history = {**answer([]), "shared": [{"id": shared, "samples": [theirs]}]}
    assert points(tool.run("subscriptions", "history")[1])["12:00"] == pytest.approx(50.0)
    state_of(hub).history = {**answer([]), "shared": {}}
    assert tool.run("subscriptions", "history")[1]["reason"] == "response_invalid"


def test_the_history_is_read_in_pages_and_whole_from_a_hub_from_before(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2026-12-04: a user with up to 200 subscriptions - one answer would exceed what the signed client accepts, so the
    history is read page by page (`cursor`): every page's records count, the token files of the first page. A hub from
    before (no `cursor`: `request_invalid`) is read in one answer; cursors that do not grow, or more pages than
    `MAX_PAGES`, are `response_invalid`; another refusal stays the refusal."""
    primary, team, look = seed(hub, account)
    later = at(300)
    state_of(hub).history = answer(
        [
            {"id": primary, "samples": [sample(at(1), win("five_hour", 40, later))]},
            {"id": team, "samples": [sample(at(1), win("five_hour", 80, later))]},
            {"id": look, "samples": [sample(at(1), win("five_hour", 0, later))]},
        ]
    )
    whole = points(tool.run("subscriptions", "history")[1])
    state = state_of(hub)
    state.history_page = 1
    reads = len(state.history_queries)
    paged = tool.run("subscriptions", "history")[1]
    ids = sorted([primary, team, look])
    assert [query["cursor"] for query in state.history_queries[reads:]] == ["start", *ids[:2]]
    assert points(paged) == whole
    assert points(paged)["12:00"] == pytest.approx(40.0)  # the primary record 60 %, "Team" 20 %
    assert points(paged, "view")["12:00"] == pytest.approx(100.0)
    # a hub from before: one answer without `cursor`
    state.history_legacy = True
    reads = len(state.history_queries)
    assert points(tool.run("subscriptions", "history")[1]) == whole
    assert ["cursor" in query for query in state.history_queries[reads:]] == [True, False]
    state.history = {"operator": []}
    assert tool.run("subscriptions", "history")[1]["reason"] == "response_invalid"
    state.history_legacy = False
    state.history = answer([{"id": team, "samples": []}, {"id": look, "samples": []}])
    # cursors that do not grow, a cursor that is no text, more pages than the bound
    for cursor in (ids[0], 7):
        state.history_next = cursor
        assert tool.run("subscriptions", "history")[1]["reason"] == "response_invalid", cursor
    state.history_next = None
    monkeypatch.setattr(subhistory, "MAX_PAGES", 1)
    assert tool.run("subscriptions", "history")[1]["reason"] == "response_invalid"
    state.history_refused = "forbidden"
    refused = tool.run("subscriptions", "history")[1]
    assert (refused["error"], refused["hub_error"]) == ("hub_refused", "forbidden")


def test_the_shared_samples_are_read_in_pages_with_the_own_ones(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-703 with the pages of 2026-12-04: the hub cuts the own records and those of `shared` together by ID, so the
    samples of `shared` of every page count, as read in one answer; a page whose `shared` is no list is
    `response_invalid`."""
    primary, _team, _look = seed(hub, account)
    shared = "01930001-0000-7000-8000-0000000000cc"
    later = at(300)
    state = state_of(hub)
    state.shared = [
        {"id": shared, "via": {"pool": True, "orgs": []}, "reading": None, "state": None, "fable_state": None,
         "mine": {}, "tasks": []}
    ]  # fmt: skip
    state.history = {
        **answer([{"id": primary, "samples": [sample(at(1), win("five_hour", 0, later), win("seven_day", 0, later))]}]),
        "shared": [{"id": shared, "samples": [sample(at(1), win("five_hour", 50, later), win("seven_day", 0, later))]}],
    }
    whole = points(tool.run("subscriptions", "history")[1])
    state.history_page = 1
    reads = len(state.history_queries)
    paged = tool.run("subscriptions", "history")[1]
    assert [query["cursor"] for query in state.history_queries[reads:]] == ["start", min(primary, shared)]
    assert points(paged) == whole
    assert points(paged)["12:00"] == pytest.approx(75.0)
    # a page whose `shared` is no list
    state.history = {**answer([]), "shared": {}}
    assert tool.run("subscriptions", "history")[1]["reason"] == "response_invalid"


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
