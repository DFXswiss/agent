"""U-HUB-subscriptions (summary, SUB-SUMMARY, ADR-091 sections 3-3d): the rules of `agent_hub.subscriptions.summary`
one by one - the query, the rows of records and token files, the one figure of a subscription with its factors, the
totals per category and provider, the orders of "Sorted by", the preview of the next 7 days and the course. The route
with a real PostgreSQL is `test_subscription_summary.py`."""

from __future__ import annotations

import gc
import itertools
import random
import time
from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.credentials.records import MAX_SUBSCRIPTIONS
from agent_hub.crypto.encoding import parse_time
from agent_hub.errors import HubError
from agent_hub.subscriptions import course as courses
from agent_hub.subscriptions import history, summary
from agent_hub.subscriptions.summary import (
    FULLEST,
    UNVERIFIABLE,
    VERIFIED,
    VIEW,
    WORKSPACE,
    Course,
    FileSample,
    Reading,
    RecordSample,
    Row,
    Usage,
    Window,
)

NOW = summary.ms_of(parse_time("2026-11-21T12:00:00.000Z"))
H = 3_600_000
ID = "0193002d-0000-7000-8000-000000000001"
OTHER = "0193002d-0000-7000-8000-000000000002"


def win(name: str, used: float, resets: int | None = None) -> Window:
    return Window(name, used, resets)


def row(
    key: str = ID,
    *windows: Window,
    state: str | None = "usable",
    release: int | None = None,
    category: str = WORKSPACE,
    verdict: str = VERIFIED,
    at: int = NOW - 60_000,
    unreadable: bool = False,
    read: bool = True,
    fable: Usage | None = None,
    name: str | None = None,
) -> Row:
    usage = None if state is None else Usage(state, None, release)
    return Row(
        key=key,
        source="record",
        category=category,
        verdict=verdict,
        reading=Reading(at, unreadable, tuple(windows)) if read else None,
        usage=usage,
        fable_usage=fable if fable is not None else usage,
        fable_windows=None,
        name=name,
        entry=None,
    )


def entry(label: str, state: str = "usable", **fields: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "label": label,
        "state": state,
        "readable": True,
        "used_percent": 40,
        "resets_at": "2026-11-21T14:00:00.000Z",
        "limited_at": None,
        "until": None,
        "fetched_at": "2026-11-21T11:59:00.000Z",
        "fable": {"used_percent": 60, "resets_at": "2026-11-22T12:00:00.000Z", "release": None},
    }
    found.update(fields)
    return found


# --- the query ---


def test_the_query_brings_the_names_and_the_range_and_no_verdict_of_the_client() -> None:
    now = parse_time("2026-11-21T12:00:00.000Z")
    # `skip` and `unloaded` of older clients are not read (owner rule 2026-12-10): not even checked
    found = summary.checked(
        {"skip": "not-an-id", "unloaded": OTHER, "names": f"{ID}:{'a' * 16},{OTHER}:{'b' * 16}", "since": None}, now
    )
    assert (found.names, found.range) == ({ID: "a" * 16, OTHER: "b" * 16}, None)
    assert not hasattr(found, "skip")
    assert not hasattr(found, "unloaded")
    empty = summary.checked({"skip": "", "names": None}, now)
    assert empty.names == {}
    for name in ("1h", "5h", "24h", "7d", "30d", "90d"):
        assert summary.checked({"range": name}, now).range == courses.RANGES[name]
    # a client of an older release asks with the span of a range, with or without its lead step (`course.matching`)
    assert summary.checked({"since": "2026-11-21T11:00:00.000Z", "step": "300"}, now).range == courses.RANGES["1h"]
    lead = {"since": "2026-11-21T10:55:00.000Z", "until": "2026-11-21T12:00:00.000Z", "step": "300"}
    assert summary.checked(lead, now).range == courses.RANGES["1h"]
    days = {"since": "2026-08-23T06:00:00.000Z", "until": "2026-11-21T12:00:00.000Z", "step": "21600"}
    assert summary.checked(days, now).range == courses.RANGES["90d"]
    # the chart's preview as long as its range (`ahead`, seconds), only with a range
    assert empty.ahead is None
    assert summary.checked({"range": "1h", "ahead": "3600"}, now).ahead == 3_600_000
    ahead = summary.checked({"since": "2026-11-21T11:00:00.000Z", "step": "300", "ahead": "3600"}, now).ahead
    assert ahead == 3_600_000


@pytest.mark.parametrize(
    ("params", "pointer"),
    [
        ({"names": ",".join([f"{ID}:{'a' * 16}"] * (MAX_SUBSCRIPTIONS + 1))}, "/names"),
        ({"names": ID}, "/names"),
        ({"names": f"{ID}:{'A' * 16}"}, "/names"),
        ({"names": f"x:{'a' * 16}"}, "/names"),
        ({"names": f"{ID}:{'a' * 16},{ID}:{'b' * 16}"}, "/names"),
        ({"until": "2026-11-21T11:00:00.000Z"}, "/since"),
        ({"since": "2026-11-21T11:00:00.000Z"}, "/step"),
        ({"ahead": "3600"}, "/ahead"),
        ({"since": "2026-11-21T11:00:00.000Z", "step": "300", "ahead": "0"}, "/ahead"),
        ({"since": "2026-11-21T11:00:00.000Z", "step": "300", "ahead": str(92 * 86_400 + 1)}, "/ahead"),
        # the ranges of the page only (`course.RANGES`), and a span of an older client only as one of them
        ({"range": "2h"}, "/range"),
        ({"range": ""}, "/range"),
        ({"range": "1h", "since": "2026-11-21T11:00:00.000Z", "step": "300"}, "/range"),
        ({"since": "2026-11-21T10:00:00.000Z", "step": "300"}, "/step"),
        ({"since": "2026-11-21T11:00:00.000Z", "step": "600"}, "/step"),
        # SUB-VARIANT: only `general` or `fable`
        ({"variant": "both"}, "/variant"),
        ({"variant": ""}, "/variant"),
    ],
)
def test_a_malformed_query_is_refused_with_its_pointer(params: dict[str, str], pointer: str) -> None:
    with pytest.raises(HubError) as raised:
        summary.checked(params, parse_time("2026-11-21T12:00:00.000Z"))
    assert (raised.value.code, raised.value.detail) == ("request_invalid", {"pointers": [pointer]})


