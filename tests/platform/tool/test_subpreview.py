"""`subscriptions history --preview` against the hub double (ADR-091 section 3d, `agent_platform.subpreview`): from the
newest measurement of each listed subscription, how the total of each category recovers over the next 7 days without
further use - steps at the resets of the counted windows and the releases, the milestones 50, 75 and 100 % free -, with
`--fable` and the token files of the granted organizations for the holder of the role `operator`. Invented
subscriptions and times only."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest

from agent_platform import subhistory, subpreview

from .conftest import Tool
from .fakes.account_views import grant_inviter, platform_entry
from .fakes.subscriptions import state_of
from .hubfake import HubFake, Json, User
from .test_subhistory import NOW, ORG, OTHER, answer, at, entry, file, sample, seed, text, win

DAY = 1440
END = NOW + timedelta(days=7)


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch: pytest.MonkeyPatch, hub: HubFake) -> None:
    monkeypatch.setattr(subhistory, "now_ms", lambda: int(NOW.timestamp() * 1000))
    state_of(hub).announce = True


def exhausted(moment: datetime, *windows: Json, release: datetime | None, fable: datetime | None = None) -> Json:
    """A sample of a subscription the hub counts as exhausted until `release` (for Fable until `fable`)."""
    found = sample(moment, *windows, usable=False, fable=False)
    found["state"]["release"] = None if release is None else text(release)
    found["fable_state"]["release"] = None if fable is None else text(fable)
    return found


def foreseen(tool: Tool, *options: str) -> Json:
    """The preview of `subscriptions history --preview`."""
    code, found = tool.run("subscriptions", "history", "--preview", *options)
    assert code == 0, found
    preview: Json = found["preview"]
    return preview


def lines(found: Json, category: str = "workspace") -> tuple[dict[str, Any], dict[int, str | None]]:
    """The line of `category`: its points by time and its milestones by mark."""
    [line] = [line for line in found["lines"] if line["category"] == category]
    assert (line["provider"], line["name"]) == ("claude", "Claude")
    return (
        {item["at"]: item["free_percent"] for item in line["points"]},
        {item["mark"]: item["at"] for item in line["milestones"]},
    )


def ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def test_the_preview_recovers_step_by_step_and_names_the_milestones(tool: Tool, hub: HubFake, account: User) -> None:
    primary, team, look = seed(hub, account)
    # 5 hours 40 % used until 15:00, week 10 % until in 3 days: 54 % now, 90 % from 15:00, 100 % in 3 days
    own = sample(at(1), win("five_hour", 40, at(180)), win("seven_day", 10, at(3 * DAY)))
    # exhausted until 13:00 (its 5 hours), week 20 % used until in 2 days: 0 %, then 80 %, then 100 %
    used_up = exhausted(at(2), win("five_hour", 100, at(60)), win("seven_day", 20, at(2 * DAY)), release=at(60))
    # only to look at, full: its 5 hours reset at 12:30 changes nothing
    looked = sample(at(3), win("five_hour", 0, at(30)))
    state_of(hub).history = answer(
        [
            # the newest measurement counts, also when the hub lists an older one after it
            {"id": primary, "samples": [own, sample(at(-30), win("five_hour", 99))]},
            {"id": team, "samples": [used_up]},
            {"id": look, "samples": [looked]},
        ]
    )
    # without the option the answer is the course alone
    assert "preview" not in tool.run("subscriptions", "history")[1]
    reads = len(state_of(hub).history_queries)
    code, found = tool.run("subscriptions", "history", "--preview")
    assert code == 0, found
    ahead = found["preview"]
    # computed from the read of the course: one read, no second one
    assert len(state_of(hub).history_queries) == reads + 1
    assert (ahead["from"], ahead["until"]) == (text(NOW), text(END))
    # whatever the range of the course: the newest measurements are the same
    assert foreseen(tool, "--range", "90d") == ahead
    shown, marks = lines(ahead)
    assert shown == {
        text(NOW): pytest.approx(27.0),
        text(at(60)): pytest.approx(67.0),
        text(at(180)): pytest.approx(85.0),
        text(at(2 * DAY)): pytest.approx(95.0),
        text(at(3 * DAY)): pytest.approx(100.0),
        text(END): pytest.approx(100.0),
    }
    # its value now is the newest figure of the course
    [course] = [line for line in found["lines"] if line["category"] == "workspace"]
    assert course["points"][-1]["free_percent"] == pytest.approx(27.0)
    assert marks == {50: text(at(60)), 75: text(at(180)), 100: text(at(3 * DAY))}
    viewed, view_marks = lines(ahead, "view")
    assert viewed == {text(NOW): pytest.approx(100.0), text(END): pytest.approx(100.0)}
    # every mark already now: the time of now
    assert view_marks == {50: text(NOW), 75: text(NOW), 100: text(NOW)}


def test_what_has_no_known_release_stays_and_fable_follows_its_own_state(
    tool: Tool, hub: HubFake, account: User
) -> None:
    primary, team, look = seed(hub, account)
    # exhausted without a known release: 0 % for the whole preview; for Fable released at 14:00 (its week of Fable)
    stuck = exhausted(
        at(1),
        win("five_hour", 0, None),
        win("seven_day", 50, None),
        win("weekly:Fable", 100, at(120)),
        release=None,
        fable=at(120),
    )
    # released only after the 7 days, its window too
    late = exhausted(at(2), win("five_hour", 100, at(8 * DAY)), release=at(8 * DAY), fable=at(8 * DAY))
    # only to look at: a week that resets exactly at the end of the preview
    ending = sample(at(3), win("five_hour", 0, None), win("seven_day", 80, END))
    state_of(hub).history = answer(
        [{"id": primary, "samples": [stuck]}, {"id": team, "samples": [late]}, {"id": look, "samples": [ending]}]
    )
    shown, marks = lines(foreseen(tool))
    assert shown == {text(NOW): 0.0, text(END): 0.0}
    assert marks == {50: None, 75: None, 100: None}
    viewed, view_marks = lines(foreseen(tool), "view")
    assert viewed == {text(NOW): pytest.approx(20.0), text(END): pytest.approx(100.0)}
    assert view_marks == {50: text(END), 75: text(END), 100: text(END)}
    # for Fable: released at 14:00 with 5 hours 100 % times the fuller week (50 %): (50 + 0) / 2
    fable_shown, fable_marks = lines(foreseen(tool, "--fable"))
    assert fable_shown == {text(NOW): 0.0, text(at(120)): pytest.approx(25.0), text(END): pytest.approx(25.0)}
    assert fable_marks == {50: None, 75: None, 100: None}


def test_the_binding_week_changes_over_time_and_a_passed_release_counts_as_in_the_course() -> None:
    """With `--fable` the fuller of the week and the week of Fable binds at each time; a record's release that has
    passed already counts as the course counts it (`figure`): usable again from now on."""
    now = ms(NOW)
    fable = subhistory.record_sample(
        sample(at(1), win("five_hour", 0, at(60)), win("seven_day", 30, at(2 * DAY)), win("weekly:Fable", 80, at(DAY)))
    )
    found = subpreview.line([fable], True, now)
    assert [point["free_percent"] for point in found["points"]] == pytest.approx([20.0, 70.0, 100.0, 100.0])
    assert [point["at"] for point in found["points"]] == [text(NOW), text(at(DAY)), text(at(2 * DAY)), text(END)]
    assert subpreview.changes([fable], False, now) == [ms(at(60)), ms(at(2 * DAY))]
    passed = subhistory.record_sample(exhausted(at(1), win("five_hour", 10, at(2 * DAY)), release=at(-60)))
    assert subpreview.released(passed, False, now, ms(END)) is passed
    points = subpreview.line([passed], False, now)["points"]
    assert [(point["at"], point["free_percent"]) for point in points] == [
        (text(NOW), pytest.approx(90.0)),
        (text(at(2 * DAY)), pytest.approx(100.0)),
        (text(END), pytest.approx(100.0)),
    ]


def test_an_exhausted_subscription_without_a_counted_window_stays_at_zero() -> None:
    """A token file and a record exhausted until 13:00 that name no counted window: no product to count with after the
    release, so each stays in the mean with its 0 % instead of dropping out of it."""
    now = ms(NOW)
    bare = subpreview.file_sample(
        {"at": text(at(1)), "entry": entry("bare", state="exhausted", used=None, until=text(at(60)), fable=None)}
    )
    assert bare is not None
    assert (bare["windows"], bare["until"]) == ([], ms(at(60)))
    assert subpreview.released(bare, False, now, ms(END))["usage"] == "exhausted"
    own = subhistory.record_sample(sample(at(1), win("five_hour", 50, at(120)), win("seven_day", 0, None)))
    found = subpreview.line([own, bare], False, now)
    assert [(point["at"], point["free_percent"]) for point in found["points"]] == [
        (text(NOW), pytest.approx(25.0)),
        (text(at(120)), pytest.approx(50.0)),
        (text(END), pytest.approx(50.0)),
    ]
    # a record with only a week of another model, released at 13:00: `figure` would release it into no figure
    model = subhistory.record_sample(exhausted(at(1), win("weekly:Opus", 100, at(60)), release=at(60)))
    assert subpreview.released(model, False, now, ms(END))["release"] is None
    assert [point["free_percent"] for point in subpreview.line([own, model], False, now)["points"]] == pytest.approx(
        [25.0, 50.0, 50.0]
    )
    # one released already an hour ago counts now as the course counts it: usable without a figure, left out
    passed = subhistory.record_sample(exhausted(at(1), win("weekly:Opus", 100, at(-60)), release=at(-60)))
    assert subpreview.released(passed, False, now, ms(END)) is passed
    assert subhistory.figure(passed, False, now) is None
    assert [point["free_percent"] for point in subpreview.line([own, passed], False, now)["points"]] == pytest.approx(
        [50.0, 100.0, 100.0]
    )


def test_a_category_without_a_figure_has_points_but_no_milestones(tool: Tool, hub: HubFake, account: User) -> None:
    primary, team, _look = seed(hub, account)
    # unreadable: counted in no total, now or later; a record without a sample and a malformed item count nowhere
    noise: Any = "noise"
    state_of(hub).history = answer(
        [
            {"id": primary, "samples": [sample(at(1), win("five_hour", 5, at(60)), unreadable=True)]},
            {"id": team, "samples": []},
            noise,
        ]
    )
    shown, marks = lines(foreseen(tool))
    assert shown == {text(NOW): None, text(END): None}
    assert marks == {}
    # nothing measured: no line at all
    state_of(hub).history = answer([])
    assert foreseen(tool)["lines"] == []


def test_token_files_count_for_the_operator_with_their_releases(tool: Tool, hub: HubFake, account: User) -> None:
    _primary, team, _look = seed(hub, account)
    fable_release = {"used_percent": 50, "resets_at": None, "release": text(at(120))}
    # exhausted until 13:00, for Fable until 14:00 (the later of both); its one window is free after that
    seat = entry("seat-a", state="exhausted", used=0, until=text(at(60)), fable=fable_release)
    # named like the own subscription "Team": that subscription while it has no measurement of its own; the newer
    # sample counts
    named_old, named = entry("TEAM", used=80), entry("TEAM", used=60)
    files = [
        file("seat-a", (1, seat)),
        file("TEAM", (2, named), (1, named_old)),
        file("never", (1, entry("never", fetched_at=None))),
    ]
    elsewhere = [file("seat-z", (1, entry("seat-z", used=0)))]
    operator = [{"org_id": ORG, "subscriptions": files}, {"org_id": OTHER, "subscriptions": elsewhere}]
    state_of(hub).history = answer([{"id": team, "samples": []}], operator)
    # without the role the token files count nowhere: nothing is measured (the lines of the course, without a figure)
    assert lines(foreseen(tool)) == ({text(NOW): None, text(END): None}, {})
    grant_inviter(hub, account.id, "operator")
    platform_entry(hub, type="org_operator_subscriptions", org=ORG, granted=True)
    shown, marks = lines(foreseen(tool))
    # "Team" by its file 40 %, seat-a 0 % until 13:00 and 100 % after
    assert shown == {text(NOW): pytest.approx(20.0), text(at(60)): pytest.approx(70.0), text(END): pytest.approx(70.0)}
    assert marks == {50: text(at(60)), 75: None, 100: None}
    fable_shown, _ = lines(foreseen(tool, "--fable"))
    assert fable_shown == {
        text(NOW): pytest.approx(20.0),
        text(at(120)): pytest.approx(45.0),
        text(END): pytest.approx(45.0),
    }


def test_the_releases_of_a_token_file() -> None:
    """A token file's release (`operatorRow`) and its release for Fable (`fileFable`: the later of the file's own and
    that of its used-up window), on its entry and on each later one; only the preview counts them (`until`), the course
    keeps the snapshot's state (`release` stays empty)."""
    fable = {"used_percent": 50, "resets_at": None, "release": text(at(120))}

    def read(label: str, **fields: Any) -> Json:
        found = subpreview.file_sample({"at": text(at(1)), "entry": entry(label, **fields)})
        assert found is not None
        return found

    both = read("a", state="exhausted", until=text(at(60)), fable=fable)
    assert (both["until"], both["fable_usage"], both["fable_until"]) == (ms(at(60)), "exhausted", ms(at(120)))
    assert (both["release"], both["fable_release"]) == (None, None)
    window = read("b", fable=fable)
    assert (window["until"], window["fable_usage"], window["fable_until"]) == (None, "exhausted", ms(at(120)))
    open_ended = read("c", state="exhausted", fable={**fable, "release": None})
    assert (open_ended["until"], open_ended["fable_usage"], open_ended["fable_until"]) == (None, "exhausted", None)
    blocked = read("d", state="blocked", fable=fable)
    assert (blocked["usage"], blocked["fable_usage"], blocked["fable_until"]) == ("other", "other", None)
    plain = read("e", state="exhausted", fable=None)
    assert (plain["fable_usage"], plain["fable_until"]) == (None, None)
    # the entries the hub computed after later resets carry theirs too, in their order
    later = subpreview.file_sample(
        {
            "at": text(at(1)),
            "entry": entry("f", state="exhausted", until=text(at(30)), fable=None),
            "later": [
                {"from": text(at(5)), "entry": entry("f", state="exhausted", until=text(at(90)), fable=None)},
                {"from": text(at(3)), "entry": entry("f", state="exhausted", until=text(at(50)), fable=None)},
            ],
        }
    )
    assert later is not None
    assert [(start, found["until"]) for start, found in later["later"]] == [
        (ms(at(3)), ms(at(50))),
        (ms(at(5)), ms(at(90))),
    ]
    # the preview starts from the entry of now (12:07: the one from 12:05 on)
    current = subpreview._now([], [later], ms(NOW))
    assert current is not None
    assert current["until"] == ms(at(90))


def test_malformed_answers(tool: Tool, hub: HubFake, account: User) -> None:
    seed(hub, account)
    good = sample(at(1), win("five_hour", 1))
    cases: list[Json] = [
        answer([{"id": "x", "samples": [{**good, "state": None}]}]),
        {"subscriptions": [], "operator": None},
        {"subscriptions": [], "operator": ["noise"]},
    ]
    for broken in cases:
        state_of(hub).history = broken
        assert tool.run("subscriptions", "history", "--preview")[1]["reason"] == "response_invalid", broken
    grant_inviter(hub, account.id, "operator")
    platform_entry(hub, type="org_operator_subscriptions", org=ORG, granted=True)
    for items in (None, ["noise"]):
        state_of(hub).history = answer([], [{"org_id": ORG, "subscriptions": items}])
        assert tool.run("subscriptions", "history", "--preview")[1]["reason"] == "response_invalid", items