def test_a_name_is_recognised_by_its_key_in_lower_case() -> None:
    assert summary.name_key("Seat-A") == summary.name_key("seat-a") == summary.name_key("SEAT-a")
    assert len(summary.name_key("x")) == 16
    assert summary.name_key("x") != summary.name_key("y")
    assert summary.when(None) is None
    assert summary.ms(None) is None
    assert summary.when(NOW) == "2026-11-21T12:00:00.000Z"


# --- the rows ---


def test_a_reading_and_a_state_as_the_list_names_them() -> None:
    assert summary.reading_of(None) is None
    assert summary.usage_of(None) is None
    found = summary.reading_of(
        {
            "fetched_at": "2026-11-21T11:00:00.000Z",
            "unreadable": False,
            "windows": [
                {"window": "weekly:Fable", "used_percent": 5, "resets_at": None},
                {"window": "seven_day", "used_percent": 10, "resets_at": "2026-11-22T12:00:00.000Z"},
                {"window": "odd window", "used_percent": 99, "resets_at": None},
                {"window": "five_hour", "used_percent": 20, "resets_at": None},
            ],
        }
    )
    assert found is not None
    assert [window.window for window in found.windows] == ["five_hour", "seven_day", "weekly:Fable"]
    assert found.windows[1].resets == NOW + 24 * H
    exhausted = {"usable": False, "binding": "weekly:Fable", "release": "2026-11-21T13:00:00.000Z"}
    # the week of Fable binds only for Fable; another binding the rule cannot name is none
    assert summary.usage_of(exhausted) == Usage("exhausted", None, NOW + H)
    assert summary.usage_of(exhausted, fable=True) == Usage("exhausted", "weekly:Fable", NOW + H)
    assert summary.usage_of({"usable": True, "binding": "seven_day", "release": None}) == Usage(
        "usable", "seven_day", None
    )
    assert summary.usage_of({"usable": True, "binding": None, "release": None}, fable=True) == Usage(
        "usable", None, None
    )


def test_a_token_file_is_a_row_of_its_fullest_window_and_its_fable_state() -> None:
    usable = summary.file_row(entry("seat-a"))
    assert (usable.key, usable.source, usable.category, usable.name) == ("operator:seat-a", "operator", WORKSPACE, None)
    assert usable.reading == Reading(NOW - 60_000, False, (Window(FULLEST, 40, NOW + 2 * H),))
    assert usable.usage == Usage("usable", FULLEST, None)
    assert usable.fable_usage == Usage("usable", FULLEST, None)
    assert usable.fable_windows == (Window(FULLEST, 60, NOW + 24 * H),)
    # exhausted until a time; for Fable the later of it and the release of its used-up window
    used_up = summary.file_row(
        entry(
            "seat-b",
            "exhausted",
            until="2026-11-21T13:00:00.000Z",
            fable={"used_percent": 100, "resets_at": None, "release": "2026-11-21T15:00:00.000Z"},
        )
    )
    assert used_up.usage == Usage("exhausted", FULLEST, NOW + H)
    assert used_up.fable_usage == Usage("exhausted", FULLEST, NOW + 3 * H)
    # usable but its week of Fable used up: exhausted for Fable only
    fable_only = summary.file_row(
        entry("seat-c", fable={"used_percent": 100, "resets_at": None, "release": "2026-11-21T15:00:00.000Z"})
    )
    assert (fable_only.usage.state, fable_only.fable_usage) == ("usable", Usage("exhausted", FULLEST, NOW + 3 * H))  # type: ignore[union-attr]
    # exhausted without a known end: no release
    unknown = summary.file_row(entry("seat-d", "exhausted"))
    assert (unknown.usage, unknown.fable_usage) == (
        Usage("exhausted", FULLEST, None),
        Usage("exhausted", FULLEST, None),
    )
    # a state that is neither counts as neither; nothing measured, never read
    blocked = summary.file_row(
        entry(
            "seat-e",
            "blocked",
            used_percent=None,
            fetched_at=None,
            readable=False,
            fable={"used_percent": None, "resets_at": None, "release": None},
        )
    )
    assert (blocked.reading, blocked.usage, blocked.fable_usage, blocked.fable_windows) == (
        None,
        Usage("other", None, None),
        Usage("other", None, None),
        (),
    )
    assert summary.file_row(entry("seat-f", readable=False)).reading.unreadable  # type: ignore[union-attr]


def test_the_switch_fable_keeps_the_windows_fable_use_counts_in() -> None:
    fable_usage = Usage("exhausted", "weekly:Fable", NOW + H)
    record = row(
        ID,
        win("five_hour", 10),
        win("seven_day", 20),
        win("weekly:Fable", 30),
        win("weekly:opus", 50),
        fable=fable_usage,
    )
    off, on = summary.for_fable([record], False)[0], summary.for_fable([record], True)[0]
    assert [window.window for window in off.reading.windows] == ["five_hour", "seven_day", "weekly:opus"]  # type: ignore[union-attr]
    assert off.usage == record.usage
    assert [window.window for window in on.reading.windows] == ["five_hour", "seven_day", "weekly:Fable"]  # type: ignore[union-attr]
    assert on.usage == fable_usage
    file = summary.file_row(entry("seat-a"))
    assert summary.for_fable([file], True)[0].reading.windows == file.fable_windows  # type: ignore[union-attr]
    unmeasured = row(OTHER, read=False, fable=fable_usage)
    assert summary.for_fable([unmeasured], True)[0].usage == fable_usage
    assert summary.for_fable([unmeasured], False)[0] == unmeasured


def test_a_token_file_named_like_a_record_is_that_record() -> None:
    read = {"fetched_at": "2026-11-21T11:00:00.000Z"}
    files = summary.newest_files(
        [
            [entry("seat-a", fetched_at=None), entry("seat-b", **read)],
            # the newer read of a second organization wins, an older or equal one does not
            [entry("seat-a", **read), entry("seat-b", fetched_at=None)],
            [entry("seat-a", used_percent=1, **read)],
        ]
    )
    assert [(item["label"], item["fetched_at"], item["used_percent"]) for item in files] == [
        ("seat-a", read["fetched_at"], 40),
        ("seat-b", read["fetched_at"], 40),
    ]
    unread = row(ID, read=False, name=summary.name_key("SEAT-A"), state=None)
    measured = row(OTHER, win("seven_day", 1), name=summary.name_key("seat-b"))
    found = summary.subscription_rows([unread, measured], [*files, entry("seat-c")])
    # the record without a reading takes the file's; one with its own keeps it; another file is listed
    assert [item.key for item in found] == [ID, OTHER, "operator:seat-c"]
    assert found[0].reading.windows[0].window == FULLEST  # type: ignore[union-attr]
    assert found[0].usage.state == "usable"  # type: ignore[union-attr]
    assert found[1] == measured


# --- one subscription ---


def test_the_factors_of_a_figure_bind_only_the_fuller_week() -> None:
    windows = [win("weekly:Fable", 40), win("seven_day", 40), win("five_hour", 50, NOW - 1), win("five_hour", 99)]
    found = summary.factors(windows, NOW)
    # once each, ordered; a passed reset is free again; on a tie the week of Fable binds
    assert [(f.window.window, f.free, f.reset, f.binds) for f in found] == [
        ("five_hour", 100.0, True, True),
        ("seven_day", 60.0, False, False),
        ("weekly:Fable", 60.0, False, True),
    ]
    assert [f.binds for f in summary.factors([win("seven_day", 70), win("weekly:Fable", 40)], NOW)] == [True, False]
    assert summary.window_product(windows, NOW) == pytest.approx(60.0)
    assert summary.window_product([win("weekly:opus", 10)], NOW) is None
    assert [window.window for window in summary.uncounted([win("weekly:opus", 1), win("seven_day", 1)])] == [
        "weekly:opus"
    ]
    assert summary.free_percent(120, None, NOW) == 0.0


def test_the_tightest_reset_is_the_one_of_the_least_left_and_on_a_tie_the_later() -> None:
    assert summary.tightest_reset([win("five_hour", 80, NOW + H), win("seven_day", 20, NOW + 9 * H)], NOW) == NOW + H
    assert (
        summary.tightest_reset([win("five_hour", 50, NOW + H), win("seven_day", 50, NOW + 9 * H)], NOW) == NOW + 9 * H
    )
    assert summary.tightest_reset([win("five_hour", 50, None), win("seven_day", 50, NOW + 9 * H)], NOW) == NOW + 9 * H
    assert summary.tightest_reset([win("five_hour", 50, NOW + H), win("seven_day", 50, None)], NOW) == NOW + H
    assert summary.tightest_reset([], NOW) is None


def test_the_one_figure_of_a_subscription() -> None:
    usable = row(ID, win("five_hour", 50, NOW + H), win("seven_day", 50, NOW + 5 * H))
    assert summary.account_free(usable, NOW) == summary.Figure(25.0, True, NOW + 5 * H)
    exhausted = row(ID, win("five_hour", 100, NOW + H), state="exhausted", release=NOW + H)
    assert summary.account_free(exhausted, NOW) == summary.Figure(0.0, False, NOW + H)
    # a release that has passed is unknown; an exhausted one counts without a reading too
    assert summary.account_free(replace(exhausted, reading=None, usage=Usage("exhausted", None, NOW - 1)), NOW) == (
        summary.Figure(0.0, False, None)
    )
    assert summary.account_free(row(ID, win("seven_day", 1), state=None), NOW) is None
    assert summary.account_free(row(ID, read=False), NOW) is None
    assert summary.account_free(row(ID, win("seven_day", 1), unreadable=True), NOW) is None
    assert summary.account_free(row(ID, win("weekly:opus", 1)), NOW) is None
    assert summary.account_free(row(ID, win("seven_day", 1), state="other"), NOW) == summary.Figure(0.0, False, None)


# --- totals ---


def _rows() -> list[Row]:
    return [
        row("a", win("seven_day", 50, NOW + 5 * H), at=NOW - 2 * H),
        row("b", win("seven_day", 100, NOW + 3 * H), state="exhausted", release=NOW + 3 * H),
        row("c", win("seven_day", 100, NOW + H), state="exhausted", release=NOW + H),
        row("d", read=False),
        row("e", win("seven_day", 10), unreadable=True),
        row("f", win("weekly:opus", 10)),
        row("g", win("seven_day", 10), verdict=UNVERIFIABLE, state=None),
        row("h", win("seven_day", 20, NOW + 2 * H), category=VIEW),
    ]


def test_the_totals_of_a_category() -> None:
    """Every call has the rows of one category, as `sections` gives them: the workspace ones, then the one only to
    look at."""
    workspace = [found for found in _rows() if found.category == WORKSPACE]
    found = summary.totals(workspace, NOW)
    assert found["headline"] == {
        "free_percent": pytest.approx(50 / 3),
        "accounts": 3,
        "measured_at": summary.when(NOW - 2 * H),
    }
    assert {
        key: found[key] for key in ("unreadable", "counted", "view_only", "unverifiable", "usable", "next_release")
    } == {
        "unreadable": 1,
        "counted": 6,
        "view_only": 0,
        "unverifiable": 1,
        "usable": 4,
        "next_release": summary.when(NOW + H),
    }
    assert [(item["key"], item["left"]) for item in found["subscriptions"]] == [
        ("a", None),
        ("b", None),
        ("c", None),
        ("d", "unmeasured"),
        ("e", "unreadable"),
        ("f", "no-figure"),
        ("g", "unverifiable"),
    ]
    view = summary.totals([found for found in _rows() if found.category == VIEW], NOW)
    assert view["headline"]["free_percent"] == 80.0
    assert view["headline"]["accounts"] == 1
    assert (view["counted"], view["view_only"], view["usable"]) == (0, 1, 0)
    assert [(item["key"], item["left"]) for item in view["subscriptions"]] == [("h", None)]
    assert summary.totals([row("x", read=False)], NOW)["headline"] is None
    assert summary.totals([], NOW)["next_release"] is None


def test_the_sections_and_the_lines_of_the_page() -> None:
    found = summary.sections(_rows(), NOW)
    assert [section["category"] for section in found] == [WORKSPACE, VIEW]
    assert [group["provider"] for group in found[0]["groups"]] == ["claude"]
    assert found[1]["headline"]["free_percent"] == 80.0
    assert summary.line_totals(_rows(), NOW) == {
        (WORKSPACE, "claude"): pytest.approx(50 / 3),
        (VIEW, "claude"): 80.0,
    }
    assert summary.sections([row("h", category=VIEW, read=False)], NOW)[0]["category"] == VIEW


def test_the_orders_of_sorted_by() -> None:
    rows = [
        row("usable-low", win("seven_day", 90)),
        row("unknown", read=False),
        row("later", win("seven_day", 100), state="exhausted", release=NOW + 3 * H),
        row("never", win("seven_day", 100), state="exhausted"),
        row("sooner", win("seven_day", 100), state="exhausted", release=NOW + H),
        row("usable-high", win("seven_day", 10)),
    ]
    found = summary.orders(rows, NOW)
    # the three used up have one figure (0 %): one rank, the client orders them by name
    assert [(item["key"], item["rank"]) for item in found["least_free"]] == [
        ("later", 0),
        ("never", 0),
        ("sooner", 0),
        ("usable-low", 1),
        ("usable-high", 2),
        ("unknown", 3),
    ]
    # usable now: one rank; then by the time usable again, an unknown time after them, none last
    assert [(item["key"], item["rank"]) for item in found["usable_again"]] == [
        ("usable-low", 0),
        ("usable-high", 0),
        ("sooner", 1),
        ("later", 2),
        ("never", 3),
        ("unknown", 4),
    ]


# --- preview ---


def test_the_preview_recovers_at_the_resets_and_releases() -> None:
    rows = [
        row("a", win("five_hour", 100, NOW + H), win("seven_day", 50, NOW + 2 * H), state="exhausted", release=NOW + H),
        # exhausted without a counted window: 0 % until its release, then without a figure, as the page counts it
        row("b", win("weekly:opus", 100), state="exhausted", release=NOW + H),
        # a change after the preview is no point
        row("c", win("seven_day", 0, NOW + 8 * 24 * H)),
    ]
    lines = [(WORKSPACE, "claude"), (VIEW, "claude")]
    found = summary.preview(rows, lines, NOW)
    assert (found["from"], found["to"]) == (summary.when(NOW), summary.when(NOW + summary.PREVIEW_MS))
    assert found["x"] == [summary.when(NOW), summary.when(NOW + H), summary.when(NOW + 2 * H), found["to"]]
    workspace, view = found["lines"]
    assert workspace["values"] == [pytest.approx(100 / 3), 75.0, 100.0, 100.0]
    assert [item["at"] for item in workspace["milestones"]] == [
        summary.when(NOW + H),
        summary.when(NOW + H),
        summary.when(NOW + 2 * H),
    ]
    assert (view["values"], view["milestones"], view["held"]) == ([None, None, None, None], None, [])
    assert workspace["held"] == []
    # a subscription the page leaves out (here: not measured) has no moment of its own
    assert summary.changes([row("x", read=False, state="exhausted", release=NOW + H)], NOW) == []
    measured = row("x", win("seven_day", 1, NOW + 2 * H), state="exhausted", release=NOW + H)
    assert summary.changes([measured], NOW) == [NOW + H, NOW + 2 * H]
    # a moment at which no line changes is no point of its own
    steady = summary.preview(
        [row("a", win("seven_day", 0)), row("v", win("seven_day", 50, NOW + H), category=VIEW)], lines[:1], NOW
    )
    assert steady["x"] == [summary.when(NOW), steady["to"]]
    assert steady["lines"][0]["milestones"] == [{"mark": mark, "at": summary.when(NOW)} for mark in summary.MARKS]


def test_the_chart_preview_is_as_long_as_the_range() -> None:
    rows = [row("a", win("five_hour", 100, NOW + H), win("seven_day", 50, NOW + 30 * H))]
    lines = [(WORKSPACE, "claude")]
    # 24 hours: the reset in 1 hour is a point, the one in 30 hours lies beyond the end
    day = summary.preview(rows, lines, NOW, 24 * H)
    assert (day["to"], day["x"]) == (
        summary.when(NOW + 24 * H),
        [summary.when(NOW), summary.when(NOW + H), summary.when(NOW + 24 * H)],
    )
    assert day["lines"][0]["values"] == [0.0, 50.0, 50.0]
    assert [mark["at"] for mark in day["lines"][0]["milestones"]] == [summary.when(NOW + H), None, None]
    # the variant: `ahead` only with a length, `preview` keeps the 7 days
    with_ahead = summary.variant(rows, False, NOW, None, 24 * H)
    assert with_ahead["ahead"] == day
    assert with_ahead["preview"]["to"] == summary.when(NOW + summary.PREVIEW_MS)
    assert summary.variant(rows, False, NOW, None)["ahead"] is None


def _many(count: int, seed: int) -> list[Row]:
    """`count` subscriptions of every kind the preview meets, each with resets and a release of its own."""
    chosen = random.Random(seed)
    found = []
    for index in range(count):
        resets = [NOW + chosen.randrange(1, 9 * 24 * 60) * 60_000 for _ in range(3)]
        windows = (
            win("five_hour", chosen.choice([0, 37.5, 100]), resets[0]),
            win("seven_day", chosen.uniform(0, 100), resets[1]),
            win("weekly:fable", chosen.uniform(0, 100), resets[2]),
            win("weekly:opus", 100, NOW + H),
        )
        state = chosen.choice(["usable", "usable", "exhausted", "other", None])
        found.append(
            row(
                f"{index:04d}",
                *(windows if chosen.random() > 0.1 else windows[3:]),
                state=state,
                release=NOW + chosen.randrange(-H, 8 * 24 * H) if state == "exhausted" else None,
                category=chosen.choice([WORKSPACE, WORKSPACE, VIEW]),
                verdict=chosen.choice([VERIFIED] * 8 + [UNVERIFIABLE]),
                unreadable=chosen.random() < 0.05,
                read=chosen.random() > 0.05,
            )
        )
    return found


def _every_moment(rows: list[Row], lines: list[tuple[str, str]]) -> list[list[float | None]]:
    """The values of the lines at every moment of the preview, each computed from all rows anew: at now the page's
    headline (`line_totals`), after it the mean of every subscription's figure then (`outlook_figure`)."""
    end = NOW + summary.PREVIEW_MS
    moments = [NOW, *(at for at in summary.changes(rows, NOW) if at < end), end]
    totals = summary.line_totals(rows, NOW)
    found = []
    for at in moments:
        point: list[float | None] = []
        for category, provider in lines:
            figures = [
                summary.outlook_figure(summary.outlook(item, NOW), at) for item in rows if item.category == category
            ]
            counted = [figure for figure in figures if figure is not None]
            mean = sum(counted) / len(counted) if counted and provider == "claude" else None
            point.append(totals.get((category, provider)) if at == NOW else mean)
        found.append(point)
    return found


@pytest.mark.parametrize("seed", range(5))
def test_the_preview_kept_per_moment_equals_every_moment_computed_anew(seed: int) -> None:
    rows = _many(60, seed)
    lines = [(WORKSPACE, "claude"), (VIEW, "claude"), (WORKSPACE, "other")]
    for fable in (False, True):
        shown = summary.for_fable(rows, fable)
        found = summary.preview(shown, lines, NOW)
        expected = _every_moment(shown, lines)
        # the points the preview keeps are exactly those of the values computed anew at every moment, bit for bit
        points = [list(point) for point in zip(*(line["values"] for line in found["lines"]), strict=True)]
        kept = [expected[0], *(point for previous, point in itertools.pairwise(expected[:-1]) if point != previous)]
        assert points == [*kept, expected[-1]]
        assert found["lines"][2]["values"] == [None] * len(found["x"])


@pytest.mark.timing  # it bounds the time of the figures of 200 subscriptions (CONTRIBUTING: `timing`)
def test_the_figures_of_200_subscriptions_take_little_time() -> None:
    rows = _many(MAX_SUBSCRIPTIONS, 7)
    assert len(summary.changes(rows, NOW)) > MAX_SUBSCRIPTIONS
    now = summary.EPOCH + timedelta(milliseconds=NOW)
    started = time.perf_counter()
    summary.compute(summary.Inputs(rows), summary.checked({}, now), now)
    assert time.perf_counter() - started < 0.5


# --- course ---


def _sample(at: int, used: float, state: Usage | None = None) -> RecordSample:
    usage = state or Usage("usable", None, None)
    return RecordSample(at, Reading(at, False, (win("seven_day", used),)), usage, usage)


def _file(
    at: int, read: int | None, used: float = 40, later: tuple[tuple[int, dict[str, Any]], ...] = ()
) -> FileSample:
    return FileSample(at, entry("seat-a", used_percent=used, fetched_at=summary.when(read)), later)


def rows_at(course: Course, rows: list[Row], at: int) -> list[Row]:
    """Every row as it was at `at` (as `course_charts` resolves them per step)."""
    found = summary.sources(course, rows)
    return [summary.measured(item, source.before(at), at) for item, source in zip(rows, found, strict=True)]


def test_a_row_as_it_was_at_a_time() -> None:
    course = Course(
        records={ID: [_sample(NOW - 3 * H, 10, Usage("exhausted", None, NOW - 2 * H)), _sample(NOW - H, 30)]},
        files={"seat-a": [_file(NOW - 2 * H, NOW - 2 * H), _file(NOW - H, None)]},
    )
    record = row(ID, name=summary.name_key("other"))
    named = row(OTHER, name=summary.name_key("Seat-A"))
    unnamed = row(OTHER)
    file = summary.file_row(entry("seat-a"))
    found = rows_at(course, [record, named, unnamed, file], NOW - 90 * 60_000)
    # the newest sample before the time; a used-up state whose release passed is usable again
    assert found[0].reading.windows[0].used == 10  # type: ignore[union-attr]
    assert found[0].usage == Usage("usable", None, None)
    # a record without a sample of its own: the token file named like it, the newest read sample
    assert found[1].reading.windows[0].used == 40  # type: ignore[union-attr]
    assert found[1].usage.binding == FULLEST  # type: ignore[union-attr]
    assert (found[2].reading, found[2].usage) == (None, None)
    assert found[3].reading.at == NOW - 2 * H  # type: ignore[union-attr]
    # a file never read counts only without a read one
    only_unread = Course({}, {"seat-a": [_file(NOW - H, None)]})
    assert rows_at(only_unread, [file], NOW)[0].reading is None
    [source] = summary.sources(only_unread, [named])
    assert source.before(NOW) is not None
    # no file of its name, a file the course has no sample of: nothing
    assert [found.before(NOW) for found in summary.sources(Course({}, {"seat-b": []}), [named, file])] == [None, None]
    assert summary.Series([]).before(NOW) is None


def test_a_token_file_sample_counts_with_its_entry_after_a_reset() -> None:
    later = ((NOW - 30 * 60_000, entry("seat-a", used_percent=5)),)
    sample = _file(NOW - H, NOW - H, 90, later)
    assert summary.entry_at(sample, NOW - 45 * 60_000)["used_percent"] == 90
    assert summary.entry_at(sample, NOW)["used_percent"] == 5


def test_the_course_has_a_gap_where_nothing_was_measured() -> None:
    step = 15 * 60_000
    since = NOW - 3 * step
    course = Course(records={ID: [_sample(since + 1_000, 50)]}, files={})
    span = history.Query(parse_time(summary.when(since) or ""), parse_time(summary.when(NOW + step) or ""), 900)
    lines = [(WORKSPACE, "claude")]
    charts = summary.course_charts(course, [row(ID), row(OTHER)], lines, span, NOW)
    found = charts[False]
    assert found["x"] == [summary.when(since + index * step) for index in range(4)]
    # measured in the first step, at most 30 minutes old at the end of the second, stale after (the step of now ends
    # now); the record without a sample counts nowhere
    assert found["lines"][0]["values"] == [50.0, 50.0, None, None]
    assert charts[True]["lines"][0]["values"] == [50.0, 50.0, None, None]
    assert (found["since"], found["step"]) == (summary.when(since), 900)
    # a token file's sample of a device that never read it measures nothing: a gap in every step
    unread = Course({}, {"seat-a": [_file(NOW - 60_000, None)]})
    gap = summary.course_charts(unread, [summary.file_row(entry("seat-a"))], lines, span, NOW)[False]
    assert gap["lines"][0]["values"] == [None, None, None, None]
    assert summary.fresh(None, since, NOW) is False


def test_a_step_that_starts_after_now_has_no_value() -> None:
    step = 15 * 60_000
    course = Course(records={ID: [_sample(NOW - 60_000, 40)]}, files={})
    span = history.Query(
        parse_time(summary.when(NOW - 2 * step) or ""), parse_time(summary.when(NOW + 3 * step) or ""), 900
    )
    found = summary.course_charts(course, [row(ID)], [(WORKSPACE, "claude")], span, NOW)[False]
    # the step that holds now (it starts at now) counts, the ones after it are null
    assert found["lines"][0]["values"] == [None, 60.0, 60.0, None, None]


def _course_of(rows: list[Row], seed: int, since: int, step: int, steps: int) -> Course:
    """Samples of every record and of two token files over the span: readings with resets and releases inside it."""
    chosen = random.Random(seed)
    records: dict[str, list[RecordSample]] = {}
    for item in rows:
        samples = []
        for _ in range(chosen.randrange(0, 6)):
            at = since + chosen.randrange(0, steps * step)
            resets = [at + chosen.randrange(1, 8 * step) for _ in range(3)]
            state = chosen.choice(
                [Usage("usable", None, None), Usage("exhausted", None, at + chosen.randrange(1, 6 * step))]
            )
            reading = Reading(
                at,
                chosen.random() < 0.05,
                (
                    win("five_hour", chosen.uniform(0, 100), resets[0]),
                    win("seven_day", chosen.uniform(0, 100), resets[1]),
                    win("weekly:fable", chosen.uniform(0, 100), resets[2]),
                ),
            )
            samples.append(RecordSample(at, reading, state, state))
        records[item.key] = sorted(samples, key=lambda sample: sample.at)
    files = {}
    for label in ("seat-a", "seat-b"):
        at = since + chosen.randrange(0, steps * step)
        later = ((at + 3 * step, entry(label, used_percent=10)), (at + 9 * step, entry(label, state="exhausted")))
        files[label] = [FileSample(at, entry(label, used_percent=70, fetched_at=summary.when(at)), later)]
    return Course(records, files)


def _course_anew(
    course: Course, rows: list[Row], lines: list[tuple[str, str]], span: history.Query, now: int
) -> dict[bool, list[list[float | None]]]:
    """The values of every line and step, each step computed from all rows anew (`line_totals`)."""
    found = summary.sources(course, rows)
    until, step = summary.ms_of(span.until), span.step * 1000
    values: dict[bool, list[list[float | None]]] = {fable: [[] for _ in lines] for fable in (False, True)}
    start = summary.ms_of(span.since)
    while start < until:
        at = min(start + step, now)
        samples = [source.before(at) for source in found]
        then = [summary.measured(item, sample, at) for item, sample in zip(rows, samples, strict=True)]
        measuring = {
            (item.category, "claude")
            for item, sample in zip(rows, samples, strict=True)
            if start <= now and summary.fresh(summary._measurement(sample), start, at)
        }
        for fable, made in values.items():
            totals = summary.line_totals(summary.for_fable(then, fable), at)
            for index, line in enumerate(lines):
                made[index].append(totals.get(line) if line in measuring else None)
        start += step
    return values


def test_the_figure_of_the_course_is_the_one_of_the_headline() -> None:
    # every kind of row (other states, unverifiable, unread, unreadable, exhausted) at moments around its resets
    for item in [*_many(80, 11), summary.file_row(entry("seat-a"))]:  # a token file: its own windows of Fable
        for at in (NOW, NOW + 3 * H, NOW + 30 * H, NOW + 9 * 24 * H):
            for fable in (False, True):
                shown = summary.for_fable([item], fable)[0]
                assert summary.part_free(shown, at) == summary._part(shown, at)[1]
                # the course's figure of the row without the copy `for_fable` makes
                assert summary.variant_free(item, at, fable) == summary.part_free(shown, at)


@pytest.mark.parametrize("seed", range(4))
def test_the_course_kept_per_row_equals_every_step_computed_anew(seed: int) -> None:
    rows = [item for item in _many(40, seed) if item.verdict != UNVERIFIABLE]
    rows += [summary.file_row(entry("seat-a")), replace(row("named"), name=summary.name_key("Seat-B"))]
    step = 1800
    since = NOW - 40 * step * 1000
    course = _course_of(rows, seed, since, step * 1000, 40)
    span = history.Query(
        parse_time(summary.when(since) or ""), parse_time(summary.when(NOW + 2 * step * 1000) or ""), step
    )
    lines = [(WORKSPACE, "claude"), (VIEW, "claude"), (WORKSPACE, "other")]
    charts = summary.course_charts(course, rows, lines, span, NOW)
    expected = _course_anew(course, rows, lines, span, NOW)
    for fable in (False, True):
        # bit for bit the values of the totals computed anew at every step
        assert [line["values"] for line in charts[fable]["lines"]] == expected[fable]
    assert any(value is not None for value in expected[False][0])


@pytest.mark.timing  # it bounds the time of the course of 200 subscriptions over 90 days (CONTRIBUTING: `timing`)
def test_the_course_of_200_subscriptions_over_90_days_takes_little_time() -> None:
    rows = _many(MAX_SUBSCRIPTIONS, 3)
    step = 21_600
    since = NOW - 360 * step * 1000
    chosen = random.Random(3)
    # a reading every 6 hours of every subscription, each with resets of its own
    records = {
        item.key: [
            RecordSample(
                at,
                Reading(
                    at,
                    False,
                    (
                        win("five_hour", chosen.uniform(0, 100), at + 5 * H),
                        win("seven_day", chosen.uniform(0, 100), at + 100 * H),
                    ),
                ),
                Usage("usable", None, None),
                Usage("usable", None, None),
            )
            for at in range(since, NOW, step * 1000)
        ]
        for item in rows
    }
    now = summary.EPOCH + timedelta(milliseconds=NOW)
    span = history.checked(summary.when(since - step * 1000) or "", summary.when(NOW), str(step), now)
    started = time.perf_counter()
    found = summary.course_charts(Course(records, {}), rows, summary.lines_of(rows, NOW), span, NOW)
    elapsed = time.perf_counter() - started
    assert len(found[False]["x"]) == len(found[True]["x"]) == 361
    # about 1 s here; it took 2.2-2.7 s before the figures were kept per row (the bound leaves room for a slow runner)
    assert elapsed < 2.0


def _stored(at: int, used: float, resets: int, usable: bool = True) -> tuple[dict[str, Any], dict[str, Any]]:
    """A reading and a state as the hub stores them in a sample."""
    reading = {
        "fetched_at": summary.when(at),
        "unreadable": False,
        "windows": [
            {"window": "five_hour", "used_percent": used, "resets_at": summary.when(resets)},
            {"window": "seven_day", "used_percent": used / 2, "resets_at": summary.when(resets + 50 * H)},
        ],
    }
    return reading, {"usable": usable, "binding": None if usable else "five_hour", "release": None}


def _database_rows(rows: list[Row], since: int, step: int, steps: int, seed: int) -> list[tuple[Any, ...]]:
    """The rows `history.own_rows` gives for `rows`: a sample every few steps of each record, oldest first."""
    chosen = random.Random(seed)
    found = []
    for item in rows:
        for at in range(since + chosen.randrange(0, step), since + steps * step, step * chosen.randrange(1, 4)):
            resets = at + chosen.randrange(1, 6) * step
            reading, state = _stored(at, chosen.uniform(0, 100), resets, chosen.random() > 0.2)
            found.append((item.key, summary.EPOCH + timedelta(milliseconds=at), reading, state, state))
    return found


def test_the_course_from_the_database_rows_is_the_one_from_the_samples() -> None:
    rows = [row(f"0193002d-0000-7000-8000-{index:012d}") for index in range(12)]
    step = 1800
    since = NOW - 30 * step * 1000
    database = _database_rows(rows, since, step * 1000, 30, 5)
    files = [[("seat-a", summary.EPOCH + timedelta(milliseconds=since + H), entry("seat-a"))]]
    now = summary.EPOCH + timedelta(milliseconds=NOW)
    span = history.checked(summary.when(since) or "", None, str(step), now)
    # the samples as the hub built them before, inside the read: each time formatted and parsed again
    records: dict[str, list[RecordSample]] = {}
    for record, at, reading, state, fable in database:
        sample = RecordSample(
            summary.ms_of(parse_time(summary.when(summary.ms_of(at)) or "")),
            Reading(
                summary.ms_of(parse_time(reading["fetched_at"])),
                bool(reading["unreadable"]),
                tuple(summary._windows(reading["windows"])),
            ),
            summary._usage(state, fable=False),
            summary._usage(fable, fable=True),
        )
        records.setdefault(record, []).append(sample)
    per_org = [history.operator_grouped(found, span.until) for found in files]
    course = Course(records, summary._file_samples(per_org, summary.ms_of(span.since), step * 1000))
    from_rows, none = summary.course_charts_of(rows, database, files, span, now)
    charts = summary.course_charts(course, rows, summary.lines_of(rows, NOW), span, NOW)
    assert (from_rows, none) == (charts, None)
    # with the parts of a caller shown token files: the charts of the parts are the same, bit for bit
    with_parts, parts = summary.course_charts_of(rows, database, files, span, now, parts=True)
    assert parts is not None
    assert with_parts == charts
    assert (parts.steps, parts.labels) == (len(charts[False]["x"]), (summary.name_key("seat-a"),))
    assert courses.fold(courses.unpack(courses.pack(parts)), {}, charts[False], summary.CATEGORIES) is None
    assert any(value is not None for value in from_rows[False]["lines"][0]["values"])
    # the answer gives the stored course as it is, with its status; without a range none
    stored = courses.Stored(span.since, span.until, step, now, "0" * 64, from_rows[False], from_rows[True])
    query = summary.checked({"range": "24h"}, now)
    status = courses.Status(courses.RANGES["24h"], stored, True)
    answer = summary.compute(summary.Inputs(rows, status), query, now)
    assert (answer["general"]["history"], answer["fable"]["history"]) == (charts[False], charts[True])
    assert answer["course"] == {"range": "24h", "as_of": summary.when(NOW), "current": True, "failed": False}
    pending = summary.compute(summary.Inputs(rows, courses.Status(courses.RANGES["24h"], None, False)), query, now)
    assert (pending["general"]["history"], pending["course"]) == (
        None,
        {"range": "24h", "as_of": None, "current": False, "failed": False},
    )
    plain = summary.compute(summary.Inputs(rows), summary.checked({}, now), now)
    assert (plain["general"]["history"], plain["course"]) == (None, None)


def test_the_fold_of_the_stored_parts_is_the_course_of_the_named_rows() -> None:
    """A read with the keys of the names gets from the parts the job stored the course the base computed with those keys
    (`course.fold`), bit for bit in both variants: a token file named like a record leaves the course, the record takes
    the file's measurement in every step it has no sample of its own (one without any, one with samples only in the
    second half), and an unnamed file stays. The fold is another course than the one without the keys."""
    rows = [
        row(f"0193002d-0000-7000-8000-{index:012d}", category=VIEW if index % 3 == 0 else WORKSPACE)
        for index in range(9)
    ]
    step = 1800
    since = NOW - 30 * step * 1000
    database = [
        item
        for item in _database_rows(rows[1:], since, step * 1000, 30, 7)
        if item[0] != rows[1].key or summary.ms_of(item[1]) >= since + 15 * step * 1000
    ]
    labels = ("seat-a", "seat-b", "seat-c")
    files = [
        [
            (
                label,
                summary.EPOCH + timedelta(milliseconds=at),
                entry(label, used_percent=(at // 1000 + index * 17) % 90, fetched_at=summary.when(at)),
            )
            for index, label in enumerate(labels)
            for at in range(since + 60_000, NOW, 3 * step * 1000)
        ]
    ]
    now = summary.EPOCH + timedelta(milliseconds=NOW)
    span = history.checked(summary.when(since) or "", None, str(step), now)
    names = {rows[0].key: summary.name_key("Seat-A"), rows[1].key: summary.name_key("seat-b")}
    entries = summary.newest_files([[found for _label, _at, found in files[0]]])
    plain = summary.subscription_rows(list(rows), entries)
    named = summary.subscription_rows([replace(item, name=names.get(item.key)) for item in rows], entries)
    assert [item.key for item in plain[9:]] == ["operator:seat-a", "operator:seat-b", "operator:seat-c"]
    assert [item.key for item in named[9:]] == ["operator:seat-c"]
    expected = summary.course_charts(
        summary.course_of(database, files, span), named, summary.lines_of(named, NOW), span, NOW
    )
    charts, parts = summary.course_charts_of(plain, database, files, span, now, parts=True)
    assert parts is not None
    assert charts == summary.course_charts(
        summary.course_of(database, files, span), plain, summary.lines_of(plain, NOW), span, NOW
    )
    folded = courses.fold(courses.unpack(courses.pack(parts)), names, charts[False], summary.CATEGORIES)
    assert folded == expected
    assert folded != charts


@pytest.mark.timing  # it bounds the job's course of 200 subscriptions over 90 days from the database's rows
def test_the_course_of_200_subscriptions_over_90_days_from_the_database_rows_takes_little_time() -> None:
    """The job `subscriptions.courses` computes it outside every request and transaction (ADR-091 section 3c as amended
    2026-12-19); the bound keeps the job's pass short, it is no bound of a request (ADR-1191 section 9)."""
    rows = [row(f"0193002d-0000-7000-8000-{index:012d}") for index in range(MAX_SUBSCRIPTIONS)]
    step = 21_600
    since = NOW - 361 * step * 1000
    # a sample of every subscription in every step: 72 200 rows
    database = []
    for item in rows:
        for at in range(since, NOW, step * 1000):
            reading, state = _stored(at, 40, at + 5 * H)
            database.append((item.key, summary.EPOCH + timedelta(milliseconds=at), reading, state, state))
    now = summary.EPOCH + timedelta(milliseconds=NOW)
    span = history.checked(summary.when(since) or "", None, str(step), now)
    started = time.perf_counter()
    found, _parts = summary.course_charts_of(rows, database, [], span, now)
    elapsed = time.perf_counter() - started
    assert len(found[False]["x"]) == len(found[True]["x"]) == 361
    assert elapsed < 2.5


def test_the_collector_of_cycles_waits_while_a_summary_is_computed(monkeypatch: pytest.MonkeyPatch) -> None:
    """The summary pauses the collector of cycles while it builds its samples (`_CollectorPause`): paused during the
    computation, on again after it; an inner pause keeps it paused until the outer one ends; a pause the process had
    before stays; an error ends the pause as well."""
    seen: list[bool] = []
    real = summary._compute

    def watched(*args: Any) -> dict[str, Any]:
        seen.append(gc.isenabled())
        return real(*args)

    monkeypatch.setattr(summary, "_compute", watched)
    rows = [row("0193002d-0000-7000-8000-000000000001")]
    now = summary.EPOCH + timedelta(milliseconds=NOW)
    query = summary.checked({}, now)
    assert gc.isenabled()
    summary.compute(summary.Inputs(rows), query, now)
    assert (seen, gc.isenabled()) == ([False], True)
    pause = summary._CollectorPause()
    with pause:
        with pause:
            assert not gc.isenabled()
        assert not gc.isenabled()  # the outer pause still holds
    assert gc.isenabled()
    gc.disable()
    try:
        summary.compute(summary.Inputs(rows), query, now)
        assert not gc.isenabled()  # the process's own pause stays
    finally:
        gc.enable()
    with pytest.raises(ZeroDivisionError), pause:
        _ = 1 / 0
    assert gc.isenabled()


def test_windows_out_of_order_are_ordered_as_before() -> None:
    """A reading whose windows come out of order is ordered (`_windows`), and so are counted windows given out of
    order (`counted_windows`): the shortcut for ordered windows changes no list."""
    stored = [
        {"window": "weekly:Fable", "used_percent": 10, "resets_at": None},
        {"window": "seven_day", "used_percent": 20, "resets_at": None},
        {"window": "five_hour", "used_percent": 30, "resets_at": None},
    ]
    found = summary._windows(stored)
    assert [window.window for window in found] == ["five_hour", "seven_day", "weekly:Fable"]
    assert summary.counted_windows(list(reversed(found))) == found
    assert summary.counted_windows(found) == found


def test_a_token_file_stored_without_a_fable_part_counts_without_one() -> None:
    """A sample an older hub stored has no Fable part (`fable_floor` leaves it as it is): no state and no window for
    Fable, as the page counted it, never an error."""
    old = {key: value for key, value in entry("seat-a").items() if key != "fable"}
    found = summary.file_row(old)
    assert (found.fable_usage, found.fable_windows, found.usage.state) == (None, (), "usable")  # type: ignore[union-attr]
    step = 15 * 60_000
    span = history.Query(parse_time(summary.when(NOW - step) or ""), parse_time(summary.when(NOW) or ""), 900)
    course = Course({}, {"seat-a": [FileSample(NOW - 60_000, history.fable_floor(old), ())]})
    charts = summary.course_charts(course, [found], [(WORKSPACE, "claude")], span, NOW)
    assert charts[False]["lines"][0]["values"] == [60.0]
    # with the switch "Fable" it has no figure: no state for Fable
    assert charts[True]["lines"][0]["values"] == [None]


def test_the_samples_of_the_hub_as_the_course_reads_them() -> None:
    reading = {"fetched_at": "2026-11-21T11:00:00.000Z", "unreadable": False, "windows": []}
    state = {"usable": False, "binding": "weekly:Fable", "release": None}
    at = parse_time("2026-11-21T11:00:00.000Z")
    records = summary._record_rows([(UUID(ID), at, reading, state, state)])
    assert records[ID][0].at == summary.ms_of(at)
    assert records[ID][0].reading.at == summary.ms_text("2026-11-21T11:00:00.000Z")
    assert records[ID][0].usage.binding is None
    assert records[ID][0].fable_usage.binding == "weekly:Fable"
    since, step = NOW - H, 1_800_000

    def sample(at: str, read: str | None, later: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        found: dict[str, Any] = {"at": at, "entry": entry("seat-a", fetched_at=read)}
        return found if later is None else {**found, "later": later}

    files = summary._file_samples(
        [
            [{"label": "seat-a", "samples": [sample("2026-11-21T11:05:00.000Z", "2026-11-21T11:05:00.000Z")]}],
            [
                {
                    "label": "seat-a",
                    "samples": [
                        # a newer sample of the same step that was never read loses; a newer read wins
                        sample("2026-11-21T11:10:00.000Z", None),
                        sample(
                            "2026-11-21T11:40:00.000Z",
                            "2026-11-21T11:40:00.000Z",
                            [
                                {"from": "2026-11-21T11:55:00.000Z", "entry": entry("seat-a")},
                                {"from": "2026-11-21T11:50:00.000Z", "entry": entry("seat-a")},
                            ],
                        ),
                    ],
                }
            ],
        ],
        since,
        step,
    )
    assert [item.at for item in files["seat-a"]] == [NOW - 55 * 60_000, NOW - 20 * 60_000]
    assert [start for start, _entry in files["seat-a"][1].later] == [NOW - 10 * 60_000, NOW - 5 * 60_000]
